from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time as wall_time, timedelta
from functools import partial

from openai import APIError, APIStatusError, APITimeoutError, OpenAI
from sqlalchemy import and_, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import sessionmaker

from app.core.constants import AI_WEIGHT, QUANT_WEIGHT, REJECTED_RESEARCH_POLICY
from app.db.models import AutomationSchedulerSlot, KisGptShadowObservation, KisGptShadowRequest, QuantABObservation
from app.schemas.kis_gpt_shadow import KisGptAnalysisSettings
from app.services.kis_corporate_event_service import corporate_context
from app.services.kis_gpt_shadow_market_data import KisShadowMarketData, load_sector_mapping
from app.services.kis_reversal_history_cache import KisReversalHistoryCache, history_cache_path
from app.services.kis_shadow_quote import QUOTE_MAX_AGE_SECONDS
from app.services.kis_gpt_usage import (
    EFFORTS, ShadowRequestError, budget_limit, monthly_profile_estimate, provider_error,
    read_pricing, reserve_request, safe_model, settle_request, token_cost, usage_record, validate_v2_model,
)
from app.services.kis_stop_loss_aware_feature_service import (
    KST, MINUTE, adjusted_daily, aligned_returns, build_features, completed_frames, minute_bars, number, timestamp,
    indicator_context, timeframe_contexts,
)
from app.services.market_calendar_service import MarketCalendarService
from app.services.reversal_quant_service import _normalize_daily
from app.services.reversal_quant_v3_service import (
    MIN_HISTORY, TARGET_HISTORY, ReversalQuantV3Service, c_v3_fields, session_minute_coverage,
)

logger = logging.getLogger(__name__)
SCORE_VERSION = "stop-loss-aware-v2.1"
LEGACY_PROMPT_VERSION = "stop-loss-aware-ko-v2.1"
PROMPT_VERSION = "stop-loss-aware-ko-v2.2-c-v3"
V2_EXPERIMENT = "shadow_configured_v2"
SCHEDULED_SCAN_TRIGGERS = ("automation_scheduler", "user_scheduler")
REJECTED_RESEARCH_MIN_SCORE = 60
METHOD_EXPERIMENT = "shadow_v2_prompt_v1_model_v1"
MAX_OUTPUT_TOKENS = 3072
MAX_INPUT_BYTES = 24000
QUOTE_PROVENANCE = (
    "quote_request_started_at", "quote_received_at", "quote_event_at", "quote_timestamp_source",
    "quote_timestamp_verified", "quote_broker_time", "quote_age_seconds", "quote_future_delta_seconds",
    "quote_event_after_receipt_seconds", "daily_received_at", "minute_received_at",
)
CURRENT_COVERAGE = (
    "current_session_expected_minutes", "current_session_received_minutes",
    "current_session_missing_minutes", "current_session_conflicting_duplicates",
)
WEIGHTS = {
    "stop_loss_safety_score": 30,
    "reversal_continuation_score": 25,
    "volatility_fit_score": 15,
    "profit_potential_score": 15,
    "sector_strength_score": 10,
    "corporate_event_score": 5,
}
_LOOP = None
_openai_activity = threading.Condition()
_production_gpt_inflight = 0


@contextmanager
def production_gpt_request():
    global _production_gpt_inflight
    with _openai_activity:
        _production_gpt_inflight += 1
    try:
        yield
    finally:
        with _openai_activity:
            _production_gpt_inflight -= 1
            _openai_activity.notify_all()


def schedule_snapshot(profile, decision, slot, market_session, *, user_scheduled):
    settings = profile.get("effective_settings") or profile.get("automation_settings") or profile.get("settings") or {}
    gpt = KisGptAnalysisSettings.model_validate(settings.get("gpt_analysis", {})).model_dump()
    exit_settings = settings.get("exit") or {}
    sl = number(exit_settings.get("stop_loss_pct"))
    tp = number(exit_settings.get("take_profit_pct"))
    opens = timestamp(f"{decision.date()}T{market_session.get('regular_open') or '09:00'}")
    closes = timestamp(f"{decision.date()}T{market_session.get('effective_close') or market_session.get('regular_close') or '15:30'}")
    calendar = MarketCalendarService()
    regular_session = opens is not None and closes is not None and opens <= decision < closes and (
        calendar.is_trading_day("KR", decision)
    )
    next_check = None
    next_check_kind = None
    checks = []
    if regular_session and user_scheduled:
        times = (settings.get("entry") or {}).get("analysis_times") or []
        cutoff = (settings.get("entry") or {}).get("no_new_entry_after") or "14:00"
        checks = sorted(at for value in times if value < cutoff
                        and (at := timestamp(f"{decision.date()}T{value}")) and decision < at < closes)
        next_check = checks[0] if checks else None
        next_check_kind = "scheduled_user_slot"
    elif regular_session:
        at = decision + timedelta(minutes=30)
        next_check = at if at < closes else None
        next_check_kind = "estimated_30m_from_hypothetical_fill"
    horizons = {}
    for period in ("short", "long"):
        minutes = gpt[f"gpt_{period}_horizon_minutes"]
        checkpoint = decision + minutes * MINUTE
        horizons[period] = {
            "minutes": minutes, "checkpoint_at": checkpoint.isoformat(),
            "status": "available" if regular_session and checkpoint <= closes else
            "session_truncated" if regular_session else "unavailable",
        }
    return {
        **gpt, "profile_id": profile["id"], "profile_version": profile.get("updated_at"),
        "owner_user_id": profile.get("owner_user_id"), "scheduler_slot": slot,
        "stop_loss_enabled": exit_settings.get("stop_loss_enabled"),
        "take_profit_enabled": exit_settings.get("take_profit_enabled"),
        "effective_stop_loss_pct": abs(sl) / 100 if sl is not None and 0 < abs(sl) <= 50 else None,
        "effective_take_profit_pct": tp / 100 if tp is not None and 0 < tp <= 15 else None,
        "session_open": opens.isoformat() if opens else None,
        "session_close": closes.isoformat() if closes else None,
        "remaining_regular_session_minutes": int((closes - decision) / MINUTE) if regular_session else 0,
        "regular_session": regular_session,
        "analysis_horizons": horizons,
        "next_position_management_at": next_check.isoformat() if next_check else None,
        "next_position_management_kind": next_check_kind,
        "position_management_checkpoints": [at.isoformat() for at in checks],
        "stop_loss_monitoring_mode": "profile_slots" if user_scheduled else "per_position_30m_due_check",
        "stop_loss_execution_mode": "periodic_guarded_sell_with_execution_authority",
    }


def score_judgments(payload, price_action_support, available_horizons=("short", "long")):
    scores = {}
    for horizon in ("short", "long"):
        if horizon not in available_horizons:
            continue
        verdict = payload.get(horizon)
        if not isinstance(verdict, dict) or not isinstance(verdict.get("price_action_supported"), bool):
            raise ValueError("invalid_horizon_judgment")
        components = verdict.get("component_scores")
        if not isinstance(components, dict) or set(components) != set(WEIGHTS):
            raise ValueError("invalid_component_keys")
        if any(type(value) not in (int, float) or not 0 <= value <= 100 for value in components.values()):
            raise ValueError("invalid_component_score")
        risk = verdict.get("stop_loss_risk_level")
        event_risk = verdict.get("corporate_event_risk_level")
        if risk not in ("low", "medium", "high", "unavailable") or event_risk not in (
            "low", "medium", "high", "unavailable"
        ):
            raise ValueError("invalid_risk_level")
        weighted = sum(components[key] * weight for key, weight in WEIGHTS.items()) / 100
        if (not price_action_support or not verdict["price_action_supported"] or risk == "high"
                or components["stop_loss_safety_score"] < 50 or components["reversal_continuation_score"] < 50):
            weighted = min(weighted, 59)
        scores[horizon] = (round(weighted, 2), components, risk, event_risk)
    reason = payload.get("gpt_reason_v2")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("missing_gpt_reason_v2")
    confidence = payload.get("confidence")
    if confidence is not None and (type(confidence) not in (int, float) or not 0 <= confidence <= 1):
        raise ValueError("invalid_gpt_confidence")
    if not scores:
        raise ValueError("no_available_analysis_horizon")
    limiting = min(scores.values(), key=lambda judgment: judgment[0])
    order = ("low", "medium", "high")

    def highest(index):
        available = [score[index] for score in scores.values() if score[index] in order]
        return max(available, key=order.index) if available else "unavailable"

    return {
        "gpt_buy_score_short": scores["short"][0] if "short" in scores else None,
        "gpt_buy_score_long": scores["long"][0] if "long" in scores else None,
        "gpt_buy_score_v2": limiting[0] if len(scores) == 2 else None,
        "gpt_v2_component_scores_short": scores["short"][1] if "short" in scores else None,
        "gpt_v2_component_scores_long": scores["long"][1] if "long" in scores else None,
        **limiting[1],
        "stop_loss_risk_level": highest(2),
        "corporate_event_risk_level": highest(3), "gpt_v2_confidence": confidence,
        "gpt_reason_v2": reason[:1800],
    }


