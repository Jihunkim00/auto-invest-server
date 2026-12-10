"""Persist observations after execution has made its decision, on a separate SQLite connection."""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import math
import queue
import re
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from app.services.position_exit_check_policy import KST, OBSERVER_TRIGGER, REGULAR_MONITOR_POLICY, STANDARD_COVERAGE_TRIGGER
from app.services.kis_persisted_fill_evidence import persisted_kis_fill_evidence


logger = logging.getLogger(__name__)
_failure_count = 0
_next_failure_log = 0.0
_TOKEN = re.compile(r'[a-zA-Z_][a-zA-Z0-9_:.-]{0,79}\Z')
_SYMBOL = re.compile(r'[A-Z0-9]{6}\Z')
_DUPLICATE = {'duplicate_open_sell_order', 'duplicate_open_order', 'order_status_unverified',
              'previous_attempt_submit_or_sync_pending'}
_jobs = queue.PriorityQueue(maxsize=128)
_writer_lock = threading.Lock()
_writer = None
_sequence = 0
_dropped = 0
_next_drop_log = 0.0
_written = 0
_write_ms = 0.0
_busy_retries = 0
_busy_exhausted_batches = 0
_inserted_rows = 0
_duplicate_rows = 0
_inserted_observer = 0
_inserted_standard = 0


@dataclass(frozen=True)
class ExitCheckContext:
    account_scope: str
    owner_user_id: int | None
    profile: dict
    trigger: str
    policy: str
    started_at: datetime
    operation: str
    slot: str | None = None
    due_at: datetime | str | None = None
    environment: str | None = None
    retry_job_id: int | None = None
    attempt: int | None = None


def slot_due_at(now: datetime, slot: str | None) -> datetime | None:
    if not slot or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', slot):
        return None
    hour, minute = map(int, slot.split(':'))
    return now.astimezone(KST).replace(hour=hour, minute=minute, second=0, microsecond=0)


def record_exit_checks(db, context: ExitCheckContext, result: dict, *, snapshot_reliable=None,
                       open_orders_reliable=None, completed_at=None) -> None:
    """Write a bounded batch without flushing, committing or rolling back the trading session."""
    try:
        if database := checkpoint_database(db):
            _write(database, lambda conn: _build_rows(
                conn, context, result, snapshot_reliable, open_orders_reliable, completed_at or datetime.now(UTC)))
    except Exception as exc:
        _report_failure(exc)


def checkpoint_database(db):
    bind = db.get_bind()
    engine = getattr(bind, 'engine', bind)
    database = engine.url.database
    if engine.dialect.name == 'sqlite' and database and database != ':memory:' and not database.startswith('file:'):
        return database
    return None


def enqueue_exit_checks(db, context, result, *, snapshot_reliable=None, open_orders_reliable=None):
    """Hand off post-decision evidence without passing a trading session to the writer."""
    try:
        if not (database := checkpoint_database(db)):
            return
        completed = datetime.now(UTC)
        facts = _checkpoint_facts(result)
        context = deepcopy(context)
        _enqueue(database, lambda conn: _build_rows(
            conn, context, facts, snapshot_reliable, open_orders_reliable, completed), priority=0)
    except Exception as exc:
        _report_failure(exc)


def enqueue_observer_checks(database, rows):
    if database and rows:
        return _enqueue(database, lambda _conn: rows, priority=1)
    return False


