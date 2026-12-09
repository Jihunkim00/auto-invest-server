"""In-flight coordination and diagnostics for domestic balance reads."""

from concurrent.futures import Future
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


def current_request_source():
    return _request.get()[0]


def current_request_retry_index():
    return _request.get()[1]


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
        return deepcopy(flight.result())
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


def _remove_flight(key, flight):
    with _lock:
        if _flights.get(key) is flight:
            del _flights[key]


def invalidate_display_balance(scope):
    if scope is None:
        return
    with _lock:
        _order_revisions[scope] = _order_revisions.get(scope, 0) + 1
        for key in [key for key in _flights if key[0] == scope]:
            del _flights[key]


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
    count = None
    if scope is not None:
        with _lock:
            count = _active[scope] = _active.get(scope, 0) + 1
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
        "concurrent_requests": count,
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
        details["completed_at"] = datetime.now(UTC).isoformat()
        details["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
        if scope is not None:
            with _lock:
                _active[scope] -= 1
                if not _active[scope]:
                    del _active[scope]
        status = details.get("http_status")
        log = logger.warning if status is None or status >= 400 or details.get("rt_cd") not in {
            None, "0", "",
        } else logger.info
        log("KIS balance read %s", {key: value for key, value in details.items() if key != "msg1"})
