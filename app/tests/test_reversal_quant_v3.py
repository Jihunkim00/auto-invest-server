from concurrent.futures import ThreadPoolExecutor
from threading import Event
import csv
from datetime import UTC, datetime, timedelta
import json
from math import sin
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db.models import AutomationSchedulerSlot, CompanyEvent, KisGptShadowObservation, KisGptShadowRequest, QuantABObservation
from app.scripts.export_quant_abc_logs import read_rows, usage_comparisons, v3_comparisons
from app.services.automation_today_decision_service import AutomationTodayDecisionService
from app.services.kis_gpt_shadow_market_data import KisShadowMarketData
from app.services.kis_gpt_shadow_service import (
    KisGptShadowWorker, ShadowSnapshot, latest_shadow_results, latest_shadow_slot_status, shadow_final_decision,
)
from app.services.kis_reversal_history_cache import KisReversalHistoryCache, prior_sessions
from app.services.kis_shadow_quote import shadow_quote
from app.services.kis_stop_loss_aware_feature_service import KST, MINUTE
from app.services.kis_watchlist_preview_service import KisWatchlistPreviewService
from app.services.reversal_quant_service import ReversalQuantService
from app.services.reversal_quant_v3_service import (
    C_SCORE_VERSION, HIGH_RISK, ReversalQuantV3Service, _classify, _gates, _session_vwap,
    c_v3_fields, macd_histogram, session_minute_coverage,
)
from app.tests.support.reversal_quant_v3_cases import CONFIRMED, OPEN, minute_rows, score, scoring_inputs


@pytest.mark.parametrize("prices,stage,reason", [
    ([100 - i * .25 for i in range(24)], "downtrend_continuation", "fresh_lower_lows"),
    (CONFIRMED[:-4] + [99.8, 99.2, 98.7, 98.2], "downtrend_continuation", "accelerating_downside"),
    (CONFIRMED[:-3] + [100.8, 100.55, 99.97], "failed_reversal", "failed_reversal"),
    (CONFIRMED[:-3] + [100.45, 101.15, 102], "overextended", "chase_risk_at_or_above_65"),
    (CONFIRMED[:-4] + [100.3, 100.4, 100.45, 102.8], "overextended", "excessive_atr_extension"),
])
def test_v3_rejects_verified_downside_failed_breaks_and_chasing(prices, stage, reason):
    result = score(prices)
    assert result["reversal_stage_c_v3"] == stage
    assert result["c_v3_gate_passed"] is False and reason in result["c_v3_block_reasons"]
    if stage == "overextended":
        assert result["reversal_score_c_v3"] > 65
    if reason == "excessive_atr_extension":
        assert "excessive_support_distance" in result["c_v3_block_reasons"]


def test_confirmed_breakout_and_support_retest_are_causal_and_legacy_unchanged():
    inputs = scoring_inputs()
    legacy = ReversalQuantService()
    legacy_inputs = {"current_price": inputs["entry"], "daily_bars": inputs["daily"],
                     "intraday_bars": inputs["raw_minute"], "decision_timestamp": inputs["decision"]}
    before = legacy.score(**legacy_inputs)
    result = ReversalQuantV3Service().score(**inputs)
    assert result["c_score_version"] == C_SCORE_VERSION
    assert result["c_v3_gate_passed"] is True and result["reversal_stage_c_v3"] == "reversal_confirmed"
    evidence = result["c_v3_structure"]
    assert evidence["higher_high"] and evidence["higher_low"] and evidence["retained"]
    assert result["reversal_score_c_v3"] == pytest.approx(82.92)
    assert legacy.score(**legacy_inputs) == before
    assert before["c_score_version"] == "c-15m30m-v1"
    retest = score(CONFIRMED[:-3] + [100.08, 99.98, 100.23])
    assert retest["c_v3_structure"]["retest"] and retest["reversal_stage_c_v3"] == "reversal_forming"
    assert "limited_reward_to_risk" in retest["c_v3_block_reasons"]
    # Neither future minutes nor the incomplete daily candle may affect evidence.
    future = minute_rows(inputs["decision"], [130, 150])
    with_future = {**inputs, "raw_minute": inputs["raw_minute"] + future,
                   "daily": inputs["daily"] + [{"timestamp": OPEN.isoformat(), "close": 170}]}
    assert ReversalQuantV3Service().score(**with_future) == result


def test_completed_session_vwap_reclaim_retention_failed_reclaim_and_selling_pressure():
    early = [100] * 76 + [99.8] * 30
    retained = [100.15] * 10 + [100.18] * 4
    rejected = [100.15] * 10 + [99.7] * 4

    def bars(closes):
        return [{"open": close, "high": close + .05, "low": close - .05, "close": close, "volume": 10}
                for close in closes]

    vwap = _session_vwap(bars(early + retained), retained[-1], .3)
    assert vwap["reclaimed"] and vwap["consecutive_above"] >= 3 and not vwap["failed"]
    failed = _session_vwap(bars(early + rejected), rejected[-1], .3)
    assert failed["reclaimed"] and failed["failed"] and failed["score"] < vwap["score"]
    prices = CONFIRMED[:-6] + [100.30, 100.24, 100.36, 100.32, 100.41, 100.48]
    normal = ReversalQuantV3Service().score(**scoring_inputs(prices))
    heavy_selling = ReversalQuantV3Service().score(**scoring_inputs(prices, selling_volume=40))
    assert heavy_selling["c_v3_buying_pressure"]["down_volume"] > heavy_selling["c_v3_buying_pressure"]["up_volume"]
    assert heavy_selling["c_v3_components"]["buying_pressure"] < normal["c_v3_components"]["buying_pressure"]
    expanded = scoring_inputs()
    for bar in expanded["raw_minute"][-5:]:
        bar["volume"] *= 2
    assert ReversalQuantV3Service().score(**expanded)["c_v3_buying_pressure"]["buying_volume_expansion"]


