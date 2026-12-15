from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.database import get_db
from app.db.models import User
from app.main import app
from app.services.auth_service import create_session


class FakeBroker:
    def __init__(self, positions=None, orders=None):
        self.positions = positions or []
        self.orders = orders or []
        self.submit_called = False

    def list_positions(self):
        return self.positions

    def list_open_orders(self):
        return self.orders

    def submit_market_buy(self, *args, **kwargs):
        self.submit_called = True
        raise AssertionError("portfolio summary must not submit buy orders")

    def submit_market_sell(self, *args, **kwargs):
        self.submit_called = True
        raise AssertionError("portfolio summary must not submit sell orders")


@pytest.fixture
def broker_client(monkeypatch, db_session):
    def override_db():
        yield db_session

    monkeypatch.setitem(app.dependency_overrides, get_db, override_db)

    def create_client(broker, role="admin"):
        monkeypatch.setattr("app.routes.portfolio.AlpacaClient", lambda: broker)
        monkeypatch.setattr("app.routes.account.AlpacaClient", lambda: broker)
        client = TestClient(app)
        if role is not None:
            user = User(username=f"alpaca-dashboard-{role}", role=role, setup_completed=True)
            db_session.add(user)
            db_session.flush()
            client.cookies.set(get_settings().session_cookie_name, create_session(db_session, user))
        return client

    return create_client


def test_alpaca_dashboard_reads_require_administrator(broker_client):
    read_calls = []

    class AuditedBroker(FakeBroker):
        def list_positions(self):
            read_calls.append("positions")
            return super().list_positions()

        def get_account(self):
            read_calls.append("account")
            return SimpleNamespace(
                account_number="fake-admin-account", status="ACTIVE", currency="USD", cash=0,
                buying_power=0, equity=0, portfolio_value=0, long_market_value=0, short_market_value=0,
                pattern_day_trader=False, trading_blocked=False,
            )

    broker = AuditedBroker()
    anonymous = broker_client(broker, role=None)
    regular_user = broker_client(broker, role="user")
    admin = broker_client(broker)
    for path in ("/account", "/portfolio/summary"):
        assert anonymous.get(path).status_code == 401
        assert regular_user.get(path).status_code == 403
    assert not read_calls
    assert admin.get("/account").json()["account_number"] == "fake-admin-account"
    assert admin.get("/portfolio/summary").json()["positions"] == []
    assert read_calls == ["account", "positions"]


def test_portfolio_summary_empty_portfolio(broker_client):
    broker = FakeBroker()
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    body = response.json()
    assert body["currency"] == "USD"
    assert body["positions_count"] == 0
    assert body["pending_orders_count"] == 0
    assert body["total_cost_basis"] == 0
    assert body["total_market_value"] == 0
    assert body["total_unrealized_pl"] == 0
    assert body["total_unrealized_plpc"] == 0
    assert body["positions"] == []
    assert body["pending_orders"] == []


def test_portfolio_summary_one_holding_calculates_totals(broker_client):
    broker = FakeBroker(
        positions=[
            SimpleNamespace(
                symbol="AAPL",
                side="long",
                qty="2",
                avg_entry_price="180.0",
                current_price="186.2",
                market_value="372.4",
                unrealized_pl="12.4",
                unrealized_plpc="0.0344",
            )
        ]
    )
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    body = response.json()
    position = body["positions"][0]
    assert body["positions_count"] == 1
    assert position["symbol"] == "AAPL"
    assert position["company_name"] == "Apple Inc."
    assert position["name"] == "Apple Inc."
    assert position["broker"] == "alpaca"
    assert position["market"] == "US"
    assert position["qty"] == 2
    assert position["avg_entry_price"] == 180
    assert position["cost_basis"] == 360
    assert position["current_price"] == 186.2
    assert position["market_value"] == 372.4
    assert position["unrealized_pl"] == 12.4
    assert position["unrealized_plpc"] == 0.0344
    assert body["total_cost_basis"] == 360
    assert body["total_market_value"] == 372.4
    assert body["total_unrealized_pl"] == 12.4
    assert body["total_unrealized_plpc"] == pytest.approx(12.4 / 360)


