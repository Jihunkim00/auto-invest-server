from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace

import httpx
from openai import APIConnectionError, APITimeoutError
import pytest
import requests

from app.brokers import kis_balance_coordination as coordination
from app.brokers.base import KisApiError
from app.brokers.kis_auth_manager import KisAuthManager
from app.brokers.kis_client import KIS_BALANCE_PATH, KisClient
from app.config import get_settings
from app.db.models import PositionExitRetryJob
from app.services.automation_run_diagnostics import capture_run, finish_trace, new_trace, record_preview
from app.services.scheduler_service import AutomationSchedulerService
from app.services import automation_scheduler_service as scheduler_module
from app.services.kis_watchlist_preview_service import KisPreviewGptAdvisor
from app.services.watchlist_snapshot_policy import SnapshotReadBudget, SnapshotReadStopped, snapshot_read_budget


pytestmark = pytest.mark.usefixtures("fake_kis_admin_credentials")
NOW = datetime(2026, 12, 2, 1, tzinfo=UTC)


class FakeKisClient(KisClient):
    def __init__(self, settings=None):
        super().__init__(settings or get_settings())
        self.settings = self.settings.model_copy(update={"kis_read_only_min_interval_seconds": 0.001})

    def build_headers(self, tr_id=None, **kwargs):
        return {"tr_id": tr_id, "authorization": "Bearer test-balance-token"}


def response(code=200, body=None, *, flag=""):
    return SimpleNamespace(status_code=code, json=lambda: body, headers={"tr_cont": flag})


def position(symbol="005930"):
    return {"pdno": symbol, "hldg_qty": "1"}


def test_balance_500_is_sanitized_and_next_http_read_recovers(monkeypatch, caplog):
    client = FakeKisClient()
    replies = iter([
        response(500, {"rt_cd": "1", "msg_cd": "TEST500",
                       "msg1": "Service unavailable 11112222 fake-admin-secret test-balance-token",
                       "access_token": "unrelated-sensitive-payload"}),
        response(body={"rt_cd": "0", "output1": [position()]}),
    ])
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: next(replies))
    with coordination.balance_request_source("held_position_retry", retry_index=2):
        with pytest.raises(KisApiError) as failed:
            client.list_positions()
    details = failed.value.details
    assert details["http_status"] == 500 and details["msg_cd"] == "TEST500"
    assert details["msg1"].startswith("Service unavailable")
    assert details["request_source"] == "held_position_retry" and details["retry_index"] == 2
    assert details["concurrent_requests"] == 1 and details["rate_limit_wait_ms"] >= 0
    assert details["duration_ms"] >= 0 and details["path"] == KIS_BALANCE_PATH
    assert not details.get("kis_rate_limited")
    for secret in ("11112222", "fake-admin-secret", "test-balance-token", "unrelated-sensitive-payload"):
        assert secret not in caplog.text + repr(details)
    assert [item["symbol"] for item in client.list_positions()] == ["005930"]


@pytest.mark.parametrize("finish", ["next_page", "repeated_cursor", "failed_page"])
def test_balance_requires_complete_pagination(monkeypatch, finish):
    client = FakeKisClient()
    calls = []
    first = {"rt_cd": "0", "output1": [], "ctx_area_fk100": "key", "ctx_area_nk100": "cursor"}
    final = {
        "next_page": response(body={"rt_cd": "0", "output1": [position()]}, flag="D"),
        "repeated_cursor": response(body=first, flag="M"),
        "failed_page": response(500, {"msg_cd": "TEST500", "msg1": "Service unavailable"}),
    }[finish]
    replies = iter([response(body=first, flag="M"), final])

    def get(url, *, params, headers, timeout):
        calls.append((params["CTX_AREA_FK100"], params["CTX_AREA_NK100"], headers.get("tr_cont")))
        return next(replies)

    monkeypatch.setattr(requests, "get", get)
    if finish == "next_page":
        assert client.list_positions()[0]["symbol"] == "005930"
    else:
        with pytest.raises(KisApiError):
            client.list_positions()
    assert calls == [("", "", None), ("key", "cursor", "N")]