@pytest.mark.parametrize("fault,reason", [
    ("history", "insufficient_historical_macd_warmup"),
    ("minutes", "missing_conflicting_or_stale_session_minutes"),
    ("duplicates", "missing_conflicting_or_stale_session_minutes"),
    ("stale_minutes", "missing_conflicting_or_stale_session_minutes"),
    ("stale_quote", "stale_or_future_quote"),
    ("future_quote", "stale_or_future_quote"),
    ("bad_basis", "historical_price_basis_mismatch"),
    ("auction_gap", "unverified_closing_auction_gap"),
    ("no_stop", "effective_sl_tp_unavailable"),
    ("outside", "outside_regular_session"),
    ("no_entry", "entry_reference_unavailable"),
    ("vwap", "session_vwap_unavailable"),
    ("early", "insufficient_current_session_structure"),
    ("daily", "insufficient_completed_daily_history"),
    ("inconsistent_entry", "inconsistent_entry_reference"),
])
def test_critical_missing_and_incompatible_evidence_stays_null(fault, reason):
    inputs = scoring_inputs()
    if fault == "history":
        inputs["history"] = inputs["history"][-4:]
    elif fault == "minutes":
        inputs["raw_minute"].pop(4)
    elif fault == "duplicates":
        inputs["raw_minute"].append({**inputs["raw_minute"][8], "volume": 3})
    elif fault == "stale_minutes":
        del inputs["raw_minute"][-10:]
    elif fault == "stale_quote":
        inputs["quote_at"] -= MINUTE + timedelta(seconds=1)
    elif fault == "future_quote":
        inputs["quote_at"] += MINUTE
    elif fault == "bad_basis":
        inputs["history"][-1]["auction_close"] = {"close": inputs["history"][-1]["close"] * 1.5}
    elif fault == "auction_gap":
        inputs["history"][-1]["close"] *= 1.5
    elif fault == "no_stop":
        inputs["schedule"]["effective_stop_loss_pct"] = None
    elif fault == "outside":
        inputs["schedule"]["regular_session"] = False
    elif fault == "no_entry":
        inputs["entry"] = None
    elif fault == "vwap":
        for row in inputs["raw_minute"]:
            row["volume"] = 0
    elif fault == "early":
        inputs["decision"] = inputs["quote_at"] = OPEN + 25 * MINUTE
    elif fault == "daily":
        inputs["daily"] = inputs["daily"][-20:]
    elif fault == "inconsistent_entry":
        inputs["entry"] *= 1.03
    result = ReversalQuantV3Service().score(**inputs)
    assert result["c_v3_block_reasons"] == [reason]
    assert result["reversal_stage_c_v3"] == "insufficient_data"
    assert result["reversal_score_c_v3"] is None and result["confidence_c_v3"] is None
    assert result["c_v3_gate_passed"] is False


def test_optional_sector_neutral_and_stop_fit_are_independent_from_stage():
    neutral = score()
    assert neutral["c_v3_components"]["sector_strength"] == 50
    assert neutral["data_quality_c_v3"] == "partial"
    stronger = score(sector_relative={"10m": .02, "30m": .02})
    assert stronger["c_v3_components"]["sector_strength"] == 90
    assert stronger["reversal_score_c_v3"] - neutral["reversal_score_c_v3"] == pytest.approx(2)
    inputs = scoring_inputs()
    inputs["schedule"]["effective_stop_loss_pct"] = .002
    rejected = ReversalQuantV3Service().score(**inputs)
    assert rejected["reversal_stage_c_v3"] == "reversal_confirmed"
    assert rejected["reversal_score_c_v3"] >= 65 and rejected["c_v3_gate_passed"] is False
    assert {"stop_inside_price_noise", "stop_above_structural_invalidation"} <= set(rejected["c_v3_block_reasons"])


def test_exact_score_risk_gate_boundaries_and_the_independent_stages():
    structure = dict(fresh_low=False, accelerating=False, failed_break=False, retained=False,
                     higher_high=False, reclaimed_breakdown=False, breakout=False,
                     support_confirmed=False, retest=False, m10=0, m5=0)
    vwap = dict(failed=False, consecutive_above=3)
    pressure = dict(buy_fraction=.7)
    risk = dict(stop_noise_ratio=1, stop_price=100, structural_invalidation=100, reward_risk=.75)
    assert _classify(structure, vwap, pressure, 0, 0, 28) == "oversold_only"
    assert _classify(structure, vwap, pressure, 0, 0, 45) == "stabilizing"
    assert _classify(structure, {**vwap, "failed": True}, pressure, 0, 0, 45) == "failed_reversal"
    assert _gates("reversal_forming", structure, vwap, risk, HIGH_RISK - .01, HIGH_RISK - .01, 4.49, 2.99, 65) == []
    assert set(_gates("reversal_forming", structure, vwap, risk, HIGH_RISK, HIGH_RISK, 4.5, 3, 64.99)) == {
        "downtrend_risk_at_or_above_65", "chase_risk_at_or_above_65", "excessive_support_distance",
        "excessive_atr_extension", "c_v3_score_below_65",
    }
    assert _gates("failed_reversal", structure, {**vwap, "failed": True}, risk, 0, 0, 0, 0, 80) == [
        "failed_vwap_reclaim", "reversal_stage_ineligible",
    ]
    assert shadow_final_decision(65, 65) == (65, None)
    assert shadow_final_decision(65, 64.96) == (64.99, "shadow_final_below_65")
    assert shadow_final_decision(78, 60) == (73.5, None)
    assert shadow_final_decision(78, 59.96) == (73.49, "gpt_v2_below_60")


