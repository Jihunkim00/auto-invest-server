import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest

from app.brokers import kis_request_diagnostics as requests_diag
from app.brokers.kis_balance_coordination import balance_request_source
from app.config import get_settings
from app.db.database import SessionLocal
from app.db.models import (
    AutomationProfileBuyReservation, AutomationSchedulerSlot, OrderLog, PositionExitCheckEvent,
    PositionExitRetryJob, PositionLifecycle, UserBrokerCredential,
)
from app.scripts.export_position_exit_checkpoints import main
from app.services import position_exit_checkpoint_service as checkpoints
from app.services import user_exit_observer as observation
from app.services.automation_profile_service import AutomationProfileService
from app.services.position_exit_check_policy import KST, OBSERVER_TRIGGER, SCHEDULED_SLOT_POLICY
from app.services.user_broker_account_service import KIS_BALANCE_PATH, KIS_OPEN_ORDERS_PATH
from app.tests.integration.test_kis_automation_pr117_live_position_management import (
    UTC_NOW, _canonical_position_harness,
)
from app.tests.integration.test_pr146_exit_checkpoints import lifecycle, order
from app.tests.test_user_auto_trading_scheduler_pr129 import _configure_user, _user
from app.tests.test_user_broker_accounts import FakeBrokerHttp, FakeResponse, _credential, _service, _settings
from app.services.broker_credential_crypto_service import BrokerCredentialCryptoService


def at(hour, minute, *, month=12, day=9):
    return datetime(2026, month, day, hour, minute, tzinfo=KST)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def observers(monkeypatch):
    monkeypatch.setattr(observation, '_cache', {})
    settings = get_settings()
    monkeypatch.setattr(settings, 'kis_exit_observation_mode', 'observe_only')

    def create(*owners):
        monkeypatch.setattr(settings, 'kis_exit_observation_owner_ids', ','.join(str(owner.id) for owner in owners))
        return observation.UserExitObserver(SessionLocal, AutomationProfileService())
    return create


def holding(db, name, *, entry=None, enabled=True, kill=False, role='user', owner_override=None):
    user = _user(db, name, role=role)
    _configure_user(db, user, mode='live', enabled=enabled, kill_switch=kill)
    credential = UserBrokerCredential(user_id=user.id, provider='kis', environment='live', encrypted_payload='fixture')
    anchor = entry or at(10, 0)
    buyer = user.id if owner_override is None else owner_override
    db.add_all([credential, order(100 + user.id, '323410', 'buy', 100, buyer,
                                 submitted_at=anchor.astimezone(UTC) - timedelta(seconds=5),
                                 filled_at=anchor.astimezone(UTC))])
    db.add(lifecycle(100 + user.id, 100 + user.id, '323410', anchor, 100, user.id))
    db.commit()
    return user, credential


def capture(db, user, credential, at_time, price, *, reliable=True, orders=(), scope=None, positions=None):
    if positions is None:
        positions = [{'symbol': '323410', 'quantity': 1, 'avg_price': 100.0, 'current_price': price}]
    observation.capture_scheduled_snapshot(db, user.id, {
        'owner_user_id': user.id, 'broker_account_id': scope or f'user:{user.id}:kis:KR', 'provider': 'kis',
        'market': 'KR', 'environment': 'live', 'connected': True, 'positions_reliable': reliable,
        'open_orders_reliable': True, 'open_orders': list(orders), 'positions': positions,
    }, observation.observation_credential_version(credential), at_time, received_at=at_time)


def scan(observer, now, *owners):
    observer.run_once(now, [owner.id for owner in owners])
    assert checkpoints.wait_for_checkpoint_writer(5)


def events(db):
    return db.query(PositionExitCheckEvent).filter_by(trigger=OBSERVER_TRIGGER).order_by(
        PositionExitCheckEvent.evaluation_started_at, PositionExitCheckEvent.owner_user_id).all()


def facts(event):
    return json.loads(event.evidence_json)


