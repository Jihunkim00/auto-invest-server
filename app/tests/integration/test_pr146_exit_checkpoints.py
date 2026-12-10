from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import json
import logging
import sqlite3

import pytest
from sqlalchemy import create_engine

from app.brokers.kis_balance_coordination import balance_request_source, observe_balance_request, safe_balance_response_fields
from app.db.database import SessionLocal
from app.db.models import OrderLog, PositionExitCheckEvent, PositionExitRetryJob, PositionLifecycle, StrategyProfile, TradeRunLog
from app.scripts.export_position_exit_checkpoints import main
from app.services import position_exit_checkpoint_service as checkpoints
from app.services.position_exit_check_policy import KST, SCHEDULED_SLOT_POLICY, regular_exit_check_due_at, regular_session_open
from app.services.user_auto_trading_scheduler_service import UserAutoTradingSchedulerService
from app.services.user_broker_account_service import UserBrokerUnavailableError
from app.tests.integration.test_kis_automation_pr117_live_position_management import _canonical_position_harness
from app.services import automation_scheduler_service as admin_scheduler
from app.tests.integration.test_kis_automation_scheduler_replay import CUSTOM_PROFILE_KEY
from app.tests.test_user_auto_trading_scheduler_pr129 import (
    FakeAccountService, FakeSessionService, _configure_user, _set_profile_schedule, _user,
)


def at(day, hour, minute, second=0):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=KST)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def order(order_id, symbol, side, price, owner=None, **extra):
    return OrderLog(id=order_id, broker='kis', market='KR', symbol=symbol, side=side, order_type='market',
                    qty=1, filled_qty=1, filled_avg_price=price, internal_status='FILLED', owner_user_id=owner, **extra)


def lifecycle(lifecycle_id, entry_order_id, symbol, anchor, price, owner=None):
    return PositionLifecycle(id=lifecycle_id, entry_order_id=entry_order_id, symbol=symbol, owner_user_id=owner,
                             entry_price=price, cost_basis=price, quantity=1, status='open',
                             opened_at=anchor.astimezone(UTC), entry_source='broker_position_snapshot',
                             entry_time_source='broker_position_first_observed_at_fallback',
                             stop_loss_threshold_pct=.02, take_profit_threshold_pct=.04)