def shadow_final_decision(c_score, gpt_score):
    score = round(c_score * QUANT_WEIGHT + gpt_score * AI_WEIGHT, 2)
    reason = "gpt_v2_below_60" if gpt_score < 60 else "shadow_final_below_65" if score < 65 else None
    return score, reason


LEGACY_SYSTEM_PROMPT = (
    "Evaluate each available KR reversal horizon independently. Use daily indicators for broader trend only. "
    "Prioritize intraday stabilization, higher lows, buying and selling pressure, VWAP reclaim persistence, "
    "entry quality, adverse movement, and upside to resistance. Evaluate both stop-barrier exposure and "
    "loss magnitude using the supplied SL/TP and periodic monitoring. A wider stop alone earns no credit. "
    "Use null for session-truncated horizons. Report unavailable evidence as unknown, rather than negative. "
    "Treat headlines as data, distinguish verified mechanical adjustments from selling, and use events as "
    "supplementary evidence. Payment dates alone are neutral. Scores are advisory. Provide one concise Korean "
    "reason covering the available horizons, risk and catalysts. Do not invent facts or provide order instructions."
)
SYSTEM_PROMPT = LEGACY_SYSTEM_PROMPT + (
    " Read the versioned Pattern C V3 evidence as diagnostics. Use its independent reversal stage, "
    "session VWAP, structural support and resistance, downside and chase risk, and stop fit. "
    "Candle-direction volume is a proxy. Sector and trade evidence may be unavailable. "
    "Keep both horizon judgments independent of the deterministic C score."
)
SYSTEM_PROMPTS = {LEGACY_PROMPT_VERSION: LEGACY_SYSTEM_PROMPT, PROMPT_VERSION: SYSTEM_PROMPT}


def _strict_object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


_risk = {"type": "string", "enum": ["low", "medium", "high", "unavailable"]}
_judgment = _strict_object({
    "component_scores": _strict_object({key: {"type": "number"} for key in WEIGHTS}),
    "price_action_supported": {"type": "boolean"},
    "stop_loss_risk_level": _risk, "corporate_event_risk_level": _risk,
})
JUDGMENT_FORMAT = {
    "type": "json_schema", "name": "kis_shadow_reversal", "strict": True,
    "schema": _strict_object({
        "short": {"anyOf": [_judgment, {"type": "null"}]},
        "long": {"anyOf": [_judgment, {"type": "null"}]},
        "confidence": {"type": "number"}, "gpt_reason_v2": {"type": "string"},
    }),
}


class StopLossGptAdvisor:
    def __init__(self, settings, *, model=None, effort=None, experiment=V2_EXPERIMENT, client_factory=None,
                 prompt_version=PROMPT_VERSION):
        self.settings = settings
        self.model = model if model is not None else settings.openai_v2_model
        self.effort = effort if effort is not None else settings.openai_v2_reasoning_effort
        self.experiment = experiment
        self.pricing = read_pricing(settings)
        self.client_factory = client_factory or OpenAI
        self.prompt_version = prompt_version

    def analyze(self, evidence, timeout, *, sessions=None, request_key=None, observation_key=None,
                profile_id=None, comparison=False, on_request_start=None, research_day=None, deadline_at=None):
        deadline = time.perf_counter() + timeout
        if deadline_at is not None:
            deadline = min(deadline, deadline_at)
        validate_v2_model(self.model, self.effort)
        if not self.settings.openai_api_key:
            raise ShadowRequestError("openai_not_configured")
        limit = budget_limit(self.settings)
        prompt = json.dumps({**evidence, "component_weights": WEIGHTS}, ensure_ascii=False,
                            allow_nan=False, separators=(",", ":"))
        instructions = SYSTEM_PROMPTS[self.prompt_version]
        input_bytes = len(prompt.encode("utf-8")) + len(instructions.encode("utf-8"))
        if input_bytes > MAX_INPUT_BYTES:
            raise ShadowRequestError("openai_v2_input_too_large")
        estimate = token_cost(self.pricing, self.model, input_bytes + 1024, 0, MAX_OUTPUT_TOKENS)
        requested_at = datetime.now(KST)
        if research_day is not None and requested_at.date().isoformat() != research_day:
            raise ShadowRequestError("rejected_research_outside_trading_day")
        if sessions is not None:
            reserve_request(sessions, key=request_key, observation_key=observation_key, profile_id=profile_id,
                            month=requested_at.strftime("%Y-%m"), estimate=estimate, limit=limit,
                            research_day=research_day)
        started = None
        response = None
        scores = None
        terminal = "failed"
        known_unbilled = False
        try:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                terminal = "openai_v2_request_timeout"
                raise TimeoutError
            with self.client_factory(api_key=self.settings.openai_api_key, max_retries=0, timeout=remaining) as client:
                if on_request_start is not None:
                    on_request_start()
                started = time.perf_counter()
                response = client.responses.create(
                    model=self.model, reasoning={"effort": self.effort}, instructions=instructions,
                    input=prompt, text={"format": JUDGMENT_FORMAT}, service_tier="default",
                    max_output_tokens=MAX_OUTPUT_TOKENS, store=False,
                )
            if getattr(response, "model", None) != self.model:
                raise ShadowRequestError("openai_v2_exact_model_mismatch")
            available = tuple(name for name, info in evidence["effective_schedule_snapshot"]["analysis_horizons"].items()
                              if info["status"] == "available")
            parsed = json.loads(response.output_text)
            if type(parsed.get("confidence")) not in (float, int):
                raise ValueError("missing_confidence")
            scores = score_judgments(parsed, evidence["features"]["price_action_support"], available)
            if time.perf_counter() > deadline:
                terminal = "openai_v2_request_timeout"
                raise TimeoutError
            terminal = "completed" if len(available) == 2 else "partial"
        except APIError as exc:
            terminal = provider_error(exc)
            known_unbilled = isinstance(exc, APIStatusError) and 400 <= exc.status_code < 500 and exc.status_code != 408
            raise ShadowRequestError(terminal) from None
        except ShadowRequestError as exc:
            terminal = str(exc)
            raise
        except (AttributeError, TypeError, ValueError, KeyError):
            terminal = "openai_v2_invalid_structured_output"
            raise ShadowRequestError(terminal) from None
        finally:
            usage = usage_record(
                model=self.model, effort=self.effort, prompt_version=self.prompt_version, scoring_version=SCORE_VERSION,
                pricing=self.pricing, response=response, started=started, requested_at=requested_at,
                status=terminal, experiment=self.experiment,
            )
            if sessions is not None:
                settle_request(sessions, request_key, usage, comparison=scores if comparison else None,
                               known_unbilled=known_unbilled or started is None)
        return {**scores, "gpt_v2_usage": usage}


@dataclass(frozen=True)
class ShadowSnapshot:
    run_key: str
    decision: datetime
    started: float
    frozen_at: float
    payload_json: str


def _metrics(**values):
    return {
        "parallel_execution_enabled": True, "kis_request_count": 0, "openai_request_count": 0,
        "cache_hit_count": 0, "cache_miss_count": 0, "shadow_timeout_count": 0,
        "shadow_capacity_skip_count": 0, **values,
    }


