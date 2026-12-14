"""Offline PR147/PR148 transport comparison. All HTTP responses are synthetic."""

from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from statistics import median
from subprocess import check_output
import sys
from threading import Barrier, Lock
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.brokers import kis_request_coordinator as pacing
from app.brokers.kis_balance_coordination import balance_request_source, read_display_snapshot, share_display_balance
from app.brokers.kis_request_diagnostics import tracked_kis_call


PARENT = '93e15d4f1caa1ea72d4efad69b22d849d7bd2451'
LEDGER = {'inquire-balance', 'inquire-psbl-order', 'inquire-psbl-rvsecncl', 'inquire-daily-ccld'}
POLICIES = ('credential', 'ledger', 'temporary_outage', 'slow_optional')


class Reply:
    def __init__(self, code=None):
        self.status_code = 500 if code else 200
        self.headers = {'Retry-After': '2'} if code else {}
        self.payload = {'rt_cd': '1', 'msg_cd': code} if code else {'rt_cd': '0'}

    def json(self):
        return self.payload


class SimulatedProvider:
    def __init__(self, policy, clock, wait):
        self.policy, self.clock, self.wait = policy, clock, wait
        self.lock = Lock()
        self.starts, self.last_by_credential = [], {}
        self.last_ledger = float('-inf')
        self.inflight = self.peak_inflight = 0
        self.failures = Counter()

    def send(self, url, *, headers, timeout):
        endpoint = url.rsplit('/', 1)[-1]
        key, optional = headers['appkey'], headers['scenario'] == 'dashboard'
        ledger = endpoint in LEDGER
        with self.lock:
            now = self.clock()
            self.starts.append(now)
            code = None
            if self.policy == 'credential' and now - self.last_by_credential.get(key, -100) < .8:
                code = 'EGW00201'
            if ledger and (self.policy == 'ledger' and (self.inflight > 0 or now - self.last_ledger < 1)
                           or self.policy == 'temporary_outage' and now < 2.5):
                code = 'EGW00215'
            self.last_by_credential[key] = now
            if ledger:
                self.inflight += 1
                self.peak_inflight = max(self.peak_inflight, self.inflight)
                self.last_ledger = now
            if code:
                self.failures[code] += 1
        try:
            self.wait(min(timeout, 2.5 if self.policy == 'slow_optional' and optional else .25))
            return Reply(code)
        finally:
            if ledger:
                with self.lock:
                    self.inflight -= 1