def _checkpoint_facts(result, *, batch=True):
    names = ('symbol', 'scheduled_due_at', 'next_exit_check_at', 'decision_at', 'evaluation_completed_at',
             'lifecycle_id', 'entry_order_id', 'exit_order_id', 'related_order_id', 'order_id', 'trade_run_id',
             'run_id', 'status', 'result', 'action', 'recommended_action', 'reason', 'exit_reason', 'risk_reason',
             'block_reason', 'execution_reason', 'exit_trigger', 'threshold_source', 'stop_loss_pct',
             'take_profit_pct', 'stop_loss_threshold_pct', 'take_profit_threshold_pct', 'stop_loss_threshold',
             'take_profit_threshold', 'entry_price', 'current_price', 'unrealized_pl_pct', 'price_event_at',
             'price_received_at', 'price_event_time_verified', 'submitted', 'real_order_submitted',
             'broker_submit_called', 'position_qty', 'quantity', 'cost_basis', 'entry_time', 'entry_time_source',
             'quote_reliable', 'retry_status', 'execution_authority', 'execution_action', 'attempt_id',
             'open_orders_reliable')
    facts = {name: value for name in names if isinstance(
        value := result.get(name), (str, int, float, bool, datetime))}
    groups = {
        'position': ('avg_price', 'avg_entry_price', 'current_price', 'price_event_at', 'price_received_at',
                     'quantity', 'qty', 'available_quantity'),
        'exit_diagnostics': ('stop_loss_threshold_pct', 'take_profit_threshold_pct', 'unrealized_pl_pct',
                             'cost_basis', 'threshold_source'),
        'original_lifecycle_thresholds': ('stop_loss_threshold_pct', 'take_profit_threshold_pct'),
        'run': ('run_id',), 'retry': ('status',),
        'read_failure': ('read_operation', 'http_status', 'msg_cd', 'error_type'),
    }
    for group, fields in groups.items():
        if isinstance(values := result.get(group), dict):
            facts[group] = {name: value for name in fields if isinstance(
                value := values.get(name), (str, int, float, bool, datetime))}
    if batch:
        for name in ('guarded_live_exit', 'execution', 'sell_result'):
            if isinstance(value := result.get(name), dict):
                facts[name] = _checkpoint_facts(value, batch=False)
                if isinstance(safety := value.get('safety'), dict) and isinstance(
                        failure := safety.get('read_failure'), dict):
                    facts[name]['safety'] = _checkpoint_facts({'read_failure': failure}, batch=False)
        if isinstance(items := result.get('items'), list):
            facts['items'] = [_checkpoint_facts(item) for item in items[:64] if isinstance(item, dict)]
            if len(items) > 64:
                _report_drop(len(items) - 64)
    return facts


def _enqueue(database, build_rows, *, priority):
    global _sequence, _writer
    with _writer_lock:
        if priority == 0 or _jobs.qsize() < 16:
            _sequence += 1
            try:
                _jobs.put_nowait((priority, _sequence, database, build_rows))
            except queue.Full:
                pass
            else:
                if _writer is None or not _writer.is_alive():
                    _writer = threading.Thread(target=_write_pending, name='exit-checkpoint-writer', daemon=True)
                    _writer.start()
                return True
    _report_drop(1)
    return False


def _write_pending():
    global _written, _write_ms, _inserted_rows, _duplicate_rows, _inserted_observer, _inserted_standard
    while True:
        _, _, database, build_rows = _jobs.get()
        started = time.perf_counter()
        try:
            written = _write_with_busy_retry(database, build_rows)
            with _writer_lock:
                _written += 1
                if written:
                    trigger, inserted, duplicates = written
                    _inserted_rows += inserted
                    _duplicate_rows += duplicates
                    if trigger == OBSERVER_TRIGGER:
                        _inserted_observer += inserted
                    elif trigger == STANDARD_COVERAGE_TRIGGER:
                        _inserted_standard += inserted
        except Exception as exc:
            _report_failure(exc, busy_exhausted=_sqlite_contention(exc))
        finally:
            with _writer_lock:
                _write_ms = round((time.perf_counter() - started) * 1000, 3)
            _jobs.task_done()


def _sqlite_contention(exc):
    return isinstance(exc, sqlite3.OperationalError) and (
        getattr(exc, 'sqlite_errorcode', 0) & 255
    ) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


