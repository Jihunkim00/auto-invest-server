"""Bounded process-local attribution for outbound KIS requests."""

import re
import threading
import time
from collections import OrderedDict

from app.brokers.kis_balance_coordination import _scope_label, current_request_retry_index, current_request_source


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
}
_LOCK = threading.Lock()
_groups = OrderedDict()
_evicted = 0
_MAX_GROUPS = 128


def tracked_kis_call(send, url, *, account, app_key, environment,
                     historical=False, research=False, sensitive=(), **kwargs):
    """Measure one physical attempt. Never retain URLs, payloads, headers or error messages."""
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
    credential = _scope_label(f'{environment}:{app_key}') if app_key else None
    key = (scope, credential, endpoint, 'research' if research else 'production', source)
    at = int(time.monotonic())
    _record_start(key, at)
    status = provider = error = None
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
        return response
    except Exception:
        error = 'transport_error'
        raise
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
    return {'groups': groups, 'evicted_groups_since_start': evicted, 'retention_seconds': 60}