def test_admin_s1_replay_seven_regular_checks_and_earlier_retry_exit(db, monkeypatch, fake_kis_admin_credentials):
    harness, scheduler = _canonical_position_harness(db, monkeypatch, current_price=111600, quantity=1)
    harness.runtime.update_settings(db, {'scheduler_enabled': True})
    profile = harness.profiles.get(db, CUSTOM_PROFILE_KEY)
    values = json.loads(profile.settings_json)
    values['exit']['take_profit_pct'] = 5
    profile.settings_json = json.dumps(values)
    anchor = at(7, 11, 12, 56)
    db.add_all([order(102, '012750', 'buy', 111600), lifecycle(8, 102, '012750', anchor, 111600)])
    db.commit()
    profile_id, profile_key, owner_id = profile.id, profile.profile_key, profile.owner_user_id
    harness.client.positions = [{'symbol': '012750', 'qty': 1, 'avg_entry_price': 111600, 'current_price': 111600}]
    monkeypatch.setattr(admin_scheduler, 'KisClient', lambda *_: harness.client)
    monkeypatch.setattr(admin_scheduler, 'MarketSessionService', lambda: harness.market_sessions)
    import app.services.kis_position_lifecycle_service as lifecycle_module
    monkeypatch.setattr(lifecycle_module, 'MarketSessionService', lambda: harness.market_sessions)
    harness.clock.current = at(7, 11, 42, 50)
    assert scheduler._run_position_exit_monitor_once(harness.clock.current)['items'][0]['reason'] == 'not_due_yet'
    samples = [(11, 42, 56, 111200), (12, 14, 17, 110300), (12, 44, 18, 110300),
               (13, 14, 19, 110000), (13, 44, 20, 109700), (14, 14, 21, 109500), (14, 44, 22, 109700)]
    for hour, minute, second, price in samples:
        tick = at(7, hour, minute, second)
        harness.clock.current = tick
        harness.client.positions[0]['current_price'] = price
        assert scheduler._run_position_exit_monitor_once(tick)['items'][0]['action'] == 'HOLD'
    assert checkpoints.wait_for_checkpoint_writer(5)
    regular = db.query(PositionExitCheckEvent).filter_by(decision='hold').all()
    assert len(regular) == 7
    assert all(row.lifecycle_id == 8 and row.entry_order_id == 102 for row in regular)
    assert [json.loads(row.evidence_json)['position']['observed_price'] for row in sorted(regular, key=lambda r: r.scheduled_due_at)] == [x[3] for x in samples]
    assert not harness.broker.sell_calls
    next_regular_due = max(row.next_due_at for row in regular)

    tick = at(7, 14, 59, 41)
    job = PositionExitRetryJob(exit_cycle_key='pr146-s1-exit-retry', owner_user_id=owner_id, profile_id=profile_id,
                               profile_key=profile_key, scheduler_slot='position_exit_20261207_1458',
                               symbol='012750', next_retry_at=tick.astimezone(UTC), status='running')
    db.add(job)
    db.commit()
    job_id = job.id

    class FakeGuardedExit:
        def __init__(self, **kwargs):
            pass

        def run_scheduler_once(self, session, **kwargs):
            assert kwargs['retry_index'] == 1
            session.add(order(103, '012750', 'sell', 109200, filled_at=tick.astimezone(UTC)))
            position = session.get(PositionLifecycle, 8)
            position.exit_order_id = 103
            position.status = 'closed'
            session.commit()
            return {'symbol': '012750', 'status': 'filled', 'exit_trigger': 'stop_loss',
                    'exit_reason': 'stop_loss_threshold_reached', 'current_price': 109300,
                    'stop_loss_pct': -.02, 'take_profit_pct': .05, 'related_order_id': 103, 'submitted': True}

    monkeypatch.setattr(admin_scheduler, 'ProfileAwareGuardedLiveAutoExitService', FakeGuardedExit)
    assert scheduler._run_claimed_position_exit_retry_job(job_id, tick)['status'] == 'resolved_submitted'
    assert scheduler._run_claimed_position_exit_retry_job(job_id, tick)['status'] == 'skipped'
    assert checkpoints.wait_for_checkpoint_writer(5)
    event = db.query(PositionExitCheckEvent).filter_by(trigger='admin_exit_retry').one()
    data = json.loads(event.evidence_json)
    assert (event.decision, event.attempt, event.exit_order_id) == ('sell', 1, 103)
    assert data['execution']['status'] == 'submitted'
    assert data['execution']['fill']['filled_at'] is None
    assert data['execution']['fill']['recorded_order_filled_at'] is not None
    assert tick.astimezone(UTC) < next_regular_due