def _write_with_busy_retry(database, build_rows):
    global _busy_retries
    for delay in (.025, .075):
        try:
            return _write(database, build_rows)
        except sqlite3.OperationalError as exc:
            if not _sqlite_contention(exc):
                raise
            with _writer_lock:
                _busy_retries += 1
            time.sleep(delay)
    return _write(database, build_rows)


def _write(database, build_rows):
    path = Path(database).resolve()
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=.025)) as conn, conn:
        conn.row_factory = sqlite3.Row
        rows = build_rows(conn)
        fields = ','.join(rows[0])
        placeholders = ','.join('?' for _ in rows[0])
        cursor = conn.executemany(f'INSERT INTO position_exit_check_events ({fields}) VALUES ({placeholders}) '
                                  'ON CONFLICT(id) DO NOTHING', [tuple(row.values()) for row in rows])
        inserted = cursor.rowcount
        return rows[0]['trigger'], inserted, len(rows) - inserted


def checkpoint_writer_status():
    """Return process-local counts for the background writer."""
    with _writer_lock:
        return {'queued_batches': _jobs.qsize(), 'written_batches': _written,
                'committed_batches': _written, 'inserted_rows': _inserted_rows, 'duplicate_rows': _duplicate_rows,
                'pending_batches': _jobs.unfinished_tasks, 'failed_batches': _failure_count,
                'busy_retries': _busy_retries, 'busy_exhausted_batches': _busy_exhausted_batches,
                'dropped_work': _dropped, 'last_write_ms': _write_ms,
                'inserted_observer_events': _inserted_observer, 'inserted_standard_coverage_events': _inserted_standard}


def wait_for_checkpoint_writer(timeout):
    with _jobs.all_tasks_done:
        return _jobs.all_tasks_done.wait_for(lambda: _jobs.unfinished_tasks == 0, timeout)


@atexit.register
def _report_shutdown():
    if not wait_for_checkpoint_writer(.25):
        logger.warning('Exit checkpoint writer shutdown with pending_batches=%d', _jobs.unfinished_tasks)


def _report_drop(count):
    global _dropped, _next_drop_log
    with _writer_lock:
        _dropped += count
        now = time.monotonic()
        if now < _next_drop_log:
            return
        _next_drop_log = now + 60
        total = _dropped
    logger.warning('Exit checkpoint writer capacity exceeded dropped_total=%d', total)


def _report_failure(exc: Exception, *, busy_exhausted=False) -> None:
    global _failure_count, _busy_exhausted_batches, _next_failure_log
    with _writer_lock:
        _failure_count += 1
        _busy_exhausted_batches += int(busy_exhausted)
        now = time.monotonic()
        if now < _next_failure_log:
            return
        _next_failure_log = now + 60
        count = _failure_count
        exhausted_count = _busy_exhausted_batches
    logger.warning('Exit checkpoint write failed type=%s sqlite_code=%s failures_total=%d busy_exhausted_total=%d',
                   type(exc).__name__, getattr(exc, 'sqlite_errorname', None), count, exhausted_count)


