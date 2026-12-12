import json
import random
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.kis_gpt_shadow_market_data import KisShadowMarketData, production_kis_request
from app.services.kis_gpt_shadow_service import KisGptShadowWorker
from app.services.kis_reversal_history_cache import APPLICATION_ID, SOURCE, KisReversalHistoryCache, prior_sessions
from app.services.kis_stop_loss_aware_feature_service import KST, MINUTE
from app.services.market_calendar_service import MarketCalendarService
from app.services.reversal_quant_v3_service import (
    HISTORY_SESSIONS, MIN_HISTORY, TARGET_HISTORY, ReversalQuantV3Service, inspect_historical_session, macd_histogram,
)
from app.tests.support.reversal_quant_v3_cases import OPEN, minute_rows, scoring_inputs


def normal_minutes(session):
    return minute_rows(session.continuous_start, [100] * 76)


def test_normal_krx_history_uses_complete_continuous_candles_and_excludes_auction():
    session = prior_sessions(OPEN.date())[0]
    raw = normal_minutes(session)
    assert session.official_close.strftime("%H:%M") == "15:30"
    assert session.continuous_end.strftime("%H:%M") == "15:20"
    result, coverage = inspect_historical_session(raw, session, OPEN)
    assert coverage["expected_minutes"] == coverage["received_minutes"] == 380
    assert coverage["auction_excluded_minutes"] == 10 and coverage["auction_rows"] == 0
    assert {size: len(result[size]) for size in (5, 10, 30, 60)} == {5: 76, 10: 38, 30: 12, 60: 6}
    assert result[30][-1]["timestamp"].endswith("14:30:00+09:00")
    assert result[60][-1]["timestamp"].endswith("14:00:00+09:00")
    auction = minute_rows(session.auction_start, [105, 105], wick=0)
    terminal = {**auction[-1], "timestamp": session.official_close.isoformat()}
    archived, actual = inspect_historical_session(raw + auction + [terminal], session, OPEN)
    assert archived == result and actual["auction_rows"] == 11
    terminal["price_source"] = "krx_closing_auction_execution"
    verified, _ = inspect_historical_session(raw + auction + [terminal], session, OPEN)
    assert verified["auction_close"]["close"] == 105 and verified[30] == result[30]


@pytest.mark.parametrize("fault", ["missing", "conflicting", "volume", "bad_ohlc", "date", "future"])
def test_invalid_or_missing_provider_evidence_cannot_verify(fault):
    session = prior_sessions(OPEN.date())[0]
    rows = normal_minutes(session)
    original = rows[12]
    if fault == "missing":
        del rows[12]
    elif fault == "conflicting":
        rows.append({**original, "volume": 1})
    elif fault == "volume":
        rows.append({**original, "volume": float("inf")})
    elif fault == "bad_ohlc":
        rows.append({**original, "close": 1})
    elif fault == "date":
        rows.append({**original, "source_session_date": "20200101"})
    else:
        rows.append({**original, "available_at": (OPEN + MINUTE).isoformat()})
    frames, coverage = inspect_historical_session(rows, session, OPEN)
    assert frames is None
    if fault == "missing":
        assert coverage["missing_intervals"] == [[original["timestamp"]] * 2]
    elif fault == "conflicting":
        assert coverage["conflicting_duplicates"] == [original["timestamp"]]
    else:
        assert len(coverage["invalid_rows"]) == 1


def test_auction_daily_close_gap_uses_verified_auction_or_blocks_with_uncertainty():
    inputs = scoring_inputs()
    latest = inputs["history"][-1]
    daily = next(row for row in inputs["daily"] if row["timestamp"].startswith(latest["date"]))
    original = daily["close"]
    daily["close"] = original * 1.05
    unverified = ReversalQuantV3Service().score(**inputs)
    assert unverified["c_v3_block_reasons"] == ["unverified_closing_auction_gap"]
    assert unverified["c_v3_coverage"]["historical_price_basis"][-1]["reference"] == "last_continuous_minute"
    latest["auction_close"] = {"close": daily["close"]}
    verified = ReversalQuantV3Service().score(**inputs)
    assert verified["reversal_score_c_v3"] is not None
    assert verified["c_v3_coverage"]["historical_price_basis"][-1]["reference"] == "verified_closing_auction"
    latest["auction_close"]["close"] = original
    assert ReversalQuantV3Service().score(**inputs)["c_v3_block_reasons"] == ["historical_price_basis_mismatch"]