def test_observer_due_cadence_restart_and_zero_production_mutations(db, observers, monkeypatch):
    user, credential = holding(db, 'test01-fixture')
    observer = observers(user)
    snapshot_at = at(10, 31)
    scan(observer, at(10, 29), user)
    assert not events(db)
    before = {row.__tablename__: db.query(row).count() for row in (
        OrderLog, AutomationProfileBuyReservation, AutomationSchedulerSlot, PositionExitRetryJob)}
    position = db.query(PositionLifecycle).one()
    original = (position.status, position.last_evaluated_at, position.updated_at, position.exit_order_id)
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(1)
        raise AssertionError('observer must never request a broker client')

    from app.services.user_trading_execution_service import UserTradingExecutionService
    from app.services.user_broker_account_service import UserBrokerAccountService, UserKisLiveTradingClient
    monkeypatch.setattr(UserTradingExecutionService, '__init__', forbidden)
    monkeypatch.setattr(UserBrokerAccountService, '__init__', forbidden)
    monkeypatch.setattr(UserKisLiveTradingClient, '__init__', forbidden)
    capture(db, user, credential, snapshot_at, 100)
    scan(observer, snapshot_at, user)
    assert len(observation._cache) == 1
    observation._cache.clear()  # Simulate a process restart with a cold cache.
    restarted = observers(user)
    scan(restarted, at(10, 32), user)
    capture(db, user, credential, at(11, 0), 95)
    scan(restarted, at(11, 0), user)
    assert [event.decision for event in events(db)] == ['would_hold']
    capture(db, user, credential, at(11, 1), 95)
    scan(restarted, at(11, 1), user)
    scan(restarted, at(11, 1), user)
    rows = events(db)
    assert [event.decision for event in rows] == ['would_hold', 'would_sell_stop_loss']
    assert [event.scheduled_due_at.replace(tzinfo=UTC) for event in rows] == [at(10, 30), at(11, 1)]
    assert [event.next_due_at.replace(tzinfo=UTC) for event in rows] == [at(11, 1), at(11, 31)]
    assert all(facts(event)['execution'] == {
        'authority': 'none', 'fill': None, 'order_submitted': False, 'status': 'not_submitted',
    } for event in rows)
    assert not calls
    for row in (OrderLog, AutomationProfileBuyReservation, AutomationSchedulerSlot, PositionExitRetryJob):
        assert db.query(row).count() == before[row.__tablename__]
    db.refresh(position)
    assert (position.status, position.last_evaluated_at, position.updated_at, position.exit_order_id) == original


def test_same_symbol_isolation_and_account_authority(db, observers):
    first, a = holding(db, 'first')
    second, b = holding(db, 'second')
    disabled, c = holding(db, 'test02-fixture', enabled=False)
    killed, d = holding(db, 'kill-switch', kill=True)
    other, e = holding(db, 'other-order-owner', owner_override=first.id)
    admin, f = holding(db, 'forbidden-admin', role='admin')
    users = [first, second, disabled, killed, other, admin]
    observer = observers(*users)
    now = at(10, 30)
    for index, (user, credential) in enumerate(zip(users, (a, b, c, d, e, f))):
        capture(db, user, credential, now, 95 if index == 0 else 110)
    scan(observer, now, *users)
    assert [(event.owner_user_id, event.decision) for event in events(db)] == [
        (first.id, 'would_sell_stop_loss'), (second.id, 'would_sell_take_profit')]
    assert all(facts(event)['observation']['account_settings']['live_trading_enabled'] is False for event in events(db))
    assert all(facts(event)['observation']['additional_broker_reads'] == 0 for event in events(db))