def _build_rows(conn, context, result, reliable, open_orders_reliable, completed_at):
    position_items = [x for x in (result.get('items') or []) if isinstance(x, dict)]
    if reliable is False:
        position_items = []
    elif not position_items and _symbol(result.get('symbol')):
        position_items = [result]
    profile = context.profile
    profile_settings = profile.get('effective_settings') or profile.get('settings') or {}
    profile_exit = profile_settings.get('exit') or {}
    capital = profile_settings.get('capital') or {}
    profile_id = _internal_id(profile.get('id'))
    profile_snapshot = {
        'updated_at': _stamp(profile.get('updated_at')),
        'stop_loss_pct': _number(profile_exit.get('stop_loss_pct')),
        'take_profit_pct': _number(profile_exit.get('take_profit_pct')),
        'stop_loss_enabled': _boolean(profile_exit.get('stop_loss_enabled')),
        'take_profit_enabled': _boolean(profile_exit.get('take_profit_enabled')),
        'sizing_mode': _token(capital.get('sizing_mode')),
        'target_position_pct': _number(capital.get('target_position_pct')),
        'fixed_budget': _number(capital.get('fixed_budget')),
        'max_order_notional_krw': _number(capital.get('max_order_notional_krw')),
        'max_position_pct': _number(capital.get('max_position_pct')),
        'max_total_exposure_pct': _number(capital.get('max_total_exposure_pct')),
        'compound_enabled': _boolean(capital.get('compound_enabled')),
        'compound_basis': _token(capital.get('compound_basis')),
        'cash_only': _boolean(capital.get('cash_only')),
    }
    if context.account_scope.startswith('user:') and context.account_scope != f'user:{context.owner_user_id}':
        raise ValueError('checkpoint_scope_mismatch')
    operation_id = _digest([context.account_scope, profile_id, context.trigger, context.operation])
    environment = context.environment
    if environment not in {'live', 'paper'} and context.account_scope.startswith('user:'):
        credential = conn.execute('SELECT environment FROM user_broker_credentials WHERE user_id=? AND provider=?',
                                  (context.owner_user_id, 'kis')).fetchall()
        if len(credential) == 1:
            environment = credential[0]['environment']
    slot_id = _slot_id(conn, context, profile_id)
    rows = []
    for item in position_items or [result if reliable is not False else {}]:
        symbol = _symbol(item.get('symbol')) if reliable is not False else None
        row, evidence = _position_record(conn, context, item, result, symbol, reliable, open_orders_reliable,
                                         profile_snapshot, environment)
        due = _stamp(item.get('scheduled_due_at') or context.due_at)
        next_due = _stamp(item.get('next_exit_check_at'))
        decision = row.pop('decision')
        discriminator = row['lifecycle_id'] or symbol
        # Keep scheduled and retry operations separate from periodic checks. A periodic check
        # and its repeated dispatch use the same original due anchor, regardless of process start.
        event_anchor = operation_id
        if context.policy == REGULAR_MONITOR_POLICY and due and discriminator and decision != 'skip':
            event_anchor = ['due', due]
        elif context.policy == REGULAR_MONITOR_POLICY and next_due and evidence['primary_reason'] == 'not_due_yet':
            event_anchor = ['not_due_yet', next_due]
        event_id = _digest([context.account_scope, profile_id, context.trigger, event_anchor,
                            discriminator, context.attempt])
        rows.append({
            'id': event_id, 'account_scope': context.account_scope, 'owner_user_id': context.owner_user_id,
            'profile_id': profile_id, 'profile_snapshot_version': _digest(profile_snapshot) if profile_id else None,
            'broker': 'kis', 'environment': environment if environment in {'live', 'paper'} else None,
            **row, 'scheduler_slot': context.slot, 'scheduler_slot_id': slot_id, 'parent_operation_id': operation_id,
            'retry_job_id': context.retry_job_id, 'attempt': context.attempt, 'trigger': context.trigger,
            'policy_version': context.policy, 'scheduled_due_at': due, 'evaluation_started_at': _stamp(context.started_at),
            'decision_at': _stamp(item.get('decision_at')),
            'evaluation_completed_at': _stamp(item.get('evaluation_completed_at')) or _stamp(completed_at),
            'persisted_at': _stamp(datetime.now(UTC)),
            'next_due_at': next_due, 'decision': decision, 'evidence_json': _json(evidence),
        })
    return rows


