import logging
import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.tests.support.test_storage import MANAGED_ROOT, WORKSPACE, TestRun, preflight, remove_artifacts

_TEMP_PATH = pytest.StashKey[Path]()
_CASE_FAILED = pytest.StashKey[bool]()
_RUN = pytest.StashKey[TestRun]()
_SKIPPED = pytest.StashKey[list[str]]()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    # Every worker has its own database and pytest scratch directory.
    worker_input = getattr(config, 'workerinput', None)
    if worker_input is not None:
        parent = Path(worker_input.get('auto_invest_storage_parent', MANAGED_ROOT))
    elif config.option.basetemp:
        parent = Path(config.option.basetemp)
    else:
        parent = MANAGED_ROOT

    replay_test = WORKSPACE / 'app/tests/integration/test_pr140_production_replay_20261028.py'
    large_run = any(
        replay_test.is_relative_to(Path(arg.split('::', 1)[0]).resolve())
        for arg in config.args
    )
    seed = Path(os.environ.get('PR140_REPLAY_SOURCE_DB', WORKSPACE / 'auto_invest.db')) if large_run else None
    workers = getattr(config.option, 'numprocesses', None)
    try:
        preflight(parent, replay_seed=seed, workers=workers if isinstance(workers, int) and workers else 1)
        run = TestRun.create(parent)
    except (OSError, ValueError) as exc:
        raise pytest.UsageError(str(exc)) from exc

    config.stash[_RUN] = run
    config.stash[_SKIPPED] = []
    config.option.basetemp = str(run.path / 'pytest')
    # A broader collection target (such as pytest app) discovers this
    # conftest after pytest has already configured its temp-path factory.
    if hasattr(config, '_tmp_path_factory'):
        config._tmp_path_factory = pytest.TempPathFactory.from_config(config, _ispytest=True)

    env = pytest.MonkeyPatch()
    config.add_cleanup(env.undo)
    for key, default in {
        'ALPACA_API_KEY': 'test-key', 'ALPACA_SECRET_KEY': 'test-secret',
        'ALPACA_BASE_URL': 'https://paper-api.alpaca.markets',
    }.items():
        if key not in os.environ:
            env.setenv(key, default)
    env.setenv('OPENAI_API_KEY', '')
    env.setenv('DATABASE_URL', f'sqlite:///{(run.path / "test_auto_invest.db").as_posix()}')
    env.setenv('KIS_GPT_SHADOW_HISTORY_PATH', str(run.path / 'test_kis_history.sqlite3'))
    env.setenv('LOG_DIR', str(run.path / 'debug'))

    # The application builds its engine at import time. Set test paths
    # first, and refuse to initialize a previously imported non-test engine.
    global Base, engine, get_settings
    from app.config import get_settings

    get_settings.cache_clear()
    from app.db.database import Base, engine
    from app.db import models  # noqa: F401
    from app.db.init_db import init_db

    _assert_safe_test_database(run)
    init_db()


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    node.workerinput['auto_invest_storage_parent'] = str(node.config.stash[_RUN].path.parent)


def _assert_safe_test_database(run):
    raw_path = engine.url.database
    expected = run.path / 'test_auto_invest.db'
    if engine.url.get_backend_name() != 'sqlite' or not raw_path or Path(raw_path).resolve() != expected:
        raise RuntimeError('Refusing pytest database access outside this run')


@pytest.fixture
def tmp_path(tmp_path, request):
    request.node.stash[_TEMP_PATH] = tmp_path
    return tmp_path


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.failed:
        item.stash[_CASE_FAILED] = True
    if report.when == 'teardown' and not item.stash.get(_CASE_FAILED, False):
        path = item.stash.get(_TEMP_PATH, None)
        if path is not None and path.exists():
            run = item.config.stash[_RUN]
            skipped = item.config.stash[_SKIPPED]
            remove_artifacts(run.path, run.inventory(path, skipped, databases_only=True), skipped)
    return report


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    run = session.config.stash[_RUN]
    skipped = session.config.stash[_SKIPPED]
    try:
        engine.dispose()
        root = logging.getLogger()
        for handler in root.handlers[:]:
            if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename).is_relative_to(run.path):
                root.removeHandler(handler)
                handler.close()
    except Exception as exc:
        skipped.append(f'Could not close a test resource: {exc}')
    try:
        retained = run.complete(passed=exitstatus == pytest.ExitCode.OK, skipped=skipped)
    except (OSError, ValueError) as exc:
        retained = True
        skipped.append(f'{run.path}: {exc}')
    reporter = session.config.pluginmanager.get_plugin('terminalreporter')
    if reporter and retained:
        reporter.write_line(f'Test artifacts retained at {run.path}')
    if reporter and skipped:
        reporter.write_line(f'Test storage skipped {len(skipped)} paths. First: {skipped[0]}')


