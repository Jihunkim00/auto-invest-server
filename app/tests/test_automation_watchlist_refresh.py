from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from zoneinfo import ZoneInfo

from app.services.kis_watchlist_update_service import (
    KisWatchlistUpdateError,
    KisWatchlistUpdateService,
)
import app.services.scheduler_service
from app.services.automation_scheduler_service import AutomationSchedulerService
import app.services.automation_scheduler_service as automation_scheduler_module
import app.services.kis_watchlist_update_service as watchlist_module


pytestmark = pytest.mark.usefixtures('fake_kis_admin_credentials')


class FakePriceClient:
    def __init__(
        self,
        prices: dict[str, float],
        failures: set[str] | None = None,
    ) -> None:
        self.prices = prices
        self.failures = failures or set()
        self.calls: list[str] = []
        self.submit_calls = 0

    def get_domestic_stock_price(self, symbol: str) -> dict[str, Any]:
        self.calls.append(symbol)
        if symbol in self.failures:
            raise RuntimeError('quote unavailable')
        return {'symbol': symbol, 'current_price': self.prices.get(symbol, 100000.0)}


class FakeProfileService:
    def __init__(self, watchlist_path: Path) -> None:
        self.watchlist_path = watchlist_path

    def get_watchlist_path(self, market: str) -> str:
        assert market == 'KR'
        return str(self.watchlist_path)


def _source_rows(kospi: int = 150, kosdaq: int = 50) -> list[dict[str, str]]:
    return [
        {
            'symbol': str(100000 + index).zfill(6),
            'name': f'KOSPI {index}',
            'market': 'KOSPI',
        }
        for index in range(kospi)
    ] + [
        {
            'symbol': str(200000 + index).zfill(6),
            'name': f'KOSDAQ {index}',
            'market': 'KOSDAQ',
        }
        for index in range(kosdaq)
    ]


def _profile(
    *,
    sizing_mode: str = 'fixed_budget',
    fixed_budget: float | None = 300000.0,
    max_order_notional: float | None = 300000.0,
    configured_max: float | None = 500000.0,
) -> dict[str, Any]:
    return {
        'settings': {
            'capital': {
                'sizing_mode': sizing_mode,
                'fixed_budget': fixed_budget,
                'max_order_notional_krw': max_order_notional,
            },
            'universe': {
                'min_price_krw': 0,
                'max_price_krw': configured_max,
            },
        }
    }


def _install_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict[str, str]]) -> Path:
    source_path = tmp_path / 'watchlist_kr_test4_universe.yaml'
    source_path.write_text(
        yaml.safe_dump({'market': 'KR', 'symbols': rows}, sort_keys=False),
        encoding='utf-8',
    )
    monkeypatch.setattr(
        watchlist_module,
        'AUTOMATION_WATCHLIST_SOURCE_FILE',
        str(source_path),
    )
    return source_path


def _service(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    prices: dict[str, float] | None = None,
    failures: set[str] | None = None,
    rows: list[dict[str, str]] | None = None,
) -> tuple[KisWatchlistUpdateService, FakePriceClient, Path]:
    source_path = _install_source(monkeypatch, tmp_path, rows or _source_rows())
    client = FakePriceClient(prices or {}, failures=failures)
    target_path = tmp_path / 'watchlist_kr.yaml'
    service = KisWatchlistUpdateService(
        client,
        profile_service=FakeProfileService(target_path),
    )
    return service, client, source_path