def _position_record(conn, context, item, result, symbol, reliable, open_orders_reliable, profile, environment):
    flags = item.get('exit_diagnostics') or {}
    execution = item.get('guarded_live_exit') or item.get('execution') or result.get('sell_result') or {}
    if symbol and _symbol(execution.get('symbol')) not in {None, symbol}:
        execution = {}
    position = item.get('position') or {}
    order_id = _internal_id(execution.get('related_order_id') or execution.get('order_id')
                            or item.get('exit_order_id') or item.get('related_order_id') or item.get('order_id'))
    lifecycle = _lifecycle(conn, context, symbol, _internal_id(item.get('lifecycle_id')), order_id)
    entry_order_id = _internal_id(lifecycle.get('entry_order_id'))
    if entry_order_id is None and lifecycle:
        entry_order_id = _internal_id(item.get('entry_order_id'))
    stored = item.get('original_lifecycle_thresholds') or lifecycle
    run = item.get('run') or {}
    reason_values = [item.get('reason'), item.get('exit_reason'), item.get('risk_reason'), item.get('block_reason'),
                     item.get('execution_reason'), execution.get('execution_reason'),
                     execution.get('block_reason') or execution.get('reason'),
                     result.get('block_reason'), result.get('reason')]
    reasons = list(dict.fromkeys(value for reason in reason_values if (value := _token(reason))))
    action = str(item.get('recommended_action') or item.get('action') or '').upper()
    status = str(item.get('status') or result.get('status') or '').lower()
    triggered = _token(item.get('exit_trigger') or execution.get('exit_trigger'))
    primary = reasons[0] if reasons else None
    if reliable is False:
        decision = 'unavailable'
    elif status in {'error', 'failed'} or str(item.get('result')).lower() == 'error':
        decision = 'error'
    elif (action in {'SELL', 'SELL_READY'} or triggered not in {None, 'none'}) and symbol:
        decision = 'sell'
    elif status == 'skipped' or action in {'ENTRY_SCAN', 'SKIP', 'SKIPPED'} or _DUPLICATE.intersection(reasons):
        decision = 'skip'
    elif action == 'HOLD' or primary in {'no_exit_trigger', 'no_exit_condition'}:
        decision = 'hold'
    else:
        decision = 'skip'
    if flags:
        stop = _number(flags.get('stop_loss_threshold_pct'))
        take = _number(flags.get('take_profit_threshold_pct'))
    elif item.get('threshold_source') == 'active_automation_profile' and 'stop_loss_threshold_pct' in item:
        stop = _number(item.get('stop_loss_threshold_pct'))
        take = _number(item.get('take_profit_threshold_pct'))
    else:
        stop = _percentage(item.get('stop_loss_pct') if 'stop_loss_pct' in item else item.get('stop_loss_threshold_pct'))
        take = _percentage(item.get('take_profit_pct') if 'take_profit_pct' in item else item.get('take_profit_threshold_pct'))
    stop = -abs(stop) if stop is not None else None
    entry = _first_number(item.get('entry_price'), position.get('avg_price'), position.get('avg_entry_price'),
                          lifecycle.get('entry_price'))
    price = _first_number(item.get('current_price'), position.get('current_price'))
    observed_return = _number(flags.get('unrealized_pl_pct')) if flags else _number(item.get('unrealized_pl_pct'))
    if observed_return is None and price is not None and entry:
        observed_return = price / entry - 1
    price_event_at = _stamp(item.get('price_event_at') or position.get('price_event_at'))
    price_received_at = _stamp(item.get('price_received_at') or position.get('price_received_at'))
    fill = scoped_order_fill(conn, context.account_scope, context.owner_user_id, environment, order_id, symbol, side='sell')
    entry_fill = scoped_order_fill(conn, context.account_scope, context.owner_user_id, environment, entry_order_id, symbol, side='buy')
    submitted = (item.get('submitted') is True or item.get('real_order_submitted') is True
                 or execution.get('submitted') is True or execution.get('real_order_submitted') is True)
    submit_called = item.get('broker_submit_called') is True or execution.get('broker_submit_called') is True
    missing = []
    if reliable is False:
        missing.append('account_snapshot_unavailable')
    if symbol and price is None:
        missing.append('observed_price_unavailable')
    if symbol and price_event_at is None:
        missing.append('price_event_time_unavailable')
    if symbol and lifecycle and entry_fill.get('filled_at') is None:
        missing.append('entry_fill_time_unavailable')
    if order_id and fill.get('filled_at') is None:
        missing.append('exit_fill_time_unavailable')
    retry = execution.get('retry') or result.get('retry') or {}
    read_failure = result.get('read_failure') or (execution.get('safety') or {}).get('read_failure') or {}
    if open_orders_reliable is None:
        open_orders_reliable = item.get('open_orders_reliable')
    evidence = {
        'position': {'quantity': _first_number(item.get('position_qty'), item.get('quantity'), position.get('quantity'), position.get('qty')),
                     'available_quantity': _number(position.get('available_quantity')),
                     'entry_price': entry, 'cost_basis': _first_number(flags.get('cost_basis'), item.get('cost_basis'), lifecycle.get('cost_basis')),
                     'observed_price': price, 'unrealized_return_fraction': observed_return,
                     'entry_at': _stamp(item.get('entry_time')) or _stamp(lifecycle.get('opened_at'), naive_utc=True),
                     'entry_time_source': _token(item.get('entry_time_source') or lifecycle.get('entry_time_source')),
                     'entry_fill': entry_fill or None},
        'price': {'event_at': price_event_at, 'received_at': price_received_at,
                  'source': 'position_snapshot' if price is not None else None,
                  'event_time_verified': _boolean(item.get('price_event_time_verified'))},
        'thresholds': {'stop_loss_pct': stop, 'take_profit_pct': take,
                       'stop_price': _first_number(item.get('stop_loss_threshold'), entry * (1 + stop / 100) if entry and stop is not None else None),
                       'take_profit_price': entry * (1 + take / 100) if entry and take is not None else None,
                       'source': _token(flags.get('threshold_source') or item.get('threshold_source')),
                       'lifecycle_before_evaluation': {'stop_loss_raw': _number(stored.get('stop_loss_threshold_pct')),
                                                       'take_profit_raw': _number(stored.get('take_profit_threshold_pct'))},
                       'active_profile': profile},
        'decision_advances_regular_due': context.policy == REGULAR_MONITOR_POLICY and item.get('status') == 'checked',
        'primary_reason': primary, 'reasons': reasons, 'missing_data_reasons': missing,
        'read_failure': {'operation': _token(read_failure.get('read_operation')),
                         'http_status': _internal_id(read_failure.get('http_status')),
                         'provider_code': _token(read_failure.get('msg_cd')),
                         'error_type': _token(read_failure.get('error_type'))} if read_failure else None,
        'reliability': {'account_snapshot': _boolean(reliable), 'open_orders': _boolean(open_orders_reliable),
                        'quote': _boolean(item.get('quote_reliable'))},
        'execution': {'authority': _token(execution.get('execution_authority') or result.get('execution_authority')),
                      'action': _token(execution.get('execution_action') or item.get('execution_action')),
                      'duplicate_guard': 'blocked' if _DUPLICATE.intersection(reasons) else 'clear' if submitted else None,
                      'status': 'submitted' if submitted else 'submit_attempted' if submit_called else 'not_submitted',
                      'retry_status': _token(retry.get('status') or result.get('retry_status')),
                      'exit_trigger': triggered, 'guarded_observed_price': _number(execution.get('current_price')),
                      'guarded_trade_run_id': _internal_id(execution.get('trade_run_id')),
                      'guarded_attempt_id': _internal_id(execution.get('attempt_id')), 'fill': fill or None},
        'coverage': 'account_only' if not symbol else 'position_observation',
    }
    return ({'symbol': symbol, 'lifecycle_id': _internal_id(lifecycle.get('id')), 'entry_order_id': entry_order_id,
             'exit_order_id': order_id, 'trade_run_id': _internal_id(run.get('run_id') or execution.get('trade_run_id')
                 or item.get('trade_run_id') or item.get('run_id') or result.get('run_id')),
             'observation_key': None, 'decision': decision}, evidence)


