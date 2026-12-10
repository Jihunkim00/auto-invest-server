import json
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from app.db.database import SessionLocal
from app.db.models import OrderLog, PositionLifecycle
from app.scripts.export_position_exit_checkpoints import main
from app.services import position_exit_checkpoint_service as checkpoints
from app.services.kis_persisted_fill_evidence import persisted_kis_fill_evidence
from app.services.observer_entry_anchor import aware_timestamp
from app.services.observer_market_prices import MarketPriceObservations
from app.services.user_exit_observer import UserExitObserver, observer_status
from app.tests.integration.test_pr146_exit_observer import at, capture, db, events, facts, holding, observers, scan


def set_broker_fill(db, user, entry, *, clock='100000'):
    order = db.get(OrderLog, 100 + user.id)
    order.kis_odno = '54321'
    order.filled_at = None
    order.last_sync_payload = json.dumps({
        'inquiry': {'provider': 'kis', 'environment': 'live', 'owner_user_id': user.id,
                    'broker_account_id': f'user:{user.id}:kis:KR', 'complete': True},
        'matched_order': {'ord_dt': entry.strftime('%Y%m%d'), 'ccld_tmd': clock, 'odno': '54321', 'pdno': '323410',
                          'sll_buy_dvsn_cd': '02', 'ord_qty': '1', 'tot_ccld_qty': '1', 'avg_ccld_prc': '100'},
    })
    db.commit()
    return order


def test_exchange_iso_fill_schedules_observer_without_changing_fill_api(db, observers):
    user, credential = holding(db, 'verified-fill')
    broker_order = set_broker_fill(db, user, at(10, 0))
    assert persisted_kis_fill_evidence(broker_order, json.loads(broker_order.last_sync_payload), 'live')[
        'filled_at'] == '2026-12-09T10:00:00+09:00'
    observer = observers(user)
    capture(db, user, credential, at(10, 30), 100)
    scan(observer, at(10, 30), user)
    event, = events(db)
    assert event.scheduled_due_at.replace(tzinfo=UTC) == at(10, 30)
    assert facts(event)['position']['entry_time_source'] == 'kis_execution_evidence'


@pytest.mark.parametrize('value', ['2026-12-09T10:00:00+09:00', '2026-12-09T01:00:00Z',
                                  datetime(2026, 12, 9, 1, tzinfo=UTC)])
def test_observer_timestamp_requires_explicit_offset_and_normalizes_to_utc(value):
    assert aware_timestamp(value) == at(10, 0)
    assert aware_timestamp(value).tzinfo is UTC


@pytest.mark.parametrize('value', [None, '2026-12-09', '2026-12-09T10:00:00', '2026-13-01T10:00:00+09:00',
                                  '2026-12-09T10:00:00+99:00', datetime(2026, 12, 9, 1)])
def test_observer_rejects_missing_naive_and_malformed_timestamps(value):
    assert aware_timestamp(value) is None


@pytest.mark.parametrize('clock', ['', '103001', '095954', '99BAD'])
def test_same_session_without_valid_instant_does_not_manufacture_entry(db, observers, clock):
    user, credential = holding(db, 'same-day-anchor')
    broker_order = set_broker_fill(db, user, at(10, 0), clock=clock)
    position = db.get(PositionLifecycle, broker_order.id)
    position.opened_at = broker_order.submitted_at - timedelta(minutes=5)
    db.commit()
    observer = observers(user)
    capture(db, user, credential, at(10, 30), 95)
    scan(observer, at(10, 30), user)
    event, = events(db)
    assert event.decision == 'unavailable'
    assert facts(event)['primary_reason'] == 'entry_anchor_unavailable'
    assert facts(event)['position']['entry_at'] is None


@pytest.mark.parametrize('source', ['matched_history', 'automatic_reconciliation'])
def test_verified_prior_trade_date_anchors_exceptional_open_without_fill_clock(db, observers, source):
    prior = at(14, 0, month=11, day=18)
    user, credential = holding(db, 'overnight-date', entry=prior)
    broker_order = set_broker_fill(db, user, prior, clock='')
    position = db.get(PositionLifecycle, broker_order.id)
    position.opened_at = broker_order.submitted_at - timedelta(minutes=5)
    if source == 'automatic_reconciliation':
        broker_order.request_payload = '{"credential_environment":"live"}'
        broker_order.last_sync_payload = json.dumps({'automatic_reconciliation': {
            'scope': f'user:{user.id}', 'local_order_id': broker_order.id, 'reason': None, 'to_status': 'FILLED',
            'evidence_type': 'complete_daily_execution_history', 'synced_at': prior.isoformat(),
            'filled_qty': 1, 'remaining_qty': 0,
            'broker_evidence': {'ord_dt': '20261118', 'ord_tmd': '135955', 'pdno': '323410', 'sll_buy_dvsn_cd': '02',
                                'ord_qty': '1', 'tot_ccld_qty': '1', 'rmn_qty': '0'},
        }})
    db.commit()
    observer = observers(user)
    open_time = at(10, 0, month=11, day=19)
    scan(observer, open_time - timedelta(seconds=1), user)
    assert not events(db)
    capture(db, user, credential, open_time, 100)
    scan(observer, open_time, user)
    event, = events(db)
    assert event.scheduled_due_at.replace(tzinfo=UTC) == open_time
    position_facts = facts(event)['position']
    assert position_facts['entry_precision'] == 'day'
    assert position_facts['entry_trading_date'] == '2026-11-18'
    assert position_facts['entry_at'] is None
    assert broker_order.filled_at is None