def _base(snapshot, schedule, item, settings):
    return {
        "gpt_score_version": SCORE_VERSION, "prompt_version": PROMPT_VERSION,
        **c_v3_fields("analysis_pending"), "legacy_c_score_version": "c-15m30m-v1",
        "snapshot_id": snapshot.run_key, "decision_timestamp": snapshot.decision.isoformat(),
        "symbol": item["symbol"], "a_rank": item["a_rank"], "a_quant_buy_score": item["a_score"],
        "effective_schedule_snapshot": schedule,
        **{key: schedule[key] for key in ("effective_stop_loss_pct", "effective_take_profit_pct",
                                         "gpt_short_horizon_minutes", "gpt_long_horizon_minutes")},
        **dict.fromkeys(("gpt_buy_score_short", "gpt_buy_score_long", "gpt_buy_score_v2",
                         "gpt_v2_component_scores_short", "gpt_v2_component_scores_long",
                         "stop_loss_risk_level", "corporate_event_risk_level", *WEIGHTS,
                         "estimated_entry_price", "estimated_stop_loss_price",
                         "estimated_take_profit_price", "gpt_reason_v2", "final_score_v2",
                         "shadow_eligible", "shadow_rank", "shadow_final_score")),
        "corporate_events": [], "data_quality": "unavailable", "missing_inputs": [],
        "historical_30m_required": MIN_HISTORY, "historical_30m_target": TARGET_HISTORY,
        "historical_readiness": None,
        "strict_match_eligible": False,
        **dict.fromkeys(("primary_failure_reason", "all_detected_data_issues", "historical_session_count",
                         "historical_30m_count", "daily_bar_count", *CURRENT_COVERAGE)),
        "shadow_only": True,
        "gpt_v2_model": safe_model(settings.openai_v2_model),
        "gpt_v2_reasoning_effort": settings.openai_v2_reasoning_effort if settings.openai_v2_reasoning_effort in EFFORTS else None,
        "gpt_v2_experiment": V2_EXPERIMENT,
        "gpt_v2_usage": None, "analysis_horizons": schedule["analysis_horizons"],
        "gpt_v2_research": {
            "policy": REJECTED_RESEARCH_POLICY,
            "status": "ineligible" if settings.kis_gpt_shadow_rejected_research_enabled else "disabled",
            "reason": "critical_data_unavailable" if settings.kis_gpt_shadow_rejected_research_enabled else "policy_disabled",
            "data_eligible": False, "research_eligible": False, "selected": False, "request_count": 0,
        },
    }