@pytest.mark.parametrize("trend", [0, .02, -.02])
def test_sixty_bar_macd_warmup_converges_toward_long_reference(trend):
    closes = [100 + trend * i + .3 * sin(i / 8) for i in range(240)]
    reference = macd_histogram(closes)[-1]
    sixty = abs(macd_histogram(closes[-60:])[-1] - reference)
    hundred = abs(macd_histogram(closes[-100:])[-1] - reference)
    assert sixty < .01 and hundred < .001 and hundred < sixty


def test_history_uses_bounded_official_pages_and_reuses_complete_sessions(monkeypatch):
    cache = KisReversalHistoryCache(clock=lambda: OPEN)
    session = prior_sessions(OPEN.date())[0]
    raw = minute_rows(session.continuous_start, [100] * 76)
    calls = []
    fake_market = SimpleNamespace(settings=SimpleNamespace(kis_read_only_min_interval_seconds=1))
    fake_market.history_page = lambda symbol, day, cursor, deadline: (
        calls.append((symbol, day, cursor)) or [row for row in raw if row["timestamp"] <= cursor.isoformat()][-120:], 1
    )
    monkeypatch.setattr("app.services.kis_reversal_history_cache.time.sleep", lambda seconds: None)
    monkeypatch.setattr("app.services.kis_reversal_history_cache.prior_sessions", lambda day: [session])
    assert cache.warm(fake_market, ("005930",), OPEN.date(), closed=lambda: False) == 4
    assert [cursor.strftime("%H:%M") for _, _, cursor in calls] == ["15:30", "13:19", "11:19", "09:19"]
    assert len(cache.get("005930", OPEN.date())[0][30]) == 12
    assert cache.get("000660", OPEN.date()) == []
    assert cache.warm(fake_market, ("005930",), OPEN.date(), closed=lambda: False) == 0


def test_historical_page_uses_official_krx_date_cursor_and_interval_volume(monkeypatch):
    day = datetime.now(KST).date() - timedelta(days=1)
    cursor = datetime.combine(day, OPEN.time(), KST) + 5 * MINUTE
    market = KisShadowMarketData(SimpleNamespace(kis_env="live"), None, None)
    calls = []
    bar = {"stck_bsop_date": day.strftime("%Y%m%d"), "stck_cntg_hour": "090500",
           "stck_oprc": "50000", "stck_hgpr": "50010", "stck_lwpr": "49990",
           "stck_prpr": "50005", "cntg_vol": "14", "acml_vol": "567"}

    def get(path, tr_id, params, deadline, **kwargs):
        calls.append((path, tr_id, params, kwargs))
        return {"output2": [bar, {**bar, "stck_cntg_hour": "090600"}, {**bar, "cntg_vol": ""}]}, 1

    monkeypatch.setattr(market, "_get", get)
    rows, count = market.history_page("005930", day, cursor, 100)
    assert count == 1 and len(rows) == 3 and rows[0]["volume"] == 14
    assert [row["provider_error"] for row in rows[1:]] == [
        "timestamp_after_requested_cursor", "invalid_interval_volume",
    ]
    path, tr_id, params, extra = calls[0]
    assert path.endswith("inquire-time-dailychartprice") and tr_id == "FHKST03010230"
    assert params["FID_INPUT_DATE_1"] == day.strftime("%Y%m%d") and params["FID_INPUT_HOUR_1"] == "090500"
    assert params["FID_COND_MRKT_DIV_CODE"] == "J" and params["FID_PW_DATA_INCU_YN"] == "N"
    assert extra["allow_continuation"] is True
    market.settings.kis_env = "paper"
    assert market.history_page("005930", day, cursor, 100) == (None, 0)
    assert len(calls) == 1


def test_history_restart_resumes_pages_and_enforces_the_shared_daily_budget(tmp_path, monkeypatch):
    path = tmp_path / "market-history.sqlite3"
    session = prior_sessions(OPEN.date())[0]
    monkeypatch.setattr("app.services.kis_reversal_history_cache.time.sleep", lambda seconds: None)
    monkeypatch.setattr("app.services.kis_reversal_history_cache.prior_sessions", lambda day: [session])
    raw = minute_rows(session.continuous_start, [100] * 76)
    calls = []

    def page(symbol, day, cursor, deadline):
        calls.append(cursor.strftime("%H:%M"))
        return [row for row in raw if row["timestamp"] <= cursor.isoformat()][-120:], 1

    def cache():
        return KisReversalHistoryCache(path, daily_budget=4, clock=lambda: OPEN)

    market = SimpleNamespace(settings=SimpleNamespace(kis_read_only_min_interval_seconds=1), history_page=page)
    assert cache().warm(market, ("005930",), OPEN.date(), closed=lambda: len(calls) == 2) == 2
    assert cache().get("005930", OPEN) == []
    assert cache().warm(market, ("005930", "005930"), OPEN.date(), closed=lambda: False) == 2
    assert calls == ["15:30", "13:19", "11:19", "09:19"]
    assert len(cache().get("005930", OPEN)[0][30]) == 12
    assert cache().get("005930", OPEN - timedelta(seconds=1)) == []
    assert cache().warm(market, ("005930", "000660"), OPEN.date(), closed=lambda: False) == 0
    assert len(calls) == 4