def test_automation_refresh_uses_broad_source_and_40_10_quotas(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    service, client, source_path = _service(monkeypatch, tmp_path)

    result = service.build_automation_watchlist(_profile())

    assert result['source_universe_file'] == str(source_path)
    assert result['source_universe_count'] == 200
    assert result['source_kospi_count'] == 150
    assert result['source_kosdaq_count'] == 50
    assert result['selected_kospi_count'] == 40
    assert result['selected_kosdaq_count'] == 10
    assert result['final_watchlist_count'] == 50
    assert len(client.calls) == 200
    assert result['symbols'][0]['symbol'] == '100000'
    assert result['symbols'][39]['symbol'] == '100039'
    assert result['symbols'][40]['symbol'] == '200000'


def test_automation_refresh_applies_inclusive_price_boundary_and_budget_cap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prices = {
        '100000': 299999,
        '100001': 300000,
        '100002': 300001,
    }
    service, _client, _source_path = _service(
        monkeypatch,
        tmp_path,
        prices=prices,
    )

    result = service.build_automation_watchlist(_profile())
    selected_symbols = {item['symbol'] for item in result['symbols']}

    assert result['configured_max_price_krw'] == 500000
    assert result['budget_max_price_krw'] == 300000
    assert result['effective_max_price_krw'] == 300000
    assert '100000' in selected_symbols
    assert '100001' in selected_symbols
    assert '100002' not in selected_symbols
    assert result['max_price_in_final_watchlist'] <= 300000
    assert result['over_budget_price_count'] == 0


def test_next_automation_refresh_reflects_changed_automation_max(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    service, _client, _source_path = _service(
        monkeypatch,
        tmp_path,
        prices={'100000': 250000},
    )

    high_budget = service.build_automation_watchlist(
        _profile(fixed_budget=300000.0, max_order_notional=300000.0)
    )
    lower_budget = service.build_automation_watchlist(
        _profile(fixed_budget=300000.0, max_order_notional=200000.0)
    )

    assert high_budget['effective_max_price_krw'] == 300000
    assert lower_budget['effective_max_price_krw'] == 200000
    assert high_budget['symbols'][0]['symbol'] == '100000'
    assert lower_budget['symbols'][0]['symbol'] == '100001'
    assert high_budget['final_watchlist_count'] == 50
    assert lower_budget['final_watchlist_count'] == 50
    assert lower_budget['max_price_in_final_watchlist'] <= 200000


def test_automation_refresh_preserves_order_and_does_not_cross_fill_shortage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = _source_rows(kospi=35, kosdaq=25)
    service, _client, _source_path = _service(
        monkeypatch,
        tmp_path,
        rows=rows,
    )

    result = service.build_automation_watchlist(_profile())

    assert result['selected_kospi_count'] == 35
    assert result['selected_kosdaq_count'] == 10
    assert result['final_watchlist_count'] == 45
    assert [item['symbol'] for item in result['symbols'][:35]] == [
        str(100000 + index).zfill(6) for index in range(35)
    ]
    assert [item['symbol'] for item in result['symbols'][35:]] == [
        str(200000 + index).zfill(6) for index in range(10)
    ]


def test_automation_refresh_isolates_price_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    service, client, _source_path = _service(
        monkeypatch,
        tmp_path,
        failures={'100000', '200000'},
    )

    result = service.build_automation_watchlist(_profile())

    assert len(client.calls) == 200
    assert result['price_lookup_success_count'] == 198
    assert result['price_lookup_failure_count'] == 2
    assert result['selected_kospi_count'] == 40
    assert result['selected_kosdaq_count'] == 10
    assert '100000' not in {item['symbol'] for item in result['symbols']}
    assert '200000' not in {item['symbol'] for item in result['symbols']}


def test_automation_refresh_backups_and_replaces_only_after_success(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    service, _client, source_path = _service(monkeypatch, tmp_path)
    target_path = tmp_path / 'watchlist_kr.yaml'
    original = 'market: KR\ncurrency: KRW\ntimezone: Asia/Seoul\nsymbols: []\n'
    target_path.write_text(original, encoding='utf-8')

    result = service.update_automation_watchlist(_profile())

    assert result['updated'] is True
    assert result['backup_file']
    assert list(tmp_path.glob('watchlist_kr.backup.*.yaml'))
    saved = yaml.safe_load(target_path.read_text(encoding='utf-8'))
    assert len(saved['symbols']) == 50
    assert all('current_price' not in item for item in saved['symbols'])
    assert not list(tmp_path.glob('.watchlist_kr.yaml.tmp.*'))

    source_path.write_text('symbols: [malformed', encoding='utf-8')
    before_failed_refresh = target_path.read_text(encoding='utf-8')
    with pytest.raises(KisWatchlistUpdateError):
        service.update_automation_watchlist(_profile())
    assert target_path.read_text(encoding='utf-8') == before_failed_refresh


def test_manual_balanced_update_does_not_use_automation_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    service, client, _source_path = _service(monkeypatch, tmp_path)
    rankings = {
        'KOSPI': [
            {'symbol': '005930', 'name': 'Samsung', 'market': 'KOSPI'},
            {'symbol': '035420', 'name': 'NAVER', 'market': 'KOSPI'},
            *[
                {
                    'symbol': str(300000 + index),
                    'name': f'KOSPI {index}',
                    'market': 'KOSPI',
                }
                for index in range(28)
            ],
        ],
        'KOSDAQ': [
            {
                'symbol': str(400000 + index),
                'name': f'KOSDAQ {index}',
                'market': 'KOSDAQ',
            }
            for index in range(20)
        ],
    }
    monkeypatch.setattr(
        service,
        '_fetch_balanced_rankings',
        lambda: rankings,
    )

    result = service.update_balanced_kr_watchlist()

    assert result['mode'] == 'kr_watchlist_balanced_update_applied'
    assert result['count'] == 50
    assert result['groups'][0]['count'] == 30
    assert result['groups'][1]['count'] == 20
    assert result['backup_file'] is None
    assert client.submit_calls == 0


def test_automation_scheduler_is_idempotent_non_trading_and_separate_from_trade_job(
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.tests.integration.test_kis_automation_scheduler_replay import build_harness

    harness = build_harness(db_session, monkeypatch)
    scheduler = AutomationSchedulerService()
    scheduler.runtime_settings = harness.runtime
    scheduler.automation_profiles = harness.profiles
    calls: list[dict[str, Any]] = []

    class FakeUpdater:
        def update_automation_watchlist(self, profile: dict[str, Any], *, now: Any) -> dict[str, Any]:
            calls.append({'profile_key': profile['profile_key'], 'now': now})
            return {
                'source_universe_file': 'config/watchlist_kr_test4_universe.yaml',
                'source_universe_count': 200,
                'source_kospi_count': 150,
                'source_kosdaq_count': 50,
                'configured_max_price_krw': 500000,
                'budget_max_price_krw': 300000,
                'effective_max_price_krw': 300000,
                'price_lookup_success_count': 200,
                'price_lookup_failure_count': 0,
                'eligible_kospi_count': 150,
                'eligible_kosdaq_count': 50,
                'selected_kospi_count': 40,
                'selected_kosdaq_count': 10,
                'final_watchlist_count': 50,
                'max_price_in_final_watchlist': 300000,
                'over_budget_price_count': 0,
                'watchlist_file': 'config/watchlist_kr.yaml',
                'backup_file': 'config/watchlist_kr.backup.test.yaml',
                'result': 'success',
                'status': 'success',
                'reason': 'automation_watchlist_refreshed',
                'updated': True,
                'real_order_submitted': False,
                'broker_submit_called': False,
            }

    scheduler.automation_watchlist_update_service = FakeUpdater()
    monkeypatch.setattr(
        automation_scheduler_module,
        'SessionLocal',
        lambda: db_session,
    )

    profile = harness.profiles.get(db_session, 'aut_pr110_replay')
    settings = json.loads(profile.settings_json or '{}')
    settings['entry']['analysis_times'] = ['09:30', '11:30', '13:30']
    profile.settings_json = json.dumps(settings)
    db_session.commit()

    maintenance_now = harness.clock.now().astimezone(
        ZoneInfo('Asia/Seoul')
    ).replace(hour=9, minute=20)
    first = scheduler.run_automation_watchlist_refresh_once(
        now=maintenance_now,
    )
    second = scheduler.run_automation_watchlist_refresh_once(
        now=maintenance_now,
    )

    jobs = scheduler.maintenance_jobs(now=maintenance_now)
    first_job = next(job for job in jobs if job['analysis_slot'] == '09:30')
    assert first['job_id'] == first_job['job_id']
    assert first['job_type'] == 'maintenance'
    assert first['slot'] == '09:20'
    assert first['analysis_slot'] == '09:30'
    assert first['real_order_submitted'] is False
    assert first['broker_submit_called'] is False
    assert second['reason'] == 'automation_watchlist_refresh_already_run'
    assert len(calls) == 1
    assert harness.broker.buy_calls == []
    assert harness.broker.sell_calls == []
    assert harness.client.external_kis_submit_count == 0
    assert harness.validation.calls == []
    jobs = scheduler.production_trading_jobs()
    assert len(jobs) == 1
    assert jobs[0]['authority'] == 'AutomationSchedulerService'
    assert jobs[0]['provider'] == 'kis'
    assert jobs[0]['market'] == 'KR'
    assert scheduler.runtime_status()['production_trading_job_count'] == 1
    assert scheduler.runtime_status()['maintenance_job_count'] == 3
    assert scheduler.runtime_status()['last_watchlist_refresh_result'] == 'success'
def _canonical_watchlist_scheduler(
    db_session,
    monkeypatch: pytest.MonkeyPatch,
    analysis_times: list[str],
):
    from app.tests.integration.test_kis_automation_scheduler_replay import (
        build_harness,
    )

    harness = build_harness(db_session, monkeypatch)
    profile = harness.profiles.get(db_session, 'aut_pr110_replay')
    settings = json.loads(profile.settings_json or '{}')
    settings['entry']['analysis_times'] = analysis_times
    profile.settings_json = json.dumps(settings)
    db_session.commit()

    scheduler = AutomationSchedulerService()
    scheduler.runtime_settings = harness.runtime
    scheduler.automation_profiles = harness.profiles
    monkeypatch.setattr(
        automation_scheduler_module,
        'SessionLocal',
        lambda: db_session,
    )
    return scheduler, harness


@pytest.mark.parametrize(
    ("analysis_date", "enabled", "worker_mode", "expected_date"),
    [
        (date(2026, 12, 1), True, "ready", date(2026, 12, 1)),
        ("2026-12-01", True, "ready", date(2026, 12, 1)),
        (None, True, "ready", date(2026, 12, 2)),
        (datetime(2026, 12, 1, 16, tzinfo=UTC), True, "ready", date(2026, 12, 2)),
        ("2026-11-28T16:00:00Z", True, "ready", date(2026, 12, 2)),
        (None, False, "ready", None),
        (None, True, "absent", None),
        (None, True, "error", date(2026, 12, 2)),
    ],
)
def test_watchlist_dividend_prefetch_uses_trading_date_and_is_best_effort(
    db_session, monkeypatch, caplog, analysis_date, enabled, worker_mode, expected_date,
):
    from types import SimpleNamespace
    from app.services import kis_gpt_shadow_service

    now = datetime(2026, 12, 2, 9, 20, tzinfo=ZoneInfo("Asia/Seoul"))
    scheduler = AutomationSchedulerService()
    monkeypatch.setattr(automation_scheduler_module, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(automation_scheduler_module.AutomationExecutionAuthorityService,
                        "snapshot", lambda self, db: {"scheduler_allowed": True})
    monkeypatch.setattr(scheduler.runtime_settings, "get_settings_read_only", lambda db: {
        "automation_profile_scheduler_enabled": True, "quant_selection_mode": "A_TOP5_C_GPT",
    })
    monkeypatch.setattr(scheduler.automation_profiles, "selected_profile_schedule", lambda *args, **kwargs: {
        "status": "active", "profile_key": "test-profile", "profile": {
            "provider": "kis", "market": "KR", "gpt_analysis": {"gpt_v2_shadow_enabled": enabled},
        },
    })
    scheduler.automation_watchlist_update_service = SimpleNamespace(
        update_automation_watchlist=lambda *args, **kwargs: {
            "status": "success", "result": "success", "updated": True,
        },
    )
    monkeypatch.setattr(automation_scheduler_module.AutomationProfileWatchlistService, "build",
                        lambda *args, **kwargs: {"items": [{"symbol": "005930"}]})
    calls = []

    def prefetch(symbols, trading_date, bind):
        calls.append((symbols, trading_date, bind))
        if worker_mode == "error":
            raise RuntimeError("worker failure")

    def worker():
        assert enabled
        return None if worker_mode == "absent" else SimpleNamespace(prefetch_dividends=prefetch)

    monkeypatch.setattr(kis_gpt_shadow_service, "shadow_worker", worker)
    context = {"refresh_slot": "09:20", "analysis_slot": "09:30", "refresh_at": now}
    if analysis_date is not None:
        context["analysis_date"] = analysis_date
    result = scheduler._execute_automation_watchlist_refresh(now, context=context)
    assert result["status"] == "success" and result["updated"] is True
    assert calls == [(["005930"], expected_date, db_session.get_bind())] if expected_date else calls == []
    assert ("Could not enqueue shadow dividend prefetch" in caplog.text) == (worker_mode == "error")


def test_refresh_slots_follow_canonical_analysis_schedule_and_next_status(
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler, harness = _canonical_watchlist_scheduler(
        db_session,
        monkeypatch,
        ['09:30', '11:30', '13:30'],
    )
    morning = harness.clock.now().astimezone(
        ZoneInfo('Asia/Seoul')
    ).replace(hour=8, minute=0)

    jobs = scheduler.maintenance_jobs(now=morning)
    assert [
        (job['analysis_slot'], job['slot'])
        for job in jobs
    ] == [
        ('09:30', '09:20'),
        ('11:30', '11:20'),
        ('13:30', '13:20'),
    ]
    assert all(
        job['trading'] is False
        and job['order_submission'] is False
        and job['scheduler_authority'] == 'AutomationSchedulerService'
        for job in jobs
    )

    profile = harness.profiles.get(db_session, 'aut_pr110_replay')
    settings = json.loads(profile.settings_json or '{}')
    settings['entry']['analysis_times'] = ['10:15']
    profile.settings_json = json.dumps(settings)
    db_session.commit()

    changed_jobs = scheduler.maintenance_jobs(now=morning)
    assert [(job['analysis_slot'], job['slot']) for job in changed_jobs] == [
        ('10:15', '10:05')
    ]
    assert scheduler.runtime_status(now=morning)['next_watchlist_refresh_at'] == (
        morning.replace(hour=10, minute=5).isoformat()
    )


def test_each_derived_refresh_slot_is_independently_idempotent(
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler, harness = _canonical_watchlist_scheduler(
        db_session,
        monkeypatch,
        ['09:30', '11:30', '13:30'],
    )
    calls: list[Any] = []

    class FakeUpdater:
        def update_automation_watchlist(
            self,
            profile: dict[str, Any],
            *,
            now: Any,
        ) -> dict[str, Any]:
            calls.append(now)
            return {
                'result': 'success',
                'status': 'success',
                'reason': 'automation_watchlist_refreshed',
                'updated': True,
                'real_order_submitted': False,
                'broker_submit_called': False,
            }

    scheduler.automation_watchlist_update_service = FakeUpdater()
    morning = harness.clock.now().astimezone(
        ZoneInfo('Asia/Seoul')
    )
    first = scheduler.run_automation_watchlist_refresh_once(
        now=morning.replace(hour=9, minute=20),
    )
    duplicate = scheduler.run_automation_watchlist_refresh_once(
        now=morning.replace(hour=9, minute=21),
    )
    second = scheduler.run_automation_watchlist_refresh_once(
        now=morning.replace(hour=11, minute=20),
    )

    assert first['slot'] == '09:20'
    assert duplicate['reason'] == 'automation_watchlist_refresh_already_run'
    assert second['slot'] == '11:20'
    assert calls == [
        morning.replace(hour=9, minute=20),
        morning.replace(hour=11, minute=20),
    ]


def test_failed_refresh_keeps_previous_watchlist_and_records_slot_failure(
    db_session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    scheduler, harness = _canonical_watchlist_scheduler(
        db_session,
        monkeypatch,
        ['09:30'],
    )
    service, _client, source_path = _service(monkeypatch, tmp_path)
    target_path = tmp_path / 'watchlist_kr.yaml'
    original = 'market: KR\ncurrency: KRW\ntimezone: Asia/Seoul\nsymbols: []\n'
    target_path.write_text(original, encoding='utf-8')
    source_path.write_text('symbols: [malformed', encoding='utf-8')
    scheduler.automation_watchlist_update_service = service

    refresh_now = harness.clock.now().astimezone(
        ZoneInfo('Asia/Seoul')
    ).replace(hour=9, minute=20)
    result = scheduler.run_automation_watchlist_refresh_once(now=refresh_now)

    assert result['status'] == 'failed'
    assert result['slot'] == '09:20'
    assert target_path.read_text(encoding='utf-8') == original
    status = scheduler.runtime_status(now=refresh_now)
    assert status['last_watchlist_refresh_result'] == 'failed'
    assert status['last_watchlist_refresh_slot'] == '09:20'
    assert status['last_watchlist_refresh_reason'] == 'source_universe_load_failed'
