"""Process-local bounded cache for verified, completed KRX intraday history."""
from collections import OrderedDict
from datetime import timedelta
import threading
import time

from app.services.kis_stop_loss_aware_feature_service import MINUTE, timestamp
from app.services.market_calendar_service import MarketCalendarService
from app.services.reversal_quant_v3_service import C_SCORE_VERSION, HISTORY_SESSIONS, historical_frames

MAX_CACHE_SESSIONS = 256
MAX_PREFETCH_CALLS = 16
MAX_PREFETCH_SECONDS = 40
MAX_PAGES_PER_SESSION = 4


def prior_sessions(day):
    calendar = MarketCalendarService()
    config = calendar.get_calendar("KR")
    holidays = {row["date"] for row in config["holidays"] if row["full_day"]}
    closes = {row["date"]: row["close"] for row in config["early_closes"]}
    windows = []
    for offset in range(1, 25):
        date = day - timedelta(days=offset)
        key = date.isoformat()
        if date.weekday() < 5 and key not in holidays:
            windows.append((timestamp(f"{key}T09:00"), timestamp(f"{key}T{closes.get(key, '15:30')}")))
        if len(windows) == HISTORY_SESSIONS:
            break
    return windows


class KisReversalHistoryCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._entries = OrderedDict()
        self._next_symbol = 0

    def _key(self, symbol, opened):
        return (C_SCORE_VERSION, symbol, opened.date())

    def get(self, symbol, day):
        windows = prior_sessions(day)
        with self._lock:
            verified = []
            for opened, _ in windows:
                entry = self._entries.get(self._key(symbol, opened))
                if not entry or entry["complete"] is None:
                    break
                verified.append(entry["complete"])
        return list(reversed(verified))

    def warm(self, market, symbols, day, *, closed):
        # One warm-up at a time per process. A denied market request never delays
        # service to production. Neither an expired token nor a failed page is retried here.
        if not symbols or not hasattr(market, "history_page") or not self._fetch_lock.acquire(blocking=False):
            return 0
        try:
            deadline = time.perf_counter() + MAX_PREFETCH_SECONDS
            spacing = max(2.0, 2 * market.settings.kis_read_only_min_interval_seconds)
            windows = prior_sessions(day)
            count = 0
            for page in range(MAX_PREFETCH_CALLS):
                if closed() or time.perf_counter() + .25 >= deadline:
                    break
                offset = (self._next_symbol + page) % len(symbols)
                symbol = symbols[offset]
                selected = self._next_page(symbol, windows)
                if selected is None:
                    continue
                opened, end, cursor = selected
                rows, hits = market.history_page(symbol, opened.date(), cursor, deadline)
                count += hits
                if hits:
                    self._add_page(symbol, opened, end, rows)
                # The shadow admission guard includes production activity and the
                # last shadow request. Defer to it even if a request was denied.
                if not closed():
                    time.sleep(max(0, min(spacing, deadline - time.perf_counter())))
            self._next_symbol = (self._next_symbol + 1) % len(symbols)
            return count
        finally:
            self._fetch_lock.release()

    def _next_page(self, symbol, windows):
        for opened, end in windows:
            key = self._key(symbol, opened)
            with self._lock:
                state = self._entries.get(key)
            if state and state["complete"] is not None:
                continue
            if state and state["pages"] >= MAX_PAGES_PER_SESSION:
                # Temporarily failed/gappy data remains unavailable. A later
                # prefetch can retry after the negative cache expires.
                if time.monotonic() - state["updated"] < 900:
                    return None
                with self._lock:
                    self._entries.pop(key, None)
                state = None
            cursor = state["cursor"] if state else end - MINUTE
            return opened, end, cursor
        return None

    def _add_page(self, symbol, opened, end, rows):
        key = self._key(symbol, opened)
        with self._lock:
            previous = self._entries.get(key, {"rows": [], "pages": 0, "cursor": end - MINUTE})
            collected = previous["rows"] + (rows or [])
            pages = previous["pages"] + 1
            complete = historical_frames(collected, opened, end)
            oldest = min((timestamp(row["timestamp"]) for row in rows or []), default=None)
            cursor = oldest - MINUTE if oldest and oldest <= previous["cursor"] else previous["cursor"]
            if not rows or cursor < opened or cursor >= previous["cursor"]:
                pages = MAX_PAGES_PER_SESSION
            self._entries[key] = {"rows": [] if complete else collected, "pages": pages,
                                  "complete": complete, "cursor": cursor, "updated": time.monotonic()}
            self._entries.move_to_end(key)
            while len(self._entries) > MAX_CACHE_SESSIONS:
                self._entries.popitem(last=False)