class KisGptShadowWorker:
    def __init__(self, settings, *, advisor=None, market_data_factory=KisShadowMarketData, history_path=None):
        self.settings = settings
        self.closed = False
        workers = min(8, max(1, settings.kis_gpt_shadow_workers))
        queue = min(20, max(0, settings.kis_gpt_shadow_queue_size))
        self.runs = ThreadPoolExecutor(workers, thread_name_prefix="kis-shadow")
        self.run_capacity = threading.BoundedSemaphore(workers + queue)
        self.prefetch = ThreadPoolExecutor(1, thread_name_prefix="kis-shadow-prefetch")
        self.prefetch_capacity = threading.BoundedSemaphore(1)
        self.api = ThreadPoolExecutor(4, thread_name_prefix="kis-shadow-context")
        self.api_capacity = threading.BoundedSemaphore(4)
        self.kis_capacity = threading.Semaphore(min(4, max(0, settings.kis_gpt_shadow_kis_concurrency)))
        gpt = min(4, max(0, settings.kis_gpt_shadow_openai_concurrency))
        self.gpt = ThreadPoolExecutor(max(1, gpt), thread_name_prefix="kis-shadow-gpt")
        self.gpt_capacity = threading.Semaphore(gpt)
        self.advisor = advisor
        self.market_data_factory = market_data_factory
        self.lock = threading.Lock()
        self.cache = {}
        self.current_minutes = {}
        self.disclosures = {}
        self._premarket_day = None
        self._current_history = {}
        self.history = KisReversalHistoryCache(history_path, daily_budget=settings.kis_gpt_shadow_history_daily_requests)

    def close(self):
        self.closed = True
        self.runs.shutdown(wait=True)
        self.prefetch.shutdown(wait=True, cancel_futures=True)
        self.api.shutdown(wait=True, cancel_futures=True)
        self.gpt.shutdown(wait=True, cancel_futures=True)

    def publish_disclosures(self, run, symbol, payload):
        with self.lock:
            if run in self.disclosures:
                self.disclosures[run][symbol] = {
                    **payload, "retrieved_at": datetime.now(KST).isoformat(),
                }
            publication = max((when for item in payload.get("items", [])
                               if "배당" in (item.get("title") or "")
                               and (when := timestamp(item.get("published_at")))), default=None)
            key = ("dividend", (symbol, datetime.now(KST).date()))
            cached = self.cache.get(key)
            if cached and publication and cached[2] < publication <= datetime.now(KST):
                self.cache.pop(key)

    def submit(self, snapshot, bind):
        # Separate connections are mandatory. In-memory SQLite connections
        # cannot reliably share schema and transactions across worker threads.
        if self.closed or (bind.dialect.name == "sqlite" and bind.url.database in (None, "", ":memory:")):
            return False
        if not self.run_capacity.acquire(blocking=False):
            return False
        with self.lock:
            self.disclosures[snapshot.run_key] = {}
        try:
            sessions = sessionmaker(bind=bind)
            job = self.runs.submit(self._run, snapshot, sessions)
        except RuntimeError:
            self._done(snapshot.run_key)
            return False
        job.add_done_callback(lambda _: self._after_run(snapshot, sessions))
        return True

    def _after_run(self, snapshot, sessions):
        self._done(snapshot.run_key)
        if self.closed:
            return
        shared = json.loads(snapshot.payload_json)
        symbols = tuple(item["symbol"] for item in shared["candidates"][:5])
        day = snapshot.decision.date()
        if shared.get("runtime_a_rank_source") == "scheduled_runtime_top_five":
            with self.lock:
                self._current_history = {symbol: at for symbol, at in self._current_history.items()
                                         if at.date() == day and symbol not in symbols}
                self._current_history.update(dict.fromkeys(reversed(symbols), snapshot.decision))
                self._current_history = dict(list(self._current_history.items())[-15:])
            symbols = ()
        task = self._submit_bounded(self.prefetch, self.prefetch_capacity,
                                    partial(self._warm_history, sessions, symbols, day, exclude=snapshot.run_key))
        if task is None:
            logger.info("C V3 history warm-up deferred trading_date=%s reason=prefetch_worker_busy", day)

    def _warm_history(self, sessions, symbols, day, *, cutoff=None, exclude=None):
        try:
            market = self.market_data_factory(self.settings, sessions, self.kis_capacity)
            self._prepare_history(market, sessions, symbols, day, cutoff=cutoff, exclude=exclude)
        except Exception as exc:
            logger.warning("C V3 history warm-up failed error_type=%s", type(exc).__name__)

    @staticmethod
    def _prior_top_five(sessions, cutoff, *, exclude=None):
        # The runtime list was frozen before C filtering. The numeric ABC rank
        # is usable only as explicitly labeled fallback when that list is absent.
        row = QuantABObservation
        actual = and_(row.provider == "kis", row.market == "KR", row.authoritative_variant == "A",
                      row.trigger_source.in_(SCHEDULED_SCAN_TRIGGERS),
                      row.observed_at < cutoff, row.observed_at >= cutoff - timedelta(days=7),
                      row.created_at <= cutoff.astimezone(UTC))
        if exclude:
            actual = and_(actual, row.run_key != exclude)
        metadata = row.intraday_snapshot_metadata_json
        order = (row.observed_at.desc(), row.id.desc())
        ranked = {}
        runs = set()
        with sessions() as db:
            for run, raw in db.execute(select(row.run_key, metadata).where(
                    actual, metadata.contains('"a_top_symbols"')).order_by(*order).limit(60)):
                if run in runs:
                    continue
                try:
                    saved = json.loads(raw).get("gpt_shadow") or {}
                    ordered = saved.get("a_top_symbols")
                    if (not isinstance(ordered, list) or not 1 <= len(ordered) <= 5
                            or any(not isinstance(symbol, str) or not symbol.isascii()
                                   or not symbol.isdecimal() or len(symbol) != 6 for symbol in ordered)):
                        continue
                    captured = timestamp(saved.get("runtime_a_rank_captured_at"))
                    if captured and captured >= cutoff:
                        continue
                except (AttributeError, ValueError, TypeError):
                    continue
                runs.add(run)
                for symbol in ordered:
                    ranked.setdefault(symbol, None)
                if len(runs) >= 3:
                    break
            if ranked:
                return tuple(ranked), ()
            fallback = and_(actual, row.a_rank.between(1, 5))
            latest = select(row.run_key).where(fallback).order_by(*order).limit(1)
            return (), tuple(db.scalars(select(row.symbol).where(
                fallback, row.run_key == latest.scalar_subquery()).order_by(row.a_rank, row.symbol).limit(5)))

    def _prepare_history(self, market, sessions, symbols, day, *, cutoff=None, exclude=None):
        cutoff = cutoff or min(datetime.now(KST), datetime.combine(day + timedelta(days=1), wall_time.min, KST))
        priority, fallback = self._prior_top_five(sessions, cutoff, exclude=exclude)
        with self.lock:
            current = tuple(symbol for symbol, at in reversed(self._current_history.items())
                            if at.date() == day and at <= cutoff)
        # Pass only symbol IDs into the shared public history cache.
        self.history.warm(market, (*symbols, *fallback), day, closed=lambda: self.closed,
                          priority=priority, current=current)

    def prefetch_premarket(self, now, sessions):
        if self.closed or not self.settings.kis_enabled or not 8 <= now.hour < 9 or now.weekday() >= 5:
            return
        day = now.date()
        with self.lock:
            if self._premarket_day == day:
                return
            task = self._submit_bounded(self.prefetch, self.prefetch_capacity, partial(self._premarket, sessions, now))
            if task is not None:
                self._premarket_day = day

    def _premarket(self, sessions, now):
        try:
            if MarketCalendarService().is_trading_day("KR", now):
                self._warm_history(sessions, (), now.date(), cutoff=now)
        except Exception as exc:
            logger.warning("C V3 premarket history failed error_type=%s", type(exc).__name__)

    def _done(self, run_key):
        with self.lock:
            self.disclosures.pop(run_key, None)
        self.run_capacity.release()

    @staticmethod
    def _submit_bounded(executor, capacity, fn):
        if not capacity.acquire(blocking=False):
            return None
        try:
            task = executor.submit(fn)
        except RuntimeError:
            capacity.release()
            return None
        task.add_done_callback(lambda _: capacity.release())
        return task

    def _fetch(self, name, key, ttl, fn, *, decision=None):
        cache_key = (name, key)
        with self.lock:
            now = time.perf_counter()
            cached = self.cache.get(cache_key)
            if cached and cached[0] >= now:
                future = cached[1]
                data, _count = self._input(future, now) if future.done() else (None, 0)
                success = data is not None and (name != "dividend" or data[1] is not None)
                recent = now - (cached[0] - ttl) < 10
                if (success or recent) and (decision is None or (future.done() and cached[2] <= decision)):
                    return future, "hit"
                if not future.done() or recent:
                    return future, "after_decision"
            future = self._submit_bounded(self.api, self.api_capacity, fn)
            if future is None:
                return None, "skipped_capacity"
            if len(self.cache) >= 512:
                self.cache.pop(next(iter(self.cache)))
            self.cache[cache_key] = (now + ttl, future, datetime.now(KST))
            return future, "miss"

    def prefetch_dividends(self, symbols, analysis_date, bind):
        if self.closed or not self.settings.kis_enabled or not symbols:
            return
        if bind.dialect.name == "sqlite" and bind.url.database in (None, "", ":memory:"):
            return
        sessions = sessionmaker(bind=bind)
        market = self.market_data_factory(self.settings, sessions, self.kis_capacity)
        selected = tuple(symbols[:5])
        self._submit_bounded(self.prefetch, self.prefetch_capacity,
                             partial(self._prefetch, market, sessions, selected, analysis_date))

    def _prefetch(self, market, sessions, symbols, analysis_date):
        try:
            self._prepare_history(market, sessions, symbols, analysis_date)
        except Exception as exc:
            logger.warning("C V3 watchlist warm-up failed error_type=%s", type(exc).__name__)
        ttl = min(86400, max(60, self.settings.kis_gpt_shadow_calendar_ttl_seconds))
        spacing = max(2.0, 2 * self.settings.kis_read_only_min_interval_seconds)
        start, end = analysis_date - timedelta(days=7), analysis_date + timedelta(days=30)
        for symbol in symbols:
            if self.closed:
                return
            # Let the existing universe refresh and any account reads take
            # precedence. One bounded attempt at each symbol.
            time.sleep(min(spacing, 3.0))
            deadline = time.perf_counter() + 3.0
            future, _ = self._fetch("dividend", (symbol, analysis_date), ttl,
                                    partial(market.dividend, symbol, start, end, deadline))
            self._input(future, deadline)

    @staticmethod
    def _input(future, deadline):
        if future is None:
            return None, 0
        try:
            return future.result(max(0, deadline - time.perf_counter()))
        except Exception:
            return None, 0

    def _run(self, snapshot, session_factory):
        run_started = time.perf_counter()
        run_started_at = datetime.now(KST).isoformat()
        shared = json.loads(snapshot.payload_json)
        schedule = shared["schedule"]
        total_deadline = snapshot.frozen_at + min(120.0, max(1.0, self.settings.kis_gpt_shadow_deadline_seconds))
        deadline = total_deadline - .15
        results = [_base(snapshot, schedule, item, self.settings) for item in shared["candidates"]]
        for item, result in zip(shared["candidates"], results):
            result.update({key: item.get(key) for key in QUOTE_PROVENANCE})
            result.update(shared.get("timing", {}), shadow_analysis_started_at=run_started_at,
                          price_captured_at=item.get("captured_at"),
                          runtime_a_rank=item["a_rank"] if shared.get("runtime_a_rank_source") else None,
                          runtime_a_rank_source=shared.get("runtime_a_rank_source") or "unavailable")
        shared["performance"]["shadow_queue_wait_ms"] = round((run_started - snapshot.frozen_at) * 1000, 2)
        try:
            self._persist(session_factory, snapshot, schedule, results, pending=True)
        except Exception:
            logger.exception("Could not record pending KIS GPT shadow observations")
        try:
            market = self.market_data_factory(self.settings, session_factory, self.kis_capacity)
            mapping = load_sector_mapping(self.settings.kis_gpt_shadow_master_dir, snapshot.decision)
            research = []
            for item, result in zip(shared["candidates"], results):
                try:
                    item["sector_code"], item["broad_index_code"], master_name = mapping.get(
                        item["symbol"], (None, None, None)
                    )
                    if master_name and not item.get("name"):
                        item.update(name=master_name, name_source="kis_stock_master")
                    nomination = self._candidate(snapshot, shared, item, result, session_factory, market, deadline)
                    if nomination:
                        research.append((result, *nomination))
                except (TimeoutError, APITimeoutError):
                    result.update(gpt_v2_status="timeout", failure_reason="shadow_deadline_exceeded")
                    result.setdefault("performance", _metrics())["shadow_timeout_count"] = 1
                except ShadowRequestError as exc:
                    reason = str(exc)
                    status = "unavailable"
                    if reason in {"shadow_budget_exceeded", "shadow_request_already_recorded",
                                  "openai_v2_capacity_or_quota", "openai_lane_busy"}:
                        status = "skipped_capacity"
                    elif reason == "openai_v2_request_timeout":
                        status = "timeout"
                        result.setdefault("performance", _metrics())["shadow_timeout_count"] = 1
                    elif reason in {"openai_v2_invalid_structured_output", "openai_v2_request_failed"}:
                        status = "failed"
                    result.update(gpt_v2_status=status, failure_reason=reason)
                except Exception as exc:
                    result.update(gpt_v2_status="failed", failure_reason=type(exc).__name__)
                if result["c_v3_block_reasons"] == ["analysis_pending"]:
                    result["c_v3_block_reasons"] = [result.get("failure_reason") or "c_v3_analysis_unavailable"]
                result["primary_failure_reason"] = result.get("failure_reason")
                result["duration_ms"] = round((time.perf_counter() - snapshot.frozen_at) * 1000, 2)
                metrics = result.setdefault("performance", _metrics())
                metrics["v2_decision_ready_ms"] = round((time.perf_counter() - snapshot.started) * 1000, 2)
            if research:
                self._run_rejected_research(snapshot, schedule, results, research, session_factory, deadline)
            ranked = sorted(
                (row for row in results if row["shadow_eligible"] is True),
                key=lambda row: (-row["final_score_v2"], row["a_rank"]),
            )
            for rank, row in enumerate(ranked, 1):
                row["shadow_rank"] = rank
        finally:
            total = round((time.perf_counter() - snapshot.started) * 1000, 2)
            for row in results:
                row.setdefault("performance", _metrics())["total_pipeline_ms"] = total
                row.setdefault("gpt_v2_status", "failed")
            try:
                persistence_started = time.perf_counter()
                self._persist(session_factory, snapshot, schedule, results, deadline=total_deadline)
                logger.info("C V3 shadow finished run=%s elapsed_ms=%.1f terminal_persistence_ms=%.1f kis_requests=%s openai_requests=%s",
                            snapshot.run_key, (time.perf_counter() - snapshot.frozen_at) * 1000,
                            (time.perf_counter() - persistence_started) * 1000,
                            sum(row["performance"]["kis_request_count"] for row in results),
                            sum(row["performance"]["openai_request_count"] for row in results))
            except Exception:
                logger.exception("Could not record terminal KIS GPT shadow observations")

    def _reuse_current_minutes(self, item, opened, cutoff, received):
        key = (item["symbol"], opened)
        rows = []
        for row in item["minute"]:
            at = timestamp(row.get("timestamp") or row.get("datetime"))
            available = timestamp(row.get("available_at")) or received
            if at and opened <= at <= cutoff - MINUTE and (available is None or at + MINUTE <= available <= cutoff):
                rows.append(row)
        # Store only dated availability evidence, so later snapshots cannot
        # insert revised bars into a replay with an earlier feature cutoff.
        with self.lock:
            known = self.current_minutes.pop(key, {})
            for row in rows:
                available = timestamp(row.get("available_at")) or received
                if available:
                    token = tuple(str(row.get(field)) for field in ("timestamp", "datetime", "open", "high", "low", "close", "volume"))
                    if token in known:
                        available = min(available, known[token][0])
                    if token in known or len(known) < 1200:
                        known[token] = (available, row)
            self.current_minutes[key] = known
            while len(self.current_minutes) > 64:
                self.current_minutes.pop(next(iter(self.current_minutes)))
            cached = [row for available, row in known.values() if available <= cutoff]
        return rows + cached

    def _candidate(self, snapshot, shared, item, result, session_factory, market, deadline):
        if time.perf_counter() >= deadline:
            raise TimeoutError
        decision, symbol = snapshot.decision, item["symbol"]
        schedule = shared["schedule"]
        opened, closed = timestamp(schedule["session_open"]), timestamp(schedule["session_close"])
        result["performance"] = performance = _metrics(**shared["performance"])
        # Legacy in-memory snapshots are supported for replay. A clock without
        # provenance in a new snapshot can never authorize the quoted price.
        quote_at = timestamp(item.get("quote_event_at") or item.get("quote_at"))
        quote_invalid = bool(item.get("quote_timestamp_failure") or (
            quote_at and not 0 <= (decision - quote_at).total_seconds() <= QUOTE_MAX_AGE_SECONDS))
        quote_fresh = bool(item.get("quote_timestamp_verified", item.get("point_in_time_quote"))
                           and quote_at and not quote_invalid)
        captured = timestamp(item.get("captured_at"))
        daily_received = timestamp(item.get("daily_received_at")) or captured
        minute_received = timestamp(item.get("minute_received_at"))
        daily_after = bool(daily_received and daily_received > decision)
        minute_after = bool(minute_received and minute_received > decision)
        history, readiness = self.history.read(symbol, decision)
        historical_count = sum(len(session[30]) for session in history) if history is not None else None
        raw_minute = []
        candles, coverage = {}, {}
        if opened and closed and not minute_after:
            minute_started = time.perf_counter()
            raw_minute = self._reuse_current_minutes(item, opened, min(decision, closed), minute_received)
            performance["current_minute_reuse_ms"] = round((time.perf_counter() - minute_started) * 1000, 2)
            if raw_minute or item.get("minute_observed", True):
                candles, coverage = session_minute_coverage(raw_minute, opened, min(decision, closed))
        daily_dates = {day.date() for row in item["daily"]
                       if (day := timestamp(row.get("timestamp") or row.get("date"))) and day.date() < decision.date()
                       and (number(row.get("close")) or 0) > 0} if (
                           not daily_after and item.get("daily_observed", True)) else None
        result.update(
            historical_session_count=len(history) if history is not None else None,
            historical_30m_count=historical_count,
            historical_readiness=readiness,
            daily_bar_count=len(daily_dates) if daily_dates is not None else None,
            **{key: coverage.get(key) for key in CURRENT_COVERAGE},
        )
        issues = [
            reason for reason, detected in (
                ("stale_or_future_quote", quote_invalid),
                ("unverified_quote_timestamp", not quote_fresh and not quote_invalid),
                ("adjusted_daily_snapshot_after_decision" if item.get("daily_price_basis") == "kis_adjusted"
                 else "daily_snapshot_after_decision", daily_after),
                ("minute_snapshot_after_decision", minute_after),
                ("historical_cache_unavailable", history is None),
                ("insufficient_historical_macd_warmup", historical_count is not None and historical_count < MIN_HISTORY),
                ("missing_conflicting_or_stale_session_minutes", coverage.get("current_session_missing_minutes")
                 or coverage.get("current_session_conflicting_duplicates")),
                ("insufficient_completed_daily_history", daily_dates is not None and len(daily_dates) < 24),
            ) if detected
        ]
        result["all_detected_data_issues"] = issues
        entry = number(item.get("proposed_entry_price")) if quote_fresh else None
        source = "proposed_entry" if entry and entry > 0 else "estimated_current_price"
        if source == "estimated_current_price":
            if quote_fresh:
                entry = number(item["price"])
            elif candles:
                entry = candles[max(candles)]["close"]
                source = "estimated_last_completed_minute_close"
        observed_sl = schedule["effective_stop_loss_pct"] if schedule["stop_loss_enabled"] else None
        observed_tp = schedule["effective_take_profit_pct"] if schedule["take_profit_enabled"] else None
        if entry and entry > 0 and not (quote_invalid or daily_after or minute_after):
            result.update(estimated_entry_price=entry,
                          estimated_stop_loss_price=entry * (1 - observed_sl) if observed_sl is not None else None,
                          estimated_take_profit_price=entry * (1 + observed_tp) if observed_tp is not None else None,
                          entry_reference_source=source)
        available_horizons = [name for name, info in schedule["analysis_horizons"].items()
                              if info["status"] == "available"]
        if quote_invalid or daily_after or minute_after or history is None:
            reason = issues[0] if quote_invalid else next(issue for issue in issues if issue in {
                "adjusted_daily_snapshot_after_decision", "daily_snapshot_after_decision",
                "minute_snapshot_after_decision", "historical_cache_unavailable",
            })
            result.update(**c_v3_fields(reason), gpt_v2_status="unavailable", failure_reason=reason,
                          shadow_eligible=False, missing_inputs=issues)
            return
        scorer = ReversalQuantV3Service()
        scoring = dict(raw_minute=raw_minute, daily=item["daily"], history=history,
                       schedule=schedule, decision=decision, entry=entry,
                       quote_at=quote_at if quote_fresh else None)
        if (historical_count < MIN_HISTORY or not candles
                or not entry or not schedule["regular_session"] or observed_sl is None or observed_tp is None
                or coverage.get("current_session_missing_minutes") or coverage.get("current_session_conflicting_duplicates")):
            c_started = time.perf_counter()
            c = scorer.score(**scoring)
            performance["c_v3_ms"] = round((time.perf_counter() - c_started) * 1000, 2)
            result.update(**c, gpt_v2_status="unavailable", shadow_eligible=False,
                          failure_reason=next(iter(c["c_v3_block_reasons"]), "c_v3_critical_inputs_unavailable"),
                          missing_inputs=c["c_v3_block_reasons"])
            return
        context_started = time.perf_counter()
        ttl = min(86400, max(60, self.settings.kis_gpt_shadow_calendar_ttl_seconds))
        days = schedule["gpt_event_lookahead_days"]
        start, end = decision.date() - timedelta(days=7), decision.date() + timedelta(days=30)
        dividend, dividend_cache = self._fetch(
            "dividend", (symbol, decision.date()), ttl, partial(market.dividend, symbol, start, end, deadline),
            decision=decision,
        )
        sector_code = item.get("sector_code")
        sector, sector_cache = self._fetch(
            "sector", (sector_code, decision), 600, partial(market.sector, sector_code, decision, deadline),
        ) if sector_code else (None, "mapping_unavailable")
        broad_code = item.get("broad_index_code")
        broad, broad_cache = self._fetch(
            "sector", (broad_code, decision), 600, partial(market.sector, broad_code, decision, deadline),
        ) if broad_code else (None, "mapping_unavailable")
        strength = self._submit_bounded(self.api, self.api_capacity,
                                        partial(market.execution_strength, symbol, decision, deadline))
        frames = completed_frames(candles, opened)
        daily = _normalize_daily(item["daily"], before=decision.date())
        missing = ["executed_buy_sell_imbalance", "time_of_day_relative_volume",
                   "order_book_imbalance", "slippage_estimate"]
        if not quote_fresh:
            missing.append("unverified_quote_timestamp")
        features = build_features(minute=candles, frames=frames, daily=daily, entry=entry,
                                  entry_source=source, schedule=schedule, session_open=opened, decision=decision)
        if features["vwap_session_coverage"] != "from_open":
            missing.append("complete_session_vwap")
        dividend_result, dividend_count = self._input(dividend, deadline)
        with self.lock:
            disclosures = self.disclosures.get(snapshot.run_key, {}).get(symbol, {})
        with session_factory() as db:
            event_context = corporate_context(db, symbol, decision, days,
                                              (*(dividend_result or (None, None)), dividend_cache), disclosures)
        if not item.get("known_daily_adjusted"):
            adjusted, applied = adjusted_daily(daily, event_context["events"], decision)
            if applied:
                daily = adjusted
                scoring["daily"] = adjusted
                event_context["analytical_adjustment_references"] = applied
        performance["corporate_event_context_ms"] = round((time.perf_counter() - context_started) * 1000, 2)
        sector_data, sector_count = self._input(sector, deadline)
        broad_data, broad_count = self._input(broad, deadline)
        performance["sector_context_ms"] = round((time.perf_counter() - context_started) * 1000, 2)
        execution, execution_count = self._input(strength, deadline)
        if time.perf_counter() >= deadline:
            raise TimeoutError
        performance["execution_strength_ms"] = round((time.perf_counter() - context_started) * 1000, 2)
        performance["shadow_context_ms"] = performance["execution_strength_ms"]
        performance["kis_request_count"] = (
            (dividend_count if dividend_cache == "miss" else 0)
            + (sector_count if sector_cache == "miss" else 0) + execution_count
            + (broad_count if broad_cache == "miss" else 0)
        )
        performance["cache_hit_count"] = sum(status == "hit" for status in (dividend_cache, sector_cache, broad_cache))
        performance["cache_miss_count"] = sum(status == "miss" for status in (dividend_cache, sector_cache, broad_cache))
        sector_relative = aligned_returns(candles, sector_data[1]) if sector_data else {}
        broad_relative = aligned_returns(candles, broad_data[1]) if broad_data else {}
        c_started = time.perf_counter()
        c = scorer.score(**scoring, sector_relative=sector_relative,
                         broad_relative=broad_relative, execution=execution)
        performance["c_v3_ms"] = round((time.perf_counter() - c_started) * 1000, 2)
        result.update(c)
        if "5m" in sector_relative and "30m" in sector_relative:
            sector_relative["recent_change_5m_vs_30m"] = sector_relative["5m"] - sector_relative["30m"]
        if not sector_relative:
            missing.append("aligned_sector_bars")
        if not execution:
            missing.append("kis_execution_strength")
        if not event_context["dividend_available"]:
            missing.append("as_of_dividend_calendar")
        if not disclosures.get("available"):
            missing.append("as_of_company_disclosures")
        if not item.get("known_daily_adjusted") and not event_context.get("analytical_adjustment_references"):
            missing.append("verified_daily_price_adjustments")
        bid, ask = number(item.get("bid")), number(item.get("ask"))
        if execution:
            bid, ask = execution["bid"], execution["ask"]
        if not bid or not ask or bid <= 0 or ask < bid:
            missing.append("as_of_bid_ask")
        features.update(
            execution_strength=execution,
            bid_ask_spread_pct=(ask - bid) / ((ask + bid) / 2) if "as_of_bid_ask" not in missing else None,
            volume_evidence="candle_direction_proxy",
            liquidity_evidence={"minute_volume": sum(row["volume"] for row in list(candles.values())[-10:]),
                                "slippage_estimate": None},
        )
        contexts = timeframe_contexts(
            minute=candles, frames=frames, daily=daily, features=features, item=item,
            entry=entry, decision=decision, opened=opened,
        )
        if contexts["daily_context"]["previous_session_close"] is None:
            missing.append("previous_session_ohlcv")
        if not item.get("name"):
            missing.append("verified_company_name")
        for name in ("short", "long"):
            if name not in available_horizons:
                missing.append(f"{name}_horizon_session_truncated")
        daily_context = contexts["daily_context"]
        features["previous_day_high"] = daily_context["previous_session_high"]
        features["previous_day_low"] = daily_context["previous_session_low"]
        sector_rows = sector_data[1] if sector_data else {}
        sector_latest = max(sector_rows) + MINUTE if sector_rows else None
        sector_context = {
            **indicator_context(timeframe="1m_aligned_5m_10m_30m_60m", source="kis_sector_index",
                                count=len(sector_rows), latest=sector_latest, decision=decision,
                                status="available" if len(sector_relative) >= 4 else
                                "partial" if sector_relative else "unavailable", requested=bool(sector_code)),
            "code": sector_code, "relative_returns": sector_relative, "cache": sector_cache,
            "retrieved_at": sector_data[0].isoformat() if sector_data else None,
            "broad_code": broad_code, "broad_relative_returns": broad_relative,
            "broad_retrieved_at": broad_data[0].isoformat() if broad_data else None,
        }
        verified_events = [event for event in event_context["events"] if event["verification_status"] == "verified"]
        ex_dividend_available = any(event["event_type"] == "ex_dividend_date" and event.get("event_date")
                                    for event in verified_events)
        contexts.update(
            sector_context=sector_context,
            execution_pressure_context={
                **indicator_context(timeframe="ticks_and_completed_1m", source="kis_trades_and_minute_ohlcv",
                                    count=min(30, len(candles)), latest=max(candles) + MINUTE, decision=decision,
                                    status="available" if execution else "partial"),
                **{key: features.get(key) for key in (
                    "execution_strength", "bid_ask_spread_pct", "volume_evidence", "liquidity_evidence",
                    "up_candle_volume", "down_candle_volume", "rebound_average_volume",
                    "pullback_average_volume", "down_candle_volume_change_10m",
                )},
                "trade_retrieval_status": "successfully_retrieved" if execution else "unavailable",
            },
            corporate_event_context={
                **indicator_context(timeframe=f"as_of_{days}_calendar_days", source="kis_and_company_events",
                                    count=0, latest=None, decision=decision,
                                    status="available" if event_context["dividend_available"] and disclosures.get("available")
                                    else "partial" if event_context["dividend_available"] or disclosures.get("available")
                                    or event_context["events"] or event_context["recent_disclosures"]
                                    else "unavailable"),
                "retrieval_status": "successfully_retrieved" if event_context["dividend_available"]
                or disclosures.get("available") or event_context["events"] else "unavailable",
                "event_count": len(event_context["events"]),
                "event_status": event_context["status"],
                "dividend_retrieval_status": "successfully_retrieved" if event_context["dividend_available"] else "unavailable",
                "ex_dividend_retrieval_status": "successfully_retrieved" if ex_dividend_available else "unavailable",
                "disclosure_retrieval_status": "not_requested" if not disclosures else
                "successfully_retrieved" if disclosures.get("available") else "unavailable",
                "retrieved_at": event_context["dividend_retrieved_at"],
                "catalyst": event_context["catalyst"],
                "verified_events": verified_events,
                "recent_disclosures": event_context["recent_disclosures"],
            },
            stop_loss_context={
                **indicator_context(timeframe="effective_schedule", source="active_schedule_profile",
                                    count=0, latest=None, decision=decision, status="available"),
                "retrieval_status": "successfully_retrieved",
                **{key: schedule[key] for key in (
                    "effective_stop_loss_pct", "effective_take_profit_pct", "stop_loss_enabled",
                    "take_profit_enabled", "stop_loss_monitoring_mode", "next_position_management_at",
                    "session_close", "remaining_regular_session_minutes", "analysis_horizons",
                )},
                **{key: features[key] for key in (
                    "entry_reference", "entry_source", "stop_loss_price", "take_profit_price",
                    "stop_loss_distance_atr", "potential_reward_to_risk", "financial_loss_magnitude",
                )},
            },
        )
        result.update(
            estimated_entry_price=entry, estimated_stop_loss_price=features["stop_loss_price"],
            estimated_take_profit_price=features["take_profit_price"],
            features=features, corporate_events=event_context["events"], corporate_context=event_context,
            data_quality="partial" if missing else "complete", missing_inputs=missing,
            **contexts,
            name=item.get("name"), name_source=item.get("name_source"),
            market_context=shared["market_context"], market_regime=shared["market_regime"],
            price_captured_at=item.get("captured_at"),
            strict_match_eligible=quote_fresh and len(available_horizons) == 2
                and (shared.get("timing", {}).get("production_decision_at") or decision.isoformat()) == decision.isoformat()
                and entry == number(item["price"]) and observed_sl is not None and observed_tp is not None,
        )
        research_key = None
        if not c["c_v3_gate_passed"]:
            result.update(gpt_v2_status="unavailable" if c["reversal_score_c_v3"] is None else "skipped_c_gate",
                          failure_reason=next(iter(c["c_v3_block_reasons"]), None), shadow_eligible=False)
            causal_inputs = (daily_received is not None and item.get("daily_observed") is True
                             and item.get("minute_observed") is True
                             and all(timestamp(row.get("available_at")) or minute_received for row in raw_minute))
            research_key = self._rejected_research_key(snapshot, shared, result, bool(causal_inputs))
            if research_key is None:
                return
        else:
            result["gpt_v2_research"].update(status="standard_path", reason="c_v3_gates_passed", data_eligible=True)
        if not available_horizons:
            result.update(gpt_v2_status="unavailable", failure_reason="session_truncated", shadow_eligible=False)
            return
        event_prompt = {
            **contexts["corporate_event_context"],
            "verified_events": contexts["corporate_event_context"]["verified_events"][:8],
            "recent_disclosures": event_context["recent_disclosures"][:4],
        }
        market_as_of = timestamp(shared["market_context"].get("market_context_as_of"))
        market_keys = ("usdkrw", "us_market_returns", "kr_breadth_ratios", "investor_flow_freshness")
        prompt = {
            "symbol": symbol, "name": item.get("name"), "name_source": item.get("name_source"),
            "decision_timestamp": decision.isoformat(), **contexts, "corporate_event_context": event_prompt,
            "effective_schedule_snapshot": {key: schedule[key] for key in (
                "gpt_short_horizon_minutes", "gpt_long_horizon_minutes", "analysis_horizons",
                "remaining_regular_session_minutes", "session_close", "next_position_management_at",
                "stop_loss_monitoring_mode", "effective_stop_loss_pct", "effective_take_profit_pct",
            )},
            "features": {"price_action_support": features["price_action_support"]},
            "pattern_c": {key: c.get(key) for key in (
                "c_score_version", "c_formula_version", "reversal_score_c_v3", "c_v3_components",
                "reversal_stage_c_v3", "downtrend_continuation_risk_c_v3", "chase_risk_c_v3",
                "c_v3_structure", "c_v3_vwap", "c_v3_risk_fit", "c_v3_buying_pressure",
                "data_quality_c_v3", "c_v3_coverage", "c_v3_missing_optional", "c_v3_sector_source",
            )},
            "market_context": {
                "as_of": market_as_of.isoformat() if market_as_of else None,
                "status": "available" if market_as_of and market_as_of <= decision else "unavailable",
                "evidence": {key: shared["market_context"].get(key) for key in market_keys}
                if market_as_of and market_as_of <= decision else {},
            },
            "market_regime": shared["market_regime"], "data_quality": result["data_quality"],
            "missing_inputs": missing,
        }
        if research_key:
            prompt["research_context"] = {
                "policy": REJECTED_RESEARCH_POLICY, "failed_entry_gates": c["c_v3_block_reasons"],
            }
            return prompt, research_key
        result["gpt_v2_prompt_input"] = prompt
        scores = self._request_v2(snapshot, schedule, result, prompt, session_factory, deadline)
        score = scores["gpt_buy_score_v2"]
        if len(available_horizons) < 2:
            scores.update(gpt_buy_score_v2=None, gpt_buy_score_long=None, gpt_v2_component_scores_long=None)
            result.update(**scores, gpt_v2_status="partial", failure_reason="session_truncated", shadow_eligible=False)
            return
        final, rejection = shadow_final_decision(result["reversal_score_c_v3"], score)
        result.update(**scores, final_score_v2=final, shadow_final_score=final,
                      shadow_eligible=rejection is None, failure_reason=rejection,
                      gpt_v2_status="partial" if missing else "completed")

    def _rejected_research_key(self, snapshot, shared, result, causal_inputs):
        research = result["gpt_v2_research"]
        score = number(result["reversal_score_c_v3"])
        horizons = result["analysis_horizons"]
        research["data_eligible"] = (
            causal_inputs and score is not None and 0 <= score <= 100
            and result["data_quality_c_v3"] in {"complete", "partial"}
            and result["historical_30m_count"] >= MIN_HISTORY
            and {(name, info.get("minutes")) for name, info in horizons.items()
                 if info.get("status") == "available"} == {("short", 30), ("long", 60)}
        )
        if not self.settings.kis_gpt_shadow_rejected_research_enabled or not research["data_eligible"]:
            return None
        slot = timestamp(shared.get("timing", {}).get("scheduled_slot_at"))
        owner = shared["schedule"]["owner_user_id"]
        trigger = shared.get("trigger_source")
        if (shared.get("live_capture") is not True or trigger not in SCHEDULED_SCAN_TRIGGERS
                or result["runtime_a_rank_source"] != "scheduled_runtime_top_five"
                or not 1 <= (result["runtime_a_rank"] or 0) <= 5
                or not slot or slot.date() != snapshot.decision.date() or slot > snapshot.decision
                or (trigger == "user_scheduler" and owner is None)):
            research["reason"] = "scheduled_runtime_top_five_unavailable"
        elif score < REJECTED_RESEARCH_MIN_SCORE:
            research["reason"] = "below_research_score_minimum"
        elif not result["c_v3_risk_gate_failures"]:
            research["reason"] = "strategy_risk_rejection_required"
        else:
            research.update(status="eligible", reason=None, research_eligible=True)
            # Canonical scheduler slots are scoped by account and KST time.
            # The key survives fresh run IDs on a replay of the same slot.
            account = owner if trigger == "user_scheduler" else "admin"
            return f"{REJECTED_RESEARCH_POLICY}:{slot.date()}:{account}:{slot:%H%M}"
        return None

    def _run_rejected_research(self, snapshot, schedule, results, nominations, sessions, deadline):
        nominations.sort(key=lambda item: (-item[0]["reversal_score_c_v3"], item[0]["runtime_a_rank"], item[0]["symbol"]))
        (result, prompt, key), *others = nominations
        for row, _, _ in others:
            row["gpt_v2_research"].update(status="not_selected", reason="ranked_below_selected_candidate")
        research = result["gpt_v2_research"]
        research.update(selected=True, selection_reason="highest_c_v3_then_runtime_a_rank_then_symbol")
        if any(row["c_v3_gate_passed"] and row["gpt_v2_status"] not in {"completed", "partial"} for row in results):
            research.update(status="deferred", reason="standard_analysis_unfinished")
            return
        try:
            scores = self._request_v2(snapshot, schedule, result, prompt, sessions, deadline, research_key=key)
            blended, _ = shadow_final_decision(result["reversal_score_c_v3"], scores["gpt_buy_score_v2"])
            research.update(status="completed", reason=None, scores=scores, diagnostic_blended_score=blended)
        except (TimeoutError, APITimeoutError):
            research.update(status="timeout", reason="shadow_deadline_exceeded")
        except ShadowRequestError as exc:
            reason = str(exc)
            status = "timeout" if reason == "openai_v2_request_timeout" else "skipped"
            research.update(status=status, reason=reason)
        except Exception as exc:
            research.update(status="failed", reason=type(exc).__name__)
        research["request_count"] = result["performance"]["openai_request_count"]

    def _request_v2(self, snapshot, schedule, result, prompt, sessions, deadline, *, research_key=None):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError
        injected = self.advisor if research_key is None else None
        if not injected and not self.settings.openai_api_key:
            raise ShadowRequestError("openai_not_configured")
        gpt_started = time.perf_counter()
        experiment = REJECTED_RESEARCH_POLICY if research_key else V2_EXPERIMENT
        advisor = injected or StopLossGptAdvisor(self.settings, experiment=experiment)
        observation_key = f"{snapshot.run_key}:{result['symbol']}"
        request_started = threading.Event()
        request_kwargs = dict(sessions=sessions, request_key=research_key or f"{observation_key}:v2",
                              observation_key=observation_key, profile_id=schedule["profile_id"],
                              on_request_start=request_started.set) if injected is None else {}
        if research_key:
            def start_research():
                with _openai_activity:
                    self._require_research_capacity(snapshot, deadline)
                    request_started.set()

            request_kwargs.update(on_request_start=start_research, research_day=snapshot.decision.date().isoformat(),
                                  deadline_at=deadline)
        with _openai_activity:
            if research_key:
                self._require_research_capacity(snapshot, deadline)
                idle = True
            else:
                idle = _openai_activity.wait_for(lambda: not _production_gpt_inflight, min(2.0, remaining))
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise TimeoutError
            task = self._submit_bounded(
                self.gpt, self.gpt_capacity,
                partial(advisor.analyze, prompt, remaining, **request_kwargs),
            ) if idle else None
        if task is None:
            result["performance"]["shadow_capacity_skip_count"] = 1
            raise ShadowRequestError("openai_lane_busy")
        try:
            scores = task.result(timeout=max(0, deadline - time.perf_counter()))
        finally:
            result["performance"]["openai_request_count"] = int(injected is not None or request_started.is_set())
            result["performance"]["research_gpt_v2_ms" if research_key else "gpt_v2_ms"] = round(
                (time.perf_counter() - gpt_started) * 1000, 2)
        if time.perf_counter() > deadline:
            raise TimeoutError
        return scores

    def _require_research_capacity(self, snapshot, deadline):
        if self.closed or time.perf_counter() >= deadline:
            raise TimeoutError
        if _production_gpt_inflight:
            raise ShadowRequestError("production_gpt_busy")
        with self.lock:
            if any(run != snapshot.run_key for run in self.disclosures):
                raise ShadowRequestError("standard_shadow_work_pending")

    @staticmethod
    def _persist(session_factory, snapshot, schedule, results, *, pending=False, deadline=None):
        table = KisGptShadowObservation.__table__
        with session_factory() as db:
            for result in results:
                status = "pending" if pending else result["gpt_v2_status"]
                values = dict(
                    observation_key=f"{snapshot.run_key}:{result['symbol']}", run_key=snapshot.run_key,
                    owner_user_id=schedule["owner_user_id"], profile_id=schedule["profile_id"],
                    symbol=result["symbol"], decision_at=snapshot.decision, status=status,
                    analysis_json=json.dumps({**result, "gpt_v2_status": status}, ensure_ascii=False, allow_nan=False),
                )
                if db.bind.dialect.name == "sqlite":
                    statement = sqlite_insert(table).values(**values)
                    statement = statement.on_conflict_do_nothing() if pending else statement.on_conflict_do_update(
                        index_elements=[table.c.observation_key],
                        set_={"status": status, "analysis_json": values["analysis_json"]},
                        where=and_(table.c.status == "pending",
                                   func.json_extract(table.c.analysis_json, "$.c_score_version")
                                   == result.get("c_score_version")),
                    )
                    db.execute(statement)
                else:
                    row = db.get(KisGptShadowObservation, values["observation_key"])
                    if row is None:
                        db.add(KisGptShadowObservation(**values))
                    elif (not pending and row.status == "pending" and json.loads(row.analysis_json).get(
                            "c_score_version") == result.get("c_score_version")):
                        row.status, row.analysis_json = status, values["analysis_json"]
            if deadline is not None and time.perf_counter() >= deadline:
                db.rollback()
                for result in results:
                    research = result.get("gpt_v2_research")
                    if research and research["status"] == "completed":
                        research.update(status="timeout", reason="shadow_persistence_deadline_exceeded")
                        research.pop("scores", None)
                        research.pop("diagnostic_blended_score", None)
                        result["performance"]["shadow_timeout_count"] = 1
                    if result.get("gpt_buy_score_v2") is not None or result.get("gpt_v2_status") == "completed":
                        result.update(gpt_v2_status="timeout", failure_reason="shadow_persistence_deadline_exceeded",
                                      primary_failure_reason="shadow_persistence_deadline_exceeded",
                                      shadow_eligible=False, shadow_rank=None, gpt_buy_score_v2=None,
                                      shadow_final_score=None, final_score_v2=None)
                        result["performance"]["shadow_timeout_count"] = 1
                return KisGptShadowWorker._persist(session_factory, snapshot, schedule, results)
            db.commit()