def test_inflight_balance_coalesces_only_compatible_authenticated_display_reads(monkeypatch):
    waiting = Event()
    joined = Event()
    release = Event()
    calls = []
    monkeypatch.setattr(coordination.logger, "info", lambda message, *args:
                        joined.set() if "coalesced" in message else None)

    def get(url, *, params, headers, timeout):
        calls.append(params["CANO"])
        if len(calls) == 1:
            waiting.set()
            assert release.wait(5)
        return response(body={"rt_cd": "0", "output1": [position()]})

    monkeypatch.setattr(requests, "get", get)

    def read(owner, settings=None):
        with coordination.balance_request_source("admin_dashboard", display_owner=owner):
            return FakeKisClient(settings).list_positions()

    with ThreadPoolExecutor(max_workers=5) as pool:
        leader = pool.submit(read, 1)
        assert waiting.wait(5)
        same = pool.submit(read, 1)
        try:
            assert joined.wait(5)
            assert len(calls) == 1
            other_owner = pool.submit(read, 2)
            other_account = pool.submit(read, 1, get_settings().model_copy(update={"kis_account_no": "33334444"}))
            execution = pool.submit(read, None)
        finally:
            release.set()
        assert leader.result(timeout=5) == same.result(timeout=5)
        assert all(flight.result(timeout=5) for flight in (other_owner, other_account, execution))
        assert len(calls) == 4 and "33334444" in calls
    assert read(1) and len(calls) == 5  # No completed response is reused.


def test_snapshot_budget_accounts_for_auth_and_actual_outbound_request(monkeypatch):
    settings = get_settings()
    client = FakeKisClient()
    auth = KisAuthManager(settings)
    calls = []
    reservations = []

    def reserve():
        if len(reservations) == 2:
            raise SnapshotReadStopped("snapshot_read_budget_exhausted")
        reservations.append(True)

    def post(*args, **kwargs):
        calls.append("token")
        return response(body={"access_token": "fake-token"})

    def get(*args, **kwargs):
        calls.append("read")
        return response(body={"rt_cd": "0", "output1": []})

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(client, "build_headers", lambda *args, **kwargs: (
        auth._post_auth_json("/oauth2/tokenP", {}, "access_token"), {"tr_id": "TTTC8434R"},
    )[1])
    budget = SnapshotReadBudget(checkpoint=lambda: None, reserve=reserve, wait=lambda seconds: None,
                                min_interval=0)
    with snapshot_read_budget(budget):
        assert client.list_positions() == []
        with pytest.raises(SnapshotReadStopped, match="snapshot_read_budget_exhausted"):
            client.list_positions()
    assert calls == ["token", "read"]
    assert budget.requests == {"token": 1, "read": 1}