@pytest.fixture(autouse=True)
def _forbid_external_broker_and_openai_transport(monkeypatch):
    """Mocks remain usable, but a forgotten mock cannot reach KIS or OpenAI."""
    import httpx
    import requests
    from urllib.parse import urlparse

    def verify(url):
        hostname = urlparse(str(url)).hostname or ''
        if hostname == 'koreainvestment.com' or hostname.endswith('.koreainvestment.com'):
            pytest.fail('External KIS HTTP is forbidden; use FakeBroker/FakeKisClient or mock transport')
        if hostname == 'api.openai.com':
            pytest.fail('External OpenAI HTTP is forbidden; use a mock transport')

    requests_send = requests.adapters.HTTPAdapter.send
    def guarded_requests(self, request, *args, **kwargs):
        verify(request.url)
        return requests_send(self, request, *args, **kwargs)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', guarded_requests)

    httpx_send = httpx.HTTPTransport.handle_request
    def guarded_httpx(self, request):
        verify(request.url)
        return httpx_send(self, request)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', guarded_httpx)

    httpx_async_send = httpx.AsyncHTTPTransport.handle_async_request
    async def guarded_async_httpx(self, request):
        verify(request.url)
        return await httpx_async_send(self, request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', guarded_async_httpx)


@pytest.fixture(autouse=True)
def _isolate_file_backed_test_database(request):
    _assert_safe_test_database(request.config.stash[_RUN])
    from app.services.market_data_snapshot_service import MarketDataSnapshotService
    from app.services.position_exit_checkpoint_service import wait_for_checkpoint_writer

    MarketDataSnapshotService.clear_process_cache()

    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())

    yield
    assert wait_for_checkpoint_writer(10), 'Checkpoint writer outlived the isolated test database'


@pytest.fixture(autouse=True)
def _isolate_kis_request_state(monkeypatch):
    from collections import OrderedDict

    from app.brokers import kis_balance_coordination as balance, kis_request_coordinator as pacing

    # The transport matrix supplies its own clock and full pacing policy.
    # Existing application replays use a short policy on isolated fake transports.
    policy = pacing.RequestPolicy(ledger_interval=0, live_rest_interval=0, paper_rest_interval=0,
                                  read_interval=0, ledger_cooldown=0, credential_cooldown=0)
    monkeypatch.setattr(pacing, 'coordinator', pacing.KisRequestCoordinator(policy))
    monkeypatch.setattr(balance, '_display', OrderedDict())


@pytest.fixture()
def fake_kis_admin_credentials(monkeypatch):
    # Account identity for FakeKisClient only; no real account or transport.
    settings = get_settings()
    for key, value in {
        'kis_env': 'live', 'kis_account_no': '11112222',
        'kis_account_product_code': '01', 'kis_app_key': 'fake-admin-key',
        'kis_app_secret': 'fake-admin-secret',
    }.items():
        monkeypatch.setattr(settings, key, value)
    return settings


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
    Base.metadata.create_all(bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()
@pytest.fixture()
def kr_watchlist_fixture(monkeypatch, tmp_path):
    fixture_path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "watchlist_kr_test.yaml"
    )
    target = tmp_path / "watchlist_kr.yaml"
    shutil.copyfile(fixture_path, target)

    settings = get_settings()
    monkeypatch.setattr(settings, "watchlist_kr_path", str(target))
    return target
