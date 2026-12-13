"""In-flight coordination and diagnostics for domestic balance reads."""

from collections import OrderedDict
from concurrent.futures import Future, TimeoutError as FlightTimeout
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time

from app.services.kis_payload_sanitizer import sanitize_kis_text


logger = logging.getLogger(__name__)
_request = ContextVar("kis_balance_request", default=("account_client", 0, None, None, None))
_lock = threading.Lock()
_flights = {}
_active = {}
_order_revisions = {}
_diagnostic_key = secrets.token_bytes(32)
_display = OrderedDict()
_display_meta = ContextVar("kis_display_metadata", default=None)


def current_request_source():
    return _request.get()[0]


def current_request_retry_index():
    return _request.get()[1]


def current_request_lineage():
    return _request.get()[3:5]


@contextmanager
def balance_request_source(source, *, retry_index=None, display_owner=None, operation=None, slot=None):
    _, inherited_retry, _, parent, inherited_slot = _request.get()
    # Operation keys can contain legacy identifiers. Log only their digest.
    operation_id = _scope_label(str(operation)) if operation is not None else parent or secrets.token_hex(8)
    safe_slot = str(slot) if slot is not None and re.fullmatch(
        r'(?:[0-2]\d:[0-5]\d|position_exit_\d{8}_\d{4})', str(slot),
    ) else inherited_slot
    token = _request.set((source, inherited_retry if retry_index is None else retry_index,
                          display_owner, operation_id, safe_slot))
    try:
        yield
    finally:
        _request.reset(token)


@contextmanager
def balance_request_operation():
    """Group pages and a token retry even for a caller with only the default source."""
    source, retry_index, owner, parent, slot = _request.get()
    token = _request.set((source, retry_index, owner, parent or secrets.token_hex(8), slot))
    try:
        yield
    finally:
        _request.reset(token)


def share_display_balance(scope, compatibility, read):
    source, _, owner, operation_id, _ = _request.get()
    if scope is None or owner is None:
        return read()
    key = (scope, owner, compatibility)
    with _lock:
        flight = _flights.get(key)
        leader = flight is None
        if leader:
            flight = _flights[key] = Future()
    if not leader:
        logger.info("KIS balance read coalesced scope=%s source=%s operation_id=%s",
                    _scope_label(scope), source, operation_id)
        from app.brokers import kis_request_coordinator as pacing
        pacing.coordinator.count("display_single_flight_suppressed")
        try:
            return deepcopy(flight.result(timeout=pacing.coordinator.policy.display_deadline))
        except FlightTimeout as exc:
            raise pacing.KisRequestDeferred("request_deadline_exceeded") from exc
    try:
        result = read()
        shared_result = deepcopy(result)
    except BaseException as exc:
        _remove_flight(key, flight)
        flight.set_exception(exc)
        raise
    else:
        _remove_flight(key, flight)
        flight.set_result(shared_result)
        return result


@contextmanager
def display_response_metadata():
    metadata = {}
    token = _display_meta.set(metadata)
    try:
        yield metadata
    finally:
        _display_meta.reset(token)


def capture_display_metadata(metadata):
    target = _display_meta.get()
    if target is not None:
        target.update(metadata)


def display_metadata_requested():
    return _display_meta.get() is not None and _request.get()[2] is not None


def read_display_snapshot(scope, compatibility, read):
    """Share only verified display results within an authorized account scope."""
    from app.brokers import kis_request_coordinator as pacing
    from app.config import get_settings

    owner = _request.get()[2]
    if scope is None or owner is None:
        return read(), {}
    gate = pacing.coordinator
    gate.count("logical_display_accesses")
    settings = get_settings()
    fresh_ttl = max(0, settings.kis_display_fresh_ttl_seconds)
    stale_limit = min(120, max(0, settings.kis_display_stale_limit_seconds))
    key = (scope, owner, ("display", compatibility))
    now = gate.clock()
    with _lock:
        prior = _display.get(key)
        if prior and now - prior[0] <= min(fresh_ttl, stale_limit):
            _display.move_to_end(key)
            hit = prior
        else:
            hit = None
            revision = _order_revisions.get(scope, 0)
            flight = _flights.get(key)
            leader = flight is None
            if leader:
                flight = _flights[key] = Future()
    if hit:
        gate.count("display_cache_hits")
        return deepcopy(hit[2]), _display_metadata("fresh", hit, now)
    if not leader:
        gate.count("display_single_flight_suppressed")
        try:
            return deepcopy(flight.result(timeout=gate.policy.display_deadline))
        except FlightTimeout:
            gate.count("unknown_display_states")
            return None, _display_metadata("unavailable", None, gate.clock(), in_progress=True)

    try:
        with gate.display_read():
            value = read()
        now = gate.clock()
        completed = (now, datetime.now(UTC).isoformat(), deepcopy(value))
        with _lock:
            current = _order_revisions.get(scope, 0) == revision
            if current:
                _display[key] = completed
                _display.move_to_end(key)
                if len(_display) > 128:
                    _display.popitem(last=False)
        result = (value, _display_metadata("fresh", completed, now)) if current else (
            None, _display_metadata("unavailable", None, now),
        )
    except BaseException as exc:
        failure = _temporary_display_failure(exc)
        if failure is None:
            _remove_flight(key, flight)
            flight.set_exception(exc)
            raise
        now = gate.clock()
        with _lock:
            current = _order_revisions.get(scope, 0) == revision
        usable = prior if current and prior and now - prior[0] <= stale_limit else None
        gate.count("stale_display_fallbacks" if usable else "unknown_display_states")
        result = (deepcopy(usable[2]) if usable else None,
                  _display_metadata("stale" if usable else "unavailable", usable, now, failure=failure))
    _remove_flight(key, flight)
    flight.set_result(deepcopy(result))
    return result


