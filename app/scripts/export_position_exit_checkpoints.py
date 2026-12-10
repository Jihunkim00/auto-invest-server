"""Read-only, account-scoped JSON export for observed exit-check replay."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from sqlite3 import Row

from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from app.scripts.export_quant_abc_logs import _database_path, _json_object, create_read_only_engine
from app.services.position_exit_check_policy import (
    KST, OBSERVER_TRIGGER, REGULAR_MONITOR_POLICY, STANDARD_COVERAGE_TRIGGER,
)
from app.services.position_exit_checkpoint_service import _internal_id, _number, _stamp, _symbol, _token, scoped_order_fill


def read_checkpoints(connection, *, account_scope: str, start: date, end: date, include_legacy=False):
    if not re.fullmatch(r'admin|user:[1-9][0-9]{0,15}', account_scope):
        raise ValueError('account scope must be admin or user:<owner-user-id>')
    if start > end:
        raise ValueError('from-date must be on or before to-date')
    if include_legacy and account_scope != 'admin':
        raise ValueError('legacy preflights only have a supported admin projection')
    lower = _stamp(datetime.combine(start, time.min, KST))
    upper = _stamp(datetime.combine(end + timedelta(days=1), time.min, KST))
    tables = set(inspect(connection).get_table_names())
    native = 'position_exit_check_events' in tables
    events = []
    coverage_events = []
    if native:
        rows = connection.exec_driver_sql(
            'SELECT * FROM position_exit_check_events WHERE account_scope=? AND evaluation_started_at>=? '
            'AND evaluation_started_at<? ORDER BY evaluation_started_at,id', (account_scope, lower, upper),
        ).mappings()
        for row in rows:
            event = dict(row)
            if event['trigger'] == STANDARD_COVERAGE_TRIGGER:
                event['evidence'] = _json_object(event.pop('evidence_json'))
                event['provenance'] = 'persisted_standardized_opportunity'
                coverage_events.append(event)
            else:
                events.append(event)
    database = connection.connection.driver_connection

    # The fill projection shares the history parser that verifies broker execution timestamps.
    old_factory = database.row_factory
    database.row_factory = Row
    try:
        for event in events:
            event['evidence'] = _json_object(event.pop('evidence_json'))
            event['provenance'] = ('persisted_observer_checkpoint' if event['trigger'] == OBSERVER_TRIGGER
                                   else 'persisted_observed_checkpoint')
            if 'orders' in tables:
                event['order_state_at_export'] = {
                    name: scoped_order_fill(database, account_scope, event['owner_user_id'], event['environment'],
                                            event[key], event['symbol'], side=side) or None
                    for name, key, side in (('entry', 'entry_order_id', 'buy'), ('exit', 'exit_order_id', 'sell'))
                }
    finally:
        database.row_factory = old_factory
    if include_legacy and 'trade_run_logs' in tables:
        seen = {row['trade_run_id'] for row in events if row['trade_run_id'] is not None}
        events.extend(_legacy_preflights(connection, lower, upper, seen))
        events.sort(key=lambda row: (row['evaluation_started_at'] or row['persisted_at'] or '', row['id']))
    unresolved = []
    completed = {
        (event['profile_id'], event['lifecycle_id'], event['scheduled_due_at']): event['evaluation_completed_at']
        for event in events if event['evidence'].get('observation', {}).get('advances_observer_due') is True
    }
    for row in events:
        submission = row['evidence'].get('execution', {}).get('status')
        exit_order = (row.get('order_state_at_export') or {}).get('exit') or {}
        order_status = str(exit_order.get('order_status') or '').upper()
        state = row['decision'] if row['decision'] in {'unavailable', 'error'} else None
        if submission == 'submit_attempted':
            state = 'submission_uncertain'
        elif (submission == 'submitted' and row['provenance'] == 'persisted_observed_checkpoint'
              and order_status not in {'FILLED', 'CANCELED', 'CANCELLED', 'REJECTED', 'EXPIRED'}):
            state = 'exit_order_unresolved'
        if state:
            observer_gap = row['provenance'] == 'persisted_observer_checkpoint'
            anchor = (row['profile_id'], row['lifecycle_id'], row['scheduled_due_at'])
            unresolved.append({'event_id': row['id'],
                               'start_at': row['scheduled_due_at'] if observer_gap else row['evaluation_started_at'],
                               'observed_until': completed.get(anchor) if observer_gap else row['evaluation_completed_at'],
                               'next_due_at': row.get('next_due_at'), 'state': state,
                               'reason': row['evidence'].get('primary_reason')})
    return {
        'schema_version': 'position-exit-checkpoints-v1',
        'account_scope': account_scope, 'from_date_kst': start.isoformat(), 'to_date_kst': end.isoformat(),
        'native_record_status': 'available' if native else 'table_unavailable',
        'path_coverage': 'observed_price_samples_only' if events else 'no_observations',
        'replay_policies': {
            'actual_observed_checks': {'uses_recorded_trigger_order': True, 'coverage_guaranteed': False},
            'observer_checks': {'evaluates_observed_snapshots': True, 'represents_actual_execution': False},
            'hypothetical_standard_30m': {'evaluation': 'requires_separate_validated_price_path',
                                         'represents_actual_execution': False},
        },
        'events': events, 'unresolved_intervals': unresolved,
        'observer_standardized_coverage': standardized_coverage(coverage_events),
    }


def standardized_coverage(rows):
    """Aggregate durable opportunity flags without counting repeated evaluations."""
    grouped = {}
    horizons = {}
    reasons = Counter()
    fields = ('market_price_available', 'account_position_confirmed', 'complete_observation')
    for row in rows:
        due, lifecycle, profile = row['scheduled_due_at'], row['lifecycle_id'], row['profile_id']
        evidence = row['evidence']
        coverage = evidence.get('coverage_measurement') or {}
        index = coverage.get('standard_index')
        if not due or type(index) is not int or not 0 <= index < 48:
            continue
        day = datetime.fromisoformat(due).astimezone(KST).date()
        identity = (row['account_scope'], lifecycle, profile, day)
        horizons[identity] = max(horizons.get(identity, 0), index + 1)
        flags, gaps, price_states, account_states = grouped.setdefault((*identity, due), (set(), set(), set(), set()))
        flags.update(field for field in fields if coverage.get(field) is True)
        gaps.add(evidence.get('primary_reason'))
        price_states.add((evidence.get('price') or {}).get('state'))
        account_states.add((evidence.get('account_evidence') or {}).get('position_state'))
    expected = sum(horizons.values())
    totals = {field: sum(field in sample[0] for sample in grouped.values()) for field in fields}
    stale = unknown = 0
    for flags, gaps, prices, accounts in grouped.values():
        reasons.update(reason for reason in gaps if reason)
        stale += int('market_price_available' not in flags and 'stale' in prices)
        unknown += int('account_position_confirmed' not in flags and bool(
            {'unknown', 'ambiguous', 'not_confirmed'} & accounts))
    return {'expected_through_last_recorded_window': expected, 'unique_opportunities_evaluated': len(grouped),
            'persisted_events': len(rows), **totals,
            'unsampled_opportunities': expected - len(grouped),
            'stale_price_opportunities': stale, 'unknown_holdings_opportunities': unknown,
            'missing_fresh_price_opportunities': expected - totals['market_price_available'],
            'market_price_coverage': totals['market_price_available'] / expected if expected else None,
            'complete_observation_coverage': totals['complete_observation'] / expected if expected else None,
            'reason_counts_by_opportunity': dict(reasons), 'events': rows}


def _legacy_preflights(connection, lower, upper, seen):
    result = connection.exec_driver_sql(
        'SELECT id,created_at,response_payload FROM trade_run_logs WHERE trigger_source=? AND mode=? '
        'AND owner_user_id IS NULL AND julianday(created_at)>=julianday(?) AND julianday(created_at)<julianday(?)',
        ('position_exit_monitor', 'kis_position_management_preflight', lower, upper),
    ).mappings()
    for row in result:
        if row['id'] in seen:
            continue
        payload = _json_object(row['response_payload'])
        symbol = _symbol(payload.get('symbol'))
        if not symbol:
            continue
        recommended = str(payload.get('recommended_action') or '').lower()
        guard = _json_object(payload.get('guarded_live_exit'))
        yield {
            'id': f'legacy-admin-run-{row["id"]}', 'account_scope': 'admin', 'owner_user_id': None,
            'profile_id': None, 'profile_snapshot_version': None, 'broker': 'kis', 'environment': None,
            'symbol': symbol, 'lifecycle_id': _internal_id(payload.get('lifecycle_id')),
            'entry_order_id': _internal_id(payload.get('entry_order_id')),
            'exit_order_id': _internal_id(guard.get('related_order_id') or payload.get('exit_order_id')),
            'trade_run_id': row['id'], 'observation_key': None,
            'scheduler_slot': _token(payload.get('scheduler_slot')), 'scheduler_slot_id': None,
            'parent_operation_id': None, 'retry_job_id': None, 'attempt': None,
            'trigger': 'admin_regular_monitor', 'policy_version': REGULAR_MONITOR_POLICY,
            'scheduled_due_at': _stamp(payload.get('scheduled_due_at')),
            'evaluation_started_at': None, 'legacy_observed_tick_at': _stamp(payload.get('current_time')),
            'decision_at': _stamp(payload.get('decision_at')), 'evaluation_completed_at': None,
            'persisted_at': _stamp(row['created_at'], naive_utc=True), 'next_due_at': _stamp(payload.get('next_exit_check_at')),
            'decision': recommended if recommended in {'hold', 'sell'} else 'skip',
            'provenance': 'legacy_admin_monitor_partial',
            'evidence': {
                'position': {'observed_price': _number(payload.get('current_price')),
                             'entry_at': _stamp(payload.get('entry_time')),
                             'entry_time_source': _token(payload.get('entry_time_source')), 'entry_fill': None},
                'thresholds': {'stop_loss_raw': _number(payload.get('stop_loss_threshold_pct')),
                               'take_profit_raw': _number(payload.get('take_profit_threshold_pct')),
                               'source': _token(payload.get('threshold_source'))},
                'execution': {'action': _token(payload.get('execution_action')), 'fill': None,
                              'status': 'submitted' if payload.get('real_order_submitted') is True else None},
                'primary_reason': _token(payload.get('reason')), 'coverage': 'legacy_partial_preflight',
            },
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', help='Existing SQLite file; defaults to configured DATABASE_URL')
    parser.add_argument('--account-scope', required=True, help='admin or user:<owner-user-id>')
    parser.add_argument('--from-date', type=date.fromisoformat, required=True, help='Inclusive KST date')
    parser.add_argument('--to-date', type=date.fromisoformat, required=True, help='Inclusive KST date')
    parser.add_argument('--include-legacy-admin-preflights', action='store_true')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        database = _database_path(args.database).expanduser().resolve()
        output = args.output.expanduser().resolve()
        protected = [Path(str(database) + suffix) for suffix in ('', '-wal', '-shm', '-journal')]
        if output in protected or any(output.exists() and path.exists() and output.samefile(path) for path in protected):
            raise ValueError('output would overwrite the input SQLite database or a sidecar')
        engine = create_read_only_engine(database)
        try:
            with engine.connect() as conn:
                report = read_checkpoints(conn, account_scope=args.account_scope, start=args.from_date,
                                          end=args.to_date, include_legacy=args.include_legacy_admin_preflights)
        finally:
            engine.dispose()
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open('w', encoding='utf-8', newline='\n') as handle:
            json.dump(report, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write('\n')
    except (OSError, ValueError, OverflowError, SQLAlchemyError) as exc:
        print(f'Checkpoint export failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