@pytest.mark.parametrize("source,seconds,dated,verified,reason", [
    ("local_receipt", None, False, False, None),
    ("unverified", None, False, False, None),
    ("broker_trade_time", -10, False, False, None),
    ("broker_trade_time", -10, True, True, None),
    ("broker_book_time", -10, True, False, None),
    ("broker_trade_time", -61, True, True, "stale_or_future_quote"),
    ("broker_trade_time", 1, True, False, "stale_or_future_quote"),
    ("broker_trade_time", -86400, True, False, "stale_or_future_quote"),
])
def test_quote_clock_provenance(source, seconds, dated, verified, reason):
    cutoff = OPEN + 180 * MINUTE
    event = cutoff + timedelta(seconds=seconds) if seconds is not None else None
    quote = {"quote_timestamp_source": source, "timestamp": cutoff.astimezone(UTC).isoformat(),
             "quote_received_at": cutoff.astimezone(UTC).isoformat()}
    if event:
        quote["quote_broker_time"] = event.strftime("%H%M%S")
        if dated:
            quote["quote_broker_session_date"] = event.strftime("%Y%m%d")
    result = shadow_quote({"quote": quote}, scoring_inputs()["schedule"], cutoff)
    assert result["quote_received_at"] == cutoff.isoformat()
    assert result["quote_timestamp_verified"] is verified
    assert result["quote_timestamp_failure"] == reason
    assert result["quote_age_seconds"] == (-seconds if dated and source == "broker_trade_time" else None)
    if seconds == 1:
        assert result["quote_future_delta_seconds"] == 1


@pytest.mark.parametrize("scan_time,freeze_ms", [
    ("11:10:18.144213", 84323.52), ("12:20:00.404487", 75976.64), ("13:46:05.809084", 89653.33),
])
def test_december_3_scan_order_and_readiness_when_quotes_and_history_are_unavailable(shadow_db, scan_time, freeze_ms):
    import time
    from app.config import get_settings
    from app.services.kis_gpt_shadow_service import schedule_snapshot
    from app.services.kis_stop_loss_aware_feature_service import timestamp

    _, sessions = shadow_db
    scan = timestamp(f"2026-12-03T{scan_time}")
    frozen = scan + timedelta(milliseconds=freeze_ms)
    opened = scan.replace(hour=9, minute=0, second=0, microsecond=0)
    profile = {"id": 5, "owner_user_id": 1, "effective_settings": {"exit": {
        "stop_loss_enabled": True, "stop_loss_pct": -1.3, "take_profit_enabled": True, "take_profit_pct": 3}}}
    schedule = schedule_snapshot(profile, frozen, scan.strftime("%H:%M"), {}, user_scheduled=False)
    assert schedule["analysis_horizons"]["long"]["checkpoint_at"] == (frozen + 60 * MINUTE).isoformat()
    candidates, quotes, intraday = [], {}, {}
    for index, symbol in enumerate(("022100", "064400", "085620", "140410", "326030")):
        receipt = scan + timedelta(seconds=28 + 7 * index)
        candidates.append({"symbol": symbol, "current_price": 100, "quant_buy_score": 80})
        quotes[symbol] = {"quote_received_at": receipt.isoformat(), "daily_received_at": receipt.isoformat(),
                          "quote": {"timestamp": receipt.astimezone(UTC).isoformat(),
                                    "quote_timestamp_source": "local_receipt"}}
        intraday[symbol] = {"bars": minute_rows(opened, [100] * 80),
                            "metadata": {"received_at": (frozen - timedelta(seconds=1)).isoformat()}}
    # Keep a genuinely future, dated exchange quote as a control in each scan.
    future = frozen.replace(microsecond=0) + timedelta(seconds=1)
    quotes["326030"]["quote"].update(quote_timestamp_source="broker_trade_time",
        quote_broker_time=future.strftime("%H%M%S"), quote_broker_session_date=future.strftime("%Y%m%d"))
    snapshot = KisWatchlistPreviewService._gpt_shadow_snapshot(
        "dec3", schedule, candidates, quotes, intraday, {}, {}, scan, time.perf_counter(), time.perf_counter(),
        cutoff=frozen, scan_started_at=scan, freeze_wall=frozen,
    )
    worker = KisGptShadowWorker(get_settings(), market_data_factory=FakeKisClient)
    try:
        worker._run(snapshot, sessions)
    finally:
        worker.close()
    with sessions() as db:
        items = latest_shadow_results(db, 5, 1)["items"]
        assert len(items) == 5 and latest_shadow_results(db, 5, 2)["items"] == []
        for index, item in enumerate(items):
            assert item["production_decision_at"] == scan.isoformat()
            assert item["shadow_decision_at"] == frozen.isoformat()
            assert scan < timestamp(item["quote_received_at"]) < frozen
            assert item["historical_30m_count"] == 0 and item["historical_30m_required"] == 60
            assert item["current_session_received_minutes"] == item["current_session_expected_minutes"]
            assert item["primary_failure_reason"] == ("stale_or_future_quote" if index == 4
                                                       else "insufficient_historical_macd_warmup")
            assert "insufficient_historical_macd_warmup" in item["all_detected_data_issues"]
            assert item["strict_match_eligible"] is False
            assert item["performance"]["openai_request_count"] == item["performance"]["kis_request_count"] == 0


def test_causal_session_close_truncates_only_the_remaining_horizon():
    from app.services.kis_gpt_shadow_service import schedule_snapshot

    profile = {"id": 1}
    original = OPEN.replace(hour=14, minute=29)
    new = original + 2 * MINUTE
    assert schedule_snapshot(profile, original, "14:29", {}, user_scheduled=False)["analysis_horizons"]["long"]["status"] == "available"
    horizons = schedule_snapshot(profile, new, "14:29", {}, user_scheduled=False)["analysis_horizons"]
    assert horizons["short"]["status"] == "available" and horizons["long"]["status"] == "session_truncated"


