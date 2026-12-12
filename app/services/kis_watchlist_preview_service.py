from __future__ import annotations

from app.services.scheduler_task_supervisor import check_scheduler_task_active

import json
import logging
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from openai import APIConnectionError, APIError, APITimeoutError, OpenAI

from app.brokers.kis_client import KisClient, to_float
from app.config import get_settings
from app.core.constants import (
    A_TOP5_C_MIN_SCORE,
    AI_WEIGHT,
    DEFAULT_GATE_LEVEL,
    QUANT_WEIGHT,
)
from app.db.models import QuantABObservation, TradeRunLog
from app.services.event_risk_service import EventRiskService
from app.services.entry_timing_quant_service import EntryTimingQuantService
from app.services.reversal_quant_service import ReversalQuantService
from app.services.kis_a_top5_score_gate import (
    apply_a_top5_score_gate,
    finite_score,
)

C_MIN_ENTRY_SCORE = A_TOP5_C_MIN_SCORE
FINAL_ENTRY_MIN_SCORE = 65.0
from app.services.automation_observability import (
    candidate_gpt_quant_observability,
    gpt_result_counts,
)
from app.services.market_regime_trading_context import (
    MarketRegimeTradingContext,
    get_run_market_regime_context,
    market_regime_run,
)
from app.services.market_regime_trading_policy import (
    evaluate_shadow_candidate,
    get_market_regime_shadow_policy,
    market_regime_diagnostics,
    market_regime_observation_fields,
)
from app.services.market_profile_service import MarketProfileService
from app.services.market_data_snapshot_service import MarketDataSnapshotService
from app.services.kr_market_context_service import KrMarketContextService
from app.services.market_session_service import MarketSessionService
from app.services.kis_payload_sanitizer import sanitize_kis_payload
from app.services.profile_universe_service import profile_price_exclusion_reason
from app.services.quant_signal_service import QuantSignalService
from app.services.runtime_setting_service import RuntimeSettingService
from app.services.kis_gpt_shadow_service import (
    SCHEDULED_SCAN_TRIGGERS, ShadowSnapshot, production_gpt_request, schedule_snapshot, shadow_worker,
)
from app.services.kis_shadow_quote import shadow_quote
from app.services.reversal_quant_v3_service import C_SCORE_VERSION
from app.services.kis_gpt_usage import KST, V1_PROMPT_VERSION, V1_SCORE_VERSION, read_pricing, usage_record
from app.services.kis_stop_loss_aware_feature_service import timestamp as shadow_timestamp
from app.services.technical_indicator_service import (
    EMPTY_TECHNICAL_INDICATORS,
    TechnicalIndicatorService,
    indicator_payload_is_quant_ready,
)

KR_PREVIEW_LIMIT = 50
logger = logging.getLogger(__name__)
KR_PREVIEW_TOP_GPT_CANDIDATES = 5
KR_DISABLED_REASONS = ["preview_only", "kr_trading_disabled"]
EMPTY_INDICATORS = dict(EMPTY_TECHNICAL_INDICATORS)
SCOREABLE_INDICATOR_STATUSES = {"ok", "partial"}
KIS_WATCHLIST_OPERATOR_REVIEW_HINT = "review_top_gpt_candidates_in_trading_tab"
KIS_WATCHLIST_NEXT_MANUAL_ACTION_HINT = (
    "Open Trading, run KIS Analyze & Buy, validate manually, then confirm live "
    "only if all safety gates pass."
)

KR_PREVIEW_GPT_MARKET_CONTEXT = """
KR/KIS market risk checklist for market advisory analysis:
- USD/KRW FX risk and KRW weakness, including foreign outflow pressure.
- Previous US market session spillover from S&P 500, Nasdaq, Dow, and US growth sentiment.
- SOX semiconductor sentiment for Samsung Electronics, SK Hynix, equipment, and materials.
- KOSPI/KOSDAQ risk mood, breadth, small-cap pressure, and growth-stock pressure.
- Foreign and institutional investor flow; persistent foreign selling increases entry risk.
- Geopolitical risk including war, Middle East, China/Taiwan, North Korea, sanctions, and shipping lanes.
- Energy and commodity risk including oil, gas, coal, lithium, copper, nickel, and sector impacts.
- Korean political/regulatory risk including short-selling, tax, platform, financial, battery, semiconductor, defense, nuclear, bio, and AI policy.
- Sector fundamental/revenue trend for the symbol's core business.
- Company event risk including earnings shock, guidance cut, capital increase, lawsuit, accounting issue, supply disruption, customer concentration, block sale, and lock-up expiration.
Use these only as risk adjustments. Positive news cannot create a buy signal alone. Negative context may reduce ai_buy_score or add risk_flags/gating_notes. Do not approve real orders.
GPT advisory is not a primary hard-block mechanism. Broad macro, geopolitical, energy, FX, volatility, or risk-off conditions should normally be reflected as graded caution and lower advisory scores, not hard_block_reason. Reserve hard_block_reason for direct, severe, immediate risks such as trading halt, bankruptcy/delisting risk, accounting fraud, severe regulatory action, existential lawsuit, stale/invalid price data, circuit-breaker-level panic, disorderly market, or broker/market infrastructure issues.
"""


@dataclass(frozen=True)
class KisGptPreview:
    gpt_used: bool
    action_hint: str
    gpt_reason: str | None
    warnings: list[str]
    action: str = "hold"
    risk_flags: list[str] | None = None
    gating_notes: list[str] | None = None
    hard_block_reason: str | None = None
    ai_buy_score: float | None = None
    ai_sell_score: float | None = None
    confidence: float | None = None
    gpt_analysis_status: str = "not_run"
    gpt_analysis_reason: str | None = None
    request_usage: dict[str, Any] | None = None
    gpt_completion_reason: str | None = None


