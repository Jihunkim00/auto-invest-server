from __future__ import annotations

import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import requests

from app.brokers.kis_auth_manager import KisAuthManager
from app.brokers.kis_request_diagnostics import tracked_kis_call
from app.brokers.kis_request_coordinator import KisRequestDeferred
from app.services.kis_corporate_event_service import dividend_events
from app.services.kis_stop_loss_aware_feature_service import KST, MINUTE, number, timestamp

_activity_lock = threading.Lock()
_last_production_request = float("-inf")
_last_shadow_request = float("-inf")
_production_inflight = 0


@contextmanager
def production_kis_request():
    global _last_production_request, _production_inflight
    with _activity_lock:
        _last_production_request = time.perf_counter()
        _production_inflight += 1
    try:
        yield
    finally:
        with _activity_lock:
            _production_inflight -= 1


def load_sector_mapping(directory, decision):
    """Read the dated, operator-supplied official KIS stock master files."""
    if not directory:
        return {}
    mapping = {}
    for name, width, broad_code in (("kospi_code.mst", 227, "0001"), ("kosdaq_code.mst", 221, "1001")):
        path = Path(directory) / decision.date().isoformat() / name
        try:
            # The date directory records the master date; mtime additionally
            # prevents a current export from being imported into old replays.
            if (path.stat().st_mtime > decision.timestamp() or path.stat().st_size > 10_000_000):
                continue
            with path.open(encoding="cp949") as source:
                for row in source:
                    line = row.rstrip("\r\n")
                    if len(line) < width + 21:
                        continue
                    symbol, sector = line[:9].strip(), line[-width + 3:-width + 7]
                    if re.fullmatch(r"[0-9]{6}", symbol):
                        valid_sector = bool(re.fullmatch(r"[0-9]{4}", sector) and sector != "0000")
                        mapping[symbol] = (sector if valid_sector else None, broad_code, line[21:-width].strip())
        except (OSError, UnicodeError):
            continue
    return mapping


