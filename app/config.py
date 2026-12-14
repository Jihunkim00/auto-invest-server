from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_CONFIG_DIR = "config"


def _config_path(config_dir: str, filename: str) -> str:
    return str(Path(config_dir) / filename).replace("\\", "/")


class Settings(BaseSettings):
    app_name: str = "Auto Invest Server"
    app_debug: bool = True
    app_env: str = "dev"
    app_version: str | None = None
    default_symbol: str = "AAPL"
    default_us_symbol: str = "AAPL"
    default_kr_symbol: str = "005930"
    dry_run: bool = True

    broker_provider: str = "alpaca"

    # User-owned broker credentials are encrypted at rest. This key is
    # intentionally optional so the existing admin .env broker runtime keeps
    # working when user credential storage is not configured.
    broker_credential_master_key: str | None = None

    alpaca_api_key: str
    alpaca_secret_key: str
    alpaca_base_url: str

    kis_enabled: bool = False
    kis_env: str = "paper"
    kis_app_key: str | None = None
    kis_app_secret: str | None = None
    kis_account_no: str | None = None
    kis_account_product_code: str = "01"
    kis_hts_id: str | None = None
    kis_base_url: str | None = None
    kis_ws_url: str | None = None
    kis_access_token: str | None = None
    kis_approval_key: str | None = None
    kis_real_order_enabled: bool = False
    kis_max_manual_order_qty: int = 1
    kis_max_manual_order_amount_krw: int = 100000
    kis_require_confirmation: bool = True
    kis_confirmation_phrase: str = "I UNDERSTAND THIS WILL PLACE A REAL KIS ORDER"
    kis_scheduler_enabled: bool = False
    kis_scheduler_dry_run: bool = True
    kis_scheduler_allow_real_orders: bool = False
    kis_exit_observation_mode: str = "disabled"
    kis_exit_observation_owner_ids: str = ""
    kr_scheduler_enabled: bool = False
    kr_scheduler_allow_real_orders: bool = False
    # Outcome labeling is analytics-only and opt-in for the scheduler.
    quant_ab_auto_labeling_enabled: bool = False


    database_url: str = "sqlite:///./auto_invest.db"
    log_dir: str = "logs"
    config_dir: str = DEFAULT_CONFIG_DIR

    # PR122-A admin shell authentication. The setup code is accepted only by
    # /auth/setup and is never persisted in the database.
    initial_user_setup_code: str = "autoinvest테스터"
    session_cookie_name: str = "auto_invest_session"
    session_cookie_secure: bool = False
    session_ttl_seconds: int = 60 * 60 * 24 * 7

    @property
    def session_ttl(self) -> timedelta:
        return timedelta(seconds=max(60, self.session_ttl_seconds))

    openai_api_key: str | None = None
    openai_model: str = "gpt-6-luna"
    openai_reasoning_effort: str = "xhigh"
    openai_v2_model: str = "gpt-6.2-sol"
    openai_v2_reasoning_effort: str = "medium"
    openai_v2_monthly_budget_usd: float | None = None
    openai_analysis_pricing_path: str = "config/openai_analysis_pricing.json"
    agent_chat_model: str = "gpt-5.6-luna"
    agent_chat_reasoning_effort: str = "low"
    agent_chat_temperature: float | None = None
    agent_chat_timeout_seconds: float = 20.0
    agent_chat_fallback_enabled: bool = True

    reference_sites_config_path: str = "config/reference_sites.yaml"
    event_sources_config_path: str = "config/event_sources.yaml"
    watchlist_config_path: str = "config/watchlist.yaml"
    watchlist_us_path: str = "config/watchlist_us.yaml"
    watchlist_kr_path: str = "config/watchlist_kr.yaml"
    market_profiles_config_path: str = "config/market_profiles.yaml"
    market_sessions_config_path: str = "config/market_sessions.yaml"
    market_holidays_config_path: str = "config/market_holidays.yaml"
    kis_token_cache_path: str | None = None
    # KIS read-only rate limiting and account state cache
    kis_read_only_min_interval_seconds: float = 1.0
    kis_ledger_read_concurrency: int = 1
    kis_ledger_read_min_interval_seconds: float = 1.2
    kis_live_rest_min_interval_seconds: float = 0.15
    kis_paper_rest_min_interval_seconds: float = 1.2
    kis_request_queue_limit: int = 48
    kis_optional_request_timeout_seconds: float = 3.0
    kis_display_read_deadline_seconds: float = 15.0
    kis_display_fresh_ttl_seconds: float = 10.0
    kis_display_stale_limit_seconds: float = 120.0
    kis_display_ledger_retry_limit: int = 2
    kis_ledger_retry_base_seconds: float = 2.0
    kis_ledger_retry_jitter_seconds: float = 0.25
    kis_ledger_cooldown_seconds: float = 2.0
    kis_read_only_rate_limit_retry_seconds: float = 1.2
    kis_account_state_cache_ttl_seconds: float = 2.0
    kis_daily_bars_cache_ttl_seconds: float = 86400.0
    kis_gpt_shadow_workers: int = 2
    kis_gpt_shadow_queue_size: int = 2
    kis_gpt_shadow_deadline_seconds: float = 60.0
    kis_gpt_shadow_rejected_research_enabled: bool = False
    kis_gpt_shadow_openai_concurrency: int = 1
    kis_gpt_shadow_kis_concurrency: int = 1
    kis_gpt_shadow_calendar_ttl_seconds: int = 21600
    kis_gpt_shadow_master_dir: str | None = None
    kis_gpt_shadow_history_path: str | None = None
    kis_gpt_shadow_history_daily_requests: int = 160
    kis_gpt_shadow_cost_bps: float = 0.0
    kis_account_state_max_stale_seconds: float = 5.0
    # Read-only account reads may retry three times: 5 seconds, then 15
    # seconds. Order submission paths never use this retry policy.
    kis_account_state_max_attempts: int = 3
    kis_account_state_retry_backoff_seconds: float = 5.0
    max_watchlist_size: int = 50
    watchlist_top_candidates_for_research: int = 5
    watchlist_min_entry_score: int = 65
    watchlist_min_quant_score: int = 60
    watchlist_min_research_score: int = 55
    watchlist_strong_entry_score: int = 75
    watchlist_min_score_gap: int = 3
    watchlist_max_sell_score: int = 25
    watchlist_quant_weight: float = 0.75
    watchlist_research_weight: float = 0.25
    reference_site_cache_ttl_minutes: int = 90
    reference_site_fetch_timeout_seconds: float = 4.0
    reference_site_max_summary_chars: int = 1200

    market_gate_min_confidence: float = 0.55

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )

    @model_validator(mode="after")
    def apply_config_dir_defaults(self):
        config_paths = {
            "reference_sites_config_path": "reference_sites.yaml",
            "event_sources_config_path": "event_sources.yaml",
            "watchlist_config_path": "watchlist.yaml",
            "watchlist_us_path": "watchlist_us.yaml",
            "watchlist_kr_path": "watchlist_kr.yaml",
            "market_profiles_config_path": "market_profiles.yaml",
            "market_sessions_config_path": "market_sessions.yaml",
            "market_holidays_config_path": "market_holidays.yaml",
            "openai_analysis_pricing_path": "openai_analysis_pricing.json",
        }
        for field_name, filename in config_paths.items():
            default_value = _config_path(DEFAULT_CONFIG_DIR, filename)
            if getattr(self, field_name) == default_value:
                setattr(self, field_name, _config_path(self.config_dir, filename))
        return self


@lru_cache
def get_settings():
    return Settings()
