"""Bounded process-local attribution for outbound KIS requests."""

import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError as FlightTimeout
from functools import partial

from app.brokers.kis_balance_coordination import (
    _scope_label, current_request_lineage, current_request_retry_index, current_request_source, observe_physical_balance,
)
from app.brokers import kis_request_coordinator as pacing


_ENDPOINTS = {
    'inquire-balance': 'balance', 'inquire-price': 'current_price',
    'inquire-time-itemchartprice': 'intraday', 'inquire-time-dailychartprice': 'intraday',
    'inquire-daily-itemchartprice': 'daily_bars', 'inquire-daily-indexchartprice': 'daily_bars',
    'inquire-daily-chartprice': 'daily_bars', 'inquire-psbl-rvsecncl': 'open_orders',
    'inquire-daily-ccld': 'order_executions', 'inquire-psbl-order': 'order_capacity',
    'tokenP': 'token', 'Approval': 'approval', 'dividend': 'corporate_actions',
    'order-cash': 'order_submit', 'order-rvsecncl': 'order_amend_cancel',
}
_SOURCES = {
    'admin_dashboard', 'user_dashboard', 'admin_account_reconciliation', 'order_sync',
    'admin_entry_positions', 'admin_entry_scan', 'admin_scheduled_exit', 'held_position_monitor',
    'admin_regular_guarded_exit', 'held_position_retry', 'buy_submit_verification', 'sell_submit_verification',
    'user_scheduler', 'user_scheduler_retry', 'user_entry_scan', 'execution_history', 'shadow_market_data',
    'login_account_refresh', 'order_validation', 'credential_validation',
}
_LOCK = threading.Lock()
_groups = OrderedDict()
_evicted = 0
_MAX_GROUPS = 128
_AUTH_LOCK = threading.Lock()
_auth_flights = {}


def tracked_kis_call(send, url, *, account, app_key, environment,
                     historical=False, research=False, sensitive=(), read_interval=None,
                     operation_remaining=None, balance_details=None, **kwargs):
    """Coordinate physical attempts while preserving transport and response contracts."""
    endpoint = _ENDPOINTS.get(url.rsplit('/', 1)[-1], 'other')
    if endpoint == 'intraday' and historical:
        endpoint = 'historical_minute'
    source = 'shadow_market_data' if research else current_request_source()
    if source == 'user_scheduler' and current_request_retry_index():
        source = 'user_scheduler_retry'
    if source not in _SOURCES:
        source = 'account_client'
    scope = account if account == 'admin' or isinstance(account, str) and re.fullmatch(
        r'user:[1-9][0-9]{0,15}', account) else 'unknown'
    environment = pacing.request_environment(environment)
    credential = _scope_label(f'{environment}:{app_key}') if app_key else None
    key = (scope, credential, endpoint, 'research' if research else 'production', source)
    call = partial(_coordinate_call, send, url, key=key, app_key=app_key, environment=environment,
                   research=research, sensitive=sensitive, read_interval=read_interval,
                   operation_remaining=operation_remaining, balance_details=balance_details, kwargs=kwargs)
    if endpoint in {'token', 'approval'} and credential and isinstance(kwargs.get('data'), str):
        # The grant body includes the credential secret and, for approval,
        # possibly a current token. Only its keyed digest enters the flight key.
        grant_identity = (credential, endpoint, _scope_label(kwargs['data']))
        return _share_auth_attempt(grant_identity, call, float(kwargs.get('timeout', 10)))
    return call()


def _share_auth_attempt(identity, call, timeout):
    gate = pacing.coordinator
    with _AUTH_LOCK:
        flight = _auth_flights.get(identity)
        leader = flight is None
        if leader:
            flight = _auth_flights[identity] = Future()
    if not leader:
        gate.count("authentication_single_flight_suppressed")
        remaining = gate.display_remaining()
        try:
            return flight.result(timeout=timeout if remaining is None else min(timeout, remaining))
        except FlightTimeout as exc:
            raise pacing.KisRequestDeferred("request_deadline_exceeded") from exc
    try:
        response = call()
        flight.set_result(response)
        return response
    except BaseException as exc:
        flight.set_exception(exc)
        raise
    finally:
        with _AUTH_LOCK:
            _auth_flights.pop(identity, None)