def start_shadow_worker(settings):
    global _LOOP
    if _LOOP is None:
        _LOOP = KisGptShadowWorker(settings, history_path=history_cache_path(settings))


def stop_shadow_worker():
    global _LOOP
    worker, _LOOP = _LOOP, None
    if worker is not None:
        worker.close()


def shadow_worker():
    return _LOOP


def latest_shadow_slot_status(db, profile_id, account_key, *, now=None):
    current = now or datetime.now(KST)
    start = current.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    slot = db.scalars(select(AutomationSchedulerSlot).where(
        AutomationSchedulerSlot.profile_id == profile_id,
        AutomationSchedulerSlot.account_key == account_key,
        AutomationSchedulerSlot.provider == "kis",
        AutomationSchedulerSlot.scheduled_at >= start,
        AutomationSchedulerSlot.finished_at <= current.astimezone(UTC),
    ).order_by(AutomationSchedulerSlot.scheduled_at.desc()).limit(1)).first()
    if slot is None:
        return None
    try:
        payload = json.loads(slot.result_json or "{}")
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    trace = payload.get("run_diagnostics") or {}
    status = payload.get("shadow_analysis_status") or trace.get("shadow_analysis_status")
    if status is None and slot.reason == "no_exit_condition" and str(slot.status).upper() == "HOLD":
        status = "position_management_only"
    return status if status in {"position_management_only", "skipped_capacity", "failed"} else None


