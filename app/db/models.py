from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func
from app.db.database import Base


def _account_limit_default(context, amount):
    return None if context.get_current_parameters().get('role') == 'admin' else amount


class AutomationSchedulerSlot(Base):
    """Durable dispatch ledger; terminal slots are never replayed."""

    __tablename__ = 'automation_scheduler_slots'

    id = Column(Integer, primary_key=True)
    slot_key = Column(String(240), nullable=False, unique=True)
    account_key = Column(String(80), nullable=False, index=True)
    provider = Column(String(20), nullable=False)
    profile_id = Column(Integer, nullable=True)
    scheduled_at = Column(DateTime, nullable=False, index=True)
    status = Column(String(20), nullable=False, default='pending', index=True)
    reason = Column(String(240), nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    result_json = Column(Text, nullable=True)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(80), nullable=False, unique=True, index=True)
    password_hash = Column(Text, nullable=True)
    role = Column(String(30), nullable=False, default="admin", index=True)
    # Canonical KIS account policy, independent of automation profiles.
    # Explicit NULL persists as unlimited, including for regular accounts.
    account_max_total_exposure_krw = Column(
        Float().evaluates_none(), nullable=True,
        default=lambda ctx: _account_limit_default(ctx, 10_000_000.0),
    )
    account_max_position_notional_krw = Column(
        Float().evaluates_none(), nullable=True,
        default=lambda ctx: _account_limit_default(ctx, 1_000_000.0),
    )
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    setup_completed = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    last_login_at = Column(DateTime(timezone=True), nullable=True)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    session_token_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    last_seen_at = Column(DateTime(timezone=True), nullable=False, index=True)