@pytest.mark.parametrize('problem,reason', [
    ('cold', 'account_snapshot_unavailable'), ('rotation', 'account_snapshot_unavailable'),
    ('scope', 'account_snapshot_unavailable'), ('unreliable', 'account_snapshot_unavailable'),
    ('stale', 'scheduled_snapshot_stale_or_before_due'), ('pre_due', 'scheduled_snapshot_stale_or_before_due'),
    ('no_quote', 'observed_price_unavailable'), ('omitted', 'position_not_confirmed_in_snapshot'),
])
def test_unavailable_evidence_keeps_due_and_retries_when_production_read_arrives(db, observers, problem, reason):
    user, credential = holding(db, 'regular')
    observer = observers(user)
    now = at(10, 32)
    when = (at(10, 30) if problem == 'stale' else at(10, 29) + timedelta(seconds=59)
            if problem == 'pre_due' else now)
    now = at(10, 30) if problem == 'pre_due' else now
    if problem != 'cold':
        capture(db, user, credential, when, None if problem == 'no_quote' else 100,
                scope='admin' if problem == 'scope' else None, reliable=problem != 'unreliable',
                positions=[] if problem == 'omitted' else None)
    if problem == 'rotation':
        credential.encrypted_payload = 'new-credential-in-same-second'
        db.commit()
    scan(observer, now, user)
    scan(observer, now + timedelta(seconds=1), user)
    gap, = events(db)
    assert gap.decision == 'unavailable'
    assert gap.next_due_at == gap.scheduled_due_at
    assert facts(gap)['primary_reason'] == reason
    assert facts(gap)['observation']['broker_read_budget'] == 0
    capture(db, user, credential, now + timedelta(seconds=2), 100)
    scan(observer, now + timedelta(seconds=2), user)
    missing, completed = events(db)
    assert completed.decision == 'would_hold'
    assert completed.scheduled_due_at == missing.scheduled_due_at


@pytest.mark.parametrize('entry,check,due,next_due', [
    (at(15, 29, day=8), at(9, 0), at(9, 0), at(9, 30)),
    (at(15, 29, month=9, day=23), at(9, 0, month=9, day=28),
     at(9, 0, month=9, day=28), at(9, 30, month=9, day=28)),
    (at(15, 29, month=11, day=18), at(10, 0, month=11, day=19),
     at(10, 0, month=11, day=19), at(10, 30, month=11, day=19)),
    (at(15, 30, month=11, day=19), at(16, 10, month=11, day=19),
     at(16, 0, month=11, day=19), at(9, 0, month=11, day=20)),
])
def test_overnight_holidays_and_exceptional_hours(db, observers, entry, check, due, next_due):
    user, credential = holding(db, 'carry', entry=entry)
    observer = observers(user)
    scan(observer, due - timedelta(minutes=1), user)
    assert not events(db)
    if check.month == 9:
        scan(observer, at(10, 30, month=9, day=24), user)
        assert not events(db)
    capture(db, user, credential, check, 101)
    scan(observer, check, user)
    row, = events(db)
    assert row.scheduled_due_at.replace(tzinfo=UTC) == due
    assert row.next_due_at.replace(tzinfo=UTC) == next_due


