"""Process-local admission for KIS REST calls in one canonical backend worker."""
from __future__ import annotations

from collections import Counter, OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import math
import random
from threading import Condition, Lock
import time
from weakref import WeakValueDictionary

import requests

from app.config import get_settings


LEDGER = frozenset({"balance", "open_orders", "order_executions", "order_capacity"})
MUTATIONS = frozenset({"order_submit", "order_amend_cancel"})
PRIORITIES = {
    "sell_submit_verification": 0, "buy_submit_verification": 0, "order_sync": 0,
    "admin_account_reconciliation": 0, "order_validation": 0,
    "held_position_monitor": 1, "held_position_retry": 1, "admin_scheduled_exit": 1,
    "admin_regular_guarded_exit": 1, "user_scheduler": 1, "user_scheduler_retry": 1,
    "admin_entry_scan": 2, "admin_entry_positions": 2, "user_entry_scan": 2,
    "login_account_refresh": 3, "admin_dashboard": 4, "user_dashboard": 4,
    "execution_history": 4, "credential_validation": 4, "shadow_market_data": 5,
}

_display_read = ContextVar("kis_display_read_budget", default=None)


class KisRequestDeferred(requests.exceptions.Timeout):
    """A request stopped locally before the transport started."""


@dataclass(frozen=True)
class RequestPolicy:
    ledger_concurrency: int = 1
    ledger_interval: float = 1.2
    live_rest_interval: float = .15
    paper_rest_interval: float = 1.2
    read_interval: float = 1.0
    queue_limit: int = 48
    optional_timeout: float = 3.0
    display_deadline: float = 15.0
    ledger_retry_limit: int = 2
    retry_base: float = 2.0
    retry_jitter: float = .25
    ledger_cooldown: float = 2.0
    credential_cooldown: float = 1.2

    @classmethod
    def configured(cls):
        settings = get_settings()
        return cls(
            ledger_concurrency=max(1, min(5, settings.kis_ledger_read_concurrency)),
            ledger_interval=max(0, settings.kis_ledger_read_min_interval_seconds),
            live_rest_interval=max(0, settings.kis_live_rest_min_interval_seconds),
            paper_rest_interval=max(0, settings.kis_paper_rest_min_interval_seconds),
            read_interval=max(0, settings.kis_read_only_min_interval_seconds or 1.0),
            queue_limit=max(4, min(128, settings.kis_request_queue_limit)),
            optional_timeout=max(.1, settings.kis_optional_request_timeout_seconds),
            display_deadline=max(.1, settings.kis_display_read_deadline_seconds),
            ledger_retry_limit=max(0, min(2, settings.kis_display_ledger_retry_limit)),
            retry_base=max(0, settings.kis_ledger_retry_base_seconds),
            retry_jitter=max(0, min(1, settings.kis_ledger_retry_jitter_seconds)),
            ledger_cooldown=max(0, settings.kis_ledger_cooldown_seconds),
            credential_cooldown=max(0, settings.kis_read_only_rate_limit_retry_seconds or 1.2),
        )


def request_environment(value):
    raw = str(value).strip().lower()
    if raw in {"live", "real", "prod"}:
        return "live"
    if raw in {"paper", "vps", "demo", "mock"}:
        return "paper"
    return "unknown"


@dataclass
class DisplayRead:
    deadline: float
    retries: int = 0


@dataclass(eq=False)
class Ticket:
    credential: str | None
    account: str
    environment: str
    priority: int
    ledger: bool
    interval: float
    entered: float
    dispatch: float | None = None
    source: str = "account_client"
    operation: str | None = None
    slot: str | None = None


@dataclass(frozen=True)
class Failure:
    kind: str
    retry_after: float = 0.0

    @property
    def retryable(self):
        return self.kind in {"ledger_rate_limit", "credential_rate_limit", "http_429",
                             "timeout", "connection_error", "http_5xx"}


