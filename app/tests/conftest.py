import os
import shutil
import tempfile
from pathlib import Path

os.environ.setdefault("ALPACA_API_KEY", "test-key")
os.environ.setdefault("ALPACA_SECRET_KEY", "test-secret")
os.environ.setdefault("ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
# Default clients must not pick up a billable OpenAI key from the local .env.
# Tests that exercise OpenAI explicitly inject their own client or transport.
os.environ["OPENAI_API_KEY"] = ""

# app.db.database builds its SQLAlchemy engine at import time, so tests must
# point DATABASE_URL at an isolated writable DB before any app DB imports.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_TEST_DB_ROOT = _REPO_ROOT / ".tmp_pytest_auto_invest"
_TEST_DB_ROOT.mkdir(exist_ok=True)
_TEST_DB_RUN_DIR = Path(
    tempfile.mkdtemp(prefix="run_", dir=str(_TEST_DB_ROOT))
).resolve()
_TEST_DB_PATH = _TEST_DB_RUN_DIR / "test_auto_invest.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["KIS_GPT_SHADOW_HISTORY_PATH"] = str(_TEST_DB_RUN_DIR / "test_kis_history.sqlite3")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings

get_settings.cache_clear()

from app.db.database import Base, engine
from app.db import models  # noqa: F401
from app.db.init_db import init_db

def _assert_safe_test_database() -> None:
    raw_path = engine.url.database

    if engine.url.get_backend_name() != "sqlite":
        raise RuntimeError(
            f"REFUSING pytest DB access: unexpected database={engine.url}"
        )

    if not raw_path or raw_path == ":memory:":
        raise RuntimeError(
            f"REFUSING pytest DB access: invalid database={engine.url}"
        )

    db_path = Path(raw_path).resolve()
    test_root = _TEST_DB_ROOT.resolve()

    try:
        db_path.relative_to(test_root)
    except ValueError as exc:
        raise RuntimeError(
            f"REFUSING destructive pytest access outside test DB: {db_path}"
        ) from exc

    if db_path.name != "test_auto_invest.db":
        raise RuntimeError(
            f"REFUSING unexpected pytest DB file: {db_path}"
        )

_assert_safe_test_database()
init_db()


def pytest_sessionfinish(session, exitstatus):
    try:
        
        engine.dispose()
    except Exception:
        pass
    shutil.rmtree(_TEST_DB_RUN_DIR, ignore_errors=True)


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
def _isolate_file_backed_test_database():
    _assert_safe_test_database()
    from app.services.market_data_snapshot_service import MarketDataSnapshotService

    MarketDataSnapshotService.clear_process_cache()

    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())

    yield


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