def test_exhausted_position_retry_can_recover_with_fresh_snapshot(db_session, monkeypatch):
    scheduler = AutomationSchedulerService()
    client = FakeKisClient()
    profile = {"id": 145, "profile_key": "pr145"}
    monkeypatch.setattr(scheduler_module, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(scheduler.automation_profiles, "selected_profile_schedule", lambda *args, **kwargs: {
        "status": "active", "profile": profile,
    })
    replies = iter([
        response(body={"rt_cd": "0", "output1": [position()]}),
        response(500, {"msg_cd": "TEST500"}),
        response(body={"rt_cd": "0", "output1": [position()]}),
    ])
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: next(replies))
    failure_time = NOW + timedelta(seconds=10)
    assert scheduler._load_position_exit_positions(client, now=NOW, force_refresh=True)
    with pytest.raises(KisApiError) as failure:
        scheduler._load_position_exit_positions(client, now=failure_time, force_refresh=True)
    assert scheduler._fresh_position_exit_snapshot(client, now=failure_time) is None
    result = scheduler._position_snapshot_failure_result(
        db_session, profile=profile, profile_id=145, profile_key="pr145", scheduler_slot="monitor",
        now=failure_time, error=failure.value,
    )
    assert result["position_state_known"] is False and result["buy_execution_allowed"] is False
    dupe = scheduler._position_snapshot_failure_result(
        db_session, profile=profile, profile_id=145, profile_key="pr145", scheduler_slot="other",
        now=failure_time, error=failure.value,
    )
    assert dupe["retry"]["exit_cycle_key"] == result["retry"]["exit_cycle_key"]
    assert scheduler._position_exit_retry_runtime_status(now=failure_time)["position_monitoring_status"] == "retrying"
    job = db_session.query(PositionExitRetryJob).one()
    for index in range(1, 4):
        retry_time = failure_time + timedelta(minutes=index)
        scheduler._finish_position_exit_retry_job(
            db_session, job, {"block_reason": "positions_unavailable", "safety": {
                "read_failure": result["read_failure"].copy(),
            }}, now=retry_time, retry_index=index,
        )
    status = scheduler._position_exit_retry_runtime_status(now=retry_time)
    assert status["position_monitoring_status"] == "retry_exhausted"
    assert status["last_successful_account_read_at"] == NOW.isoformat()
    assert status["last_verified_account_snapshot_age_seconds"] == 190
    fresh_time = retry_time + timedelta(seconds=20)
    assert scheduler._load_position_exit_positions(client, now=fresh_time, force_refresh=True)
    assert scheduler._position_exit_retry_runtime_status(now=fresh_time)["position_monitoring_status"] == "recovered"
    assert job.status == "exhausted"
    coordination.invalidate_display_balance(scheduler_module.kis_client_cache_scope(client))
    assert scheduler._fresh_position_exit_snapshot(client, now=fresh_time) is None


def test_scheduler_first_tick_reason_does_not_hide_later_stall(monkeypatch):
    scheduler = AutomationSchedulerService()
    monkeypatch.setattr(scheduler, "is_running", lambda: True)
    scheduler._last_heartbeat_at = NOW
    assert scheduler.scheduler_health(now=NOW)["scheduler_health_reason"] == "awaiting_first_completed_tick"
    scheduler._last_tick_at = NOW
    assert scheduler.scheduler_health(now=NOW)["scheduler_health_status"] == "healthy"
    assert scheduler.scheduler_health(now=NOW + timedelta(seconds=91))["scheduler_health_status"] == "stalled"


@pytest.mark.parametrize("outcome, expected", [
    ("timeout", "gpt_request_timeout"),
    ("transport", "gpt_transport_failure"),
    ("invalid", "gpt_invalid_structured_output"),
    ("missing", "gpt_missing_required_scores"),
])
def test_gpt_completion_diagnostics_distinguish_actual_failures(outcome, expected):
    def create(**kwargs):
        request = httpx.Request("POST", "https://api.openai.com/v1/responses")
        if outcome == "timeout":
            raise APITimeoutError(request)
        if outcome == "transport":
            raise APIConnectionError(request=request)
        text = "invalid structured output" if outcome == "invalid" else '{"ai_buy_score": 65}'
        return SimpleNamespace(output_text=text, usage=None)

    advisor = KisPreviewGptAdvisor(client=SimpleNamespace(responses=SimpleNamespace(create=create)))
    gpt = advisor.analyze(symbol="005930", name="Test", current_price=50000, indicator_status="ok",
                          indicator_payload={}, market_session={}, reference_sources=[])
    assert gpt.gpt_completion_reason == expected
    trace = new_trace(owner_user_id=None, scheduler_slot="10:00", now_provider=lambda: NOW)
    with capture_run(trace):
        record_preview({"gpt_attempted_count": 1, "items": [
            {"selected_by_a_top5": True, "symbol": "005930", "quant_c_status": "analyzed",
             "quant_c_score": 70, "gpt_analysis_status": gpt.gpt_analysis_status,
             "gpt_used": gpt.gpt_used, "gpt_completion_reason": expected},
        ]})
        finish_trace(trace, {"status": "blocked", "reason": "no_gpt_completed_execution_candidate"})
    assert trace["gpt_completion"]["candidate_reasons"] == {"005930": expected}
    assert trace["first_blocked_gate"]["reason_code"] == expected