def _lifecycle(conn, context, symbol, lifecycle_id, exit_order_id):
    if not symbol:
        return {}
    clause = '(owner_user_id=? OR owner_user_id IS NULL)' if context.account_scope == 'admin' else 'owner_user_id=?'
    rows = conn.execute('SELECT id, entry_order_id, opened_at, entry_time_source, entry_price, cost_basis, '
                        'stop_loss_threshold_pct, take_profit_threshold_pct FROM position_lifecycles '
                        f'WHERE symbol=? AND {clause} AND (id=? OR (? IS NULL AND '
                        '(exit_order_id=? OR status IN (\'open\',\'closing\')))) ORDER BY (exit_order_id=?) DESC LIMIT 2',
                        (symbol, context.owner_user_id, lifecycle_id, lifecycle_id, exit_order_id, exit_order_id)).fetchall()
    return dict(rows[0]) if len(rows) == 1 else {}


def _slot_id(conn, context, profile_id):
    due = _stamp(context.due_at) if context.policy != REGULAR_MONITOR_POLICY else None
    if due is None or not profile_id:
        return None
    account_key = context.account_scope.replace('user:', 'user-')
    matches = conn.execute('SELECT id FROM automation_scheduler_slots WHERE account_key=? AND provider=? '
                           'AND profile_id=? AND datetime(scheduled_at)=datetime(?) LIMIT 2',
                           (account_key, 'kis', profile_id, due)).fetchall()
    return matches[0]['id'] if len(matches) == 1 else None