@pytest.fixture
def shadow_db(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{(tmp_path / 'pr145b.db').as_posix()}")
    for model in (AutomationSchedulerSlot, CompanyEvent, QuantABObservation, KisGptShadowObservation, KisGptShadowRequest):
        model.__table__.create(engine)
    yield engine, sessionmaker(bind=engine)
    engine.dispose()


class FakeKisClient:
    def __init__(self, *args):
        pass

    def dividend(self, *args):
        return (None, None), 0

    def sector(self, *args):
        return None, 0

    def execution_strength(self, *args):
        return None, 0


def test_current_minutes_reuse_later_reads_without_rewriting_earlier_snapshots():
    from app.config import get_settings

    first, second, *_ = minute_rows(OPEN, [100])
    worker = KisGptShadowWorker(get_settings(), market_data_factory=FakeKisClient)
    try:
        early = OPEN + timedelta(minutes=2, seconds=10)
        late = OPEN + timedelta(minutes=2, seconds=30)
        partial = {**first, "available_at": (OPEN + timedelta(seconds=59)).isoformat()}
        verified = {**second, "available_at": early.isoformat()}
        revisited = {**second, "close": 100.05, "available_at": late.isoformat()}
        first_read = worker._reuse_current_minutes({"symbol": "005930", "minute": [partial, verified]}, OPEN, early, early)
        _, initial = session_minute_coverage(first_read, OPEN, early)
        assert initial["current_session_missing_minutes"] == 1
        later_read = worker._reuse_current_minutes({"symbol": "005930", "minute": [revisited]}, OPEN, late, late)
        _, later = session_minute_coverage(later_read, OPEN, late)
        assert later["current_session_conflicting_duplicates"] == 1
        replay = worker._reuse_current_minutes({"symbol": "005930", "minute": []}, OPEN, early, None)
        assert session_minute_coverage(replay, OPEN, early)[1] == initial
    finally:
        worker.close()


def test_position_only_slot_status_is_scoped_and_creates_no_shadow_observation(shadow_db):
    _, sessions = shadow_db
    scheduled = OPEN.replace(hour=11, minute=30).astimezone(UTC)
    with sessions() as db:
        db.add(AutomationSchedulerSlot(
            slot_key="user-2:kis:2026-12-02:11:30", account_key="user-2", provider="kis",
            profile_id=8, scheduled_at=scheduled, started_at=scheduled, finished_at=scheduled,
            status="HOLD", reason="no_exit_condition",
            result_json=json.dumps({"shadow_analysis_status": "position_management_only"}),
        ))
        db.commit()
        now = scheduled.astimezone(KST) + MINUTE
        assert latest_shadow_slot_status(db, 8, "user-2", now=now) == "position_management_only"
        assert latest_shadow_slot_status(db, 8, "admin", now=now) is None
        assert latest_shadow_slot_status(db, 5, "user-2", now=now) is None
        assert latest_shadow_results(db, 8, 2)["items"] == []


@pytest.mark.parametrize("qualifies,gpt_score,final_gate", [(False, 80, False), (True, 59.99, False), (True, 60, True)])
def test_real_v3_gate_before_shadow_gpt_and_persistence(shadow_db, qualifies, gpt_score, final_gate):
    import time
    from app.config import get_settings
    from app.services.kis_gpt_shadow_service import schedule_snapshot

    _, sessions = shadow_db
    inputs = scoring_inputs(CONFIRMED if qualifies else CONFIRMED[:-3] + [100.45, 101.15, 102])
    now = inputs["decision"]
    profile = {"id": 1, "owner_user_id": 2, "effective_settings": {"exit": {
        "stop_loss_enabled": True, "take_profit_enabled": True, "stop_loss_pct": -1.3, "take_profit_pct": 3}}}
    effective = schedule_snapshot(profile, now, "11:00", {}, user_scheduled=False)
    evidence = {"symbol": "005930", "a_rank": 1, "a_score": 80, "price": inputs["entry"],
                "daily": inputs["daily"], "minute": inputs["raw_minute"], "quote_at": now.isoformat(),
                "point_in_time_quote": True, "known_daily_adjusted": True}
    calls = []

    def advisor(prompt, timeout):
        calls.append(prompt)
        assert timeout > 0 and prompt["pattern_c"]["reversal_score_c_v3"] == pytest.approx(82.92)
        return {"gpt_buy_score_v2": gpt_score}

    worker = KisGptShadowWorker(get_settings(), advisor=SimpleNamespace(analyze=advisor), market_data_factory=FakeKisClient)
    worker.history.read = lambda *args: (inputs["history"], None)
    started = time.perf_counter()
    snapshot = ShadowSnapshot("pr145b", now, started, started, json.dumps({
        "schedule": effective, "performance": {}, "market_context": {}, "market_regime": {},
        "candidates": [evidence],
    }))
    try:
        worker._run(snapshot, sessions)
    finally:
        worker.close()
    with sessions() as db:
        row = db.get(KisGptShadowObservation, "pr145b:005930")
        result = json.loads(row.analysis_json)
        assert result["shadow_only"] and result["c_score_version"] == C_SCORE_VERSION
        assert "c_v2_score" not in result
        assert result["shadow_eligible"] is final_gate
        assert result["c_v3_gate_passed"] is qualifies
        assert result["performance"]["openai_request_count"] == int(qualifies)
        assert result["performance"]["kis_request_count"] == 0
        assert len(calls) == int(qualifies)
        if qualifies:
            assert result["shadow_final_score"] == round(.75 * 82.92 + .25 * gpt_score, 2)
        else:
            assert row.status == "skipped_c_gate" and result["gpt_buy_score_v2"] is None
        assert result["duration_ms"] < 60000


@pytest.fixture
def research_scan(shadow_db, monkeypatch):
    import time

    from app.config import get_settings
    from app.services import kis_gpt_shadow_service as shadow

    _, sessions = shadow_db
    samples = {
        "010170": scoring_inputs(CONFIRMED[:-3] + [100.45, 101.15, 102]),
        "032640": scoring_inputs(CONFIRMED[:-3] + [100.45, 101.15, 102]),
        "005930": scoring_inputs(),
        "011200": scoring_inputs([100 - i * .25 for i in range(24)]),
    }
    now = samples["005930"]["decision"]
    calls = []
    context_calls = []
    on_research = None

    class CountingFakeKisClient(FakeKisClient):
        def dividend(self, *args):
            context_calls.append("dividend")
            return super().dividend(*args)

        def execution_strength(self, *args):
            context_calls.append("execution_strength")
            return super().execution_strength(*args)

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.responses = SimpleNamespace(create=self.create)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def create(self, **kwargs):
            prompt = json.loads(kwargs["input"])
            calls.append(prompt)
            if on_research and "research_context" in prompt:
                on_research()
            scores = {"component_scores": dict.fromkeys(shadow.WEIGHTS, 100), "price_action_supported": True,
                      "stop_loss_risk_level": "low", "corporate_event_risk_level": "low"}
            return SimpleNamespace(model=kwargs["model"], usage={"input_tokens": 100, "output_tokens": 100},
                                   output_text=json.dumps({"confidence": 1, "gpt_reason_v2": "Fixture",
                                                           "short": scores, "long": scores}))

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(shadow, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(shadow, "datetime", FixtureClock)
    settings = get_settings().model_copy(update={"openai_api_key": "fake",
                                                 "kis_gpt_shadow_rejected_research_enabled": True})

    def run(run_key, symbols=("010170",), *, owner=2, enabled=True, trigger="user_scheduler",
            live_capture=True, truncated=False, future=False, no_history=False, monthly_budget=None,
            gpt_busy=False, research_hook=None):
        nonlocal on_research
        on_research = research_hook
        profile = {"id": owner, "owner_user_id": owner, "effective_settings": {"exit": {
            "stop_loss_enabled": True, "stop_loss_pct": -1.3, "take_profit_enabled": True, "take_profit_pct": 3,
        }}}
        schedule = shadow.schedule_snapshot(profile, now, "11:00", {}, user_scheduled=True)
        if truncated:
            schedule["analysis_horizons"]["long"]["status"] = "session_truncated"
        candidates = []
        for rank, symbol in enumerate(symbols, 1):
            inputs = samples[symbol]
            candidates.append({
                "symbol": symbol, "a_rank": rank, "a_score": 80, "price": inputs["entry"],
                "daily": inputs["daily"], "minute": inputs["raw_minute"], "daily_observed": True,
                "minute_observed": True, "daily_received_at": (now + MINUTE if future else now).isoformat(),
                "minute_received_at": now.isoformat(), "known_daily_adjusted": True,
            })
        started = time.perf_counter()
        snapshot = ShadowSnapshot(run_key, now, started, started, json.dumps({
            "schedule": schedule, "performance": {}, "market_context": {}, "market_regime": {},
            "timing": {"scheduled_slot_at": now.isoformat()}, "trigger_source": trigger,
            "runtime_a_rank_source": "scheduled_runtime_top_five", "live_capture": live_capture,
            "candidates": candidates,
        }))
        worker = KisGptShadowWorker(settings.model_copy(update={
            "kis_gpt_shadow_rejected_research_enabled": enabled, "openai_v2_monthly_budget_usd": monthly_budget,
        }), market_data_factory=CountingFakeKisClient)
        worker.history.read = lambda symbol, _: ([] if no_history else samples[symbol]["history"], None)
        if gpt_busy:
            assert worker.gpt_capacity.acquire(blocking=False)
        try:
            worker._run(snapshot, sessions)
        finally:
            worker.close()
        with sessions() as db:
            return [json.loads(db.get(KisGptShadowObservation, f"{run_key}:{symbol}").analysis_json)
                    for symbol in symbols]

    return run, calls, sessions, context_calls


def test_rejected_research_preserves_entry_decision_and_standard_dispatch_priority(research_scan):
    run, calls, sessions, _ = research_scan
    rejected, tied, standard = run("sol-1", ("032640", "010170", "005930"))
    assert [call["symbol"] for call in calls] == ["005930", "032640"]
    assert standard["gpt_v2_research"]["status"] == "standard_path"
    assert standard["gpt_v2_status"] in {"completed", "partial"}
    research = rejected["gpt_v2_research"]
    assert research["scores"]["gpt_buy_score_v2"] == 100
    assert research["diagnostic_blended_score"] == round(.75 * rejected["reversal_score_c_v3"] + 25, 2)
    assert research["status"] == "completed" and research["request_count"] == 1
    assert research["data_eligible"] and research["research_eligible"] and research["selected"]
    assert tied["gpt_v2_research"]["status"] == "not_selected"
    assert not rejected["shadow_eligible"] and rejected["shadow_rank"] is None
    assert rejected["shadow_final_score"] is None and rejected["gpt_buy_score_v2"] is None
    assert rejected["gpt_v2_status"] == "skipped_c_gate"
    assert calls[1]["research_context"]["failed_entry_gates"] == rejected["c_v3_block_reasons"]
    replay = run("new-run-same-scheduler-slot")[0]["gpt_v2_research"]
    assert replay["reason"] == "shadow_request_already_recorded" and replay["request_count"] == 0
    assert len(calls) == 2
    with sessions() as db:
        requests = db.query(KisGptShadowRequest).all()
        assert len(requests) == 2
        usage = next(json.loads(row.usage_json) for row in requests if row.request_key.startswith("c-v3-rejected"))
        assert usage["request_count"] == 1 and usage["retry_count"] == 0


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"enabled": False}, "policy_disabled"),
    ({"trigger": "manual_kis_preview"}, "scheduled_runtime_top_five_unavailable"),
    ({"live_capture": False}, "scheduled_runtime_top_five_unavailable"),
    ({"truncated": True}, "critical_data_unavailable"),
    ({"future": True}, "critical_data_unavailable"),
    ({"no_history": True}, "critical_data_unavailable"),
    ({"monthly_budget": 0}, "shadow_budget_exceeded"),
    ({"symbols": ("011200",)}, "below_research_score_minimum"),
    ({"gpt_busy": True}, "openai_lane_busy"),
])
def test_rejected_research_fails_closed(research_scan, kwargs, reason):
    run, calls, sessions, _ = research_scan
    result = run("research-veto", **kwargs)[0]
    assert result["gpt_v2_research"]["reason"] == reason
    assert result["shadow_eligible"] is False
    assert not calls
    with sessions() as db:
        assert db.query(KisGptShadowRequest).count() == 0


