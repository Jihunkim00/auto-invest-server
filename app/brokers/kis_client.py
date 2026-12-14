from __future__ import annotations

import json
import math
import re
import time
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from app.brokers.base import BrokerNotEnabledError, KisApiError
from app.brokers.kis_balance_coordination import (
    balance_request_operation,
    capture_display_metadata, display_metadata_requested, invalidate_display_balance, observe_balance_request,
    read_display_snapshot, safe_balance_response_fields,
    share_display_balance,
)
from app.brokers.kis_auth_manager import KisAuthManager
from app.brokers.kis_request_diagnostics import tracked_kis_call
from app.config import get_settings
from app.services.kis_payload_sanitizer import (
    mask_kis_account_value,
    sanitize_kis_payload,
    sanitize_kis_text,
)

KIS_INTRADAY_BARS_PATH = '/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice'
KIS_INTRADAY_BARS_TR_ID = 'FHKST03010230'

# Official sample references:
# - examples_llm/domestic_stock/inquire_price/inquire_price.py
# - examples_llm/domestic_stock/inquire_daily_itemchartprice/inquire_daily_itemchartprice.py
# - examples_llm/domestic_stock/inquire_balance/inquire_balance.py
# - examples_llm/domestic_stock/inquire_psbl_rvsecncl/inquire_psbl_rvsecncl.py
KIS_PRICE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-price"
KIS_PRICE_TR_ID = "FHKST01010100"
KIS_DOMESTIC_QUOTE_MARKET_CODE = "J"
KIS_DAILY_BARS_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
KIS_DAILY_BARS_TR_ID = "FHKST03010100"
KIS_INDEX_DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice"
KIS_INDEX_DAILY_TR_ID = "FHKUP03500100"
KIS_INVESTOR_DAILY_BY_MARKET_PATH = "/uapi/domestic-stock/v1/quotations/inquire-investor-daily-by-market"
KIS_INVESTOR_DAILY_BY_MARKET_TR_ID = "FHPTJ04040000"
KIS_NEWS_TITLE_PATH = "/uapi/domestic-stock/v1/quotations/news-title"
KIS_NEWS_TITLE_TR_ID = "FHKST01011800"
KIS_OVERSEAS_DAILY_CHART_PATH = "/uapi/overseas-price/v1/quotations/inquire-daily-chartprice"
KIS_OVERSEAS_DAILY_CHART_TR_ID = "FHKST03030100"
KIS_FX_MARKET_DIVISION = "X"
KIS_USDKRW_ISCD = "FX@KRWKFTC"
KIS_USDKRW_IDENTIFIER_NAME = "\uC6D0/\uB2EC\uB7EC"
KIS_MARKET_CAP_RANKING_PATH = "/uapi/domestic-stock/v1/ranking/market-cap"
KIS_MARKET_CAP_RANKING_TR_ID = "FHPST01740000"
KIS_BALANCE_PATH = "/uapi/domestic-stock/v1/trading/inquire-balance"
KIS_BALANCE_TR_ID_REAL = "TTTC8434R"
KIS_BALANCE_TR_ID_DEMO = "VTTC8434R"
KIS_POSSIBLE_ORDER_PATH = "/uapi/domestic-stock/v1/trading/inquire-psbl-order"
KIS_POSSIBLE_ORDER_TR_ID_REAL = "TTTC8908R"
KIS_POSSIBLE_ORDER_TR_ID_DEMO = "VTTC8908R"
KIS_OPEN_ORDERS_PATH = "/uapi/domestic-stock/v1/trading/inquire-psbl-rvsecncl"
KIS_OPEN_ORDERS_TR_ID = "TTTC0084R"
KIS_DAILY_ORDER_EXECUTIONS_PATH = "/uapi/domestic-stock/v1/trading/inquire-daily-ccld"
KIS_DAILY_ORDER_EXECUTIONS_TR_ID_REAL = "TTTC8001R"
KIS_DAILY_ORDER_EXECUTIONS_TR_ID_DEMO = "VTTC8001R"
KIS_CASH_ORDER_PATH = "/uapi/domestic-stock/v1/trading/order-cash"
KIS_CASH_BUY_TR_ID_REAL = "TTTC0802U"
KIS_CASH_SELL_TR_ID_REAL = "TTTC0801U"
KIS_CASH_BUY_TR_ID_DEMO = "VTTC0802U"
KIS_CASH_SELL_TR_ID_DEMO = "VTTC0801U"
KIS_ORDER_CANCEL_PATH = "/uapi/domestic-stock/v1/trading/order-rvsecncl"
KIS_ORDER_CANCEL_TR_ID_REAL = "TTTC0803U"
KIS_ORDER_CANCEL_TR_ID_DEMO = "VTTC0803U"
KIS_MARKET_ORDER_DIVISION = "01"
KIS_TOKEN_REFRESH_GUARD_DEFAULT = timedelta(hours=23)