def scoped_order_fill(conn, scope, owner, environment, order_id, symbol, *, side):
    if not order_id or not symbol:
        return {}
    clause = '(owner_user_id=? OR owner_user_id IS NULL)' if scope == 'admin' else 'owner_user_id=?'
    row = conn.execute('SELECT filled_at,filled_avg_price,filled_qty,internal_status,last_sync_payload, '
                       'owner_user_id,symbol,side,kis_odno,broker_order_id,submitted_at,created_at,requested_qty,qty FROM orders '
                       f'WHERE id=? AND symbol=? AND lower(side)=? AND lower(broker)=\'kis\' AND {clause}',
                       (order_id, symbol, side, owner)).fetchone()
    if not row:
        return {}
    order = dict(row)
    for name in ('submitted_at', 'created_at'):
        stamp = _stamp(order[name], naive_utc=True)
        order[name] = datetime.fromisoformat(stamp) if stamp else None
    try:
        sync = json.loads(order['last_sync_payload'] or '{}')
    except (TypeError, ValueError):
        sync = {}
    fill = (persisted_kis_fill_evidence(SimpleNamespace(**order), sync, environment) or {}
            if isinstance(sync, dict) and environment in {'live', 'paper'} else {})
    filled_at = _stamp(fill.get('filled_at'))
    return {'filled_at': filled_at, 'time_source': 'kis_execution_evidence' if filled_at else None,
            'recorded_order_filled_at': _stamp(row['filled_at'], naive_utc=True),
            'average_price': _number(row['filled_avg_price']),
            'filled_quantity': _number(row['filled_qty']), 'order_status': _token(row['internal_status'])}


def _stamp(value, *, naive_utc=False):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        if not naive_utc:
            return None
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec='microseconds')


def _token(value):
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def _symbol(value):
    return value if isinstance(value, str) and _SYMBOL.fullmatch(value) else None


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _first_number(*values):
    return next((number for value in values if (number := _number(value)) is not None), None)


def _percentage(value):
    number = _number(value)
    return number * 100 if number is not None and abs(number) <= 1 else number


def _internal_id(value):
    return value if type(value) is int and value > 0 else None


def _boolean(value):
    return value if isinstance(value, bool) else None


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()
