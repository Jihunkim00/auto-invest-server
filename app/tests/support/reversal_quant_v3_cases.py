from datetime import datetime, timedelta
from math import sin

from app.services.kis_reversal_history_cache import prior_sessions
from app.services.kis_stop_loss_aware_feature_service import KST, MINUTE
from app.services.reversal_quant_v3_service import ReversalQuantV3Service, inspect_historical_session

OPEN = datetime(2026, 12, 2, 9, tzinfo=KST)
CLOSE = OPEN.replace(hour=15, minute=30)
CONFIRMED = [
    100, 99.9, 99.8, 99.6, 99.8, 100, 99.9, 99.7, 99.5, 99.7, 99.9, 100.05,
    99.85, 99.65, 99.8, 100, 100.08, 99.9, 99.98, 100.13, 100.25, 100.3, 100.4, 100.45,
]


def minute_rows(opened, five_closes, *, wick=.14, selling_volume=1):
    rows = []
    previous = five_closes[0]
    for index, close in enumerate(five_closes):
        base = previous
        for minute in range(5):
            value = base + (close - base) * (minute + 1) / 5
            rows.append({
                "timestamp": (opened + (index * 5 + minute) * MINUTE).isoformat(),
                "open": previous, "close": value,
                "high": max(previous, value) + wick, "low": min(previous, value) - wick,
                "volume": (100 + index) * (selling_volume if value < previous else 1),
            })
            previous = value
    return rows


def scoring_inputs(closes=CONFIRMED, *, selling_volume=1):
    daily = [(OPEN - timedelta(days=i), 99.4 + .15 * sin(i / 2)) for i in range(45, 0, -1)]
    history = []
    for session in reversed(prior_sessions(OPEN.date())):
        day_close = next(value for day, value in daily if day.date() == session.regular_open.date())
        raw = []
        for start, end in session.continuous_segments:
            groups = (end - start) // (5 * MINUTE)
            raw.extend(minute_rows(start, [day_close + .09 * sin(i / 4) for i in range(groups)]))
        history.append(inspect_historical_session(raw, session, OPEN)[0])
    decision = OPEN + len(closes) * 5 * MINUTE
    return dict(
        raw_minute=minute_rows(OPEN, closes, selling_volume=selling_volume),
        daily=[{"timestamp": day.isoformat(), "close": value} for day, value in daily],
        history=history, decision=decision, entry=closes[-1], quote_at=decision,
        schedule={"regular_session": True, "session_open": OPEN.isoformat(), "session_close": CLOSE.isoformat(),
                  "stop_loss_enabled": True, "take_profit_enabled": True,
                  "effective_stop_loss_pct": .013, "effective_take_profit_pct": .03},
    )


def score(closes=CONFIRMED, **kwargs):
    return ReversalQuantV3Service().score(**{**scoring_inputs(closes), **kwargs})