def test_production_slot_retry_pending_sell_and_version_neutral_export(db, observers, tmp_path):
    user, credential = holding(db, 'production-overlap')
    observer = observers(user)
    profile = AutomationProfileService().selected_owned_profile_schedule(db, owner_user_id=user.id,
        now=at(10, 30))['profile']
    instant = at(10, 30)
    ctx = checkpoints.ExitCheckContext(f'user:{user.id}', user.id, profile,
        'user_scheduled_slot', SCHEDULED_SLOT_POLICY, instant, 'slot-attempt-3',
        slot='10:30', due_at=instant, environment='live', attempt=3)
    checkpoints.record_exit_checks(db, ctx, {'symbol': '323410', 'action': 'sell', 'broker_submit_called': True},
                                   snapshot_reliable=True, completed_at=instant)
    pending = OrderLog(owner_user_id=user.id, broker='kis', market='KR', symbol='323410', side='sell',
                       order_type='market', internal_status='UNKNOWN_STALE')
    db.add(pending)
    db.commit()
    capture(db, user, credential, instant, 95)
    scan(observer, instant, user)
    event, = events(db)
    assert event.decision == 'would_skip'
    assert facts(event)['primary_reason'] == 'pending_production_sell'
    assert event.attempt is None and event.scheduler_slot is None and event.retry_job_id is None
    reference = facts(event)['observation']['production_reference']
    assert (reference['slot'], reference['attempt'], reference['decision']) == ('10:30', 3, 'sell')
    assert facts(event)['execution']['order_submitted'] is False
    pending.internal_status = 'CANCELED'
    db.commit()
    capture(db, user, credential, instant + timedelta(seconds=1), 95)
    scan(observer, instant + timedelta(seconds=1), user)
    out = tmp_path / 'observer-export.json'
    assert main(['--database', checkpoints.checkpoint_database(db), '--account-scope', f'user:{user.id}',
                 '--from-date', '2026-12-09', '--to-date', '2026-12-09', '--output', str(out)]) == 0
    payload = json.loads(out.read_text(encoding='utf-8'))
    assert payload['schema_version'] == 'position-exit-checkpoints-v1'
    assert payload['replay_policies']['hypothetical_standard_30m']['represents_actual_execution'] is False
    assert {event['provenance'] for event in payload['events']} == {
        'persisted_observed_checkpoint', 'persisted_observer_checkpoint'}
    assert len(payload['events']) == 3
    assert any(interval['state'] == 'submission_uncertain' for interval in payload['unresolved_intervals'])
    assert all(event['exit_order_id'] is None for event in payload['events'])


def test_capture_uses_only_existing_scheduled_transport(db, observers, monkeypatch):
    user, old = holding(db, 'scheduled-account')
    db.delete(old)
    db.commit()
    settings = _settings()
    crypto = BrokerCredentialCryptoService(settings)
    _credential(db, user, crypto, 'kis', {'environment': 'live', 'app_key': 'test-key',
        'app_secret': 'test-secret', 'account_no': '11112222', 'account_product_code': '01'})
    observer = observers(user)
    instant = at(10, 30)
    monkeypatch.setattr('app.services.user_broker_account_service._now', lambda: instant)
    class FakeScheduledBroker(FakeBrokerHttp):
        def get(self, url, **kwargs):
            self.gets.append(url)
            if url.endswith(KIS_OPEN_ORDERS_PATH):
                return FakeResponse({'rt_cd': '0', 'output': []})
            assert url.endswith(KIS_BALANCE_PATH)
            return FakeResponse({'rt_cd': '0', 'output1': [{
                'pdno': '323410', 'hldg_qty': '1', 'ord_psbl_qty': '1', 'pchs_avg_pric': '100', 'prpr': '95',
            }], 'output2': [{}]})
    broker = FakeScheduledBroker()
    account = _service(settings, broker)
    with balance_request_source('user_dashboard', display_owner=user.id):
        account.get_broker_snapshot(db, user, 'kis')
    assert not observation._cache
    with balance_request_source('user_scheduler'):
        account.get_broker_snapshot(db, user, 'kis')
    requests_before = len(broker.gets), len(broker.posts)
    scan(observer, instant + timedelta(seconds=1), user)
    row, = events(db)
    assert row.decision == 'would_sell_stop_loss'
    assert len(broker.gets), len(broker.posts) == requests_before
    assert facts(row)['observation']['snapshot_age_seconds'] == 1