def stats(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return [round(value, 2) for value in (median(ordered), ordered[(95 * len(ordered) - 1) // 100], ordered[-1])]


def compare(legacy_track, version, policy, size):
    origin, speed = monotonic(), 8
    clock = lambda: (monotonic() - origin) * speed
    pause = lambda duration: sleep(duration / speed)
    gate = pacing.KisRequestCoordinator(pacing.RequestPolicy(), clock=clock, sleep=pause, jitter=lambda *_: 0)
    gate.wait = lambda duration: gate.condition.wait(duration / speed)
    pacing.coordinator = gate
    provider = SimulatedProvider(policy, clock, pause)
    legacy = version == 'PR147'
    track = legacy_track if legacy else tracked_kis_call
    barrier = Barrier(size * 2 + 2)
    timings, counters = {}, Counter()
    result_lock = Lock()

    def request(owner, endpoint, category):
        account = 'admin' if owner == 0 else f'user:{owner}'
        key = f'fake-credential-{owner}'
        return track(provider.send, f'https://kis.example.invalid/{endpoint}', account=account,
                     app_key=key, environment='live', research=category == 'research',
                     headers={'appkey': key, 'scenario': category}, timeout=10)

    def record(name, value):
        with result_lock:
            timings.setdefault(name, []).append(value)

    def refresh(owner, started):
        scope = f'{policy}/{version}/{size}/account-{owner}'
        source = 'admin_dashboard' if owner == 0 else 'login_account_refresh'
        first = True

        def balance():
            nonlocal first
            result = request(owner, 'inquire-balance', 'dashboard')
            if first and result.status_code == 200:
                record('first_balance', clock() - started)
                first = False
            return result.status_code == 200

        def read():
            balance_ok = share_display_balance(scope, 'balance', balance) if legacy else balance()
            # The parent admin dashboard obtains holdings through a second
            # sequential balance request. User dashboard already groups them.
            positions_ok = balance() if legacy and owner == 0 else balance_ok
            orders = request(owner, 'inquire-psbl-rvsecncl', 'dashboard')
            return balance_ok and positions_ok and orders.status_code == 200

        with balance_request_source(source, display_owner=owner + 1):
            # Two compatible dashboard reads per authenticated account.
            for _ in range(2):
                begin = clock()
                try:
                    if legacy:
                        success = read()
                    else:
                        def verified():
                            if not read():
                                raise pacing.KisRequestDeferred('fake_transient_provider_response')
                            return True

                        success, _ = read_display_snapshot(scope, 'account', verified)
                except pacing.KisRequestDeferred:
                    success = False
                record('dashboard', clock() - begin)
                with result_lock:
                    counters['refresh_successes'] += int(bool(success))

    def worker(owner, category):
        barrier.wait()
        started = clock()
        try:
            if category == 'dashboard':
                record('app_login_only', clock() - started)
                refresh(owner, started)
                return
            source, endpoints = {
                'scheduler': ('held_position_monitor', ('inquire-balance', 'inquire-psbl-order')),
                'protective': ('sell_submit_verification', ('inquire-daily-ccld',)),
                'research': ('shadow_market_data', ('inquire-time-dailychartprice',)),
            }[category]
            # Model an urgent verification reaching the queue after the burst starts.
            if category == 'protective':
                pause(.40)
                started = clock()
            elif category == 'research':
                pause(.15)
            with balance_request_source(source):
                for endpoint in endpoints:
                    response = request(owner, endpoint, category)
                    if category == 'protective':
                        with result_lock:
                            counters['protective_successes'] += int(response.status_code == 200)
        except pacing.KisRequestDeferred:
            with result_lock:
                counters[f'{category}_deferrals'] += 1
        finally:
            if category != 'dashboard':
                record(category, clock() - started)

    jobs = [(owner, category) for owner in range(size) for category in ('dashboard', 'scheduler')]
    jobs.extend([(0, 'protective'), (0, 'research')])
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        for future in [pool.submit(worker, *job) for job in jobs]:
            future.result(45)

    diagnostics = gate.diagnostics()
    recent = diagnostics['recent_dispatches_and_failures']
    scheduler_waits = [event['queue_wait_ms'] / 1000 for event in recent if event['source'] == 'held_position_monitor']
    starts, peak = deque(), 0
    for now in provider.starts:
        starts.append(now)
        while starts and starts[0] <= now - 1:
            starts.popleft()
        peak = max(peak, len(starts))
    return {
        'version': version, 'policy': policy, 'accounts': size,
        'logical_reads': 4 * size + 2, 'physical_requests': len(provider.starts),
        'compatible_dashboard_reuses': diagnostics['counts'].get('display_cache_hits', 0),
        'peak_starts_per_second': peak, 'peak_ledger_concurrency': provider.peak_inflight,
        'successful_refreshes': counters['refresh_successes'], 'dashboard_refreshes': 2 * size,
        'simulated_failures': dict(provider.failures),
        'retries': diagnostics['counts'].get('display_read_retries', 0),
        'research_deferrals': counters['research_deferrals'],
        'scheduler_deferrals': counters['scheduler_deferrals'],
        'protective_deferrals': counters['protective_deferrals'],
        'protective_successes': counters['protective_successes'],
        'peak_queue': diagnostics['peaks'].get('queue_depth', 0),
        'wait_seconds_p50_p95_max': {name: stats(values) for name, values in timings.items()}
        | {'scheduler_queue': stats(scheduler_waits) if not legacy else [0, 0, 0]},
    }


if __name__ == '__main__':
    os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
    os.environ['OPENAI_API_KEY'] = ''
    baseline = check_output(['git', 'show', f'{PARENT}:app/brokers/kis_request_diagnostics.py'])
    namespace = {'__name__': 'pr147_kis_request_diagnostics'}
    exec(compile(baseline, 'PR147 kis_request_diagnostics.py', 'exec'), namespace)
    print(json.dumps([compare(namespace['tracked_kis_call'], version, policy, size)
                      for size in (1, 2, 3, 5) for policy in POLICIES for version in ('PR147', 'PR148')], indent=2))