def test_test01_three_slots_and_two_snapshot_failures(db):
    owner = _user(db, 'pr146-test01')
    disabled = _user(db, 'pr146-test02')
    _configure_user(db, owner, mode='live', live_enabled=True, kill_switch=False, confirmed=True)
    _configure_user(db, disabled, enabled=False, create_profile=False)
    _set_profile_schedule(db, owner, ['11:30', '12:45', '13:45'])
    profile = db.query(StrategyProfile).filter_by(owner_user_id=owner.id).one()
    profile_data = json.loads(profile.settings_json)
    profile_data['exit'].update(stop_loss_pct=2, take_profit_pct=5)
    profile.settings_json = json.dumps(profile_data)
    db.add_all([order(100, '323410', 'buy', 22750, owner.id), lifecycle(7, 100, '323410', at(1, 11, 30), 22750, owner.id)])
    db.commit()
    clock = SimpleNamespace(current=at(9, 11, 30), price=22650)
    positions = {'positions': [{'symbol': '323410', 'quantity': 1, 'available_quantity': 1,
                                'avg_price': 22750, 'current_price': clock.price}], 'open_orders': [],
                 'open_orders_reliable': True}

    class FakeAccountSnapshots(FakeAccountService):
        failures = 2

        def get_broker_snapshot(self, session, user, provider):
            if self.failures:
                self.failures -= 1
                raise UserBrokerUnavailableError('fake_throttle', details={'http_status': 500,
                    'msg_cd': 'EGW00215', 'error_type': 'http_error', 'read_operation': 'balance'})
            positions['positions'][0]['current_price'] = clock.price
            return super().get_broker_snapshot(session, user, provider)

    retries = []
    account = FakeAccountSnapshots(snapshots={(owner.id, 'kis'): positions})
    scheduler = UserAutoTradingSchedulerService(account_service=account, session_service=FakeSessionService(),
        now_provider=lambda: clock.current, retry_service_factory=lambda: scheduler,
        retry_scheduler=lambda key, callback, **kwargs: retries.append(callback) or True)
    for slot, stamp, price in [('11:30', at(9, 11, 30), 22650), ('12:45', at(9, 12, 45, 5), 22800),
                               ('13:45', at(9, 13, 45, 7), 22700)]:
        clock.current, clock.price = stamp, price
        result = scheduler.run_provider_once(db, provider='kis', scheduler_slot=slot, now=stamp)
        if slot == '11:30':
            assert result['retry_pending'] == 1
            assert checkpoints.wait_for_checkpoint_writer(5)
            clock.current = at(9, 11, 31, 3)
            assert retries[0]() == 240
            assert checkpoints.wait_for_checkpoint_writer(5)
            clock.current = at(9, 11, 35, 5)
            assert retries[0]() is None
        else:
            assert result['items'][0]['result'] == 'HOLD'
        assert checkpoints.wait_for_checkpoint_writer(5)
    events = db.query(PositionExitCheckEvent).all()
    unavailable = sorted((x for x in events if x.decision == 'unavailable'), key=lambda row: row.attempt)
    assert [(x.symbol, x.lifecycle_id, x.attempt) for x in unavailable] == [(None, None, 1), (None, None, 2)]
    assert all(json.loads(x.evidence_json)['read_failure']['provider_code'] == 'EGW00215' for x in unavailable)
    holds = sorted((x for x in events if x.decision == 'hold'), key=lambda row: row.scheduler_slot)
    assert [x.scheduler_slot for x in holds] == ['11:30', '12:45', '13:45']
    assert holds[0].attempt == 3
    assert [json.loads(x.evidence_json)['position']['observed_price'] for x in holds] == [22650, 22800, 22700]
    for row in holds:
        assert row.owner_user_id == owner.id and row.lifecycle_id == 7
        evidence = json.loads(row.evidence_json)
        assert evidence['thresholds']['lifecycle_before_evaluation']['take_profit_raw'] == .04
        assert evidence['thresholds']['take_profit_pct'] == 5
        assert evidence['decision_advances_regular_due'] is False
    assert db.query(PositionExitCheckEvent).filter_by(owner_user_id=disabled.id).count() == 0
    assert db.query(OrderLog).filter_by(side='sell').count() == 0


def test_isolated_regular_policy_accepts_per_account_anchors_without_dispatch():
    entry = at(9, 10, 12)
    assert regular_exit_check_due_at(entry, None, regular_session_open(entry)) == at(9, 10, 42)
    assert regular_exit_check_due_at(entry, at(9, 10, 43), regular_session_open(entry)) == at(9, 11, 13)
    assert regular_exit_check_due_at(at(8, 15, 15), None, regular_session_open(entry)) == at(9, 9, 0)
    assert regular_exit_check_due_at(at(8, 15, 15), at(8, 15, 20), regular_session_open(entry)) == at(9, 9, 0)
    assert regular_exit_check_due_at(at(8, 15, 15), at(9, 9, 1), regular_session_open(entry)) == at(9, 9, 31)


