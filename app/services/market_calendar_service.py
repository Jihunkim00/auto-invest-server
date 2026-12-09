from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from app.config import get_settings


class MarketCalendarError(ValueError):
    """Raised when market holiday calendar config is missing or invalid."""


@dataclass(frozen=True)
class KrxHistorySession:
    regular_open: datetime
    continuous_start: datetime
    continuous_end: datetime
    auction_start: datetime
    auction_end: datetime
    official_close: datetime
    interruptions: tuple[tuple[datetime, datetime], ...] = ()

    @property
    def continuous_segments(self):
        return tuple(zip(
            (self.continuous_start, *(end for _, end in self.interruptions)),
            (*(start for start, _ in self.interruptions), self.continuous_end),
        ))


class MarketCalendarService:
    """Local conservative exchange calendar.

    This config-backed service is intentionally small so an official calendar
    provider can be added later without changing session callers.
    """

    def __init__(self, config_path: str | None = None):
        settings = get_settings()
        self.config_path = config_path or settings.market_holidays_config_path
        self._root = Path(__file__).resolve().parents[2]

    def list_calendars(self) -> dict[str, dict[str, Any]]:
        payload = self._load_config()
        markets = payload.get("markets") or {}
        if not isinstance(markets, dict):
            return {}
        return {
            self._normalize_market(market): self.get_calendar(market)
            for market in sorted(markets)
        }

    def get_calendar(self, market: str) -> dict[str, Any]:
        payload = self._load_config()
        selected_market = self._normalize_market(market)
        markets = payload.get("markets") or {}
        if not isinstance(markets, dict) or selected_market not in markets:
            raise MarketCalendarError(f"Unknown market calendar: {selected_market}.")

        raw = markets[selected_market]
        if not isinstance(raw, dict):
            raise MarketCalendarError(f"Invalid market calendar: {selected_market}.")

        return {
            "market": selected_market,
            "timezone": str(raw.get("timezone") or "UTC"),
            "holidays": [
                self._normalize_holiday(item)
                for item in raw.get("holidays") or []
            ],
            "early_closes": [
                self._normalize_early_close(item)
                for item in raw.get("early_closes") or []
            ],
        }

    def get_holiday(self, market: str, value: datetime | date) -> dict[str, Any] | None:
        target_date = self._local_date(market, value)
        for holiday in self.get_calendar(market)["holidays"]:
            if holiday["date"] == target_date.isoformat() and holiday["full_day"]:
                return holiday
        return None

    def krx_observation_hours(self, day: date, regular_open: str, regular_close: str):
        """Use dated exchange boundaries for analytics without changing production sessions."""
        raw = self._load_config()["markets"]["KR"]
        date_key = day.isoformat()
        if day.weekday() >= 5 or self.get_holiday("KR", day):
            return None
        for override in raw.get("history_session_overrides") or []:
            if str(override["date"]) == date_key:
                return time.fromisoformat(override["regular_open"]), time.fromisoformat(override["official_close"])
        return time.fromisoformat(regular_open), time.fromisoformat(self.get_close_time_for_date(
            "KR", day, regular_close))

    def krx_history_sessions_before(self, day: date, limit: int) -> list[KrxHistorySession]:
        """Resolve dated exchange phases for historical candles only."""
        raw = self._load_config()["markets"]["KR"]
        holidays = {date.fromisoformat(str(row["date"])) for row in raw.get("holidays") or []
                    if row.get("full_day") is not False}
        exceptions = {date.fromisoformat(str(row["date"])): row
                      for row in raw.get("history_session_overrides") or []}
        unspecified = {date.fromisoformat(str(row["date"])) for row in raw.get("early_closes") or []}
        unspecified.update(date.fromisoformat(str(row["date"])) for row in raw.get("holidays") or []
                           if row.get("full_day") is False)
        zone = ZoneInfo(raw["timezone"])
        normal = ("09:00", "09:00", "15:20", "15:20", "15:30", "15:30")
        fields = ("regular_open", "continuous_start", "continuous_end", "auction_start", "auction_end", "official_close")
        sessions = []
        for offset in range(1, 25):
            target = day - timedelta(days=offset)
            if target.weekday() >= 5 or target in holidays:
                continue
            override = exceptions.get(target)
            # An exceptional date without phase evidence breaks the contiguous
            # series. An explicitly declared full closure is handled above.
            if target in unspecified and override is None:
                break

            def at(value):
                clock = time.fromisoformat(value)
                if clock.second or clock.microsecond or clock.tzinfo:
                    raise MarketCalendarError(f"KRX history boundaries must be local minutes on {target}.")
                return datetime.combine(target, clock, zone)

            boundaries = tuple(at(override[key]) for key in fields) if override is not None else tuple(map(at, normal))
            interruptions = tuple((at(start), at(end)) for start, end in (override or {}).get("interruptions", ()))
            opened, start, end, auction_start, auction_end, close = boundaries
            halted = [point for interval in interruptions for point in interval]
            if (not opened <= start < end <= auction_start <= auction_end <= close
                    or any(a >= b for a, b in zip((start, *halted), (*halted, end)))):
                raise MarketCalendarError(f"Invalid KRX history phases on {target}.")
            sessions.append(KrxHistorySession(*boundaries, interruptions))
            if len(sessions) == limit:
                break
        return sessions

    def is_holiday(self, market: str, value: datetime | date) -> bool:
        return self.get_holiday(market, value) is not None

    def is_trading_day(self, market: str, value: datetime | date) -> bool:
        """Return whether a date is a weekday without a full-day holiday."""
        calendar = self.get_calendar(market)
        target_date = self._calendar_local_date(calendar, value)
        if target_date.weekday() >= 5:
            return False
        return target_date not in self._full_day_holiday_dates(calendar)

    def next_trading_date(self, market: str, value: datetime | date) -> date:
        """Return the next weekday that is not a full-day holiday."""
        calendar = self.get_calendar(market)
        start_date = self._calendar_local_date(calendar, value)
        holidays = self._full_day_holiday_dates(calendar)
        for offset in range(1, 371):
            candidate = start_date + timedelta(days=offset)
            if candidate.weekday() < 5 and candidate not in holidays:
                return candidate
        raise MarketCalendarError(
            f"No next trading date found for {self._normalize_market(market)}."
        )

    def get_early_close(
        self,
        market: str,
        value: datetime | date,
    ) -> dict[str, Any] | None:
        target_date = self._local_date(market, value)
        for early_close in self.get_calendar(market)["early_closes"]:
            if early_close["date"] == target_date.isoformat():
                return early_close
        return None

    def is_early_close(self, market: str, value: datetime | date) -> bool:
        return self.get_early_close(market, value) is not None

    def get_close_time_for_date(
        self,
        market: str,
        value: datetime | date,
        default_close: str,
    ) -> str:
        early_close = self.get_early_close(market, value)
        if early_close and early_close.get("close"):
            return str(early_close["close"])
        return default_close

    def get_calendar_status(self, market: str, value: datetime | date) -> dict[str, Any]:
        holiday = self.get_holiday(market, value)
        early_close = self.get_early_close(market, value)
        return {
            "is_holiday": holiday is not None,
            "holiday_name": holiday.get("name") if holiday else None,
            "closure_reason": holiday.get("reason") if holiday else None,
            "is_early_close": early_close is not None,
            "early_close_name": early_close.get("name") if early_close else None,
            "early_close_reason": early_close.get("reason") if early_close else None,
            "early_close_time": early_close.get("close") if early_close else None,
        }

    def _load_config(self) -> dict[str, Any]:
        path = Path(self.config_path)
        if not path.is_absolute():
            path = self._root / path
        if not path.exists():
            raise MarketCalendarError(
                f"Market holiday config file not found: {self.config_path}."
            )
        try:
            payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise MarketCalendarError("Invalid market holiday YAML config.") from exc
        if not isinstance(payload, dict):
            raise MarketCalendarError("Market holiday config must be a mapping.")
        return payload

    def _local_date(self, market: str, value: datetime | date) -> date:
        if isinstance(value, datetime):
            return self._calendar_local_date(self.get_calendar(market), value)
        return value

    @staticmethod
    def _calendar_local_date(calendar: dict[str, Any], value: datetime | date) -> date:
        if isinstance(value, datetime):
            timezone = ZoneInfo(calendar["timezone"])
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone).date()
            return value.astimezone(timezone).date()
        return value

    @staticmethod
    def _full_day_holiday_dates(calendar: dict[str, Any]) -> set[date]:
        holidays: set[date] = set()
        for holiday in calendar.get("holidays") or []:
            if not holiday.get("full_day", True):
                continue
            try:
                holidays.add(date.fromisoformat(str(holiday.get("date") or "")))
            except ValueError as exc:
                raise MarketCalendarError("Invalid full-day holiday date.") from exc
        return holidays

    @staticmethod
    def _normalize_holiday(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise MarketCalendarError("Holiday calendar entries must be mappings.")
        return {
            "date": str(raw.get("date") or ""),
            "name": str(raw.get("name") or ""),
            "reason": str(raw.get("reason") or "holiday"),
            "full_day": raw.get("full_day") is not False,
        }

    @staticmethod
    def _normalize_early_close(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise MarketCalendarError("Early close calendar entries must be mappings.")
        return {
            "date": str(raw.get("date") or ""),
            "name": str(raw.get("name") or ""),
            "reason": str(raw.get("reason") or "early_close"),
            "close": str(raw.get("close") or ""),
        }

    @staticmethod
    def _normalize_market(market: str | None) -> str:
        return str(market or "US").strip().upper()