def public_quote(at_time, price=90, *, symbol='323410', env='live', trade_at=None):
    return {'provider': 'kis', 'environment': env, 'symbol': symbol, 'current_price': price,
            'quote_received_at': at_time.isoformat(), 'raw_status': 'ok',
            'quote_timestamp_source': 'broker_trade_time' if trade_at else 'local_receipt',
            'quote_broker_session_date': trade_at.strftime('%Y%m%d') if trade_at else None,
            'quote_broker_time': trade_at.strftime('%H%M%S') if trade_at else None}


def test_public_price_is_shared_but_fresh_holdings_and_order_state_are_owner_scoped(db, observers):
    first, first_credential = holding(db, 'market-first')
    second, second_credential = holding(db, 'market-second')
    second_position = db.get(PositionLifecycle, 100 + second.id)
    second_position.entry_price = second_position.cost_basis = 80
    db.commit()
    observer = observers(first, second)
    observer.prices = MarketPriceObservations()
    now = at(10, 30)
    assert observer.prices.publish_domestic_quote(public_quote(now, trade_at=now))
    capture(db, first, first_credential, now, None)
    capture(db, second, second_credential, now - timedelta(minutes=1), 80)
    scan(observer, now, first, second)
    a, b = map(facts, events(db))
    assert a['price']['version'] == b['price']['version']
    assert a['price']['event_time_verified'] is True
    assert a['coverage_measurement']['complete_observation'] is True
    assert a['research_threshold_decision'] == 'would_sell_stop_loss'
    assert b['research_threshold_decision'] == 'would_sell_take_profit'
    assert b['coverage_measurement'] == {
        'standard_index': None, 'account_position_confirmed': False, 'complete_observation': False,
        'market_price_available': True,
    }
    assert b['account_evidence']['position_state'] == 'stale'
    assert b['account_evidence']['quantity'] is None
    assert b['account_evidence']['open_orders_state'] == 'unknown'
    assert all(x['account_evidence']['execution_readiness'] == 'unavailable' for x in (a, b))
    assert all(not x['execution']['order_submitted'] for x in (a, b))


def test_market_quote_present_with_pending_production_sell_stays_research_only(db, observers):
    user, credential = holding(db, 'market-pending')
    observer = observers(user)
    observer.prices = MarketPriceObservations()
    db.add(OrderLog(owner_user_id=user.id, broker='kis', market='KR', symbol='323410', side='sell',
                    order_type='market', internal_status='UNKNOWN_STALE'))
    db.commit()
    now = at(10, 30)
    observer.prices.publish_domestic_quote(public_quote(now))
    capture(db, user, credential, now, None)
    scan(observer, now, user)
    event, = events(db)
    assert event.decision == 'would_skip'
    assert facts(event)['account_evidence']['open_orders_state'] == 'blocked'
    assert facts(event)['research_threshold_decision'] == 'would_sell_stop_loss'
    assert db.query(OrderLog).count() == 2


def test_reading_price_never_uses_paper_symbol_or_old_exchange_tick_for_live(db, observers):
    user, credential = holding(db, 'market-clock')
    observer = observers(user)
    observer.prices = MarketPriceObservations(capacity=2)
    instant = at(10, 30)
    assert observer.prices.publish_domestic_quote(public_quote(instant, env='paper'))
    assert observer.prices.publish_domestic_quote(public_quote(instant, symbol='005930'))
    assert observer.prices.publish_domestic_quote(public_quote(instant, trade_at=instant - timedelta(minutes=2)))
    capture(db, user, credential, instant, None)
    scan(observer, instant, user)
    event, = events(db)
    data = facts(event)
    assert event.decision == 'unavailable'
    assert data['price']['state'] == 'stale'
    assert data['position']['observed_price'] is None
    assert data['coverage_measurement']['account_position_confirmed'] is True
    assert observer.prices.read('323410', environment='paper', due=instant, now=instant)[1] == 'missing'


def test_opt_in_fixture_requests_yield_to_production_share_flight_and_obey_budget():
    started, released = Event(), Event()
    calls = []
    instant = at(10, 30)
    production_busy = [True]

    def fake_load(key):
        calls.append(key)
        started.set()
        assert released.wait(timeout=5)
        return public_quote(instant)

    cache = MarketPriceObservations(loader=fake_load, request_budget=1, production_busy=lambda: production_busy[0])
    def read(symbol='323410', now=instant):
        return cache.read(symbol, environment='live', due=now, now=now, allow_injected=True)[1]

    assert MarketPriceObservations(loader=fake_load).read(
        '323410', environment='live', due=instant, now=instant, allow_injected=True)[1] == 'budget_exhausted'
    assert read() == 'deferred_production'
    production_busy[0] = False
    outputs = []
    worker = Thread(target=lambda: outputs.append(read()), daemon=True)
    worker.start()
    try:
        assert started.wait(timeout=5)
        assert read() == 'deferred_inflight'
    finally:
        released.set()
        worker.join(timeout=5)
    assert outputs == ['fresh'] and read() == 'fresh' and len(calls) == 1
    assert read('005930', instant + timedelta(minutes=30)) == 'budget_exhausted'