def latest_shadow_results(db, profile_id, owner_user_id, *, include_history=True, day_start=None, day_end=None):
    shadow, legacy = KisGptShadowObservation, QuantABObservation
    scope = and_(shadow.profile_id == profile_id, shadow.owner_user_id == owner_user_id)
    if day_start is not None and day_end is not None:
        scope = and_(scope, shadow.decision_at >= day_start, shadow.decision_at < day_end)
    latest = select(shadow.run_key).where(scope).order_by(shadow.decision_at.desc(), shadow.run_key.desc()).limit(1)
    request = KisGptShadowRequest
    rows = db.execute(select(shadow, legacy.a_gpt_buy_score, legacy.c_reversal_score, legacy.a_final_score,
                             legacy.intraday_snapshot_metadata_json, request.usage_json)
                      .outerjoin(legacy, shadow.observation_key == legacy.observation_key)
                      .outerjoin(request, request.request_key == shadow.observation_key + ":v2")
                      .where(scope, shadow.run_key == latest.scalar_subquery())).all()
    items = sorted([
        {**{key: value for key, value in json.loads(row.analysis_json).items() if key != "gpt_v2_prompt_input"},
         "gpt_v2_status": row.status, "gpt_v2_usage": json.loads(v2_usage or "null"),
         "gpt_v1_usage": json.loads(v1_meta or "{}").get("gpt_v1_usage"),
         "legacy_gpt_buy_score": gpt, "legacy_c_score": c, "legacy_final_score": final}
        for row, gpt, c, final, v1_meta, v2_usage in rows
    ], key=lambda item: item["a_rank"])
    if not include_history:
        return {"shadow_only": True, "items": items}
    historical = db.scalars(select(shadow).where(
        scope, shadow.run_key != latest.scalar_subquery(),
        func.json_extract(shadow.analysis_json, "$.c_score_version") == "c-10m30m-v2",
    ).order_by(shadow.decision_at.desc(), shadow.observation_key).limit(25)).all()
    return {"shadow_only": True, "items": items, "historical_c_v2": [
        {**{key: value for key, value in json.loads(row.analysis_json).items() if key in {
            "decision_timestamp", "c_score_version", "c_v2_score", "gpt_buy_score_v2", "final_score_v2",
        }}, "symbol": row.symbol, "gpt_v2_status": row.status}
        for row in historical
    ], "usage": monthly_profile_estimate(db, profile_id)}
