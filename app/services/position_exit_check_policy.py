"""Resolve exit-check cadence without scheduling or granting order authority."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.services.kis_dry_run_risk_service import position_exit_threshold_reasons


KST = ZoneInfo('Asia/Seoul')
EXIT_CHECK_INTERVAL_MINUTES = 30
REGULAR_MONITOR_POLICY = 'regular-completed-check-v1'
SCHEDULED_SLOT_POLICY = 'scheduled-positions-first-v1'
RETRY_CHECK_POLICY = 'guarded-exit-retry-v1'
OBSERVER_POLICY = 'user-exit-observer-v2'
OBSERVER_TRIGGER = 'user_independent_observer'
STANDARD_COVERAGE_TRIGGER = 'user_observer_standard_coverage'
STANDARD_COVERAGE_POLICY = 'user-exit-standard-coverage-v1'


def user_position_exit_policy(position, profile):
    """Use the regular-user production threshold normalization for both evaluations."""
    source = profile if isinstance(profile, dict) else {}
    settings = source.get('effective_settings')
    settings = settings if isinstance(settings, dict) else source.get('settings')
    settings = settings if isinstance(settings, dict) else {}
    exit_settings = settings.get('exit') if isinstance(settings.get('exit'), dict) else {}

    def threshold(key):
        try:
            return float(exit_settings.get(key)) or None
        except (TypeError, ValueError):
            return None

    stop = threshold('stop_loss_pct')
    take = threshold('take_profit_pct')
    reasons, diagnostics = position_exit_threshold_reasons({
        **position,
        'qty': position.get('qty') or position.get('quantity') or position.get('hldg_qty'),
        'avg_entry_price': position.get('avg_entry_price') or position.get('avg_price')
        or position.get('average_price') or position.get('pchs_avg_pric'),
    }, stop_loss_threshold=stop, take_profit_threshold=take)
    diagnostics.update(profile_stop_loss_pct=stop, profile_take_profit_pct=take,
                       threshold_source='active_automation_profile' if profile else 'legacy_defaults')
    return reasons, diagnostics


def regular_exit_check_due_at(
    entry_at: datetime, last_completed_at: datetime | None, session_open_at: datetime,
) -> datetime:
    """Return the due time for the supplied session. All anchors must be timezone-aware."""
    interval = timedelta(minutes=EXIT_CHECK_INTERVAL_MINUTES)
    session_date = session_open_at.astimezone(KST).date()
    if entry_at.astimezone(KST).date() < session_date:
        if (last_completed_at is not None and last_completed_at >= session_open_at
                and last_completed_at.astimezone(KST).date() == session_date):
            return last_completed_at + interval
        return session_open_at.astimezone(UTC)
    if last_completed_at is not None and last_completed_at > entry_at:
        return last_completed_at + interval
    return entry_at + interval


def regular_session_open(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(KST).date(), time(9), tzinfo=KST)


def observer_exit_due_at(anchor, last_completed_at, session_open):
    if anchor.trading_date < session_open.astimezone(KST).date():
        if last_completed_at and last_completed_at >= session_open:
            return last_completed_at + timedelta(minutes=EXIT_CHECK_INTERVAL_MINUTES)
        return session_open.astimezone(UTC)
    return regular_exit_check_due_at(anchor.timestamp, last_completed_at, session_open)
