from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db.init_db import init_db
from app.routes.account import router as account_router
from app.routes.auth import router as auth_router
from app.routes.automation import router as automation_router
from app.routes.automation_profiles import router as automation_profiles_router
from app.routes.automation_profiles import symbol_router as symbol_router
from app.routes.agent import router as agent_router
from app.routes.agent_chat import router as agent_chat_router
from app.routes.agent_execution import router as agent_execution_router
from app.routes.agent_live import router as agent_live_router
from app.routes.agent_operations import router as agent_operations_router
from app.routes.agent_plans import router as agent_plans_router
from app.routes.agent_schedules import router as agent_schedules_router
from app.routes.app_facade import router as app_facade_router
from app.routes.brokers import router as brokers_router
from app.routes.user_brokers import router as user_brokers_router
from app.routes.broker_sync_watchdog import router as broker_sync_watchdog_router
from app.routes.canonical_trading import router as canonical_trading_router
from app.routes.health import router as health_router
from app.routes.history import router as history_router
from app.routes.kis import router as kis_router
from app.routes.logs import router as logs_router
from app.routes.market import router as market_router
from app.routes.market_analysis import router as market_analysis_router
from app.routes.market_profiles import router as market_profiles_router
from app.routes.market_sessions import router as market_sessions_router
from app.routes.market_regime import router as market_regime_router
from app.routes.ops import router as ops_router
from app.routes.operation_test4 import router as operation_test4_router
from app.routes.orders import router as orders_router
from app.routes.positions import router as positions_router
from app.routes.portfolio import router as portfolio_router
from app.routes.quant_ab import router as quant_ab_router
from app.routes.scheduler import router as scheduler_router
from app.routes.signals import router as signals_router
from app.routes.strategy import router as strategy_router
from app.routes.strategy_versions import router as strategy_versions_router
from app.routes.strategy_auto_buy_operations import (
    router as strategy_auto_buy_operations_router,
)
from app.routes.strategy_auto_buy_scheduler import (
    router as strategy_auto_buy_scheduler_router,
)
from app.routes.strategy_dry_run import router as strategy_dry_run_router
from app.routes.strategy_live_exit import router as strategy_live_exit_router
from app.routes.strategy_live import (
    compat_router as strategy_live_auto_buy_compat_router,
    router as strategy_live_router,
)
from app.routes.strategy_performance import router as strategy_performance_router
from app.routes.strategy_positions import router as strategy_positions_router
from app.routes.strategy_risk import router as strategy_risk_router
from app.routes.trading import router as trading_router
from app.routes.trade_fills import router as trade_fills_router
from app.routes.kis_account_executions import router as kis_account_executions_router
from app.routes.users import admin_router as admin_users_router
from app.routes.users import user_router as user_data_router
from app.routes.user_trading import router as user_trading_router
from app.routes.user_automation_profiles import router as user_automation_profiles_router
from app.services.runtime_diagnostics import (
    configure_runtime_logging,
    log_startup_state,
)
from app.services.scheduler_service import scheduler_service

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    debug=settings.app_debug,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup():
    configure_runtime_logging(settings)
    init_db()
    from app.services.kis_gpt_shadow_service import start_shadow_worker
    start_shadow_worker(settings)
    scheduler_service.start()
    log_startup_state(settings, scheduler_service)


@app.on_event("shutdown")
def on_shutdown():
    scheduler_service.stop()
    from app.services.kis_gpt_shadow_service import stop_shadow_worker
    stop_shadow_worker()


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(agent_router)
app.include_router(agent_chat_router)
app.include_router(agent_plans_router)
app.include_router(agent_execution_router)
app.include_router(agent_schedules_router)
app.include_router(app_facade_router)
app.include_router(agent_live_router)
app.include_router(agent_operations_router)
app.include_router(brokers_router)
app.include_router(broker_sync_watchdog_router)
app.include_router(kis_router)
app.include_router(account_router)
app.include_router(automation_router)
app.include_router(canonical_trading_router)
app.include_router(automation_profiles_router)
app.include_router(symbol_router)
app.include_router(positions_router)
app.include_router(portfolio_router)
app.include_router(quant_ab_router)
app.include_router(market_router)
app.include_router(market_profiles_router)
app.include_router(market_sessions_router)
app.include_router(market_regime_router)
app.include_router(history_router)
app.include_router(orders_router)
app.include_router(logs_router)
app.include_router(market_analysis_router)
app.include_router(signals_router)
app.include_router(strategy_router)
app.include_router(strategy_versions_router)
app.include_router(strategy_auto_buy_operations_router)
app.include_router(strategy_auto_buy_scheduler_router)
app.include_router(strategy_dry_run_router)
app.include_router(strategy_live_router)
app.include_router(strategy_live_auto_buy_compat_router)
app.include_router(strategy_live_exit_router)
app.include_router(strategy_performance_router)
app.include_router(strategy_positions_router)
app.include_router(strategy_risk_router)
app.include_router(trading_router)
app.include_router(trade_fills_router)
app.include_router(kis_account_executions_router)
app.include_router(ops_router)
app.include_router(operation_test4_router)
app.include_router(scheduler_router)
app.include_router(admin_users_router)
app.include_router(user_data_router)
app.include_router(user_trading_router)
app.include_router(user_automation_profiles_router)
app.include_router(user_brokers_router)


@app.get("/")
def read_root():
    return {
        "message": f"{settings.app_name} is running",
        "default_symbol": settings.default_symbol,
        "env": settings.app_env,
    }
