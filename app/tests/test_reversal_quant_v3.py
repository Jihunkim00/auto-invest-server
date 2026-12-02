import csv
from datetime import datetime, timedelta
import json
from math import sin
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db.models import CompanyEvent, KisGptShadowObservation, KisGptShadowRequest, QuantABObservation
from app.scripts.export_quant_abc_logs import read_rows, v3_comparisons
from app.services.automation_today_decision_service import AutomationTodayDecisionService
from app.services.kis_gpt_shadow_market_data import KisShadowMarketData
from app.services.kis_gpt_shadow_service import (
    KisGptShadowWorker, ShadowSnapshot, latest_shadow_results, shadow_final_decision,
)
from app.services.kis_reversal_history_cache import KisReversalHistoryCache, prior_sessions
from app.services.kis_stop_loss_aware_feature_service import KST, MINUTE
from app.services.reversal_quant_service import ReversalQuantService
from app.services.reversal_quant_v3_service import (
    C_SCORE_VERSION, HIGH_RISK, ReversalQuantV3Service, _classify, _gates, _session_vwap,
    c_v3_fields, macd_histogram,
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
    cache = KisReversalHistoryCache()
    opened, closed = prior_sessions(OPEN.date())[0]
    raw = minute_rows(opened, [100] * 78)
    calls = []
    fake_market = SimpleNamespace(settings=SimpleNamespace(kis_read_only_min_interval_seconds=1))
    fake_market.history_page = lambda symbol, day, cursor, deadline: (
        calls.append((symbol, day, cursor)) or [row for row in raw if row["timestamp"] <= cursor.isoformat()][-120:], 1
    )
    monkeypatch.setattr("app.services.kis_reversal_history_cache.time.sleep", lambda seconds: None)
    monkeypatch.setattr("app.services.kis_reversal_history_cache.prior_sessions", lambda day: [(opened, closed)])
    assert cache.warm(fake_market, ("005930",), OPEN.date(), closed=lambda: False) == 4
    assert [cursor.strftime("%H:%M") for _, _, cursor in calls] == ["15:29", "13:29", "11:29", "09:29"]
    assert len(cache.get("005930", OPEN.date())[0][30]) == 13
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
    assert count == 1 and len(rows) == 1 and rows[0]["volume"] == 14
    path, tr_id, params, extra = calls[0]
    assert path.endswith("inquire-time-dailychartprice") and tr_id == "FHKST03010230"
    assert params["FID_INPUT_DATE_1"] == day.strftime("%Y%m%d") and params["FID_INPUT_HOUR_1"] == "090500"
    assert params["FID_COND_MRKT_DIV_CODE"] == "J" and params["FID_PW_DATA_INCU_YN"] == "N"
    assert extra == {"allow_continuation": True}
    market.settings.kis_env = "paper"
    assert market.history_page("005930", day, cursor, 100) == (None, 0)
    assert len(calls) == 1


@pytest.fixture
def shadow_db(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{(tmp_path / 'pr145b.db').as_posix()}")
    for model in (CompanyEvent, QuantABObservation, KisGptShadowObservation, KisGptShadowRequest):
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
    worker.history.get = lambda *args: inputs["history"]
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
