"""Resolve exit-check cadence without scheduling or granting order authority."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


KST = ZoneInfo('Asia/Seoul')
EXIT_CHECK_INTERVAL_MINUTES = 30
REGULAR_MONITOR_POLICY = 'regular-completed-check-v1'
SCHEDULED_SLOT_POLICY = 'scheduled-positions-first-v1'
RETRY_CHECK_POLICY = 'guarded-exit-retry-v1'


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