def test_price_fixture_defers_after_provider_failure():
    def offline(_key):
        raise TimeoutError
    at_time = at(10, 30)
    cache = MarketPriceObservations(loader=offline, request_budget=2)
    def read(now):
        return cache.read('323410', environment='live', due=at_time, now=now, allow_injected=True)[1]
    assert read(at_time) == 'provider_error'
    assert read(at_time + timedelta(seconds=20)) == 'provider_backoff'
    assert read(at_time + timedelta(seconds=60)) == 'already_attempted'


def test_production_domestic_quote_publishes_only_public_fields(monkeypatch):
    from app.brokers.kis_client import KisClient
    from app.services import observer_market_prices as prices
    cache = MarketPriceObservations()
    monkeypatch.setattr(prices, 'market_price_observations', cache)
    fake_client = SimpleNamespace(settings=SimpleNamespace(kis_env='live', kis_exit_observation_mode='observe_only'),
                                  request_get=lambda *a, **k: {'output': {'stck_prpr': '100', 'account_no': 'fake'}},
                                  _timestamp_from_output=lambda _output: None)
    reply = KisClient.get_domestic_stock_price(fake_client, '323410')
    receipt = aware_timestamp(reply['quote_received_at'])
    observed, state = cache.read('323410', environment='live', due=receipt, now=receipt)
    assert state == 'fresh' and observed.price == 100
    assert set(vars(observed)) == {'price', 'received_at', 'event_at', 'source', 'scope'}


def test_standard_opportunities_expose_missed_windows_and_survive_read_only_export(db, observers, tmp_path):
    user, credential = holding(db, 'standard-gaps', entry=at(14, 0, day=8))
    observer = observers(user)
    observer.prices = MarketPriceObservations()
    instant = at(10, 0) + timedelta(seconds=20)
    # The first tick is late. The independent policy preserves its 09:00 due,
    # and the standardized 10:00 result leaves 09:00 and 09:30 uncovered.
    observer.prices.publish_domestic_quote(public_quote(instant))
    capture(db, user, credential, instant, None)
    before = observer_status()['counts'].get('standard_duplicates_suppressed', 0)
    scan(observer, instant, user)
    scan(observer, instant, user)
    event, = events(db)
    assert event.scheduled_due_at.replace(tzinfo=UTC) == at(9, 0)
    assert event.evaluation_started_at.replace(tzinfo=UTC) == instant
    assert observer_status()['counts']['standard_duplicates_suppressed'] > before
    output = tmp_path / 'coverage-export.json'
    assert main(['--database', checkpoints.checkpoint_database(db), '--account-scope', f'user:{user.id}',
                 '--from-date', '2026-12-09', '--to-date', '2026-12-09', '--output', str(output)]) == 0
    export = json.loads(output.read_text(encoding='utf-8'))
    assert export['schema_version'] == 'position-exit-checkpoints-v1'
    assert len(export['events']) == 1
    summary = export['observer_standardized_coverage']
    assert summary['expected_through_last_recorded_window'] == 3 and summary['unsampled_opportunities'] == 2
    assert summary['market_price_coverage'] == summary['complete_observation_coverage'] == 1 / 3
    assert summary['persisted_events'] == 1


def test_observer_account_error_isolated_from_other_owners(db, observers, monkeypatch):
    broken, _ = holding(db, 'broken-one')
    healthy, credential = holding(db, 'healthy-two')
    observer = observers(broken, healthy)
    original = UserExitObserver._account
    def account(service, db, database, owner, *args):
        if owner == broken.id:
            raise TypeError('fixture observer error')
        return original(service, db, database, owner, *args)
    monkeypatch.setattr(UserExitObserver, '_account', account)
    capture(db, healthy, credential, at(10, 30), 100)
    scan(observer, at(10, 30), broken, healthy)
    event, = events(db)
    assert event.owner_user_id == healthy.id


def test_standard_queue_failure_does_not_count_as_persisted(db, observers, monkeypatch):
    user, credential = holding(db, 'failed-coverage-writer')
    observer = observers(user)
    instant = at(10, 30)
    capture(db, user, credential, instant, 100)
    before = checkpoints.checkpoint_writer_status()
    def fail(*args):
        raise OSError('simulated disk failure')
    monkeypatch.setattr(checkpoints, '_write', fail)
    scan(observer, instant, user)
    after = checkpoints.checkpoint_writer_status()
    assert after['failed_batches'] == before['failed_batches'] + 2
    assert after['inserted_observer_events'] == before['inserted_observer_events']
    assert after['inserted_standard_coverage_events'] == before['inserted_standard_coverage_events']
    assert not events(db)