class KisClient:
    """Safe KIS Open API client for auth, reads, and explicit cash orders.

    Order submission is exposed only through a dedicated method; callers must
    enforce the manual safety gates before invoking it.
    """

    domestic_daily_price_basis = "kis_adjusted"

    def __init__(self, settings=None, auth_manager: KisAuthManager | None = None):
        self.settings = settings or get_settings()
        self.auth_manager = auth_manager or KisAuthManager(self.settings)

    def is_configured(self) -> bool:
        return self.auth_manager.is_configured()

    def get_access_token(self, force_refresh: bool = False):
        return self.auth_manager.get_valid_access_token(force_refresh=force_refresh)

    def get_approval_key(self, force_refresh: bool = False):
        return self.auth_manager.get_valid_approval_key(force_refresh=force_refresh)

    def build_headers(
        self,
        tr_id: str | None = None,
        *,
        include_auth: bool = True,
        access_token: str | None = None,
    ) -> dict[str, str]:
        self.auth_manager.require_configured()

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "charset": "UTF-8",
            "appkey": self.settings.kis_app_key,
            "appsecret": self.settings.kis_app_secret,
            "custtype": "P",
        }
        if include_auth:
            if access_token is None:
                token = self.get_access_token()
                access_token = token.token
            headers["authorization"] = f"Bearer {access_token}"
        if tr_id:
            headers["tr_id"] = tr_id
        return headers

    def request_get(
        self,
        path: str,
        *,
        tr_id: str,
        params: dict | None = None,
    ) -> dict:
        return self._request("GET", path, tr_id=tr_id, params=params)

    def request_post(
        self,
        path: str,
        *,
        tr_id: str,
        payload: dict | None = None,
    ) -> dict:
        return self._request("POST", path, tr_id=tr_id, payload=payload)

    def issue_access_token(self):
        return self.get_access_token(force_refresh=True)

    def issue_approval_key(self):
        return self.get_approval_key(force_refresh=True)

    def get_domestic_stock_price(self, symbol: str) -> dict:
        normalized_symbol = symbol.strip()
        request_started = datetime.now(UTC)
        response = self.request_get(
            KIS_PRICE_PATH,
            tr_id=KIS_PRICE_TR_ID,
            params={
                "FID_COND_MRKT_DIV_CODE": KIS_DOMESTIC_QUOTE_MARKET_CODE,
                "FID_INPUT_ISCD": normalized_symbol,
            },
        )
        received = datetime.now(UTC)
        output = _as_dict(response.get("output"))
        trade_time = output.get("stck_cntg_hour")
        quote = {
            "provider": "kis",
            "environment": self.settings.kis_env,
            "symbol": normalized_symbol,
            "name": output.get("hts_kor_isnm") or output.get("prdt_name"),
            "current_price": to_float(output.get("stck_prpr")),
            "change": to_float(output.get("prdy_vrss")),
            "change_rate": normalize_percent(output.get("prdy_ctrt")),
            "previous_close": _previous_close_from_output(output),
            "market": _normalize_domestic_market_label(
                output.get("rprs_mrkt_kor_name")
                or output.get("rprs_mrkt_name")
                or output.get("market")
            ),
            "timestamp": self._timestamp_from_output(output),
            "quote_request_started_at": request_started.isoformat(),
            "quote_received_at": received.isoformat(),
            "quote_timestamp_source": "broker_trade_time" if trade_time else
                "broker_book_time" if output.get("aspr_acpt_hour") else "local_receipt",
            "quote_broker_time": str(trade_time or output.get("aspr_acpt_hour") or "") or None,
            "quote_broker_session_date": output.get("stck_bsop_date"),
            "raw_status": "ok",
            "raw": _safe_raw(response),
        }
        if getattr(self.settings, 'kis_exit_observation_mode', 'disabled') == 'observe_only':
            try:
                from app.services.observer_market_prices import market_price_observations
                market_price_observations.publish_domestic_quote(quote)
            except Exception:
                # Research publication cannot change a production quote result.
                pass
        return quote

    def get_overseas_daily_chartprice(
        self,
        *,
        market_division: str,
        symbol: str,
        as_of: date | datetime | None = None,
        limit: int = 5,
    ) -> list[dict]:
        """Return normalized read-only overseas index/FX daily rows."""
        safe_limit = max(1, min(int(limit or 5), 30))
        end_date = _as_date(as_of) or datetime.now(UTC).date()
        start_date = end_date - timedelta(days=max(safe_limit * 4, 14))
        response = self.request_get(
            KIS_OVERSEAS_DAILY_CHART_PATH,
            tr_id=KIS_OVERSEAS_DAILY_CHART_TR_ID,
            params={
                "FID_COND_MRKT_DIV_CODE": str(market_division).strip().upper(),
                "FID_INPUT_ISCD": str(symbol).strip(),
                "FID_INPUT_DATE_1": start_date.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": end_date.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
            },
        )

        normalized_by_date: dict[str, dict] = {}

        def add_row(raw_row, *, freshness: str, fallback_date: date):
            item = _as_dict(raw_row)
            if not item:
                return
            session_date = _normalize_kis_date(
                first_present(item, ["stck_bsop_date", "xymd", "date"])
            ) or fallback_date.isoformat()
            close = first_float(
                item,
                [
                    "ovrs_nmix_prpr",
                    "ovrs_prod_prpr",
                    "stck_clpr",
                    "close",
                    "price",
                    "deal_bas_r",
                    "clos",
                ],
            )
            previous_close = first_float(
                item,
                [
                    "ovrs_nmix_prdy_clpr",
                    "ovrs_prod_prdy_clpr",
                    "prdy_clpr",
                    "previous_close",
                    "prev_close",
                ],
            )
            change_amount = first_float(
                item,
                [
                    "ovrs_nmix_prdy_vrss",
                    "ovrs_prod_prdy_vrss",
                    "prdy_vrss",
                    "change",
                ],
                default=None,
            )
            if previous_close <= 0 and close > 0 and change_amount is not None:
                previous_close = close - change_amount
            if close <= 0 and previous_close <= 0:
                return
            normalized = {
                "symbol": str(symbol).strip(),
                "date": session_date,
                "close": close if close > 0 else previous_close,
                "previous_close": (
                    previous_close if previous_close > 0 else None
                ),
                "change_pct": _normalize_percent_value(
                    first_present(
                        item,
                        ["prdy_ctrt", "change_pct", "change_rate"],
                    )
                ),
                "freshness": freshness,
            }
            existing = normalized_by_date.get(session_date)
            if existing is None:
                normalized_by_date[session_date] = normalized
                return
            for key, value in normalized.items():
                if value is not None:
                    existing[key] = value
            if freshness == "current":
                existing["freshness"] = freshness

        output1 = _as_list(response.get("output1"))
        for row in output1:
            add_row(row, freshness="current", fallback_date=end_date)

        output2 = _as_list(response.get("output2") or response.get("output"))
        for row in output2:
            add_row(row, freshness="latest_completed", fallback_date=end_date)

        normalized = sorted(
            normalized_by_date.values(),
            key=lambda item: str(item.get("date") or ""),
        )
        for index, row in enumerate(normalized):
            if row.get("previous_close") is None and index > 0:
                previous_close = to_float(normalized[index - 1].get("close"))
                if previous_close > 0:
                    row["previous_close"] = previous_close
            if row.get("change_pct") is None:
                current = to_float(row.get("close"))
                previous_close = to_float(row.get("previous_close"))
                if current > 0 and previous_close > 0:
                    row["change_pct"] = round(
                        ((current - previous_close) / previous_close) * 100.0,
                        10,
                    )
        return normalized[-safe_limit:]
    def get_usdkrw_daily_chart(
        self,
        *,
        as_of: date | datetime | None = None,
        limit: int = 5,
    ) -> list[dict]:
        """Return USD/KRW daily FX rows using KIS's read-only FX feed."""
        return self.get_overseas_daily_chartprice(
            market_division=KIS_FX_MARKET_DIVISION,
            symbol=KIS_USDKRW_ISCD,
            as_of=as_of,
            limit=limit,
        )

    def get_domestic_index_daily_bars(
        self,
        index_code: str,
        *,
        as_of: date | datetime | None = None,
        limit: int = 5,
    ) -> list[dict]:
        """Return normalized read-only KOSPI/KOSDAQ index daily bars."""
        safe_limit = max(1, min(int(limit or 5), 30))
        end_date = _as_date(as_of) or datetime.now(UTC).date()
        start_date = end_date - timedelta(days=max(safe_limit * 4, 14))
        response = self.request_get(
            KIS_INDEX_DAILY_PATH,
            tr_id=KIS_INDEX_DAILY_TR_ID,
            params={
                "FID_COND_MRKT_DIV_CODE": "U",
                "FID_INPUT_ISCD": str(index_code).strip(),
                "FID_INPUT_DATE_1": start_date.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": end_date.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
            },
        )
        rows = _as_list(response.get("output2") or response.get("output"))
        result = []
        for row in rows:
            item = _as_dict(row)
            session_date = _normalize_kis_date(
                first_present(item, ["stck_bsop_date", "date"])
            )
            close = first_float(item, ["bstp_nmix_prpr", "close"])
            previous_close = first_float(
                item,
                ["bstp_nmix_prdy_clpr", "previous_close", "prev_close"],
            )
            if close <= 0 and previous_close <= 0:
                continue
            result.append(
                {
                    "date": session_date,
                    "close": close if close > 0 else previous_close,
                    "previous_close": previous_close if previous_close > 0 else None,
                    "change_pct": _normalize_percent_value(
                        first_present(item, ["prdy_ctrt", "change_pct"])
                    ),
                }
            )
        result.sort(key=lambda item: str(item.get("date") or ""))
        return result[-safe_limit:]

    def get_domestic_investor_daily_by_market(
        self,
        market: str,
        *,
        as_of: date | datetime | None = None,
    ) -> list[dict]:
        """Return read-only daily foreign/institutional flow by KR market."""
        normalized_market = _normalize_domestic_ranking_market(market)
        session_date = _as_date(as_of) or datetime.now(UTC).date()
        market_code = "KSP" if normalized_market == "KOSPI" else "KSQ"
        index_code = "0001" if normalized_market == "KOSPI" else "1001"
        date_value = session_date.strftime("%Y%m%d")
        request_params = {
            "FID_COND_MRKT_DIV_CODE": "U",
            "FID_INPUT_ISCD": index_code,
            "FID_INPUT_DATE_1": date_value,
            "FID_INPUT_ISCD_1": market_code,
            "FID_INPUT_DATE_2": date_value,
            "FID_INPUT_ISCD_2": index_code,
        }
        response = self.request_get(
            KIS_INVESTOR_DAILY_BY_MARKET_PATH,
            tr_id=KIS_INVESTOR_DAILY_BY_MARKET_TR_ID,
            params=request_params,
        )
        rows = []
        for raw_row in _as_list(response.get("output")):
            row = _as_dict(raw_row)
            if not row:
                continue
            row.setdefault("market", normalized_market)
            row.setdefault("market_code", market_code)
            row.setdefault("scope", "market_wide")
            row.setdefault("requested_date", date_value)
            row.setdefault("source", "kis")
            rows.append(row)
        return rows

    def get_domestic_news_titles(
        self,
        symbol: str,
        *,
        as_of: date | datetime | None = None,
        limit: int = 5,
    ) -> list[dict]:
        """Return recent read-only KIS news/disclosure titles for a symbol."""
        safe_limit = max(1, min(int(limit or 5), 10))
        session_date = _as_date(as_of) or datetime.now(UTC).date()
        response = self.request_get(
            KIS_NEWS_TITLE_PATH,
            tr_id=KIS_NEWS_TITLE_TR_ID,
            params={
                "FID_NEWS_OFER_ENTP_CODE": "2",
                "FID_COND_MRKT_CLS_CODE": "00",
                "FID_INPUT_ISCD": str(symbol).strip(),
                "FID_TITL_CNTT": "",
                "FID_INPUT_DATE_1": session_date.strftime("%Y%m%d"),
                "FID_INPUT_HOUR_1": "235959",
                "FID_RANK_SORT_CLS_CODE": "01",
                "FID_INPUT_SRNO": "1",
            },
        )
        return [_as_dict(row) for row in _as_list(response.get("output"))][:safe_limit]
    def get_domestic_daily_bars(self, symbol: str, limit: int = 120) -> list[dict]:
        """Return normalized read-only KIS daily OHLCV bars, oldest first."""
        normalized_symbol = symbol.strip()
        safe_limit = max(1, min(int(limit or 120), 240))
        end_date = datetime.now(UTC).date()
        start_date = end_date - timedelta(days=max(safe_limit * 3, 90))

        response = self.request_get(
            KIS_DAILY_BARS_PATH,
            tr_id=KIS_DAILY_BARS_TR_ID,
            params={
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": normalized_symbol,
                "FID_INPUT_DATE_1": start_date.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": end_date.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0",
            },
        )
        return normalize_domestic_daily_bars(
            normalized_symbol,
            _as_list(response.get("output2")),
            limit=safe_limit,
        )

    def get_domestic_intraday_bars(
        self,
        symbol: str,
        *,
        as_of: date | datetime | None = None,
        limit: int = 600,
    ) -> list[dict]:
        '''Return normalized read-only domestic one-minute bars for one KST date.'''
        normalized_symbol = str(symbol or '').strip()
        safe_limit = max(1, min(int(limit or 600), 1200))
        kst = ZoneInfo('Asia/Seoul')
        if isinstance(as_of, datetime):
            local_as_of = (
                as_of.replace(tzinfo=kst)
                if as_of.tzinfo is None
                else as_of.astimezone(kst)
            )
            target_date = local_as_of.date()
            current_time = min(local_as_of.strftime('%H%M%S'), '153000')
        else:
            local_now = datetime.now(kst)
            target_date = _as_date(as_of) or local_now.date()
            current_time = (
                min(local_now.strftime('%H%M%S'), '153000')
                if as_of is None
                else '153000'
            )
        initial_start_time = current_time
        all_rows: list[dict] = []
        shadow_pages = []
        seen_page_times: set[str] = set()
        page_count = 0

        # The official endpoint returns at most 120 rows per call and accepts
        # an earlier FID_INPUT_HOUR_1 for the next page.
        for _ in range(12):
            response = self.request_get(
                KIS_INTRADAY_BARS_PATH,
                tr_id=KIS_INTRADAY_BARS_TR_ID,
                params={
                    'FID_COND_MRKT_DIV_CODE': 'J',
                    'FID_INPUT_ISCD': normalized_symbol,
                    'FID_INPUT_HOUR_1': current_time,
                    'FID_INPUT_DATE_1': target_date.strftime('%Y%m%d'),
                    'FID_PW_DATA_INCU_YN': 'Y',
                    'FID_FAKE_TICK_INCU_YN': '',
                },
            )
            page_count += 1
            rows = [_as_dict(row) for row in _as_list(response.get('output2'))]
            if not rows:
                break
            shadow_pages.append((datetime.now(kst).isoformat(), rows))
            all_rows.extend(rows)
            times = sorted(
                str(row.get('stck_cntg_hour') or '').zfill(6)
                for row in rows
                if str(row.get('stck_cntg_hour') or '').strip()
            )
            if not times:
                break
            earliest = times[0]
            if earliest in seen_page_times or earliest <= '090000' or len(rows) < 120:
                break
            seen_page_times.add(earliest)
            current_time = earliest

        self._last_intraday_read_metadata = {
            'intraday_http_request_count': page_count,
            'intraday_page_count': page_count,
            'requested_session_date': target_date.isoformat(),
            'requested_start_time': initial_start_time,
        }
        self._last_intraday_shadow_rows = [
            {**bar, 'available_at': observed} for observed, rows in shadow_pages
            for row in rows if row.get('cntg_vol') not in ('', None)
            for bar in normalize_domestic_intraday_bars(normalized_symbol, [row], trading_date=target_date)
        ]
        return normalize_domestic_intraday_bars(
            normalized_symbol,
            all_rows,
            trading_date=target_date,
            limit=safe_limit,
        )

    def get_domestic_market_cap_ranking(
        self,
        *,
        market: str = "KOSDAQ",
        limit: int = 50,
    ) -> list[dict]:
        normalized_market = _normalize_domestic_ranking_market(market)
        safe_limit = max(1, min(int(limit or 50), 50))
        response = self.request_get(
            KIS_MARKET_CAP_RANKING_PATH,
            tr_id=KIS_MARKET_CAP_RANKING_TR_ID,
            params={
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_COND_SCR_DIV_CODE": "20174",
                "FID_INPUT_ISCD": _ranking_market_code(normalized_market),
                "FID_DIV_CLS_CODE": "0",
                "FID_BLNG_CLS_CODE": "0",
                "FID_TRGT_CLS_CODE": "0",
                "FID_TRGT_EXLS_CLS_CODE": "0",
                "FID_INPUT_PRICE_1": "",
                "FID_INPUT_PRICE_2": "",
                "FID_VOL_CNT": "",
            },
        )
        rows = _as_list(response.get("output") or response.get("output1"))
        ranked = []
        for index, row in enumerate(rows, start=1):
            item = normalize_domestic_market_cap_row(
                row,
                market=normalized_market,
                fallback_rank=index,
            )
            if item is not None:
                ranked.append(item)
            if len(ranked) >= safe_limit:
                break
        return ranked

    def get_account_balance(self) -> dict:
        response = self._request_balance()
        summary = _first_dict(response.get("output2"))

        cash = optional_first_float(summary, ["dnca_tot_amt", "cash"])
        withdrawable_cash = optional_first_float(summary, ["wdrw_psbl_tot_amt"])
        d1_cash = optional_first_float(summary, ["nxdy_excc_amt"])
        d2_cash = optional_first_float(summary, ["d2_cash", "d2_excc_amt"])
        orderable_cash = optional_first_float(
            summary,
            ["ord_psbl_cash", "ord_psbl_amt", "ord_psbl_cash_amt"],
        )
        stock_evaluation_amount = optional_first_float(
            summary, ["scts_evlu_amt"]
        )
        total_asset_value = optional_first_float(
            summary, ["tot_evlu_amt", "nass_amt", "tot_asst_amt"]
        )
        purchase_amount = optional_first_float(
            summary, ["pchs_amt_smtl_amt", "pchs_amt"]
        )
        unrealized_pl = optional_first_float(
            summary, ["evlu_pfls_smtl_amt", "evlu_pfls_amt"]
        )
        unrealized_plpc = normalize_percent(
            first_present(summary, ["asst_icdc_erng_rt", "evlu_pfls_rt"])
        )

        return {
            "provider": "kis",
            "environment": self.settings.kis_env,
            "currency": "KRW",
            "cash": cash,
            "cash_balance": cash,
            "withdrawable_cash": withdrawable_cash,
            "d1_cash": d1_cash,
            "d2_cash": d2_cash,
            "orderable_cash": orderable_cash,
            "orderable_cash_source": (
                "kis_balance" if orderable_cash is not None else None
            ),
            "orderable_cash_status": (
                "ok" if orderable_cash is not None else "candidate_required"
            ),
            "total_asset_value": total_asset_value,
            "stock_evaluation_amount": stock_evaluation_amount,
            "purchase_amount": purchase_amount,
            "unrealized_pl": unrealized_pl,
            "unrealized_plpc": unrealized_plpc,
            "raw_status": "ok",
        }

    def get_domestic_possible_order(
        self,
        *,
        symbol: str,
        order_type: str = "market",
        order_price: float | None = None,
        side: str = "buy",
        market: str = "KR",
        quantity_hint: int | None = None,
    ) -> dict:
        """Return KIS cash-buy possible amount/quantity without submitting an order."""
        normalized_market = str(market or "").strip().upper()
        normalized_side = str(side or "").strip().lower()
        normalized_order_type = str(order_type or "market").strip().lower()
        normalized_symbol = str(symbol or "").strip()
        if normalized_market != "KR":
            raise ValueError("KIS possible order market must be KR.")
        if normalized_side != "buy":
            raise ValueError("KIS possible order currently supports cash buy only.")
        if not re.fullmatch(r"\d{6}", normalized_symbol):
            raise ValueError("KIS possible order symbol must be a 6-digit KR code.")
        if normalized_order_type == "market":
            order_division = KIS_MARKET_ORDER_DIVISION
            reference_price = to_float(order_price, 0.0) or None
            order_price_param = ""
        elif normalized_order_type in {"limit", "지정가"}:
            if order_price is None or to_float(order_price) <= 0:
                raise ValueError("limit possible order requires a positive order price.")
            order_division = "00"
            reference_price = to_float(order_price)
            order_price_param = str(reference_price)
        else:
            raise ValueError("KIS possible order supports market or limit only.")

        queried_at = datetime.now(UTC).isoformat()
        base_payload = {
            "provider": "kis",
            "environment": self.settings.kis_env,
            "market": normalized_market,
            "symbol": normalized_symbol,
            "side": normalized_side,
            "order_type": normalized_order_type,
            "reference_price": reference_price,
            "quantity_hint": quantity_hint,
            "source": "kis_domestic_possible_order",
            "queried_at": queried_at,
        }
        try:
            response = self.request_get(
                KIS_POSSIBLE_ORDER_PATH,
                tr_id=self._possible_order_tr_id(),
                params={
                    "CANO": self.settings.kis_account_no,
                    "ACNT_PRDT_CD": self.settings.kis_account_product_code,
                    "PDNO": normalized_symbol,
                    "ORD_UNPR": order_price_param,
                    "ORD_DVSN": order_division,
                    "CMA_EVLU_AMT_ICLD_YN": "N",
                    "OVRS_ICLD_YN": "N",
                },
            )
        except Exception as exc:
            return {
                **base_payload,
                "raw_status": "error",
                "orderable_cash": None,
                "orderable_quantity": None,
                "cash_balance": None,
                "withdrawable_cash": None,
                "d1_cash": None,
                "d2_cash": None,
                "error": _safe_client_error(exc, self.settings),
            }

        output = _first_dict(response.get("output"))
        no_credit_cash = optional_first_float(output, ["nrcvb_buy_amt"])
        orderable_cash = no_credit_cash
        orderable_cash_field = "nrcvb_buy_amt" if no_credit_cash is not None else None
        if orderable_cash is None:
            orderable_cash = optional_first_float(output, ["ord_psbl_cash"])
            orderable_cash_field = "ord_psbl_cash" if orderable_cash is not None else None
        orderable_quantity = optional_first_int(output, ["nrcvb_buy_qty"])
        return {
            **base_payload,
            "raw_status": "ok",
            "orderable_cash": orderable_cash,
            "orderable_cash_field": orderable_cash_field,
            "orderable_quantity": orderable_quantity,
            "cash_balance": optional_first_float(output, ["cash_balance"]),
            "withdrawable_cash": optional_first_float(output, ["withdrawable_cash"]),
            "d1_cash": optional_first_float(output, ["d1_cash"]),
            "d2_cash": optional_first_float(output, ["d2_cash"]),
            "error": None,
        }

    def list_positions(self) -> list[dict]:
        response = self._request_balance()
        rows = response.get("output1")
        if not isinstance(rows, list):
            raise ValueError("kis_position_snapshot_invalid")
        positions = []
        display_only = display_metadata_requested()

        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("kis_position_snapshot_invalid")
            item = row
            raw_qty = first_present(item, ["hldg_qty", "qty"])
            symbol = str(item.get("pdno") or item.get("symbol") or "").strip()
            if raw_qty is None or not symbol:
                raise ValueError("kis_position_snapshot_invalid")
            try:
                qty = float(str(raw_qty).replace(",", ""))
            except (TypeError, ValueError) as exc:
                raise ValueError("kis_position_snapshot_invalid") from exc
            if not math.isfinite(qty) or qty < 0:
                raise ValueError("kis_position_snapshot_invalid")
            if qty <= 0:
                continue

            name = item.get("prdt_name") or item.get("name")
            if display_only:
                positions.append({
                    "symbol": symbol, "name": name, "qty": qty,
                    **_display_position_valuation(item, qty),
                })
                continue

            avg_entry_price = first_float(item, ["pchs_avg_pric", "avg_prvs"])
            cost_basis = first_float(item, ["pchs_amt", "pchs_amt_smtl_amt"])
            if cost_basis <= 0 and avg_entry_price > 0:
                cost_basis = qty * avg_entry_price
            current_price = first_float(item, ["prpr", "stck_prpr"])
            market_value = first_float(item, ["evlu_amt", "scts_evlu_amt"])
            if market_value <= 0 and current_price > 0:
                market_value = qty * current_price
            unrealized_pl = first_float(item, ["evlu_pfls_amt", "evlu_pfls"])
            unrealized_plpc = normalize_percent(
                first_present(item, ["evlu_pfls_rt", "evlu_pfls_erng_rt"])
            )
            if unrealized_plpc == 0 and cost_basis > 0 and unrealized_pl != 0:
                unrealized_plpc = unrealized_pl / cost_basis

            positions.append(
                {
                    "symbol": symbol,
                    "name": name,
                    "qty": qty,
                    "avg_entry_price": avg_entry_price,
                    "cost_basis": cost_basis,
                    "current_price": current_price,
                    "market_value": market_value,
                    "unrealized_pl": unrealized_pl,
                    "unrealized_plpc": unrealized_plpc,
                }
            )

        return positions

    def list_open_orders(self) -> list[dict]:
        response = self.request_get(
            KIS_OPEN_ORDERS_PATH,
            tr_id=KIS_OPEN_ORDERS_TR_ID,
            params={
                "CANO": self.settings.kis_account_no,
                "ACNT_PRDT_CD": self.settings.kis_account_product_code,
                "INQR_DVSN_1": "1",
                "INQR_DVSN_2": "0",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
        )
        rows = response.get('output')
        if response.get("_kis_open_orders_continuation") in {"M", "F"}:
            raise KisApiError("KIS open orders continuation incomplete",
                              details={"error_type": "incomplete_snapshot"})
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('open_orders_unavailable')
        orders = []

        for row in rows:
            item = _as_dict(row)
            qty = first_float(item, ["ord_qty"])
            unfilled_qty = first_float(item, ["psbl_qty", "rmn_qty"])
            price = first_float(item, ["ord_unpr"])
            side = _normalize_side(
                item.get("sll_buy_dvsn_cd") or item.get("sll_buy_dvsn_name")
            )
            orders.append(
                {
                    "order_id": item.get("odno") or item.get("order_id") or "",
                    "symbol": item.get("pdno") or "",
                    "name": item.get("prdt_name"),
                    "side": side,
                    "qty": qty,
                    "unfilled_qty": unfilled_qty,
                    "price": price,
                    "estimated_amount": unfilled_qty * price if price > 0 else None,
                    "status": "pending",
                    "submitted_at": _format_order_time(item.get("ord_tmd")),
                }
            )

        return orders

    def inquire_account_executions_page(self, *, budget, **query):
        """Read all account executions; do not reuse the PR142 order sync call."""
        from app.brokers.kis_account_execution_reader import read_execution_page

        return read_execution_page(
            credentials={
                'environment': self.settings.kis_env,
                'account_no': self.settings.kis_account_no,
                'account_product_code': self.settings.kis_account_product_code,
                'app_key': self.settings.kis_app_key, 'app_secret': self.settings.kis_app_secret,
            },
            get_token=lambda refresh: self.get_access_token(force_refresh=refresh).token,
            send_get=requests.get, budget=budget, **query,
        )

    def read_reconciliation_account_snapshot(self, *, now):
        from app.brokers.kis_admin_account_snapshot_reader import read_admin_account_snapshot

        return read_admin_account_snapshot(self, now=now)

    def inquire_daily_order_executions(
        self,
        *,
        order_no: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> dict:
        today = datetime.now(UTC).date()
        safe_end = end_date or today
        safe_start = start_date or safe_end
        response = self.request_get(
            KIS_DAILY_ORDER_EXECUTIONS_PATH,
            tr_id=self._daily_order_executions_tr_id(),
            params={
                "CANO": self.settings.kis_account_no,
                "ACNT_PRDT_CD": self.settings.kis_account_product_code,
                "INQR_STRT_DT": safe_start.strftime("%Y%m%d"),
                "INQR_END_DT": safe_end.strftime("%Y%m%d"),
                "SLL_BUY_DVSN_CD": "00",
                "INQR_DVSN": "00",
                "PDNO": "",
                "CCLD_DVSN": "00",
                "ORD_GNO_BRNO": "",
                "ODNO": str(order_no or "").strip(),
                "INQR_DVSN_3": "00",
                "INQR_DVSN_1": "",
                "CTX_AREA_FK100": "",
                "CTX_AREA_NK100": "",
            },
        )
        rows = response.get("output1", response.get("output"))
        if (response.get("_kis_execution_continuation") in {"M", "F"}
                or not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)):
            raise KisApiError("KIS order execution response incomplete",
                              details={"error_type": "incomplete_snapshot"})
        return {
            "provider": "kis",
            "environment": self.settings.kis_env,
            "order_no": str(order_no or "").strip() or None,
            "start_date": safe_start.isoformat(),
            "end_date": safe_end.isoformat(),
            "complete": True,
            "count": len(rows),
            "orders": rows,
            "raw_status": "ok",
            "raw": _safe_raw(response),
        }

    def submit_order(self, *args, **kwargs):
        raise BrokerNotEnabledError(
            "KIS order submission is disabled. This connector is read-only here."
        )

    def submit_domestic_cash_order(
        self,
        *,
        symbol: str,
        side: str,
        qty: int,
        order_type: str = "market",
    ) -> dict:
        if str(side).lower() == 'buy':
            from app.services.scheduler_task_supervisor import check_scheduler_buy_allowed
            check_scheduler_buy_allowed()
        if not bool(getattr(self.settings, "kis_enabled", False)):
            raise BrokerNotEnabledError(
                "KIS domestic cash order submission requires KIS_ENABLED=true."
            )
        if not bool(getattr(self.settings, "kis_real_order_enabled", False)):
            raise BrokerNotEnabledError(
                "KIS domestic cash order submission requires "
                "KIS_REAL_ORDER_ENABLED=true."
            )
        payload = self.build_domestic_order_payload(
            symbol=symbol,
            side=side,
            qty=qty,
            order_type=order_type,
        )
        return self._request_order(
            KIS_CASH_ORDER_PATH,
            tr_id=self.domestic_cash_order_tr_id(side),
            payload=payload,
        )

    def cancel_domestic_cash_order(
        self,
        *,
        order_no: str,
        qty: int | None = None,
    ) -> dict:
        if not bool(getattr(self.settings, "kis_enabled", False)):
            raise BrokerNotEnabledError(
                "KIS domestic cash order cancel requires KIS_ENABLED=true."
            )
        payload = self.build_domestic_cancel_payload(order_no=order_no, qty=qty)
        return self._request_order(
            KIS_ORDER_CANCEL_PATH,
            tr_id=self.domestic_cancel_order_tr_id(),
            payload=payload,
        )

    def domestic_cash_order_tr_id(self, side: str) -> str:
        normalized_side = str(side or "").strip().lower()
        if normalized_side not in ("buy", "sell"):
            raise ValueError("KIS domestic cash order side must be buy or sell.")

        env = str(self.settings.kis_env or "").lower()
        is_demo = env in ("paper", "vps", "demo", "mock")
        if normalized_side == "buy":
            return KIS_CASH_BUY_TR_ID_DEMO if is_demo else KIS_CASH_BUY_TR_ID_REAL
        return KIS_CASH_SELL_TR_ID_DEMO if is_demo else KIS_CASH_SELL_TR_ID_REAL

    def domestic_cancel_order_tr_id(self) -> str:
        env = str(self.settings.kis_env or "").lower()
        if env in ("paper", "vps", "demo", "mock"):
            return KIS_ORDER_CANCEL_TR_ID_DEMO
        return KIS_ORDER_CANCEL_TR_ID_REAL

    def build_domestic_order_payload(
        self,
        *,
        symbol: str,
        side: str,
        qty: int,
        order_type: str = "market",
        price: float | None = None,
    ) -> dict[str, str]:
        """Build a KIS domestic cash order payload without submitting it."""
        self.auth_manager.require_configured()

        normalized_order_type = str(order_type or "market").strip().lower()
        if normalized_order_type != "market":
            raise ValueError("Only market KIS domestic order previews are supported.")

        return {
            "CANO": str(self.settings.kis_account_no),
            "ACNT_PRDT_CD": str(self.settings.kis_account_product_code),
            "PDNO": str(symbol).strip(),
            "ORD_DVSN": KIS_MARKET_ORDER_DIVISION,
            "ORD_QTY": str(int(qty)),
            "ORD_UNPR": "0",
        }

    def build_domestic_cancel_payload(
        self,
        *,
        order_no: str,
        qty: int | None = None,
    ) -> dict[str, str]:
        """Build a KIS domestic cash order cancel payload without submitting it."""
        self.auth_manager.require_configured()

        normalized_order_no = str(order_no or "").strip()
        if not normalized_order_no:
            raise ValueError("KIS order number is required for cancel.")

        safe_qty = int(qty) if qty is not None and int(qty) > 0 else 0
        return {
            "CANO": str(self.settings.kis_account_no),
            "ACNT_PRDT_CD": str(self.settings.kis_account_product_code),
            "KRX_FWDG_ORD_ORGNO": "",
            "ORGN_ODNO": normalized_order_no,
            "ORD_DVSN": KIS_MARKET_ORDER_DIVISION,
            "RVSE_CNCL_DVSN_CD": "02",
            "ORD_QTY": str(safe_qty),
            "ORD_UNPR": "0",
            "QTY_ALL_ORD_YN": "Y",
        }

    def _request_balance(self) -> dict:
        from app.services.kis_order_account_scope import kis_client_cache_scope

        scope = kis_client_cache_scope(self)
        auth_settings = getattr(self.auth_manager, "settings", None)
        if any(getattr(auth_settings, field, None) != getattr(self.settings, field, None) for field in (
            "kis_env", "kis_base_url", "kis_app_key", "kis_app_secret", "kis_account_no", "kis_account_product_code",
        )):
            scope = None
        with balance_request_operation():
            compatibility = (KIS_BALANCE_PATH, self._balance_tr_id())
            if scope is not None and display_metadata_requested():
                result, metadata = read_display_snapshot(scope, compatibility, self._read_display_balance)
                capture_display_metadata(metadata)
                if result is None:
                    raise KisApiError("KIS balance unavailable", details=metadata)
                return result
            return share_display_balance(scope, compatibility, self._read_balance_pages)

    def _read_display_balance(self):
        result = self._read_balance_pages()
        positions, summary = result.get("output1"), result.get("output2")
        if (not isinstance(positions, list) or any(not isinstance(row, dict) for row in positions)
                or not _first_dict(summary)):
            raise KisApiError("KIS balance snapshot incomplete", details={"error_type": "incomplete_snapshot"})
        return result

    def _read_balance_pages(self) -> dict:
        params = {
            "CANO": self.settings.kis_account_no,
            "ACNT_PRDT_CD": self.settings.kis_account_product_code,
            "AFHR_FLPR_YN": "N",
            "OFL_YN": "",
            "INQR_DVSN": "02",
            "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N",
            "FNCG_AMT_AUTO_RDPT_YN": "N",
            "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }
        tr_id = self._balance_tr_id()
        first = self.request_get(KIS_BALANCE_PATH, tr_id=tr_id, params=params)
        page = first
        seen = set()
        positions = []
        for _ in range(20):
            flag = page.get("_kis_balance_continuation", "")
            rows = page.get("output1")
            if flag not in {"", "D", "E", "M", "F"}:
                break
            if not seen and flag in {"", "D", "E"}:
                return first
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                break
            positions.extend(rows)
            if flag in {"", "D", "E"}:
                return {**first, "output1": positions}
            cursor = tuple(str(page.get(key) or "").strip() for key in ("ctx_area_fk100", "ctx_area_nk100"))
            if not all(cursor) or cursor in seen or len(seen) == 19:
                break
            seen.add(cursor)
            page = self._request_with_token_retry(
                method="GET", path=KIS_BALANCE_PATH, tr_id=tr_id, continuation="N",
                params={**params, "CTX_AREA_FK100": cursor[0], "CTX_AREA_NK100": cursor[1]},
            )
        raise KisApiError("KIS balance continuation incomplete", details={
            "error_type": "incomplete_snapshot", "tr_id": tr_id, "path": KIS_BALANCE_PATH,
        })

    def _request(
        self,
        method: str,
        path: str,
        *,
        tr_id: str,
        params: dict | None = None,
        payload: dict | None = None,
    ) -> dict:
        return self._request_with_token_retry(
            method=method,
            path=path,
            tr_id=tr_id,
            params=params,
            payload=payload,
            request_kind="read_only",
        )

    def _request_order(
        self,
        path: str,
        *,
        tr_id: str,
        payload: dict | None = None,
    ) -> dict:
        from app.services.kis_order_account_scope import kis_client_cache_scope

        scope = kis_client_cache_scope(self)
        cache = getattr(self, "_account_state_cache", None)
        invalidate_display_balance(scope)
        if cache is not None:
            cache.clear()
        try:
            return self._request_with_token_retry(
                method="POST", path=path, tr_id=tr_id, payload=payload, request_kind="order",
            )
        finally:
            invalidate_display_balance(scope)
            if cache is not None:
                cache.clear()

    def _request_with_token_retry(
        self,
        method: str,
        path: str,
        *,
        tr_id: str,
        params: dict | None = None,
        payload: dict | None = None,
        request_kind: str = "read_only",
        continuation: str = "",
    ) -> dict:
        url = f"{str(self.settings.kis_base_url).rstrip('/')}{path}"
        context = self._request_diagnostics(
            method=method,
            path=path,
            tr_id=tr_id,
            params=params,
            payload=payload,
            request_kind=request_kind,
        )
        balance = method == "GET" and path == KIS_BALANCE_PATH
        private_read = method == "GET" and path in {
            KIS_BALANCE_PATH, KIS_OPEN_ORDERS_PATH, KIS_POSSIBLE_ORDER_PATH, KIS_DAILY_ORDER_EXECUTIONS_PATH,
        }
        if balance:
            from app.services.kis_order_account_scope import kis_client_cache_scope
            scope = kis_client_cache_scope(self)
        rejected_token = None

        def send_request(access_token: str | None = None) -> tuple[dict, int]:
            nonlocal rejected_token
            from app.services.scheduler_task_supervisor import check_scheduler_task_active
            if request_kind == 'read_only':
                check_scheduler_task_active()
            headers = self.build_headers(
                tr_id=tr_id,
                include_auth=True,
                access_token=access_token,
            )
            if access_token is None:
                rejected_token = str(headers.get("authorization") or "").removeprefix("Bearer ")
            if continuation:
                headers["tr_cont"] = continuation
            telemetry = {}
            try:
                from app.services.kis_gpt_shadow_market_data import production_kis_request
                with production_kis_request():
                    if request_kind == 'read_only':
                        from app.services.watchlist_snapshot_policy import check_snapshot_read
                        check_scheduler_task_active()
                        check_snapshot_read(kind="pagination" if continuation else
                                            "token_retry" if access_token is not None else "read")
                    if method == "GET":
                        with (observe_balance_request(
                            scope,
                            token_retry_index=int(access_token is not None),
                            environment=self.settings.kis_env, continuation=bool(continuation),
                        ) if balance else nullcontext({})) as telemetry:
                            try:
                                historical = (path == KIS_INTRADAY_BARS_PATH and
                                    str((params or {}).get('FID_INPUT_DATE_1') or '99999999') <
                                    datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y%m%d'))
                                response = tracked_kis_call(requests.get, url, account='admin',
                                    app_key=self.settings.kis_app_key, environment=self.settings.kis_env,
                                    historical=historical, params=params or {}, headers=headers, timeout=10,
                                    read_interval=getattr(self.settings, "kis_read_only_min_interval_seconds", 1.0),
                                    balance_details=telemetry if balance else None)
                            except requests.RequestException as exc:
                                telemetry["error_type"] = type(exc).__name__
                                raise
                            if balance:
                                telemetry["http_status"] = response.status_code
                                try:
                                    data = response.json()
                                except ValueError:
                                    data = None
                                telemetry.update(safe_balance_response_fields(data, sensitive=[
                                    *_known_sensitive_values(self.settings), headers.get("authorization"),
                                    str(headers.get("authorization") or "").removeprefix("Bearer "),
                                ]))
                        if balance:
                            context.update(telemetry)
                    elif method == "POST":
                        response = tracked_kis_call(
                            requests.post, url, account='admin', app_key=self.settings.kis_app_key,
                            environment=self.settings.kis_env,
                            data=json.dumps(payload or {}),
                            headers=headers,
                            timeout=10,
                        )
                    else:
                        raise ValueError(f"Unsupported KIS request method: {method}")
            except requests.RequestException as exc:
                details = {**context, **telemetry, "error_type": type(exc).__name__}
                raise KisApiError(
                    _format_kis_api_error(
                        "KIS read-only request failed" if request_kind == "read_only" else "KIS order request failed",
                        details,
                    ),
                    details=details,
                ) from exc

            if request_kind == 'read_only':
                check_scheduler_task_active()
            try:
                data = response.json()
            except ValueError as exc:
                if response.status_code < 400:
                    details = {**context, "error_type": "invalid_json"}
                    raise KisApiError(
                        _format_kis_api_error(
                            "KIS read-only response was not valid JSON" if request_kind == "read_only" else "KIS order response was not valid JSON",
                            details,
                        ),
                        details=details,
                    ) from exc
                else:
                    details = {
                        **context,
                        "http_status": response.status_code,
                        "error_type": "invalid_json_on_error",
                    }
                    if not private_read:
                        details["response_text"] = response.text
                    raise KisApiError(
                        _format_kis_api_error(
                            "KIS read-only HTTP failure" if request_kind == "read_only" else "KIS order HTTP failure",
                            details,
                        ),
                        details=details,
                    )

            if not isinstance(data, dict):
                if response.status_code < 400:
                    details = {**context, "error_type": "unexpected_shape"}
                    raise KisApiError(
                        _format_kis_api_error(
                            "KIS read-only response had an unexpected shape" if request_kind == "read_only" else "KIS order response had an unexpected shape",
                            details,
                        ),
                        details=details,
                    )
                else:
                    # For HTTP errors, unexpected shape
                    details = {
                        **context,
                        "http_status": response.status_code,
                        "error_type": "unexpected_shape_on_error",
                    }
                    if not private_read:
                        details["response_text"] = json.dumps(data)
                    raise KisApiError(
                        _format_kis_api_error(
                            "KIS read-only HTTP failure" if request_kind == "read_only" else "KIS order HTTP failure",
                            details,
                        ),
                        details=details,
                    )

            continuation_fields = {
                KIS_BALANCE_PATH: "_kis_balance_continuation",
                KIS_OPEN_ORDERS_PATH: "_kis_open_orders_continuation",
                KIS_DAILY_ORDER_EXECUTIONS_PATH: "_kis_execution_continuation",
            }
            if path in continuation_fields:
                flag = (getattr(response, "headers", None) or {}).get("tr_cont")
                if flag is not None:
                    data = {**data, continuation_fields[path]: str(flag).strip().upper()}
            return data, response.status_code

        response_data, status = send_request()
        if self._is_token_expired_response(response_data):
            response_data, status = self._refresh_and_retry_after_token_expired(
                response_data=response_data,
                status=status,
                send_request=send_request,
                context=context,
                request_kind=request_kind,
                rejected_token=rejected_token,
            )
        elif status >= 400:
            details = {
                **context,
                "http_status": status,
            }
            if private_read:
                details.update(safe_balance_response_fields(response_data, sensitive=[
                    *_known_sensitive_values(self.settings), rejected_token,
                ]))
            else:
                details["response_text"] = json.dumps(response_data)
            raise KisApiError(
                _format_kis_api_error(
                    "KIS read-only HTTP failure" if request_kind == "read_only" else "KIS order HTTP failure",
                    details,
                ),
                details=details,
            )

        rt_cd = str(response_data.get("rt_cd", "0"))
        if rt_cd not in ("0", ""):
            details = {
                **context,
                "rt_cd": response_data.get("rt_cd"),
                "msg_cd": context.get("msg_cd") if balance else response_data.get("msg_cd"),
                "msg1": context.get("msg1") if balance else response_data.get("msg1"),
            }
            # Detect KIS per-second rate limit (EGW00201) and map to structured reason
            msg_cd = str(response_data.get("msg_cd") or "").strip()
            msg1 = str(response_data.get("msg1") or "").strip()
            if (
                msg_cd in {"EGW00201", "EGW00215"}
                or "초당 거래건수" in msg1
                or "허용 가능한 초당 거래건수" in msg1
            ):
                retry_after = float(getattr(self.settings, "kis_read_only_rate_limit_retry_seconds", 1.2) or 1.2)
                details.update(
                    {
                        "kis_rate_limited": True,
                        "reason": "kis_rate_limited",
                        "retry_after_seconds": retry_after,
                        "tr_id": tr_id,
                        "request_kind": request_kind,
                        "path": path,
                    }
                )
            details = self._sanitize_diagnostics(details)
            raise KisApiError(
                _format_kis_api_error(
                    "KIS read-only API failed" if request_kind == "read_only" else "KIS order API failed",
                    details,
                ),
                details=details,
            )

        return response_data

    def _refresh_and_retry_after_token_expired(
        self,
        *,
        response_data: dict,
        status: int,
        send_request,
        context: dict,
        request_kind: str,
        rejected_token=None,
    ) -> tuple[dict, int]:
        allowed, diagnostics = self._token_refresh_guard_diagnostics()
        guard_bypassed = not allowed and request_kind == "read_only"
        balance = context.get("path") == KIS_BALANCE_PATH
        initial_fields = (safe_balance_response_fields(context) if balance else response_data)
        base_details = {
            **context,
            "http_status": status,
            "rt_cd": initial_fields.get("rt_cd"),
            "msg_cd": initial_fields.get("msg_cd"),
            "msg1": initial_fields.get("msg1"),
            "token_expired": True,
            **diagnostics,
            "refresh_guard_bypassed_for_token_expired": guard_bypassed,
        }

        if not allowed and not guard_bypassed:
            details = self._sanitize_diagnostics(
                {
                    **base_details,
                    "refresh_attempted": False,
                }
            )
            raise KisApiError(
                _format_kis_api_error(
                    "KIS token expired, but refresh is blocked by daily token issuance guard.",
                    details,
                ),
                details=details,
            )

        try:
            refresh = self.auth_manager.refresh_access_token_for_expired_api_token
            refreshed_token = (refresh(rejected_token=rejected_token)
                               if isinstance(self.auth_manager, KisAuthManager) else refresh())
        except Exception as exc:
            details = self._sanitize_diagnostics(
                {
                    **base_details,
                    "refresh_attempted": True,
                    "refresh_failed": True,
                    "refresh_error_type": type(exc).__name__,
                    "refresh_error": str(exc),
                }
            )
            raise KisApiError(
                _format_kis_api_error(
                    "KIS token expired and refresh failed.",
                    details,
                ),
                details=details,
            ) from exc

        try:
            retry_data, retry_status = send_request(
                access_token=refreshed_token.token
            )
        except KisApiError as exc:
            details = self._sanitize_diagnostics(
                {
                    **base_details,
                    **exc.details,
                    "refresh_attempted": True,
                    "retry_failed": True,
                }
            )
            raise KisApiError(
                _format_kis_api_error(
                    "KIS token refresh retry failed.",
                    details,
                ),
                details=details,
            ) from exc

        if (
            retry_status >= 400
            or self._is_token_expired_response(retry_data)
            or self._has_failed_rt_cd(retry_data)
        ):
            details = self._sanitize_diagnostics(
                {
                    **base_details,
                    **(context if balance else {}),
                    "http_status": retry_status,
                    "rt_cd": (context if balance else retry_data).get("rt_cd", initial_fields.get("rt_cd")),
                    "msg_cd": (context if balance else retry_data).get("msg_cd", initial_fields.get("msg_cd")),
                    "msg1": (context if balance else retry_data).get("msg1", initial_fields.get("msg1")),
                    "original_msg_cd": initial_fields.get("msg_cd"),
                    "original_msg1": initial_fields.get("msg1"),
                    "refresh_attempted": True,
                    "retry_failed": True,
                }
            )
            raise KisApiError(
                _format_kis_api_error(
                    "KIS token refresh retry failed.",
                    details,
                ),
                details=details,
            )

        return retry_data, retry_status

    def _token_refresh_guard_diagnostics(self) -> tuple[bool, dict]:
        last_issued_at = self.auth_manager.get_latest_access_token_issue_time()
        min_interval = KIS_TOKEN_REFRESH_GUARD_DEFAULT
        now = datetime.now(UTC)

        if last_issued_at is None:
            return False, {
                "last_token_issued_at": None,
                "next_refresh_allowed_at": None,
                "refresh_guard_min_interval_seconds": int(min_interval.total_seconds()),
                "refresh_guard_reason": "missing_issue_timestamp",
            }

        next_allowed = last_issued_at + min_interval
        allowed = now >= next_allowed
        return allowed, {
            "last_token_issued_at": last_issued_at.isoformat(),
            "next_refresh_allowed_at": next_allowed.isoformat(),
            "refresh_guard_min_interval_seconds": int(min_interval.total_seconds()),
            "refresh_guard_reason": "allowed" if allowed else "too_recent",
        }

    def _is_token_expired_response(self, data: dict) -> bool:
        if is_kis_token_expired_response(data):
            return True
        if not isinstance(data, dict):
            return False
        msg_cd = str(data.get("msg_cd") or "").strip()
        msg1 = str(data.get("msg1") or "").strip().lower()
        if msg_cd == "EGW00123":
            return True

        token_expired_signatures = [
            "기간이 만료된 token",
            "만료된 token",
            "token expired",
            "expired token",
            "토큰이 만료",
        ]
        return any(signature in msg1 for signature in token_expired_signatures)

    def _has_failed_rt_cd(self, data: dict) -> bool:
        if not isinstance(data, dict):
            return True
        rt_cd = str(data.get("rt_cd", "0"))
        return rt_cd not in ("0", "")

    def _request_diagnostics(
        self,
        *,
        method: str,
        path: str,
        tr_id: str,
        params: dict | None = None,
        payload: dict | None = None,
        request_kind: str = "read_only",
    ) -> dict:
        env = str(self.settings.kis_env or "").strip() or "unknown"
        return self._sanitize_diagnostics(
            {
                "provider": "kis",
                "environment": env,
                "is_virtual": env.lower() in ("paper", "vps", "demo", "mock"),
                "request_kind": request_kind,
                "method": method,
                "path": path,
                "tr_id": tr_id,
                "params": params or {},
                "payload": payload or {},
            }
        )

    def _sanitize_diagnostics(self, value):
        return sanitize_kis_payload(
            value,
            known_secrets=_known_sensitive_values(self.settings),
        )

    def _balance_tr_id(self) -> str:
        env = str(self.settings.kis_env or "").lower()
        if env in ("paper", "vps", "demo", "mock"):
            return KIS_BALANCE_TR_ID_DEMO
        return KIS_BALANCE_TR_ID_REAL

    def _possible_order_tr_id(self) -> str:
        env = str(self.settings.kis_env or "").lower()
        if env in ("paper", "vps", "demo", "mock"):
            return KIS_POSSIBLE_ORDER_TR_ID_DEMO
        return KIS_POSSIBLE_ORDER_TR_ID_REAL

    def _daily_order_executions_tr_id(self) -> str:
        env = str(self.settings.kis_env or "").lower()
        if env in ("paper", "vps", "demo", "mock"):
            return KIS_DAILY_ORDER_EXECUTIONS_TR_ID_DEMO
        return KIS_DAILY_ORDER_EXECUTIONS_TR_ID_REAL

    def _timestamp_from_output(self, output: dict) -> str | None:
        raw_time = output.get("stck_cntg_hour") or output.get("aspr_acpt_hour")
        if not raw_time:
            return datetime.now(UTC).isoformat()
        value = str(raw_time).zfill(6)
        return f"{value[0:2]}:{value[2:4]}:{value[4:6]}"


def to_float(value, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        text = str(value).strip().replace(",", "")
        if not text:
            return default
        return float(text)
    except (TypeError, ValueError):
        return default


def to_int(value, default: int = 0) -> int:
    return int(to_float(value, float(default)))


def normalize_percent(value) -> float:
    numeric = to_float(value)
    if abs(numeric) > 1:
        return numeric / 100
    return numeric


def normalize_domestic_intraday_bars(
    symbol: str,
    rows: list,
    *,
    trading_date: date,
    limit: int = 600,
) -> list[dict]:
    by_timestamp: dict[str, dict] = {}
    kst = ZoneInfo('Asia/Seoul')
    for row in rows or []:
        item = _as_dict(row)
        source_session_date = first_present(
            item,
            ['stck_bsop_date', 'bsop_date', 'session_date', 'date'],
        )
        session_date = _normalize_kis_date(source_session_date)
        if not session_date:
            continue
        raw_time = first_present(
            item,
            ['stck_cntg_hour', 'cntg_hour', 'time'],
        )
        digits = ''.join(ch for ch in str(raw_time or '') if ch.isdigit())
        if len(digits) < 6:
            continue
        raw_time = digits[-6:]
        try:
            parsed_time = datetime.strptime(raw_time, '%H%M%S').time()
        except ValueError:
            continue
        try:
            source_date = date.fromisoformat(session_date)
        except ValueError:
            continue
        timestamp = datetime.combine(
            source_date,
            parsed_time,
            tzinfo=kst,
        ).isoformat()
        open_price = first_float(item, ['stck_oprc', 'oprc', 'open'])
        high = first_float(item, ['stck_hgpr', 'hgpr', 'high'])
        low = first_float(item, ['stck_lwpr', 'lwpr', 'low'])
        close = first_float(item, ['stck_prpr', 'stck_clpr', 'prpr', 'close'])
        raw_volume = first_present(item, ['cntg_vol', 'acml_vol', 'volume'])
        volume = to_float(raw_volume, -1.0)
        if min(open_price, high, low, close) <= 0 or high < low or volume < 0:
            continue
        by_timestamp[timestamp] = {
            'symbol': str(symbol).strip(),
            'session_date': session_date,
            'time': parsed_time.strftime('%H:%M:%S'),
            'timestamp': timestamp,
            'open': float(open_price),
            'high': float(high),
            'low': float(low),
            'close': float(close),
            'volume': float(max(volume, 0.0)),
            'source_session_date': str(source_session_date).strip(),
            'source_time': str(raw_time).strip(),
        }

    sorted_bars = [by_timestamp[key] for key in sorted(by_timestamp)]
    safe_limit = max(1, int(limit or 600))
    return sorted_bars[-safe_limit:]


def normalize_domestic_daily_bars(
    symbol: str,
    rows: list,
    *,
    limit: int = 120,
) -> list[dict]:
    by_timestamp: dict[str, dict] = {}
    for row in rows or []:
        item = _as_dict(row)
        timestamp = _normalize_kis_date(
            first_present(item, ["stck_bsop_date", "bsop_date", "date", "timestamp"])
        )
        if not timestamp:
            continue

        open_price = first_float(item, ["stck_oprc", "oprc", "open"])
        high = first_float(item, ["stck_hgpr", "hgpr", "high"])
        low = first_float(item, ["stck_lwpr", "lwpr", "low"])
        close = first_float(item, ["stck_clpr", "clpr", "close"])
        volume = first_float(item, ["acml_vol", "cntg_vol", "volume"])

        if open_price <= 0 or high <= 0 or low <= 0 or close <= 0:
            continue

        by_timestamp[timestamp] = {
            "symbol": str(symbol).strip(),
            "timestamp": timestamp,
            "open": float(open_price),
            "high": float(high),
            "low": float(low),
            "close": float(close),
            "volume": float(max(volume, 0.0)),
        }

    sorted_bars = [by_timestamp[key] for key in sorted(by_timestamp)]
    safe_limit = max(1, int(limit or 120))
    return sorted_bars[-safe_limit:]


def normalize_domestic_market_cap_row(
    row,
    *,
    market: str,
    fallback_rank: int,
) -> dict | None:
    item = _as_dict(row)
    symbol = first_present(
        item,
        [
            "mksc_shrn_iscd",
            "stck_shrn_iscd",
            "pdno",
            "symbol",
            "code",
            "isu_cd",
        ],
    )
    normalized_symbol = _normalize_domestic_symbol(symbol)
    if not normalized_symbol:
        return None
    rank = to_int(
        first_present(
            item,
            ["data_rank", "rank", "stck_avls_rank", "avls_rank", "rnum"],
        ),
        fallback_rank,
    )
    return {
        "symbol": normalized_symbol,
        "name": first_present(
            item,
            ["hts_kor_isnm", "prdt_name", "iscd_name", "name", "kor_isnm"],
        ),
        "market": _normalize_domestic_ranking_market(market),
        "market_cap": first_float(
            item,
            ["stck_avls", "market_cap", "mktcap", "avls", "lstn_stcn"],
            default=0.0,
        ),
        "rank": rank if rank > 0 else fallback_rank,
    }


def _normalize_domestic_symbol(value) -> str | None:
    text = str(value or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    if len(digits) > 6:
        digits = digits[-6:]
    return digits.zfill(6)


def _normalize_domestic_ranking_market(value: str) -> str:
    normalized = str(value or "").strip().upper()
    if normalized not in {"KOSPI", "KOSDAQ"}:
        raise ValueError("KIS domestic ranking market must be KOSPI or KOSDAQ.")
    return normalized


def _ranking_market_code(market: str) -> str:
    return "1001" if market == "KOSDAQ" else "0001"


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _normalize_percent_value(value) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    numeric = to_float(value, float("nan"))
    if numeric != numeric:
        return None
    # KIS prdy_ctrt is already expressed as a percentage, not a ratio.
    return numeric


def _previous_close_from_output(output: dict) -> float | None:
    current = to_float(output.get("stck_prpr"))
    baseline = to_float(output.get("stck_sdpr"))
    if baseline > 0:
        return baseline
    raw_change = output.get("prdy_vrss")
    change = to_float(raw_change)
    if current > 0 and raw_change is not None and str(raw_change).strip():
        return current - change
    return None


def _normalize_domestic_market_label(value) -> str | None:
    text = str(value or "").strip().upper()
    if "KOSDAQ" in text or "\ucf54\uc2a4\ub2e5" in text:
        return "KOSDAQ"
    if "KOSPI" in text or "\ucf54\uc2a4\ud53c" in text:
        return "KOSPI"
    return None

def _normalize_kis_date(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    return text


def first_present(item: dict, keys: list[str]):
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


def first_float(item: dict, keys: list[str], default: float = 0.0) -> float:
    value = first_present(item, keys)
    return to_float(value, default)


def _display_position_valuation(item: dict, qty: float) -> dict:
    def amount(*keys):
        for key in keys:
            value = to_float(item.get(key), math.nan)
            if math.isfinite(value):
                return value
        return None

    average = amount("pchs_avg_pric", "avg_prvs")
    cost = amount("pchs_amt", "pchs_amt_smtl_amt")
    if cost is None and average is not None:
        cost = qty * average
    price = amount("prpr", "stck_prpr")
    value = amount("evlu_amt", "scts_evlu_amt")
    if value is None and price is not None:
        value = qty * price
    pnl = amount("evlu_pfls_amt", "evlu_pfls")
    if pnl is None and value is not None and cost is not None:
        pnl = value - cost
    rate = amount("evlu_pfls_rt", "evlu_pfls_erng_rt")
    if rate is not None:
        rate = normalize_percent(rate)
    elif pnl is not None and cost is not None and cost > 0:
        rate = pnl / cost
    return {
        "avg_entry_price": average, "cost_basis": cost, "current_price": price,
        "market_value": value, "unrealized_pl": pnl, "unrealized_plpc": rate,
    }


def optional_first_float(item: dict, keys: list[str]) -> float | None:
    value = first_present(item, keys)
    return None if value is None else to_float(value)


def optional_first_int(item: dict, keys: list[str]) -> int | None:
    value = first_present(item, keys)
    return None if value is None else to_int(value)


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def _first_dict(value) -> dict:
    rows = _as_list(value)
    return _as_dict(rows[0]) if rows else {}


def _safe_raw(response: dict) -> dict:
    return {
        "rt_cd": response.get("rt_cd"),
        "msg_cd": response.get("msg_cd"),
        "has_output": bool(response.get("output")),
    }


def is_kis_token_expired_response(payload: dict) -> bool:
    if not isinstance(payload, dict):
        return False
    msg_cd = str(payload.get("msg_cd") or "").strip()
    msg1 = str(payload.get("msg1") or "").strip().lower()
    if msg_cd == "EGW00123":
        return True

    token_expired_signatures = [
        "\uae30\uac04\uc774 \ub9cc\ub8cc\ub41c token",
        "\ub9cc\ub8cc\ub41c token",
        "token expired",
        "expired token",
    ]
    return any(signature in msg1 for signature in token_expired_signatures)


def _format_kis_api_error(prefix: str, details: dict) -> str:
    parts = []
    for key in ("msg_cd", "msg1", "rt_cd", "http_status", "tr_id", "path"):
        value = details.get(key)
        if value is not None and str(value).strip():
            parts.append(f"{key}={value}")
    return f"{prefix}: {', '.join(parts)}" if parts else prefix


def _safe_client_error(exc: Exception, settings) -> str:
    text = sanitize_kis_text(
        str(exc).strip() or exc.__class__.__name__,
        known_secrets=_known_sensitive_values(settings),
    )
    return f"{exc.__class__.__name__}: {text[:240]}"


def _mask_account_value(value) -> str | None:
    return mask_kis_account_value(value)


def _redact_sensitive_text(value: str, settings) -> str:
    return sanitize_kis_text(
        value,
        known_secrets=_known_sensitive_values(settings),
    )


def _known_sensitive_values(settings) -> list:
    return [
        getattr(settings, "kis_app_key", None),
        getattr(settings, "kis_app_secret", None),
        getattr(settings, "kis_access_token", None),
        getattr(settings, "kis_approval_key", None),
        getattr(settings, "kis_account_no", None),
    ]


def _normalize_side(value) -> str:
    text = str(value or "").strip().lower()
    if text in ("02", "buy", "매수") or "매수" in text:
        return "buy"
    if text in ("01", "sell", "매도") or "매도" in text:
        return "sell"
    return text or "unknown"


def _format_order_time(value) -> str | None:
    if not value:
        return None
    text = str(value).strip().zfill(6)
    if len(text) < 6:
        return str(value)
    return f"{text[0:2]}:{text[2:4]}:{text[4:6]}"
