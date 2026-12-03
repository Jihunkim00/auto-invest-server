"""Quote clocks used by shadow analysis. Production retains its legacy timestamp."""

import re
from datetime import datetime

from app.services.kis_stop_loss_aware_feature_service import KST, timestamp


QUOTE_MAX_AGE_SECONDS = 60


def shadow_quote(snapshot, schedule, cutoff):
    quote = snapshot.get("quote") or {}
    source = quote.get("quote_timestamp_source", "unverified" if quote else "unavailable")
    request = timestamp(quote.get("quote_request_started_at") or snapshot.get("quote_request_started_at"))
    received = timestamp(quote.get("quote_received_at") or snapshot.get("quote_received_at"))
    event = timestamp(quote.get("quote_event_at")) if quote.get("quote_timestamp_verified") is True else None
    broker_time = str(quote.get("quote_broker_time") or "")
    broker_day = str(quote.get("quote_broker_session_date") or "")
    if source == "broker_trade_time" and re.fullmatch(r"[0-9]{8}", broker_day) and re.fullmatch(r"[0-9]{1,6}", broker_time):
        try:
            event = datetime.strptime(broker_day + broker_time.zfill(6), "%Y%m%d%H%M%S").replace(tzinfo=KST)
        except ValueError:
            pass
    opened, closed = timestamp(schedule.get("session_open")), timestamp(schedule.get("session_close"))
    age = (cutoff - event).total_seconds() if event else None
    future_by = max(0.0, -age) if event else None
    event_after_receipt = max(0.0, (event - received).total_seconds()) if event and received else None
    invalid_clock = bool(received and (received > cutoff or (request and request > received)))
    invalid_event = bool(event and (future_by > 0 or event_after_receipt or age > QUOTE_MAX_AGE_SECONDS
                                   or not opened or not closed or not opened <= event < closed))
    verified = bool(event and received and opened and closed and opened <= event < closed
                    and event <= received and not invalid_clock)
    return {
        "quote_request_started_at": request.isoformat() if request else None,
        "quote_received_at": received.isoformat() if received else None,
        "quote_event_at": event.isoformat() if event else None,
        "quote_timestamp_source": source,
        "quote_timestamp_verified": verified,
        "quote_broker_time": broker_time or None,
        "quote_age_seconds": age,
        "quote_future_delta_seconds": future_by,
        "quote_event_after_receipt_seconds": event_after_receipt,
        "quote_timestamp_failure": "stale_or_future_quote" if invalid_event or invalid_clock else None,
    }