def _coordinate_call(send, url, *, key, app_key, environment, research, sensitive,
                     read_interval, operation_remaining, balance_details, kwargs):
    from app.services.scheduler_task_supervisor import check_scheduler_task_active

    scope, credential, endpoint, _, source = key
    operation, slot = current_request_lineage()
    gate = pacing.coordinator
    policy = gate.policy
    priority = pacing.PRIORITIES.get(source, 0 if endpoint == 'order_capacity' else 2)
    ledger, mutation = endpoint in pacing.LEDGER, endpoint in pacing.MUTATIONS
    if ledger:
        gate.count('logical_ledger_reads')
    rest = policy.live_rest_interval if environment == 'live' else policy.paper_rest_interval
    read = endpoint not in {'token', 'approval'} and not mutation
    interval = max(rest, policy.read_interval if read else 0, read_interval or 0)
    timeout = float(kwargs.get('timeout', 10))
    logical_remaining = gate.display_remaining()
    queue_budget = max(timeout, policy.display_deadline) if priority in {1, 2} else timeout
    remaining = min(value for value in (operation_remaining, logical_remaining,
                    queue_budget if logical_remaining is None else None) if value is not None)
    deadline = gate.clock() + remaining
    while True:
        ticket = pacing.Ticket(credential, scope, environment, priority, ledger, interval, gate.clock(),
                               source=source, operation=operation, slot=slot)
        with gate.admit(ticket, deadline=deadline, research=research, mutation=mutation,
                        check_active=check_scheduler_task_active):
            attempt_timeout = timeout if mutation else min(timeout, max(.001, deadline - gate.clock()))
            if priority >= 3 and not mutation:
                attempt_timeout = min(attempt_timeout, policy.optional_timeout)
            with observe_physical_balance(balance_details, ticket.dispatch - ticket.entered):
                response, error, failure = _physical_call(send, url, key=key, app_key=app_key, sensitive=sensitive,
                                                          kwargs={**kwargs, 'timeout': attempt_timeout})
            gate.completed(ticket, endpoint=endpoint, failure=failure)
        if ledger and not research and gate.retry_display_read(failure, deadline):
            continue
        if error is not None:
            raise error
        return response


def _physical_call(send, url, *, key, app_key, sensitive, kwargs):
    endpoint = key[2]
    at = int(time.monotonic())
    _record_start(key, at)
    status = provider = error = payload = None
    try:
        response = send(url, **kwargs)
        status = getattr(response, 'status_code', None)
        status = status if isinstance(status, int) and 100 <= status <= 599 else None
        try:
            payload = response.json()
        except Exception:
            error = 'invalid_json'
        else:
            if isinstance(payload, dict):
                code = payload.get('msg_cd') or payload.get('error_code')
                headers = kwargs.get('headers') or {}
                authorization = str(headers.get('authorization') or '').removeprefix('Bearer ')
                if (isinstance(code, str) and code not in (app_key, authorization, headers.get('appsecret'), *sensitive)
                        and re.fullmatch(r'(?:EGW|APBK|KIS|OPSQ)[A-Z0-9]{3,12}', code)):
                    provider = code
                if (payload.get('rt_cd') not in (None, '0', 0) or payload.get('error_code')
                        or endpoint == 'token' and not payload.get('access_token')):
                    error = 'provider_error'
            else:
                error = 'invalid_response_shape'
        if status is not None and status >= 400:
            error = 'http_error'
        failure = pacing.classify_kis_failure(status=status, payload=payload, headers=getattr(response, 'headers', None))
        if failure is None and error in {'invalid_json', 'invalid_response_shape'}:
            failure = pacing.Failure(error)
        return response, None, failure
    except Exception as exc:
        error = 'transport_error'
        return None, exc, pacing.classify_kis_failure(exception=exc)
    finally:
        if error:
            _record_failure(key, at, error, status, provider)


def _record_start(key, at):
    global _evicted
    with _LOCK:
        state = _groups.pop(key, None)
        if state is None:
            if len(_groups) == _MAX_GROUPS:
                _groups.popitem(last=False)
                _evicted += 1
            state = [{}, None]
        _groups[key] = state
        buckets = state[0]
        cutoff = max([at, *buckets]) - 60
        for second in tuple(buckets):
            if second <= cutoff:
                del buckets[second]
        if at <= cutoff:
            return
        bucket = buckets.setdefault(at, [0, 0])
        bucket[0] += 1


def _record_failure(key, at, error, status, provider):
    with _LOCK:
        state = _groups.get(key)
        if state and at in state[0]:
            state[0][at][1] += 1
            if state[1] is None or at >= state[1]['bucket']:
                state[1] = {'bucket': at, 'type': error, 'http_status': status, 'provider_code': provider}


def kis_request_diagnostics():
    now = int(time.monotonic())
    with _LOCK:
        states = [(key, [(at, *counts) for at, counts in buckets.items()], failure)
                  for key, (buckets, failure) in _groups.items()]
        evicted = _evicted
    groups = []
    for (scope, credential, endpoint, workload, source), buckets, failure in states:
        windows = {}
        for window in (1, 10, 60):
            current = [bucket for bucket in buckets if now - window < bucket[0] <= now]
            windows[str(window)] = {'started': sum(bucket[1] for bucket in current),
                                    'failed': sum(bucket[2] for bucket in current)}
        if windows['60']['started']:
            groups.append({'account_scope': scope, 'credential_scope': credential,
                           'endpoint': endpoint, 'workload': workload, 'source': source,
                           'windows_seconds': windows,
                           'last_failure': {k: v for k, v in failure.items() if k != 'bucket'}
                           if failure and now - 60 < failure['bucket'] <= now else None})
    return {'groups': groups, 'evicted_groups_since_start': evicted, 'retention_seconds': 60,
            'coordination': pacing.coordinator.diagnostics()}
