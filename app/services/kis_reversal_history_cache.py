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
from app.services.reversal_quant_v3_service import (
    HISTORY_SEMANTICS, HISTORY_SESSIONS, MIN_HISTORY, TARGET_HISTORY, inspect_historical_session,
)

logger = logging.getLogger(__name__)
MAX_CACHE_SESSIONS = 256
MAX_PREFETCH_CALLS = 16
MAX_PREFETCH_SECONDS = 40
MAX_PAGES_PER_SESSION = 4
RETENTION_DAYS = 21
SOURCE = "kis-krx:FHKST03010230:unadjusted:minute-open:v1"
SCHEMA_VERSION = 2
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
    return MarketCalendarService().krx_history_sessions_before(day, HISTORY_SESSIONS)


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
    def _key(symbol, session):
        opened, closed = session.regular_open, session.official_close
        return (SOURCE, symbol, opened.date().isoformat(), opened.isoformat(), closed.isoformat())

    @staticmethod
    def _phases(session):
        return {
            "regular_open": session.regular_open.isoformat(), "official_close": session.official_close.isoformat(),
            "continuous": [[start.isoformat(), end.isoformat()] for start, end in session.continuous_segments],
            "closing_auction": [session.auction_start.isoformat(), session.auction_end.isoformat()],
        }

    @classmethod
    def _matches(cls, state, session):
        return state.get("semantics") == HISTORY_SEMANTICS and state.get("phases") == cls._phases(session)

    @contextmanager
    def _connect(self, *, write=False):
        if not write and not self.path.is_file():
            yield None
            return
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=.05)) as db:
            db.execute("begin immediate" if write else "begin")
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
                db.execute("create table request_budget (trade_date text primary key, used integer not null, updated real)")
                db.execute(f"pragma user_version={SCHEMA_VERSION}")
                db.execute(f"pragma application_id={APPLICATION_ID}")
                version, application = SCHEMA_VERSION, APPLICATION_ID
            if application != APPLICATION_ID or version not in {1, SCHEMA_VERSION}:
                raise sqlite3.DatabaseError("unsupported history schema")
            if write and version == 1:
                db.execute("alter table request_budget add column updated real")
                db.execute("update request_budget set updated=?", (self.clock().timestamp(),))
                db.execute(f"pragma user_version={SCHEMA_VERSION}")
            if write:
                db.execute("pragma max_page_count=" + str(MAX_DISK_PAGES))
            with db:
                yield db

    def _states(self, symbol, windows):
        dates = {window.regular_open.date().isoformat() for window in windows}
        if not self.path:
            with self._lock:
                return {key: state for key, state in self._entries.items() if key[1] == symbol and key[2] in dates}
        try:
            with self._connect() as db:
                if db is None:
                    return {}
                states = {}
                for table in ("verified_session", "page_progress"):
                    for *key, updated, raw in db.execute(
                        f"select source,symbol,trade_date,opened,closed,updated,state from {table} where source=? and symbol=?",
                        (SOURCE, symbol),
                    ):
                        if key[2] not in dates:
                            continue
                        state = json.loads(raw)
                        if state["complete"] is not None:
                            state["complete"] = {int(k) if k.isdecimal() else k: v for k, v in state["complete"].items()}
                        state.update(updated=updated, cursor=timestamp(state["cursor"]))
                        states[tuple(key)] = state
                return states
        except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
            logger.info("C V3 history cache read unavailable type=%s", type(exc).__name__)
            return None

    def read(self, symbol, as_of):
        cutoff = as_of.astimezone(KST) if isinstance(as_of, datetime) else None
        day = cutoff.date() if cutoff else as_of
        windows = prior_sessions(day)
        states = self._states(symbol, windows)
        if states is None:
            return None, None
        verified, coverage, failures = [], [], []
        contiguous = True
        for session in windows:
            key = self._key(symbol, session)
            entry = states.get(key)
            if not entry or not self._matches(entry, session) or (cutoff and entry["updated"] > cutoff.timestamp()):
                contiguous = False
                continue
            complete = entry["complete"]
            if complete is None or (cutoff and entry["verified_at"] > cutoff.timestamp()):
                contiguous = False
            if contiguous:
                verified.append(complete)
            if entry.get("last_failure"):
                failures.append(entry["last_failure"])
            coverage.append({"date": key[2], **entry["coverage"], "pages": entry["pages"],
                             "next_cursor": entry["cursor"].isoformat() if entry["cursor"] else None,
                             "status": entry["outcome"], "completed_30m": len(complete[30]) if complete else 0})
        return list(reversed(verified)), {
            "sessions": coverage, "verified_sessions": sum(item["status"] == "verified" for item in coverage),
            "last_prefetch_failure": max(failures, key=lambda item: item["at"], default=None),
            "daily_request_budget": self._budget_status(day, cutoff),
        }

    def get(self, symbol, as_of):
        return self.read(symbol, as_of)[0]

    def _budget_status(self, day, cutoff):
        try:
            if not self.path:
                row = self._spent.get(day.isoformat())
            else:
                with self._connect() as db:
                    row = (db.execute("select used,updated from request_budget where trade_date=?",
                                      (day.isoformat(),)).fetchone()
                           if db and db.execute("pragma user_version").fetchone()[0] == SCHEMA_VERSION else None)
            if row and (row[1] is None or (cutoff and row[1] > cutoff.timestamp())):
                return None
            return {"date": day.isoformat(), "used": row[0] if row else None, "limit": self.daily_budget}
        except (OSError, sqlite3.Error):
            return None

    def _budget(self, day, amount):
        key = day.isoformat()
        updated = self.clock().timestamp()
        if not self.path:
            with self._lock:
                used, _ = self._spent.get(key, (0, None))
                if amount > 0 and used >= self.daily_budget:
                    return False
                self._spent = {key: (max(0, used + amount), updated)}
            return True
        try:
            with self._connect(write=True) as db:
                db.execute("delete from request_budget where trade_date < ?", ((day - timedelta(days=7)).isoformat(),))
                db.execute("insert or ignore into request_budget values (?,0,?)", (key, updated))
                if amount > 0:
                    return bool(db.execute("update request_budget set used=used+1,updated=? where trade_date=? and used<?",
                                           (updated, key, self.daily_budget)).rowcount)
                db.execute("update request_budget set used=max(0,used-1),updated=? where trade_date=?", (updated, key))
                return True
        except (OSError, sqlite3.Error) as exc:
            logger.info("C V3 history request budget unavailable type=%s", type(exc).__name__)
            return False

    def warm(self, market, symbols, day, *, closed, priority=()):
        # Revalidation can run with the network budget disabled.
        symbols = tuple(dict.fromkeys((*priority, *symbols)))
        if not self._fetch_lock.acquire(blocking=False):
            return 0
        try:
            deadline = time.perf_counter() + MAX_PREFETCH_SECONDS
            windows = prior_sessions(day)
            pending = self._legacy_partial_symbols(windows) if not closed() else ()
            states = self._revalidate(tuple(dict.fromkeys((*symbols, *pending))), windows, deadline, closed)
            if not symbols or not self.daily_budget or not hasattr(market, "history_page"):
                return 0
            spacing = max(2.0, 2 * market.settings.kis_read_only_min_interval_seconds)
            count = 0
            preferred = set(priority)
            for page in range(MAX_PREFETCH_CALLS):
                if closed() or time.perf_counter() + .25 >= deadline:
                    break
                offset = (self._next_symbol + page) % len(symbols)
                candidates = []
                for symbol in symbols[offset:] + symbols[:offset]:
                    if (symbol_states := states.get(symbol)) is not None:
                        bars, selected = self._next_page(symbol, windows, symbol_states)
                        if selected and bars < TARGET_HISTORY:
                            candidates.append(((bars >= MIN_HISTORY, symbol not in preferred), symbol, selected))
                if not candidates:
                    break
                _, symbol, (session, cursor, repair) = min(candidates, key=lambda candidate: candidate[0])
                request_day = self.clock().date()
                if not self._budget(request_day, 1):
                    logger.info("C V3 history request budget unavailable or exhausted date=%s", request_day)
                    break
                trade_date = session.regular_open.date()
                rows, hits = market.history_page(symbol, trade_date, cursor, deadline)
                count += hits
                if hits:
                    if not self._add_page(symbol, session, rows, cursor, repair, states[symbol]):
                        break
                else:
                    self._budget(request_day, -1)
                    logger.debug("C V3 history admission deferred symbol=%s date=%s cursor=%s",
                                 symbol, trade_date, cursor)
                # The shadow admission guard includes production activity and the
                # last shadow request. Defer to it even if a request was denied.
                if not closed():
                    time.sleep(max(0, min(spacing, deadline - time.perf_counter())))
            self._next_symbol = (self._next_symbol + 1) % len(symbols)
            return count
        finally:
            self._fetch_lock.release()

    def _legacy_partial_symbols(self, windows):
        if not self.path or not windows:
            return ()
        first = windows[-1].regular_open.date().isoformat()
        last = windows[0].regular_open.date().isoformat()
        try:
            with self._connect() as db:
                if db is not None:
                    return tuple(symbol for symbol, in db.execute("""
                        select distinct symbol from page_progress where source=? and trade_date between ? and ?
                        and case when json_valid(state) then json_extract(state, '$.semantics') is not ? else 0 end
                        order by symbol
                        """, (SOURCE, first, last, HISTORY_SEMANTICS)))
        except (OSError, sqlite3.Error) as exc:
            logger.info("C V3 history revalidation scan unavailable type=%s", type(exc).__name__)
        return ()

    def _revalidate(self, symbols, windows, deadline, closed):
        states = {}
        for symbol in symbols:
            if closed() or time.perf_counter() >= deadline:
                break
            states[symbol] = symbol_states = self._states(symbol, windows)
            if symbol_states is None:
                continue
            for session in windows:
                if closed() or time.perf_counter() >= deadline:
                    return states
                key = self._key(symbol, session)
                entry = symbol_states.get(key)
                previous_key = key
                if entry is None:
                    # Older cache keys sometimes used a normal opening time
                    # on exceptional dates. Reuse the original rows and cursor.
                    matches = [old for old in symbol_states if old[:3] == key[:3]]
                    if len(matches) == 1:
                        previous_key = matches[0]
                        entry = symbol_states[previous_key]
                if not entry or self._matches(entry, session) or not entry.get("rows"):
                    continue
                acquired = entry.get("acquired_at", entry["updated"])
                state = self._evaluate(session, entry["rows"], acquired, entry["pages"], entry["cursor"],
                                       repaired=entry.get("repaired", False), previous_failure=entry.get("last_failure"))
                if not self._store(key, state, symbol_states, old_key=previous_key):
                    # Never request fresh pages before the saved rows have
                    # successfully gone through revalidation.
                    states[symbol] = None
                    break
                logger.info("C V3 history revalidated symbol=%s date=%s pages=%d outcome=%s completed_30m=%d",
                            symbol, key[2], state["pages"], state["outcome"],
                            len(state["complete"][30]) if state["complete"] else 0)
        return states

    def _next_page(self, symbol, windows, states):
        bars = 0
        for session in windows:
            state = states.get(self._key(symbol, session))
            if not state or not self._matches(state, session):
                return bars, (session, session.official_close, False)
            if state["complete"] is not None:
                bars += len(state["complete"][30])
                continue
            if state["outcome"] == "gap_repair_available":
                # One targeted attempt when ordinary pagination reached the
                # opening and left an isolated gap. The saved cursor is kept.
                return bars, (session, timestamp(state["coverage"]["missing_intervals"][-1][1]), True)
            if (state["outcome"] == "incomplete_pagination" or
                    (state["outcome"] == "provider_unavailable" and self.clock().timestamp() >= state["retry_at"])):
                return bars, (session, state["cursor"], False)
            return bars, None
        return bars, None

    def _evaluate(self, session, rows, acquired, pages, cursor, *, repaired, previous_failure,
                  provider_failure=False, stalled=False):
        now = self.clock()
        acquired_at = datetime.fromtimestamp(acquired, KST)
        complete, coverage = inspect_historical_session(rows, session, acquired_at)
        outcome = "incomplete_pagination"
        if complete:
            outcome = "verified"
        elif coverage["invalid_rows"] or coverage["conflicting_duplicates"]:
            outcome = "invalid_session_rows"
        elif provider_failure:
            outcome = "provider_unavailable"
        elif stalled:
            outcome = "pagination_stalled"
        elif cursor is None or cursor < session.continuous_start or pages >= MAX_PAGES_PER_SESSION:
            outcome = "missing_continuous_intervals"
            if (cursor and cursor < session.continuous_start and not repaired
                    and len(coverage["missing_intervals"]) == 1 and coverage["missing_minutes"] <= 120):
                outcome = "gap_repair_available"
        failure = ({"date": session.regular_open.date().isoformat(), "at": now.isoformat(), "reason": outcome}
                   if outcome not in {"verified", "incomplete_pagination"} else previous_failure)
        return {
            "semantics": HISTORY_SEMANTICS, "phases": self._phases(session), "coverage": coverage,
            "rows": rows, "pages": pages, "complete": complete, "cursor": cursor, "updated": now.timestamp(),
            "acquired_at": acquired, "verified_at": now.timestamp() if complete else None, "repaired": repaired,
            "outcome": outcome, "last_failure": failure, "retry_at": now.timestamp() + 900 if provider_failure else None,
        }

    def _add_page(self, symbol, session, rows, requested_cursor, repair, states):
        key = self._key(symbol, session)
        previous = states.get(key, {})
        if not self._matches(previous, session):
            previous = {}
        received = self.clock()
        collected = previous.get("rows", []) + [
            {**row, "available_at": row.get("available_at", received.isoformat())} for row in rows or []
        ]
        cursor = previous.get("cursor", requested_cursor)
        oldest = min((at for row in rows or [] if (at := timestamp(row.get("timestamp")))), default=None)
        next_cursor = oldest - MINUTE if oldest and oldest <= requested_cursor else requested_cursor
        now = received.timestamp()
        state = self._evaluate(
            session, collected, now if rows else previous.get("acquired_at", now),
            previous.get("pages", 0) + int(rows is not None and not repair),
            cursor if repair or rows is None else next_cursor,
            repaired=previous.get("repaired", False) or repair,
            previous_failure=previous.get("last_failure"), provider_failure=rows is None and not repair,
            stalled=rows is not None and not repair and next_cursor >= requested_cursor,
        )
        logger.info("C V3 history symbol=%s date=%s request_cursor=%s pages=%d outcome=%s coverage=%s completed_30m=%d",
                    symbol, key[2], requested_cursor, state["pages"], state["outcome"], state["coverage"],
                    len(state["complete"][30]) if state["complete"] else 0)
        return self._store(key, state, states)

    def _store(self, key, state, states, *, old_key=None):
        expected = {candidate: states.get(candidate, {}).get("updated") for candidate in {key, old_key} if candidate}
        if self.path and not self._save(key, state, expected, old_key=old_key):
            return False
        if old_key and old_key != key:
            states.pop(old_key, None)
        states[key] = state
        if self.path:
            return True
        with self._lock:
            self._entries[key] = state
            self._entries.move_to_end(key)
            while len(self._entries) > MAX_CACHE_SESSIONS:
                self._entries.popitem(last=False)
        return True

    def _save(self, key, state, expected, *, old_key=None):
        try:
            with self._connect(write=True) as db:
                cutoff = (self.clock().date() - timedelta(days=RETENTION_DAYS)).isoformat()
                for table in ("page_progress", "verified_session"):
                    db.execute(f"delete from {table} where trade_date < ?", (cutoff,))
                for candidate, updated in expected.items():
                    # A concurrent cache instance may have advanced this
                    # cursor while this request was in flight.
                    stored = db.execute("""select updated from page_progress
                        where (source,symbol,trade_date,opened,closed)=(?,?,?,?,?)
                        union all select updated from verified_session
                        where (source,symbol,trade_date,opened,closed)=(?,?,?,?,?) limit 1""",
                                        (*candidate, *candidate)).fetchone()
                    if (stored[0] if stored else None) != updated:
                        return False
                table = "verified_session" if state["complete"] else "page_progress"
                if state["complete"]:
                    db.execute("delete from page_progress where (source,symbol,trade_date,opened,closed)=(?,?,?,?,?)", key)
                if old_key and old_key != key:
                    db.execute("delete from page_progress where (source,symbol,trade_date,opened,closed)=(?,?,?,?,?)", old_key)
                wire = json.dumps({**state, "cursor": state["cursor"].isoformat() if state["cursor"] else None},
                                  separators=(",", ":"))
                db.execute(f"insert or replace into {table} values (?,?,?,?,?,?,?)", (*key, state["updated"], wire))
                # Include both complete and partial states in the 256-session cap.
                for table, rowid in db.execute("""
                    select kind, rid from (
                        select 'page_progress' as kind,rowid as rid,updated from page_progress
                        union all select 'verified_session',rowid,updated from verified_session
                    ) order by updated desc limit -1 offset ?
                    """, (MAX_CACHE_SESSIONS,)).fetchall():
                    db.execute(f"delete from {table} where rowid=?", (rowid,))
                return True
        except (OSError, sqlite3.Error) as exc:
            logger.info("C V3 history cache write unavailable type=%s", type(exc).__name__)
            return False