class KisShadowMarketData:
    """A best-effort, fixed-endpoint market-data reader using existing tokens."""

    def __init__(self, settings, session_factory, capacity):
        self.settings = settings
        self.session_factory = session_factory
        self.capacity = capacity

    def _get(self, path, tr_id, params, deadline, *, allow_continuation=False, on_defer=None):
        global _last_shadow_request

        def defer(reason):
            if on_defer:
                on_defer(reason)
            return None, 0

        if not (self.settings.kis_enabled and self.settings.kis_base_url):
            return defer("kis_disabled_or_unconfigured")
        if not self.capacity.acquire(blocking=False):
            return defer("kis_worker_capacity")
        try:
            with self.session_factory() as db:
                token = KisAuthManager(self.settings, db).get_cached_access_token()
            if not token:
                return defer("kis_cached_token_unavailable")
            with _activity_lock:
                now = time.perf_counter()
                spacing = max(2.0, 2 * self.settings.kis_read_only_min_interval_seconds)
                if _production_inflight:
                    return defer("production_kis_activity")
                if deadline <= now:
                    return defer("batch_time_limit")
                if now - max(_last_production_request, _last_shadow_request) < spacing:
                    return defer("kis_request_spacing")
                _last_shadow_request = now
            response = tracked_kis_call(
                requests.get, str(self.settings.kis_base_url).rstrip("/") + path, account='admin',
                app_key=self.settings.kis_app_key, environment=self.settings.kis_env, research=True, historical=True,
                params=params, headers={
                    "authorization": f"Bearer {token}", "appkey": self.settings.kis_app_key,
                    "appsecret": self.settings.kis_app_secret, "tr_id": tr_id, "custtype": "P",
                },
                timeout=min(3.0, max(0.1, (deadline - time.perf_counter()) / 2)),
                operation_remaining=max(0, deadline - time.perf_counter()),
            )
            response.raise_for_status()
            data = response.json()
            if (not isinstance(data, dict) or data.get("rt_cd") != "0"
                    or (not allow_continuation and response.headers.get("tr_cont") in {"M", "F"})):
                return None, 1
            return data, 1
        except KisRequestDeferred:
            return defer("shared_request_coordinator")
        except (ValueError, requests.RequestException):
            return None, 1
        finally:
            self.capacity.release()

    def dividend(self, symbol, start, end, deadline):
        payload, count = self._get("/uapi/domestic-stock/v1/ksdinfo/dividend", "HHKDB669102C0", {
            "CTS": "", "GB1": "0", "F_DT": start.strftime("%Y%m%d"), "T_DT": end.strftime("%Y%m%d"),
            "SHT_CD": symbol, "HIGH_GB": "",
        }, deadline)
        seen = datetime.now(KST)
        return (seen, dividend_events(payload, symbol, seen) if payload else None), count

    def history_page(self, symbol, trading_date, cursor, deadline):
        from app.brokers.kis_client import (
            KIS_INTRADAY_BARS_PATH, KIS_INTRADAY_BARS_TR_ID, normalize_domestic_intraday_bars,
        )

        self.history_defer_reason = None
        if (self.settings.kis_env not in {"live", "real", "prod"} or not re.fullmatch(r"[0-9]{6}", symbol)
                or trading_date >= datetime.now(KST).date()):
            self.history_defer_reason = "historical_request_unsupported"
            return None, 0
        payload, count = self._get(KIS_INTRADAY_BARS_PATH, KIS_INTRADAY_BARS_TR_ID, {
            "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol,
            "FID_INPUT_DATE_1": trading_date.strftime("%Y%m%d"),
            "FID_INPUT_HOUR_1": cursor.strftime("%H%M%S"),
            "FID_PW_DATA_INCU_YN": "N", "FID_FAKE_TICK_INCU_YN": "",
        }, deadline, allow_continuation=True, on_defer=lambda reason: setattr(self, "history_defer_reason", reason))
        if payload is None:
            return None, count
        rows = payload.get("output2")
        if not isinstance(rows, list) or len(rows) > 120:
            return [{"provider_error": "invalid_provider_page"}], count
        # Keep bad wire rows as evidence. Dropping them can make a different
        # valid row at the same label hide a provider-data integrity problem.
        normalized = []
        for row in rows:
            if not isinstance(row, dict):
                normalized.append({"provider_error": "invalid_provider_row"})
                continue
            source_date, source_time = str(row.get("stck_bsop_date")), str(row.get("stck_cntg_hour"))
            at = timestamp(f"{source_date[:4]}-{source_date[4:6]}-{source_date[6:]}T"
                           f"{source_time[:2]}:{source_time[2:4]}:{source_time[4:]}")
            error = None
            if not re.fullmatch(r"[0-9]{8}", source_date) or not at or not re.fullmatch(r"[0-9]{6}", source_time):
                error = "invalid_provider_timestamp"
            elif at.date() != trading_date:
                error = "incorrect_trading_date"
            elif at > cursor:
                error = "timestamp_after_requested_cursor"
            elif (volume := number(row.get("cntg_vol"))) is None or volume < 0:
                error = "invalid_interval_volume"
            else:
                bars = normalize_domestic_intraday_bars(symbol, [row], trading_date=trading_date)
                if bars and all(number(bars[0][field]) is not None for field in ("open", "high", "low", "close")):
                    normalized.extend(bars)
                    continue
                error = "invalid_minute_ohlcv"
            normalized.append({"timestamp": at.isoformat() if at else None, "provider_error": error,
                               "source_session_date": source_date, "source_time": source_time})
        return normalized, count

    def sector(self, code, decision, deadline):
        if not re.fullmatch(r"[0-9]{4}", code):
            return None, 0
        payload, count = self._get(
            "/uapi/domestic-stock/v1/quotations/inquire-time-indexchartprice", "FHKUP03500200",
            {"FID_COND_MRKT_DIV_CODE": "U", "FID_ETC_CLS_CODE": "1", "FID_INPUT_ISCD": code,
             "FID_INPUT_HOUR_1": "60", "FID_PW_DATA_INCU_YN": "N"}, deadline,
        )
        rows = {}
        for row in (payload or {}).get("output2", []):
            day, clock = str(row.get("stck_bsop_date")), str(row.get("stck_cntg_hour")).zfill(6)
            at = timestamp(f"{day[:4]}-{day[4:6]}-{day[6:]}T{clock[:2]}:{clock[2:4]}:{clock[4:]}")
            price = number(row.get("bstp_nmix_prpr"))
            if at and at.date() == decision.date() and not at.second and at + MINUTE <= decision and price and price > 0:
                rows[at] = price
        return (datetime.now(KST), rows) if rows else None, count

    def execution_strength(self, symbol, decision, deadline):
        if datetime.now(KST).date() != decision.date():
            return None, 0
        payload, count = self._get(
            "/uapi/domestic-stock/v1/quotations/inquire-time-itemconclusion", "FHPST01060000",
            {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol,
             "FID_INPUT_HOUR_1": decision.strftime("%H%M%S")}, deadline,
        )
        ticks = []
        for row in (payload or {}).get("output2", []):
            clock = str(row.get("stck_cntg_hour") or "").zfill(6)
            at = timestamp(f"{decision.date()}T{clock[:2]}:{clock[2:4]}:{clock[4:]}")
            strength = number(row.get("tday_rltv"))
            if at and decision - timedelta(minutes=5) <= at <= decision and strength is not None:
                ticks.append((at, strength, number(row.get("bidp")), number(row.get("askp"))))
        if not ticks:
            return None, count
        ticks.sort(key=lambda tick: tick[0])
        at, latest, bid, ask = ticks[-1]
        return {"value": latest, "change": latest - ticks[0][1] if len(ticks) > 1 else None,
                "bid": bid, "ask": ask, "as_of": at.isoformat(),
                "retrieved_at": datetime.now(KST).isoformat()}, count