class KisWatchlistPreviewService:
    """Read-only, quant-first KR watchlist preview.

    This service never submits orders, never calls the trading service, and
    never asks the risk engine for order approval.
    """

    def __init__(
        self,
        client: KisClient,
        *,
        profile_service: MarketProfileService | None = None,
        session_service: MarketSessionService | None = None,
        gpt_advisor: "KisPreviewGptAdvisor | None" = None,
        indicator_service: TechnicalIndicatorService | None = None,
        quant_signal_service: QuantSignalService | None = None,
        event_risk_service: EventRiskService | None = None,
        market_context_service: KrMarketContextService | None = None,
        market_data_snapshot_service: MarketDataSnapshotService | None = None,
        entry_timing_quant_service: EntryTimingQuantService | None = None,
        reversal_quant_service: ReversalQuantService | None = None,
        db=None,
        limit: int = KR_PREVIEW_LIMIT,
        gpt_candidate_limit: int = KR_PREVIEW_TOP_GPT_CANDIDATES,
    ):
        self.client = client
        self.db = db
        self.profile_service = profile_service or MarketProfileService()
        self.session_service = session_service or MarketSessionService()
        self.gpt_advisor = gpt_advisor or KisPreviewGptAdvisor()
        self.indicator_service = indicator_service or TechnicalIndicatorService()
        self.quant_signal_service = quant_signal_service or QuantSignalService()
        self.event_risk_service = event_risk_service or EventRiskService()
        self.market_context_service = market_context_service or KrMarketContextService(
            kis_client=client,
        )
        self.market_data_snapshot_service = market_data_snapshot_service or MarketDataSnapshotService(
            client,
            daily_cache_ttl_seconds=float(
                getattr(get_settings(), "kis_daily_bars_cache_ttl_seconds", 86400.0)
            ),
        )
        self.entry_timing_quant_service = entry_timing_quant_service or EntryTimingQuantService()
        self.reversal_quant_service = reversal_quant_service or ReversalQuantService()
        self.runtime_setting_service = RuntimeSettingService()
        self.limit = max(1, min(int(limit), KR_PREVIEW_LIMIT))
        self.gpt_candidate_limit = max(
            0,
            min(int(gpt_candidate_limit), KR_PREVIEW_LIMIT),
        )

    @market_regime_run
    def run_preview(
        self,
        *,
        include_gpt: bool = True,
        gate_level: int = DEFAULT_GATE_LEVEL,
        db=None,
        record_run: bool = False,
        trigger_source: str = "manual_kis_preview",
        min_price_krw: float | None = None,
        max_price_krw: float | None = None,
        profile_snapshot_items: list[dict[str, Any]] | None = None,
        profile_snapshot_context: dict[str, Any] | None = None,
        canonical_profile_pipeline: bool = False,
        decision_timestamp: datetime | None = None,
        account_positions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        db = db if db is not None else self.db
        settings = get_settings()
        profile = self.profile_service.get_profile("KR")
        watchlist = self.profile_service.load_watchlist("KR")
        references = self.profile_service.load_reference_sites("KR")
        market_session = self.session_service.get_session_status("KR")
        decision_timestamp = (
            decision_timestamp.astimezone(ZoneInfo("Asia/Seoul"))
            if decision_timestamp is not None
            else datetime.now(ZoneInfo("Asia/Seoul"))
        )
        snapshot_clock = getattr(self.market_data_snapshot_service, "now_provider", None)
        scan_started_at = (shadow_timestamp(snapshot_clock()) if callable(snapshot_clock) else None)
        scan_started_at = scan_started_at or datetime.now(ZoneInfo("Asia/Seoul"))
        market_regime_context = get_run_market_regime_context(db, decision_timestamp)
        preview_started = time.perf_counter()
        self.market_data_snapshot_service.reset_run_stats()
        session_warnings = self._session_warnings(market_session)
        canonical_profile_pipeline = bool(
            canonical_profile_pipeline and profile_snapshot_items is not None
        )
        if profile_snapshot_items is not None:
            configured_symbols = [
                {
                    **dict(raw),
                    "snapshot_rank": (
                        raw.get("snapshot_rank")
                        or raw.get("rank")
                        or raw.get("quant_rank")
                    ),
                }
                for raw in profile_snapshot_items[: self.limit]
                if isinstance(raw, dict) and raw.get("symbol")
            ]
        else:
            configured_symbols = watchlist["symbols"][: self.limit]
        profile_snapshot_selected_symbols = (
            _candidate_symbols(profile_snapshot_items[: self.limit])
            if canonical_profile_pipeline and isinstance(profile_snapshot_items, list)
            else []
        )
        runtime_input_symbols = _candidate_symbols(configured_symbols)
        runtime_settings = self._runtime_settings(db)
        selection_mode = str(runtime_settings.get("quant_selection_mode") or "A_ONLY").strip().upper()
        active_c_mode = selection_mode == "A_TOP5_C_GPT"
        profile_snapshot_context = dict(profile_snapshot_context or {})
        schedule_profile = profile_snapshot_context.pop("_effective_schedule_profile", None)
        worker = shadow_worker() if include_gpt and active_c_mode and db is not None else None
        v2_schedule = None
        if worker is not None:
            try:
                if schedule_profile is None and trigger_source == "manual_kis_preview":
                    from app.services.automation_profile_service import AutomationProfileService
                    schedule_profile = AutomationProfileService().get_active_profile(db, now=decision_timestamp)
                if schedule_profile and schedule_profile.get("id") and schedule_profile.get("status") == "active":
                    v2_schedule = schedule_snapshot(
                        schedule_profile, decision_timestamp, profile_snapshot_context.get("scheduler_slot"),
                        self.session_service.get_session_status("KR", now=decision_timestamp),
                        user_scheduled=(account_positions is not None and schedule_profile.get("owner_user_id") is not None),
                    )
            except Exception:
                logger.exception("Could not snapshot effective Schedule for KIS GPT shadow")
        max_open_positions = max(1, _safe_int(runtime_settings.get("max_open_positions"), 3))
        per_slot_new_entry_limit = max(
            0,
            _safe_int(runtime_settings.get("per_slot_new_entry_limit"), 1),
        )
        if account_positions is not None:
            held_positions = [_normalize_kis_position({**item,
                'qty': item.get('quantity', item.get('qty')),
                'avg_entry_price': item.get('avg_price', item.get('avg_entry_price'))})
                for item in account_positions if isinstance(item, dict)]
            held_positions = [item for item in held_positions if item and item['qty'] > 0]
            position_warnings = []
        elif (profile_snapshot_context or {}).get('owner_user_id') is not None:
            # User analysis must never read the administrator's account.
            held_positions, position_warnings = [], ['user_position_context_not_supplied']
        else:
            held_positions, position_warnings = self._load_held_positions(settings)
        managed_positions = held_positions[:max_open_positions]
        held_symbols = [position["symbol"] for position in held_positions]
        managed_symbols = [position["symbol"] for position in managed_positions]

        quant_items = []
        quote_snapshots: dict[str, dict[str, Any]] = {}
        market_snapshots: dict[str, dict[str, Any]] = {}
        profile_exclusion_counts: dict[str, int] = {}
        profile_filtered_symbols: set[str] = set()
        effective_max_candidate_price = to_float(
            (profile_snapshot_context or {}).get("effective_max_candidate_price")
        )
        if canonical_profile_pipeline and effective_max_candidate_price > 0:
            max_price_krw = (
                min(max_price_krw, effective_max_candidate_price)
                if max_price_krw is not None and max_price_krw > 0
                else effective_max_candidate_price
            )
        data_collection_ms = 0.0
        for raw in configured_symbols:
            check_scheduler_task_active()
            raw_symbol = self.profile_service.normalize_symbol(raw.get("symbol"), "KR")
            read_started = time.perf_counter()
            market_snapshot = self.market_data_snapshot_service.snapshot(
                raw_symbol,
                daily_limit=120,
            )
            data_collection_ms += (time.perf_counter() - read_started) * 1000
            market_snapshots[raw_symbol] = market_snapshot
            item = self._preview_symbol(
                raw,
                gate_level=gate_level,
                market_session=market_session,
                session_warnings=session_warnings,
                reference_sources=references.get("sources") or [],
                include_gpt=False,
                db=db,
                market_data_snapshot=market_snapshot,
            )
            item["snapshot_rank"] = (
                raw.get("snapshot_rank")
                or raw.get("rank")
                or raw.get("quant_rank")
            )
            symbol = str(item.get("symbol") or "").strip().upper()
            if symbol:
                quote_snapshots[symbol] = item
            reason = profile_price_exclusion_reason(
                item.get('current_price'),
                min_price_krw=min_price_krw,
                max_price_krw=max_price_krw,
            )
            if reason is not None:
                symbol = str(item.get('symbol') or '').strip().upper()
                if symbol not in profile_filtered_symbols:
                    profile_filtered_symbols.add(symbol)
                    profile_exclusion_counts[reason] = (
                        profile_exclusion_counts.get(reason, 0) + 1
                    )
                continue
            quant_items.append(item)

        market_context = self.market_context_service.snapshot(
            db=db,
            symbols=configured_symbols,
            quote_snapshots=quote_snapshots,
        )
        market_context_summary = self.market_context_service.summary(market_context)
        ranking_started = time.perf_counter()
        quant_ranked_candidates = self._rank_quant_candidates(quant_items)
        a_ranking_ms = (time.perf_counter() - ranking_started) * 1000
        runtime_quant_ranked_candidates = list(quant_ranked_candidates)
        for runtime_rank, item in enumerate(runtime_quant_ranked_candidates, start=1):
            item["runtime_quant_rank"] = runtime_rank
            item["runtime_quant_buy_score"] = item.get("quant_buy_score")
            item["runtime_quant_sell_score"] = item.get("quant_sell_score")
        unaffordable_runtime_candidates = [
            normalize_symbol_identity(item.get("symbol"))
            for item in runtime_quant_ranked_candidates
            if effective_max_candidate_price > 0
            and to_float(item.get("current_price") or item.get("price")) > effective_max_candidate_price
        ]
        if canonical_profile_pipeline:
            assert set(runtime_input_symbols) == set(profile_snapshot_selected_symbols), (
                "runtime input symbols must equal profile snapshot selected symbols"
            )
            assert len(runtime_quant_ranked_candidates) <= len(profile_snapshot_selected_symbols), (
                "runtime quant candidate count must not exceed snapshot selected count"
            )
            assert not unaffordable_runtime_candidates, (
                "unaffordable symbols reached runtime quant candidates"
            )
        a_quant_scan_finished = time.perf_counter()
        gpt_target_symbols = []
        if include_gpt and self.gpt_candidate_limit > 0:
            gpt_target_symbols = [
                str(item.get("symbol"))
                for item in runtime_quant_ranked_candidates[: self.gpt_candidate_limit]
                if item.get("symbol")
            ]
        gpt_initial_target_symbols = list(gpt_target_symbols)
        gpt_completed_symbols: list[str] = []
        gpt_failed_symbols: list[str] = []
        gpt_replacement_count = 0
        gpt_target_rank_by_symbol: dict[str, int] = {}

        items_by_symbol = {
            str(item.get("symbol") or ""): item
            for item in quant_items
            if item.get("symbol")
        }
        intraday_snapshots_by_symbol: dict[str, dict[str, Any]] = {}
        shadow_b_result = self._run_shadow_b(
            quant_ranked_candidates=quant_ranked_candidates,
            market_snapshots=market_snapshots,
            items_by_symbol=items_by_symbol,
            runtime_settings=runtime_settings,
            decision_timestamp=decision_timestamp,
            market_session=market_session,
            intraday_snapshots_by_symbol=intraday_snapshots_by_symbol,
        )
        b_shadow_scan_finished = time.perf_counter()
        runtime_a_top5 = quant_ranked_candidates[:5]
        shadow_run_key = None
        v2_status = None
        if v2_schedule and v2_schedule["gpt_v2_shadow_enabled"] and quant_ranked_candidates:
            shadow_run_key = f"kis_ab_v3_{uuid.uuid4().hex}"
            try:
                freeze_wall = shadow_timestamp(snapshot_clock()) if callable(snapshot_clock) else None
                freeze_wall = freeze_wall or datetime.now(ZoneInfo("Asia/Seoul"))
                # A supplied historical as-of remains pinned. Wall times from a
                # later replay cannot become evidence for that analysis.
                live_capture = 0 <= (scan_started_at - decision_timestamp).total_seconds() <= 60
                shadow_cutoff = freeze_wall if live_capture and freeze_wall >= scan_started_at else decision_timestamp
                if shadow_cutoff != decision_timestamp:
                    v2_schedule = schedule_snapshot(
                        schedule_profile, shadow_cutoff, profile_snapshot_context.get("scheduler_slot"),
                        self.session_service.get_session_status("KR", now=shadow_cutoff),
                        user_scheduled=v2_schedule["stop_loss_monitoring_mode"] == "profile_slots",
                    )
                shared = self._gpt_shadow_snapshot(
                    shadow_run_key, v2_schedule, runtime_a_top5, market_snapshots,
                    intraday_snapshots_by_symbol, market_context_summary, market_regime_diagnostics(market_regime_context),
                    decision_timestamp, preview_started, a_quant_scan_finished,
                    cutoff=shadow_cutoff, scan_started_at=scan_started_at, freeze_wall=freeze_wall,
                    data_collection_ms=data_collection_ms, a_ranking_ms=a_ranking_ms, trigger_source=trigger_source,
                    live_capture=live_capture and shadow_cutoff == freeze_wall,
                )
                v2_status = "pending" if worker.submit(shared, db.get_bind()) else "skipped_capacity"
            except Exception:
                v2_status = "failed"
                logger.exception("Could not enqueue KIS GPT shadow observations")

        def disclosures_for(symbol):
            disclosures = self.market_context_service.get_disclosures(
                symbol, as_of=market_context.get("as_of"), limit=5,
            )
            if v2_status == "pending":
                try:
                    worker.publish_disclosures(shadow_run_key, symbol, disclosures)
                except Exception:
                    logger.exception("Could not share KIS disclosure context with the shadow worker")
            return disclosures

        shadow_c_result = self._run_shadow_c(
            quant_ranked_candidates=quant_ranked_candidates,
            market_snapshots=market_snapshots,
            items_by_symbol=items_by_symbol,
            intraday_snapshots_by_symbol=intraday_snapshots_by_symbol,
            decision_timestamp=decision_timestamp,
        )
        c_shadow_scan_finished = time.perf_counter()
        if active_c_mode:
            active_c_candidates = []
            for a_rank, item in enumerate(runtime_quant_ranked_candidates[:5], start=1):
                item["quant_a_score"] = item.get("quant_buy_score")
                item["quant_a_rank"] = a_rank
                item["selected_by_a_top5"] = True
                c = item.get("shadow_c") if isinstance(item.get("shadow_c"), dict) else {}
                c_score = finite_score(c.get("reversal_score_c"))
                c_status = str(c.get("c_status") or "unavailable")

                c_ready = c_status == "analyzed" and c_score is not None
                c_passed = c_ready and c_score >= C_MIN_ENTRY_SCORE


                item["quant_c_score"] = c_score
                item["quant_c_status"] = c_status
                item["quant_c_threshold"] = C_MIN_ENTRY_SCORE
                item["quant_c_gate_passed"] = bool(c_passed)
                item["entry_quant_score"] = c_score if c_passed else None
                if not c_ready:
                    item["action"] = "hold"
                    item["reason"] = "c_quant_unavailable"
                    item["block_reason"] = "c_quant_unavailable"
                elif not c_passed:
                    item["action"] = "hold"
                    item["reason"] = "c_score_below_threshold"
                    item["block_reason"] = "c_score_below_threshold"
                if c_passed:
                    active_c_candidates.append(item)
            runtime_quant_ranked_candidates = active_c_candidates
            gpt_target_symbols = [
                str(item.get("symbol"))
                for item in runtime_quant_ranked_candidates
                if item.get("symbol")
            ]

        gpt_used = False
        gpt_reuse_count = 0
        gpt_started = time.perf_counter()
        raw_by_symbol = {
            self.profile_service.normalize_symbol(raw.get("symbol"), "KR"): raw
            for raw in configured_symbols
            if isinstance(raw, dict) and raw.get("symbol")
        }
        if canonical_profile_pipeline:
            queue = list(runtime_quant_ranked_candidates[: self.gpt_candidate_limit])
            attempt_rank = 0
            while queue:
                check_scheduler_task_active()
                runtime_item = queue.pop(0)
                symbol = str(runtime_item.get("symbol") or "").strip().upper()
                if not symbol:
                    continue
                attempt_rank += 1
                gpt_target_rank_by_symbol[symbol] = attempt_rank
                raw = raw_by_symbol.get(symbol) or runtime_item
                item = self._preview_symbol(
                    raw,
                    gate_level=gate_level,
                    market_session=market_session,
                    session_warnings=session_warnings,
                    reference_sources=references.get("sources") or [],
                    include_gpt=True,
                    db=db,
                    market_context=market_context,
                    market_data_snapshot=market_snapshots.get(symbol),
                    disclosure_context=disclosures_for(symbol),
                )
                item["snapshot_rank"] = (
                    raw.get("snapshot_rank")
                    or raw.get("rank")
                    or raw.get("quant_rank")
                )
                item["runtime_quant_rank"] = runtime_item.get("runtime_quant_rank")
                item["runtime_quant_buy_score"] = runtime_item.get("quant_buy_score")
                item["runtime_quant_sell_score"] = runtime_item.get("quant_sell_score")
                if active_c_mode:
                    item["quant_a_score"] = runtime_item.get("quant_a_score")
                    item["quant_a_rank"] = runtime_item.get("quant_a_rank")
                    item["selected_by_a_top5"] = True
                    item["quant_c_score"] = runtime_item.get("quant_c_score")
                    item["quant_c_status"] = runtime_item.get("quant_c_status")
                    item["quant_c_threshold"] = C_MIN_ENTRY_SCORE
                    item["quant_c_gate_passed"] = bool(
                        item.get("quant_c_status") == "analyzed"
                        and finite_score(item.get("quant_c_score")) is not None
                        and finite_score(item.get("quant_c_score")) >= C_MIN_ENTRY_SCORE
                    )
                    item["entry_quant_score"] = runtime_item.get("entry_quant_score")
                    item["final_buy_score"] = self._blend_score(item["entry_quant_score"], item.get("ai_buy_score"))
                    item["final_entry_score"] = item["final_buy_score"]
                    item["final_entry_threshold"] = FINAL_ENTRY_MIN_SCORE
                    item["final_entry_gate_passed"] = bool(item["final_buy_score"] is not None and item["final_buy_score"] >= FINAL_ENTRY_MIN_SCORE)
                    if not item["final_entry_gate_passed"]:
                        item["action"] = "hold"
                        item["reason"] = "final_score_below_threshold"
                        item["block_reason"] = "final_score_below_threshold"
                    item["score"] = item["final_buy_score"]
                    _apply_a_top5_candidate_score_gate(item)

                item["gpt_target_rank"] = attempt_rank
                if market_snapshots.get(symbol) is not None:
                    gpt_reuse_count += 1
                completed = (
                    str(item.get("gpt_analysis_status") or "").strip().lower()
                    == "completed"
                    and bool(item.get("gpt_used"))
                    and _score_or_none(item.get("ai_buy_score")) is not None
                    and _score_or_none(item.get("ai_sell_score")) is not None
                )
                if completed:
                    gpt_completed_symbols.append(symbol)
                    gpt_used = True
                else:
                    if str(item.get("gpt_analysis_status") or "").strip().lower() == "completed":
                        item["gpt_analysis_status"] = "failed"
                        item["gpt_completion_reason"] = "gpt_missing_required_scores"
                        item["gpt_analysis_reason"] = (
                            item.get("gpt_analysis_reason")
                            or "GPT scores were incomplete."
                        )
                    gpt_failed_symbols.append(symbol)
                shadow_b = items_by_symbol.get(symbol, {}).get("shadow_b")
                if isinstance(shadow_b, dict):
                    item["shadow_b"] = shadow_b
                shadow_c = items_by_symbol.get(symbol, {}).get("shadow_c")
                if isinstance(shadow_c, dict):
                    item["shadow_c"] = shadow_c
                items_by_symbol[symbol] = item
            gpt_target_symbols = [
                symbol
                for symbol, _rank in sorted(
                    gpt_target_rank_by_symbol.items(),
                    key=lambda pair: pair[1],
                )
            ]
            # A quant-only or failed GPT row is audit data, never a canonical
            # final candidate. Its quant score remains observable but its
            # final score/rank are intentionally empty.
            for item in items_by_symbol.values():
                if not isinstance(item, dict):
                    continue
                symbol = str(item.get("symbol") or "").strip().upper()
                if symbol not in gpt_completed_symbols:
                    item["final_buy_score"] = None
                    item["final_sell_score"] = None
                    item["final_entry_score"] = None
                    item["score"] = None
                item["final_rank"] = None
                item["final_selected"] = False
            quant_ranked_candidates = [
                items_by_symbol.get(str(item.get("symbol") or "").strip().upper(), item)
                for item in runtime_quant_ranked_candidates
                if str(item.get("symbol") or "").strip().upper() in items_by_symbol
            ]
        else:
            for raw in configured_symbols:
                symbol = self.profile_service.normalize_symbol(raw.get("symbol"), "KR")
                if symbol not in gpt_target_symbols:
                    continue
                item = self._preview_symbol(
                    raw,
                    gate_level=gate_level,
                    market_session=market_session,
                    session_warnings=session_warnings,
                    reference_sources=references.get("sources") or [],
                    include_gpt=True,
                    db=db,
                    market_context=market_context,
                    market_data_snapshot=market_snapshots.get(symbol),
                    disclosure_context=disclosures_for(symbol),
                )
                if market_snapshots.get(symbol) is not None:
                    gpt_reuse_count += 1
                gpt_used = gpt_used or bool(item.get("gpt_used"))
                shadow_b = items_by_symbol.get(symbol, {}).get("shadow_b")
                if isinstance(shadow_b, dict):
                    item["shadow_b"] = shadow_b
                shadow_c = items_by_symbol.get(symbol, {}).get("shadow_c")
                if isinstance(shadow_c, dict):
                    item["shadow_c"] = shadow_c
                if active_c_mode:
                    active_item = next((row for row in runtime_quant_ranked_candidates if str(row.get("symbol")) == symbol), {})
                    item["quant_a_score"] = active_item.get("quant_a_score")
                    item["quant_a_rank"] = active_item.get("quant_a_rank")
                    item["selected_by_a_top5"] = True
                    item["quant_c_score"] = active_item.get("quant_c_score")
                    item["quant_c_status"] = active_item.get("quant_c_status", "unavailable")
                    item["quant_c_threshold"] = C_MIN_ENTRY_SCORE
                    item["quant_c_gate_passed"] = bool(
                        item.get("quant_c_status") == "analyzed"
                        and finite_score(item.get("quant_c_score")) is not None
                        and finite_score(item.get("quant_c_score")) >= C_MIN_ENTRY_SCORE
                    )
                    item["entry_quant_score"] = active_item.get("entry_quant_score")
                    item["final_buy_score"] = self._blend_score(item["entry_quant_score"], item.get("ai_buy_score"))
                    item["final_entry_score"] = item["final_buy_score"]
                    item["final_entry_threshold"] = FINAL_ENTRY_MIN_SCORE
                    item["final_entry_gate_passed"] = bool(item["final_buy_score"] is not None and item["final_buy_score"] >= FINAL_ENTRY_MIN_SCORE)
                    item["score"] = item["final_buy_score"]
                    if not item["final_entry_gate_passed"]:
                        item["reason"] = "final_score_below_threshold"
                        item["block_reason"] = "final_score_below_threshold"
                    _apply_a_top5_candidate_score_gate(item)
                items_by_symbol[symbol] = item
            gpt_completed_symbols = [
                str(item.get("symbol"))
                for item in items_by_symbol.values()
                if isinstance(item, dict)
                and str(item.get("gpt_analysis_status") or "").lower() == "completed"
                and bool(item.get("gpt_used"))
            ]
            gpt_failed_symbols = [
                str(item.get("symbol"))
                for item in items_by_symbol.values()
                if isinstance(item, dict)
                and str(item.get("gpt_analysis_status") or "").lower() == "failed"
            ]
        gpt_finished = time.perf_counter()

        items = [
            items_by_symbol[self.profile_service.normalize_symbol(raw.get("symbol"), "KR")]
            for raw in configured_symbols
            if self.profile_service.normalize_symbol(raw.get("symbol"), "KR")
            in items_by_symbol
        ]
        gpt_analyzed_symbols = [
            str(item.get("symbol"))
            for item in items
            if item.get("gpt_used") and item.get("symbol")
        ]
        gpt_target_symbol_set = set(gpt_target_symbols)
        quant_only_symbols = [
            str(item.get("symbol"))
            for item in items
            if item.get("symbol") and str(item.get("symbol")) not in gpt_target_symbol_set
        ]

        if canonical_profile_pipeline:
            final_ranked_candidates = self._rank_final_candidates([
                item
                for item in items
                if (
                    str(item.get("gpt_analysis_status") or "").strip().lower()
                    == "completed"
                    and bool(item.get("gpt_used"))
                    and _score_or_none(item.get("ai_buy_score")) is not None
                    and _score_or_none(item.get("ai_sell_score")) is not None
                    and (
                        not active_c_mode
                        or item.get("a_top5_score_gate_passed") is True
                    )
                )
            ])
            if active_c_mode:
                for item in final_ranked_candidates:
                    score = _score_or_none(item.get("final_entry_score"))
                    item["final_entry_threshold"] = FINAL_ENTRY_MIN_SCORE
                    item["final_entry_gate_passed"] = bool(score is not None and score >= FINAL_ENTRY_MIN_SCORE)
                final_ranked_candidates = [item for item in final_ranked_candidates if item.get("final_entry_gate_passed")]
            for final_rank, item in enumerate(final_ranked_candidates, start=1):
                item["final_rank"] = final_rank
                item["final_selected"] = final_rank == 1
            completed_symbols = {
                normalize_symbol_identity(symbol)
                for symbol in gpt_completed_symbols
            }
            final_symbols = {
                normalize_symbol_identity(item.get("symbol"))
                for item in final_ranked_candidates
                if item.get("final_rank") is not None
            }
            if active_c_mode:
                assert final_symbols <= completed_symbols
            else:
                assert completed_symbols == final_symbols
            if final_ranked_candidates:
                assert sum(
                    bool(item.get("final_selected"))
                    for item in final_ranked_candidates
                ) == 1
                assert final_ranked_candidates[0].get("final_selected") is True
            runtime_quant_symbols = set(
                _candidate_symbols(runtime_quant_ranked_candidates)
            )
            runtime_top5_symbols = set(
                _candidate_symbols(
                    runtime_quant_ranked_candidates[: self.gpt_candidate_limit]
                )
            )
            assert runtime_quant_symbols <= set(runtime_input_symbols)
            assert runtime_top5_symbols <= runtime_quant_symbols
            assert {
                normalize_symbol_identity(symbol)
                for symbol in gpt_target_symbols
            } <= runtime_top5_symbols
            assert {
                normalize_symbol_identity(symbol)
                for symbol in gpt_completed_symbols
            } <= {
                normalize_symbol_identity(symbol)
                for symbol in gpt_target_symbols
            }
            assert {
                normalize_symbol_identity(item.get("symbol"))
                for item in final_ranked_candidates
                if item.get("symbol")
            } <= {
                normalize_symbol_identity(symbol)
                for symbol in gpt_completed_symbols
            }
            quant_candidates = quant_ranked_candidates
            researched_candidates = list(final_ranked_candidates)
        else:
            if active_c_mode:
                final_ranked_candidates = self._rank_final_candidates([
                    item
                    for item in items
                    if item.get("selected_by_a_top5")
                    and item.get("quant_c_gate_passed")
                    and str(item.get("gpt_analysis_status") or "").lower() == "completed"
                    and bool(item.get("gpt_used"))
                    and _score_or_none(item.get("ai_buy_score")) is not None
                    and _score_or_none(item.get("ai_sell_score")) is not None
                    and item.get("a_top5_score_gate_passed") is True
                    and _score_or_none(item.get("final_entry_score")) is not None
                    and _score_or_none(item.get("final_entry_score")) >= FINAL_ENTRY_MIN_SCORE
                ])
                for final_rank, item in enumerate(final_ranked_candidates, start=1):
                    item["final_rank"] = final_rank
                    item["final_selected"] = final_rank == 1
            else:
                final_ranked_candidates = self._rank_final_candidates(items)
            quant_candidates = self._rank_quant_candidates(items)
            researched_candidates = [
                item
                for item in final_ranked_candidates
                if item.get("gpt_used") and item.get("quant_buy_score") is not None
            ]
        final_best_candidate = (
            final_ranked_candidates[0]
            if final_ranked_candidates
            and self._candidate_score(final_ranked_candidates[0]) is not None
            else None
        )
        second_final_candidate = (
            final_ranked_candidates[1]
            if final_best_candidate is not None
            and len(final_ranked_candidates) > 1
            and self._candidate_score(final_ranked_candidates[1]) is not None
            else None
        )
        best_score = self._candidate_score(final_best_candidate)
        second_score = self._candidate_score(second_final_candidate)
        final_score_gap = (
            round(float(best_score) - float(second_score), 2)
            if best_score is not None and second_score is not None
            else (0.0 if best_score is not None else None)
        )
        tied_final_candidates = (
            [
                {"symbol": item.get("symbol"), "final_entry_score": self._candidate_score(item)}
                for item in final_ranked_candidates
                if self._candidate_score(item) == best_score
            ]
            if best_score is not None
            else []
        )
        near_tied_candidates = (
            [
                {"symbol": item.get("symbol"), "final_entry_score": self._candidate_score(item)}
                for item in final_ranked_candidates
                if self._candidate_score(item) is not None
                and abs(float(best_score) - float(self._candidate_score(item))) <= 1.0
            ]
            if best_score is not None
            else []
        )
        tie_breaker_applied = len(tied_final_candidates) > 1 or len(near_tied_candidates) > 1
        item_by_symbol = {str(item.get("symbol", "")): item for item in items}
        entry_candidate_item = None
        entry_candidate_symbol = None
        entry_evaluated = False
        entry_skip_reason = None
        if position_warnings:
            entry_skip_reason = "kis_positions_unavailable"
        elif len(held_positions) >= max_open_positions:
            entry_skip_reason = "max_open_positions_reached"
        elif per_slot_new_entry_limit <= 0:
            entry_skip_reason = "per_slot_new_entry_limit_reached"
        else:
            held_symbol_set = set(held_symbols)
            for item in final_ranked_candidates:
                symbol = str(item.get("symbol") or "")
                if symbol and symbol not in held_symbol_set:
                    entry_candidate_item = item
                    entry_candidate_symbol = symbol
                    entry_evaluated = True
                    break
            if entry_candidate_symbol is None:
                entry_skip_reason = "no_non_held_entry_candidate"

        portfolio_preview_items = [
            self._portfolio_preview_item(
                item_by_symbol.get(position["symbol"]),
                symbol=position["symbol"],
                mode="position_management_preview",
                symbol_role="held_position",
                allowed_actions=["hold", "sell"],
                position=position,
            )
            for position in managed_positions
        ]
        if entry_candidate_item is not None:
            portfolio_preview_items.append(
                self._portfolio_preview_item(
                    entry_candidate_item,
                    symbol=entry_candidate_symbol,
                    mode="entry_scan_preview",
                    symbol_role="watchlist_candidate",
                    allowed_actions=["hold", "buy"],
                    position=None,
                )
            )

        portfolio_event_risk = (
            entry_candidate_item.get("event_risk")
            if entry_candidate_item is not None
            else (final_best_candidate.get("event_risk") if final_best_candidate is not None else None)
        )
        portfolio_risk_flags = _dedupe(
            ["kr_trading_disabled", "preview_only"]
            + _string_list(entry_candidate_item.get("risk_flags") if entry_candidate_item else None)
        )
        portfolio_gating_notes = _dedupe(
            ["KIS scheduler portfolio concept is preview-only; no real order submitted."]
            + _string_list(entry_candidate_item.get("gating_notes") if entry_candidate_item else None)
        )
        operator_summary = self._build_operator_summary(
            items=items,
            final_ranked_candidates=final_ranked_candidates,
            final_best_candidate=final_best_candidate,
            gpt_target_symbols=gpt_target_symbols,
        )
        gpt_counts = gpt_result_counts(
            [item for item in items if isinstance(item, dict)]
        )
        snapshot_stats = self.market_data_snapshot_service.stats()
        performance = {
            "scan_total_ms": round((time.perf_counter() - preview_started) * 1000.0, 2),
            "a_quant_scan_ms": round((a_quant_scan_finished - preview_started) * 1000.0, 2),
            "b_shadow_scan_ms": round((b_shadow_scan_finished - a_quant_scan_finished) * 1000.0, 2),
            "c_shadow_scan_ms": round((c_shadow_scan_finished - b_shadow_scan_finished) * 1000.0, 2),
            "gpt_total_ms": round((gpt_finished - gpt_started) * 1000.0, 2),
            "final_ranking_ms": round((time.perf_counter() - gpt_finished) * 1000.0, 2),
            "price_request_count": snapshot_stats["price_request_count"],
            "daily_bars_request_count": snapshot_stats["daily_bars_request_count"],
            "intraday_request_count": snapshot_stats["intraday_request_count"],
            "intraday_http_request_count": snapshot_stats["intraday_http_request_count"],
            "intraday_page_count": snapshot_stats["intraday_page_count"],
            "daily_cache_hit_count": snapshot_stats["daily_cache_hit_count"],
            "daily_cache_miss_count": snapshot_stats["daily_cache_miss_count"],
            "kis_read_request_count": (
                snapshot_stats["price_request_count"]
                + snapshot_stats["daily_bars_request_count"]
                + snapshot_stats["intraday_request_count"]
            ),
            "top5_snapshot_reuse_count": gpt_reuse_count,
        }
        quant_ranked_summary = [
            {
                "rank": rank,
                "symbol": item.get("symbol"),
                "quant_buy_score": item.get("quant_buy_score"),
                "quant_sell_score": item.get("quant_sell_score"),
                "final_entry_score": item.get("final_entry_score"),
            }
            for rank, item in enumerate(quant_ranked_candidates, start=1)
        ]
        if v2_schedule is not None:
            performance.update(
                parallel_execution_enabled=v2_status == "pending",
                c_v1_ms=performance["c_shadow_scan_ms"],
                gpt_v1_ms=performance["gpt_total_ms"],
                v1_decision_ready_ms=round((time.perf_counter() - preview_started) * 1000, 2),
                shadow_capacity_skip_count=int(v2_status == "skipped_capacity"),
            )
        quant_experiment = {
            "selection_mode": str(runtime_settings.get("quant_selection_mode") or "A_ONLY"),
            "authoritative_variant": "A",
            "shadow_variant": "B",
            "shadow_b_enabled": shadow_b_result["enabled"],
            "shadow_b_candidate_limit": shadow_b_result["candidate_limit"],
            "shadow_b_analyzed_count": shadow_b_result["analyzed_count"],
            "shadow_b_partial_count": shadow_b_result["partial_count"],
            "shadow_b_stale_count": shadow_b_result["stale_count"],
            "shadow_b_failed_count": shadow_b_result["failed_count"],
            "shadow_b_disabled_reason": shadow_b_result.get("disabled_reason"),
            "a_top_symbols": shadow_b_result["a_top_symbols"],
            "b_shadow_ranked_symbols": shadow_b_result["b_shadow_ranked_symbols"],
            "b_would_change_top_candidate": shadow_b_result["b_would_change_top_candidate"],
            "shadow_c_enabled": shadow_c_result["enabled"],
            "c_candidate_limit": shadow_c_result["candidate_limit"],
            "c_analyzed_count": shadow_c_result["analyzed_count"],
            "c_partial_count": shadow_c_result["partial_count"],
            "c_failed_count": shadow_c_result["failed_count"],
            "c_stale_count": shadow_c_result["stale_count"],
            "c_disabled_reason": shadow_c_result.get("disabled_reason"),
            "c_shadow_ranked_symbols": shadow_c_result["c_shadow_ranked_symbols"],
            "c_would_change_top_candidate": shadow_c_result["c_would_change_top_candidate"],
            "decision_slot": decision_timestamp.isoformat(),
            "performance": performance,
        }

        trade_result = {
            "action": "hold",
            "risk_approved": False,
            "approved_by_risk": False,
            "order_id": None,
            "reason": "kr_trading_disabled",
            "risk_flags": ["kr_trading_disabled", "preview_only"],
            "gating_notes": [
                "Shared risk schema applied for preview; KIS trading is disabled."
            ],
        }

        payload = {
            "market": "KR",
            "provider": "kis",
            "gate_level": gate_level,
            "currency": profile.currency,
            "timezone": profile.timezone,
            "dry_run": True,
            "preview_only": True,
            "trading_enabled": False,
            "gpt_analysis_included": gpt_used,
            "watchlist_source": watchlist.get("watchlist_file"),
            "canonical_profile_pipeline": canonical_profile_pipeline,
            "profile_snapshot": profile_snapshot_context or {},
            "snapshot_id": (profile_snapshot_context or {}).get("id"),
            "scheduler_slot": (profile_snapshot_context or {}).get("scheduler_slot"),
            "snapshot_source_count": (profile_snapshot_context or {}).get("source_count"),
            "snapshot_eligible_count": (profile_snapshot_context or {}).get("eligible_count"),
            "snapshot_selected_count": (profile_snapshot_context or {}).get("selected_count"),
            "profile_snapshot_selected_symbols": profile_snapshot_selected_symbols,
            "runtime_input_symbols": runtime_input_symbols,
            "runtime_quant_candidate_symbols": [
                normalize_symbol_identity(item.get("symbol"))
                for item in runtime_quant_ranked_candidates
                if item.get("symbol")
            ],
            "unaffordable_runtime_candidates": unaffordable_runtime_candidates,
            "watchlist_file": watchlist.get("watchlist_file"),
            "reference_sites_file": references.get("reference_sites_file"),
            "configured_symbol_count": len(configured_symbols),
            "analyzed_symbol_count": len(items),
            "quant_scanned_symbol_count": len(quant_items),
            "profile_eligible_symbol_count": len(quant_items),
            "profile_price_filtered_count": len(profile_filtered_symbols),
            "profile_exclusion_counts": profile_exclusion_counts,
            "quant_scored_count": sum(
                1
                for item in quant_items
                if item.get("quant_buy_score") is not None
            ),
            "gpt_target_symbols": gpt_target_symbols,
            "gpt_requested_count": len(gpt_initial_target_symbols),
            "gpt_attempted_count": len(gpt_target_symbols),
            "gpt_attempted_symbols": list(gpt_target_symbols),
            "gpt_initial_target_symbols": gpt_initial_target_symbols,
            "gpt_completed_symbols": gpt_completed_symbols,
            "gpt_failed_symbols": gpt_failed_symbols,
            "gpt_replacement_count": gpt_replacement_count,
            "runtime_quant_candidate_count": len(runtime_quant_ranked_candidates),
            "runtime_quant_top5_symbols": [
                str(item.get("symbol"))
                for item in runtime_quant_ranked_candidates[: self.gpt_candidate_limit]
                if item.get("symbol")
            ],
            "gpt_top5_candidates": [
                item for item in final_ranked_candidates[: self.gpt_candidate_limit]
            ] if canonical_profile_pipeline else [],
            "gpt_target_count": len(gpt_initial_target_symbols),
            "gpt_analyzed_symbol_count": len(gpt_analyzed_symbols),
            **gpt_counts,
            "quant_only_symbols": quant_only_symbols,
            "max_watchlist_size": self.limit,
            "watchlist": items,
            "quant_candidates_count": len(quant_candidates),
            "researched_candidates_count": len(researched_candidates),
            "final_best_candidate": final_best_candidate,
            "second_final_candidate": second_final_candidate,
            "tied_final_candidates": tied_final_candidates,
            "near_tied_candidates": near_tied_candidates,
            "tie_breaker_applied": tie_breaker_applied,
            "final_candidate_selection_reason": (
                "KR preview ranked by grounded KIS OHLCV scores; trading disabled."
                if final_best_candidate is not None
                else "KR preview only; trading disabled."
            ),
            "best_score": best_score,
            "final_score_gap": final_score_gap,
            "min_entry_score": settings.watchlist_min_entry_score if best_score is not None else None,
            "min_score_gap": settings.watchlist_min_score_gap if best_score is not None else None,
            "should_trade": False,
            "triggered_symbol": None,
            "trigger_block_reason": "kr_trading_disabled",
            "managed_symbols": managed_symbols,
            "held_symbols": held_symbols,
            "open_symbols": held_symbols,
            "held_positions": held_positions,
            "managed_positions": managed_positions,
            "held_position_count": len(held_positions),
            "open_position_count": len(held_positions),
            "max_open_positions": max_open_positions,
            "entry_candidate_symbol": entry_candidate_symbol,
            "entry_evaluated": entry_evaluated,
            "entry_skip_reason": entry_skip_reason,
            "event_risk": portfolio_event_risk,
            "risk_flags": portfolio_risk_flags,
            "gating_notes": portfolio_gating_notes,
            "child_runs": portfolio_preview_items,
            "portfolio_preview_items": portfolio_preview_items,
            "final_entry_ready": False,
            "final_action_hint": "watch",
            "action": "hold",
            "order_id": None,
            "real_order_submitted": False,
            "broker_submit_called": False,
            "manual_submit_called": False,
            "operator_summary": operator_summary,
            "result": "preview_only",
            "reason": "kr_trading_disabled",
            "trade_result": trade_result,
            "market_context": market_context,
            "market_context_summary": market_context_summary,
            "market_context_as_of": market_context.get("as_of"),
            "market_session": self._public_session(market_session),
            "warnings": _dedupe(KR_DISABLED_REASONS + session_warnings + position_warnings + _string_list(market_context.get("warnings"))),
            "top_quant_candidates": quant_candidates,
            "quant_ranked_candidates": quant_ranked_summary,
            "quant_experiment": quant_experiment,
            "performance": performance,
            "researched_candidates": researched_candidates,
            "final_ranked_candidates": final_ranked_candidates,
            "items": items,
            "count": len(items),
        }
        payload.update(market_regime_diagnostics(market_regime_context))
        if shadow_run_key:
            payload["gpt_shadow"] = {
                "run_key": shadow_run_key, "status": v2_status, "shadow_only": True,
                "c_score_version": C_SCORE_VERSION,
                "failure_reason": {"skipped_capacity": "shadow_run_capacity_or_storage_unavailable",
                                   "failed": "shadow_worker_enqueue_failed"}.get(v2_status),
                "effective_schedule_snapshot": v2_schedule,
                "a_top_symbols": [item["symbol"] for item in runtime_a_top5],
                "runtime_a_rank_captured_at": shadow_cutoff.isoformat() if v2_status != "failed" else None,
                "v2_completion_is_independent": True,
            }
        if record_run and db is not None:
            run = _record_preview_run(
                db,
                payload=payload,
                gate_level=gate_level,
                trigger_source=trigger_source,
                market_regime_context=market_regime_context,
            )
            payload["run"] = _serialize_preview_run(run)
        elif db is not None:
            _record_quant_ab_observations(
                db,
                payload=payload,
                gate_level=gate_level,
                trigger_source=trigger_source,
                market_regime_context=market_regime_context,
            )
        from app.services.automation_run_diagnostics import record_preview
        record_preview(payload)
        return payload

    @staticmethod
    def _gpt_shadow_snapshot(run_key, schedule, candidates, quotes, intraday, market_context,
                             market_regime, decision, started, a_finished, *, cutoff=None,
                             scan_started_at=None, freeze_wall=None, data_collection_ms=None, a_ranking_ms=None,
                             trigger_source=None, live_capture=False):
        cutoff = cutoff or decision
        snapshot_started = time.perf_counter()
        slot = schedule.get("scheduler_slot")
        scheduled_slot = shadow_timestamp(f"{decision.date()}T{slot}") if slot else None
        frozen_candidates = []
        for rank, item in enumerate(candidates, 1):
            symbol = item["symbol"]
            quote_snapshot = quotes.get(symbol, {})
            quote = quote_snapshot.get("quote") or {}
            provenance = shadow_quote(quote_snapshot, schedule, cutoff)
            minute = intraday.get(symbol, {})
            frozen_candidates.append({
                "symbol": symbol, "name": quote.get("name"),
                "name_source": "kis_quote" if quote.get("name") else None,
                "a_rank": rank, "a_score": item.get("quant_buy_score"),
                "price": item.get("current_price"), "proposed_entry_price": item.get("entry_price"),
                "captured_at": quote_snapshot.get("captured_at"), **provenance,
                "daily_received_at": quote_snapshot.get("daily_received_at"),
                "minute_received_at": (minute.get("metadata") or {}).get("received_at"),
                "minute_observed": bool(minute),
                "daily_observed": bool(quote_snapshot.get("daily_received_at")),
                "minute_observed": bool(minute),
                "daily_observed": bool(quote_snapshot.get("daily_received_at")),
                "daily_source": quote_snapshot.get("daily_bars_source"),
                "daily_price_basis": quote_snapshot.get("daily_price_basis"),
                "known_daily_adjusted": bool(quote_snapshot.get("daily_received_at")
                                             and quote_snapshot.get("daily_price_basis") == "kis_adjusted"),
                "bid": quote.get("bid") if provenance["quote_timestamp_verified"] else None,
                "ask": quote.get("ask") if provenance["quote_timestamp_verified"] else None,
                "daily": quote_snapshot.get("daily_bars") or [],
                "minute": minute.get("shadow_bars", minute.get("bars")) or [],
            })
        frozen_at = time.perf_counter()
        content = json.dumps({
            "schedule": schedule, "candidates": frozen_candidates, "market_context": market_context,
            "trigger_source": trigger_source, "live_capture": live_capture,
            "runtime_a_rank_source": "scheduled_runtime_top_five"
            if trigger_source in SCHEDULED_SCAN_TRIGGERS and scheduled_slot else "runtime_top_five",
            "market_regime": market_regime,
            "timing": {"scheduled_slot_at": scheduled_slot.isoformat() if scheduled_slot else None,
                       "scan_started_at": scan_started_at.isoformat() if scan_started_at else None,
                       "production_decision_at": decision.isoformat(), "shadow_decision_at": cutoff.isoformat(),
                       "candidate_feature_cutoff": cutoff.isoformat(),
                       "snapshot_frozen_at": freeze_wall.isoformat() if freeze_wall else None},
            "performance": {"shared_snapshot_ms": round((frozen_at - started) * 1000, 2),
                            "production_data_collection_ms": round(data_collection_ms, 2)
                                if data_collection_ms is not None else None,
                            "a_ranking_ms": round(a_ranking_ms, 2) if a_ranking_ms is not None else None,
                            "snapshot_construction_ms": round((frozen_at - snapshot_started) * 1000, 2),
                            "a_quant_scan_ms": round((a_finished - started) * 1000, 2)},
        }, ensure_ascii=False, default=str)
        return ShadowSnapshot(run_key, cutoff, started, frozen_at, content)

    def _run_shadow_b(
        self,
        *,
        quant_ranked_candidates: list[dict[str, Any]],
        market_snapshots: dict[str, dict[str, Any]],
        items_by_symbol: dict[str, dict[str, Any]],
        runtime_settings: dict[str, Any],
        decision_timestamp: datetime,
        market_session: dict[str, Any] | None = None,
        intraday_snapshots_by_symbol: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        enabled = bool(runtime_settings.get('quant_shadow_b_enabled', True))
        candidate_limit = min(
            10,
            max(1, _safe_int(runtime_settings.get('quant_shadow_b_candidate_limit'), 10)),
        )
        result = {
            'enabled': enabled,
            'candidate_limit': candidate_limit,
            'analyzed_count': 0,
            'partial_count': 0,
            'stale_count': 0,
            'failed_count': 0,
            'a_top_symbols': [
                str(item.get('symbol'))
                for item in quant_ranked_candidates[:candidate_limit]
                if item.get('symbol')
            ],
            'b_shadow_ranked_symbols': [],
            'b_would_change_top_candidate': False,
        }
        if not enabled:
            return result

        if not bool(getattr(get_settings(), "kis_enabled", False)):
            for a_rank, item in enumerate(quant_ranked_candidates[:candidate_limit], start=1):
                symbol = str(item.get("symbol") or "").strip().upper()
                shadow = _empty_shadow_b_result(
                    reason="B shadow read path is disabled with KIS.",
                )
                shadow["b_status"] = "failed_soft"
                shadow["a_rank"] = a_rank
                item["shadow_b"] = shadow
                items_by_symbol[symbol] = item
            result["failed_count"] = len(quant_ranked_candidates[:candidate_limit])
            result["disabled_reason"] = "kis_disabled"
            return result

        shadow_ranked: list[tuple[dict[str, Any], float, int]] = []
        for a_rank, item in enumerate(quant_ranked_candidates[:candidate_limit], start=1):
            symbol = str(item.get('symbol') or '').strip().upper()
            snapshot = market_snapshots.get(symbol) or {}
            try:
                intraday_bars, intraday_metadata = self.market_data_snapshot_service.get_intraday_bars(
                    symbol,
                    as_of=decision_timestamp,
                    limit=600,
                    reference_current_price=item.get('current_price'),
                    previous_close=item.get('previous_close'),
                    regular_open=str((market_session or {}).get('regular_open') or '09:00'),
                    regular_close=str(
                        (market_session or {}).get('effective_close')
                        or (market_session or {}).get('regular_close')
                        or '15:30'
                    ),
                    **({"include_shadow_rows": True}
                       if intraday_snapshots_by_symbol is not None
                       and isinstance(self.market_data_snapshot_service, MarketDataSnapshotService) else {}),
                )
                shadow_rows = intraday_metadata.pop('_shadow_rows', intraday_bars)
                if intraday_snapshots_by_symbol is not None:
                    intraday_snapshots_by_symbol[symbol] = {
                        'bars': intraday_bars,
                        'shadow_bars': shadow_rows,
                        'metadata': intraday_metadata,
                    }
                if intraday_metadata.get('validation_status') == 'stale_intraday':
                    b_result = _empty_shadow_b_result(
                        reason='B shadow intraday snapshot is stale or invalid.',
                        stale=True,
                    )
                    b_result['intraday_snapshot_metadata'] = intraday_metadata
                    b_result['b_status'] = 'stale_intraday'
                    result['stale_count'] += 1
                else:
                    b_result = self.entry_timing_quant_service.score(
                        current_price=item.get('current_price'),
                        daily_bars=snapshot.get('daily_bars') or [],
                        intraday_bars=intraday_bars,
                        decision_timestamp=decision_timestamp,
                    )
                    b_result['intraday_snapshot_metadata'] = intraday_metadata
                    is_partial = (
                        intraday_metadata.get('validation_status') == 'partial'
                        or _safe_float(b_result.get('data_quality_b'), 0.0) < 1.0
                        or any(
                            _safe_int(count, 0) < 2
                            for count in (b_result.get('timeframe_bar_counts') or {}).values()
                        )
                    )
                    b_result['b_status'] = 'partial' if is_partial else 'analyzed'
                    if is_partial:
                        result['partial_count'] += 1
                    else:
                        result['analyzed_count'] += 1
                    shadow_ranked.append((item, float(b_result.get('entry_score_b') or 0.0), a_rank))
            except Exception as exc:
                b_result = _empty_shadow_b_result(
                    reason='B shadow analysis failed softly.',
                    error=_safe_error(exc),
                )
                b_result['b_status'] = 'failed_soft'
                result['failed_count'] += 1
            b_result['a_rank'] = a_rank
            item['shadow_b'] = b_result
            items_by_symbol[symbol] = item

        shadow_ranked.sort(key=lambda value: (-value[1], -_safe_float(value[0].get('quant_buy_score'), 0.0), value[2]))
        for b_rank, (item, _score, _a_rank) in enumerate(shadow_ranked, start=1):
            shadow = item.get('shadow_b') or {}
            shadow['b_rank_within_shadow_pool'] = b_rank
            item['shadow_b'] = shadow
        result['b_shadow_ranked_symbols'] = [
            str(item.get('symbol')) for item, _score, _rank in shadow_ranked
        ]
        a_top = result['a_top_symbols'][0] if result['a_top_symbols'] else None
        b_top = result['b_shadow_ranked_symbols'][0] if result['b_shadow_ranked_symbols'] else None
        result['b_would_change_top_candidate'] = bool(a_top and b_top and a_top != b_top)
        return result

    def _run_shadow_c(
        self,
        *,
        quant_ranked_candidates: list[dict[str, Any]],
        market_snapshots: dict[str, dict[str, Any]],
        items_by_symbol: dict[str, dict[str, Any]],
        intraday_snapshots_by_symbol: dict[str, dict[str, Any]],
        decision_timestamp: datetime,
    ) -> dict[str, Any]:
        candidates = quant_ranked_candidates[:5]
        result = {
            'enabled': True, 'candidate_limit': 5, 'analyzed_count': 0,
            'partial_count': 0, 'failed_count': 0, 'stale_count': 0,
            'c_shadow_ranked_symbols': [], 'c_would_change_top_candidate': False,
        }
        try:
            kis_enabled = bool(getattr(get_settings(), 'kis_enabled', False))
            disabled_reason = 'kis_disabled'
        except Exception:
            kis_enabled = False
            disabled_reason = 'runtime_settings_unavailable'
        if not kis_enabled:
            for a_rank, item in enumerate(candidates, start=1):
                symbol = str(item.get('symbol') or '').strip().upper()
                shadow = _empty_shadow_c_result(reason='C shadow read path is disabled with KIS.')
                shadow['c_status'] = 'failed_soft'
                shadow['a_rank'] = a_rank
                item['shadow_c'] = shadow
                items_by_symbol[symbol] = item
            result['failed_count'] = len(candidates)
            result['disabled_reason'] = disabled_reason
            return result

        ranked = []
        for a_rank, item in enumerate(candidates, start=1):
            symbol = str(item.get('symbol') or '').strip().upper()
            snapshot = market_snapshots.get(symbol) or {}
            shared = intraday_snapshots_by_symbol.get(symbol) or {}
            metadata = shared.get('metadata') or {}
            try:
                if metadata.get('validation_status') == 'stale_intraday':
                    shadow = _empty_shadow_c_result(reason='C shared intraday snapshot is stale.')
                    shadow['c_status'] = 'stale_intraday'
                    shadow['intraday_snapshot_metadata'] = metadata
                    result['stale_count'] += 1
                else:
                    shadow = self.reversal_quant_service.score(
                        current_price=item.get('current_price'),
                        daily_bars=snapshot.get('daily_bars') or [],
                        intraday_bars=shared.get('bars') or [],
                        decision_timestamp=decision_timestamp,
                    )
                    shadow['intraday_snapshot_metadata'] = metadata
                    counts = shadow.get('timeframe_bar_counts') or {}
                    partial = (
                        metadata.get('validation_status') != 'ok'
                        or _safe_float(shadow.get('data_quality_c'), 0.0) < 1.0
                        or _safe_int(counts.get('15m'), 0) < 2
                        or _safe_int(counts.get('30m'), 0) < 2
                    )
                    shadow['c_status'] = 'partial' if partial else 'analyzed'
                    result['partial_count' if partial else 'analyzed_count'] += 1
                    ranked.append((item, float(shadow.get('reversal_score_c') or 0.0), a_rank))
            except Exception as exc:
                shadow = _empty_shadow_c_result(
                    reason='C shadow analysis failed softly.', error=_safe_error(exc)
                )
                shadow['c_status'] = 'failed_soft'
                result['failed_count'] += 1
            shadow['a_rank'] = a_rank
            item['shadow_c'] = shadow
            items_by_symbol[symbol] = item

        ranked.sort(key=lambda row: (-row[1], -_safe_float(row[0].get('quant_buy_score'), 0.0), row[2]))
        for c_rank, (item, _score, _a_rank) in enumerate(ranked, start=1):
            item['shadow_c']['c_rank_within_shadow_pool'] = c_rank
        result['c_shadow_ranked_symbols'] = [str(row[0].get('symbol')) for row in ranked]
        a_top = str(candidates[0].get('symbol')) if candidates else None
        c_top = result['c_shadow_ranked_symbols'][0] if result['c_shadow_ranked_symbols'] else None
        result['c_would_change_top_candidate'] = bool(a_top and c_top and a_top != c_top)
        return result

    def _runtime_settings(self, db) -> dict[str, Any]:
        try:
            if db is not None:
                return self.runtime_setting_service.get_settings_read_only(db)
        except Exception:
            pass
        return self.runtime_setting_service._defaults()

    def _load_held_positions(self, settings) -> tuple[list[dict[str, Any]], list[str]]:
        if not bool(getattr(settings, "kis_enabled", False)):
            return [], ["kis_positions_unavailable"]
        if not getattr(settings, "kis_account_no", None):
            return [], ["kis_positions_unavailable"]
        try:
            raw_positions = self.client.list_positions()
        except Exception:
            return [], ["kis_positions_unavailable"]

        positions = []
        for raw in raw_positions:
            position = _normalize_kis_position(raw)
            if position and _safe_float(position.get("qty"), 0.0) > 0:
                positions.append(position)
        positions.sort(key=lambda item: str(item.get("symbol") or ""))
        return positions, []

    def _portfolio_preview_item(
        self,
        item: dict[str, Any] | None,
        *,
        symbol: str | None,
        mode: str,
        symbol_role: str,
        allowed_actions: list[str],
        position: dict[str, Any] | None,
    ) -> dict[str, Any]:
        normalized_symbol = self.profile_service.normalize_symbol(symbol, "KR")
        payload = dict(item or {})
        if not payload:
            payload = {
                "symbol": normalized_symbol,
                "name": (position or {}).get("name"),
                "current_price": (position or {}).get("current_price"),
                "currency": "KRW",
                "score": None,
                "final_entry_score": None,
                "entry_ready": False,
                "trade_allowed": False,
                "approved_by_risk": False,
                "action": "hold",
                "action_hint": "watch",
                "risk_flags": ["kr_trading_disabled", "preview_only"],
                "gating_notes": [
                    "KIS held-position management preview only; no real order submitted."
                ],
                "block_reason": "kr_trading_disabled",
                "block_reasons": list(KR_DISABLED_REASONS),
                "warnings": list(KR_DISABLED_REASONS),
                "event_risk": _empty_event_risk(symbol=normalized_symbol, market="KR"),
            }

        payload.update(
            {
                "symbol": normalized_symbol,
                "mode": mode,
                "symbol_role": symbol_role,
                "allowed_actions": allowed_actions,
                "position": position,
                "preview_only": True,
                "dry_run": True,
                "trading_enabled": False,
                "order_id": None,
                "real_order_submitted": False,
                "broker_submit_called": False,
                "manual_submit_called": False,
            }
        )
        payload["risk_flags"] = _dedupe(
            _string_list(payload.get("risk_flags")) + ["kr_trading_disabled", "preview_only"]
        )
        payload["gating_notes"] = _dedupe(
            _string_list(payload.get("gating_notes"))
            + ["KIS portfolio management is preview-only; no real order submitted."]
        )
        return payload

    def _build_operator_summary(
        self,
        *,
        items: list[dict[str, Any]],
        final_ranked_candidates: list[dict[str, Any]],
        final_best_candidate: dict[str, Any] | None,
        gpt_target_symbols: list[str],
    ) -> dict[str, Any]:
        rank_by_symbol = {
            str(item.get("symbol") or ""): index + 1
            for index, item in enumerate(final_ranked_candidates)
            if item.get("symbol")
        }
        item_by_symbol = {
            str(item.get("symbol") or ""): item
            for item in items
            if item.get("symbol")
        }
        top_source_items = [
            item_by_symbol[symbol]
            for symbol in gpt_target_symbols
            if symbol in item_by_symbol
        ]
        top_gpt_candidates = [
            self._operator_candidate_summary(
                item,
                rank=rank_by_symbol.get(str(item.get("symbol") or ""), index + 1),
            )
            for index, item in enumerate(top_source_items)
        ]
        completed_count = _gpt_status_count(items, "completed")
        failed_count = _gpt_status_count(items, "failed")
        not_run_count = _gpt_status_count(items, "not_run")
        top_risk_flags = _dedupe(
            [
                value
                for item in top_source_items
                for value in _string_list(item.get("risk_flags"))
            ]
        )[:8]
        top_gating_notes = _dedupe(
            [
                value
                for item in top_source_items
                for value in _string_list(item.get("gating_notes"))
            ]
        )[:8]
        best_candidate = (
            self._operator_candidate_summary(
                final_best_candidate,
                rank=rank_by_symbol.get(
                    str(final_best_candidate.get("symbol") or ""),
                    1,
                ),
            )
            if final_best_candidate is not None
            else None
        )

        return {
            "mode": "kis_watchlist_gpt_operator_summary",
            "preview_only": True,
            "trading_enabled": False,
            "real_order_submitted": False,
            "broker_submit_called": False,
            "manual_submit_called": False,
            "completed_gpt_count": completed_count,
            "not_run_count": not_run_count,
            "failed_count": failed_count,
            "top_gpt_candidates": top_gpt_candidates,
            "best_candidate": best_candidate,
            "top_risk_flags": top_risk_flags,
            "top_gating_notes": top_gating_notes,
            "conservative_decision_summary": _operator_decision_summary(
                completed_count=completed_count,
                failed_count=failed_count,
                final_best_candidate=final_best_candidate,
            ),
            "next_manual_action_hint": KIS_WATCHLIST_OPERATOR_REVIEW_HINT,
        }

    @staticmethod
    def _operator_candidate_summary(
        item: dict[str, Any],
        *,
        rank: int,
    ) -> dict[str, Any]:
        return {
            "rank": rank,
            "symbol": item.get("symbol"),
            "name": item.get("name"),
            "gpt_analysis_status": item.get("gpt_analysis_status") or "not_run",
            "gpt_used": bool(item.get("gpt_used")),
            "quant_buy_score": item.get("quant_buy_score"),
            "quant_sell_score": item.get("quant_sell_score"),
            "ai_buy_score": item.get("ai_buy_score"),
            "ai_sell_score": item.get("ai_sell_score"),
            "final_buy_score": item.get("final_buy_score"),
            "final_sell_score": item.get("final_sell_score"),
            "confidence": item.get("confidence"),
            "action_hint": item.get("action_hint") or "watch",
            "main_risk_flags": _string_list(item.get("risk_flags"))[:4],
            "short_reason": _candidate_short_reason(item),
            "why_hold": item.get("why_hold"),
            "why_not_buy": _string_list(item.get("why_not_buy")),
            "next_manual_action_hint": item.get("next_manual_action_hint")
            or KIS_WATCHLIST_NEXT_MANUAL_ACTION_HINT,
        }

    def _preview_symbol(
        self,
        raw: dict[str, Any],
        *,
        gate_level: int,
        market_session: dict[str, Any],
        session_warnings: list[str],
        reference_sources: list[dict[str, Any]],
        include_gpt: bool,
        db,
        market_context: dict[str, Any] | None = None,
        market_data_snapshot: dict[str, Any] | None = None,
        disclosure_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        symbol = self.profile_service.normalize_symbol(raw.get("symbol"), "KR")
        name = str(raw.get("name") or "")
        listing_market = str(raw.get("market") or "KR")
        listing_market_label = str(raw.get("market_label") or "")
        warnings = _dedupe(KR_DISABLED_REASONS + session_warnings)
        block_reasons = list(KR_DISABLED_REASONS)
        risk_flags = ["kr_trading_disabled", "preview_only"]
        gating_notes = [
            "Shared signal/risk vocabulary is used for KR preview.",
            "KR preview uses the shared signal/risk vocabulary but trading is disabled.",
            "No real KIS order submitted.",
        ]
        current_price: float | None = None
        previous_close: float | None = None
        price_error: str | None = None
        market_data_snapshot = market_data_snapshot or self.market_data_snapshot_service.snapshot(
            symbol,
            daily_limit=120,
        )
        price_error = market_data_snapshot.get("quote_error")
        price = market_data_snapshot.get("quote") or {}
        try:
            current_price = to_float(price.get("current_price"))
            previous_close = price.get("previous_close")
            if not name:
                name = str(price.get("name") or "")
            if current_price <= 0:
                current_price = None
                warnings.append("current_price_unavailable")
                block_reasons.append("current_price_unavailable")
        except Exception as exc:
            warnings.append("current_price_unavailable")
            block_reasons.append("current_price_unavailable")
            price_error = _safe_error(exc)

        bars: list[dict[str, Any]] = list(market_data_snapshot.get("daily_bars") or [])
        bar_error: str | None = market_data_snapshot.get("daily_error")
        if bar_error:
            warnings.append("ohlcv_unavailable")

        indicator_result = self.indicator_service.calculate(
            bars,
            current_price=current_price,
        )
        indicator_status = str(indicator_result.get("indicator_status") or "price_only")
        indicator_payload = dict(
            indicator_result.get("indicator_payload") or EMPTY_INDICATORS
        )
        bar_count = int(indicator_result.get("bar_count") or 0)
        if current_price is None and indicator_status == "price_only":
            indicator_status = "insufficient_data"

        can_score = (
            indicator_status in SCOREABLE_INDICATOR_STATUSES
            and indicator_payload_is_quant_ready(indicator_payload)
        )
        if indicator_status in SCOREABLE_INDICATOR_STATUSES and not can_score:
            indicator_status = "insufficient_data"
        quant_buy_score: float | None = None
        quant_sell_score: float | None = None
        quant_reason: str | None = None
        quant_notes: list[str] = []

        if can_score:
            quant = self.quant_signal_service.score(
                indicator_payload,
                gate_level=gate_level,
            )
            quant_buy_score = _score_or_none(quant.get("quant_buy_score"))
            quant_sell_score = _score_or_none(quant.get("quant_sell_score"))
            quant_reason = str(quant.get("quant_reason") or "").strip() or None
            quant_notes = _string_list(quant.get("quant_notes"))
            gating_notes.append("KIS OHLCV indicators were used for quant scoring.")
            gating_notes.extend(quant_notes)

        block_reason = "kr_trading_disabled" if can_score else "insufficient_indicator_data"
        if current_price is None and not can_score:
            block_reason = "current_price_unavailable"
        if block_reason not in block_reasons:
            block_reasons.append(block_reason)

        event_risk = self._event_risk_for_symbol(
            db,
            symbol=symbol,
            market_session=market_session,
        )
        warnings.extend(_string_list(event_risk.get("warnings")))
        if event_risk.get("has_near_event"):
            risk_flags.append("structured_event_risk")
            gating_notes.append("Structured earnings-event risk is advisory only for KR preview.")
            if event_risk.get("entry_blocked"):
                risk_flags.append("event_risk_entry_block")
                block_reasons.append("near_earnings_event")
                gating_notes.append("Upcoming earnings event blocks new entries under the event-risk policy.")
            elif _safe_float(event_risk.get("position_size_multiplier"), 1.0) < 1.0:
                risk_flags.append("event_risk_position_size_reduced")
                gating_notes.append("Upcoming earnings event reduces hypothetical entry size.")

        gpt = KisGptPreview(
            gpt_used=False,
            action_hint="watch",
            gpt_reason=None,
            warnings=[],
            gpt_analysis_status="not_run",
            gpt_analysis_reason="Only top KIS watchlist candidates receive GPT analysis.",
        )
        gpt_analysis_status = "not_run"
        gpt_analysis_reason: str | None = (
            "Only top KIS watchlist candidates receive GPT analysis."
        )
        if include_gpt:
            try:
                gpt = self.gpt_advisor.analyze(
                    symbol=symbol,
                    name=name,
                    current_price=current_price,
                    indicator_status=indicator_status,
                    indicator_payload=indicator_payload if can_score else dict(EMPTY_INDICATORS),
                    market_session=market_session,
                    reference_sources=reference_sources,
                    event_context=event_risk if event_risk.get("has_near_event") else None,
                    market_context=market_context,
                    disclosure_context=disclosure_context,
                    execution_context={
                        "preview_only": True,
                        "trading_enabled": False,
                        "kr_trading_disabled": True,
                        "broker_submit_permission": False,
                    },
                )
                gpt = self._ensure_korean_gpt_preview(
                    gpt,
                    indicator_status=indicator_status,
                    indicator_payload=indicator_payload,
                    market_session=market_session,
                )
                warnings.extend(gpt.warnings)
                if "gpt_unavailable" in gpt.warnings:
                    risk_flags.append("gpt_unavailable")
                if gpt.risk_flags:
                    risk_flags.extend(gpt.risk_flags)
                if gpt.gating_notes:
                    gating_notes.extend(gpt.gating_notes)
                if gpt.gpt_used:
                    gpt_analysis_status = "completed"
                    gpt_analysis_reason = None
                else:
                    gpt_analysis_status = "failed"
                    gpt_analysis_reason = (
                        gpt.gpt_analysis_reason
                        or _first_text(gpt.gating_notes)
                        or _first_text(gpt.warnings)
                        or "GPT analysis unavailable."
                    )
            except Exception as exc:
                gpt = KisGptPreview(
                    gpt_used=False,
                    action_hint="watch",
                    gpt_reason=None,
                    warnings=["gpt_unavailable"],
                    action="hold",
                    risk_flags=["gpt_unavailable"],
                    gating_notes=["GPT analysis unavailable; quant preview preserved."],
                    gpt_analysis_status="failed",
                    gpt_analysis_reason=_safe_error(exc),
                )
                warnings.extend(gpt.warnings)
                risk_flags.extend(gpt.risk_flags or [])
                gating_notes.extend(gpt.gating_notes or [])
                gpt_analysis_status = "failed"
                gpt_analysis_reason = gpt.gpt_analysis_reason

        gpt_completed = gpt_analysis_status == "completed" and gpt.gpt_used
        ai_buy_score = gpt.ai_buy_score if can_score and gpt_completed else None
        ai_sell_score = gpt.ai_sell_score if can_score and gpt_completed else None
        final_buy_score = self._blend_score(quant_buy_score, ai_buy_score)
        final_sell_score = self._blend_score(quant_sell_score, ai_sell_score)
        confidence = gpt.confidence if can_score and gpt_completed else None
        gpt_reason = gpt.gpt_reason if gpt_completed else None
        gpt_context = (
            {
                "reason": gpt_reason,
                "gpt_buy_score": ai_buy_score,
                "gpt_sell_score": ai_sell_score,
                "confidence": confidence,
                "action_hint": gpt.action_hint,
                "risk_flags": list(gpt.risk_flags or []),
                "gating_notes": list(gpt.gating_notes or []),
                "hard_block_reason": gpt.hard_block_reason,
            }
            if gpt_completed
            else {}
        )

        if indicator_status == "price_only":
            reason = "Only current price is available; technical indicator score was not calculated."
            note = "Price-only preview; technical indicators not calculated yet."
        elif not can_score:
            reason = "KIS OHLCV history is unavailable or insufficient for grounded scoring."
            note = "Insufficient data; technical indicators not calculated yet."
        else:
            reason = quant_reason or "KIS OHLCV quant indicators calculated for preview."
            note = "KIS OHLCV indicators available; quant score calculated for preview only."

        why_not_buy = _candidate_why_not_buy(
            block_reason=block_reason,
            can_score=can_score,
            final_buy_score=final_buy_score,
            gpt_analysis_status=gpt_analysis_status,
            risk_flags=risk_flags,
            gating_notes=gating_notes,
        )
        why_hold = "KIS watchlist preview is advisory-only and KR trading is disabled."
        short_reason = _first_text([gpt_reason, quant_reason, reason, block_reason])
        operator_summary = _candidate_operator_summary_text(
            symbol=symbol,
            gpt_analysis_status=gpt_analysis_status,
            final_buy_score=final_buy_score,
            block_reason=block_reason,
        )

        return {
            "symbol": symbol,
            "name": name or None,
            "market": listing_market,
            "market_label": listing_market_label or listing_market,
            "currency": "KRW",
            "current_price": current_price,
            "previous_close": previous_close,
            "market_context": market_context,
            "disclosure_context": disclosure_context or {"available": False, "items": [], "warnings": ["not_requested"]},
            "score": final_buy_score,
            "final_entry_score": final_buy_score,
            "quant_score": quant_buy_score,
            "note": note,
            "operator_summary": operator_summary,
            "why_hold": why_hold,
            "why_not_buy": why_not_buy,
            "next_manual_action_hint": KIS_WATCHLIST_NEXT_MANUAL_ACTION_HINT,
            "short_reason": short_reason,
            "indicator_status": indicator_status,
            "indicator_payload": indicator_payload,
            "indicator_bar_count": bar_count,
            "indicator_timeframe": "1d",
            "indicator_semantics": {
                "vwap": "daily_ohlcv_history_window",
                "momentum": "5_daily_bars", "short_momentum": "5_daily_bars",
                "recent_return": "20_daily_bars",
                "previous_high": "historical_window_high", "previous_low": "historical_window_low",
                "day_open": "latest_supplied_daily_open",
            },
            "quant_buy_score": quant_buy_score,
            "quant_sell_score": quant_sell_score,
            "ai_buy_score": ai_buy_score,
            "ai_sell_score": ai_sell_score,
            "final_buy_score": final_buy_score,
            "final_sell_score": final_sell_score,
            "confidence": confidence,
            "quant_reason": quant_reason,
            "quant_notes": quant_notes,
            "ai_reason": gpt_reason,
            "action": "hold",
            "action_hint": "watch",
            "gpt_action_hint": gpt.action_hint if gpt_completed else None,
            "entry_ready": False,
            "final_entry_ready": False,
            "trade_allowed": False,
            "approved_by_risk": False,
            "should_trade": False,
            "dry_run": True,
            "preview_only": True,
            "trading_enabled": False,
            "order_id": None,
            "real_order_submitted": False,
            "broker_submit_called": False,
            "manual_submit_called": False,
            "risk_flags": _dedupe(risk_flags),
            "gating_notes": _dedupe(gating_notes),
            "block_reason": block_reason,
            "reason": reason,
            "gpt_reason": gpt_reason,
            "gpt_context": gpt_context,
            **({"gpt_v1_usage": gpt.request_usage} if gpt.request_usage is not None else {}),
            "gpt_analysis_status": gpt_analysis_status,
            "gpt_analysis_reason": gpt_analysis_reason,
            "gpt_completion_reason": gpt.gpt_completion_reason,
            "event_risk": event_risk,
            "warnings": _dedupe(warnings),
            "block_reasons": _dedupe(block_reasons),
            "error": price_error or bar_error,
            "gpt_used": gpt.gpt_used,
            "gate_level": gate_level,
            "market_data_snapshot_metadata": {
                "captured_at": market_data_snapshot.get("captured_at"),
                "daily_cache_key": market_data_snapshot.get("daily_cache_key"),
                "daily_cache_hit": bool(market_data_snapshot.get("daily_cache_hit")),
                "daily_cache_miss": bool(market_data_snapshot.get("daily_cache_miss")),
                "daily_bars_source": market_data_snapshot.get("daily_bars_source"),
            },
        }

    def _get_normalized_price_snapshot(self, symbol: str) -> dict[str, Any]:
        # Keep preview current_price aligned with /kis/market/price/{symbol}.
        # Preview code must not parse raw KIS quote fields directly.
        return self.client.get_domestic_stock_price(symbol)

    def _event_risk_for_symbol(
        self,
        db,
        *,
        symbol: str,
        market_session: dict[str, Any],
    ) -> dict[str, Any]:
        if db is None:
            return _empty_event_risk(
                symbol=symbol,
                market="KR",
                warnings=["event_data_unavailable"],
                reason="event risk unavailable without db session",
            )
        try:
            return self.event_risk_service.get_event_risk(
                db,
                symbol=symbol,
                market="KR",
                as_of_date=self._session_date(market_session),
                intent="entry",
            )
        except Exception:
            return _empty_event_risk(
                symbol=symbol,
                market="KR",
                warnings=["event_data_unavailable"],
                reason="event risk unavailable",
            )

    @staticmethod
    def _session_date(market_session: dict[str, Any]):
        raw_date = market_session.get("date") or market_session.get("current_date")
        if not raw_date:
            return None
        try:
            from datetime import date

            return date.fromisoformat(str(raw_date)[:10])
        except Exception:
            return None

    def _rank_final_candidates(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        indexed = list(enumerate(items))

        def sort_key(pair: tuple[int, dict[str, Any]]):
            index, item = pair
            score = self._candidate_score(item)
            return (
                0 if score is not None else 1,
                -float(score or 0.0),
                _safe_float(item.get("quant_sell_score"), 100.0),
                index,
            )

        return [item for _, item in sorted(indexed, key=sort_key)]

    def _rank_quant_candidates(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        indexed = [
            (index, item)
            for index, item in enumerate(items)
            if item.get("quant_buy_score") is not None
            and str(item.get("indicator_status") or "").lower() == "ok"
        ]

        def sort_key(pair: tuple[int, dict[str, Any]]):
            index, item = pair
            return (
                -_safe_float(
                    item.get("final_entry_score") or item.get("final_buy_score"),
                    _safe_float(item.get("quant_buy_score"), 0.0),
                ),
                -_safe_float(item.get("quant_buy_score"), 0.0),
                _safe_float(item.get("quant_sell_score"), 100.0),
                index,
            )

        return [item for _, item in sorted(indexed, key=sort_key)]

    @staticmethod
    def _candidate_score(item: dict[str, Any] | None) -> float | None:
        if not item:
            return None
        final_score = _score_or_none(item.get("final_buy_score"))
        if final_score is not None:
            return final_score
        return _score_or_none(item.get("quant_buy_score"))

    @staticmethod
    def _blend_score(
        quant_score: float | None,
        ai_score: float | None,
    ) -> float | None:
        if quant_score is None:
            return None
        if ai_score is None:
            return round(float(quant_score), 2)
        blended = (float(quant_score) * QUANT_WEIGHT) + (float(ai_score) * AI_WEIGHT)
        return round(min(max(blended, 0.0), 100.0), 2)

    @staticmethod
    def _normalize_action_hint(value: str) -> str:
        normalized = str(value or "watch").strip().lower()
        if normalized in {"candidate", "watch", "avoid"}:
            return normalized
        if normalized in {"buy", "long", "enter"}:
            return "candidate"
        if normalized in {"sell", "short", "exit"}:
            return "avoid"
        return "watch"

    @staticmethod
    def _session_warnings(market_session: dict[str, Any]) -> list[str]:
        warnings = []
        if not market_session.get("is_market_open"):
            warnings.append("market_closed")
            closure_reason = market_session.get("closure_reason")
            if closure_reason:
                warnings.append(str(closure_reason))
        return warnings

    @staticmethod
    def _public_session(market_session: dict[str, Any]) -> dict[str, Any]:
        keys = [
            "market",
            "timezone",
            "is_market_open",
            "is_entry_allowed_now",
            "is_near_close",
            "closure_reason",
            "closure_name",
            "effective_close",
            "no_new_entry_after",
        ]
        return {key: market_session.get(key) for key in keys}

    @staticmethod
    def _ensure_korean_gpt_preview(
        gpt: KisGptPreview,
        *,
        indicator_status: str,
        indicator_payload: dict[str, Any],
        market_session: dict[str, Any],
    ) -> KisGptPreview:
        if not gpt.gpt_used:
            return gpt
        if _contains_hangul(gpt.gpt_reason):
            return gpt
        return KisGptPreview(
            gpt_used=gpt.gpt_used,
            action_hint=gpt.action_hint,
            gpt_reason=_korean_advisory_fallback(
                indicator_status=indicator_status,
                indicator_payload=indicator_payload,
                market_session=market_session,
            ),
            warnings=list(gpt.warnings),
            action=gpt.action,
            risk_flags=list(gpt.risk_flags or []),
            gating_notes=list(gpt.gating_notes or []),
            hard_block_reason=gpt.hard_block_reason,
            ai_buy_score=gpt.ai_buy_score,
            ai_sell_score=gpt.ai_sell_score,
            confidence=gpt.confidence,
            gpt_analysis_status=gpt.gpt_analysis_status,
            gpt_analysis_reason=gpt.gpt_analysis_reason,
            gpt_completion_reason=gpt.gpt_completion_reason,
            request_usage=gpt.request_usage,
        )


def _record_preview_run(
    db,
    *,
    payload: dict[str, Any],
    gate_level: int,
    trigger_source: str,
    market_regime_context: MarketRegimeTradingContext | None = None,
) -> TradeRunLog:
    symbol = (
        _candidate_symbol(payload.get("entry_candidate_symbol"))
        or _candidate_symbol(payload.get("final_best_candidate"))
        or "WATCHLIST"
    )
    market_regime_context = market_regime_context or _observation_market_regime_context(db, payload)
    payload.update(market_regime_diagnostics(market_regime_context))
    run_key = (payload.get("gpt_shadow") or {}).get("run_key") or f"kis_preview_{uuid.uuid4().hex[:12]}"
    response_payload = _preview_log_payload(payload, gate_level=gate_level, trigger_source=trigger_source)
    run = TradeRunLog(
        run_key=run_key,
        trigger_source=trigger_source,
        symbol=symbol,
        mode="kis_watchlist_preview",
        gate_level=gate_level,
        stage="done",
        result=str(payload.get("result") or "preview_only"),
        reason=str(payload.get("reason") or payload.get("trigger_block_reason") or "kr_trading_disabled"),
        signal_id=None,
        order_id=None,
        request_payload=json.dumps(
            {
                "provider": "kis",
                "market": "KR",
                "mode": "kis_watchlist_preview",
                "dry_run": True,
                "preview_only": True,
                "simulated": False,
                "real_order_submitted": False,
                "broker_submit_called": False,
                "manual_submit_called": False,
                "gate_level": gate_level,
                "trigger_source": trigger_source,
            },
            ensure_ascii=False,
            default=str,
        ),
        response_payload=json.dumps(response_payload, ensure_ascii=False, default=str),
    )
    db.add(run)
    db.flush()
    _record_quant_ab_observations(
        db,
        payload=payload,
        gate_level=gate_level,
        trigger_source=trigger_source,
        run_key=run_key,
        trade_run_id=run.id,
        commit=False,
        market_regime_context=market_regime_context,
    )
    run.response_payload = json.dumps(
        _preview_log_payload(payload, gate_level=gate_level, trigger_source=trigger_source),
        ensure_ascii=False, default=str,
    )
    db.commit()
    db.refresh(run)
    return run


def _empty_shadow_c_result(*, reason: str, error: str | None = None) -> dict[str, Any]:
    notes = ['c_failed_soft']
    if error:
        notes.append(error)
    return {
        'reversal_score_c': None,
        'oversold_score_c': None,
        'macd_reversal_score_c': None,
        'price_stabilization_score_c': None,
        'intraday_reversal_score_c': None,
        'volume_confirmation_score_c': None,
        'downtrend_continuation_risk_c': None,
        'reversal_state_c': None,
        'direction_c': None,
        'confidence_c': 0.0,
        'data_quality_c': 0.0,
        'c_reason': reason,
        'c_notes': notes,
        'timeframe_bar_counts': {'daily': 0, '15m': 0, '30m': 0, '60m': 0},
        'indicator_snapshot': {},
        'intraday_snapshot_metadata': {},
    }


def _empty_shadow_b_result(
    *,
    reason: str,
    error: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    notes = ['b_stale_intraday' if stale else 'b_failed_soft']
    if error:
        notes.append(error)
    return {
        'entry_score_b': None,
        'future_up_score_b': None,
        'future_down_score_b': None,
        'entry_timing_score_b': None,
        'trend_context_score_b': None,
        'momentum_score_b': None,
        'volume_score_b': None,
        'volatility_fit_score_b': None,
        'trend_state_b': None,
        'direction_b': None,
        'confidence_b': 0.0,
        'data_quality_b': 0.0,
        'b_reason': reason,
        'b_notes': notes,
        'timeframe_bar_counts': {'15m': 0, '30m': 0, '60m': 0},
        'indicator_snapshot': {},
        'intraday_snapshot_metadata': {},
    }


def _observation_market_regime_context(db, payload):
    decision_slot = str((payload.get("quant_experiment") or {}).get("decision_slot") or "")
    try:
        decision_at = datetime.fromisoformat(decision_slot)
    except ValueError:
        # Unknown historical decision time must never receive today's snapshot.
        return MarketRegimeTradingContext()
    return get_run_market_regime_context(db, decision_at)


def _record_quant_ab_observations(
    db,
    *,
    payload: dict[str, Any],
    gate_level: int,
    trigger_source: str,
    run_key: str | None = None,
    trade_run_id: int | None = None,
    commit: bool = True,
    market_regime_context: MarketRegimeTradingContext | None = None,
) -> int:
    experiment = payload.get("quant_experiment") or {}
    if not (experiment.get("shadow_b_enabled") or experiment.get("shadow_c_enabled")
            or any(item.get("gpt_v1_usage") for item in payload.get("watchlist", []))):
        return 0
    shadow = payload.get("gpt_shadow") or {}
    observation_run_key = run_key or shadow.get("run_key") or f"kis_ab_{uuid.uuid4().hex[:20]}"
    experiment_cohort_key = str(
        experiment.get('experiment_cohort_key')
        or experiment.get('cohort_key')
        or payload.get('experiment_cohort_key')
        or observation_run_key
    ).strip()[:180]
    a_rank_by_symbol = {
        str(item.get("symbol") or "").strip().upper(): int(item.get("rank") or 0)
        for item in payload.get("quant_ranked_candidates") or []
        if item.get("symbol")
    }
    a_by_symbol = {
        str(item.get("symbol") or "").strip().upper(): item
        for item in payload.get("watchlist") or []
        if item.get("symbol")
    }
    b_rank_by_symbol = {
        str(symbol).strip().upper(): index
        for index, symbol in enumerate(experiment.get("b_shadow_ranked_symbols") or [], start=1)
        if symbol
    }
    c_rank_by_symbol = {
        str(symbol).strip().upper(): index
        for index, symbol in enumerate(experiment.get("c_shadow_ranked_symbols") or [], start=1)
        if symbol
    }
    decision_slot = str(experiment.get("decision_slot") or "")
    try:
        observed_at = datetime.fromisoformat(decision_slot) if decision_slot else None
    except ValueError:
        observed_at = None
    # Resolve once before the candidate loop; keep the copied values immutable.
    market_regime_context = market_regime_context or _observation_market_regime_context(db, payload)
    regime_fields = market_regime_observation_fields(market_regime_context)
    shadow_policy = get_market_regime_shadow_policy(market_regime_context)
    payload.update(market_regime_diagnostics(market_regime_context))
    shadow_candidates = payload.setdefault("market_regime_shadow_candidates", [])
    selected_a = _candidate_symbol(payload.get("final_best_candidate"))
    inserted = 0
    for symbol, item in a_by_symbol.items():
        shadow_b = item.get("shadow_b")
        shadow_c = item.get("shadow_c")
        if not isinstance(shadow_b, dict) and not isinstance(shadow_c, dict) and not item.get("gpt_v1_usage"):
            continue
        shadow = shadow_b if isinstance(shadow_b, dict) else {}
        c_shadow = shadow_c if isinstance(shadow_c, dict) else {}
        observation_key = f"{observation_run_key}:{symbol}"
        if db.query(QuantABObservation).filter_by(observation_key=observation_key).first():
            continue
        row = QuantABObservation(
            observation_key=observation_key,
            run_key=observation_run_key,
            experiment_cohort_key=experiment_cohort_key,
            trade_run_id=trade_run_id,
            trigger_source=trigger_source,
            provider="kis",
            market="KR",
            symbol=symbol,
            observed_at=observed_at,
            decision_slot=decision_slot or None,
            gate_level=gate_level,
            authoritative_variant="A",
            shadow_variant="B",
            current_price=_safe_float(item.get("current_price"), 0.0) or None,
            a_rank=a_rank_by_symbol.get(symbol),
            a_quant_buy_score=_score_or_none(item.get("quant_buy_score")),
            a_quant_sell_score=_score_or_none(item.get("quant_sell_score")),
            # Failed/incomplete GPT calls must not persist a stale score.
            # Legacy completed items may carry gpt_used without an explicit status.
            a_gpt_buy_score=(
                _score_or_none(finite_score(item.get("ai_buy_score")))
                if item.get("gpt_used") is True
                and str(item.get("gpt_analysis_status") or "").strip().lower()
                in {"", "completed"}
                else None
            ),
            a_final_score=_score_or_none(item.get("final_buy_score")),
            b_rank_within_shadow_pool=b_rank_by_symbol.get(symbol),
            c_rank_within_shadow_pool=c_rank_by_symbol.get(symbol),
            c_reversal_score=_score_or_none(c_shadow.get("reversal_score_c")),
            c_oversold_score=_score_or_none(c_shadow.get("oversold_score_c")),
            c_macd_reversal_score=_score_or_none(c_shadow.get("macd_reversal_score_c")),
            c_price_stabilization_score=_score_or_none(c_shadow.get("price_stabilization_score_c")),
            c_intraday_reversal_score=_score_or_none(c_shadow.get("intraday_reversal_score_c")),
            c_volume_confirmation_score=_score_or_none(c_shadow.get("volume_confirmation_score_c")),
            c_downtrend_continuation_risk=_score_or_none(c_shadow.get("downtrend_continuation_risk_c")),
            confidence_c=_confidence_or_none(c_shadow.get("confidence_c")),
            data_quality_c=(
                _safe_float(c_shadow.get("data_quality_c"), 0.0)
                if isinstance(shadow_c, dict) else None
            ),
            reversal_state_c=c_shadow.get("reversal_state_c"),
            direction_c=c_shadow.get("direction_c"),
            b_entry_score=_score_or_none(shadow.get("entry_score_b")),
            b_future_up_score=_score_or_none(shadow.get("future_up_score_b")),
            b_future_down_score=_score_or_none(shadow.get("future_down_score_b")),
            b_entry_timing_score=_score_or_none(shadow.get("entry_timing_score_b")),
            b_trend_context_score=_score_or_none(shadow.get("trend_context_score_b")),
            b_momentum_score=_score_or_none(shadow.get("momentum_score_b")),
            b_volume_score=_score_or_none(shadow.get("volume_score_b")),
            b_volatility_fit_score=_score_or_none(shadow.get("volatility_fit_score_b")),
            confidence_b=_confidence_or_none(shadow.get("confidence_b")),
            trend_state_b=(
                str(shadow.get("trend_state_b"))
                if shadow.get("trend_state_b") is not None
                else None
            ),
            direction_b=(
                str(shadow.get("direction_b"))
                if shadow.get("direction_b") is not None
                else None
            ),
            data_quality_b=_safe_float(shadow.get("data_quality_b"), 0.0),
            indicator_snapshot_json=json.dumps(
                {
                    "a": item.get("indicator_payload") or {},
                    "b": shadow.get("indicator_snapshot") or {},
                    "c": c_shadow.get("indicator_snapshot") or {},
                },
                ensure_ascii=False,
                default=str,
            ),
            intraday_snapshot_metadata_json=json.dumps(
                {
                    **(shadow.get("intraday_snapshot_metadata")
                       or c_shadow.get("intraday_snapshot_metadata") or {}),
                    **({
                        "gpt_shadow": payload["gpt_shadow"],
                        "gpt_shadow_legacy_c_status": c_shadow.get("c_status"),
                    } if symbol in (payload.get("gpt_shadow") or {}).get("a_top_symbols", []) else {}),
                    **({"gpt_shadow_v1_performance": payload["performance"]}
                       if "v1_decision_ready_ms" in (payload.get("performance") or {}) else {}),
                    **({"gpt_v1_usage": item["gpt_v1_usage"]} if item.get("gpt_v1_usage") else {}),
                },
                ensure_ascii=False,
                default=str,
            ),
            b_reason=str(shadow.get("b_reason") or ""),
            b_notes_json=json.dumps(shadow.get("b_notes") or [], ensure_ascii=False, default=str),
            c_reason=(str(c_shadow.get("c_reason") or "") if isinstance(shadow_c, dict) else None),
            c_notes_json=(
                json.dumps(c_shadow.get("c_notes") or [], ensure_ascii=False, default=str)
                if isinstance(shadow_c, dict) else None
            ),
            selected_by_a=symbol == selected_a,
            selected_by_b_shadow=b_rank_by_symbol.get(symbol) == 1,
            selected_by_c_shadow=c_rank_by_symbol.get(symbol) == 1,
            gpt_selected_by_a=symbol in set(payload.get("gpt_target_symbols") or []),
            outcome_status=(
                "invalid_stale_intraday"
                if (
                    (isinstance(shadow_b, dict) and str(shadow.get("b_status") or "") == "stale_intraday")
                    or (not isinstance(shadow_b, dict) and str(c_shadow.get("c_status") or "") == "stale_intraday")
                )
                else (
                    "invalid_data_quality"
                    if (
                        (_safe_float(shadow.get("data_quality_b"), 0.0) <= 0.0)
                        if isinstance(shadow_b, dict)
                        else (_safe_float(c_shadow.get("data_quality_c"), 0.0) <= 0.0)
                    )
                    else (
                        "invalid_missing_entry_price"
                        if _safe_float(item.get("current_price"), 0.0) <= 0.0
                        else "pending"
                    )
                )
            ),
        )
        shadow_diagnostics = evaluate_shadow_candidate(
            shadow_policy, a_rank=row.a_rank, c_score=row.c_reversal_score,
            gpt_score=row.a_gpt_buy_score, final_score=row.a_final_score,
        )
        for name, value in {**regime_fields, **shadow_diagnostics}.items():
            setattr(row, name, value)
        shadow_candidates.append({"symbol": symbol, **shadow_diagnostics})
        db.add(row)
        inserted += 1
    if commit and inserted:
        db.commit()
    return inserted


def _preview_log_payload(
    payload: dict[str, Any],
    *,
    gate_level: int,
    trigger_source: str,
) -> dict[str, Any]:
    final_best = payload.get("final_best_candidate")
    ranked = payload.get("final_ranked_candidates")
    return sanitize_kis_payload(
        {
            "provider": "kis",
            "market": "KR",
            "mode": "kis_watchlist_preview",
            "dry_run": True,
            "preview_only": True,
            "simulated": False,
            "real_order_submitted": False,
            "broker_submit_called": False,
            "manual_submit_called": False,
            "trigger_source": trigger_source,
            "gate_level": gate_level,
            "result": payload.get("result") or "preview_only",
            "action": payload.get("action") or "hold",
            "reason": payload.get("reason") or payload.get("trigger_block_reason"),
            "trigger_block_reason": payload.get("trigger_block_reason"),
            "order_id": None,
            "signal_id": None,
            "configured_symbol_count": payload.get("configured_symbol_count"),
            "analyzed_symbol_count": payload.get("analyzed_symbol_count"),
            "quant_scanned_symbol_count": payload.get("quant_scanned_symbol_count"),
            "gpt_target_symbols": payload.get("gpt_target_symbols") or [],
            "gpt_target_count": payload.get("gpt_target_count"),
            "gpt_analyzed_symbol_count": payload.get("gpt_analyzed_symbol_count"),
            "gpt_completed_count": payload.get("gpt_completed_count"),
            "gpt_failed_count": payload.get("gpt_failed_count"),
            "gpt_not_run_count": payload.get("gpt_not_run_count"),
            "quant_only_symbols": payload.get("quant_only_symbols") or [],
            "quant_candidates_count": payload.get("quant_candidates_count"),
            "quant_ranked_candidates": payload.get("quant_ranked_candidates") or [],
            "quant_experiment": payload.get("quant_experiment") or {},
            "performance": payload.get("performance") or {},
            "researched_candidates_count": payload.get("researched_candidates_count"),
            "final_best_candidate": final_best,
            "selected_candidate_observability": (
                candidate_gpt_quant_observability(final_best)
                if isinstance(final_best, dict)
                else {}
            ),
            "final_ranked_symbols": _candidate_symbols(ranked),
            "operator_summary": payload.get("operator_summary"),
            "risk_flags": _string_list(payload.get("risk_flags")),
            "gating_notes": _string_list(payload.get("gating_notes")),
            "market_context": payload.get("market_context"),
            "market_context_summary": payload.get("market_context_summary"),
            "market_context_as_of": payload.get("market_context_as_of"),
            "market_regime": payload.get("market_regime"),
            "market_regime_shadow_policy": payload.get("market_regime_shadow_policy"),
            "market_regime_shadow_candidates": payload.get("market_regime_shadow_candidates") or [],
        }
    )


def _serialize_preview_run(row: TradeRunLog) -> dict[str, Any]:
    return {
        "run_id": row.id,
        "run_key": row.run_key,
        "trigger_source": row.trigger_source,
        "symbol": row.symbol,
        "mode": row.mode,
        "gate_level": row.gate_level,
        "stage": row.stage,
        "result": row.result,
        "reason": row.reason,
        "signal_id": row.signal_id,
        "order_id": row.order_id,
        "created_at": row.created_at,
    }


def normalize_symbol_identity(value: Any) -> str:
    """Return the stable identity used for KR pipeline comparisons."""
    text = str(value or "").strip().upper()
    if text.isdigit() and len(text) < 6:
        return text.zfill(6)
    return text

def _candidate_symbol(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("symbol")
    text = normalize_symbol_identity(value)
    return text or None


def _candidate_symbols(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    symbols = []
    for item in value:
        symbol = _candidate_symbol(item)
        if symbol:
            symbols.append(symbol)
    return symbols


def _gpt_status_count(items: list[dict[str, Any]], status: str) -> int:
    expected = status.strip().lower()
    return sum(
        1
        for item in items
        if str(item.get("gpt_analysis_status") or "").strip().lower() == expected
    )


def _operator_decision_summary(
    *,
    completed_count: int,
    failed_count: int,
    final_best_candidate: dict[str, Any] | None,
) -> str:
    if final_best_candidate is None:
        return (
            "No scoreable KIS watchlist candidate is ready for action; keep hold "
            "and review the next preview scan."
        )
    best_symbol = str(final_best_candidate.get("symbol") or "best candidate")
    if failed_count > 0:
        return (
            f"{best_symbol} is the current preview leader, but {failed_count} GPT "
            "analysis result(s) failed; keep hold until manual validation and all "
            "safety gates pass."
        )
    if completed_count > 0:
        return (
            f"{best_symbol} is the current preview leader after GPT enrichment; "
            "this is advisory-only and remains hold until operator review."
        )
    return (
        f"{best_symbol} is ranked by quant preview only; GPT did not complete, "
        "so keep hold until a reviewed analysis is available."
    )


def _apply_a_top5_candidate_score_gate(item: dict[str, Any]) -> str | None:
    reason = apply_a_top5_score_gate(item)
    if reason:
        item["block_reason"] = reason
        item["reason"] = reason
        item["block_reasons"] = _dedupe(
            [*_string_list(item.get("block_reasons")), reason]
        )
        item["why_not_buy"] = _dedupe(
            [*_string_list(item.get("why_not_buy")), reason]
        )
    return reason


def _candidate_why_not_buy(
    *,
    block_reason: str | None,
    can_score: bool,
    final_buy_score: float | None,
    gpt_analysis_status: str | None,
    risk_flags: list[str],
    gating_notes: list[str],
) -> list[str]:
    reasons = ["preview_only", "kr_trading_disabled"]
    if not can_score:
        reasons.append("insufficient_data")
    if block_reason and block_reason not in {"preview_only", "kr_trading_disabled"}:
        reasons.append(str(block_reason))
    min_entry_score = _safe_float(
        getattr(get_settings(), "watchlist_min_entry_score", 0),
        0.0,
    )
    if (
        final_buy_score is not None
        and min_entry_score > 0
        and float(final_buy_score) < min_entry_score
    ):
        reasons.append("score_below_threshold")
    normalized_gpt_status = str(gpt_analysis_status or "").strip().lower()
    if normalized_gpt_status == "failed":
        reasons.append("gpt_failed_or_unavailable")
    elif normalized_gpt_status == "not_run":
        reasons.append("gpt_not_run")
    actionable_risk_flags = [
        value
        for value in risk_flags
        if value not in {"preview_only", "kr_trading_disabled"}
    ]
    if actionable_risk_flags:
        reasons.append("risk_flags_present")
    if gating_notes:
        reasons.append("gating_notes_require_review")
    return _dedupe(reasons)


def _candidate_operator_summary_text(
    *,
    symbol: str,
    gpt_analysis_status: str,
    final_buy_score: float | None,
    block_reason: str | None,
) -> str:
    score = "n/a" if final_buy_score is None else f"{float(final_buy_score):.2f}"
    return (
        f"{symbol} remains hold in KIS preview. GPT status={gpt_analysis_status}; "
        f"final_buy_score={score}; blocker={block_reason or 'kr_trading_disabled'}."
    )


def _candidate_short_reason(item: dict[str, Any]) -> str:
    return _first_text(
        [
            item.get("short_reason"),
            item.get("gpt_reason"),
            item.get("ai_reason"),
            item.get("quant_reason"),
            item.get("reason"),
            item.get("block_reason"),
        ]
    ) or "KIS preview remains advisory-only."


def _first_text(values: Any) -> str | None:
    if isinstance(values, (list, tuple, set)):
        for value in values:
            text = str(value or "").strip()
            if text:
                return text
        return None
    text = str(values or "").strip()
    return text or None


class KisPreviewGptAdvisor:
    def __init__(
        self,
        settings=None,
        client: OpenAI | None = None,
        advisory_language: str = "ko",
    ):
        self.settings = settings or get_settings()
        self.client = client
        self.advisory_language = advisory_language
        self.pricing = read_pricing(self.settings)
        if self.client is None and self.settings.openai_api_key:
            self.client = OpenAI(api_key=self.settings.openai_api_key, timeout=30, max_retries=0)

    def analyze(
        self,
        *,
        symbol: str,
        name: str,
        current_price: float | None,
        indicator_status: str,
        indicator_payload: dict[str, Any],
        market_session: dict[str, Any],
        reference_sources: list[dict[str, Any]],
        event_context: dict[str, Any] | None = None,
        market_context: dict[str, Any] | None = None,
        disclosure_context: dict[str, Any] | None = None,
        execution_context: dict[str, Any] | None = None,
    ) -> KisGptPreview:
        if self.client is None:
            fallback_scope = (
                "quant-only KIS OHLCV preview"
                if indicator_status in SCOREABLE_INDICATOR_STATUSES
                else "price-only preview"
            )
            return KisGptPreview(
                gpt_used=False,
                action_hint="watch",
                gpt_reason=None,
                warnings=["gpt_unavailable"],
                action="hold",
                risk_flags=["gpt_unavailable"],
                gating_notes=[f"GPT advisory unavailable; {fallback_scope} kept hold/watch."],
                gpt_analysis_status="failed",
                gpt_analysis_reason="OpenAI client unavailable.",
                gpt_completion_reason="gpt_client_unavailable",
            )

        usage = {}
        try:
            payload = self._call_openai(
                symbol=symbol,
                name=name,
                current_price=current_price,
                indicator_status=indicator_status,
                indicator_payload=indicator_payload,
                market_session=market_session,
                reference_sources=reference_sources,
                event_context=event_context,
                market_context=market_context,
                disclosure_context=disclosure_context,
                execution_context=execution_context,
                usage=usage,
            )
            result = self._normalize_payload(
                payload,
                indicator_status=indicator_status,
                indicator_payload=indicator_payload,
                market_session=market_session,
            )
            missing_scores = indicator_status in SCOREABLE_INDICATOR_STATUSES and (
                result.ai_buy_score is None or result.ai_sell_score is None
            )
            return replace(
                result,
                gpt_completion_reason="gpt_missing_required_scores" if missing_scores else "completed",
                request_usage={**usage, "status": "incomplete_scores" if missing_scores else "completed"}
                if usage else None,
            )
        except Exception as exc:
            if isinstance(exc, (APITimeoutError, TimeoutError)):
                completion_reason = "gpt_request_timeout"
            elif isinstance(exc, (APIConnectionError, ConnectionError)):
                completion_reason = "gpt_transport_failure"
            elif usage.get("status") == "received":
                completion_reason = "gpt_invalid_structured_output"
            elif isinstance(exc, APIError):
                completion_reason = "gpt_api_error"
            else:
                completion_reason = "gpt_analysis_failed"
            fallback_scope = (
                "quant-only KIS OHLCV preview"
                if indicator_status in SCOREABLE_INDICATOR_STATUSES
                else "price-only preview"
            )
            return KisGptPreview(
                gpt_used=False,
                action_hint="watch",
                gpt_reason=None,
                warnings=["gpt_unavailable"],
                action="hold",
                risk_flags=["gpt_unavailable"],
                gating_notes=[f"GPT advisory unavailable; {fallback_scope} kept hold/watch."],
                gpt_analysis_status="failed",
                gpt_analysis_reason=type(exc).__name__ if isinstance(exc, APIError) else _safe_error(exc),
                gpt_completion_reason=completion_reason,
                request_usage={**usage, "status": "timeout" if completion_reason == "gpt_request_timeout" else "failed"}
                if usage else None,
            )

    def _call_openai(
        self,
        *,
        symbol: str,
        name: str,
        current_price: float | None,
        indicator_status: str,
        indicator_payload: dict[str, Any],
        market_session: dict[str, Any],
        reference_sources: list[dict[str, Any]],
        event_context: dict[str, Any] | None = None,
        market_context: dict[str, Any] | None = None,
        disclosure_context: dict[str, Any] | None = None,
        execution_context: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.client is None:
            raise ValueError("OpenAI client is not initialized.")

        system_prompt = (
            "You are the same conservative, quant-first market advisory layer "
            "for KR/KIS stock analysis. "
            "Evaluate only the quality and risk of the current market setup.\n"
            f"{KR_PREVIEW_GPT_MARKET_CONTEXT}\n"
            "Quant indicators are primary. GPT only explains or contextualizes "
            "the available data. Do not produce numeric scores unless real "
            "indicator values are provided in the prompt.\n"
            "Use KR market context, KRW, Asia/Seoul session context, KIS "
            "current price/account data, KIS Domestic Stock API, KRX, OpenDART, "
            "and KIND reference sources as secondary context. Do not rely "
            "primarily on news sentiment.\n"
            "Do not approve real trading, do not produce order payloads, and "
            "do not write buy/sell as executable instructions.\n"
            "Do not use hard_block_reason for general caution. Broad KR macro, "
            "FX, geopolitical, energy, volatility, or risk-off context should "
            "be advisory only through lower scores, risk_flags, and "
            "gating_notes. Reserve hard_block_reason for direct severe and "
            "immediate risks such as trading halt, bankruptcy, delisting, "
            "accounting fraud, severe regulatory action, stale/invalid price "
            "data, circuit-breaker-level panic, or infrastructure issues.\n"
            "If indicators are missing, say analysis is limited. If market is "
            "closed or holiday, mention it. Do not lower ai_buy_score or confidence "
            "because broker execution, trading permissions, cash checks, position limits, "
            "or risk approval are handled by separate execution and risk layers.\n"
            "Use only the supplied market_context for factual market-state claims. "
            "If a market_context field is unavailable, explicitly state the limitation. "
             "Never invent missing market data. "
             "Execution permission, cash checks, position limits, risk approval, and "
             "broker submission are separate from market analysis and must not change "
             "ai_buy_score merely because execution is restricted.\n"
            "Respond in Korean. Return reason and gpt_reason in Korean. "
            "Do not mix English and Korean except unavoidable technical terms "
            "like EMA20, RSI, VWAP, ATR, KRW, KIS, KRX, OpenDART, and KIND. "
            "Keep machine-readable fields such as risk_flags, gating_notes, "
            "hard_block_reason, action, and action_hint in stable English.\n"
            "Earnings or earnings-call events are uncertainty risks, not bullish signals. "
            "Do not increase buy_score, action confidence, or entry confidence because of upcoming earnings. "
            "If event_context.entry_blocked is true, recommend hold or block_entry. "
            "If event_context.position_size_multiplier is below 1.0, mention that position size should be reduced. "
            "Do not treat upcoming earnings as a reason to buy. The risk engine remains the final authority.\n"
            "Return JSON only. Use keys: ai_buy_score, ai_sell_score, "
            "confidence, action, reason, gpt_reason, risk_flags, gating_notes, "
            "hard_block_reason. Optional action_hint is allowed. action must "
            "be one of buy, sell, hold; default to hold."
        )
        reference_context = [
            {
                "name": source.get("name"),
                "type": source.get("type"),
                "purpose": source.get("purpose"),
                "enabled": source.get("enabled"),
            }
            for source in reference_sources
            if isinstance(source, dict)
        ]
        execution_context_payload = execution_context or {
            "preview_only": True,
            "trading_enabled": False,
            "kr_trading_disabled": True,
            "broker_submit_permission": False,
        }
        prompt_payload = {
            "market": "KR",
            "provider": "kis",
            "currency": "KRW",
            "timezone": "Asia/Seoul",
            "symbol": symbol,
            "name": name,
            "current_price": current_price,
            "market_context": market_context or {},
            "disclosure_context": disclosure_context or {"available": False, "items": [], "warnings": ["not_requested"]},
            "execution_context": execution_context_payload,
            "preview_only": bool(execution_context_payload.get("preview_only", True)),
            "trading_enabled": bool(execution_context_payload.get("trading_enabled", False)),
            "kr_trading_disabled": bool(execution_context_payload.get("kr_trading_disabled", True)),
            "broker_submit_permission": bool(execution_context_payload.get("broker_submit_permission", False)),
            "indicator_status": indicator_status,
            "indicator_payload": indicator_payload,
            "market_session": market_session,
            "reference_sources": reference_context,
            "instructions": [
                "Prefer quant indicators and KIS data.",
                "If indicators are null, do not create a score.",
                "Keep ai_buy_score, ai_sell_score, and confidence null when indicators are missing.",
                "Default action to hold and action_hint to watch unless there is strong avoid risk.",
                "Never output executable buy/sell instructions.",
                "Evaluate market and symbol quality independently of execution permissions.",
                "Use only the supplied market_context for factual market-state claims.",
                "If a market_context field is unavailable, explicitly state the limitation.",
                "Never invent missing market data.",
                "Execution permission, cash checks, position limits, risk approval, and broker submission are separate from market analysis and must not change ai_buy_score.",
                "The risk engine and execution layer are the final authority for actual orders.",
                "Respond in Korean.",
                "Return gpt_reason in Korean.",
                "Keep risk_flags, gating_notes, hard_block_reason, action, and action_hint machine-readable in English.",
                "Do not treat upcoming earnings as bullish.",
                "Do not set hard_block_reason for broad macro, FX, geopolitical, energy, volatility, or risk-off caution.",
            ],
        }
        if event_context:
            prompt_payload["event_context"] = _prompt_event_context(event_context)
        user_prompt = json.dumps(
            prompt_payload,
            ensure_ascii=False,
        )

        response = None
        requested_at = datetime.now(KST)
        started = time.perf_counter()
        try:
            with production_gpt_request():
                response = self.client.responses.create(
                    model=self.settings.openai_model,
                    reasoning={"effort": self.settings.openai_reasoning_effort},
                    instructions=system_prompt,
                    input=user_prompt,
                )
        finally:
            if usage is not None:
                usage.update(usage_record(
                    model=self.settings.openai_model, effort=self.settings.openai_reasoning_effort,
                    prompt_version=V1_PROMPT_VERSION, scoring_version=V1_SCORE_VERSION,
                    pricing=self.pricing, response=response, started=started, requested_at=requested_at,
                    status="received" if response else "failed", experiment="legacy_baseline_v1",
                ))
        raw_text = (response.output_text or "").strip()
        if not raw_text:
            raise ValueError("OpenAI returned empty output_text.")
        return _parse_json_object(raw_text)

    @staticmethod
    def _normalize_payload(
        payload: dict[str, Any],
        *,
        indicator_status: str,
        indicator_payload: dict[str, Any],
        market_session: dict[str, Any],
    ) -> KisGptPreview:
        action = str(payload.get("action") or "hold").strip().lower()
        if action not in {"buy", "sell", "hold"}:
            action = "hold"
        has_scoreable_indicators = indicator_status in SCOREABLE_INDICATOR_STATUSES
        if not has_scoreable_indicators:
            action = "hold"

        action_hint = str(payload.get("action_hint") or "").strip().lower()
        if not action_hint:
            action_hint = {
                "buy": "candidate",
                "sell": "avoid",
                "hold": "watch",
            }.get(action, "watch")
        if action_hint not in {"watch", "avoid", "candidate"}:
            action_hint = "watch"
        if not has_scoreable_indicators and action_hint == "candidate":
            action_hint = "watch"
        reason = str(payload.get("gpt_reason") or payload.get("reason") or "").strip()
        if not _contains_hangul(reason):
            reason = _korean_advisory_fallback(
                indicator_status=indicator_status,
                indicator_payload=indicator_payload,
                market_session=market_session,
            )
        risk_flags = _string_list(payload.get("risk_flags"))
        gating_notes = _string_list(payload.get("gating_notes"))
        hard_block_reason = payload.get("hard_block_reason")
        if hard_block_reason is not None:
            hard_block_reason = str(hard_block_reason)
        ai_buy_score = _score_or_none(payload.get("ai_buy_score")) if has_scoreable_indicators else None
        ai_sell_score = _score_or_none(payload.get("ai_sell_score")) if has_scoreable_indicators else None
        confidence = _confidence_or_none(payload.get("confidence")) if has_scoreable_indicators else None
        return KisGptPreview(
            gpt_used=True,
            action_hint=action_hint,
            gpt_reason=reason,
            warnings=[],
            action=action,
            risk_flags=risk_flags,
            gating_notes=gating_notes,
            hard_block_reason=hard_block_reason,
            ai_buy_score=ai_buy_score,
            ai_sell_score=ai_sell_score,
            confidence=confidence,
            gpt_analysis_status="completed",
        )


def _contains_hangul(value: Any) -> bool:
    return any("\uac00" <= char <= "\ud7a3" for char in str(value or ""))


def _korean_advisory_fallback(
    *,
    indicator_status: str,
    indicator_payload: dict[str, Any],
    market_session: dict[str, Any],
) -> str:
    if market_session.get("is_market_open") is not True:
        return (
            "현재 한국장은 휴장 또는 장외 시간입니다. "
            "현재 시장 상태를 반영해 신규 진입 판단은 보수적으로 해석해야 합니다."
        )

    if (
        indicator_status not in SCOREABLE_INDICATOR_STATUSES
        or not indicator_payload_is_quant_ready(indicator_payload)
    ):
        return (
            "현재가만 확인 가능하고 EMA, RSI, VWAP, ATR, 거래량 비율 등 핵심 지표가 "
            "부족해 정량적 시장 판단의 신뢰도가 제한됩니다."
        )

    price = _safe_float(indicator_payload.get("price"), 0.0)
    ema20 = _safe_float(indicator_payload.get("ema20"), 0.0)
    ema50 = _safe_float(indicator_payload.get("ema50"), 0.0)
    rsi = _safe_float(indicator_payload.get("rsi"), 50.0)
    volume_ratio = _safe_float(indicator_payload.get("volume_ratio"), 1.0)

    if price > 0 and ema20 > 0 and ema50 > 0 and price >= ema20 and price >= ema50:
        trend_text = "현재가는 EMA20과 EMA50 위에 있어 중기 추세는 양호합니다."
    elif ema20 > 0 and ema50 > 0 and ema20 >= ema50:
        trend_text = "EMA20이 EMA50 이상으로 유지되어 추세 훼손은 제한적입니다."
    else:
        trend_text = "EMA20과 EMA50 기준 추세 확인은 아직 강하지 않습니다."

    rsi_text = (
        "RSI가 과열권에 가까워 추격 진입 신뢰도는 높지 않습니다."
        if rsi >= 65
        else "RSI는 과열권에서 벗어나 있지만 단독 매수 근거로 보기는 어렵습니다."
    )
    volume_text = (
         "거래량이 평균보다 낮아 추가 확인이 필요합니다."
        if volume_ratio < 1.0
        else "거래량은 평균 이상으로 확인됩니다."
    )
    return (
        f"{trend_text} {rsi_text} {volume_text} "
         "정량 지표를 우선으로 현재 시장 setup의 위험과 강도를 평가합니다."
    )


def _empty_event_risk(
    *,
    symbol: str,
    market: str,
    warnings: list[str] | None = None,
    reason: str = "no structured event risk found",
) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "market": market,
        "has_near_event": False,
        "event_type": None,
        "event_date": None,
        "event_time_label": "unknown",
        "days_to_event": None,
        "risk_level": "low",
        "entry_blocked": False,
        "scale_in_blocked": False,
        "position_size_multiplier": 1.0,
        "force_gate_level": None,
        "reason": reason,
        "source": None,
        "warnings": warnings or [],
    }


def _prompt_event_context(event_context: dict[str, Any]) -> dict[str, Any]:
    multiplier = _safe_float(event_context.get("position_size_multiplier"), 1.0)
    return {
        "has_near_event": bool(event_context.get("has_near_event")),
        "event_type": event_context.get("event_type"),
        "days_to_event": event_context.get("days_to_event"),
        "event_time_label": event_context.get("event_time_label"),
        "entry_blocked": bool(event_context.get("entry_blocked")),
        "scale_in_blocked": bool(event_context.get("scale_in_blocked")),
        "position_size_multiplier": multiplier,
        "risk_policy": (
            "block_new_entry"
            if event_context.get("entry_blocked")
            else ("reduce_position_size" if multiplier < 1.0 else "none")
        ),
    }


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError("Could not locate JSON object in GPT response.")
        text = text[start : end + 1]

    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("GPT response was not a JSON object.")
    return payload


def _safe_error(exc: Exception) -> str:
    text = str(exc).strip()
    if not text:
        return exc.__class__.__name__
    if len(text) > 180:
        text = f"{text[:180]}..."
    return f"{exc.__class__.__name__}: {text}"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _score_or_none(value: Any) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if numeric != numeric:
        return None
    return round(min(max(numeric, 0.0), 100.0), 2)


def _confidence_or_none(value: Any) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if numeric != numeric:
        return None
    if numeric > 1.0:
        numeric = numeric / 100.0
    return round(min(max(numeric, 0.0), 1.0), 4)


def _dedupe(values: list[str]) -> list[str]:
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _normalize_kis_position(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    raw_symbol = raw.get("symbol") or raw.get("pdno") or raw.get("code")
    symbol = str(raw_symbol or "").strip()
    if not symbol:
        return None
    if symbol.isdigit() and len(symbol) < 6:
        symbol = symbol.zfill(6)
    return {
        "symbol": symbol,
        "name": raw.get("name") or raw.get("prdt_name"),
        "qty": to_float(raw.get("qty") or raw.get("hldg_qty") or 0),
        "avg_entry_price": to_float(raw.get("avg_entry_price") or raw.get("pchs_avg_pric") or 0),
        "current_price": to_float(
            raw.get("current_price") or raw.get("prpr") or raw.get("stck_prpr") or 0
        ),
        "market_value": to_float(raw.get("market_value") or raw.get("evlu_amt") or 0),
        "unrealized_pl": to_float(raw.get("unrealized_pl") or raw.get("evlu_pfls_amt") or 0),
        "unrealized_plpc": to_float(raw.get("unrealized_plpc") or raw.get("evlu_pfls_rt") or 0),
    }
