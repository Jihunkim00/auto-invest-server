from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from app.brokers import kis_request_coordinator as pacing
from app.brokers.base import KisApiError
from app.brokers.kis_balance_coordination import (
    balance_request_source, invalidate_display_balance, read_display_snapshot,
)
from app.brokers.kis_request_diagnostics import tracked_kis_call


class ManualClock:
    seconds = 100.0

    def __call__(self):
        return self.seconds

    def advance(self, duration):
        self.seconds += duration


class FakeResponse:
    def __init__(self, code=None, *, status=200, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.payload = {"rt_cd": "1", "msg_cd": code} if code else {"rt_cd": "0"}

    def json(self):
        return self.payload


def call(send, endpoint="inquire-balance", *, account="admin", key="fake-key", env="live", **kwargs):
    return tracked_kis_call(send, f"https://example.invalid/{endpoint}", account=account,
                            app_key=key, environment=env, timeout=10, **kwargs)


@pytest.fixture
def virtual_policy(monkeypatch):
    clock = ManualClock()
    gate = pacing.KisRequestCoordinator(pacing.RequestPolicy(), clock=clock, sleep=clock.advance,
                                        wait=clock.advance, jitter=lambda *_: 0)
    monkeypatch.setattr(pacing, "coordinator", gate)
    return clock, gate


def test_shared_credential_and_ledger_pacing_preserve_independent_environments(virtual_policy):
    clock, gate = virtual_policy
    calls = []

    def send(url, **_):
        calls.append((url.rsplit("/", 1)[-1], clock()))
        return FakeResponse()

    call(send, "inquire-price", env="real")
    call(send, "inquire-balance", account="user:12")
    call(send, "inquire-psbl-rvsecncl", key="other", account="user:13")
    call(send, "inquire-daily-ccld", key="other", env="paper", account="user:13")
    call(send, "inquire-psbl-order", key="other", env="demo", account="user:13")
    assert [at - calls[0][1] for _, at in calls] == pytest.approx([0, 1, 2.2, 2.2, 3.4])
    assert max(event["queue_wait_ms"] for event in gate.diagnostics()["recent_dispatches_and_failures"]) == 1200


def test_rate_limit_retry_budget_and_shared_cooldown_respect_retry_after(virtual_policy):
    clock, gate = virtual_policy
    responses = iter([FakeResponse("EGW00215", status=500, headers={"Retry-After": "3"}),
                      FakeResponse("EGW00215", status=500), FakeResponse(), FakeResponse("EGW00215", status=500)])
    dispatched = []

    def send(*_, **__):
        dispatched.append(clock())
        return next(responses)

    with gate.display_read(), balance_request_source("user_dashboard", display_owner=2):
        assert call(send, account="user:2").status_code == 200
        assert call(send, "inquire-psbl-rvsecncl", account="user:2").status_code == 500
    assert [at - dispatched[0] for at in dispatched] == pytest.approx([0, 3, 7, 8.2])
    with balance_request_source("sell_submit_verification", slot="13:45"):
        call(lambda *_a, **_k: dispatched.append(clock()) or FakeResponse(), key="different")
    assert dispatched[-1] - dispatched[-2] == pytest.approx(2)
    assert gate.diagnostics()["counts"] == {
        "logical_display_reads": 1, "logical_ledger_reads": 3, "ledger_rate_limit": 3, "ledger_cooldowns": 3,
        "display_read_retries": 2, "display_retry_exhausted": 1,
    }


@pytest.mark.parametrize(("code", "status", "category"), [
    ("EGW00215", 500, "ledger_rate_limit"), ("EGW00201", 500, "credential_rate_limit"),
    ("EGW00123", 500, "token_expired"), ("EGW00133", 403, "token_issue_limit"),
    (None, 429, "http_429"), (None, 503, "http_5xx"), (None, 400, "invalid_request"),
    (None, 403, "authentication"), (None, 408, "timeout"),
])
def test_provider_classification(code, status, category):
    assert pacing.classify_kis_failure(status=status, payload={"msg_cd": code}).kind == category


def test_priority_and_queue_limit_with_slow_inflight_display_and_immediate_mutation(monkeypatch):
    policy = replace(pacing.RequestPolicy(), ledger_interval=0, live_rest_interval=0,
                     read_interval=0, queue_limit=4)
    gate = pacing.KisRequestCoordinator(policy)
    monkeypatch.setattr(pacing, "coordinator", gate)
    first, release = Event(), Event()
    sent = []

    def request(label, source, endpoint="inquire-balance"):
        def send(_, timeout):
            sent.append(label)
            if label == "inflight":
                assert timeout <= 3
                first.set()
                assert release.wait(5)
            return FakeResponse()

        with balance_request_source(source, slot="12:20"):
            return call(send, endpoint, account="user:2" if label == "queued" else "admin")

    def wait_depth(depth):
        with gate.condition:
            assert gate.condition.wait_for(lambda: len(gate.pending) == depth, 5)

    with ThreadPoolExecutor(max_workers=4) as pool:
        inflight = pool.submit(request, "inflight", "user_dashboard")
        try:
            assert first.wait(5)
            queued = pool.submit(request, "queued", "user_dashboard")
            wait_depth(1)
            urgent = pool.submit(request, "protect", "sell_submit_verification", "inquire-psbl-order")
            wait_depth(2)
            with pytest.raises(pacing.KisRequestDeferred, match="request_queue_full"):
                request("excess", "user_dashboard")
            with pytest.raises(pacing.KisRequestDeferred, match="research_deferred"):
                call(lambda *_a, **_k: pytest.fail("research dispatched"), "inquire-time-dailychartprice", research=True)
            request("mutate", "sell_submit_verification", "order-cash")
        finally:
            release.set()
        for task in (inflight, queued, urgent):
            assert task.result(timeout=5).status_code == 200
    assert sent == ["inflight", "mutate", "protect", "queued"]
    stats = gate.diagnostics()
    assert stats["peaks"]["active_ledger_reads"] == 1
    assert stats["counts"]["mutation_pacing_exempt"] == 1
    assert stats["recent_dispatches_and_failures"][-2]["scheduler_slot"] == "12:20"


def test_unavailable_deadline_and_permanent_failure_do_not_retry(virtual_policy):
    clock, gate = virtual_policy
    for code, status in (("EGW00215", 500), (None, 403)):
        count = 0

        def send(*_, **__):
            nonlocal count
            count += 1
            return FakeResponse(code, status=status, headers={"Retry-After": "40"})

        with gate.display_read():
            assert call(send, env="paper" if status == 500 else "live").status_code == status
        assert count == 1
    with pytest.raises(pacing.KisRequestDeferred, match="request_deadline_exceeded"):
        call(lambda *_a, **_k: pytest.fail("dispatch inside cooldown"), env="paper", operation_remaining=1)
    assert clock() == pytest.approx(101)


def test_display_fallback_scope_expiry_and_mutation_generation(virtual_policy):
    clock, gate = virtual_policy
    scope = "opaque-fixture-account"

    def record(cash):
        return {"cash": cash, "positions": [{"symbol": "005930", "qty": cash}]}

    def failure():
        raise KisApiError("fixture failed", details={"http_status": 500, "msg_cd": "EGW00215"})

    def display(owner, reader):
        with balance_request_source("user_dashboard", display_owner=owner):
            return read_display_snapshot(scope, "fixture", reader)

    saved, fresh = display(1, lambda: record(10))
    assert fresh["data_status"] == "fresh" and fresh["execution_usable"] is False
    saved["positions"][0]["qty"] = 999
    assert display(1, lambda: pytest.fail("fresh display refetched"))[0] == record(10)
    assert display(2, failure)[0] is None
    clock.advance(11)
    stale, metadata = display(1, failure)
    assert stale == record(10) and metadata["data_status"] == "stale"
    assert metadata["last_success_at"] == fresh["last_success_at"]
    assert metadata["provider_error_code"] == "EGW00215"
    clock.advance(120)
    assert display(1, failure)[0] is None

    ready, release = Event(), Event()

    def delayed():
        ready.set()
        assert release.wait(5)
        return record(10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        old = pool.submit(display, 1, delayed)
        try:
            assert ready.wait(5)
            invalidate_display_balance(scope)
            assert display(1, lambda: record(20))[0] == record(20)
        finally:
            release.set()
        assert old.result(timeout=5)[0] is None
    assert display(1, lambda: pytest.fail("new snapshot was replaced"))[0] == record(20)
    assert gate.diagnostics()["counts"]["stale_display_fallbacks"] == 1


def test_concurrent_credential_aliases_share_authentication_flight(monkeypatch):
    gate = pacing.KisRequestCoordinator(replace(pacing.RequestPolicy(), live_rest_interval=0))
    monkeypatch.setattr(pacing, "coordinator", gate)
    entered, joined, release = Event(), Event(), Event()
    dispatched = []
    count = gate.count

    def observe(event):
        count(event)
        if event == "authentication_single_flight_suppressed":
            joined.set()

    monkeypatch.setattr(gate, "count", observe)

    def send(*_, **__):
        dispatched.append(1)
        entered.set()
        assert release.wait(5)
        return FakeResponse()

    with ThreadPoolExecutor(max_workers=2) as pool:
        leader = pool.submit(call, send, "tokenP", data='{"grant_type": "fixture"}')
        try:
            assert entered.wait(5)
            follower = pool.submit(call, send, "tokenP", account="user:13", data='{"grant_type": "fixture"}')
            assert joined.wait(5)
        finally:
            release.set()
        assert leader.result(timeout=5).status_code == follower.result(timeout=5).status_code == 200
    assert dispatched == [1]