def test_rejected_research_daily_cap_and_production_priority(research_scan):
    from app.services.kis_gpt_shadow_service import production_gpt_request

    run, calls, sessions, _ = research_scan
    with production_gpt_request():
        assert run("busy")[0]["gpt_v2_research"]["reason"] == "production_gpt_busy"
    for owner in (4, 3, 2):
        assert run(f"owner-{owner}", owner=owner)[0]["gpt_v2_research"]["status"] == "completed"
    assert run("server-cap", owner=5)[0]["gpt_v2_research"]["reason"] == "rejected_research_daily_limit"
    assert len(calls) == 3
    with sessions() as db:
        assert db.query(KisGptShadowRequest).count() == 3


def test_sol_research_reuses_kis_context_and_luna_can_enter_while_sol_is_running(research_scan):
    from app.config import Settings
    from app.services.kis_gpt_shadow_service import production_gpt_request

    assert Settings.model_fields["kis_gpt_shadow_rejected_research_enabled"].default is False
    run, _, _, context_calls = research_scan
    run("disabled", enabled=False)
    original = sorted(context_calls)
    context_calls.clear()
    started, release = Event(), Event()

    def hold_sol():
        started.set()
        assert release.wait(10)

    def luna():
        with production_gpt_request():
            return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        active = pool.submit(run, "research-blocked", research_hook=hold_sol)
        try:
            assert started.wait(10)
            assert pool.submit(luna).result(timeout=5)
        finally:
            release.set()
        assert active.result(timeout=10)[0]["gpt_v2_research"]["status"] == "completed"
    assert sorted(context_calls) == original == ["dividend", "execution_strength"]