def test_exceptional_krx_days_use_configured_open_close_and_interruption(tmp_path):
    actual = MarketCalendarService().krx_history_sessions_before(datetime(2026, 11, 20).date(), 1)[0]
    assert (actual.regular_open.hour, actual.continuous_end.hour, actual.official_close.hour) == (10, 16, 16)
    config = tmp_path / "calendar.yaml"
    config.write_text("""
markets:
  KR:
    timezone: Asia/Seoul
    early_closes:
      - {date: '2026-12-01', close: '13:00'}
      - {date: '2026-11-30', close: '13:00'}
    history_session_overrides:
      - date: '2026-12-01'
        regular_open: '10:00'
        continuous_start: '10:00'
        continuous_end: '12:50'
        auction_start: '12:50'
        auction_end: '13:00'
        official_close: '13:00'
        interruptions: [['10:50', '11:10']]
""", encoding="utf-8")
    sessions = MarketCalendarService(str(config)).krx_history_sessions_before(OPEN.date(), 9)
    assert len(sessions) == 1  # November 30 has no verified phase schedule.
    session = sessions[0]
    raw = [row for start, stop in session.continuous_segments
           for row in minute_rows(start, [100] * ((stop - start) // (5 * MINUTE)))]
    frames, coverage = inspect_historical_session(raw, session, OPEN)
    assert coverage["expected_minutes"] == 150 and frames["close"] == 100
    assert [row["timestamp"][11:16] for row in frames[30]] == ["10:00", "11:10", "11:40", "12:10"]
    assert len(frames[60]) == 1


def write_legacy_cache(path, session, rows, acquired, *, verified=False, pages=4, cursor=None):
    with closing(sqlite3.connect(path)) as db, db:
        for table in ("verified_session", "page_progress"):
            db.execute(f"""create table {table} (
                source text, symbol text, trade_date text, opened text, closed text,
                updated real not null, state text not null, primary key (source,symbol,trade_date,opened,closed))""")
        db.execute("create table request_budget (trade_date text primary key, used integer not null)")
        db.execute("insert into request_budget values (?,42)", (OPEN.date().isoformat(),))
        db.execute(f"pragma application_id={APPLICATION_ID}")
        db.execute("pragma user_version=1")
        table = "verified_session" if verified else "page_progress"
        data = {"rows": rows, "pages": pages, "complete": {"30": [1] * 13} if verified else None,
                "cursor": (cursor or session.continuous_start - MINUTE).isoformat()}
        db.execute(f"insert into {table} values (?,?,?,?,?,?,?)", (
            SOURCE, "005930", session.regular_open.date().isoformat(), session.regular_open.isoformat(),
            session.official_close.isoformat(), acquired.timestamp(), json.dumps(data),
        ))


def test_migration_promotes_legacy_pages_after_cutoff_and_persists_original_acquisition(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    session = prior_sessions(OPEN.date())[0]
    acquired = OPEN - timedelta(hours=2)
    write_legacy_cache(path, session, normal_minutes(session), acquired)
    monkeypatch.setattr("app.services.kis_reversal_history_cache.prior_sessions", lambda day: [session])
    cache = KisReversalHistoryCache(path, clock=lambda: OPEN)
    assert cache.get("005930", OPEN) == []
    assert cache.warm(object(), (), OPEN.date(), closed=lambda: False) == 0
    restarted = KisReversalHistoryCache(path, clock=lambda: OPEN + MINUTE)
    assert restarted.get("005930", OPEN - timedelta(seconds=1)) == []
    history, diagnostics = restarted.read("005930", OPEN)
    assert len(history[0][30]) == 12 and diagnostics["verified_sessions"] == 1
    assert diagnostics["daily_request_budget"]["used"] == 42
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("pragma user_version").fetchone() == (2,)
        assert db.execute("select count(*) from page_progress").fetchone() == (0,)
        state = json.loads(db.execute("select state from verified_session").fetchone()[0])
        assert len(state["rows"]) == 380 and state["acquired_at"] == acquired.timestamp()
        assert state["verified_at"] == OPEN.timestamp()
        assert state["cursor"].endswith("08:59:00+09:00")


def test_unverifiable_legacy_aggregate_stays_out_of_scoring(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    session = prior_sessions(OPEN.date())[0]
    write_legacy_cache(path, session, [], OPEN - timedelta(hours=2), verified=True)
    cache = KisReversalHistoryCache(path, clock=lambda: OPEN)
    assert cache.warm(object(), ("005930",), OPEN.date(), closed=lambda: False) == 0
    assert cache.get("005930", OPEN) == []


def test_one_targeted_gap_repair_survives_restart_without_repeated_attempts(tmp_path, monkeypatch):
    path = tmp_path / "gap.sqlite3"
    session = prior_sessions(OPEN.date())[0]
    rows = normal_minutes(session)
    missing = rows.pop(216)
    write_legacy_cache(path, session, rows, OPEN - timedelta(hours=2))
    monkeypatch.setattr("app.services.kis_reversal_history_cache.prior_sessions", lambda day: [session])
    monkeypatch.setattr("app.services.kis_reversal_history_cache.time.sleep", lambda _: None)
    calls = []

    def history_page(symbol, day, cursor, deadline):
        calls.append(cursor.isoformat())
        return [rows[215]], 1

    market = SimpleNamespace(settings=SimpleNamespace(kis_read_only_min_interval_seconds=1), history_page=history_page)
    for now in (OPEN, OPEN + timedelta(hours=2)):
        cache = KisReversalHistoryCache(path, clock=lambda: now)
        cache.warm(market, ("005930",), OPEN.date(), closed=lambda: False)
        history, readiness = cache.read("005930", now)
        assert history == []
        assert readiness["last_prefetch_failure"]["reason"] == "missing_continuous_intervals"
        assert readiness["sessions"][0]["missing_intervals"] == [[missing["timestamp"]] * 2]
    assert calls == [missing["timestamp"]]


def test_prefetch_checks_previous_actual_top_five_before_optional_expansion(monkeypatch):
    cache = KisReversalHistoryCache(clock=lambda: OPEN)
    candles = {session.regular_open.date(): normal_minutes(session) for session in prior_sessions(OPEN.date())}
    calls = []

    def history_page(symbol, day, cursor, deadline):
        calls.append(symbol)
        return [row for row in candles[day] if row["timestamp"] <= cursor.isoformat()][-120:], 1

    monkeypatch.setattr("app.services.kis_reversal_history_cache.time.sleep", lambda _: None)
    market = SimpleNamespace(settings=SimpleNamespace(kis_read_only_min_interval_seconds=1), history_page=history_page)
    for _ in range(2):
        assert cache.warm(market, ("000660", "005930"), OPEN.date(),
                          closed=lambda: False, priority=("005930",)) == 16
    assert calls == ["005930"] * 20 + ["000660"] * 12
    assert sum(len(day[30]) for day in cache.get("005930", OPEN)) == 60
    assert sum(len(day[30]) for day in cache.get("000660", OPEN)) == 36


class FakeKisClient:
    settings = SimpleNamespace(kis_read_only_min_interval_seconds=1)

    def __init__(self, sessions):
        self.rows = {session.regular_open.date(): tuple(normal_minutes(session)) for session in sessions}
        self.calls = []

    def history_page(self, symbol, day, cursor, deadline):
        self.calls.append((symbol, day, cursor))
        return [row for row in self.rows[day] if row["timestamp"] <= cursor.isoformat()][-120:], 1


def test_rollover_maintains_hmm_and_resumes_new_candidate_before_optional_history(tmp_path, monkeypatch):
    day = datetime(2026, 12, 9, 8, tzinfo=KST)
    windows = prior_sessions(day.date())
    previous_day = windows[0].regular_open.date()
    previous = prior_sessions(previous_day)
    now = datetime.combine(previous_day, day.time(), KST)
    cache = KisReversalHistoryCache(tmp_path / "history.sqlite3", daily_budget=8, clock=lambda: now)
    for symbol, sessions in (("011200", previous), ("005930", windows[1:5])):
        for session in sessions:
            assert cache._add_page(symbol, session, normal_minutes(session), session.official_close, False, {})
    assert cache.read("011200", now)[1]["contiguous_completed_30m"] == 108
    now = day
    _, before = cache.read("011200", now)
    assert before["previous_trading_day_ready"] and before["contiguous_completed_30m"] == 0
    assert before["first_blocking_session"] == previous_day.isoformat()
    assert before["remaining_sessions_for_minimum"] == 1

    fake = FakeKisClient(windows)
    monkeypatch.setattr("app.services.kis_reversal_history_cache.time.sleep", lambda _: None)
    monkeypatch.setattr("app.services.kis_reversal_history_cache.MAX_PREFETCH_CALLS", 5)
    assert cache.warm(fake, (), day.date(), closed=lambda: False, priority=("005930",)) == 5
    assert [(symbol, date) for symbol, date, _ in fake.calls] == [
        *[("011200", previous_day)] * 4, ("005930", previous_day),
    ]
    _, ready = cache.read("011200", now)
    assert ready["contiguous_completed_30m"] == 108
    assert ready["last_warmup_batch"]["symbols_maintained"] == ["011200"]
    assert ready["last_warmup_batch"]["runtime_top_five_ready"] == 0
    assert ready["last_symbol_collection"]["verified_sessions_reused"] == 8
    assert ready["last_symbol_collection"]["seconds_to_minimum"] is not None
    assert ready["last_warmup_batch"]["exit_reason"] == "batch_request_limit"

    resumed = KisReversalHistoryCache(cache.path, daily_budget=8, clock=lambda: now)
    _, partial = resumed.read("005930", now)
    cursor = partial["sessions"][0]["next_cursor"]
    assert partial["sessions"][0]["pages"] == 1
    assert resumed.warm(fake, (), day.date(), closed=lambda: False, priority=("005930",)) == 3
    assert fake.calls[5][2].isoformat() == cursor
    assert all(symbol == "005930" and date == previous_day for symbol, date, _ in fake.calls[4:])
    _, ready = resumed.read("005930", now)
    assert ready["contiguous_completed_30m"] == 60
    assert ready["last_warmup_batch"]["newly_ready_symbols"] == ["005930"]
    assert ready["last_warmup_batch"]["exit_reason"] == "daily_budget_exhausted"
    assert ready["daily_request_budget"]["used"] == 8
    assert ready["sessions"][0]["requests"] == 4


def test_saved_runtime_top_five_wins_over_post_filter_ranks_and_respects_cutoff(db_session):
    from app.db.models import QuantABObservation

    cutoff = datetime(2026, 12, 9, 8, tzinfo=KST)
    for run, trigger, created, rank, symbol, top in (
        ("actual", "user_scheduler", cutoff - timedelta(hours=5), 1, "000001", ["011200", "005930"]),
        ("actual", "user_scheduler", cutoff - timedelta(hours=5), 7, "011200", ["011200", "005930"]),
        ("later", "automation_scheduler", cutoff + MINUTE, 1, "000002", ["000002"]),
        ("manual", "manual_kis_preview", cutoff - MINUTE, 1, "000003", ["000003"]),
    ):
        db_session.add(QuantABObservation(
            run_key=run, observation_key=f"{run}:{symbol}", trigger_source=trigger, symbol=symbol, a_rank=rank,
            observed_at=cutoff - timedelta(days=1), created_at=created.astimezone(UTC),
            intraday_snapshot_metadata_json=json.dumps({
                "gpt_shadow": {"a_top_symbols": top, "effective_schedule_snapshot": {"profile_id": 18}},
            }),
        ))
    db_session.commit()
    from sqlalchemy.orm import sessionmaker

    sessions = sessionmaker(bind=db_session.get_bind())
    assert KisGptShadowWorker._prior_top_five(sessions, cutoff) == (("011200", "005930"), ())
    for row in db_session.query(QuantABObservation).filter_by(run_key="actual"):
        row.intraday_snapshot_metadata_json = "{}"
    db_session.commit()
    assert KisGptShadowWorker._prior_top_five(sessions, cutoff) == ((), ("000001",))


def test_minimum_and_target_are_based_on_completed_sessions_with_macd_convergence():
    inputs = scoring_inputs()
    history = inputs["history"]
    assert len(history) == HISTORY_SESSIONS == 9
    assert sum(len(day[30]) for day in history[-5:]) == MIN_HISTORY == 60
    assert sum(len(day[30]) for day in history[-8:]) == 96 < TARGET_HISTORY
    assert sum(len(day[30]) for day in history) == 108 >= TARGET_HISTORY == 100
    minimum = ReversalQuantV3Service().score(**{**inputs, "history": history[-5:]})
    assert minimum["c_v3_coverage"]["historical_30m"] == 60 and minimum["reversal_score_c_v3"] is not None
    sessions = {prior_sessions(OPEN.date() - timedelta(days=offset))[0] for offset in range(40)}
    for trend in (0, -8, 8):
        rng = random.Random(145)
        price = 110_000
        closes = []
        for session in sorted(sessions, key=lambda session: session.regular_open)[-22:]:
            price += rng.gauss(0, 350)
            raw = normal_minutes(session)
            for row in raw:
                previous = price
                price = max(1000, round((price + trend + rng.gauss(0, 28)) / 10) * 10)
                row.update(open=previous, close=price, high=max(previous, price) + 10, low=min(previous, price) - 10)
            frames, _ = inspect_historical_session(raw, session, OPEN)
            closes.extend(row["close"] for row in frames[30])
        reference = macd_histogram(closes)[-1]
        errors = [abs(macd_histogram(closes[-count:])[-1] - reference) for count in (60, 96, 108)]
        assert errors[0] < 25 and errors[1] < 2 and errors[2] < 1


def test_shadow_market_admission_defers_to_production_without_reading_the_transport(monkeypatch):
    settings = SimpleNamespace(kis_enabled=True, kis_base_url="https://example.invalid",
                               kis_read_only_min_interval_seconds=1)
    market = KisShadowMarketData(settings, lambda: closing(SimpleNamespace(close=lambda: None)),
                                 threading.BoundedSemaphore(1))
    monkeypatch.setattr("app.services.kis_gpt_shadow_market_data.KisAuthManager",
                        lambda *_: SimpleNamespace(get_cached_access_token=lambda: "fake"))
    monkeypatch.setattr("app.services.kis_gpt_shadow_market_data.requests.get",
                        lambda *a, **k: pytest.fail("History must defer during a production read"))
    with production_kis_request():
        assert market._get("/history", "fake", {}, float("inf")) == (None, 0)


def test_premarket_shadow_queue_is_nonblocking_and_bounded(monkeypatch):
    from app.config import get_settings

    worker = KisGptShadowWorker(get_settings())
    monkeypatch.setattr(worker.settings, "kis_enabled", True)
    started, release = threading.Event(), threading.Event()
    calls = []

    def blocked(sessions, now):
        calls.append(now)
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(worker, "_premarket", blocked)
    now = OPEN.replace(hour=8)
    try:
        worker.prefetch_premarket(now, None)
        assert started.wait(5)
        worker.prefetch_premarket(now, None)
        # A production-priority request does not need the history worker to finish.
        with production_kis_request():
            assert calls == [now] and not release.is_set()
    finally:
        release.set()
        worker.close()
