"""Resolve research scheduling anchors without changing stored fill history."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
import re

from app.services.kis_persisted_fill_evidence import _object, persisted_kis_fill_evidence
from app.services.position_exit_check_policy import KST


@dataclass(frozen=True)
class EntryAnchor:
    trading_date: date
    timestamp: datetime | None
    source: str
    precision: str


def aware_timestamp(value):
    """Parse explicit offset-bearing clocks, never dates or guessed offsets."""
    if isinstance(value, str):
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
                            r'(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})', value):
            return None
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value.astimezone(UTC) if isinstance(value, datetime) and value.utcoffset() is not None else None


def _stored_timestamp(value):
    # Existing SQLAlchemy SQLite DateTime columns are stored as naive UTC.
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return aware_timestamp(value)


def _prior_trade_date(value, session_open, session_bounds):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    if day < session_open.astimezone(KST).date():
        bounds = session_bounds(day)
        if bounds and bounds[1] <= session_open:
            return day
    return None


def observer_entry_anchor(position, order, now, session_open, session_bounds):
    if order.internal_status not in {'FILLED', 'PARTIALLY_FILLED'}:
        return None
    try:
        request = json.loads(order.request_payload or '{}')
        sync = json.loads(order.last_sync_payload or '{}')
    except (TypeError, ValueError):
        return None
    if (not isinstance(request, dict) or request.get('paper') is True
            or any(request.get(key) not in (None, 'live') for key in ('credential_environment', 'environment'))
            or request.get('broker_account_id') not in (None, f'user:{order.owner_user_id}:kis:KR')):
        return None
    submitted = _stored_timestamp(order.submitted_at or order.created_at)
    if not submitted or submitted > now:
        return None

    sync = sync if isinstance(sync, dict) else {}
    fill = persisted_kis_fill_evidence(order, sync, 'live')
    if fill:
        if fill.get('time_precision') == 'second':
            stamp = aware_timestamp(fill.get('filled_at'))
            if stamp and submitted <= stamp <= now:
                return EntryAnchor(stamp.astimezone(KST).date(), stamp, 'kis_execution_evidence', 'second')
            return None
        if day := _prior_trade_date(fill.get('trade_date'), session_open, session_bounds):
            return EntryAnchor(day, None, 'kis_execution_trade_date', 'day')

    reconciled = _object(sync.get('automatic_reconciliation'))
    # This writer has already matched the exact broker order number, market,
    # owner credentials, side, date and terminal quantities. It intentionally
    # did not persist any broker execution clock.
    payload = _object(reconciled.get('broker_evidence'))
    date_key = submitted.astimezone(KST).date()
    clock = aware_timestamp(reconciled.get('synced_at'))
    explicitly_live = request.get('credential_environment') == 'live' or request.get('environment') == 'live'
    if (explicitly_live and clock and submitted <= clock <= now
            and reconciled.get('scope') == f'user:{order.owner_user_id}'
            and reconciled.get('local_order_id') == order.id and reconciled.get('reason') is None
            and reconciled.get('evidence_type') == 'complete_daily_execution_history'
            and reconciled.get('to_status') == 'FILLED' and order.internal_status == 'FILLED'
            and order.side == 'buy' and payload.get('sll_buy_dvsn_cd') == '02'
            and payload.get('pdno') == order.symbol and payload.get('ord_dt') == date_key.strftime('%Y%m%d')
            and _filled_quantity_agrees(order, reconciled, payload)):
        if day := _prior_trade_date(date_key.isoformat(), session_open, session_bounds):
            return EntryAnchor(day, None, 'kis_reconciled_execution_trade_date', 'day')

    linked = _object(reconciled.get('position_reconciliation'))
    recorded = _stored_timestamp(position.opened_at)
    if (explicitly_live and clock and submitted <= clock <= now and recorded and submitted <= recorded <= clock
            and reconciled.get('scope') == f'user:{order.owner_user_id}'
            and reconciled.get('local_order_id') == order.id and reconciled.get('reason') is None
            and reconciled.get('evidence_type') == 'complete_daily_execution_history'
            and linked.get('status') == 'linked' and linked.get('lifecycle_id') == position.id
            and position.entry_source == 'broker_position_snapshot'):
        if day := _prior_trade_date(recorded.astimezone(KST).date().isoformat(), session_open, session_bounds):
            return EntryAnchor(day, recorded, 'verified_prior_holding_observed_at', 'holding_observed')

    recorded = _stored_timestamp(order.filled_at or position.opened_at)
    if recorded and submitted <= recorded <= now:
        source = 'recorded_fill_time_fallback' if order.filled_at else 'lifecycle_time_fallback'
        return EntryAnchor(recorded.astimezone(KST).date(), recorded, source, 'recorded')
    return None


def _filled_quantity_agrees(order, reconciled, payload):
    try:
        qty = float(payload.get('ord_qty'))
        return (qty > 0 and qty.is_integer()
                and qty == float(order.requested_qty or order.qty) == float(order.filled_qty)
                == float(reconciled.get('filled_qty')) == float(payload.get('tot_ccld_qty'))
                and float(reconciled.get('remaining_qty')) == float(payload.get('rmn_qty')) == 0)
    except (TypeError, ValueError, OverflowError):
        return False