def _display_metadata(status, entry, now, *, in_progress=False, failure=None):
    code, retry_after = failure or (None, None)
    return {
        "data_status": status, "execution_usable": False,
        "last_success_at": entry[1] if entry else None,
        "snapshot_age_seconds": round(max(0, now - entry[0]), 2) if entry else None,
        "refresh_in_progress": in_progress, "provider_error_code": code,
        "retry_after_seconds": retry_after,
    }


def _temporary_display_failure(exc):
    from app.brokers.kis_request_coordinator import KisRequestDeferred, classify_kis_failure

    code, delay = None, None
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        details = getattr(exc, "details", {}) or {}
        status = details.get("http_status")
        status = status if isinstance(status, int) else None
        code = details.get("msg_cd") if details.get("msg_cd") in {"EGW00201", "EGW00215"} else code
        delay = details.get("retry_after_seconds", delay)
        failure = classify_kis_failure(status=status, payload={"msg_cd": code})
        if ((failure and failure.retryable) or isinstance(exc, KisRequestDeferred)
                or details.get("error_type") == "incomplete_snapshot"
                or classify_kis_failure(exception=exc).retryable):
            return code, delay if isinstance(delay, (int, float)) and 0 <= delay <= 86400 else None
        exc = exc.__cause__ or exc.__context__
    return None


def _remove_flight(key, flight):
    with _lock:
        if _flights.get(key) is flight:
            del _flights[key]


def invalidate_display_balance(scope):
    if scope is None:
        return
    with _lock:
        _invalidate_scope(scope)


def invalidate_owner_display(owner):
    with _lock:
        for scope in {key[0] for key in (*_display, *_flights) if key[1] == owner}:
            _invalidate_scope(scope)


def _invalidate_scope(scope):
    _order_revisions[scope] = _order_revisions.get(scope, 0) + 1
    for entries in (_flights, _display):
        for key in [key for key in entries if key[0] == scope]:
            del entries[key]


def balance_order_revision(scope):
    with _lock:
        return _order_revisions.get(scope, 0)


def _scope_label(scope):
    if scope is None:
        return None
    return hmac.new(_diagnostic_key, scope.encode(), hashlib.sha256).hexdigest()[:16]


def safe_balance_response_fields(payload, *, sensitive=()):
    if not isinstance(payload, dict):
        return {}
    code = sanitize_kis_text(str(payload.get("msg_cd") or "").strip(), known_secrets=sensitive)
    rt_cd = str(payload.get("rt_cd") or "").strip()
    message = sanitize_kis_text(str(payload.get("msg1") or ""), known_secrets=sensitive)
    # Free-form broker text may contain an unrelated account or credential.
    message = re.sub(r"\b(?:\d{8,}|\d{4}[- ]\d{4})(?:[- ]\d{2})?\b|\b[A-Za-z0-9_./+=-]{24,}\b",
                     "***", message)
    return {
        "msg_cd": code if re.fullmatch(r"[A-Z0-9]{1,12}", code) and not code.isdigit() else None,
        "rt_cd": rt_cd if re.fullmatch(r"\d{1,3}", rt_cd) else None,
        "msg1": " ".join(message.split())[:200] or None,
    }


@contextmanager
def observe_balance_request(scope, *, environment=None, rate_wait_seconds=0, token_retry_index=0, continuation=False):
    source, retry_index, _, operation_id, slot = _request.get()
    request_id = secrets.token_hex(8)
    details = {
        "read_operation": "balance",
        "provider": "kis",
        "endpoint": "domestic-stock/inquire-balance",
        "environment": environment if environment in {"live", "paper"} else None,
        "request_source": source,
        "request_id": request_id,
        "operation_id": operation_id or request_id,
        "scheduler_slot": slot,
        "continuation": bool(continuation),
        "account_scope": _scope_label(scope),
        "concurrent_requests": None,
        "rate_limit_wait_ms": round(rate_wait_seconds * 1000, 1),
        "retry_index": retry_index,
        "token_retry_index": token_retry_index,
    }
    started = time.monotonic()
    details["started_at"] = datetime.now(UTC).isoformat()
    try:
        yield details
    except Exception as exc:
        details.setdefault("error_type", type(exc).__name__)
        raise
    finally:
        details.setdefault("completed_at", datetime.now(UTC).isoformat())
        details.setdefault("duration_ms", round((time.monotonic() - started) * 1000, 1))
        status = details.get("http_status")
        log = logger.warning if status is None or status >= 400 or details.get("rt_cd") not in {
            None, "0", "",
        } else logger.info
        log("KIS balance read %s", {key: value for key, value in details.items() if key != "msg1"})


@contextmanager
def observe_physical_balance(details, wait):
    if details is None:
        yield
        return
    scope = details["account_scope"]
    if scope is not None:
        with _lock:
            _active[scope] = _active.get(scope, 0) + 1
            details["concurrent_requests"] = _active[scope]
    details["rate_limit_wait_ms"] = round(wait * 1000, 1)
    details["started_at"] = datetime.now(UTC).isoformat()
    started = time.monotonic()
    try:
        yield
    finally:
        details["completed_at"] = datetime.now(UTC).isoformat()
        details["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
        if scope is not None:
            with _lock:
                _active[scope] -= 1
                if not _active[scope]:
                    del _active[scope]