class UserSettings(Base):
    __tablename__ = 'user_settings'

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, unique=True, index=True)
    settings_json = Column(Text, nullable=False, default='{}')
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class UserTradingSettings(Base):
    '''Conservative, configuration-only limits owned by one regular user.'''

    __tablename__ = 'user_trading_settings'

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, unique=True, index=True)
    enabled = Column(Boolean, nullable=False, default=False, server_default='0', index=True)
    paper_trading_enabled = Column(Boolean, nullable=False, default=False, server_default='0')
    live_trading_enabled = Column(Boolean, nullable=False, default=False, server_default='0')
    # User-owned safety switch; live execution requires an explicit opt-out.
    kill_switch = Column(Boolean, nullable=False, default=True, server_default='1')
    trading_mode = Column(String(10), nullable=False, default='paper', server_default='paper', index=True)
    # PR129: automatic trading is a separate opt-in from trading_mode and
    # manual live-order confirmation.
    auto_trading_enabled = Column(Boolean, nullable=False, default=False, server_default='0', index=True)
    auto_trading_provider = Column(String(20), nullable=True, index=True)
    auto_live_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    max_daily_trades = Column(Integer, nullable=False, default=2, server_default='2')
    max_daily_loss_pct = Column(Float, nullable=False, default=0.02, server_default='0.02')
    max_position_pct = Column(Float, nullable=False, default=10.0, server_default='10.0')
    max_open_positions = Column(Integer, nullable=False, default=1, server_default='1')
    same_direction_reentry_limit = Column(Integer, nullable=False, default=0, server_default='0')
    no_new_entry_after = Column(String(5), nullable=False, default='14:00', server_default='''14:00''')
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class UserTradingRiskState(Base):
    '''Optional provider/market/day snapshot for future user execution.'''

    __tablename__ = 'user_trading_risk_states'
    __table_args__ = (
        UniqueConstraint(
            'user_id', 'provider', 'market', 'trading_date',
            name='uq_user_trading_risk_states_scope_date',
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    provider = Column(String(20), nullable=False, index=True)
    market = Column(String(10), nullable=False, index=True)
    currency = Column(String(10), nullable=True, index=True)
    trading_date = Column(Date, nullable=False, index=True)
    daily_trade_count = Column(Integer, nullable=False, default=0, server_default='0')
    daily_realized_pl = Column(Float, nullable=False, default=0, server_default='0')
    daily_loss_pct = Column(Float, nullable=True)
    risk_flags_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class UserWatchlist(Base):
    __tablename__ = 'user_watchlists'
    __table_args__ = (
        UniqueConstraint('user_id', 'symbol', 'provider', name='uq_user_watchlists_user_symbol_provider'),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    symbol = Column(String(40), nullable=False, index=True)
    provider = Column(String(20), nullable=False, default='kis', index=True)
    market = Column(String(10), nullable=False, default='KR', index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserWatchlistAnalysis(Base):
    """Owner-scoped, analytics-only observations for personal favorites."""

    __tablename__ = 'user_watchlist_analyses'
    __table_args__ = (
        UniqueConstraint(
            'user_id', 'symbol', 'provider', 'analysis_date', 'scheduler_slot',
            name='uq_user_watchlist_analysis_slot',
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    symbol = Column(String(40), nullable=False, index=True)
    provider = Column(String(20), nullable=False, index=True)
    market = Column(String(10), nullable=False, index=True)
    analysis_date = Column(String(10), nullable=False, index=True)
    scheduler_slot = Column(String(10), nullable=False, index=True)
    analyzed_at = Column(DateTime(timezone=True), nullable=False, index=True)
    quant_buy_score = Column(Float, nullable=True)
    quant_sell_score = Column(Float, nullable=True)
    ai_buy_score = Column(Float, nullable=True)
    ai_sell_score = Column(Float, nullable=True)
    final_buy_score = Column(Float, nullable=True)
    final_sell_score = Column(Float, nullable=True)
    confidence = Column(Float, nullable=True)
    action = Column(String(30), nullable=False, default='watch')
    reason = Column(Text, nullable=True)
    indicator_payload = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserBrokerCredential(Base):
    """Encrypted broker credentials owned by a regular application user.

    Admin broker credentials deliberately remain environment-backed and are
    not copied into this table.
    """

    __tablename__ = "user_broker_credentials"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "provider",
            name="uq_user_broker_credentials_user_provider",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    provider = Column(String(20), nullable=False, index=True)
    environment = Column(String(20), nullable=False)
    encrypted_payload = Column(Text, nullable=False)
    encryption_version = Column(Integer, nullable=False, default=1)
    last_validated_at = Column(DateTime(timezone=True), nullable=True)
    last_validation_status = Column(String(20), nullable=True)
    last_validation_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class WatchlistSnapshotRun(Base):
    '''One market/quant snapshot refresh, kept separate from trading runs.'''

    __tablename__ = 'watchlist_snapshot_runs'

    id = Column(Integer, primary_key=True, index=True)
    market = Column(String(10), nullable=False, default='KR', index=True)
    started_at = Column(DateTime(timezone=True), nullable=False, index=True)
    completed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    source_count = Column(Integer, nullable=False, default=0)
    scored_count = Column(Integer, nullable=False, default=0)
    error_count = Column(Integer, nullable=False, default=0)
    elapsed_seconds = Column(Float, nullable=True)
    status = Column(String(20), nullable=False, default='running', index=True)


class WatchlistSnapshotRecovery(Base):
    """Durable, bounded read-only recovery chain; never an execution job."""
    __tablename__ = 'watchlist_snapshot_recoveries'
    id = Column(Integer, primary_key=True)
    root_run_id = Column(Integer, ForeignKey('watchlist_snapshot_runs.id'), nullable=False, unique=True)
    latest_run_id = Column(Integer, ForeignKey('watchlist_snapshot_runs.id'), nullable=False)
    market = Column(String(10), nullable=False, index=True)
    gate_level = Column(Integer, nullable=False)
    universe_hash = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, index=True)
    attempts = Column(Integer, nullable=False, default=0)
    initial_read_calls = Column(Integer, nullable=False, default=0)
    recovery_read_calls = Column(Integer, nullable=False, default=0)
    deadline_at = Column(DateTime(timezone=True), nullable=False)
    next_retry_at = Column(DateTime(timezone=True), nullable=True, index=True)
    reason_code = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False)


class WatchlistSnapshotError(Base):
    """Allowlisted diagnostics only: no provider message, URL or payload."""
    __tablename__ = 'watchlist_snapshot_errors'
    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, ForeignKey('watchlist_snapshot_runs.id'), nullable=False, index=True)
    symbol = Column(String(6), nullable=True, index=True)
    stage = Column(String(20), nullable=False)
    reason_code = Column(String(64), nullable=False)
    exception_type = Column(String(40), nullable=True)
    http_status = Column(Integer, nullable=True)
    retryable = Column(Boolean, nullable=False, default=False)
    attempt = Column(Integer, nullable=False)
    resolved = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False)


class WatchlistSnapshotRefreshClaim(Base):
    """Cross-process single flight with fencing against late workers."""
    __tablename__ = 'watchlist_snapshot_refresh_claims'
    market = Column(String(10), primary_key=True)
    token = Column(String(64), nullable=False)
    run_id = Column(Integer, ForeignKey('watchlist_snapshot_runs.id'), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class WatchlistSnapshotItem(Base):
    '''Per-symbol data belonging to a watchlist snapshot run.'''

    __tablename__ = 'watchlist_snapshot_items'
    __table_args__ = (
        UniqueConstraint(
            'run_id',
            'symbol',
            name='uq_watchlist_snapshot_items_run_symbol',
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(
        Integer,
        ForeignKey('watchlist_snapshot_runs.id'),
        nullable=False,
        index=True,
    )
    symbol = Column(String(20), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    market = Column(String(10), nullable=False, index=True)
    current_price = Column(Float, nullable=True)
    quant_buy_score = Column(Float, nullable=False, default=0.0)
    quant_sell_score = Column(Float, nullable=False, default=0.0)
    indicators_json = Column(Text, nullable=False, default='{}')
    quant_reason = Column(Text, nullable=True)
    captured_at = Column(DateTime(timezone=True), nullable=False, index=True)


class AutomationProfileWatchlistSnapshot(Base):
    """Ranked automation universe, isolated by automation-profile ownership."""

    __tablename__ = 'automation_profile_watchlist_snapshots'
    __table_args__ = (
        UniqueConstraint(
            'owner_user_id', 'profile_id', 'snapshot_date', 'scheduler_slot',
            name='uq_profile_watchlist_snapshot_slot',
        ),
        Index(
            'ix_profile_watchlist_snapshot_owner_created',
            'owner_user_id', 'profile_id', 'generated_at',
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    profile_id = Column(Integer, ForeignKey('strategy_profiles.id'), nullable=False, index=True)
    # NULL denotes a system/Admin profile; regular-user rows always carry their owner.
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    provider = Column(String(20), nullable=False, index=True)
    market = Column(String(10), nullable=False, index=True)
    snapshot_date = Column(String(10), nullable=False, index=True)
    scheduler_slot = Column(String(10), nullable=False, index=True)
    source_run_id = Column(Integer, ForeignKey('watchlist_snapshot_runs.id'), nullable=True, index=True)
    generated_at = Column(DateTime(timezone=True), nullable=False, index=True)
    source_count = Column(Integer, nullable=False, default=0)
    eligible_count = Column(Integer, nullable=False, default=0)
    selected_count = Column(Integer, nullable=False, default=0)
    effective_entry_budget_krw = Column(Float, nullable=False, default=0.0)
    effective_max_candidate_price = Column(Float, nullable=False, default=0.0)
    diagnostics_json = Column(Text, nullable=False, default='{}')
    status = Column(String(20), nullable=False, default='success', index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AutomationProfileWatchlistItem(Base):
    __tablename__ = 'automation_profile_watchlist_items'
    __table_args__ = (
        UniqueConstraint('snapshot_id', 'symbol', name='uq_profile_watchlist_item_symbol'),
        Index('ix_profile_watchlist_item_snapshot_rank', 'snapshot_id', 'rank'),
    )

    id = Column(Integer, primary_key=True, index=True)
    snapshot_id = Column(
        Integer,
        ForeignKey('automation_profile_watchlist_snapshots.id'),
        nullable=False,
        index=True,
    )
    symbol = Column(String(20), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    market = Column(String(10), nullable=False, index=True)
    current_price = Column(Float, nullable=True)
    quant_buy_score = Column(Float, nullable=False, default=0.0)
    quant_sell_score = Column(Float, nullable=False, default=0.0)
    rank = Column(Integer, nullable=False, index=True)
    quant_rank = Column(Integer, nullable=False, index=True)
    ai_rank = Column(Integer, nullable=True, index=True)
    eligible = Column(Boolean, nullable=False, default=True)
    exclusion_reason = Column(String(120), nullable=True)
    indicators_json = Column(Text, nullable=False, default='{}')
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

class AutomationProfileAiCandidateResult(Base):
    """Per-slot runtime/GPT/final audit rows for a profile-scoped run."""

    __tablename__ = 'automation_profile_ai_candidate_results'
    __table_args__ = (
        UniqueConstraint(
            'owner_user_id', 'profile_id', 'snapshot_date', 'scheduler_slot', 'symbol',
            name='uq_automation_profile_ai_candidate_slot_symbol',
        ),
        Index(
            'ix_automation_profile_ai_candidate_scope',
            'owner_user_id', 'profile_id', 'snapshot_date', 'scheduler_slot',
        ),
        Index(
            'ix_automation_profile_ai_candidate_run_rank',
            'run_id', 'final_rank',
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    profile_id = Column(Integer, ForeignKey('strategy_profiles.id'), nullable=False, index=True)
    snapshot_id = Column(
        Integer,
        ForeignKey('automation_profile_watchlist_snapshots.id'),
        nullable=True,
        index=True,
    )
    # TradeRunLog is declared later in this module; keep this audit link
    # logical so existing databases can add the table without FK migration.
    run_id = Column(Integer, nullable=True, index=True)
    snapshot_date = Column(String(10), nullable=False, index=True)
    scheduler_slot = Column(String(10), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    symbol_name = Column(String(200), nullable=True)
    snapshot_rank = Column(Integer, nullable=True)
    runtime_quant_rank = Column(Integer, nullable=True)
    runtime_quant_buy_score = Column(Float, nullable=True)
    runtime_quant_sell_score = Column(Float, nullable=True)
    gpt_target_rank = Column(Integer, nullable=True)
    gpt_used = Column(Boolean, nullable=False, default=False)
    gpt_analysis_status = Column(String(30), nullable=False, default='not_run')
    ai_buy_score = Column(Float, nullable=True)
    ai_sell_score = Column(Float, nullable=True)
    confidence = Column(Float, nullable=True)
    ai_reason = Column(Text, nullable=True)
    final_buy_score = Column(Float, nullable=True)
    final_sell_score = Column(Float, nullable=True)
    final_rank = Column(Integer, nullable=True)
    final_selected = Column(Boolean, nullable=False, default=False)
    diagnostics_json = Column(Text, nullable=False, default='{}')
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

class BrokerAuthToken(Base):
    __tablename__ = "broker_auth_tokens"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(20), nullable=False, index=True)
    token_type = Column(String(40), nullable=False, index=True)
    token_value = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    issued_at = Column(DateTime(timezone=True), nullable=False)
    environment = Column(String(20), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class OrderLog(Base):
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    broker = Column(String(20), nullable=False, default="alpaca")
    market = Column(String(10), nullable=True, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    profile_id = Column(Integer, nullable=True, index=True)
    profile_key = Column(String(80), nullable=True, index=True)
    profile_name = Column(String(80), nullable=True)

    side = Column(String(10), nullable=False)
    order_type = Column(String(20), nullable=False)
    time_in_force = Column(String(20), nullable=True)

    qty = Column(Float, nullable=True)
    notional = Column(Float, nullable=True)
    limit_price = Column(Float, nullable=True)

    client_order_id = Column(String(100), nullable=True, index=True)
    broker_order_id = Column(String(100), nullable=True, unique=True, index=True)
    kis_odno = Column(String(100), nullable=True, index=True)
    kis_orgn_odno = Column(String(100), nullable=True, index=True)

    internal_status = Column(String(30), nullable=False, default="REQUESTED")
    broker_status = Column(String(50), nullable=True)
    broker_order_status = Column(String(50), nullable=True)

    requested_qty = Column(Float, nullable=True)
    filled_qty = Column(Float, nullable=True)
    remaining_qty = Column(Float, nullable=True)
    filled_avg_price = Column(Float, nullable=True)
    avg_fill_price = Column(Float, nullable=True)
    realized_pl = Column(Float, nullable=True)
    currency = Column(String(10), nullable=True, index=True)

    submitted_at = Column(DateTime(timezone=True), nullable=True)
    filled_at = Column(DateTime(timezone=True), nullable=True)
    canceled_at = Column(DateTime(timezone=True), nullable=True)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)

    extended_hours = Column(Boolean, nullable=False, default=False)

    request_payload = Column(Text, nullable=True)
    response_payload = Column(Text, nullable=True)
    last_sync_payload = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    sync_error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class KisOrderValidationLog(Base):
    __tablename__ = "kis_order_validations"

    id = Column(Integer, primary_key=True, index=True)
    market = Column(String(10), nullable=False, default="KR", index=True)
    symbol = Column(String(20), nullable=False, index=True)
    side = Column(String(10), nullable=False, index=True)
    qty = Column(Integer, nullable=False)
    order_type = Column(String(20), nullable=False, default="market")
    validated_for_submission = Column(Boolean, nullable=False, default=False, index=True)
    current_price = Column(Float, nullable=True)
    estimated_amount = Column(Float, nullable=True)
    request_payload = Column(Text, nullable=True)
    response_payload = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class MarketAnalysis(Base):
    __tablename__ = "market_analysis"

    id = Column(Integer, primary_key=True, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    market_regime = Column(String(50), nullable=True)
    entry_bias = Column(String(20), nullable=True)
    entry_allowed = Column(Boolean, nullable=False, default=False)
    market_confidence = Column(Float, nullable=True)
    risk_note = Column(Text, nullable=True)
    macro_summary = Column(Text, nullable=True)
    raw_payload = Column(Text, nullable=True)
    gate_level = Column(Integer, nullable=True)
    gate_profile_name = Column(String(50), nullable=True)
    hard_block_reason = Column(String(120), nullable=True)
    hard_blocked = Column(Boolean, nullable=False, default=False)
    gating_notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    
    
class ReferenceSiteCache(Base):
    __tablename__ = "reference_site_cache"

    id = Column(Integer, primary_key=True, index=True)
    site_name = Column(String(120), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    url = Column(Text, nullable=False)
    category = Column(String(50), nullable=True)
    summary = Column(Text, nullable=False)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    source_status = Column(String(20), nullable=False, default="fresh")


class CompanyEvent(Base):
    __tablename__ = "company_events"

    id = Column(Integer, primary_key=True, index=True)
    market = Column(String(10), nullable=False, index=True)
    provider = Column(String(20), nullable=False, default="investing", index=True)
    symbol = Column(String(20), nullable=False, index=True)
    company_name = Column(String(200), nullable=True)
    event_type = Column(String(40), nullable=False, default="unknown", index=True)
    event_date = Column(Date, nullable=False, index=True)
    event_time_label = Column(String(30), nullable=False, default="unknown")
    source_url = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    eps_forecast = Column(Float, nullable=True)
    revenue_forecast = Column(Float, nullable=True)
    risk_level = Column(String(20), nullable=False, default="medium")
    raw_payload = Column(Text, nullable=True)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SignalLog(Base):
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, index=True)
    symbol = Column(String(20), nullable=False, index=True)

    action = Column(String(20), nullable=False, default="hold")
    buy_score = Column(Float, nullable=True)
    sell_score = Column(Float, nullable=True)
    confidence = Column(Float, nullable=True)

    reason = Column(Text, nullable=True)
    indicator_payload = Column(Text, nullable=True)

    market_analysis_id = Column(Integer, nullable=True, index=True)
    gpt_entry_allowed = Column(Boolean, nullable=True)
    gpt_entry_bias = Column(String(20), nullable=True)
    gpt_market_confidence = Column(Float, nullable=True)

    quant_buy_score = Column(Float, nullable=True)
    quant_sell_score = Column(Float, nullable=True)
    ai_buy_score = Column(Float, nullable=True)
    ai_sell_score = Column(Float, nullable=True)
    final_buy_score = Column(Float, nullable=True)
    final_sell_score = Column(Float, nullable=True)

    quant_reason = Column(Text, nullable=True)
    ai_reason = Column(Text, nullable=True)
    risk_flags = Column(Text, nullable=True)
    approved_by_risk = Column(Boolean, nullable=True)
    position_size_pct = Column(Float, nullable=True)
    planned_stop_loss_pct = Column(Float, nullable=True)
    planned_take_profit_pct = Column(Float, nullable=True)

    related_order_id = Column(Integer, nullable=True)
    signal_status = Column(String(30), nullable=True)
    trigger_source = Column(String(30), nullable=True)
    timeframe = Column(String(20), nullable=True)

    gate_level = Column(Integer, nullable=True)
    gate_profile_name = Column(String(50), nullable=True)
    hard_block_reason = Column(String(120), nullable=True)
    hard_blocked = Column(Boolean, nullable=False, default=False)
    gating_notes = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class RuntimeSetting(Base):
    __tablename__ = "runtime_settings"

    id = Column(Integer, primary_key=True, index=True)
    bot_enabled = Column(Boolean, nullable=False, default=True)
    dry_run = Column(Boolean, nullable=False, default=True)
    kill_switch = Column(Boolean, nullable=False, default=False)
    scheduler_enabled = Column(Boolean, nullable=False, default=False)
    automation_profile_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    # Runtime selection for the custom Automation Profile layer.
    active_automation_profile_key = Column(String(80), nullable=True, index=True)
    automation_mode = Column(String(32), nullable=False, default="off")
    automation_mode_updated_at = Column(DateTime(timezone=True), nullable=True)
    automation_mode_updated_by = Column(String(80), nullable=True)
    automation_mode_reason = Column(Text, nullable=True)
    automation_mode_requires_manual_review = Column(Boolean, nullable=False, default=True)
    operation_mode_requested = Column(String(20), nullable=False, default="paper")
    operation_mode_changed_at = Column(DateTime(timezone=True), nullable=True)
    operation_mode_changed_by = Column(String(80), nullable=True)
    operation_mode_reason = Column(Text, nullable=True)
    default_symbol = Column(String(20), nullable=False, default="AAPL")
    default_gate_level = Column(Integer, nullable=False, default=2)
    max_trades_per_day = Column(Integer, nullable=False, default=3)
    global_daily_entry_limit = Column(Integer, nullable=False, default=2)
    per_symbol_daily_entry_limit = Column(Integer, nullable=False, default=1)
    per_slot_new_entry_limit = Column(Integer, nullable=False, default=1)
    max_open_positions = Column(Integer, nullable=False, default=3)
    quant_selection_mode = Column(String(20), nullable=False, default='A_ONLY')
    quant_shadow_b_enabled = Column(Boolean, nullable=False, default=True)
    quant_shadow_b_candidate_limit = Column(Integer, nullable=False, default=10)
    near_close_block_minutes = Column(Integer, nullable=False, default=15)
    same_direction_cooldown_minutes = Column(Integer, nullable=False, default=120)
    kis_live_auto_enabled = Column(Boolean, nullable=False, default=False)
    kis_live_auto_buy_enabled = Column(Boolean, nullable=False, default=False)
    kis_live_auto_sell_enabled = Column(Boolean, nullable=False, default=False)
    kis_live_auto_requires_manual_confirm = Column(Boolean, nullable=False, default=True)
    kis_live_auto_max_orders_per_day = Column(Integer, nullable=False, default=1)
    kis_live_auto_max_notional_pct = Column(Float, nullable=False, default=0.03)
    agent_chat_live_order_enabled = Column(Boolean, nullable=False, default=False)
    agent_chat_live_order_kis_enabled = Column(Boolean, nullable=False, default=False)
    agent_chat_live_order_buy_enabled = Column(Boolean, nullable=False, default=False)
    agent_chat_live_order_sell_enabled = Column(Boolean, nullable=False, default=False)
    agent_chat_live_order_requires_confirm = Column(Boolean, nullable=False, default=True)
    agent_chat_live_order_confirm_ttl_seconds = Column(Integer, nullable=False, default=120)
    agent_chat_live_order_max_orders_per_day = Column(Integer, nullable=False, default=1)
    agent_chat_live_order_max_notional_pct = Column(Float, nullable=False, default=0.03)
    agent_chat_live_order_max_notional_krw = Column(Float, nullable=False, default=50000)
    agent_chat_live_order_allow_market_order = Column(Boolean, nullable=False, default=True)
    agent_chat_live_order_allow_limit_order = Column(Boolean, nullable=False, default=False)
    agent_chat_live_order_requires_recent_price = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_sell_enabled = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_stop_loss_enabled = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_take_profit_enabled = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_sell_stop_loss_enabled = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_sell_take_profit_enabled = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_sell_requires_queue_review = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_sell_max_orders_per_day = Column(Integer, nullable=False, default=1)
    kis_limited_auto_sell_max_notional_pct = Column(Float, nullable=False, default=0.03)
    kis_limited_auto_sell_min_shadow_occurrences = Column(Integer, nullable=False, default=1)
    kis_limited_auto_sell_allow_manual_review_trigger = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_sell_allow_take_profit_trigger = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_buy_enabled = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_buy_readiness_enabled = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_shadow_enabled = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_requires_shadow_review = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_max_orders_per_day = Column(Integer, nullable=False, default=1)
    kis_limited_auto_buy_max_notional_pct = Column(Float, nullable=False, default=0.03)
    kis_limited_auto_buy_max_notional_krw = Column(Float, nullable=False, default=55000)
    kis_limited_auto_buy_min_cash_buffer_krw = Column(Float, nullable=False, default=0)
    kis_limited_auto_buy_requires_existing_sell_guards = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_min_final_score = Column(Float, nullable=False, default=75)
    kis_limited_auto_buy_min_confidence = Column(Float, nullable=False, default=0.70)
    kis_limited_auto_buy_max_positions = Column(Integer, nullable=False, default=3)
    kis_limited_auto_buy_block_if_position_exists = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_block_if_open_order_exists = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_allow_reentry_same_day = Column(Boolean, nullable=False, default=False)
    kis_limited_auto_buy_require_market_open = Column(Boolean, nullable=False, default=True)
    kis_limited_auto_buy_no_new_entry_after = Column(String(5), nullable=False, default="14:50")
    kis_limited_auto_buy_allow_gpt_hard_block = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_buy_enabled = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_buy_requires_recent_dry_run = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_buy_recent_dry_run_ttl_minutes = Column(Integer, nullable=False, default=30)
    strategy_live_auto_buy_max_orders_per_day = Column(Integer, nullable=False, default=1)
    strategy_live_auto_buy_max_notional_krw = Column(Float, nullable=False, default=50000)
    strategy_live_auto_buy_max_notional_pct = Column(Float, nullable=False, default=0.03)
    strategy_live_auto_buy_allowed_profiles = Column(Text, nullable=False, default='["safe", "balanced"]')
    strategy_live_auto_buy_allow_aggressive = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_buy_requires_operator_confirm = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_buy_block_after_loss_limit = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_buy_block_after_target_hit = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_buy_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    auto_buy_live_phase1_enabled = Column(Boolean, nullable=False, default=False)
    auto_buy_live_phase1_max_orders_per_day = Column(Integer, nullable=False, default=1)
    auto_buy_live_phase1_max_notional_pct = Column(Float, nullable=False, default=0.03)
    auto_buy_live_phase1_max_notional_krw = Column(Float, nullable=False, default=50000)
    auto_buy_live_phase1_require_production_ready = Column(Boolean, nullable=False, default=True)
    auto_buy_live_phase1_allow_real_orders = Column(Boolean, nullable=False, default=False)
    auto_buy_live_phase1_provider = Column(String(20), nullable=False, default="kis")
    auto_sell_live_phase1_enabled = Column(Boolean, nullable=False, default=False)
    auto_sell_live_phase1_max_orders_per_day = Column(Integer, nullable=False, default=1)
    auto_sell_live_phase1_allow_real_orders = Column(Boolean, nullable=False, default=False)
    auto_sell_live_phase1_require_production_ready = Column(Boolean, nullable=False, default=True)
    auto_sell_live_phase1_provider = Column(String(20), nullable=False, default="kis")
    auto_sell_live_phase1_allowed_candidate_types = Column(Text, nullable=False, default='["stop_loss", "take_profit", "trend_breakdown", "weak_momentum"]')
    strategy_auto_buy_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    strategy_auto_buy_scheduler_dry_run_only = Column(Boolean, nullable=False, default=True)
    strategy_auto_buy_scheduler_allow_live_orders = Column(Boolean, nullable=False, default=False)
    strategy_auto_buy_scheduler_profile_source = Column(String(20), nullable=False, default="active")
    strategy_auto_buy_scheduler_max_runs_per_day = Column(Integer, nullable=False, default=3)
    strategy_auto_buy_scheduler_min_minutes_between_runs = Column(Integer, nullable=False, default=60)
    strategy_auto_buy_scheduler_promotion_ttl_minutes = Column(Integer, nullable=False, default=45)
    strategy_auto_buy_scheduler_create_promotion_on_would_buy = Column(Boolean, nullable=False, default=True)
    strategy_auto_buy_scheduler_block_when_kill_switch = Column(Boolean, nullable=False, default=True)
    strategy_auto_buy_scheduler_block_when_market_closed = Column(Boolean, nullable=False, default=True)
    strategy_auto_buy_scheduler_block_after_no_new_entry_time = Column(Boolean, nullable=False, default=True)
    strategy_auto_buy_scheduler_no_new_entry_after = Column(String(5), nullable=False, default="15:00")
    strategy_auto_buy_scheduler_allowed_profiles = Column(Text, nullable=False, default='["safe", "balanced"]')
    strategy_auto_buy_scheduler_allow_aggressive = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_enabled = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_requires_operator_confirm = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_exit_max_orders_per_day = Column(Integer, nullable=False, default=1)
    strategy_live_auto_exit_max_notional_krw = Column(Float, nullable=False, default=50000)
    strategy_live_auto_exit_max_position_pct = Column(Float, nullable=False, default=1.0)
    strategy_live_auto_exit_allow_stop_loss = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_exit_allow_take_profit = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_allow_max_holding_days = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_allow_monthly_loss_exit = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_exit_allow_target_hit_reduce = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_allowed_profiles = Column(Text, nullable=False, default='["safe", "balanced"]')
    strategy_live_auto_exit_allow_aggressive = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    strategy_live_auto_exit_requires_cost_basis = Column(Boolean, nullable=False, default=True)
    strategy_live_auto_exit_min_quantity = Column(Integer, nullable=False, default=1)
    position_management_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    kis_position_lifecycle_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    position_management_scheduler_dry_run_only = Column(Boolean, nullable=False, default=True)
    position_management_scheduler_allow_live_orders = Column(Boolean, nullable=False, default=False)
    operation_test3_enabled = Column(Boolean, nullable=False, default=False)
    operation_test3_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    operation_test3_allow_real_orders = Column(Boolean, nullable=False, default=False)
    operation_test3_position_management_enabled = Column(Boolean, nullable=False, default=False)
    operation_test3_stop_loss_enabled = Column(Boolean, nullable=False, default=True)
    operation_test3_take_profit_enabled = Column(Boolean, nullable=False, default=False)
    operation_test3_max_sell_orders_per_day = Column(Integer, nullable=False, default=1)
    operation_test4_enabled = Column(Boolean, nullable=False, default=False)
    operation_test4_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    operation_test4_allow_real_entry = Column(Boolean, nullable=False, default=False)
    operation_test4_allow_real_exit = Column(Boolean, nullable=False, default=False)
    operation_test4_entry_enabled = Column(Boolean, nullable=False, default=False)
    operation_test4_position_management_enabled = Column(Boolean, nullable=False, default=False)
    operation_test4_stop_loss_enabled = Column(Boolean, nullable=False, default=True)
    operation_test4_take_profit_enabled = Column(Boolean, nullable=False, default=True)
    operation_test4_min_position_pct = Column(Float, nullable=False, default=10.0)
    operation_test4_max_position_pct = Column(Float, nullable=False, default=100.0)
    operation_test4_max_order_notional_krw = Column(Float, nullable=False, default=1_000_000.0)
    operation_test4_price_cap_krw = Column(Float, nullable=False, default=1_000_000.0)
    operation_test4_max_buy_orders_per_day = Column(Integer, nullable=False, default=3)
    operation_test4_max_sell_orders_per_day = Column(Integer, nullable=False, default=3)
    operation_test4_max_open_positions = Column(Integer, nullable=False, default=1)
    operation_test4_allow_single_share_budget_bump = Column(Boolean, nullable=False, default=True)
    operation_test4_cash_only = Column(Boolean, nullable=False, default=True)
    operation_test4_no_new_entry_after = Column(String(5), nullable=False, default="14:00")
    # A next-session reservation is separate from live execution flags.
    operation_test4_scheduler_arm_mode = Column(String(32), nullable=False, default="disarmed")
    operation_test4_target_trading_date = Column(String(10), nullable=True)
    operation_test4_scheduler_armed_at = Column(DateTime(timezone=True), nullable=True)
    operation_test4_scheduler_last_error = Column(Text, nullable=True)
    operation_test4_scheduler_last_stage = Column(String(64), nullable=True)
    operation_test4_scheduler_last_entry_decision = Column(String(32), nullable=True)
    operation_test4_scheduler_last_evaluated_trade_date = Column(String(10), nullable=True)
    operation_test4_scheduler_last_evaluated_slot_kst = Column(String(5), nullable=True)
    operation_test4_weekly_window_enabled = Column(Boolean, nullable=False, default=False)
    operation_test4_weekly_start_date = Column(String(10), nullable=True)
    operation_test4_weekly_end_date = Column(String(10), nullable=True)
    operation_test4_weekly_auto_rollover = Column(Boolean, nullable=False, default=False)
    operation_test4_weekly_authorized_at = Column(DateTime(timezone=True), nullable=True)
    portfolio_orchestrator_enabled = Column(Boolean, nullable=False, default=False)
    portfolio_orchestrator_allow_live_orders = Column(Boolean, nullable=False, default=False)
    portfolio_orchestrator_positions_first = Column(Boolean, nullable=False, default=True)
    portfolio_orchestrator_max_actions_per_run = Column(Integer, nullable=False, default=1)
    portfolio_orchestrator_require_production_ready = Column(Boolean, nullable=False, default=True)
    portfolio_orchestrator_skip_buy_if_sell_candidate = Column(Boolean, nullable=False, default=True)
    portfolio_orchestrator_skip_buy_if_sync_required = Column(Boolean, nullable=False, default=True)
    portfolio_orchestrator_skip_buy_if_exit_critical = Column(Boolean, nullable=False, default=True)
    broker_sync_watchdog_enabled = Column(Boolean, nullable=False, default=False)
    broker_sync_watchdog_block_automation_on_unsafe = Column(Boolean, nullable=False, default=True)
    broker_sync_watchdog_stale_order_minutes = Column(Integer, nullable=False, default=10)
    broker_sync_watchdog_stale_position_minutes = Column(Integer, nullable=False, default=10)
    broker_sync_watchdog_allow_broker_reads = Column(Boolean, nullable=False, default=True)
    broker_sync_watchdog_allow_local_status_updates = Column(Boolean, nullable=False, default=False)
    broker_sync_watchdog_allow_order_submit = Column(Boolean, nullable=False, default=False)
    broker_sync_watchdog_allow_order_cancel = Column(Boolean, nullable=False, default=False)
    automation_soak_enabled = Column(Boolean, nullable=False, default=False)
    automation_soak_mode = Column(String(40), nullable=False, default="dry_run_monitoring")
    automation_soak_allow_live_phase1 = Column(Boolean, nullable=False, default=False)
    automation_soak_max_cycles_per_day = Column(Integer, nullable=False, default=3)
    automation_soak_max_actions_per_day = Column(Integer, nullable=False, default=1)
    automation_soak_require_broker_sync_healthy = Column(Boolean, nullable=False, default=True)
    automation_soak_require_production_ready = Column(Boolean, nullable=False, default=True)
    automation_soak_stop_on_any_critical = Column(Boolean, nullable=False, default=True)
    automation_soak_kill_latch_active = Column(Boolean, nullable=False, default=False)
    automation_soak_kill_latch_reason = Column(Text, nullable=True)
    automation_soak_kill_latch_triggered_at = Column(DateTime(timezone=True), nullable=True)
    automation_soak_last_successful_cycle_at = Column(DateTime(timezone=True), nullable=True)
    automation_soak_consecutive_failure_count = Column(Integer, nullable=False, default=0)
    automation_soak_max_consecutive_failures = Column(Integer, nullable=False, default=2)
    automation_soak_max_daily_loss_pct = Column(Float, nullable=False, default=0.02)
    automation_soak_max_daily_loss_amount = Column(Float, nullable=True)
    automation_soak_max_unmatched_order_count = Column(Integer, nullable=False, default=0)
    automation_soak_max_pending_sync_count = Column(Integer, nullable=False, default=0)
    automation_soak_max_stale_order_count = Column(Integer, nullable=False, default=0)
    automation_release_enabled = Column(Boolean, nullable=False, default=False)
    automation_release_mode = Column(String(40), nullable=False, default="controlled_phase1")
    automation_release_armed_at = Column(DateTime(timezone=True), nullable=True)
    automation_release_armed_by = Column(String(80), nullable=True)
    automation_release_disarmed_at = Column(DateTime(timezone=True), nullable=True)
    automation_release_reason = Column(Text, nullable=True)
    automation_release_require_soak_pass = Column(Boolean, nullable=False, default=True)
    automation_release_require_watchdog_healthy = Column(Boolean, nullable=False, default=True)
    automation_release_require_production_ready = Column(Boolean, nullable=False, default=True)
    automation_release_require_kill_latch_clear = Column(Boolean, nullable=False, default=True)
    automation_release_max_actions_per_cycle = Column(Integer, nullable=False, default=1)
    automation_release_max_daily_auto_actions = Column(Integer, nullable=False, default=2)
    automation_release_max_daily_auto_buys = Column(Integer, nullable=False, default=1)
    automation_release_max_daily_auto_sells = Column(Integer, nullable=False, default=1)
    automation_release_allow_live_phase1 = Column(Boolean, nullable=False, default=False)
    automation_release_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    kis_scheduler_enabled = Column(Boolean, nullable=False, default=False)
    kis_scheduler_dry_run = Column(Boolean, nullable=False, default=True)
    kis_scheduler_live_enabled = Column(Boolean, nullable=False, default=False)
    kis_scheduler_allow_real_orders = Column(Boolean, nullable=False, default=False)
    kis_scheduler_configured_allow_real_orders = Column(Boolean, nullable=False, default=False)
    kis_scheduler_buy_enabled = Column(Boolean, nullable=False, default=False)
    kis_scheduler_sell_enabled = Column(Boolean, nullable=False, default=False)
    kis_scheduler_allow_limited_auto_buy = Column(Boolean, nullable=False, default=False)
    kis_scheduler_allow_limited_auto_sell = Column(Boolean, nullable=False, default=False)
    kis_scheduler_max_live_orders_per_day = Column(Integer, nullable=False, default=1)
    kis_scheduler_live_requires_dry_run_false = Column(Boolean, nullable=False, default=True)
    kis_scheduler_live_respect_kill_switch = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class StrategyProfile(Base):
    __tablename__ = "strategy_profiles"
    __table_args__ = (
        # A create retry is idempotent only within the owning user's scope.
        # Nullable legacy/admin rows remain independent under SQLite and
        # PostgreSQL unique-index NULL semantics.
        Index(
            'ix_strategy_profiles_owner_client_request_id',
            'owner_user_id',
            'client_request_id',
            unique=True,
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    profile_name = Column(String(40), nullable=False, unique=True, index=True)
    display_name = Column(String(80), nullable=False)
    description = Column(Text, nullable=True)
    monthly_target_return_pct = Column(Float, nullable=False)
    monthly_target_min_pct = Column(Float, nullable=False)
    monthly_target_max_pct = Column(Float, nullable=False)
    monthly_max_loss_pct = Column(Float, nullable=False)
    daily_max_loss_pct = Column(Float, nullable=False)
    max_order_notional_pct = Column(Float, nullable=False)
    max_order_notional_krw = Column(Float, nullable=False)
    max_trades_per_day = Column(Integer, nullable=False)
    max_positions = Column(Integer, nullable=False)
    buy_score_threshold = Column(Float, nullable=False)
    sell_score_threshold = Column(Float, nullable=False)
    stop_loss_pct = Column(Float, nullable=False)
    take_profit_pct = Column(Float, nullable=False)
    max_holding_days = Column(Integer, nullable=False)
    stop_after_monthly_target = Column(Boolean, nullable=False, default=False)
    reduce_size_after_loss = Column(Boolean, nullable=False, default=True)
    consecutive_loss_reduce_threshold = Column(Integer, nullable=False, default=1)
    is_active = Column(Boolean, nullable=False, default=False, index=True)
    is_builtin = Column(Boolean, nullable=False, default=True, index=True)
    # PR108 custom automation profile fields. The legacy risk-profile fields
    # above remain the source for the existing /strategy/profiles API; these
    # nullable columns let the new configuration layer coexist without
    # changing Test4 or the legacy presets.
    profile_key = Column(String(80), nullable=True, unique=True, index=True)
    custom_name = Column(String(120), nullable=True)
    provider = Column(String(20), nullable=True)
    market = Column(String(10), nullable=True)
    enabled = Column(Boolean, nullable=True, default=False, index=True)
    custom_status = Column(String(20), nullable=True, index=True)
    settings_json = Column(Text, nullable=True)
    client_request_id = Column(String(120), nullable=True)
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class StrategyProfileAudit(Base):
    __tablename__ = "strategy_profile_audits"

    id = Column(Integer, primary_key=True, index=True)
    action = Column(String(80), nullable=False, index=True)
    previous_profile = Column(String(40), nullable=True, index=True)
    new_profile = Column(String(40), nullable=True, index=True)
    before_snapshot = Column(Text, nullable=True)
    after_snapshot = Column(Text, nullable=True)
    confirm_operator_ack = Column(Boolean, nullable=False, default=False)
    source = Column(String(80), nullable=False, default="unknown", index=True)
    safety_flags = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class StrategyPerformanceSnapshot(Base):
    __tablename__ = "strategy_performance_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(20), nullable=False, index=True)
    market = Column(String(10), nullable=False, index=True)
    profile_name = Column(String(40), nullable=False, index=True)
    period_type = Column(String(20), nullable=False, index=True)
    period_key = Column(String(20), nullable=False, index=True)
    realized_pnl = Column(Float, nullable=False, default=0)
    unrealized_pnl = Column(Float, nullable=False, default=0)
    gross_pnl = Column(Float, nullable=False, default=0)
    estimated_fees = Column(Float, nullable=False, default=0)
    net_pnl_estimated = Column(Float, nullable=False, default=0)
    pnl_pct = Column(Float, nullable=False, default=0)
    target_progress_pct = Column(Float, nullable=True)
    loss_budget_used_pct = Column(Float, nullable=True)
    orders_count = Column(Integer, nullable=False, default=0)
    filled_orders_count = Column(Integer, nullable=False, default=0)
    rejected_orders_count = Column(Integer, nullable=False, default=0)
    win_rate = Column(Float, nullable=False, default=0)
    profit_factor = Column(Float, nullable=True)
    max_drawdown_pct = Column(Float, nullable=False, default=0)
    data_quality = Column(Text, nullable=True)
    source_payload = Column(Text, nullable=True)
    safety_flags = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class StrategyLiveAutoBuyAttempt(Base):
    __tablename__ = "strategy_live_auto_buy_attempts"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(20), nullable=False, default="kis", index=True)
    market = Column(String(10), nullable=False, default="KR", index=True)
    active_profile = Column(String(40), nullable=True, index=True)
    symbol = Column(String(20), nullable=True, index=True)
    symbol_name = Column(String(160), nullable=True)
    status = Column(String(40), nullable=False, default="blocked", index=True)
    trigger_source = Column(String(80), nullable=False, default="manual", index=True)
    client_request_id = Column(String(120), nullable=True, index=True)
    source_dry_run_id = Column(Integer, nullable=True, index=True)
    source_signal_id = Column(Integer, nullable=True, index=True)
    source_trade_run_id = Column(Integer, nullable=True, index=True)
    requested_notional_krw = Column(Float, nullable=True)
    approved_notional_krw = Column(Float, nullable=True)
    quantity = Column(Float, nullable=True)
    estimated_price = Column(Float, nullable=True)
    estimated_notional_krw = Column(Float, nullable=True)
    target_risk_result = Column(Text, nullable=True)
    validation_result = Column(Text, nullable=True)
    related_order_id = Column(Integer, nullable=True, index=True)
    broker_order_id = Column(String(100), nullable=True, index=True)
    block_reason = Column(String(160), nullable=True, index=True)
    risk_flags = Column(Text, nullable=True)
    gating_notes = Column(Text, nullable=True)
    safety_flags = Column(Text, nullable=True)
    request_payload = Column(Text, nullable=True)
    response_payload = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    synced_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AutomationProfileBuyReservation(Base):
    __tablename__ = 'automation_profile_buy_reservations'

    id = Column(Integer, primary_key=True, index=True)
    reservation_key = Column(String(180), nullable=False, unique=True, index=True)
    provider = Column(String(20), nullable=False, default='kis', index=True)
    market = Column(String(10), nullable=False, default='KR', index=True)
    profile_key = Column(String(80), nullable=False, index=True)
    trade_date_kst = Column(String(10), nullable=False, index=True)
    scheduler_slot_kst = Column(String(5), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    status = Column(String(30), nullable=False, default='reserved', index=True)
    order_id = Column(Integer, nullable=True, index=True)
    attempt_id = Column(Integer, nullable=True, index=True)
    block_reason = Column(String(160), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class StrategyAutoBuyPromotion(Base):
    __tablename__ = "strategy_auto_buy_promotions"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(20), nullable=False, default="kis", index=True)
    market = Column(String(10), nullable=False, default="KR", index=True)
    active_profile = Column(String(40), nullable=True, index=True)
    symbol = Column(String(20), nullable=True, index=True)
    symbol_name = Column(String(160), nullable=True)
    status = Column(String(40), nullable=False, default="pending", index=True)
    promotion_reason = Column(Text, nullable=True)
    source_dry_run_signal_id = Column(Integer, nullable=True, index=True)
    source_dry_run_trade_run_id = Column(Integer, nullable=True, index=True)
    source_dry_run_order_id = Column(Integer, nullable=True, index=True)
    dry_run_action = Column(String(40), nullable=True, index=True)
    buy_score = Column(Float, nullable=True)
    sell_score = Column(Float, nullable=True)
    final_score = Column(Float, nullable=True)
    confidence = Column(Float, nullable=True)
    recommended_notional_krw = Column(Float, nullable=True)
    simulated_quantity = Column(Float, nullable=True)
    simulated_price = Column(Float, nullable=True)
    simulated_notional_krw = Column(Float, nullable=True)
    target_risk_result = Column(Text, nullable=True)
    block_reason = Column(String(160), nullable=True, index=True)
    risk_flags = Column(Text, nullable=True)
    gating_notes = Column(Text, nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    promoted_to_live_attempt_id = Column(Integer, nullable=True, index=True)
    related_live_order_id = Column(Integer, nullable=True, index=True)
    converted_live_attempt_id = Column(Integer, nullable=True, index=True)
    converted_order_id = Column(Integer, nullable=True, index=True)
    converted_at = Column(DateTime(timezone=True), nullable=True)
    conversion_status = Column(String(40), nullable=True, index=True)
    last_sync_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_status = Column(String(40), nullable=True, index=True)
    trace_payload_json = Column(Text, nullable=True)
    request_payload = Column(Text, nullable=True)
    response_payload = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class StrategyLiveAutoExitAttempt(Base):
    __tablename__ = "strategy_live_auto_exit_attempts"

    id = Column(Integer, primary_key=True, index=True)
    provider = Column(String(20), nullable=False, default="kis", index=True)
    market = Column(String(10), nullable=False, default="KR", index=True)
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    profile_id = Column(Integer, nullable=True, index=True)
    profile_key = Column(String(80), nullable=True, index=True)
    profile_name = Column(String(80), nullable=True)
    exit_cycle_key = Column(String(180), nullable=True, index=True)
    retry_index = Column(Integer, nullable=False, default=0)
    active_profile = Column(String(40), nullable=True, index=True)
    symbol = Column(String(20), nullable=True, index=True)
    symbol_name = Column(String(160), nullable=True)
    status = Column(String(40), nullable=False, default="blocked", index=True)
    trigger_source = Column(String(80), nullable=False, default="manual", index=True)
    client_request_id = Column(String(120), nullable=True, index=True)
    exit_trigger = Column(String(40), nullable=True, index=True)
    exit_reason = Column(Text, nullable=True)
    quantity = Column(Float, nullable=True)
    current_price = Column(Float, nullable=True)
    cost_basis = Column(Float, nullable=True)
    unrealized_pnl = Column(Float, nullable=True)
    unrealized_pnl_pct = Column(Float, nullable=True)
    stop_loss_pct = Column(Float, nullable=True)
    take_profit_pct = Column(Float, nullable=True)
    max_holding_days = Column(Integer, nullable=True)
    position_age_days = Column(Float, nullable=True)
    requested_notional_krw = Column(Float, nullable=True)
    approved_notional_krw = Column(Float, nullable=True)
    target_risk_result = Column(Text, nullable=True)
    validation_result = Column(Text, nullable=True)
    related_order_id = Column(Integer, nullable=True, index=True)
    broker_order_id = Column(String(100), nullable=True, index=True)
    block_reason = Column(String(160), nullable=True, index=True)
    risk_flags = Column(Text, nullable=True)
    gating_notes = Column(Text, nullable=True)
    safety_flags = Column(Text, nullable=True)
    request_payload = Column(Text, nullable=True)
    response_payload = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    synced_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class PositionExitRetryJob(Base):
    """Durable, bounded retry state for transient KIS held-position read errors."""

    __tablename__ = "position_exit_retry_jobs"

    id = Column(Integer, primary_key=True, index=True)
    exit_cycle_key = Column(String(180), nullable=False, unique=True, index=True)
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    profile_id = Column(Integer, nullable=True, index=True)
    profile_key = Column(String(80), nullable=False, index=True)
    profile_name = Column(String(80), nullable=True)
    provider = Column(String(20), nullable=False, default="kis", index=True)
    market = Column(String(10), nullable=False, default="KR", index=True)
    scheduler_slot = Column(String(80), nullable=False)
    symbol = Column(String(20), nullable=True, index=True)
    retry_count = Column(Integer, nullable=False, default=0)
    max_retries = Column(Integer, nullable=False, default=3)
    next_retry_at = Column(DateTime(timezone=True), nullable=False, index=True)
    status = Column(String(30), nullable=False, default="pending", index=True)
    last_block_reason = Column(String(160), nullable=True)
    diagnostics_json = Column(Text, nullable=True)
    claimed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class PositionExitCheckEvent(Base):
    """Append-only observations. Execution never uses this table to make decisions."""

    __tablename__ = 'position_exit_check_events'
    id = Column(String(64), primary_key=True)
    account_scope = Column(String(48), nullable=False)
    owner_user_id = Column(Integer, nullable=True)
    profile_id = Column(Integer, nullable=True)
    profile_snapshot_version = Column(String(64), nullable=True)
    broker = Column(String(20), nullable=False)
    environment = Column(String(12), nullable=True)
    symbol = Column(String(20), nullable=True)
    lifecycle_id = Column(Integer, nullable=True)
    entry_order_id = Column(Integer, nullable=True)
    exit_order_id = Column(Integer, nullable=True)
    trade_run_id = Column(Integer, nullable=True)
    observation_key = Column(String(180), nullable=True)
    scheduler_slot = Column(String(80), nullable=True)
    scheduler_slot_id = Column(Integer, nullable=True)
    parent_operation_id = Column(String(64), nullable=False)
    retry_job_id = Column(Integer, nullable=True)
    attempt = Column(Integer, nullable=True)
    trigger = Column(String(32), nullable=False)
    policy_version = Column(String(40), nullable=False)
    scheduled_due_at = Column(DateTime(timezone=True), nullable=True)
    evaluation_started_at = Column(DateTime(timezone=True), nullable=False)
    decision_at = Column(DateTime(timezone=True), nullable=True)
    evaluation_completed_at = Column(DateTime(timezone=True), nullable=False)
    persisted_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_due_at = Column(DateTime(timezone=True), nullable=True)
    decision = Column(String(16), nullable=False)
    evidence_json = Column(Text, nullable=False)
    __table_args__ = (
        Index('ix_exit_check_scope_time', 'account_scope', 'evaluation_started_at', 'id'),
        Index('ix_exit_check_scope_lifecycle', 'account_scope', 'lifecycle_id', 'evaluation_started_at'),
    )


class KisShadowExitReviewQueueState(Base):
    __tablename__ = "kis_shadow_exit_review_queue_state"

    id = Column(Integer, primary_key=True, index=True)
    queue_key = Column(String(180), nullable=False, unique=True, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    trigger = Column(String(50), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="open", index=True)
    operator_note = Column(Text, nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class PositionLifecycle(Base):
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    __tablename__ = "position_lifecycles"

    id = Column(Integer, primary_key=True, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    entry_order_id = Column(Integer, nullable=False, unique=True, index=True)
    entry_source = Column(String(40), nullable=False, default="order_log")
    entry_time_source = Column(
        String(80), nullable=False, default="order_timestamp_fallback"
    )
    entry_price = Column(Float, nullable=False)
    cost_basis = Column(Float, nullable=False)
    quantity = Column(Float, nullable=False, default=1.0)
    status = Column(String(20), nullable=False, default="open", index=True)
    opened_at = Column(DateTime(timezone=True), nullable=False)
    last_price = Column(Float, nullable=True)
    unrealized_pl = Column(Float, nullable=True)
    unrealized_pl_pct = Column(Float, nullable=True)
    max_price_since_entry = Column(Float, nullable=True)
    stop_loss_threshold_pct = Column(Float, nullable=True)
    take_profit_threshold_pct = Column(Float, nullable=True)
    exit_reason = Column(Text, nullable=True)
    exit_order_id = Column(Integer, nullable=True, index=True)
    exit_order_status = Column(String(40), nullable=True)
    manual_review_required = Column(Boolean, nullable=False, default=False)
    closed_at = Column(DateTime(timezone=True), nullable=True)
    last_evaluated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class OperationTest4Cycle(Base):
    __tablename__ = "operation_test_cycles"

    id = Column(Integer, primary_key=True, index=True)
    cycle_key = Column(String(120), nullable=False)
    operation_test = Column(String(20), nullable=False, default="test4")
    provider = Column(String(20), nullable=False, default="kis")
    market = Column(String(10), nullable=False, default="KR")
    symbol = Column(String(20), nullable=False)
    status = Column(String(30), nullable=False, default="idle")
    entry_trigger_source = Column(String(80), nullable=True)
    min_position_pct = Column(Float, nullable=False, default=10.0)
    max_position_pct = Column(Float, nullable=False, default=100.0)
    price_cap_krw = Column(Float, nullable=False, default=1_000_000.0)
    max_order_notional_krw = Column(Float, nullable=False, default=1_000_000.0)
    equity_at_entry = Column(Float, nullable=True)
    orderable_cash_at_entry = Column(Float, nullable=True)
    estimated_entry_price = Column(Float, nullable=True)
    requested_quantity = Column(Integer, nullable=True)
    estimated_notional = Column(Float, nullable=True)
    effective_position_pct = Column(Float, nullable=True)
    entry_order_id = Column(Integer, nullable=True)
    entry_broker_order_id = Column(String(100), nullable=True)
    entry_filled_quantity = Column(Float, nullable=True)
    entry_average_fill_price = Column(Float, nullable=True)
    lifecycle_id = Column(Integer, nullable=True)
    exit_order_id = Column(Integer, nullable=True)
    exit_reason = Column(Text, nullable=True)
    manual_review_required = Column(Boolean, nullable=False, default=False)
    last_error = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    entry_submitted_at = Column(DateTime(timezone=True), nullable=True)
    entry_filled_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)



class OperationTest4EntryReservation(Base):
    """Durable exactly-once claim for one Test4 entry slot."""

    __tablename__ = "operation_test4_entry_reservations"

    id = Column(Integer, primary_key=True, index=True)
    trade_date_kst = Column(String(10), nullable=False, index=True)
    entry_slot_kst = Column(String(5), nullable=False, default="09:35", index=True)
    reservation_token = Column(String(64), nullable=False, unique=True, index=True)
    cycle_id = Column(Integer, nullable=True, index=True)
    submission_attempted = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "trade_date_kst",
            "entry_slot_kst",
            name="uq_operation_test4_entry_reservation_slot",
        ),
    )

class OperationTestLiveModeClaim(Base):
    """One durable owner for mutually exclusive Test3/Test4 activation."""

    __tablename__ = "operation_test_live_mode_claims"

    id = Column(Integer, primary_key=True, index=True)
    scope_key = Column(String(64), nullable=False, unique=True, index=True)
    owner = Column(String(20), nullable=False, default="")
    generation = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

class KisOrderReconciliationState(Base):
    """Durable read-only reconciliation lease and public account diagnostics."""
    __tablename__ = 'kis_order_reconciliation_states'

    scope_key = Column(String(40), primary_key=True)
    lease_token = Column(String(32), nullable=True)
    lease_until = Column(DateTime, nullable=True)
    next_attempt_at = Column(DateTime, nullable=True)
    last_synced_at = Column(DateTime, nullable=True)
    checked_count = Column(Integer, nullable=False, default=0)
    finalized_count = Column(Integer, nullable=False, default=0)
    failure_count = Column(Integer, nullable=False, default=0)
    last_failure_reason = Column(String(80), nullable=True)


class TradeRunLog(Base):
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    __tablename__ = "trade_run_logs"

    id = Column(Integer, primary_key=True, index=True)
    run_key = Column(String(64), nullable=False, index=True)
    trigger_source = Column(String(40), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    mode = Column(String(30), nullable=False, default="entry_scan", index=True)
    parent_run_key = Column(String(64), nullable=True, index=True)
    symbol_role = Column(String(30), nullable=True, index=True)
    gate_level = Column(Integer, nullable=True)
    stage = Column(String(20), nullable=False, default="precheck")
    result = Column(String(40), nullable=False, default="pending")
    reason = Column(Text, nullable=True)
    signal_id = Column(Integer, nullable=True, index=True)
    order_id = Column(Integer, nullable=True, index=True)
    request_payload = Column(Text, nullable=True)
    response_payload = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserAutoTradingSlotClaim(Base):
    __tablename__ = 'user_auto_trading_slot_claims'

    __table_args__ = (
        UniqueConstraint(
            'user_id', 'provider', 'market', 'trading_date', 'scheduler_slot',
            name='uq_user_auto_trading_slot_claim',
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    provider = Column(String(20), nullable=False, index=True)
    market = Column(String(10), nullable=False, index=True)
    trading_date = Column(String(10), nullable=False, index=True)
    scheduler_slot = Column(String(20), nullable=False, index=True)
    run_key = Column(String(64), nullable=False, index=True)
    status = Column(String(20), nullable=False, default='claimed', index=True)
    result = Column(String(40), nullable=True)
    reason = Column(String(160), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class QuantABObservation(Base):
    __tablename__ = 'quant_ab_observations'

    id = Column(Integer, primary_key=True, index=True)
    observation_key = Column(String(180), nullable=False, unique=True, index=True)
    run_key = Column(String(64), nullable=False, index=True)
    # Stable experiment unit, kept separate from legacy run identity.
    experiment_cohort_key = Column(String(180), nullable=True, index=True)
    trade_run_id = Column(Integer, nullable=True, index=True)
    trigger_source = Column(String(40), nullable=False, index=True)
    provider = Column(String(20), nullable=False, default='kis', index=True)
    market = Column(String(10), nullable=False, default='KR', index=True)
    symbol = Column(String(20), nullable=False, index=True)
    observed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    decision_slot = Column(String(40), nullable=True, index=True)
    gate_level = Column(Integer, nullable=True)
    authoritative_variant = Column(String(10), nullable=False, default='A')
    shadow_variant = Column(String(10), nullable=False, default='B')
    current_price = Column(Float, nullable=True)
    # Immutable decision-time telemetry. Historical observations remain NULL.
    market_regime_snapshot_id = Column(Integer, nullable=True)
    market_regime_calculation_date = Column(Date, nullable=True)
    market_regime_calculated_at = Column(DateTime(timezone=True), nullable=True)
    market_regime_stage = Column(Integer, nullable=True)
    market_regime_key = Column(String(40), nullable=True)
    market_regime_label = Column(String(100), nullable=True)
    market_regime_status = Column(String(30), nullable=True)
    market_regime_confirmed = Column(Boolean, nullable=True)
    market_regime_score = Column(Float, nullable=True)
    market_regime_kospi_score = Column(Float, nullable=True)
    market_regime_nasdaq_score = Column(Float, nullable=True)
    market_regime_score_change_3w = Column(Float, nullable=True)
    market_regime_new_bullish_reversal = Column(Boolean, nullable=True)
    market_regime_new_bearish_reversal = Column(Boolean, nullable=True)
    market_regime_policy_version = Column(String(40), nullable=True)
    base_c_min = Column(Float, nullable=True)
    shadow_regime_c_min = Column(Float, nullable=True)
    shadow_regime_size_multiplier = Column(Float, nullable=True)
    shadow_regime_policy_active = Column(Boolean, nullable=True)
    shadow_regime_policy_reason = Column(String(60), nullable=True)
    base_c_pass = Column(Boolean, nullable=True)
    shadow_regime_c_pass = Column(Boolean, nullable=True)
    base_entry_funnel_pass = Column(Boolean, nullable=True)
    shadow_regime_entry_funnel_pass = Column(Boolean, nullable=True)
    shadow_regime_notional = Column(Float, nullable=True)
    a_rank = Column(Integer, nullable=True)
    a_quant_buy_score = Column(Float, nullable=True)
    a_quant_sell_score = Column(Float, nullable=True)
    a_gpt_buy_score = Column(Float, nullable=True)
    a_final_score = Column(Float, nullable=True)
    b_rank_within_shadow_pool = Column(Integer, nullable=True)
    b_entry_score = Column(Float, nullable=True)
    b_future_up_score = Column(Float, nullable=True)
    b_future_down_score = Column(Float, nullable=True)
    b_entry_timing_score = Column(Float, nullable=True)
    b_trend_context_score = Column(Float, nullable=True)
    b_momentum_score = Column(Float, nullable=True)
    b_volume_score = Column(Float, nullable=True)
    b_volatility_fit_score = Column(Float, nullable=True)
    confidence_b = Column(Float, nullable=True)
    trend_state_b = Column(String(40), nullable=True)
    direction_b = Column(String(20), nullable=True)
    data_quality_b = Column(Float, nullable=True)
    c_rank_within_shadow_pool = Column(Integer, nullable=True)
    c_reversal_score = Column(Float, nullable=True)
    c_oversold_score = Column(Float, nullable=True)
    c_macd_reversal_score = Column(Float, nullable=True)
    c_price_stabilization_score = Column(Float, nullable=True)
    c_intraday_reversal_score = Column(Float, nullable=True)
    c_volume_confirmation_score = Column(Float, nullable=True)
    c_downtrend_continuation_risk = Column(Float, nullable=True)
    confidence_c = Column(Float, nullable=True)
    data_quality_c = Column(Float, nullable=True)
    reversal_state_c = Column(String(40), nullable=True)
    direction_c = Column(String(20), nullable=True)
    indicator_snapshot_json = Column(Text, nullable=True)
    intraday_snapshot_metadata_json = Column(Text, nullable=True)
    b_reason = Column(Text, nullable=True)
    b_notes_json = Column(Text, nullable=True)
    c_reason = Column(Text, nullable=True)
    c_notes_json = Column(Text, nullable=True)
    selected_by_a = Column(Boolean, nullable=False, default=False)
    selected_by_b_shadow = Column(Boolean, nullable=False, default=False)
    selected_by_c_shadow = Column(Boolean, nullable=False, default=False)
    gpt_selected_by_a = Column(Boolean, nullable=False, default=False)
    outcome_status = Column(String(30), nullable=False, default='pending', index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

class KisGptShadowObservation(Base):
    __tablename__ = 'kis_gpt_shadow_observations'

    observation_key = Column(String(180), primary_key=True)
    run_key = Column(String(64), nullable=False, index=True)
    profile_id = Column(Integer, nullable=False, index=True)
    owner_user_id = Column(Integer, nullable=True, index=True)
    symbol = Column(String(20), nullable=False)
    decision_at = Column(DateTime(timezone=True), nullable=False, index=True)
    status = Column(String(30), nullable=False)
    analysis_json = Column(Text, nullable=False)
    outcome_json = Column(Text, nullable=True)


class KisGptShadowRequest(Base):
    __tablename__ = 'kis_gpt_shadow_requests'

    request_key = Column(String(220), primary_key=True)
    observation_key = Column(String(180), nullable=False, index=True)
    profile_id = Column(Integer, nullable=False, index=True)
    month_kst = Column(String(7), nullable=False, index=True)
    reserved_usd = Column(Float, nullable=False, default=0.0)
    estimated_usd = Column(Float, nullable=True)
    usage_json = Column(Text, nullable=True)
    comparison_json = Column(Text, nullable=True)


class QuantABOutcome(Base):
    """Mutable, independently labelable outcome for one observation."""

    __tablename__ = 'quant_ab_outcomes'

    id = Column(Integer, primary_key=True, index=True)
    # A logical FK preserves compatibility with legacy SQLite migrations;
    # uniqueness supplies the labeler's idempotency guarantee.
    observation_id = Column(Integer, nullable=False, unique=True, index=True)
    cohort_key = Column(String(180), nullable=False, index=True)
    symbol = Column(String(20), nullable=False, index=True)
    observed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    entry_price = Column(Float, nullable=True)
    horizon_slot_1_at = Column(DateTime(timezone=True), nullable=True)
    horizon_slot_2_at = Column(DateTime(timezone=True), nullable=True)
    horizon_slot_3_at = Column(DateTime(timezone=True), nullable=True)
    slot_1_price = Column(Float, nullable=True)
    slot_2_price = Column(Float, nullable=True)
    slot_3_price = Column(Float, nullable=True)
    return_next_slot_pct = Column(Float, nullable=True)
    return_second_slot_pct = Column(Float, nullable=True)
    return_third_slot_pct = Column(Float, nullable=True)
    max_favorable_excursion_pct = Column(Float, nullable=True)
    max_adverse_excursion_pct = Column(Float, nullable=True)
    tp_pct = Column(Float, nullable=True)
    sl_pct = Column(Float, nullable=True)
    tp_hit = Column(Boolean, nullable=False, default=False)
    sl_hit = Column(Boolean, nullable=False, default=False)
    tp_hit_at = Column(DateTime(timezone=True), nullable=True)
    sl_hit_at = Column(DateTime(timezone=True), nullable=True)
    first_barrier_hit = Column(String(20), nullable=True)
    simulated_exit_reason = Column(String(60), nullable=True)
    simulated_exit_at = Column(DateTime(timezone=True), nullable=True)
    simulated_exit_price = Column(Float, nullable=True)
    simulated_return_pct = Column(Float, nullable=True)
    holding_minutes = Column(Float, nullable=True)
    holding_decision_slots = Column(Integer, nullable=True)
    outcome_status = Column(String(40), nullable=False, default='pending', index=True)
    data_quality = Column(Float, nullable=True, index=True)
    label_version = Column(String(40), nullable=False, default='pr120-v1')
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class AgentCommandLog(Base):
    __tablename__ = "agent_command_logs"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(String(120), nullable=True, index=True)
    user_message = Column(Text, nullable=False)
    parser_status = Column(String(40), nullable=False, index=True)
    command_type = Column(String(80), nullable=False, index=True)
    domain = Column(String(40), nullable=False, index=True)
    market = Column(String(10), nullable=True, index=True)
    provider = Column(String(20), nullable=True, index=True)
    symbol = Column(String(20), nullable=True, index=True)
    side = Column(String(10), nullable=True)
    risk_level = Column(String(40), nullable=False, index=True)
    requires_auth = Column(Boolean, nullable=False, default=False)
    needs_clarification = Column(Boolean, nullable=False, default=False)
    parsed_command_json = Column(Text, nullable=False)
    safety_json = Column(Text, nullable=False)
    model_name = Column(String(120), nullable=True)
    schema_version = Column(String(80), nullable=False, default="autoinvest_command_v1")
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class AgentChatConversation(Base):
    __tablename__ = "agent_chat_conversations"

    id = Column(Integer, primary_key=True, index=True)
    conversation_key = Column(String(80), nullable=False, unique=True, index=True)
    title = Column(String(160), nullable=True)
    status = Column(String(20), nullable=False, default="active", index=True)
    source = Column(String(40), nullable=False, default="unknown", index=True)
    metadata_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False, index=True)
    archived_at = Column(DateTime(timezone=True), nullable=True)
    last_message_at = Column(DateTime(timezone=True), nullable=True, index=True)


class AgentChatMessage(Base):
    __tablename__ = "agent_chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(Integer, nullable=False, index=True)
    conversation_key = Column(String(80), nullable=False, index=True)
    role = Column(String(20), nullable=False, index=True)
    message_type = Column(String(80), nullable=False, default="plain_text", index=True)
    status = Column(String(20), nullable=False, default="completed", index=True)
    text = Column(Text, nullable=False)
    command_log_id = Column(Integer, nullable=True, index=True)
    plan_id = Column(Integer, nullable=True, index=True)
    plan_run_id = Column(Integer, nullable=True, index=True)
    auth_approval_request_id = Column(Integer, nullable=True, index=True)
    prefill_source_plan_id = Column(Integer, nullable=True, index=True)
    model_name = Column(String(120), nullable=True)
    parser_status = Column(String(40), nullable=True, index=True)
    safety_json = Column(Text, nullable=True)
    metadata_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=True)


class AgentChatOrderAction(Base):
    __tablename__ = "agent_chat_order_actions"

    id = Column(Integer, primary_key=True, index=True)
    conversation_key = Column(String(80), nullable=False, index=True)
    user_message_id = Column(Integer, nullable=True, index=True)
    assistant_message_id = Column(Integer, nullable=True, index=True)
    action_type = Column(String(60), nullable=False, default="chat_confirmed_live_order", index=True)
    provider = Column(String(20), nullable=False, default="kis", index=True)
    market = Column(String(10), nullable=False, default="KR", index=True)
    symbol = Column(String(20), nullable=False, index=True)
    symbol_name = Column(String(160), nullable=True)
    side = Column(String(10), nullable=False, index=True)
    order_type = Column(String(20), nullable=False, default="market")
    quantity = Column(Float, nullable=True)
    notional_amount = Column(Float, nullable=True)
    currency = Column(String(10), nullable=False, default="KRW")
    estimated_price = Column(Float, nullable=True)
    estimated_notional = Column(Float, nullable=True)
    status = Column(String(40), nullable=False, default="pending_confirmation", index=True)
    scope_hash = Column(String(64), nullable=False, index=True)
    confirmation_phrase = Column(String(200), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    last_state_change_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_at = Column(DateTime(timezone=True), nullable=True)
    related_order_id = Column(Integer, nullable=True, index=True)
    broker_order_id = Column(String(100), nullable=True, index=True)
    validation_payload_json = Column(Text, nullable=True)
    risk_payload_json = Column(Text, nullable=True)
    request_payload_json = Column(Text, nullable=True)
    response_payload_json = Column(Text, nullable=True)
    last_sync_payload_json = Column(Text, nullable=True)
    safety_payload_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AgentChatStrategyAction(Base):
    __tablename__ = "agent_chat_strategy_actions"

    id = Column(Integer, primary_key=True, index=True)
    conversation_key = Column(String(80), nullable=False, index=True)
    user_message_id = Column(Integer, nullable=True, index=True)
    assistant_message_id = Column(Integer, nullable=True, index=True)
    action_type = Column(String(80), nullable=False, default="strategy_profile_apply", index=True)
    requested_profile = Column(String(40), nullable=False, index=True)
    current_profile = Column(String(40), nullable=True, index=True)
    status = Column(String(40), nullable=False, default="pending_confirmation", index=True)
    confirmation_token_hash = Column(String(64), nullable=True, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    result_payload = Column(Text, nullable=True)
    safety_flags = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AgentChatLiveOrderSettingsAudit(Base):
    __tablename__ = "agent_chat_live_order_settings_audits"

    id = Column(Integer, primary_key=True, index=True)
    changed_by = Column(String(80), nullable=False, default="operator_ui", index=True)
    source = Column(String(80), nullable=False, default="agent_chat_live_order_settings", index=True)
    preset = Column(String(80), nullable=True, index=True)
    confirm_operator_ack = Column(Boolean, nullable=False, default=False)
    before_snapshot_json = Column(Text, nullable=False)
    after_snapshot_json = Column(Text, nullable=False)
    request_payload_json = Column(Text, nullable=False)
    safety_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class OperationModeAudit(Base):
    __tablename__ = "operation_mode_audits"

    id = Column(Integer, primary_key=True, index=True)
    previous_mode = Column(String(20), nullable=False, index=True)
    requested_mode = Column(String(20), nullable=False, index=True)
    effective_mode = Column(String(20), nullable=False, index=True)
    status = Column(String(30), nullable=False, index=True)
    changed_by = Column(String(80), nullable=False, default="api", index=True)
    reason = Column(Text, nullable=True)
    acknowledged = Column(Boolean, nullable=False, default=False)
    provider = Column(String(20), nullable=True, index=True)
    market = Column(String(10), nullable=True, index=True)
    blocking_reasons_json = Column(Text, nullable=False, default="[]")
    warnings_json = Column(Text, nullable=False, default="[]")
    before_state_json = Column(Text, nullable=False)
    after_state_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class AgentPlan(Base):
    __tablename__ = "agent_plans"

    id = Column(Integer, primary_key=True, index=True)
    plan_key = Column(String(80), nullable=False, unique=True, index=True)
    conversation_id = Column(String(120), nullable=True, index=True)
    command_log_id = Column(Integer, nullable=True, index=True)
    schema_version = Column(String(80), nullable=False, default="agent_plan_v1")
    command_type = Column(String(80), nullable=False, index=True)
    domain = Column(String(40), nullable=False, index=True)
    intent = Column(String(120), nullable=False, default="unknown")
    market = Column(String(10), nullable=True, index=True)
    provider = Column(String(20), nullable=True, index=True)
    symbol = Column(String(20), nullable=True, index=True)
    side = Column(String(10), nullable=True)
    risk_level = Column(String(40), nullable=False, index=True)
    status = Column(String(40), nullable=False, index=True)
    plan_title = Column(Text, nullable=False)
    plan_summary = Column(Text, nullable=False)
    user_visible_summary = Column(Text, nullable=False)
    command_json = Column(Text, nullable=False)
    execution_policy_json = Column(Text, nullable=False)
    safety_json = Column(Text, nullable=False)
    scope_json = Column(Text, nullable=False)
    scope_hash = Column(String(64), nullable=False, index=True)
    requires_auth = Column(Boolean, nullable=False, default=False)
    requires_risk_approval = Column(Boolean, nullable=False, default=False)
    requires_confirm_live = Column(Boolean, nullable=False, default=False)
    requires_recent_validation = Column(Boolean, nullable=False, default=False)
    allow_live_order = Column(Boolean, nullable=False, default=False)
    allow_setting_change = Column(Boolean, nullable=False, default=False)
    allow_scheduler_change = Column(Boolean, nullable=False, default=False)
    approved_auth_request_id = Column(Integer, nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=True, index=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    cancellation_reason = Column(Text, nullable=True)


class AuthApprovalRequest(Base):
    __tablename__ = "auth_approval_requests"

    id = Column(Integer, primary_key=True, index=True)
    approval_key = Column(String(80), nullable=False, unique=True, index=True)
    plan_id = Column(Integer, nullable=False, index=True)
    command_log_id = Column(Integer, nullable=True, index=True)
    conversation_id = Column(String(120), nullable=True, index=True)
    status = Column(String(40), nullable=False, index=True)
    auth_type = Column(String(60), nullable=False, index=True)
    risk_level = Column(String(40), nullable=False, index=True)
    scope_hash = Column(String(64), nullable=False, index=True)
    scope_json = Column(Text, nullable=False)
    requested_action_summary = Column(Text, nullable=False)
    user_visible_warning = Column(Text, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    rejected_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    used_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    metadata_json = Column(Text, nullable=True)


class AuthApprovalToken(Base):
    __tablename__ = "auth_approval_tokens"

    id = Column(Integer, primary_key=True, index=True)
    approval_request_id = Column(Integer, nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    token_type = Column(String(40), nullable=False, index=True)
    status = Column(String(40), nullable=False, index=True)
    scope_hash = Column(String(64), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)


class AgentPlanRun(Base):
    __tablename__ = "agent_plan_runs"

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(Integer, nullable=False, index=True)
    plan_key = Column(String(80), nullable=False, index=True)
    command_log_id = Column(Integer, nullable=True, index=True)
    conversation_id = Column(String(120), nullable=True, index=True)
    command_type = Column(String(80), nullable=False, index=True)
    domain = Column(String(40), nullable=False, index=True)
    status = Column(String(40), nullable=False, index=True)
    result_type = Column(String(60), nullable=False, index=True)
    started_at = Column(DateTime(timezone=True), nullable=False, index=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    failed_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)
    request_json = Column(Text, nullable=False)
    response_json = Column(Text, nullable=False)
    safety_json = Column(Text, nullable=False)
    scope_hash = Column(String(64), nullable=False, index=True)
    execution_mode = Column(String(60), nullable=False, index=True)
    trigger_source = Column(String(60), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class AgentReviewQueueState(Base):
    __tablename__ = "agent_review_queue_state"

    id = Column(Integer, primary_key=True, index=True)
    queue_key = Column(String(120), nullable=False, unique=True, index=True)
    item_type = Column(String(60), nullable=False, index=True)
    source_id = Column(Integer, nullable=True, index=True)
    status = Column(String(20), nullable=False, default="open", index=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    reviewer_note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


class AgentScheduleJob(Base):
    __tablename__ = "agent_schedule_jobs"

    id = Column(Integer, primary_key=True, index=True)
    schedule_key = Column(String(80), nullable=False, unique=True, index=True)
    plan_id = Column(Integer, nullable=False, index=True)
    command_log_id = Column(Integer, nullable=True, index=True)
    conversation_id = Column(String(120), nullable=True, index=True)
    command_type = Column(String(80), nullable=False, index=True)
    domain = Column(String(40), nullable=False, index=True)
    status = Column(String(40), nullable=False, index=True)
    schedule_type = Column(String(40), nullable=False, index=True)
    run_at = Column(DateTime(timezone=True), nullable=True, index=True)
    timezone = Column(String(80), nullable=False, default="UTC")
    recurrence_rule = Column(Text, nullable=True)
    next_run_at = Column(DateTime(timezone=True), nullable=True, index=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    max_runs = Column(Integer, nullable=True)
    run_count = Column(Integer, nullable=False, default=0)
    scope_hash = Column(String(64), nullable=False, index=True)
    schedule_json = Column(Text, nullable=False)
    safety_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)

class MarketRegimeSnapshot(Base):
    """Daily, read-only long-term KOSPI/NASDAQ regime calculation."""

    __tablename__ = "market_regime_snapshots"
    __table_args__ = (
        UniqueConstraint("calculation_date", name="uq_market_regime_calculation_date"),
        Index("ix_market_regime_calculated_at", "calculated_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    calculation_date = Column(Date, nullable=False, index=True)
    calculated_at = Column(DateTime(timezone=True), nullable=False, index=True)
    calculation_timezone = Column(String(40), nullable=False, default="Asia/Seoul")

    kospi_week_ending = Column(Date, nullable=True)
    nasdaq_week_ending = Column(Date, nullable=True)
    state_week_ending = Column(Date, nullable=True)

    kospi_score = Column(Float, nullable=True)
    nasdaq_score = Column(Float, nullable=True)
    combined_score = Column(Float, nullable=True)
    score_change_3w = Column(Float, nullable=True)

    stage = Column(Integer, nullable=True)
    stage_key = Column(String(40), nullable=True)
    stage_label = Column(String(100), nullable=True)
    status = Column(String(30), nullable=False, default="insufficient_data")
    confirmed = Column(Boolean, nullable=False, default=False)
    new_bullish_reversal = Column(Boolean, nullable=False, default=False)
    new_bearish_reversal = Column(Boolean, nullable=False, default=False)
    bullish_confirmation_streak = Column(Integer, nullable=False, default=0)
    bearish_confirmation_streak = Column(Integer, nullable=False, default=0)

    kospi_close = Column(Float, nullable=True)
    kospi_ema20 = Column(Float, nullable=True)
    kospi_ema40 = Column(Float, nullable=True)
    kospi_ema20_4w_slope = Column(Float, nullable=True)
    kospi_macd_histogram = Column(Float, nullable=True)
    kospi_rsi14 = Column(Float, nullable=True)
    kospi_atr14 = Column(Float, nullable=True)
    kospi_drawdown_52w = Column(Float, nullable=True)

    nasdaq_close = Column(Float, nullable=True)
    nasdaq_ema20 = Column(Float, nullable=True)
    nasdaq_ema40 = Column(Float, nullable=True)
    nasdaq_ema20_4w_slope = Column(Float, nullable=True)
    nasdaq_macd_histogram = Column(Float, nullable=True)
    nasdaq_rsi14 = Column(Float, nullable=True)
    nasdaq_atr14 = Column(Float, nullable=True)

    bullish_conditions_json = Column(Text, nullable=False, default="{}")
    bearish_conditions_json = Column(Text, nullable=False, default="{}")
    data_source_json = Column(Text, nullable=False, default="{}")


class AccountTradingLimitAudit(Base):
    __tablename__ = 'account_trading_limit_audits'

    id = Column(Integer, primary_key=True)
    target_owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    broker_account_id = Column(String(120), nullable=False)
    previous_max_total_exposure_krw = Column(Float, nullable=True)
    new_max_total_exposure_krw = Column(Float, nullable=True)
    previous_max_position_notional_krw = Column(Float, nullable=True)
    new_max_position_notional_krw = Column(Float, nullable=True)
    changed_by_user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    changed_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class KisOrderSubmissionEvidence(Base):
    """Durable pre-dispatch proof, kept separate from analysis run history."""
    __tablename__ = 'kis_order_submission_evidence'

    id = Column(Integer, primary_key=True)
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    order_id = Column(Integer, ForeignKey('orders.id'), nullable=False, index=True)
    order_fingerprint = Column(String(64), nullable=False)
    kind = Column(String(40), nullable=False)
    source = Column(String(40), nullable=False)
    protocol = Column(String(60), nullable=False)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class KisLegacyOrderReconciliation(Base):
    """Explicit approval to close a legacy order after complete broker-side absence proof."""
    __tablename__ = 'kis_legacy_order_reconciliations'
    __table_args__ = (UniqueConstraint('order_id', name='uq_kis_legacy_reconciliation_order'),)

    id = Column(Integer, primary_key=True)
    order_id = Column(Integer, ForeignKey('orders.id'), nullable=False, index=True)
    owner_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    policy_user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    broker_account_id = Column(String(120), nullable=False)
    original_fingerprint = Column(String(64), nullable=False)
    terminal_fingerprint = Column(String(64), nullable=False)
    reservation_fingerprint = Column(String(64), nullable=False)
    evidence_digest = Column(String(64), nullable=False)
    approval_digest = Column(String(64), nullable=False)
    approved_by_user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    approval_reference = Column(String(160), nullable=False)
    before_state_json = Column(Text, nullable=False)
    after_state_json = Column(Text, nullable=False)
    evidence_summary_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AccountBuyExecutionClaim(Base):
    # A DB-unique account mutex, shared by both automation engines and workers.
    # Crash/uncertain POST claims persist until broker/order reconciliation.
    __tablename__ = 'account_buy_execution_claims'

    broker_account_id = Column(String(120), primary_key=True)
    token = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