def test_rejected_research_past_persistence_deadline_keeps_the_gate_and_drops_scores(shadow_db):
    _, sessions = shadow_db
    row = {
        "symbol": "010170", "c_score_version": C_SCORE_VERSION, "gpt_v2_status": "skipped_c_gate",
        "c_v3_gate_passed": False, "shadow_eligible": False, "shadow_rank": None,
        "gpt_v2_research": {"status": "completed", "scores": {"gpt_buy_score_v2": 100},
                            "diagnostic_blended_score": 80, "request_count": 1},
        "performance": {},
    }
    snapshot = ShadowSnapshot("late", OPEN, 0, 0, "{}")
    KisGptShadowWorker._persist(sessions, snapshot, {"profile_id": 1, "owner_user_id": 2}, [row], deadline=0)
    with sessions() as db:
        record = db.get(KisGptShadowObservation, "late:010170")
        result = json.loads(record.analysis_json)
        assert record.status == "skipped_c_gate" and result["shadow_eligible"] is False
        assert result["gpt_v2_research"] == {
            "status": "timeout", "reason": "shadow_persistence_deadline_exceeded", "request_count": 1,
        }


def test_research_export_accounts_for_unsettled_reservations_and_excludes_research_from_passes(shadow_db):
    from app.core.constants import REJECTED_RESEARCH_POLICY
    from app.services.kis_gpt_usage import reserve_request, settle_request

    _, sessions = shadow_db
    decision = OPEN + 120 * MINUTE
    date_kst = decision.date().isoformat()
    effective = {"effective_stop_loss_pct": .013, "effective_take_profit_pct": .03,
                 "gpt_short_horizon_minutes": 30, "gpt_long_horizon_minutes": 60}
    with sessions() as db:
        for index, symbol in enumerate(("010170", "032640")):
            observation = f"research:{symbol}"
            db.add(QuantABObservation(observation_key=observation, run_key="research", symbol=symbol,
                                      trigger_source="automation_scheduler", observed_at=decision, a_rank=1,
                                      c_reversal_score=70, a_gpt_buy_score=70, a_final_score=70, current_price=100,
                                      intraday_snapshot_metadata_json=json.dumps({
                                          "gpt_shadow": {"effective_schedule_snapshot": effective},
                                      })))
            db.add(KisGptShadowObservation(observation_key=observation, run_key="research", symbol=symbol,
                                          profile_id=1, decision_at=decision, status="skipped_c_gate",
                                          analysis_json=json.dumps({
                                              "symbol": symbol, "c_score_version": C_SCORE_VERSION,
                                              "decision_timestamp": decision.isoformat(), "estimated_entry_price": 100,
                                              "strict_match_eligible": True, "effective_schedule_snapshot": effective,
                                              "reversal_score_c_v3": 71, "runtime_a_rank": index + 2,
                                              "gpt_v2_research": {
                                                  "status": "completed" if index else "eligible",
                                                  "research_eligible": True, "scores": {"gpt_buy_score_v2": 100} if index else {},
                                              },
                                              "c_v3_gate_passed": False, "shadow_eligible": False, "shadow_rank": None,
                                          })))
        db.commit()
    for account, symbol in enumerate(("010170", "032640")):
        key = f"{REJECTED_RESEARCH_POLICY}:{date_kst}:{account}:1100"
        reserve_request(sessions, key=key, observation_key=f"research:{symbol}", profile_id=1,
                        month=date_kst[:7], estimate=.02, limit=None, research_day=date_kst)
        if account:
            settle_request(sessions, key, {"requested_at": decision.isoformat(), "request_count": 1, "retry_count": 0})
    args = SimpleNamespace(trigger_source=None, from_date=None, to_date=None, a_rank_max=5, c_min_score=65,
                           gpt_min_score=60, final_min_score=65, official_only=False, passed_only=False,
                           c_v3_fields=True)
    with sessions() as db:
        _, rows = read_rows(db.connection(), args)
        assert all(not row["entry_funnel_pass"] and row["legacy_entry_funnel_pass"] for row in rows)
        assert {r["a_rank"] for r in rows} == {1} and {r["runtime_a_rank"] for r in rows} == {2, 3}
        assert usage_comparisons(rows)["research_reservations_daily_kst"][date_kst] == {
            "reservations": 2, "physical_requests": 1, "retries": 0, "unsettled": 1,
        }
        holdout = v3_comparisons(rows, decision.date())["holdout"]
        assert holdout["variants"]["c_v1_plus_gpt_v1"]["eligible"] == 2
        assert holdout["variants"]["c_v3_plus_gpt_v2"]["eligible"] == 0
        assert holdout["c_v1_vs_c_v3_same_reference"]["pairs"] == 2
        assert holdout["gpt_combined_same_reference"]["pairs"] == 0
        args.passed_only = True
        assert read_rows(db.connection(), args)[1] == []