def test_windowed_kis_attribution_keeps_owner_and_credential_separate(monkeypatch):
    monkeypatch.setattr(requests_diag, '_groups', requests_diag.OrderedDict())
    clock = [100.]
    monkeypatch.setattr(requests_diag, 'time', type('Clock', (), {'monotonic': lambda: clock[0]}))
    for owner, endpoint, source, code, research in [
        (1, 'inquire-balance', 'user_scheduler', 'EGW00215', False),
        (2, 'inquire-psbl-rvsecncl', 'user_dashboard', None, False),
        (2, 'inquire-time-dailychartprice', 'shadow_market_data', None, True),
        (2, 'inquire-daily-ccld', 'order_sync', None, False),
    ]:
        with balance_request_source(source):
            requests_diag.tracked_kis_call(
                lambda *a, **kw: FakeResponse({'rt_cd': '1' if code else '0', 'msg_cd': code,
                                             'msg1': 'secret account 11112222'}, 500 if code else 200),
                'https://example.invalid/' + endpoint, account=f'user:{owner}', app_key='private-key',
                environment='live', historical=research, research=research,
            )
    groups = requests_diag.kis_request_diagnostics()['groups']
    assert len({group['credential_scope'] for group in groups}) == 1
    assert {'balance', 'open_orders', 'historical_minute', 'order_executions'} == {
        group['endpoint'] for group in groups}
    assert groups[0]['last_failure']['provider_code'] == 'EGW00215'
    assert groups[0]['windows_seconds']['1'] == {'started': 1, 'failed': 1}
    assert groups[2]['workload'] == 'research'
    assert 'private-key' not in json.dumps(groups) and '11112222' not in json.dumps(groups)
    clock[0] += 1
    assert requests_diag.kis_request_diagnostics()['groups'][0]['windows_seconds']['1']['started'] == 0
    clock[0] += 59
    assert requests_diag.kis_request_diagnostics()['groups'] == []


def test_observer_requires_explicit_mode_and_owner_list(db, observers, monkeypatch):
    user, credential = holding(db, 'default-disabled')
    observer = observers(user)
    settings = get_settings()
    instant = at(10, 30)
    monkeypatch.setattr(settings, 'kis_exit_observation_mode', 'disabled')
    capture(db, user, credential, instant, 90)
    scan(observer, instant, user)
    assert not observation._cache and not events(db)
    monkeypatch.setattr(settings, 'kis_exit_observation_mode', 'observe_only')
    monkeypatch.setattr(settings, 'kis_exit_observation_owner_ids', f'{user.id},all')
    scan(observer, instant, user)
    assert observation.observation_owners() == ()
    assert not events(db)


def test_checkpoint_queue_prefers_production_and_bounds_optional_work(db, monkeypatch):
    active, release = Event(), Event()
    seen = []

    def blocked_writer(database, build_rows):
        if not active.is_set():
            active.set()
            if not release.wait(5):
                raise TimeoutError('fixture writer not released')
        seen.append(build_rows)

    monkeypatch.setattr(checkpoints, '_write', blocked_writer)
    database = checkpoints.checkpoint_database(db)
    before = checkpoints.checkpoint_writer_status()['dropped_work']
    try:
        assert checkpoints._enqueue(database, 'active', priority=1)
        assert active.wait(2)
        for index in range(16):
            assert checkpoints._enqueue(database, f'observer-{index}', priority=1)
        assert not checkpoints._enqueue(database, 'excess-observer', priority=1)
        assert checkpoints._enqueue(database, 'production', priority=0)
        assert checkpoints.checkpoint_writer_status()['dropped_work'] == before + 1
    finally:
        release.set()
        assert checkpoints.wait_for_checkpoint_writer(5)
    assert seen[:3] == ['active', 'production', 'observer-0']


def test_protective_sell_and_reconciliation_finish_while_writer_is_stalled(db, monkeypatch):
    harness, scheduler = _canonical_position_harness(db, monkeypatch, current_price=78320)
    entered, release = Event(), Event()
    original = checkpoints._write

    def slow(database, build_rows):
        entered.set()
        if not release.wait(10):
            raise TimeoutError('test stalled writer')
        return original(database, build_rows)

    monkeypatch.setattr(checkpoints, '_write', slow)
    try:
        begin = time.perf_counter()
        output = scheduler.run_once(slot='09:10', now=UTC_NOW)
        assert time.perf_counter() - begin < 5
        assert entered.wait(2)
        assert output['result'] == 'SELL_SUBMITTED'
        assert len(harness.broker.sell_calls) == 1
        assert db.query(OrderLog).filter_by(side='sell').count() == 1
        scheduler.run_once(slot='09:10', now=UTC_NOW)
        assert len(harness.broker.sell_calls) == 1
        assert checkpoints.checkpoint_writer_status()['pending_batches'] >= 1
    finally:
        release.set()
        assert checkpoints.wait_for_checkpoint_writer(5)


