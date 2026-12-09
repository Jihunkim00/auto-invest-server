"""Exchange-confirmed fill projection from persisted KIS order evidence."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from zoneinfo import ZoneInfo


KST = ZoneInfo('Asia/Seoul')


def _object(raw):
    try:
        value = json.loads(raw or '{}') if isinstance(raw, str) else raw
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and result > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _utc(value):
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def persisted_kis_fill_evidence(order, sync, environment):
    evidence = _object(sync.get('matched_order'))
    inquiry = _object(sync.get('inquiry'))
    if inquiry.get('provider') != 'kis' or inquiry.get('environment') != environment:
        return None
    if order.owner_user_id is not None and (
        inquiry.get('owner_user_id') != order.owner_user_id
        or inquiry.get('broker_account_id') != f'user:{order.owner_user_id}:kis:KR'
        or inquiry.get('complete') is not True
    ):
        return None
    if order.owner_user_id is None and inquiry.get('owner_user_id') is not None:
        return None
    evidence = {str(key).lower(): value for key, value in evidence.items()}
    number = str(order.kis_odno or order.broker_order_id or '').lstrip('0')
    if (not number or str(evidence.get('odno') or '').lstrip('0') != number
        or evidence.get('pdno') != order.symbol
        or evidence.get('sll_buy_dvsn_cd') != ('02' if order.side == 'buy' else '01')):
        return None
    submitted = _utc(order.submitted_at or order.created_at)
    if not submitted or evidence.get('ord_dt') != submitted.astimezone(KST).strftime('%Y%m%d'):
        return None
    quantity = _number(evidence.get('tot_ccld_qty'))
    requested = _number(evidence.get('ord_qty'))
    if (quantity is None or requested is None or quantity > requested
        or not quantity.is_integer() or not requested.is_integer()
        or requested != _number(order.requested_qty or order.qty)):
        return None
    # KIS domestic daily executions are same-day trades. ord_tmd is ORDER
    # time, never execution time. Preserve date-only precision when necessary.
    day = str(evidence.get('ccld_dt') or evidence.get('ord_dt') or '')
    try:
        trade_day = datetime.strptime(day, '%Y%m%d').replace(tzinfo=KST)
        if trade_day.strftime('%Y%m%d') != day:
            return None
        if day != submitted.astimezone(KST).strftime('%Y%m%d'):
            return None
        clock = evidence.get('ccld_tmd')
        filled_at = None
        if clock:
            text = day + str(clock)
            filled_at = datetime.strptime(text, '%Y%m%d%H%M%S').replace(tzinfo=KST)
            if filled_at.strftime('%Y%m%d%H%M%S') != text:
                return None
            if filled_at < submitted:
                return None
    except (ValueError, TypeError):
        return None
    price = _number(evidence.get('avg_prvs') or evidence.get('avg_ccld_prc'))
    amount = _number(evidence.get('tot_ccld_amt'))
    if amount is None and price is not None:
        amount = _number(quantity * price)
    return {
        '_key': (day, number), '_sort': filled_at or trade_day,
        'symbol': order.symbol, 'name': str(evidence.get('prdt_name') or ''),
        'side': order.side, 'quantity': quantity, 'average_price': price,
        'amount': amount, 'currency': 'KRW', 'partial': quantity < requested,
        'trade_date': trade_day.date().isoformat(),
        'filled_at': filled_at.isoformat() if filled_at else None,
        'time_precision': 'second' if filled_at else 'day',
    }