def test_versioned_export_keeps_legacy_data_and_matches_only_same_reference(shadow_db):
    _, sessions = shadow_db
    now = OPEN + 120 * MINUTE
    effective = {"effective_stop_loss_pct": .013, "effective_take_profit_pct": .03,
                 "gpt_short_horizon_minutes": 30, "gpt_long_horizon_minutes": 60}
    result = {"symbol": "005930", "decision_timestamp": now.isoformat(), "estimated_entry_price": 100.45,
              "a_rank": 1, "effective_schedule_snapshot": effective, "strict_match_eligible": True,
              "shadow_only": True, **score()}
    legacy_result = {"symbol": "005930", "decision_timestamp": now.isoformat(), "a_rank": 1,
                     "prompt_version": "stop-loss-aware-ko-v2.1", "c_score_version": "c-10m30m-v2", "c_v2_score": 77}
    with sessions() as db:
        for key, evidence, observed in (("v3", result, now), ("v2", legacy_result, now - timedelta(days=1))):
            db.add(QuantABObservation(observation_key=f"{key}:005930", run_key=key, symbol="005930",
                                      trigger_source="test", observed_at=observed, a_rank=1, c_reversal_score=72,
                                      current_price=100.45, intraday_snapshot_metadata_json=json.dumps({
                                          "gpt_shadow": {"effective_schedule_snapshot": effective},
                                      })))
            db.add(KisGptShadowObservation(observation_key=f"{key}:005930", run_key=key, symbol="005930",
                                            profile_id=1, owner_user_id=2, decision_at=observed, status="partial",
                                            analysis_json=json.dumps(evidence),
                                            outcome_json=json.dumps({"short": {"status": "complete",
                                                "configured_minutes": 30, "stop_loss_survived": True,
                                                "first_intrabar_barrier": "neither", "horizon_return": .01}})))
        db.commit()
        args = SimpleNamespace(trigger_source=None, from_date=None, to_date=None, a_rank_max=5, c_min_score=65,
                               gpt_min_score=60, final_min_score=65, official_only=False, passed_only=False)
        old_columns, _ = read_rows(db.connection(), args)
        args.c_v3_fields = True
        columns, rows = read_rows(db.connection(), args)
        assert "reversal_score_c_v3" not in old_columns and "reversal_score_c_v3" in columns
        assert rows[0]["gpt_v2_export_version"] == "pr144-v2" and rows[0]["reversal_score_c_v3"] is None
        assert rows[1]["gpt_v2_export_version"] == "pr145-v3" and rows[1]["reversal_score_c_v3"] == 82.92
        fixture = Path(__file__).parent / "fixtures" / "pr145_c_v3_export"
        expected = json.loads(fixture.with_suffix(".json").read_text(encoding="utf-8"))
        keys = tuple(expected[-1])
        projection = [{key: row.get(key) for key in keys} for row in rows]
        assert projection == expected
        with fixture.with_suffix(".csv").open(encoding="utf-8", newline="") as handle:
            csv_rows = list(csv.DictReader(handle))
        assert csv_rows == [{key: "" if value is None else json.dumps(value) if isinstance(value, bool)
                             else str(value) for key, value in row.items()} for row in projection]
        report = v3_comparisons(rows, now.date())
        assert report["holdout"]["c_v1_vs_c_v3_same_reference"]["pairs"] == 1
        assert report["development"]["variants"]["historical_c_v2"]["score_coverage"] == 1
        rows[1]["current_price"] += 1
        assert v3_comparisons(rows, now.date())["holdout"]["c_v1_vs_c_v3_same_reference"]["pairs"] == 0
        response = latest_shadow_results(db, 1, 2)
        assert response["items"][0]["c_score_version"] == C_SCORE_VERSION
        assert response["historical_c_v2"][0]["c_v2_score"] == 77
        from datetime import UTC
        scoped = AutomationTodayDecisionService._latest_shadow(
            db, {"provider": "kis", "id": 1, "owner_user_id": 2}, (now + MINUTE).astimezone(UTC), now.date(),
        )
        assert scoped[0]["reversal_score_c_v3"] == 82.92
        assert latest_shadow_results(db, 1, 9)["items"] == []