def test_protective_sell_is_not_repeated_after_checkpoint_write_failure(db, monkeypatch):
    harness, scheduler = _canonical_position_harness(db, monkeypatch, current_price=78320)

    def fail_write(*args):
        raise OSError('fixture checkpoint storage unavailable')

    monkeypatch.setattr(checkpoints, '_write', fail_write)
    before = checkpoints.checkpoint_writer_status()
    result = scheduler.run_once(slot='09:10', now=UTC_NOW)
    assert result['result'] == 'SELL_SUBMITTED'
    assert checkpoints.wait_for_checkpoint_writer(5)
    after = checkpoints.checkpoint_writer_status()
    assert after['failed_batches'] > before['failed_batches']
    assert after['committed_batches'] == before['committed_batches']
    assert db.query(OrderLog).filter_by(side='sell').count() == 1
    scheduler.run_once(slot='09:10', now=UTC_NOW)
    assert checkpoints.wait_for_checkpoint_writer(5)
    assert len(harness.broker.sell_calls) == 1
    assert db.query(OrderLog).filter_by(side='sell').count() == 1


def test_checkpoint_write_busy_and_sqlite_full_are_diagnostic_only(db, monkeypatch):
    database = checkpoints.checkpoint_database(db)
    ctx = checkpoints.ExitCheckContext('admin', None, {}, 'admin_scheduled_slot', SCHEDULED_SLOT_POLICY,
                                       at(10, 30), 'busy')
    before = checkpoints.checkpoint_writer_status()
    with closing(sqlite3.connect(database, timeout=1)) as busy:
        busy.execute('BEGIN IMMEDIATE')
        checkpoints.enqueue_exit_checks(db, ctx, {'status': 'skipped'})
        assert checkpoints.wait_for_checkpoint_writer(5)
    after_busy = checkpoints.checkpoint_writer_status()
    assert after_busy['failed_batches'] == before['failed_batches'] + 1
    assert after_busy['busy_retries'] == before['busy_retries'] + 2
    assert after_busy['busy_exhausted_batches'] == before['busy_exhausted_batches'] + 1
    assert after_busy['committed_batches'] == before['committed_batches']
    assert after_busy['inserted_rows'] == before['inserted_rows']

    original = checkpoints._write
    sqlite_errors = []

    def full(database, build_rows):
        def configure(conn):
            conn.execute('PRAGMA max_page_count=' + str(conn.execute('PRAGMA page_count').fetchone()[0]))
            page_size = conn.execute('PRAGMA page_size').fetchone()[0]
            free_pages = conn.execute('PRAGMA freelist_count').fetchone()[0]
            rows = build_rows(conn)
            # Deleted rows in other tests can leave reusable pages in this database.
            rows[0]['evidence_json'] = 'x' * ((free_pages + 1) * page_size)
            return rows
        try:
            original(database, configure)
        except sqlite3.Error as exc:
            sqlite_errors.append(exc.sqlite_errorcode)
            raise

    monkeypatch.setattr(checkpoints, '_write', full)
    checkpoints.enqueue_exit_checks(db, ctx, {'status': 'skipped'})
    assert checkpoints.wait_for_checkpoint_writer(5)
    assert sqlite_errors == [sqlite3.SQLITE_FULL]
    after_full = checkpoints.checkpoint_writer_status()
    assert after_full['failed_batches'] == before['failed_batches'] + 2
    assert after_full['busy_exhausted_batches'] == after_busy['busy_exhausted_batches']
    assert after_full['busy_retries'] == after_busy['busy_retries']
    assert db.query(PositionExitCheckEvent).count() == 0