def classify_kis_failure(*, status=None, payload=None, headers=None, exception=None):
    if exception is not None:
        if isinstance(exception, (requests.Timeout, TimeoutError)):
            return Failure("timeout")
        if isinstance(exception, (requests.ConnectionError, ConnectionError)):
            return Failure("connection_error")
        return Failure("transport_error")
    payload = payload if isinstance(payload, dict) else {}
    code = payload.get("msg_cd") or payload.get("error_code")
    retry_after = 0.0
    for name, value in (headers or {}).items():
        if name.lower() == "retry-after":
            try:
                retry_after = float(value)
            except (ValueError, TypeError):
                try:
                    at = parsedate_to_datetime(value)
                    retry_after = (at - datetime.now(UTC)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    pass
            break
    retry_after = max(0, retry_after) if math.isfinite(retry_after) else 0.0
    if code == "EGW00215":
        return Failure("ledger_rate_limit", retry_after)
    if code == "EGW00201":
        return Failure("credential_rate_limit", retry_after)
    if code == "EGW00133":
        return Failure("token_issue_limit", retry_after)
    if code in ("EGW00121", "EGW00123", "EGW00124"):
        return Failure("token_expired")
    if status == 429:
        return Failure("http_429", retry_after)
    if status in {401, 403}:
        return Failure("authentication")
    if status == 408:
        return Failure("timeout", retry_after)
    if status is not None and status >= 500:
        return Failure("http_5xx", retry_after)
    if status is not None and status >= 400:
        return Failure("invalid_request")
    if payload.get("rt_cd") not in (None, "0", 0) or payload.get("error_code"):
        return Failure("provider_rejection")
    return None


# Issuance locks share the application credential namespace. Each existing
# token manager still owns its account-specific token and expiry checks.
_token_locks = WeakValueDictionary()
_token_locks_guard = Lock()


def kis_token_lock(credential):
    with _token_locks_guard:
        lock = _token_locks.get(credential)
        if lock is None:
            lock = Lock()
            _token_locks[credential] = lock
        return lock


class KisRequestCoordinator:
    def __init__(self, policy=None, *, clock=time.monotonic, sleep=time.sleep, wait=None, jitter=random.uniform):
        self._policy = policy
        self.clock, self.sleep, self.jitter = clock, sleep, jitter
        self.condition = Condition()
        self.wait = wait or self.condition.wait
        self.pending = []
        self.credential_starts = OrderedDict()
        self.ledger_starts = {}
        self.ledger_active = Counter()
        self.credential_cooldown = OrderedDict()
        self.ledger_cooldown = {}
        self.last_served = OrderedDict()
        self.counts = Counter()
        self.events = deque(maxlen=256)
        self.peaks = Counter()
        self._sequence = 0
        self._starts = deque()

    @property
    def policy(self):
        return self._policy or RequestPolicy.configured()

    @contextmanager
    def display_read(self):
        if _display_read.get() is not None:
            yield
            return
        token = _display_read.set(DisplayRead(self.clock() + self.policy.display_deadline))
        self.count("logical_display_reads")
        try:
            yield
        finally:
            _display_read.reset(token)

    def display_remaining(self):
        operation = _display_read.get()
        return None if operation is None else max(0, operation.deadline - self.clock())

    def count(self, event):
        with self.condition:
            self.counts[event] += 1

    def diagnostics(self):
        with self.condition:
            return {"counts": dict(self.counts), "queue_depth": len(self.pending),
                    "active_ledger_reads": dict(self.ledger_active), "peaks": dict(self.peaks),
                    "recent_dispatches_and_failures": list(self.events)}

    @staticmethod
    def _remember(mapping, key, value):
        mapping[key] = value
        mapping.move_to_end(key)
        if len(mapping) > 512:
            mapping.popitem(last=False)

    def _ready_at(self, ticket, policy):
        credential = (ticket.environment, ticket.credential)
        ready = max(
            self.credential_starts.get(credential, -math.inf) + ticket.interval,
            self.credential_cooldown.get(credential, -math.inf),
        )
        if ticket.ledger:
            if self.ledger_active[ticket.environment] >= policy.ledger_concurrency:
                return math.inf
            ready = max(ready, self.ledger_starts.get(ticket.environment, -math.inf) + policy.ledger_interval,
                        self.ledger_cooldown.get(ticket.environment, -math.inf))
        return ready

    def _order(self, ticket, now):
        priority = ticket.priority if ticket.priority < 2 else max(2, ticket.priority - int((now - ticket.entered) / 5))
        return priority, self.last_served.get((ticket.priority, ticket.account), -1), ticket.entered

    def _started(self, ticket, now):
        ticket.dispatch = now
        self._remember(self.credential_starts, (ticket.environment, ticket.credential), now)
        if ticket.ledger:
            self.ledger_starts[ticket.environment] = now
            self.ledger_active[ticket.environment] += 1
            self.peaks["active_ledger_reads"] = max(self.peaks["active_ledger_reads"],
                                                    sum(self.ledger_active.values()))
        self._sequence += 1
        self._remember(self.last_served, (ticket.priority, ticket.account), self._sequence)
        self._starts.append(now)
        while self._starts and self._starts[0] <= now - 1:
            self._starts.popleft()
        self.peaks["physical_requests_per_second"] = max(self.peaks["physical_requests_per_second"], len(self._starts))

    def _reject(self, reason):
        self.counts[reason] += 1
        raise KisRequestDeferred(reason)

    @contextmanager
    def admit(self, ticket, *, deadline, research, mutation, check_active):
        policy = self.policy
        with self.condition:
            if mutation:
                # Mutations have already passed freshness/idempotency guards.
                # Account validation must never age in a coordinator queue.
                self._started(ticket, self.clock())
                self.counts["mutation_pacing_exempt"] += 1
                self.condition.notify_all()
            else:
                if research and (any(other.priority < 5 for other in self.pending)
                                 or self.ledger_cooldown.get(ticket.environment, 0) > self.clock()):
                    self._reject("research_deferred")
                limit = policy.queue_limit if ticket.priority <= 1 else policy.queue_limit - 2
                if len(self.pending) >= limit:
                    self._reject("request_queue_full")
                self.pending.append(ticket)
                self.peaks["queue_depth"] = max(self.peaks["queue_depth"], len(self.pending))
                self.condition.notify_all()
                try:
                    while True:
                        check_active()
                        now = self.clock()
                        if now >= deadline:
                            self._reject("request_deadline_exceeded")
                        ready = self._ready_at(ticket, policy)
                        eligible = (other for other in self.pending if self._ready_at(other, policy) <= now)
                        if ready <= now and min(eligible, key=lambda other: self._order(other, now)) is ticket:
                            self._started(ticket, now)
                            break
                        if research:
                            self._reject("research_deferred")
                        wake_in = ready - now if ready > now else .10
                        self.wait(min(deadline - now, .10, wake_in))
                finally:
                    self.pending.remove(ticket)
                    self.condition.notify_all()
        try:
            yield ticket
        finally:
            if ticket.ledger:
                with self.condition:
                    self.ledger_active[ticket.environment] -= 1
                    self.condition.notify_all()

    def completed(self, ticket, *, endpoint, failure):
        now = self.clock()
        policy = self.policy
        with self.condition:
            if failure is not None:
                self.counts[failure.kind] += 1
                if failure.kind == "ledger_rate_limit" or (ticket.ledger and failure.kind == "http_429"):
                    until = now + max(policy.ledger_cooldown, failure.retry_after)
                    self.ledger_cooldown[ticket.environment] = max(until, self.ledger_cooldown.get(ticket.environment, 0))
                    self.counts["ledger_cooldowns"] += 1
                elif failure.kind in {"credential_rate_limit", "http_429", "token_issue_limit"}:
                    key = (ticket.environment, ticket.credential)
                    until = now + max(policy.credential_cooldown, failure.retry_after)
                    self._remember(self.credential_cooldown, key, max(until, self.credential_cooldown.get(key, 0)))
                    self.counts["credential_cooldowns"] += 1
            self.events.append({
                "endpoint": endpoint, "account_scope": ticket.account, "credential_scope": ticket.credential,
                "environment": ticket.environment, "priority": ticket.priority,
                "source": ticket.source, "operation_id": ticket.operation, "scheduler_slot": ticket.slot,
                "workload": "research" if ticket.priority == 5 else "production",
                "admission_monotonic": round(ticket.entered, 3), "dispatch_monotonic": round(ticket.dispatch, 3),
                "complete_monotonic": round(now, 3),
                "queue_wait_ms": round((ticket.dispatch - ticket.entered) * 1000, 1),
                "duration_ms": round((now - ticket.dispatch) * 1000, 1),
                "failure": failure.kind if failure else None,
                "starts_last_second": sum(at > now - 1 for at in self._starts),
            })

    def retry_display_read(self, failure, deadline):
        operation = _display_read.get()
        if operation is None or failure is None or not failure.retryable:
            return False
        policy = self.policy
        delay = max(failure.retry_after,
                    policy.retry_base * (2 ** operation.retries) + self.jitter(0, policy.retry_jitter))
        if operation.retries >= policy.ledger_retry_limit or self.clock() + delay >= deadline:
            self.count("display_retry_exhausted")
            return False
        operation.retries += 1
        self.count("display_read_retries")
        self.sleep(delay)
        return True


coordinator = KisRequestCoordinator()
