"""Concurrent authenticated routes and account safety reads over fake KIS transport."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
from statistics import median
from threading import Barrier, Lock
from time import monotonic, sleep
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import requests

from app.brokers import kis_request_coordinator as pacing
from app.brokers.kis_balance_coordination import balance_request_source
from app.db.database import SessionLocal
from app.db.models import OrderLog, User, UserAutoTradingSlotClaim
from app.routes import auth, kis, user_brokers
from app.services.auth_service import hash_password
from app.services.user_auto_trading_scheduler_service import UserAutoTradingSchedulerService
from app.tests.test_user_auto_trading_scheduler_pr129 import _configure_user, _set_profile_schedule
from app.tests.test_user_broker_accounts import FakeBrokerHttp, FakeResponse, _credential, _service, _settings


class WorkloadKisHttp(FakeBrokerHttp):
    def __init__(self, accounts):
        super().__init__()
        self.accounts = accounts
        self.lock = Lock()
        self.active = 0
        self.peak = 0

    def get(self, url, **kwargs):
        key = kwargs['headers']['appkey']
        cano, number = self.accounts[key]
        assert kwargs['params']['CANO'] == cano
        assert kwargs['headers']['authorization'] == f'Bearer token-{key}-1'
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            sleep(.012)
            if url.endswith('inquire-daily-ccld'):
                self.gets.append({'url': url, **kwargs})
                assert kwargs['params']['ODNO'] == str(number)
                return FakeResponse({'rt_cd': '0', 'output1': [{'odno': str(number)}]})
            response = super().get(url, **kwargs)
            if url.endswith('inquire-balance'):
                response.body['output2']['dnca_tot_amt'] = str(number * 100)
                response.body['output1'][0]['hldg_qty'] = str(number)
            else:
                response.body['output'][0]['odno'] = str(number)
            return response
        finally:
            with self.lock:
                self.active -= 1


@pytest.mark.parametrize('active_count', [1, 2, 3, 5])
def test_concurrent_login_dashboard_schedule_and_protective_verification(
    active_count, monkeypatch, fake_kis_admin_credentials,
):
    settings = _settings()
    password = 'isolated workload fixture password'
    password_hash = hash_password(password)
    names = ['admin', *(f'test{number:02d}' for number in range(1, active_count))]
    accounts = {fake_kis_admin_credentials.kis_app_key: (fake_kis_admin_credentials.kis_account_no, 10)}
    broker = WorkloadKisHttp(accounts)
    account_service = _service(settings, broker)
    with SessionLocal() as db:
        owner_ids = {}
        for index, name in enumerate([*names, 'disabled']):
            is_admin = name == 'admin'
            owner = User(username=name, role='admin' if is_admin else 'user',
                         enabled=True, setup_completed=True, password_hash=password_hash)
            db.add(owner)
            db.commit()
            owner_ids[name] = owner.id
            if is_admin:
                continue
            _configure_user(db, owner, mode='live', live_enabled=True, kill_switch=False, confirmed=True)
            _set_profile_schedule(db, owner, ['11:30', f'13:{30 + index:02d}'])
            key, cano = f'fake-{name}-key', f'{owner.id:08d}'
            accounts[key] = (cano, index + 10)
            _credential(db, owner, account_service.crypto, 'kis', {
                'environment': 'live', 'app_key': key, 'app_secret': f'fake-{name}-secret',
                'hts_id': f'fake-{name}', 'account_no': cano, 'account_product_code': '01',
            })
            if name == 'disabled':
                owner.enabled = False
                db.commit()

    app = FastAPI()
    for router in (auth.router, kis.router, user_brokers.router):
        app.include_router(router)
    app.dependency_overrides[user_brokers.get_user_broker_account_service] = lambda: account_service
    monkeypatch.setattr(requests, 'get', broker.get)
    monkeypatch.setattr(requests, 'post', broker.post)
    # Preserve default one-at-a-time pacing and deadlines on an accelerated clock.
    speed = 4
    origin = monotonic()
    gate = pacing.KisRequestCoordinator(pacing.RequestPolicy(), clock=lambda: (monotonic() - origin) * speed,
                                        sleep=lambda value: sleep(value / speed))
    gate.wait = lambda duration: gate.condition.wait(duration / speed)
    monkeypatch.setattr(pacing, 'coordinator', gate)
    login_clients = {name: TestClient(app) for name in names}

    def login(name):
        started = monotonic()
        response = login_clients[name].post('/auth/login', json={'username': name, 'password': password})
        assert response.status_code == 200
        return (monotonic() - started) * 1000

    with ThreadPoolExecutor(max_workers=active_count) as pool:
        login_ms = list(pool.map(login, names))
    assert not broker.gets and not broker.posts
    assert TestClient(app).post('/auth/login', json={'username': 'disabled', 'password': password}).status_code == 401
    assert TestClient(app).get('/kis/account/balance').status_code == 401
    for name in names[1:]:
        assert login_clients[name].get('/kis/account/balance').status_code == 403

    scheduler = UserAutoTradingSchedulerService(account_service=account_service)
    trading_day = date(2026, 10, 21)
    now = datetime(2026, 10, 21, 11, 25, tzinfo=ZoneInfo('Asia/Seoul'))
    with SessionLocal() as db:
        discovered = scheduler._eligible_user_profiles(db, provider='kis', market='KR', now=now)
        assert [owner.id for owner, _, _ in discovered] == [owner_ids[name] for name in names[1:]]
        for index, (_, _, profile) in enumerate(discovered, start=1):
            assert scheduler._profile_analysis_times(profile) == {'11:30', f'13:{30 + index:02d}'}

    launch = Barrier(3 * active_count + 1)

    def concurrent_login(name):
        launch.wait(10)
        response = TestClient(app).post('/auth/login', json={'username': name, 'password': password})
        assert response.status_code == 200 and response.json()['authenticated'] is True

    def dashboard(name):
        launch.wait(10)
        client = login_clients[name]
        if name == 'admin':
            first = client.get('/kis/account/balance?refresh_source=login').json()
            positions = client.get('/kis/account/positions?refresh_source=login').json()
            orders = client.get('/kis/account/open-orders?refresh_source=login').json()
            if first['data_status'] == 'fresh':
                assert first['cash'] == 1000
            if positions['data_status'] == 'fresh':
                assert positions['positions'][0]['qty'] == 10
            if orders['data_status'] == 'fresh':
                assert orders['orders'][0]['order_id'] == '10'
            return [first, positions, orders]
        index = names.index(name) + 10
        result = client.get('/users/me/brokers/kis/account?refresh_source=login')
        assert result.status_code == 200
        payload = result.json()
        if payload['data_status'] == 'fresh':
            assert payload['account']['cash'] == index * 100
            assert payload['positions'][0]['quantity'] == index
            assert payload['open_orders'][0]['broker_order_id'] == str(index)
        else:
            assert payload['account'] is None and payload['positions'] is None and payload['open_orders'] is None
        return [payload]

    def scheduled_read(name):
        launch.wait(10)
        with SessionLocal() as db:
            if name == 'admin':
                with balance_request_source('admin_entry_positions', slot='11:30'):
                    return kis._client(db).list_positions()[0]['qty']
            user_id = owner_ids[name]
            slot = dict(user_id=user_id, provider='kis', market='KR',
                        trading_date=trading_day.isoformat(), scheduler_slot='11:30')
            claim = scheduler._claim(db, **slot)
            assert claim is not None
            assert scheduler._claim(db, **slot) is None
            with balance_request_source('user_scheduler', slot=claim.scheduler_slot, operation=claim.run_key):
                owner = db.get(User, user_id)
                quantity = account_service.get_broker_snapshot(db, owner, 'kis')['positions'][0]['quantity']
            scheduler._finish_claim(db, claim, {'result': 'hold'})
            return quantity

    def protective_verification():
        launch.wait(10)
        with SessionLocal() as db, balance_request_source('sell_submit_verification', slot='11:30'):
            result = kis._client(db).inquire_daily_order_executions(
                order_no='10', start_date=trading_day, end_date=trading_day,
            )
            assert result['complete'] and result['orders'][0]['odno'] == '10'

    with ThreadPoolExecutor(max_workers=3 * active_count + 1) as pool:
        dashboards = [pool.submit(dashboard, name) for name in names]
        schedules = [pool.submit(scheduled_read, name) for name in names]
        logins = [pool.submit(concurrent_login, name) for name in names]
        verification = pool.submit(protective_verification)
        verification.result(20)
        for future in logins:
            future.result(20)
        assert [future.result(20) for future in schedules] == list(range(10, 10 + active_count))
        statuses = []
        for future in dashboards:
            for payload in future.result(20):
                statuses.append(payload['data_status'])
                assert payload['execution_usable'] is False
        assert 'fresh' in statuses
        assert set(statuses) <= ({'fresh', 'unavailable'} if active_count == 5 else {'fresh'})

    calls = Counter((item['headers']['appkey'], item['url'].rsplit('/', 1)[-1]) for item in broker.gets)
    assert broker.peak == 1
    if active_count < 5:
        assert sum(calls.values()) == 4 * active_count
    else:
        assert 2 * active_count < sum(calls.values()) <= 4 * active_count + 1
    assert all('disabled' not in key for key, _ in calls)
    assert sum(broker.token_counts.values()) == active_count
    assert all(post['url'].endswith('/tokenP') for post in broker.posts)
    with SessionLocal() as db:
        claims = db.query(UserAutoTradingSlotClaim).all()
        assert {claim.user_id for claim in claims} == {owner_ids[name] for name in names[1:]}
        assert all(claim.scheduler_slot == '11:30' and claim.status == 'completed' for claim in claims)
        assert db.query(OrderLog).count() == 0
    events = gate.diagnostics()['recent_dispatches_and_failures']
    safety = next(event for event in events if event['source'] == 'sell_submit_verification'
                  and event['endpoint'] == 'order_executions')
    assert safety['priority'] == 0
    assert all(event['failure'] is None for event in events)
    print(json.dumps({'accounts': active_count, 'fake_physical_gets': len(broker.gets),
                      'token_grants': len(broker.posts), 'display_states': dict(Counter(statuses)),
                      'application_login_ms_p50': round(median(login_ms), 1),
                      'application_login_ms_p95_max': round(max(login_ms), 1),
                      'protective_queue_ms_virtual': safety['queue_wait_ms']}))