def test_portfolio_summary_preserves_missing_valuations_and_real_zero(broker_client):
    broker = FakeBroker(positions=[
        SimpleNamespace(symbol="AAPL", qty="1"),
        SimpleNamespace(symbol="TSLA", qty="2", cost_basis="200", market_value="200",
                        unrealized_pl="0", unrealized_plpc="0"),
    ])
    response = broker_client(broker).get("/portfolio/summary")
    assert response.status_code == 200
    body = response.json()
    partial, complete = body["positions"]
    for field in ("avg_entry_price", "cost_basis", "market_value", "unrealized_pl", "unrealized_plpc"):
        assert partial[field] is None
    assert complete["unrealized_pl"] == complete["unrealized_plpc"] == 0
    for field in ("total_cost_basis", "total_market_value", "total_unrealized_pl", "total_unrealized_plpc"):
        assert body[field] is None


def test_portfolio_summary_symbol_only_position_falls_back_to_symbol(broker_client):
    broker = FakeBroker(
        positions=[
            SimpleNamespace(
                symbol="ZZZZ",
                side="long",
                qty="1",
                avg_entry_price="10",
                current_price="11",
                market_value="11",
                unrealized_pl="1",
                unrealized_plpc="0.1",
            )
        ]
    )
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    position = response.json()["positions"][0]
    assert position["symbol"] == "ZZZZ"
    assert position["company_name"] == "ZZZZ"
    assert position["name"] == "ZZZZ"
    assert position["broker"] == "alpaca"
    assert position["market"] == "US"


def test_portfolio_summary_pending_buy_order_uses_notional_estimate(broker_client):
    broker = FakeBroker(
        orders=[
            SimpleNamespace(
                id="buy-order-1",
                symbol="AAPL",
                side="buy",
                order_type="market",
                status="accepted",
                qty=None,
                notional="100.0",
                limit_price=None,
                submitted_at="2026-05-01T12:00:00Z",
            )
        ]
    )
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    order = response.json()["pending_orders"][0]
    assert order["id"] == "buy-order-1"
    assert order["symbol"] == "AAPL"
    assert order["side"] == "buy"
    assert order["type"] == "market"
    assert order["status"] == "accepted"
    assert order["qty"] is None
    assert order["notional"] == 100.0
    assert order["estimated_amount"] == 100.0


def test_portfolio_summary_pending_sell_order_keeps_qty_and_status(broker_client):
    broker = FakeBroker(
        orders=[
            SimpleNamespace(
                id="sell-order-1",
                symbol="TSLA",
                side="sell",
                order_type="market",
                status="pending_new",
                qty="1",
                notional=None,
                limit_price=None,
                submitted_at="2026-05-01T12:05:00Z",
            )
        ]
    )
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    order = response.json()["pending_orders"][0]
    assert order["symbol"] == "TSLA"
    assert order["side"] == "sell"
    assert order["qty"] == 1
    assert order["status"] == "pending_new"
    assert order["estimated_amount"] is None


def test_portfolio_summary_is_read_only(broker_client):
    broker = FakeBroker(
        positions=[
            SimpleNamespace(
                symbol="AAPL",
                side="long",
                qty="1",
                avg_entry_price="100",
                current_price="101",
                market_value="101",
                unrealized_pl="1",
                unrealized_plpc="0.01",
            )
        ],
        orders=[
            SimpleNamespace(
                id="order-1",
                symbol="AAPL",
                side="buy",
                order_type="market",
                status="new",
                qty=None,
                notional="50",
                limit_price=None,
                submitted_at=None,
            )
        ],
    )
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    assert broker.submit_called is False


def test_portfolio_summary_filters_final_orders(broker_client):
    broker = FakeBroker(
        orders=[
            SimpleNamespace(
                id="filled-order",
                symbol="AAPL",
                side="buy",
                order_type="market",
                status="filled",
                qty="1",
                notional=None,
                limit_price=None,
                submitted_at=None,
            ),
            SimpleNamespace(
                id="rejected-order",
                symbol="AAPL",
                side="buy",
                order_type="market",
                status="rejected",
                qty="1",
                notional=None,
                limit_price=None,
                submitted_at=None,
            ),
        ]
    )
    client = broker_client(broker)

    response = client.get("/portfolio/summary")

    assert response.status_code == 200
    assert response.json()["pending_orders"] == []


def test_portfolio_summary_broker_error_returns_500(broker_client):
    class ExplodingBroker(FakeBroker):
        def list_positions(self):
            raise RuntimeError("alpaca unavailable")

    client = broker_client(ExplodingBroker())

    response = client.get("/portfolio/summary")

    assert response.status_code == 500
    assert "Failed to fetch portfolio summary" in response.json()["detail"]