def test_short_sqlite_lock_is_retried_on_worker(db, monkeypatch):
    database = checkpoints.checkpoint_database(db)
    ctx = checkpoints.ExitCheckContext('admin', None, {}, 'admin_scheduled_slot', SCHEDULED_SLOT_POLICY,
                                       at(10, 30), 'busy-then-available')
    attempted, unlocked = Event(), Event()
    original = checkpoints._write

    def notify(database, build_rows):
        try:
            return original(database, build_rows)
        except sqlite3.OperationalError:
            attempted.set()
            assert unlocked.wait(5)
            raise

    monkeypatch.setattr(checkpoints, '_write', notify)
    before = checkpoints.checkpoint_writer_status()
    try:
        with closing(sqlite3.connect(database, timeout=1)) as busy:
            busy.execute('BEGIN IMMEDIATE')
            checkpoints.enqueue_exit_checks(db, ctx, {'status': 'skipped'})
            assert attempted.wait(5)
    finally:
        unlocked.set()
    assert checkpoints.wait_for_checkpoint_writer(5)
    after = checkpoints.checkpoint_writer_status()
    assert after['busy_retries'] == before['busy_retries'] + 1
    assert after['busy_exhausted_batches'] == before['busy_exhausted_batches']
    assert after['committed_batches'] == before['committed_batches'] + 1
    assert after['inserted_rows'] == before['inserted_rows'] + 1
    row = db.query(PositionExitCheckEvent).one()
    assert row.evaluation_started_at.replace(tzinfo=UTC) == ctx.started_at.astimezone(UTC)


def test_checkpoint_writer_counts_committed_rows_and_duplicates(db):
    ctx = checkpoints.ExitCheckContext('admin', None, {}, 'admin_scheduled_slot', SCHEDULED_SLOT_POLICY,
                                       at(10, 30), 'idempotent')
    before = checkpoints.checkpoint_writer_status()
    checkpoints.enqueue_exit_checks(db, ctx, {'status': 'skipped'})
    assert checkpoints.wait_for_checkpoint_writer(5)
    first = db.query(PositionExitCheckEvent).one()
    original = (first.id, first.evaluation_completed_at, first.persisted_at)
    checkpoints.enqueue_exit_checks(db, ctx, {'status': 'skipped'})
    assert checkpoints.wait_for_checkpoint_writer(5)
    after = checkpoints.checkpoint_writer_status()
    stored = db.query(PositionExitCheckEvent).populate_existing().one()
    assert (stored.id, stored.evaluation_completed_at, stored.persisted_at) == original
    assert after['committed_batches'] == after['written_batches'] == before['committed_batches'] + 2
    assert after['inserted_rows'] == before['inserted_rows'] + 1
    assert after['duplicate_rows'] == before['duplicate_rows'] + 1
    assert after['pending_batches'] == after['queued_batches'] == 0


def test_checkpoint_diagnostics_requires_admin_session(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routes.kis import router
    from app.services.auth_service import create_session

    app = FastAPI()
    app.include_router(router)
    route = '/kis/exit-observation/diagnostics'
    cookie_name = get_settings().session_cookie_name
    user_token = create_session(db, _user(db, 'diagnostic-fixture-user'))
    admin_token = create_session(db, _user(db, 'diagnostic-fixture-admin', role='admin'))
    with TestClient(app) as client:
        assert client.get(route).status_code == 401
        client.cookies.set(cookie_name, user_token)
        assert client.get(route).status_code == 403
        client.cookies.set(cookie_name, admin_token)
        response = client.get(route)
    assert response.status_code == 200
    writer = response.json()['checkpoint_writer']
    assert writer['committed_batches'] == writer['written_batches']
    assert {'queued_batches', 'pending_batches', 'inserted_rows', 'duplicate_rows',
            'busy_retries', 'busy_exhausted_batches', 'failed_batches', 'dropped_work'} <= writer.keys()
    assert user_token not in response.text and admin_token not in response.text