def test_append_only_isolation_verified_fill_and_export(db, tmp_path):
    for owner in (71, 72):
        symbol = '323410'
        submitted = at(9, 10, 0).astimezone(UTC)
        sync = {'inquiry': {'provider': 'kis', 'environment': 'live', 'owner_user_id': owner,
                            'broker_account_id': f'user:{owner}:kis:KR', 'complete': True},
                'matched_order': {'odno': str(owner), 'pdno': symbol, 'sll_buy_dvsn_cd': '02',
                                  'ord_dt': '20261209', 'ccld_tmd': '100001', 'tot_ccld_qty': 1,
                                  'ord_qty': 1, 'avg_prvs': 22750}}
        db.add(order(owner, symbol, 'buy', 22750, owner, submitted_at=submitted, kis_odno=str(owner),
                     last_sync_payload=json.dumps(sync)))
        db.add(lifecycle(owner, owner, symbol, at(9, 10, 0), 22750, owner))
    db.commit()

    def observe(owner):
        with SessionLocal() as session:
            context = checkpoints.ExitCheckContext(f'user:{owner}', owner, {'id': owner}, 'user_scheduled_slot',
                'future_policy_v17', at(9, 10, 45), 'same-slot', slot='10:45', environment='live', attempt=1)
            checkpoints.record_exit_checks(session, context, {'symbol': '323410', 'action': 'hold', 'current_price': owner},
                                           snapshot_reliable=True, completed_at=at(9, 10, 45, 1))

    with ThreadPoolExecutor(2) as workers:
        list(workers.map(observe, (71, 72)))
    observe(71)
    observe(72)
    assert db.query(PositionExitCheckEvent).count() == 2
    path = Path(db.get_bind().url.database)
    original = path.read_bytes()
    report = tmp_path / 'checkpoints.json'
    assert main(['--database', str(path), '--account-scope', 'user:71', '--from-date', '2026-12-09',
                 '--to-date', '2026-12-09', '--output', str(report)]) == 0
    data = json.loads(report.read_text(encoding='utf-8'))
    assert len(data['events']) == 1 and data['events'][0]['lifecycle_id'] == 71
    assert data['events'][0]['policy_version'] == 'future_policy_v17'
    assert data['events'][0]['order_state_at_export']['entry']['filled_at'].startswith('2026-12-09T01:00:01')
    assert data['replay_policies']['hypothetical_standard_30m']['represents_actual_execution'] is False
    assert path.read_bytes() == original


def test_missing_table_and_write_failure_keep_existing_trade_transaction(db, tmp_path, caplog, monkeypatch):
    path = tmp_path / 'pre-migration.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE legacy (id INTEGER PRIMARY KEY)')
    report = tmp_path / 'pre-migration.json'
    assert main(['--database', str(path), '--account-scope', 'admin', '--from-date', '2026-12-07',
                 '--to-date', '2026-12-07', '--output', str(report)]) == 0
    assert json.loads(report.read_text(encoding='utf-8'))['native_record_status'] == 'table_unavailable'
    migration_bind = create_engine(f'sqlite:///{path.as_posix()}')
    try:
        PositionExitCheckEvent.__table__.create(bind=migration_bind, checkfirst=True)
        PositionExitCheckEvent.__table__.create(bind=migration_bind, checkfirst=True)
        with migration_bind.connect() as migrated:
            assert migrated.exec_driver_sql('SELECT count(*) FROM legacy').scalar() == 0
            assert migrated.exec_driver_sql('SELECT count(*) FROM position_exit_check_events').scalar() == 0
    finally:
        migration_bind.dispose()
    context = checkpoints.ExitCheckContext('admin', None, {}, 'admin_scheduled_slot', SCHEDULED_SLOT_POLICY,
                                          at(9, 11, 30), 'test-write-locked')
    # The pending trade transaction owns the SQLite write lock; research must use its own connection.
    db.add(order(222, '012750', 'sell', 109200))
    db.flush()
    monkeypatch.setattr(checkpoints, '_next_failure_log', 0.0)
    checkpoints.record_exit_checks(db, context, {'status': 'skipped'}, snapshot_reliable=True)
    db.commit()
    assert db.get(OrderLog, 222).internal_status == 'FILLED'
    assert db.query(PositionExitCheckEvent).count() == 0
    assert 'Exit checkpoint write failed' in caplog.text


