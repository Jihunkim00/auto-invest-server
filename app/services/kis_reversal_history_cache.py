"""Bounded public KRX minute-history cache, independent of the order database."""
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time

from sqlalchemy.engine import make_url

from app.services.kis_stop_loss_aware_feature_service import KST, MINUTE, timestamp
from app.services.market_calendar_service import MarketCalendarService
from app.services.reversal_quant_v3_service import HISTORY_SESSIONS, MIN_HISTORY, TARGET_HISTORY, historical_frames

logger = logging.getLogger(__name__)
MAX_CACHE_SESSIONS = 256
MAX_PREFETCH_CALLS = 16
MAX_PREFETCH_SECONDS = 40
MAX_PAGES_PER_SESSION = 4
RETENTION_DAYS = 21
SOURCE = "kis-krx:FHKST03010230:unadjusted:minute-open:v1"
SCHEMA_VERSION = 1
APPLICATION_ID = 0x4B495348
MAX_DISK_PAGES = 8192  # 32 MiB with 4 KiB pages, plus the short rollback journal.


def history_cache_path(settings):
    database = make_url(settings.database_url)
    configured = settings.kis_gpt_shadow_history_path
    try:
        if database.get_backend_name() == "sqlite" and database.database not in (None, "", ":memory:"):
            order_db = Path(database.database).resolve()
            cache = Path(configured).resolve() if configured else order_db.with_suffix(".kis-shadow-history.sqlite3")
            if cache == order_db or (cache.exists() and order_db.exists() and cache.samefile(order_db)):
                logger.warning("C V3 history cache must use a separate database")
                return None
            return cache
        return Path(configured or "data/kis-shadow-history.sqlite3").resolve()
    except OSError as exc:
        logger.warning("C V3 history cache path unavailable type=%s", type(exc).__name__)
        return None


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
    def __init__(self, path=None, *, daily_budget=160, clock=None):
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._entries = OrderedDict()
        self._next_symbol = 0
        self.path = Path(path) if path else None
        self.daily_budget = max(0, daily_budget)
        self.clock = clock or (lambda: datetime.now(KST))
        self._spent = {}

    @staticmethod
    def _key(symbol, opened, end):
        return (SOURCE, symbol, opened.date().isoformat(), opened.isoformat(), end.isoformat())

    @contextmanager
    def _connect(self, *, write=False):
        if not write and not self.path.is_file():
            yield None
            return
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=.05)) as db:
            if write:
                db.execute("begin immediate")
            version = db.execute("pragma user_version").fetchone()[0]
            application = db.execute("pragma application_id").fetchone()[0]
            if not (version or application) and write and not db.execute("select name from sqlite_master where type='table'").fetchone():
                db.execute("pragma page_size=4096")
                db.execute("pragma max_page_count=" + str(MAX_DISK_PAGES))
                for table in ("verified_session", "page_progress"):
                    db.execute(f"""create table {table} (
                        source text, symbol text, trade_date text, opened text, closed text,
                        updated real not null, state text not null,
                        primary key (source, symbol, trade_date, opened, closed)
                    )""")
                db.execute("create table request_budget (trade_date text primary key, used integer not null)")
                db.execute(f"pragma user_version={SCHEMA_VERSION}")
                db.execute(f"pragma application_id={APPLICATION_ID}")
                version, application = SCHEMA_VERSION, APPLICATION_ID
            if (version, application) != (SCHEMA_VERSION, APPLICATION_ID):
                raise sqlite3.DatabaseError("unsupported history schema")
            if write:
                db.execute("pragma max_page_count=" + str(MAX_DISK_PAGES))
            with db:
                yield db

    def _states(self, symbol, windows, *, complete_only=False):
        if not self.path:
            with self._lock:
                return {key: self._entries[key] for opened, end in windows
                        if (key := self._key(symbol, opened, end)) in self._entries}
        try:
            with self._connect() as db:
                if db is None:
                    return {}
                tables = ("verified_session",) if complete_only else ("page_progress", "verified_session")
                states = {}
                for table in tables:
                    for *key, updated, raw in db.execute(
                        f"select source,symbol,trade_date,opened,closed,updated,state from {table} where source=? and symbol=?",
                        (SOURCE, symbol),
                    ):
                        state = json.loads(raw)
                        if state["complete"] is not None:
                            state["complete"] = {int(k) if k.isdecimal() else k: v for k, v in state["complete"].items()}
                        state.update(updated=updated, cursor=timestamp(state["cursor"]))
                        states[tuple(key)] = state
                return states
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            logger.info("C V3 history cache read unavailable type=%s", type(exc).__name__)
            return None

    def get(self, symbol, as_of):
        cutoff = as_of if isinstance(as_of, datetime) else None
        day = cutoff.date() if cutoff else as_of
        windows = prior_sessions(day)
        states = self._states(symbol, windows, complete_only=True)
        if states is None:
            return None
        verified = []
        for opened, end in windows:
            entry = states.get(self._key(symbol, opened, end))
            if not entry or entry["complete"] is None or (cutoff and entry["updated"] > cutoff.timestamp()):
                break
            verified.append(entry["complete"])
        return list(reversed(verified))

    def _budget(self, day, amount):
        key = day.isoformat()
        if not self.path:
            self._spent = {key: self._spent.get(key, 0)}
            if amount > 0 and self._spent[key] >= self.daily_budget:
                return False
            self._spent[key] = max(0, self._spent[key] + amount)
            return True
        try:
            with self._connect(write=True) as db:
                db.execute("delete from request_budget where trade_date < ?", ((day - timedelta(days=7)).isoformat(),))
                db.execute("insert or ignore into request_budget values (?,0)", (key,))
                if amount > 0:
                    return bool(db.execute("update request_budget set used=used+1 where trade_date=? and used<?",
                                           (key, self.daily_budget)).rowcount)
                db.execute("update request_budget set used=max(0,used-1) where trade_date=?", (key,))
                return True
        except (OSError, sqlite3.Error) as exc:
            logger.info("C V3 history request budget unavailable type=%s", type(exc).__name__)
            return False

    def warm(self, market, symbols, day, *, closed):
        # One warm-up at a time per process. A denied market request never delays
        # service to production. Neither an expired token nor a failed page is retried here.
        symbols = tuple(dict.fromkeys(symbols))
        if not self.daily_budget or not symbols or not hasattr(market, "history_page") or not self._fetch_lock.acquire(blocking=False):
            return 0
        try:
            deadline = time.perf_counter() + MAX_PREFETCH_SECONDS
            spacing = max(2.0, 2 * market.settings.kis_read_only_min_interval_seconds)
            windows = prior_sessions(day)
            count = 0
            states = {symbol: self._states(symbol, windows) for symbol in symbols}
            for page in range(MAX_PREFETCH_CALLS):
                if closed() or time.perf_counter() + .25 >= deadline:
                    break
                offset = (self._next_symbol + page) % len(symbols)
                candidates = []
                for symbol in symbols[offset:] + symbols[:offset]:
                    if states[symbol] is not None:
                        bars, selected = self._next_page(symbol, windows, states[symbol])
                        if selected and bars < TARGET_HISTORY:
                            candidates.append((bars >= MIN_HISTORY, symbol, selected))
                if not candidates:
                    break
                _, symbol, (opened, end, cursor) = min(candidates, key=lambda candidate: candidate[0])
                request_day = self.clock().date()
                if not self._budget(request_day, 1):
                    break
                rows, hits = market.history_page(symbol, opened.date(), cursor, deadline)
                count += hits
                if hits:
                    self._add_page(symbol, opened, end, rows, states[symbol])
                else:
                    self._budget(request_day, -1)
                # The shadow admission guard includes production activity and the
                # last shadow request. Defer to it even if a request was denied.
                if not closed():
                    time.sleep(max(0, min(spacing, deadline - time.perf_counter())))
            self._next_symbol = (self._next_symbol + 1) % len(symbols)
            return count
        finally:
            self._fetch_lock.release()

    def _next_page(self, symbol, windows, states):
        bars = 0
        for opened, end in windows:
            key = self._key(symbol, opened, end)
            state = states.get(key)
            if state and state["complete"] is not None:
                bars += len(state["complete"][30])
                continue
            if state and state["pages"] >= MAX_PAGES_PER_SESSION:
                # Temporarily failed/gappy data remains unavailable. A later
                # prefetch can retry after the negative cache expires.
                if self.clock().timestamp() - state["updated"] < 900:
                    return bars, None
                states.pop(key, None)
                state = None
            cursor = state["cursor"] if state else end - MINUTE
            return bars, (opened, end, cursor)
        return bars, None

    def _add_page(self, symbol, opened, end, rows, states):
        key = self._key(symbol, opened, end)
        previous = states.get(key, {"rows": [], "pages": 0, "cursor": end - MINUTE})
        collected = previous["rows"] + (rows or [])
        pages = previous["pages"] + 1
        complete = historical_frames(collected, opened, end)
        oldest = min((timestamp(row["timestamp"]) for row in rows or []), default=None)
        cursor = oldest - MINUTE if oldest and oldest <= previous["cursor"] else previous["cursor"]
        if not rows or cursor < opened or cursor >= previous["cursor"]:
            pages = MAX_PAGES_PER_SESSION
        state = {"rows": [] if complete else collected, "pages": pages, "complete": complete,
                 "cursor": cursor, "updated": self.clock().timestamp()}
        states[key] = state
        if self.path:
            self._save(key, state)
            return
        with self._lock:
            self._entries[key] = state
            self._entries.move_to_end(key)
            while len(self._entries) > MAX_CACHE_SESSIONS:
                self._entries.popitem(last=False)

    def _save(self, key, state):
        try:
            with self._connect(write=True) as db:
                cutoff = (self.clock().date() - timedelta(days=RETENTION_DAYS)).isoformat()
                for table in ("page_progress", "verified_session"):
                    db.execute(f"delete from {table} where trade_date < ?", (cutoff,))
                table = "verified_session" if state["complete"] else "page_progress"
                if state["complete"]:
                    db.execute("delete from page_progress where (source,symbol,trade_date,opened,closed)=(?,?,?,?,?)", key)
                wire = json.dumps({**state, "cursor": state["cursor"].isoformat()}, separators=(",", ":"))
                db.execute(f"insert or replace into {table} values (?,?,?,?,?,?,?)", (*key, state["updated"], wire))
                # Include both complete and partial states in the 256-session cap.
                for table, rowid in db.execute("""
                    select kind, rid from (
                        select 'page_progress' as kind,rowid as rid,updated from page_progress
                        union all select 'verified_session',rowid,updated from verified_session
                    ) order by updated desc limit -1 offset ?
                    """, (MAX_CACHE_SESSIONS,)).fetchall():
                    db.execute(f"delete from {table} where rowid=?", (rowid,))
        except (OSError, sqlite3.Error) as exc:
            logger.info("C V3 history cache write unavailable type=%s", type(exc).__name__)