def test_balance_diagnostics_correlation_and_sanitized_transport_failures(caplog):
    with caplog.at_level(logging.INFO), balance_request_source('held_position_retry', retry_index=2,
            operation='internal-order-123456789', slot='11:30'):
        with observe_balance_request('fake-sensitive-account-12345678', environment='live') as details:
            details['http_status'] = 500
            details.update(safe_balance_response_fields({'rt_cd': '1', 'msg_cd': 'EGW00215', 'msg1': 'secret text'}))
        with pytest.raises(TimeoutError):
            with observe_balance_request('fake-sensitive-account-12345678', environment='live') as failed:
                raise TimeoutError('broker text')
    assert details['operation_id'] == failed['operation_id']
    assert details['request_id'] != failed['request_id']
    assert failed['error_type'] == 'TimeoutError'
    assert {'started_at', 'completed_at', 'environment', 'read_operation'} <= details.keys()
    assert 'EGW00215' in caplog.text and '11:30' in caplog.text
    assert all(value not in caplog.text for value in ('123456789', '12345678', 'secret text', 'broker text'))


def test_legacy_preflight_opt_in_preserves_partial_path(db, tmp_path):
    db.add(TradeRunLog(run_key='legacy-hold', trigger_source='position_exit_monitor', symbol='012750',
        mode='kis_position_management_preflight', stage='done', result='hold', created_at=at(7, 11, 43).astimezone(UTC),
        response_payload=json.dumps({'symbol': '012750', 'lifecycle_id': 8, 'recommended_action': 'HOLD',
            'current_time': at(7, 11, 43).isoformat(), 'current_price': 111200, 'api_key': 'fake-unused-secret'})))
    db.commit()
    path = Path(db.get_bind().url.database)
    before = path.read_bytes()
    report = tmp_path / 'legacy.json'
    args = ['--database', str(path), '--account-scope', 'admin', '--from-date', '2026-12-07',
            '--to-date', '2026-12-07', '--output', str(report)]
    assert main(args) == 0
    assert json.loads(report.read_text(encoding='utf-8'))['events'] == []
    assert main([*args, '--include-legacy-admin-preflights']) == 0
    raw = report.read_text(encoding='utf-8')
    event = json.loads(raw)['events'][0]
    assert event['provenance'] == 'legacy_admin_monitor_partial'
    assert event['scheduled_due_at'] is event['decision_at'] is event['evaluation_completed_at'] is None
    assert event['evidence']['position']['observed_price'] == 111200
    assert 'fake-unused-secret' not in raw
    assert path.read_bytes() == before


def test_unknown_snapshot_does_not_invent_a_symbol_or_fill(db):
    ctx = checkpoints.ExitCheckContext('user:71', 71, {'id': 5}, 'user_scheduled_slot', SCHEDULED_SLOT_POLICY,
                                       at(9, 11, 30), 'timeout-example', slot='11:30')
    observation = {'symbol': '323410', 'status': 'error', 'read_failure': {'error_type': 'TimeoutError'},
                   'items': [{'symbol': '323410', 'current_price': 20000, 'action': 'sell'}]}
    checkpoints.record_exit_checks(db, ctx, observation, snapshot_reliable=False)
    event = db.query(PositionExitCheckEvent).one()
    assert (event.decision, event.symbol, event.exit_order_id) == ('unavailable', None, None)
    assert json.loads(event.evidence_json)['position']['observed_price'] is None
