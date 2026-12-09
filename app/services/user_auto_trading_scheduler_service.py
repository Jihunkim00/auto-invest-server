from __future__ import annotations

from app.brokers.kis_balance_coordination import balance_request_source
from app.services.position_exit_check_policy import SCHEDULED_SLOT_POLICY
from app.services.position_exit_checkpoint_service import ExitCheckContext, record_exit_checks, slot_due_at

import json
import logging
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.services.market_regime_trading_context import (
    get_run_market_regime_context,
    market_regime_run,
)
from app.services.market_regime_trading_policy import market_regime_diagnostics
from app.core.constants import A_TOP5_C_MIN_SCORE, A_TOP5_GPT_MIN_BUY_SCORE, BUY_FINAL_MIN

from app.db.database import SessionLocal
from app.db.models import (
    AutomationProfileAiCandidateResult,
    AutomationSchedulerSlot,
    SignalLog,
    TradeRunLog,
    User,
    UserBrokerCredential,
    UserAutoTradingSlotClaim,
    UserTradingSettings,
)
from app.services.market_session_service import MarketSessionService
from app.services.scheduler_task_supervisor import check_scheduler_watchlist_ready
from app.services.calendar_gap_risk_service import CalendarGapRiskService
from app.services.automation_profile_service import AutomationProfileService
from app.services.automation_profile_watchlist_service import AutomationProfileWatchlistService
from app.services.kis_dry_run_risk_service import position_exit_threshold_reasons
from app.services.kis_payload_sanitizer import sanitize_kis_text
from app.services.kis_watchlist_preview_service import normalize_symbol_identity
from app.services.kis_a_top5_score_gate import (
    apply_a_top5_score_gate,
    evaluate_a_top5_score_gate,
    finite_score,
)
from app.services.profile_universe_service import profile_universe_bounds
from app.services.user_trading_execution_service import UserTradingExecutionService
from app.services.kis_order_account_scope import position_management_block_reason
from app.services.kis_snapshot_order_state import (
    ACTIVE_ORDER_STATUSES as _ACTIVE_ORDER_STATUSES,
    broker_order_block as _broker_order_block,
)
from app.services.automation_run_diagnostics import (
    capture_run, measure_stage, record_snapshot, record_position_management, record_preview,
    new_trace, finish_trace, record_gate, set_gate_scope,
)
from app.services.account_snapshot_retry import (
    MAX_ATTEMPTS as ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
    RETRY_DELAY_SECONDS as ACCOUNT_SNAPSHOT_RETRY_DELAY_SECONDS,
    account_snapshot_failure_diagnostics,
    account_snapshot_retry_delay,
    account_snapshot_retry_timing,
    account_snapshot_retry_coordinator,
    retryable_kis_account_snapshot_error,
)

logger = logging.getLogger(__name__)


USER_SCHEDULER_TRIGGER_SOURCE = 'user_scheduler'
USER_AUTO_KIS_JOB_ID_PREFIX = 'user_auto_kis'
USER_AUTO_ALPACA_JOB_ID_PREFIX = 'user_auto_alpaca'
USER_AUTO_JOB_ID_PREFIXES = {
    'kis': USER_AUTO_KIS_JOB_ID_PREFIX,
    'alpaca': USER_AUTO_ALPACA_JOB_ID_PREFIX,
}
_SCOPE = {
    'kis': ('KR', ZoneInfo('Asia/Seoul')),
    'alpaca': ('US', ZoneInfo('America/New_York')),
}
class _UserSchedulerProcessingError(RuntimeError):
    def __init__(self, stage: str, cause: Exception) -> None:
        self.failure_stage = str(stage or 'canonical_analysis')
        self.cause = cause
        super().__init__(str(cause))


@contextmanager
def _scheduler_stage(stage: str):
    try:
        with measure_stage(stage):
            yield
    except _UserSchedulerProcessingError:
        raise
    except Exception as exc:
        raise _UserSchedulerProcessingError(stage, exc) from exc


class UserAutoTradingCandidateService:
    """Select only from the active profile's persisted ranked universe."""

    def __init__(
        self,
        *,
        profile_watchlists: AutomationProfileWatchlistService | None = None,
        runtime_preview_service: Any | None = None,
    ) -> None:
        self.profile_watchlists = profile_watchlists or AutomationProfileWatchlistService()
        self.runtime_preview_service = runtime_preview_service
        self.last_pipeline_diagnostics: dict[str, Any] | None = None
        self.last_pipeline_candidate: dict[str, Any] | None = None

    def select_candidates(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        profile: dict[str, Any] | None = None,
        scheduler_slot: str = 'manual',
        now: datetime | None = None,
        account_snapshot: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        self.last_pipeline_diagnostics = None
        self.last_pipeline_candidate = None
        normalized_provider = str(provider or '').strip().lower()
        if normalized_provider != 'kis' or not profile:
            return []
        check_scheduler_watchlist_ready(db, now or datetime.now(UTC))
        try:
            with measure_stage('profile_watchlist'):
                snapshot = self.profile_watchlists.build(
                    db,
                    profile=profile,
                    owner_user_id=int(user.id),
                    scheduler_slot=scheduler_slot,
                    now=now,
                )
        except _UserSchedulerProcessingError:
            raise
        except Exception as exc:
            raise _UserSchedulerProcessingError('profile_watchlist', exc) from exc
        snapshot_data = snapshot.get("snapshot") or {}
        if (
            _int_or_none(snapshot_data.get("profile_id")) != _int_or_none(profile.get("id"))
            or _int_or_none(snapshot_data.get("owner_user_id")) != int(user.id)
        ):
            cause = ValueError('profile_snapshot_scope_mismatch')
            raise _UserSchedulerProcessingError('profile_watchlist', cause) from cause

        min_price_krw, max_price_krw = profile_universe_bounds(profile)
        snapshot_max_price = _number(snapshot_data.get('effective_max_candidate_price'))
        if snapshot_max_price > 0:
            max_price_krw = (
                min(max_price_krw, snapshot_max_price)
                if max_price_krw is not None and max_price_krw > 0
                else snapshot_max_price
            )
        runtime_preview = self.runtime_preview_service
        if runtime_preview is not None:
            try:
                preview = runtime_preview.run_preview(
                    include_gpt=True,
                    db=db,
                    record_run=False,
                    trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                    min_price_krw=min_price_krw,
                    max_price_krw=max_price_krw,
                    profile_snapshot_items=snapshot.get("items") or [],
                    profile_snapshot_context={**snapshot_data, "_effective_schedule_profile": profile},
                    canonical_profile_pipeline=True,
                    decision_timestamp=now,
                    account_positions=(account_snapshot or {}).get('positions', []),
                )
            except _UserSchedulerProcessingError:
                raise
            except Exception as exc:
                raise _UserSchedulerProcessingError(
                    _infer_canonical_failure_stage(exc),
                    exc,
                ) from exc
            preview = preview if isinstance(preview, dict) else {}
            lineage = _canonical_pipeline_lineage(
                preview,
                snapshot_items=snapshot.get("items") or [],
            )
            try:
                _validate_canonical_pipeline_lineage(lineage)
            except Exception as exc:
                raise _UserSchedulerProcessingError('final_ranking', exc) from exc
            self.last_pipeline_diagnostics = {
                **{name: preview.get(name) for name in (
                    "market_regime", "market_regime_shadow_policy", "market_regime_shadow_candidates",
                    "performance", "gpt_attempted_count", "gpt_completed_count", "c_entry_gate_passed_count",
                )},
                "canonical_profile_pipeline": True,
                "profile_id": profile.get("id"),
                "owner_user_id": int(user.id),
                "snapshot_id": snapshot_data.get("id"),
                "snapshot_date": snapshot_data.get("snapshot_date"),
                "scheduler_slot": scheduler_slot,
                "selection_mode": preview.get("selection_mode"),
                "source_count": snapshot_data.get("source_count"),
                "eligible_count": snapshot_data.get("eligible_count"),
                "selected_count": snapshot_data.get("selected_count"),
                "effective_max_candidate_price": snapshot_data.get(
                    "effective_max_candidate_price"
                ),
                "unaffordable_runtime_candidates": [
                    normalize_symbol_identity(symbol)
                    for symbol in (preview.get("unaffordable_runtime_candidates") or [])
                    if normalize_symbol_identity(symbol)
                ],
                **lineage,
                "selected_final_symbol": lineage.get("selected_symbol"),
                "runtime_quant_candidate_count": preview.get(
                    "runtime_quant_candidate_count", 0
                ),
                "gpt_failed_symbols": preview.get("gpt_failed_symbols", []),
                "gpt_replacement_count": preview.get(
                    "gpt_replacement_count", 0
                ),
                "final_ranked_top5": preview.get(
                    "final_ranked_top5",
                    (preview.get("final_ranked_candidates") or [])[:5],
                ),
            }
            self.last_pipeline_candidate = {
                "_pipeline_preview": preview,
                "_pipeline_snapshot": snapshot,
            }
            final_candidates = preview.get("final_ranked_candidates")
            if not isinstance(final_candidates, list) or not final_candidates:
                return []
            ranked_candidates = [
                (index, item)
                for index, item in enumerate(final_candidates[:5])
                if isinstance(item, dict)
            ]

            def candidate_order(indexed):
                index, item = indexed
                score = _optional_number(item.get("final_buy_score"))
                return (
                    -(score if score is not None else float("-inf")),
                    _int_or_none(item.get("final_rank")) or index + 1,
                    index,
                )

            ranked_candidates.sort(key=candidate_order)
            result = []
            for _index, raw in ranked_candidates:
                candidate = dict(raw)
                candidate["_pipeline_preview"] = preview
                candidate["_pipeline_snapshot"] = snapshot
                candidate["_analysis_override"] = _runtime_analysis_override(
                    candidate,
                    profile=profile,
                )
                candidate.update({
                    "candidate_source": "automation_profile_runtime_quant_gpt",
                    "quant_selection_mode": preview.get("selection_mode") or "A_ONLY",
                    "automation_profile_id": int(profile["id"]),
                    "automation_profile_key": profile.get("profile_key"),
                    "profile_snapshot_id": snapshot_data.get("id"),
                    "profile_snapshot_date": snapshot_data.get("snapshot_date"),
                    "profile_quant_rank": candidate.get("runtime_quant_rank"),
                    "profile_ai_rank": candidate.get("gpt_target_rank"),
                })
                result.append(candidate)
            return result
        self.last_pipeline_diagnostics = None
        self.last_pipeline_candidate = None
        settings = profile.get('effective_settings')
        settings = settings if isinstance(settings, dict) else profile.get('settings')
        universe = settings.get('universe') if isinstance(settings, dict) else {}
        universe = universe if isinstance(universe, dict) else {}
        top_quant = max(0, int(_number(universe.get('top_quant_candidates'))))
        top_ai = max(0, int(_number(universe.get('top_ai_candidates'))))
        limit = min(top_quant, top_ai, len(snapshot.get("items") or []))
        items = list(snapshot.get("items") or [])
        return [
            {
                **item,
                "candidate_source": "automation_profile_watchlist_snapshot",
                "automation_profile_id": int(profile["id"]),
                "automation_profile_key": profile.get("profile_key"),
                "profile_snapshot_id": snapshot_data.get("id"),
                "profile_snapshot_date": snapshot_data.get("snapshot_date"),
                "_pipeline_snapshot": snapshot,
                "profile_quant_rank": item.get("quant_rank"),
                "profile_ai_rank": item.get("ai_rank"),
            }
            for item in items[:limit]
        ]

    def persist_results(
        self,
        db: Session,
        *,
        candidate: dict[str, Any],
        run_id: int | None,
        profile: dict[str, Any],
        user: User,
        scheduler_slot: str,
        now: datetime,
    ) -> None:
        if run_id is None:
            return
        preview = candidate.get("_pipeline_preview")
        snapshot = candidate.get("_pipeline_snapshot")
        if not isinstance(preview, dict) or not isinstance(snapshot, dict):
            return
        snapshot_data = snapshot.get("snapshot") or {}
        snapshot_id = snapshot_data.get("id")
        if snapshot_id is None:
            return
        items = preview.get("items")
        if not isinstance(items, list):
            return
        snapshot_date = str(
            snapshot_data.get("snapshot_date")
            or now.astimezone(_SCOPE["kis"][1]).date().isoformat()
        )
        for item in items:
            if not isinstance(item, dict) or not item.get("symbol"):
                continue
            symbol = str(item.get("symbol")).strip().upper()
            row = (
                db.query(AutomationProfileAiCandidateResult)
                .filter(
                    AutomationProfileAiCandidateResult.profile_id == int(profile["id"]),
                    AutomationProfileAiCandidateResult.owner_user_id == int(user.id),
                    AutomationProfileAiCandidateResult.snapshot_date == snapshot_date,
                    AutomationProfileAiCandidateResult.scheduler_slot == str(scheduler_slot),
                    AutomationProfileAiCandidateResult.symbol == symbol,
                )
                .first()
            )
            candidate_score_gate = None
            if str(preview.get("selection_mode") or "").strip().upper() == "A_TOP5_C_GPT":
                gate = evaluate_a_top5_score_gate(item)
                candidate_score_gate = {
                    "quant_c_score": gate.get("quant_c_score"),
                    "quant_c_status": item.get("quant_c_status"),
                    "quant_c_threshold": gate.get("quant_c_threshold"),
                    "quant_c_gate_passed": gate.get("quant_c_gate_passed"),
                    "gpt_buy_score": gate.get("gpt_buy_score"),
                    "gpt_buy_score_threshold": gate.get("gpt_buy_score_threshold"),
                    "gpt_buy_score_gate_passed": gate.get("gpt_buy_score_gate_passed"),
                    "a_top5_score_gate_passed": gate.get("a_top5_score_gate_passed"),
                    "a_top5_score_gate_reason": gate.get("a_top5_score_gate_reason"),
                    "block_reason": item.get("block_reason") or item.get("reason"),
                    "final_buy_score": item.get("final_buy_score"),
                }
            values = {
                "owner_user_id": int(user.id),
                "profile_id": int(profile["id"]),
                "snapshot_id": int(snapshot_id),
                "run_id": int(run_id),
                "snapshot_date": snapshot_date,
                "scheduler_slot": str(scheduler_slot),
                "symbol": symbol,
                "symbol_name": item.get("name"),
                "snapshot_rank": _int_or_none(
                    item.get("snapshot_rank") or item.get("rank")
                ),
                "runtime_quant_rank": _int_or_none(item.get("runtime_quant_rank")),
                "runtime_quant_buy_score": _optional_number(
                    item.get("runtime_quant_buy_score")
                    if item.get("runtime_quant_buy_score") is not None
                    else item.get("quant_buy_score")
                ),
                "runtime_quant_sell_score": _optional_number(
                    item.get("runtime_quant_sell_score")
                    if item.get("runtime_quant_sell_score") is not None
                    else item.get("quant_sell_score")
                ),
                "gpt_target_rank": _int_or_none(item.get("gpt_target_rank")),
                "gpt_used": bool(item.get("gpt_used")),
                "gpt_analysis_status": str(
                    item.get("gpt_analysis_status") or "not_run"
                ).strip().lower(),
                "ai_buy_score": _optional_number(item.get("ai_buy_score")),
                "ai_sell_score": _optional_number(item.get("ai_sell_score")),
                "confidence": _optional_number(item.get("confidence")),
                "ai_reason": item.get("ai_reason") or item.get("gpt_reason"),
                "final_buy_score": _optional_number(item.get("final_buy_score")),
                "final_sell_score": _optional_number(item.get("final_sell_score")),
                "final_rank": _int_or_none(item.get("final_rank")),
                "final_selected": bool(item.get("final_selected")),
                "diagnostics_json": json.dumps(
                    {
                        **(self.last_pipeline_diagnostics or {}),
                        **(
                            {"candidate_score_gate": candidate_score_gate}
                            if candidate_score_gate is not None else {}
                        ),
                        "candidate_execution": (
                            (self.last_pipeline_diagnostics or {}).get(
                                "fallback_candidate_results_by_symbol", {}
                            ).get(symbol)
                            if isinstance(
                                (self.last_pipeline_diagnostics or {}).get(
                                    "fallback_candidate_results_by_symbol", {}
                                ),
                                dict,
                            )
                            else None
                        ),
                    },
                    ensure_ascii=False,
                    default=str,
                ),
            }
            if row is None:
                db.add(AutomationProfileAiCandidateResult(**values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)
        db.flush()
    def select_candidate(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        profile: dict[str, Any] | None = None,
        scheduler_slot: str = 'manual',
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        return next(iter(self.select_candidates(
            db,
            user=user,
            provider=provider,
            profile=profile,
            scheduler_slot=scheduler_slot,
            now=now,
        )), None)


class UserPositionManagementService:
    def manage(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        snapshot: dict[str, Any],
        now: datetime,
        scheduler_slot: str,
        profile: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        positions = [
            item for item in (snapshot.get('positions') or [])
            if isinstance(item, dict) and abs(_number(item.get('quantity') or item.get('qty'))) > 0
        ]
        if not positions:
            return {'action': 'entry_scan', 'reason': 'no_open_position', 'positions': []}

        position = positions[0]
        symbol = str(position.get('symbol') or '').strip().upper()
        open_orders = snapshot.get('open_orders') or []
        if provider == 'kis':
            block = _broker_order_block({'open_orders': open_orders})
        else:
            block = {'reason': 'duplicate_open_sell_order'} if any(
                isinstance(item, dict)
                and str(item.get('symbol') or '').strip().upper() == symbol
                and str(item.get('side') or '').strip().lower() == 'sell'
                and str(item.get('status') or '').strip().upper() in _ACTIVE_ORDER_STATUSES
                for item in open_orders) else None
        if block:
            return {
                'action': 'hold',
                **block,
                'symbol': symbol,
                'positions': positions,
            }

        normalized_position = {
            **position,
            'qty': position.get('qty') or position.get('quantity') or position.get('hldg_qty'),
            'avg_entry_price': position.get('avg_entry_price')
            or position.get('avg_price')
            or position.get('average_price')
            or position.get('pchs_avg_pric'),
        }
        exit_settings = _profile_exit_settings(profile)
        threshold_reasons, diagnostics = position_exit_threshold_reasons(
            normalized_position,
            stop_loss_threshold=exit_settings.get('stop_loss_pct'),
            take_profit_threshold=exit_settings.get('take_profit_pct'),
        )
        diagnostics['profile_stop_loss_pct'] = exit_settings.get('stop_loss_pct')
        diagnostics['profile_take_profit_pct'] = exit_settings.get('take_profit_pct')
        diagnostics['threshold_source'] = 'active_automation_profile' if profile else 'legacy_defaults'
        if 'stop_loss_triggered' in threshold_reasons:
            return {
                'action': 'sell',
                'reason': 'stop_loss_triggered',
                'symbol': symbol,
                'quantity': _number(position.get('available_quantity') or position.get('quantity') or position.get('qty')),
                'positions': positions,
                'exit_diagnostics': diagnostics,
            }
        if 'take_profit_triggered' in threshold_reasons:
            return {
                'action': 'sell',
                'reason': 'take_profit_triggered',
                'symbol': symbol,
                'quantity': _number(position.get('available_quantity') or position.get('quantity') or position.get('qty')),
                'positions': positions,
                'exit_diagnostics': diagnostics,
            }
        return {
            'action': 'hold',
            'reason': 'no_exit_condition',
            'symbol': symbol,
            'positions': positions,
            'exit_diagnostics': diagnostics,
        }


class UserAutoTradingSchedulerService:
    def __init__(
        self,
        *,
        execution_service: UserTradingExecutionService | None = None,
        candidate_service: UserAutoTradingCandidateService | Callable[..., Any] | None = None,
        position_management_service: UserPositionManagementService | Callable[..., Any] | None = None,
        account_service: Any | None = None,
        session_service: MarketSessionService | None = None,
        automation_profiles: Any | None = None,
        now_provider: Callable[[], datetime] | None = None,
        retry_scheduler: Callable[..., bool] | None = None,
        retry_service_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.execution_service = execution_service or UserTradingExecutionService()
        self.calendar_gap_risk_service = (
            getattr(self.execution_service, "calendar_gap_risk_service", None)
            or CalendarGapRiskService()
        )
        self.candidate_service = (
            candidate_service
            if candidate_service is not None
            else UserAutoTradingCandidateService(
                runtime_preview_service=getattr(
                    getattr(self.execution_service, "analysis_service", None),
                    "kis_preview_service",
                    None,
                )
            )
        )
        self.position_management_service = position_management_service or UserPositionManagementService()
        self.account_service = account_service or self.execution_service.account_service
        self.session_service = session_service or self.execution_service.session_service
        self.automation_profiles = automation_profiles or AutomationProfileService()
        self.now_provider = now_provider or (lambda: datetime.now(UTC))
        self.retry_scheduler = retry_scheduler or account_snapshot_retry_coordinator.schedule
        self.retry_service_factory = retry_service_factory
        self._last_status: dict[str, Any] = {}

    @staticmethod
    def job_id(provider: str, slot: str) -> str:
        prefix = USER_AUTO_JOB_ID_PREFIXES[str(provider).strip().lower()]
        return f'{prefix}_{str(slot).replace(":", "")}'

    def dispatcher_jobs(
        self,
        db: Session | None = None,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if db is None:
            from app.db.database import SessionLocal

            owned_db = SessionLocal()
            try:
                return self.dispatcher_jobs(owned_db, now=now)
            finally:
                owned_db.close()
        current = _aware_utc(now or self.now_provider())
        result = []
        for provider in ('kis', 'alpaca'):
            market, timezone = _SCOPE[provider]
            for slot, local_time in self._slots(db, provider, current):
                result.append({
                    'job_id': self.job_id(provider, slot),
                    'provider': provider,
                    'market': market,
                    'slot': slot,
                    'timezone': str(timezone),
                    'schedule_at': local_time.isoformat(),
                    'recurring': True,
                    'automatic': True,
                    'user_scoped': True,
                    'admin_scheduler_unchanged': True,
                })
        return result

    def next_slot(
        self,
        db: Session,
        *,
        provider: str,
        now: datetime | None = None,
    ) -> str | None:
        current = _aware_utc(now or self.now_provider())
        due = self._slots(db, provider, current)
        for slot, local_time in due:
            if local_time > current.astimezone(local_time.tzinfo):
                return slot
        return due[0][0] if due else None

    def due_slots(
        self,
        db: Session,
        *,
        provider: str,
        now: datetime | None = None,
    ) -> list[tuple[str, datetime]]:
        current = _aware_utc(now or self.now_provider())
        local_now = current.astimezone(_SCOPE[str(provider).strip().lower()][1])
        due: list[tuple[str, datetime]] = []
        for slot, next_local_time in self._slots(db, provider, current):
            candidate = next_local_time
            if candidate.date() > local_now.date():
                candidate -= timedelta(days=1)
            elapsed = (local_now - candidate).total_seconds()
            if 0 <= elapsed < 60:
                due.append((slot, candidate))
        return due

    @market_regime_run
    def run_provider_once(
        self,
        db: Session,
        *,
        provider: str,
        scheduler_slot: str,
        now: datetime | None = None,
        owner_user_id: int | None = None,
    ) -> dict[str, Any]:
        normalized_provider = str(provider or '').strip().lower()
        if normalized_provider not in _SCOPE:
            raise ValueError('unsupported_trading_provider')
        current = _aware_utc(now or self.now_provider())
        market, timezone = _SCOPE[normalized_provider]
        trading_date = current.astimezone(timezone).date().isoformat()
        aggregate: dict[str, Any] = {
            'scheduler': self.__class__.__name__,
            'provider': normalized_provider,
            'market': market,
            'scheduler_slot': scheduler_slot,
            'timezone': str(timezone),
            'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
            'processed': 0,
            'ignored': 0,
            'completed': 0,
            'failed': 0,
            'retry_pending': 0,
            'items': [],
        }
        users = (
            db.query(User)
            .filter(User.enabled.is_(True))
            .order_by(User.id.asc())
            .all()
        )
        for user in users:
            if owner_user_id is not None and int(user.id) != owner_user_id:
                continue
            if str(user.role or '').strip().lower() == 'admin':
                aggregate['ignored'] += 1
                continue
            settings = self._existing_settings(db, user)
            if (
                settings is None
                or not bool(settings.enabled)
                or not bool(settings.auto_trading_enabled)
            ):
                aggregate['ignored'] += 1
                continue
            if str(settings.auto_trading_provider or '').strip().lower() != normalized_provider:
                aggregate['ignored'] += 1
                continue
            profile_schedule = self._owned_profile_schedule(
                db,
                user=user,
                provider=normalized_provider,
                market=market,
                now=current,
            )
            profile_slots = self._profile_analysis_times(profile_schedule)
            if profile_schedule is None or str(scheduler_slot) not in profile_slots:
                aggregate['ignored'] += 1
                aggregate['items'].append({
                    'owner_user_id': int(user.id),
                    'provider': normalized_provider,
                    'market': market,
                    'scheduler_slot': scheduler_slot,
                    'result': 'SKIPPED',
                    'reason': (
                        'profile_slot_not_due'
                        if profile_schedule is not None
                        else 'automation_profile_missing'
                    ),
                    'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
                })
                continue
            claim = self._claim(
                db,
                user_id=int(user.id),
                provider=normalized_provider,
                market=market,
                trading_date=trading_date,
                scheduler_slot=scheduler_slot,
            )
            if claim is None:
                aggregate['ignored'] += 1
                aggregate['items'].append({
                    'owner_user_id': int(user.id),
                    'result': 'SKIPPED',
                    'reason': 'duplicate_scheduler_slot',
                    'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
                })
                continue
            aggregate['processed'] += 1
            try:
                if normalized_provider == 'kis':
                    from app.services.kis_automatic_order_reconciliation_service import KisAutomaticOrderReconciliationService
                    KisAutomaticOrderReconciliationService(
                        now_provider=lambda: current,
                        client_factory=lambda session, owner: self.account_service.get_kis_read_only_client(
                            session, session.get(User, owner)),
                    ).reconcile_account(
                        db, owner_user_id=int(user.id), trigger='pre_entry')
                item = self._process_user(
                    db,
                    user=user,
                    settings=settings,
                    provider=normalized_provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    run_key=claim.run_key,
                    now=current,
                    profile_schedule=profile_schedule,
                )
                self._finish_claim(db, claim, item)
                aggregate['completed'] += 1
                aggregate['items'].append(item)
            except Exception as exc:
                db.rollback()
                failure_stage = _failure_details(exc)['failure_stage']
                retryable = (
                    normalized_provider == 'kis'
                    and failure_stage == 'account_snapshot'
                    and retryable_kis_account_snapshot_error(exc)
                )
                if retryable:
                    item = self._schedule_account_snapshot_retry(
                        db,
                        claim=claim,
                        user_id=int(user.id),
                        provider=normalized_provider,
                        market=market,
                        trading_date=trading_date,
                        scheduler_slot=scheduler_slot,
                        profile_schedule=profile_schedule,
                        first_error=exc,
                    )
                    if item is not None:
                        aggregate['retry_pending'] += 1
                        aggregate['items'].append(item)
                        continue
                failure_profile = (
                    (profile_schedule or {}).get('profile')
                    if isinstance(profile_schedule, dict)
                    else None
                )
                item = self._safe_failure(
                    db,
                    user=user,
                    provider=normalized_provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    run_key=claim.run_key,
                    exception=exc,
                    retry_diagnostics=(
                        account_snapshot_failure_diagnostics(
                            exc,
                            attempt=1,
                            retryable=retryable,
                            now=self.now_provider(),
                        )
                        if failure_stage == 'account_snapshot'
                        else None
                    ),
                    profile_context=(
                        self._profile_context(
                            profile=failure_profile,
                            scheduler_slot=scheduler_slot,
                            user=user,
                        )
                        if isinstance(failure_profile, dict)
                        else None
                    ),
                )
                self._finish_claim(db, claim, item)
                aggregate['failed'] += 1
                aggregate['items'].append(item)
        aggregate['result'] = (
            'failed'
            if aggregate['failed'] and not aggregate['completed'] and not aggregate['retry_pending']
            else ('retry_pending' if aggregate['retry_pending'] else 'completed')
        )
        aggregate['last_scheduler_run_at'] = current.isoformat()
        aggregate['last_scheduler_result'] = aggregate['result']
        self._last_status[normalized_provider] = aggregate
        return aggregate

    def _schedule_account_snapshot_retry(
        self,
        db: Session,
        *,
        claim: UserAutoTradingSlotClaim,
        user_id: int,
        provider: str,
        market: str,
        trading_date: str,
        scheduler_slot: str,
        profile_schedule: dict[str, Any] | None,
        first_error: Exception,
    ) -> dict[str, Any] | None:
        claim_id = int(claim.id)
        profile = (profile_schedule or {}).get('profile') or {}
        profile_key = str(profile.get('profile_key') or '')
        profile_id = _int_or_none(profile.get('id'))
        row = db.get(UserAutoTradingSlotClaim, claim_id)
        if row is None:
            return None
        row.status = 'retry_pending'
        row.result = 'retry_pending'
        row.reason = 'account_snapshot_retry_pending_1_of_3'
        db.commit()

        history = [self._snapshot_attempt_event(first_error, attempt=1)]
        state = {'attempt': 2}

        def retry_callback() -> int | None:
            attempt = int(state['attempt'])
            try:
                retry_service = (
                    self.retry_service_factory()
                    if self.retry_service_factory is not None
                    else UserAutoTradingSchedulerService()
                )
                outcome = retry_service._run_account_snapshot_retry_attempt(
                    claim_id=claim_id,
                    user_id=user_id,
                    provider=provider,
                    market=market,
                    trading_date=trading_date,
                    scheduler_slot=scheduler_slot,
                    expected_profile_key=profile_key,
                    expected_profile_id=profile_id,
                    attempt=attempt,
                    attempt_history=history,
                )
            except Exception as exc:
                self._finalize_account_snapshot_retry_worker_failure(
                    claim_id=claim_id,
                    user_id=user_id,
                    provider=provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    attempt=attempt,
                    exception=exc,
                )
                return None
            if outcome == 'retry_pending' and attempt < ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS:
                state['attempt'] = attempt + 1
                return account_snapshot_retry_delay(attempt)
            return None

        key = ('user', user_id, provider, market, trading_date, scheduler_slot)
        scheduled = self.retry_scheduler(
            key,
            retry_callback,
            delay_seconds=ACCOUNT_SNAPSHOT_RETRY_DELAY_SECONDS,
        )
        if not scheduled:
            return None
        logger.warning(
            'kis account snapshot retry scheduled scope=user owner_user_id=%s provider=%s market=%s slot=%s attempt=1 max_attempts=%s retry_in_seconds=%s retryable=true failure_stage=account_snapshot exception_type=%s',
            user_id,
            provider,
            market,
            scheduler_slot,
            ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
            ACCOUNT_SNAPSHOT_RETRY_DELAY_SECONDS,
            _failure_details(first_error)['exception_type'],
        )
        return {
            'owner_user_id': user_id,
            'provider': provider,
            'market': market,
            'scheduler_slot': scheduler_slot,
            'run_key': claim.run_key,
            'result': 'retry_pending',
            'reason': 'account_snapshot_retry_pending_1_of_3',
            'attempt': 1,
            'max_attempts': ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
            'retry_delay_seconds': ACCOUNT_SNAPSHOT_RETRY_DELAY_SECONDS,
            'failure_stage': 'account_snapshot',
            'real_order_submitted': False,
            'broker_submit_called': False,
            **{k: v for k, v in history[0].items() if k in {
                'scheduled_retry_delay_seconds', 'next_retry_at', 'retry_delays_seconds'}},
            'account_snapshot_retry': {'attempt_history': history},
        }

    def _snapshot_attempt_event(self, error, *, attempt, result=None):
        event = account_snapshot_failure_diagnostics(
            error, attempt=attempt, retryable=retryable_kis_account_snapshot_error(error),
            now=self.now_provider(),
        ) if error is not None else {
            **account_snapshot_retry_timing(attempt=attempt, now=self.now_provider(), retry_pending=False),
            'status': 'SUCCESS', 'outcome': 'success', 'failure_stage': None,
            'http_status': None, 'msg_cd': None, 'final_failure_reason': None,
        }
        event.setdefault('queried_at', self.now_provider().isoformat())
        trace = getattr(error, 'run_diagnostics', {}) if error else (result or {}).get('run_diagnostics', {})
        event.setdefault('duration_ms', (trace.get('stage_durations_ms') or {}).get('account_snapshot'))
        event['status'] = 'FAILED' if error else 'SUCCESS'
        event.update({key: trace.get(key) for key in ('owner_user_id', 'profile_id', 'scheduler_slot')})
        if error is None and not trace.get('account_snapshot'):
            event.update(status='NOT_QUERIED', outcome='not_queried', queried_at=None,
                         final_failure_reason=(result or {}).get('reason'))
        logger.info('kis_account_snapshot_attempt %s', json.dumps(event, ensure_ascii=False))
        return event

    def _run_account_snapshot_retry_attempt(
        self,
        *,
        claim_id: int,
        user_id: int,
        provider: str,
        market: str,
        trading_date: str,
        scheduler_slot: str,
        expected_profile_key: str,
        expected_profile_id: int | None,
        attempt: int,
        attempt_history: list[dict[str, Any]] | None = None,
    ) -> str | None:
        try:
            return self._run_account_snapshot_retry_attempt_inner(
                claim_id=claim_id,
                user_id=user_id,
                provider=provider,
                market=market,
                trading_date=trading_date,
                scheduler_slot=scheduler_slot,
                expected_profile_key=expected_profile_key,
                expected_profile_id=expected_profile_id,
                attempt=attempt,
                attempt_history=attempt_history,
            )
        except Exception as exc:
            self._finalize_account_snapshot_retry_worker_failure(
                claim_id=claim_id,
                user_id=user_id,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                attempt=attempt,
                exception=exc,
            )
            return None

    @staticmethod
    def _finalize_account_snapshot_retry_worker_failure(
        *,
        claim_id: int,
        user_id: int,
        provider: str,
        market: str,
        scheduler_slot: str,
        attempt: int,
        exception: Exception,
    ) -> None:
        """Fail closed if retry-worker setup breaks before snapshot processing."""
        db = None
        try:
            db = SessionLocal()
            claim = db.get(UserAutoTradingSlotClaim, int(claim_id))
            if claim is not None and claim.status == 'retry_pending':
                UserAutoTradingSchedulerService._finish_claim(db, claim, {'result': 'failed',
                    'reason': 'account_snapshot_retry_worker_failed', 'owner_user_id': user_id})
        except Exception as finalization_error:
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
            logger.error(
                'kis account snapshot retry worker finalization failed scope=user owner_user_id=%s provider=%s market=%s slot=%s attempt=%s max_attempts=%s exception_type=%s finalization_exception_type=%s',
                user_id,
                provider,
                market,
                scheduler_slot,
                attempt,
                ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                type(exception).__name__,
                type(finalization_error).__name__,
            )
            return
        finally:
            if db is not None:
                db.close()
        logger.error(
            'kis account snapshot retry worker failed scope=user owner_user_id=%s provider=%s market=%s slot=%s attempt=%s max_attempts=%s exception_type=%s',
            user_id,
            provider,
            market,
            scheduler_slot,
            attempt,
            ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
            type(exception).__name__,
        )

    def _run_account_snapshot_retry_attempt_inner(
        self,
        *,
        claim_id: int,
        user_id: int,
        provider: str,
        market: str,
        trading_date: str,
        scheduler_slot: str,
        expected_profile_key: str,
        expected_profile_id: int | None,
        attempt: int,
        attempt_history: list[dict[str, Any]] | None = None,
    ) -> str | None:
        history = attempt_history if attempt_history is not None else []
        db = SessionLocal()
        try:
            claim = db.get(UserAutoTradingSlotClaim, int(claim_id))
            if claim is None or claim.status != 'retry_pending':
                return None
            user = db.get(User, int(user_id))
            now = _aware_utc(self.now_provider())
            timezone = _SCOPE[provider][1]
            current_date = now.astimezone(timezone).date().isoformat()

            def finish_gate(reason: str, result: str = 'SKIPPED') -> None:
                item = self._record_result(
                    db,
                    user=user,
                    provider=provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    run_key=claim.run_key,
                    result=result,
                    reason=reason,
                    symbol='NONE',
                    create_signal=False,
                )
                self._finish_claim(db, claim, item)

            if user is None or not bool(user.enabled) or str(user.role or '').lower() == 'admin':
                if user is not None:
                    finish_gate('user_disabled_before_account_snapshot_retry', 'blocked')
                else:
                    claim.status = 'failed'
                    claim.result = 'failed'
                    claim.reason = 'user_unavailable_before_account_snapshot_retry'
                    db.commit()
                return None
            if current_date != trading_date:
                finish_gate('scheduler_trading_date_expired_before_retry')
                return None
            settings = self._existing_settings(db, user)
            if (
                settings is None
                or not bool(settings.enabled)
                or not bool(settings.auto_trading_enabled)
                or str(settings.auto_trading_provider or '').strip().lower() != provider
            ):
                finish_gate('auto_trading_disabled_before_account_snapshot_retry', 'blocked')
                return None

            profile_schedule = self._owned_profile_schedule(
                db,
                user=user,
                provider=provider,
                market=market,
                now=now,
            )
            profile = (profile_schedule or {}).get('profile') or {}
            current_profile_key = str(profile.get('profile_key') or '')
            current_profile_id = _int_or_none(profile.get('id'))
            if (
                not profile_schedule
                or current_profile_key != expected_profile_key
                or (
                    expected_profile_id is not None
                    and current_profile_id != expected_profile_id
                )
                or scheduler_slot not in self._profile_analysis_times(profile_schedule)
            ):
                finish_gate('automation_profile_changed_before_account_snapshot_retry')
                return None

            try:
                item = self._process_user(
                    db,
                    user=user,
                    settings=settings,
                    provider=provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    run_key=claim.run_key,
                    now=now,
                    profile_schedule=profile_schedule,
                    checkpoint_attempt=attempt,
                )
            except Exception as exc:
                db.rollback()
                history.append(self._snapshot_attempt_event(exc, attempt=attempt))
                failure_stage = _failure_details(exc)['failure_stage']
                retryable = (
                    failure_stage == 'account_snapshot'
                    and provider == 'kis'
                    and retryable_kis_account_snapshot_error(exc)
                )
                if retryable and attempt < ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS:
                    row = db.get(UserAutoTradingSlotClaim, int(claim_id))
                    if row is not None:
                        row.status = 'retry_pending'
                        row.result = 'retry_pending'
                        row.reason = f'account_snapshot_retry_pending_{attempt}_of_{ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS}'
                        db.commit()
                    logger.warning(
                        'kis account snapshot retry scheduled scope=user owner_user_id=%s provider=%s market=%s slot=%s attempt=%s max_attempts=%s retry_in_seconds=%s retryable=true failure_stage=account_snapshot exception_type=%s',
                        user_id,
                        provider,
                        market,
                        scheduler_slot,
                        attempt,
                        ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                        account_snapshot_retry_delay(attempt),
                        _failure_details(exc)['exception_type'],
                    )
                    return 'retry_pending'
                failure_profile = (
                    (profile_schedule or {}).get('profile')
                    if isinstance(profile_schedule, dict)
                    else None
                )
                retry_diagnostics = (
                    account_snapshot_failure_diagnostics(
                        exc,
                        attempt=attempt,
                        retryable=retryable,
                        now=self.now_provider(),
                    )
                    if failure_stage == 'account_snapshot'
                    else None
                )
                if retry_diagnostics is not None:
                    retry_diagnostics['attempt_history'] = history
                item = self._safe_failure(
                    db,
                    user=user,
                    provider=provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    run_key=claim.run_key,
                    exception=exc,
                    retry_diagnostics=retry_diagnostics,
                    profile_context=(
                        self._profile_context(
                            profile=failure_profile,
                            scheduler_slot=scheduler_slot,
                            user=user,
                        )
                        if isinstance(failure_profile, dict)
                        else None
                    ),
                )
                self._finish_claim(db, claim, item)
                event_name = (
                    'kis account snapshot retry exhausted'
                    if retryable and attempt >= ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS
                    else 'kis account snapshot failed without retry'
                )
                logger.error(
                    '%s scope=user owner_user_id=%s provider=%s market=%s slot=%s retry_policy=kis_account_snapshot attempts=%s max_attempts=%s retry_delay_seconds=%s retryable=%s failure_stage=account_snapshot final_failure_stage=account_snapshot exception_type=%s',
                    event_name,
                    user_id,
                    provider,
                    market,
                    scheduler_slot,
                    attempt,
                    ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                    account_snapshot_retry_delay(attempt),
                    retryable,
                    _failure_details(exc)['exception_type'],
                )
                return None

            history.append(self._snapshot_attempt_event(None, attempt=attempt, result=item))
            retry_diagnostics = {
                'retry_policy': 'kis_account_snapshot',
                'attempts': attempt,
                'max_attempts': ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                **account_snapshot_retry_timing(attempt=attempt, now=self.now_provider(), retry_pending=False),
                'attempt_history': history,
            }
            item['account_snapshot_retry'] = retry_diagnostics
            run_id = item.get('run_id')
            run = db.get(TradeRunLog, int(run_id)) if run_id is not None else None
            if run is not None:
                response = _json_object(run.response_payload)
                response['account_snapshot_retry'] = retry_diagnostics
                run.response_payload = json.dumps(response, ensure_ascii=False, default=str)
            self._finish_claim(db, claim, item)
            logger.info(
                'kis account snapshot retry recovered scope=user owner_user_id=%s provider=%s market=%s slot=%s attempt=%s max_attempts=%s',
                user_id,
                provider,
                market,
                scheduler_slot,
                attempt,
                ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
            )
            return None
        finally:
            db.close()

    @market_regime_run
    def _process_user(
        self, db: Session, *, checkpoint_attempt: int = 1, **kwargs: Any,
    ) -> dict[str, Any]:
        checkpoint = None
        if kwargs['provider'] == 'kis':
            owner_id = int(kwargs['user'].id)
            profile = (kwargs.get('profile_schedule') or {}).get('profile') or {}
            slot = kwargs['scheduler_slot']
            checkpoint = ExitCheckContext(
                f'user:{owner_id}', owner_id, profile, 'user_scheduled_slot', SCHEDULED_SLOT_POLICY,
                datetime.now(UTC), kwargs['run_key'], slot=slot, due_at=slot_due_at(kwargs['now'], slot),
                attempt=checkpoint_attempt,
            )
        trace = new_trace(owner_user_id=kwargs['user'].id,
            scheduler_slot=kwargs['scheduler_slot'], now_provider=self.now_provider)
        trace['thresholds'] = {'c_min': A_TOP5_C_MIN_SCORE, 'gpt_min': A_TOP5_GPT_MIN_BUY_SCORE,
                               'final_min': BUY_FINAL_MIN}
        started = time.perf_counter()
        with capture_run(trace):
            record_gate('SCHEDULER', actual=kwargs['scheduler_slot'], required='claimed current account slot')
            try:
                with balance_request_source('user_scheduler', operation=kwargs['run_key'],
                                            slot=kwargs['scheduler_slot'], retry_index=checkpoint_attempt - 1):
                    result = self._process_user_inner(db, **kwargs)
            except Exception as exc:
                trace['stage_durations_ms']['total'] = round((time.perf_counter() - started) * 1000, 3)
                failed_stage = trace.get('first_failure_stage') or 'scheduler'
                failed_gate = {'account_snapshot': 'KIS_SNAPSHOT', 'position_management': 'POSITION',
                    'profile_watchlist': 'WATCHLIST', 'gpt': 'GPT_COMPLETION'}.get(failed_stage, failed_stage.upper())
                cause = getattr(exc, 'cause', exc)
                details = getattr(cause, 'details', {})
                safe_failure = {'exception_type': type(cause).__name__, **{
                    key: details[key] for key in ('error_type', 'read_operation', 'http_status', 'rt_cd', 'msg_cd')
                    if isinstance(details, dict) and key in details}}
                record_gate(failed_gate, status='FAILED', actual=safe_failure,
                    required={'stage_completed': True}, reason=safe_failure.get('error_type') or
                    (str(cause) if str(cause).isidentifier() else type(cause).__name__),
                    detail=type(cause).__name__, stage=failed_stage)
                finish_trace(trace, {'result': 'failed', 'reason': str(exc)})
                exc.run_diagnostics = trace
                if checkpoint is not None and failed_stage in {'account_snapshot', 'position_management'}:
                    record_exit_checks(db, checkpoint, {
                        'status': 'error', 'reason': safe_failure.get('error_type') or type(cause).__name__,
                        'read_failure': safe_failure,
                        'retry_status': 'retryable' if retryable_kis_account_snapshot_error(exc) else None,
                    }, snapshot_reliable=False)
                raise
            finish_trace(trace, result)
        trace['stage_durations_ms']['total'] = round((time.perf_counter() - started) * 1000, 3)
        context = result.get('profile_context') or {}
        calendar = result.get('calendar_gap_risk') or context.get('calendar_gap_risk') or {}
        trace['thresholds']['c_min'] = max(
            A_TOP5_C_MIN_SCORE, finite_score(calendar.get('required_c_score')) or A_TOP5_C_MIN_SCORE)
        trace['thresholds']['final_min'] = max(
            BUY_FINAL_MIN, finite_score(context.get('min_final_score')) or BUY_FINAL_MIN,
            finite_score(calendar.get('required_final_score')) or BUY_FINAL_MIN)
        if result.get('position_management') is None and trace.get('position_management'):
            result['position_management'] = trace['position_management']
        if str(result.get('result')).lower() in {'hold', 'blocked', 'failed', 'skipped'}:
            reason = str(result.get('reason') or '').lower()
            blocked_stage = (result.get('position_management') or {}).get('blocked_stage')
            if not blocked_stage:
                for marker, stage in (('c_quant', 'c_quant'), ('c_score', 'c_quant'),
                        ('gpt', 'gpt'), ('final', 'final_ranking'), ('risk', 'risk_engine'),
                        ('daily', 'risk_engine'), ('market_closed', 'market_session'),
                        ('entry_window', 'entry_window')):
                    if marker in reason:
                        blocked_stage = stage
                        break
            trace['first_blocked_stage'] = trace.get('first_blocked_stage') or trace.get('first_failure_stage') or blocked_stage or trace.get('final_stage')
        result['run_diagnostics'] = trace
        run = db.get(TradeRunLog, result['run_id']) if result.get('run_id') else None
        if run is not None:
            payload = _json_object(run.response_payload)
            payload.update(run_diagnostics=trace, position_management=result.get('position_management'))
            run.response_payload = json.dumps(payload, ensure_ascii=False, default=str)
            db.commit()
        position_management = result.get('position_management')
        if checkpoint is not None and isinstance(position_management, dict):
            observed = {**position_management, 'run_id': result.get('run_id')}
            selected_symbol = observed.get('symbol')
            if selected_symbol:
                observed['position'] = next((p for p in observed.get('positions') or []
                                             if p.get('symbol') == selected_symbol), {})
            if str(observed.get('action') or '').lower() == 'sell':
                observed['execution'] = result
            record_exit_checks(db, checkpoint, observed,
                               snapshot_reliable=(trace.get('account_snapshot') or {}).get('positions_reliable'),
                               open_orders_reliable=observed.get('open_orders_reliable'))
        return result

    def _process_user_inner(
        self,
        db: Session,
        *,
        user: User,
        settings: UserTradingSettings,
        provider: str,
        market: str,
        scheduler_slot: str,
        run_key: str,
        now: datetime,
        profile_schedule: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if profile_schedule is None:
            with _scheduler_stage('profile_resolution'):
                profile_schedule = self._owned_profile_schedule(
                    db,
                    user=user,
                    provider=provider,
                    market=market,
                    now=now,
                )
        profile = (profile_schedule or {}).get('profile') or {}
        set_gate_scope(profile.get('id'))
        if (
            not profile_schedule
            or profile_schedule.get('status') != 'active'
            or str(profile.get('provider') or '').strip().lower() != provider
            or str(profile.get('market') or '').strip().upper() != market
        ):
            return self._record_profile_missing_skip(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
            )

        with _scheduler_stage('live_gate'):
            gate_reason = self._live_gate_reason(settings, provider)
            record_gate('ACCOUNT_AUTHORITY', actual={'enabled': settings.enabled,
                'auto_trading_enabled': settings.auto_trading_enabled, 'kill_switch': settings.kill_switch},
                required='enabled, confirmed live KIS account; kill switch off', reason=gate_reason)
        if gate_reason:
            return self._record_result(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
                result='blocked',
                reason=gate_reason,
                symbol='NONE',
            )
        with _scheduler_stage('market_session'):
            session = self.session_service.get_session_status(market, now=now)
            record_gate('MARKET_SESSION', actual=session, required={'is_market_open': True},
                        reason=None if session.get('is_market_open') is True else 'market_closed')
        if session.get('is_market_open') is not True:
            return self._record_result(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
                result='SKIPPED',
                reason='market_closed',
                symbol='NONE',
            )
        position_started = time.monotonic()
        with _scheduler_stage('account_snapshot'):
            snapshot = self.account_service.get_broker_snapshot(db, user, provider)
            record_snapshot(snapshot)
        snapshot_duration_ms = max(0.0, (time.monotonic() - position_started) * 1000)
        with _scheduler_stage('position_management'):
            position_result = self._manage_positions(
                db,
                user=user,
                provider=provider,
                snapshot=snapshot,
                scheduler_slot=scheduler_slot,
                now=now,
                profile=profile,
            )
        position_result['decision_at'] = datetime.now(UTC).isoformat()
        if str(position_result.get('action') or '').lower() != 'sell':
            position_result['evaluation_completed_at'] = position_result['decision_at']
        held_count = sum(abs(_number(item.get('quantity') or item.get('qty'))) > 0
                         for item in (snapshot.get('positions') or []) if isinstance(item, dict))
        position_blocked = bool(position_result.get('entry_blocked') or position_result.get('positions'))
        position_result.update({
            'position_monitor_state': 'active' if held_count or position_blocked else 'idle',
            'held_position_count': held_count,
            'position_snapshot_duration_ms': snapshot_duration_ms,
            'position_monitor_duration_ms': max(0.0, (time.monotonic() - position_started) * 1000),
            'entry_slot_delay_ms': max(0.0, (self.now_provider().astimezone(now.tzinfo)
                - now.replace(second=0, microsecond=0)).total_seconds() * 1000),
            'entry_blocked_by_position_management': position_blocked,
            'position_block_reason': position_result.get('reason') if position_blocked else None,
        })
        if provider == 'kis' and (position_blocked or position_result.get('action') == 'sell'):
            position_result['shadow_analysis_status'] = 'position_management_only'
        record_position_management(position_result)
        action = str(position_result.get('action') or '').strip().lower()
        if action == 'sell':
            exit_method = getattr(self.execution_service, 'run_exit_once', None)
            if callable(exit_method):
                with _scheduler_stage('execution'):
                    result = exit_method(
                        db,
                        user,
                        provider=provider,
                        symbol=str(position_result.get('symbol') or ''),
                        confirm_live=False,
                        now=now,
                        trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                        authorization_mode='automatic',
                        scheduler_slot=scheduler_slot,
                        snapshot_override=snapshot,
                        run_key=run_key,
                        exit_reason=str(position_result.get('reason') or 'position_exit'),
                    )
                return {**result, 'position_management': position_result,
                        'shadow_analysis_status': position_result.get('shadow_analysis_status')}
        if position_result.get('positions') or position_result.get('entry_blocked'):
            return self._record_result(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
                result='HOLD',
                reason=str(position_result.get('reason') or 'position_management_priority'),
                symbol=str(position_result.get('symbol') or 'NONE'),
                position_management=position_result,
            )
        from app.services.automation_entry_safety import snapshot_block_reason
        snapshot_reason = snapshot_block_reason(snapshot, now=self.now_provider())
        record_gate('KIS_SNAPSHOT', actual={'fetched_at': snapshot.get('fetched_at'),
            'positions_reliable': snapshot.get('positions_reliable'), 'positions': snapshot.get('positions'),
            'account': snapshot.get('account')}, required={'max_age_seconds': 10, 'positions_reliable': True},
            reason=snapshot_reason)
        if snapshot_reason:
            return self._record_result(db, user=user, provider=provider, market=market,
                scheduler_slot=scheduler_slot, run_key=run_key, result='HOLD', reason=snapshot_reason, symbol='NONE')
        effective_profile = profile.get('effective_settings')
        effective_profile = effective_profile if isinstance(effective_profile, dict) else {}
        entry_settings = effective_profile.get('entry')
        entry_settings = entry_settings if isinstance(entry_settings, dict) else {}
        cutoff = entry_settings.get('no_new_entry_after') or settings.no_new_entry_after
        past_cutoff = self.execution_service._past_user_cutoff(cutoff, session)
        record_gate('ENTRY_WINDOW', actual={'is_entry_allowed_now': session.get('is_entry_allowed_now'),
            'local_time': session.get('local_time'), 'past_cutoff': past_cutoff},
            required={'no_new_entry_after': cutoff, 'is_entry_allowed_now': True},
            reason='entry_window_closed' if session.get('is_entry_allowed_now') is not True or past_cutoff else None)
        if session.get('is_entry_allowed_now') is not True or past_cutoff:
            return self._record_result(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
                result='SKIPPED',
                reason='entry_window_closed',
                symbol='NONE',
                position_management=position_result,
            )
        calendar_gap_risk = None
        if str(provider or '').strip().lower() == 'kis':
            existing_final_threshold = max(
                65.0,
                _number(entry_settings.get('min_final_score')) or 65.0,
            )
            # The pre-analysis check is for global closure and calendar failures.
            # The C threshold is resolved after the preview reports its mode.
            calendar_gap_risk = self.calendar_gap_risk_service.evaluate(
                market,
                now=now,
                existing_c_score=None,
                existing_final_score=existing_final_threshold,
            )
            if calendar_gap_risk.get('entry_blocked') is True:
                calendar_reason = str(
                    calendar_gap_risk.get('block_reason')
                    or 'calendar_gap_risk_unavailable'
                )
                profile_context = self._profile_context(
                    profile=profile,
                    scheduler_slot=scheduler_slot,
                    user=user,
                    calendar_gap_risk=calendar_gap_risk,
                )
                return self._record_result(
                    db,
                    user=user,
                    provider=provider,
                    market=market,
                    scheduler_slot=scheduler_slot,
                    run_key=run_key,
                    result='blocked',
                    reason=calendar_reason,
                    symbol='NONE',
                    position_management=position_result,
                    profile_context=profile_context,
                    failure_diagnostics={
                        'calendar_gap_risk': calendar_gap_risk,
                        **calendar_gap_risk,
                        'risk_flags': list(calendar_gap_risk.get('risk_flags') or []),
                        'gating_notes': list(calendar_gap_risk.get('gating_notes') or []),
                    },
                )
        with _scheduler_stage('canonical_analysis'):
            candidates = self._select_candidates(
                db,
                user=user,
                provider=provider,
                profile=profile,
                scheduler_slot=scheduler_slot,
                now=now,
                account_snapshot=snapshot,
            )
        pipeline_diagnostics = getattr(
            self.candidate_service,
            "last_pipeline_diagnostics",
            None,
        )
        if str(provider or '').strip().lower() == 'kis':
            selection_mode = (
                pipeline_diagnostics.get('selection_mode')
                if isinstance(pipeline_diagnostics, dict)
                else None
            )
            existing_final_threshold = max(
                65.0,
                _number(entry_settings.get('min_final_score')) or 65.0,
            )
            calendar_gap_risk = self.calendar_gap_risk_service.evaluate(
                market,
                now=now,
                existing_c_score=(
                    A_TOP5_C_MIN_SCORE
                    if str(selection_mode or '').strip().upper() == 'A_TOP5_C_GPT'
                    else None
                ),
                existing_final_score=existing_final_threshold,
            )
            if isinstance(pipeline_diagnostics, dict):
                pipeline_diagnostics['calendar_gap_risk'] = calendar_gap_risk
        if not candidates:
            if isinstance(pipeline_diagnostics, dict):
                pipeline_diagnostics.update(_empty_fallback_diagnostics())
                if calendar_gap_risk is not None:
                    pipeline_diagnostics['calendar_gap_risk'] = calendar_gap_risk
            pipeline_candidate = getattr(
                self.candidate_service,
                "last_pipeline_candidate",
                None,
            )
            preview_score_failure = _canonical_preview_score_gate_failure(
                pipeline_candidate,
                selection_mode=(
                    pipeline_diagnostics.get("selection_mode")
                    if isinstance(pipeline_diagnostics, dict)
                    else None
                ),
                required_c_score=(calendar_gap_risk or {}).get('required_c_score'),
                required_final_score=(calendar_gap_risk or {}).get('required_final_score'),
                profile=profile,
            )
            if preview_score_failure and isinstance(pipeline_diagnostics, dict):
                pipeline_diagnostics.update(_candidate_rejection_payload(preview_score_failure))
            profile_context = self._profile_context(
                profile=profile,
                scheduler_slot=scheduler_slot,
                user=user,
                pipeline_diagnostics=pipeline_diagnostics,
                calendar_gap_risk=calendar_gap_risk,
            )
            no_candidate_result = self._record_result(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
                result='HOLD',
                reason=(
                    preview_score_failure.get("reason")
                    if preview_score_failure
                    else (
                        'no_gpt_completed_candidate'
                        if pipeline_diagnostics
                        else 'no_qualifying_candidate'
                    )
                ),
                symbol='NONE',
                create_signal=not bool(pipeline_diagnostics),
                profile_context=profile_context,
                failure_diagnostics={
                    **(
                        {'calendar_gap_risk': calendar_gap_risk, **calendar_gap_risk}
                        if calendar_gap_risk is not None else {}
                    ),
                    **(
                        {'pipeline_diagnostics': pipeline_diagnostics}
                        if isinstance(pipeline_diagnostics, dict) else {}
                    ),
                    **(
                        _candidate_rejection_payload(preview_score_failure)
                        if preview_score_failure else {}
                    ),
                },
            )
            persist = getattr(self.candidate_service, "persist_results", None)
            if (
                pipeline_diagnostics
                and callable(persist)
                and isinstance(pipeline_candidate, dict)
            ):
                persist(
                    db,
                    candidate=pipeline_candidate,
                    run_id=no_candidate_result.get("run_id"),
                    profile=profile,
                    user=user,
                    scheduler_slot=scheduler_slot,
                    now=now,
                )
                db.commit()
            pipeline_snapshot = (
                pipeline_candidate.get('_pipeline_snapshot')
                if isinstance(pipeline_candidate, dict)
                else None
            )
            no_candidate_result.update({
                'profile_id': profile.get('id'),
                'profile_snapshot': (
                    pipeline_snapshot.get('snapshot')
                    if isinstance(pipeline_snapshot, dict)
                    else None
                ),
                'pipeline_diagnostics': pipeline_diagnostics,
            })
            return no_candidate_result

        if _is_canonical_fallback_pipeline(
            provider=provider,
            pipeline_diagnostics=pipeline_diagnostics,
            candidates=candidates,
        ):
            return self._process_canonical_final_candidates(
                db,
                user=user,
                provider=provider,
                market=market,
                profile=profile,
                scheduler_slot=scheduler_slot,
                run_key=run_key,
                now=now,
                snapshot=snapshot,
                candidates=candidates,
                pipeline_diagnostics=pipeline_diagnostics,
                calendar_gap_risk=calendar_gap_risk or {},
            )

        candidate = next(
            (
                item
                for item in candidates
                if _int_or_none(item.get('final_rank')) == 1
                or bool(item.get('final_selected'))
            ),
            candidates[0],
        )
        analysis_override = candidate.get("_analysis_override")
        if analysis_override is None:
            candidate, analysis_override = self._choose_profile_candidate(
                db,
                provider=provider,
                candidates=candidates,
                now=now,
            )
        profile_context = self._profile_context(
            profile=profile,
            candidate=candidate,
            scheduler_slot=scheduler_slot,
            user=user,
            pipeline_diagnostics=pipeline_diagnostics,
            calendar_gap_risk=calendar_gap_risk,
        )
        with _scheduler_stage('execution'):
            result = self.execution_service.run_once(
                db,
                user,
                provider=provider,
                symbol=str(candidate['symbol']),
                confirm_live=False,
                now=now,
                trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                authorization_mode='automatic',
                scheduler_slot=scheduler_slot,
                snapshot_override=snapshot,
                run_key=run_key,
                analysis_override=analysis_override,
                profile_context=profile_context,
                calendar_gap_risk_override=calendar_gap_risk,
            )
        persist = getattr(self.candidate_service, "persist_results", None)
        if callable(persist):
            with _scheduler_stage('result_persistence'):
                persist(
                    db,
                    candidate=candidate,
                    run_id=result.get("run_id"),
                    profile=profile,
                    user=user,
                    scheduler_slot=scheduler_slot,
                    now=now,
                )
                db.commit()
        public_candidate = {
            key: value
            for key, value in candidate.items()
            if not str(key).startswith("_")
        }
        return {
            **result,
            'action': (
                analysis_override.get('action')
                if isinstance(analysis_override, dict)
                else (result.get('analysis') or {}).get('action')
            ),
            'candidate': public_candidate,
            'profile_context': profile_context,
            'profile_id': profile.get('id'),
            'profile_snapshot': (
                candidate.get('_pipeline_snapshot', {}).get('snapshot')
                if isinstance(candidate.get('_pipeline_snapshot'), dict)
                else None
            ),
            'pipeline_diagnostics': pipeline_diagnostics,
            'candidate_count': len(candidates),
        }

    def _process_canonical_final_candidates(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        market: str,
        profile: dict[str, Any],
        scheduler_slot: str,
        run_key: str,
        now: datetime,
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        pipeline_diagnostics: dict[str, Any],
        calendar_gap_risk: dict[str, Any],
    ) -> dict[str, Any]:
        indexed = list(enumerate(candidates))
        indexed.sort(
            key=lambda item: (
                -(
                    _optional_number(item[1].get("final_buy_score"))
                    if _optional_number(item[1].get("final_buy_score")) is not None
                    else float("-inf")
                ),
                _int_or_none(item[1].get("final_rank")) or item[0] + 1,
                item[0],
            )
        )
        ranked_candidates = [candidate for _index, candidate in indexed]
        eligible_candidates: list[dict[str, Any]] = []
        results_by_symbol: dict[str, dict[str, Any]] = {}

        for candidate in ranked_candidates:
            symbol = str(candidate.get("symbol") or "").strip().upper()
            candidate.setdefault(
                "quant_selection_mode",
                pipeline_diagnostics.get("selection_mode") or "A_ONLY",
            )
            analysis_override = candidate.get("_analysis_override")
            if not isinstance(analysis_override, dict):
                analysis_override = _runtime_analysis_override(candidate, profile=profile)
                candidate["_analysis_override"] = analysis_override
            exclusion_reason = _fallback_eligibility_reason(
                candidate,
                analysis_override=analysis_override,
                required_c_score=calendar_gap_risk.get('required_c_score'),
                required_final_score=calendar_gap_risk.get('required_final_score'),
            )
            if exclusion_reason:
                results_by_symbol[symbol] = {
                    "symbol": symbol,
                    "final_rank": _int_or_none(candidate.get("final_rank")),
                    "fallback_rank": None,
                    "execution_status": "excluded",
                    "skip_reason": exclusion_reason,
                    "quant_c_score": _canonical_c_score(candidate),
                    "quant_c_threshold": candidate.get("quant_c_threshold"),
                    "quant_c_gate_passed": candidate.get("quant_c_gate_passed"),
                    "gpt_buy_score": candidate.get("gpt_buy_score", candidate.get("ai_buy_score")),
                    "gpt_buy_score_threshold": candidate.get("gpt_buy_score_threshold"),
                    "gpt_buy_score_gate_passed": candidate.get("gpt_buy_score_gate_passed"),
                    "final_buy_score": _optional_number(candidate.get("final_buy_score")),
                    "broker_submit_called": False,
                }
                continue
            eligible_candidates.append(candidate)

        for fallback_rank, candidate in enumerate(eligible_candidates, start=1):
            candidate["fallback_rank"] = fallback_rank
            symbol = str(candidate.get("symbol") or "").strip().upper()
            results_by_symbol[symbol] = {
                "symbol": symbol,
                "final_rank": _int_or_none(candidate.get("final_rank")),
                "fallback_rank": fallback_rank,
                "final_buy_score": _optional_number(candidate.get("final_buy_score")),
                "execution_status": "not_attempted",
                "skip_reason": None,
                "broker_submit_called": False,
            }

        pipeline_diagnostics.update({
            **_empty_fallback_diagnostics(),
            "eligible_candidate_count": len(eligible_candidates),
            "fallback_candidate_results_by_symbol": results_by_symbol,
            "fallback_candidate_results": list(results_by_symbol.values()),
        })

        compatibility_hold = None
        if not eligible_candidates:
            compatibility_hold = next(
                (
                    candidate
                    for candidate in ranked_candidates
                    if _fallback_is_below_threshold_hold(candidate)
                ),
                None,
            )

        attempt_candidates = (
            eligible_candidates
            if eligible_candidates
            else ([compatibility_hold] if compatibility_hold is not None else [])
        )
        selected_candidate: dict[str, Any] | None = None
        selected_result: dict[str, Any] | None = None
        last_candidate: dict[str, Any] | None = None
        last_result: dict[str, Any] | None = None
        fatal_stop = False

        for attempt_index, candidate in enumerate(attempt_candidates):
            last_candidate = candidate
            symbol = str(candidate.get("symbol") or "").strip().upper()
            fallback_rank = _int_or_none(candidate.get("fallback_rank"))
            analysis_override = candidate.get("_analysis_override")
            if not isinstance(analysis_override, dict):
                analysis_override = _runtime_analysis_override(candidate, profile=profile)
                candidate["_analysis_override"] = analysis_override
            profile_context = self._profile_context(
                profile=profile,
                candidate=candidate,
                scheduler_slot=scheduler_slot,
                user=user,
                pipeline_diagnostics=pipeline_diagnostics,
            )
            pipeline_diagnostics["evaluated_candidate_count"] = (
                int(pipeline_diagnostics.get("evaluated_candidate_count") or 0) + 1
            )
            with _scheduler_stage("execution"):
                result = self.execution_service.run_once(
                    db,
                    user,
                    provider=provider,
                    symbol=str(candidate["symbol"]),
                    confirm_live=False,
                    now=now,
                    trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                    authorization_mode="automatic",
                    scheduler_slot=scheduler_slot,
                    snapshot_override=snapshot,
                    run_key=run_key,
                    analysis_override=analysis_override,
                    profile_context=profile_context,
                    calendar_gap_risk_override=calendar_gap_risk,
                )
            last_result = result
            result_name = str(result.get("result") or "").strip().lower()
            reason = str(result.get("reason") or "").strip()
            broker_submit_called = bool(
                result.get("broker_submit_called")
                or (
                    isinstance(result.get("execution"), dict)
                    and result["execution"].get("broker_submit_called")
                )
            )
            if broker_submit_called:
                pipeline_diagnostics["submitted_count"] = (
                    int(pipeline_diagnostics.get("submitted_count") or 0) + 1
                )
            order_created = result.get("order_id") is not None
            order_completed = (
                result_name in {"submitted", "simulated", "filled", "executed"}
                or bool(result.get("real_order_submitted"))
                or (order_created and result_name not in {"blocked", "failed", "hold"})
            )
            if order_completed:
                selected_candidate = candidate
                selected_result = result
                outcome = results_by_symbol[symbol]
                outcome.update({
                    "execution_status": "selected",
                    "skip_reason": None,
                    "broker_submit_called": broker_submit_called,
                    "final_quantity": _candidate_final_quantity(result),
                })
                if fallback_rank and fallback_rank > 1:
                    pipeline_diagnostics["fallback_attempted"] = True
                    pipeline_diagnostics["fallback_selected_rank"] = fallback_rank
                    pipeline_diagnostics["fallback_selected_symbol"] = symbol
                break

            if candidate is compatibility_hold and result_name == "hold":
                results_by_symbol[symbol].update({
                    "execution_status": "hold",
                    "skip_reason": reason or "below_profile_buy_threshold",
                    "broker_submit_called": False,
                })
                break

            if broker_submit_called:
                results_by_symbol[symbol].update({
                    "execution_status": "submit_failed",
                    "skip_reason": reason or "broker_submit_failed",
                    "broker_submit_called": True,
                    "final_quantity": _candidate_final_quantity(result),
                })
                fatal_stop = True
                break

            block_kind = _fallback_candidate_block_kind(result)
            if block_kind == "affordability":
                pipeline_diagnostics["affordability_blocked_count"] = (
                    int(pipeline_diagnostics.get("affordability_blocked_count") or 0) + 1
                )
                results_by_symbol[symbol].update({
                    "execution_status": "skipped",
                    "skip_reason": reason,
                    "broker_submit_called": False,
                    "final_quantity": _candidate_final_quantity(result),
                })
            elif block_kind == "risk":
                pipeline_diagnostics["risk_blocked_count"] = (
                    int(pipeline_diagnostics.get("risk_blocked_count") or 0) + 1
                )
                results_by_symbol[symbol].update({
                    "execution_status": "skipped",
                    "skip_reason": reason,
                    "broker_submit_called": False,
                })
            else:
                results_by_symbol[symbol].update({
                    "execution_status": (
                        "failed" if result_name == "failed" else "blocked"
                    ),
                    "skip_reason": reason or result_name or "candidate_execution_blocked",
                    "broker_submit_called": False,
                })
                fatal_stop = True
                break

            if attempt_index + 1 < len(attempt_candidates):
                pipeline_diagnostics["fallback_attempted"] = True

        if fatal_stop:
            for candidate in attempt_candidates:
                symbol = str(candidate.get("symbol") or "").strip().upper()
                outcome = results_by_symbol.get(symbol) or {}
                if outcome.get("execution_status") == "not_attempted":
                    outcome["skip_reason"] = (
                        "broker_submit_attempted"
                        if pipeline_diagnostics.get("submitted_count")
                        else "global_safe_block"
                    )
        elif selected_candidate is not None:
            for candidate in attempt_candidates:
                symbol = str(candidate.get("symbol") or "").strip().upper()
                outcome = results_by_symbol.get(symbol) or {}
                if outcome.get("execution_status") == "not_attempted":
                    outcome["skip_reason"] = "prior_candidate_selected"

        pipeline_diagnostics["fallback_candidate_results"] = list(
            results_by_symbol.values()
        )
        pipeline_diagnostics["fallback_candidate_results_by_symbol"] = results_by_symbol

        preview_rejections = _canonical_preview_score_gate_failure(
            ranked_candidates[0] if ranked_candidates else None,
            selection_mode=pipeline_diagnostics.get('selection_mode'),
            required_c_score=calendar_gap_risk.get('required_c_score'),
            required_final_score=calendar_gap_risk.get('required_final_score'),
            profile=profile,
        )
        if preview_rejections:
            pipeline_diagnostics.update(_candidate_rejection_payload(preview_rejections))

        final_candidate = (
            selected_candidate
            or last_candidate
            or compatibility_hold
            or (ranked_candidates[0] if ranked_candidates else None)
        )
        if selected_result is not None:
            final_result = selected_result
        elif fatal_stop and last_result is not None:
            final_result = last_result
        elif compatibility_hold is not None and last_result is not None:
            final_result = last_result
        else:
            summary_profile_context = self._profile_context(
                profile=profile,
                candidate=final_candidate,
                scheduler_slot=scheduler_slot,
                user=user,
                pipeline_diagnostics=pipeline_diagnostics,
            )
            summary_run_key = f"{run_key[:47]}_fallback_summary"
            calendar_skip_reason = next(
                (
                    item.get("skip_reason")
                    for item in results_by_symbol.values()
                    if str(item.get("skip_reason") or "").startswith("calendar_gap_")
                ),
                None,
            )
            score_gate_skip_reason = next(
                (
                    item.get("skip_reason")
                    for item in results_by_symbol.values()
                    if item.get("skip_reason") in {
                        "c_quant_unavailable",
                        "c_score_invalid",
                        "c_score_below_threshold",
                        "gpt_analysis_failed",
                        "gpt_analysis_not_completed",
                        "gpt_analysis_incomplete",
                        "gpt_buy_score_missing",
                        "gpt_buy_score_invalid",
                        "gpt_buy_score_below_threshold",
                    }
                ),
                None,
            )
            final_result = self._record_result(
                db,
                user=user,
                provider=provider,
                market=market,
                scheduler_slot=scheduler_slot,
                run_key=summary_run_key,
                result="HOLD",
                reason=(
                    (preview_rejections['reason'] if preview_rejections and not eligible_candidates else None)
                    or calendar_skip_reason
                    or score_gate_skip_reason
                    or ("no_affordable_final_candidate" if eligible_candidates else "no_qualifying_candidate")
                ),
                symbol="NONE",
                profile_context=summary_profile_context,
                create_signal=False,
                failure_diagnostics={
                    'calendar_gap_risk': calendar_gap_risk,
                    **calendar_gap_risk,
                    'pipeline_diagnostics': pipeline_diagnostics,
                },
            )
            final_result["action"] = "hold"

        if preview_rejections:
            # Keep selection, execution attempts and HOLD semantics intact. Only
            # refine the reason of a run that had no eligible execution candidate.
            rejection_payload = _candidate_rejection_payload(preview_rejections)
            if (
                not eligible_candidates
                and str(final_result.get('result') or '').lower() == 'hold'
                and not final_result.get('broker_submit_called')
            ):
                final_result['reason'] = preview_rejections['reason']
                if final_result.get('block_reason') is not None:
                    final_result['block_reason'] = preview_rejections['reason']
            rejection_payload['primary_block_reason'] = (
                None if selected_result is not None else final_result.get('reason')
            )
            pipeline_diagnostics.update(rejection_payload)
            final_result.update(rejection_payload)
            run_id = final_result.get('run_id')
            run = db.get(TradeRunLog, run_id) if run_id is not None else None
            if run is not None and run.owner_user_id == int(user.id):
                persisted = json.loads(run.response_payload or '{}')
                persisted.update({
                    **rejection_payload,
                    'reason': final_result['reason'],
                    'pipeline_diagnostics': pipeline_diagnostics,
                })
                if 'block_reason' in persisted and final_result.get('block_reason') is not None:
                    persisted['block_reason'] = final_result['block_reason']
                run.reason = final_result['reason']
                run.response_payload = json.dumps(persisted, ensure_ascii=False, default=str)
                signal = db.get(SignalLog, run.signal_id) if run.signal_id else None
                if signal is not None and signal.owner_user_id == int(user.id):
                    signal.reason = final_result['reason']

        final_profile_context = self._profile_context(
            profile=profile,
            candidate=final_candidate,
            scheduler_slot=scheduler_slot,
            user=user,
            pipeline_diagnostics=pipeline_diagnostics,
            calendar_gap_risk=calendar_gap_risk,
        )
        persist = getattr(self.candidate_service, "persist_results", None)
        if callable(persist) and final_candidate is not None:
            with _scheduler_stage("result_persistence"):
                persist(
                    db,
                    candidate=final_candidate,
                    run_id=final_result.get("run_id"),
                    profile=profile,
                    user=user,
                    scheduler_slot=scheduler_slot,
                    now=now,
                )
                db.commit()

        analysis_override = (
            final_candidate.get("_analysis_override")
            if isinstance(final_candidate, dict)
            else None
        )
        public_candidate = {
            key: value
            for key, value in (final_candidate or {}).items()
            if not str(key).startswith("_")
        }
        selected_action = (
            analysis_override.get("action")
            if isinstance(analysis_override, dict)
            else (final_result.get("analysis") or {}).get("action")
        )
        if selected_candidate is None and compatibility_hold is None and not fatal_stop:
            selected_action = "hold"
        pipeline_snapshot = (
            final_candidate.get("_pipeline_snapshot")
            if isinstance(final_candidate, dict)
            else None
        )
        final_result.update({
            "action": selected_action or final_result.get("action") or "hold",
            "candidate": public_candidate or None,
            "profile_context": final_profile_context,
            "profile_id": profile.get("id"),
            "profile_snapshot": (
                pipeline_snapshot.get("snapshot")
                if isinstance(pipeline_snapshot, dict)
                else None
            ),
            "pipeline_diagnostics": pipeline_diagnostics,
            "calendar_gap_risk": calendar_gap_risk,
            "calendar_gap_days": (calendar_gap_risk or {}).get("calendar_gap_days"),
            "trade_date": (calendar_gap_risk or {}).get("trade_date"),
            "next_trading_date": (calendar_gap_risk or {}).get("next_trading_date"),
            "pre_market_closure_risk": (calendar_gap_risk or {}).get("pre_market_closure_risk"),
            "long_market_closure_ahead": (calendar_gap_risk or {}).get("long_market_closure_ahead"),
            "calendar_gap_required_c_score": (calendar_gap_risk or {}).get("calendar_gap_required_c_score"),
            "calendar_gap_required_final_score": (calendar_gap_risk or {}).get("calendar_gap_required_final_score"),
            "calendar_gap_position_size_multiplier": (calendar_gap_risk or {}).get("calendar_gap_position_size_multiplier"),
            "calendar_gap_late_entry_cutoff": (calendar_gap_risk or {}).get("calendar_gap_late_entry_cutoff"),
            "calendar_gap_block_reason": (calendar_gap_risk or {}).get("calendar_gap_block_reason"),
            "calendar_gap_risk_flags": (calendar_gap_risk or {}).get("calendar_gap_risk_flags", []),
            "calendar_gap_gating_notes": (calendar_gap_risk or {}).get("calendar_gap_gating_notes", []),
            "candidate_count": len(candidates),
            "fallback_attempted": bool(
                pipeline_diagnostics.get("fallback_attempted")
            ),
            "fallback_selected_rank": pipeline_diagnostics.get(
                "fallback_selected_rank"
            ),
            "fallback_selected_symbol": pipeline_diagnostics.get(
                "fallback_selected_symbol"
            ),
        })
        return final_result

    def _select_candidates(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        profile: dict[str, Any],
        scheduler_slot: str,
        now: datetime,
        account_snapshot: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        selector = self.candidate_service
        if callable(selector):
            value = selector(
                db, user=user, provider=provider, profile=profile,
                scheduler_slot=scheduler_slot, now=now,
            )
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            return [value] if isinstance(value, dict) else []
        method = getattr(selector, 'select_candidates', None)
        if callable(method):
            value = method(
                db, user=user, provider=provider, profile=profile,
                scheduler_slot=scheduler_slot, now=now,
                **({'account_snapshot': account_snapshot} if isinstance(selector, UserAutoTradingCandidateService) else {}),
            )
            return [item for item in (value or []) if isinstance(item, dict)]
        candidate = selector.select_candidate(
            db, user=user, provider=provider, profile=profile,
            scheduler_slot=scheduler_slot, now=now,
        )
        return [candidate] if isinstance(candidate, dict) else []

    def _choose_profile_candidate(
        self,
        db: Session,
        *,
        provider: str,
        candidates: list[dict[str, Any]],
        now: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if len(candidates) <= 1:
            return candidates[0], None
        analyzer = getattr(self.execution_service, 'analysis_service', None)
        analyze = getattr(analyzer, 'analyze', None)
        if not callable(analyze):
            return candidates[0], None
        evaluated: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        for index, candidate in enumerate(candidates):
            try:
                result = dict(analyze(
                    db,
                    provider=provider,
                    symbol=str(candidate['symbol']),
                    gate_level=2,
                    now=now,
                ) or {})
            except Exception as exc:
                result = {
                    'action': 'hold',
                    'reason': 'analysis_unavailable',
                    'hard_blocked': True,
                    'gating_notes': [f'{exc.__class__.__name__}: {str(exc)[:160]}'],
                }
            evaluated.append((index, candidate, result))
        selected_index, selected_candidate, selected_analysis = max(
            evaluated,
            key=lambda item: (
                _number(
                    item[2].get('final_buy_score')
                    or item[2].get('score')
                    or item[1].get('quant_buy_score')
                ),
                -item[0],
            ),
        )
        del selected_index
        return selected_candidate, selected_analysis

    @staticmethod
    def _profile_context(
        *,
        profile: dict[str, Any],
        candidate: dict[str, Any] | None = None,
        scheduler_slot: str,
        user: User,
        pipeline_diagnostics: dict[str, Any] | None = None,
        calendar_gap_risk: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        settings = profile.get('effective_settings')
        settings = settings if isinstance(settings, dict) else profile.get('settings')
        settings = settings if isinstance(settings, dict) else {}
        entry_settings = settings.get('entry')
        entry_settings = entry_settings if isinstance(entry_settings, dict) else {}
        selected_calendar_risk = calendar_gap_risk
        if selected_calendar_risk is None and isinstance(pipeline_diagnostics, dict):
            selected_calendar_risk = pipeline_diagnostics.get('calendar_gap_risk')
        capital = settings.get('capital')
        capital = capital if isinstance(capital, dict) else profile.get('capital')
        capital = capital if isinstance(capital, dict) else {}
        pipeline_snapshot = (candidate or {}).get('_pipeline_snapshot')
        snapshot_data = (
            pipeline_snapshot.get('snapshot')
            if isinstance(pipeline_snapshot, dict)
            else {}
        )
        snapshot_data = snapshot_data if isinstance(snapshot_data, dict) else {}
        snapshot_diagnostics = snapshot_data.get('diagnostics')
        snapshot_diagnostics = snapshot_diagnostics if isinstance(snapshot_diagnostics, dict) else {}
        capital_state = snapshot_diagnostics.get('capital_state')
        capital_state = capital_state if isinstance(capital_state, dict) else {}
        effective_entry_budget = (
            snapshot_data.get('effective_entry_budget_krw')
            if snapshot_data.get('effective_entry_budget_krw') is not None
            else capital_state.get('effective_next_entry_budget_krw')
        )
        return {
            'profile_id': profile.get('id'),
            'profile_key': profile.get('profile_key'),
            'profile_name': profile.get('custom_name') or profile.get('display_name'),
            'owner_user_id': int(user.id),
            'scheduler_slot': scheduler_slot,
            'profile_snapshot_id': (candidate or {}).get('profile_snapshot_id'),
            'symbol': (candidate or {}).get('symbol'),
            'symbol_name': (candidate or {}).get('name'),
            'quant_rank': (candidate or {}).get('quant_rank'),
            'ai_rank': (candidate or {}).get('ai_rank'),
            'sizing_source': 'automation_profile',
            'sizing_mode': str(capital.get('sizing_mode') or 'equity_pct').strip().lower(),
            'effective_entry_budget_krw': effective_entry_budget,
            'profile_budget_krw': effective_entry_budget,
            'fixed_budget_krw': capital.get('fixed_budget'),
            'target_position_pct': capital.get('target_position_pct'),
            'max_position_pct': capital.get('max_position_pct'),
            'max_total_exposure_pct': capital.get('max_total_exposure_pct'),
            'max_order_notional_krw': capital.get('max_order_notional_krw'),
            'max_open_positions': int(settings.get('max_open_positions') or 1),
            'min_final_score': max(65.0, _number(entry_settings.get('min_final_score')) or 65.0),
            'quant_selection_mode': (pipeline_diagnostics or {}).get('selection_mode') if isinstance(pipeline_diagnostics, dict) else None,
            'calendar_gap_risk': selected_calendar_risk,
            'pipeline': 'raw_universe->profile_eligibility->canonical_quant_top50->quant_top10->ai_top5->final_candidate',
            'pipeline_diagnostics': pipeline_diagnostics or {},
        }
    def _select_candidate(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        profile: dict[str, Any],
        scheduler_slot: str,
        now: datetime,
    ):
        selector = self.candidate_service
        if callable(selector):
            return selector(
                db, user=user, provider=provider, profile=profile,
                scheduler_slot=scheduler_slot, now=now,
            )
        return selector.select_candidate(
            db, user=user, provider=provider, profile=profile,
            scheduler_slot=scheduler_slot, now=now,
        )

    def _manage_positions(self, db: Session, **kwargs: Any) -> dict[str, Any]:
        if kwargs.get('provider') == 'kis':
            user = kwargs['user']
            snapshot = kwargs.get('snapshot')
            expected = f'user:{user.id}:kis:KR'
            if (not isinstance(snapshot, dict) or snapshot.get('connected') is not True
                    or snapshot.get('owner_user_id') != user.id
                    or snapshot.get('provider') != 'kis' or snapshot.get('market') != 'KR'
                    or snapshot.get('broker_account_id') != expected
                    or snapshot.get('environment') not in {'paper', 'live'}):
                record_gate('ACCOUNT_SCOPE', actual={'owner_user_id': (snapshot or {}).get('owner_user_id')},
                            required={'owner_user_id': user.id}, reason='account_scope_mismatch')
                raise ValueError('account_scope_mismatch')
            credential = db.query(UserBrokerCredential.environment).filter_by(user_id=user.id, provider='kis').first()
            if credential is not None and snapshot['environment'] != credential.environment:
                record_gate('ACCOUNT_SCOPE', reason='account_scope_mismatch')
                raise ValueError('account_scope_mismatch')
            record_gate('ACCOUNT_SCOPE', actual={'owner_user_id': snapshot['owner_user_id'],
                'broker_account_id': snapshot['broker_account_id'], 'environment': snapshot['environment']},
                required={'owner_user_id': user.id, 'broker_account_id': expected})
            positions = snapshot.get('positions')
            if (snapshot.get('positions_reliable') is not True or not isinstance(positions, list)
                    or any(not isinstance(item, dict) for item in positions)):
                raise ValueError('account_snapshot_unavailable')
            block = _broker_order_block(snapshot) or position_management_block_reason(
                # Existing user risk gates still count owned open lifecycles
                # before possible-order reads or submission. Closing records
                # and unresolved exits must stop entry analysis immediately.
                db, owner_user_id=user.id, allow_own_open=True, with_evidence=True,
            )
            if block:
                return {'action': 'hold', **block, 'positions': positions,
                        'entry_blocked': True, 'position_monitor_state': 'active',
                        'blocked_stage': 'position_management', 'account_scope_verified': True,
                        'entry_analysis_started': False,
                        'held_position_count': sum(abs(_number(item.get('quantity') or item.get('qty'))) > 0 for item in positions)}
        manager = self.position_management_service
        if callable(manager):
            result = dict(manager(db, **kwargs) or {})
        else:
            result = dict(manager.manage(db, **kwargs) or {})
        result.setdefault('entry_blocked', bool(result.get('positions')))
        result.setdefault('next_stage', 'profile_watchlist' if result.get('action') == 'entry_scan' else None)
        result['open_orders_reliable'] = kwargs['snapshot'].get('open_orders_reliable', True)
        result['open_sell_order_count'] = sum(
            str(item.get('side')).lower() == 'sell'
            and str(item.get('status')).upper() in _ACTIVE_ORDER_STATUSES
            and (_optional_number(item.get('remaining_quantity')) or 0) > 0
            for item in kwargs['snapshot'].get('open_orders', []) if isinstance(item, dict))
        return result

    def _slots(
        self,
        db: Session | None,
        provider: str,
        now: datetime,
    ) -> list[tuple[str, datetime]]:
        normalized_provider = str(provider).strip().lower()
        market, timezone = _SCOPE[normalized_provider]
        values: set[str] = set()
        if db is not None and self.automation_profiles is not None:
            for _user, _settings, profile_schedule in self._eligible_user_profiles(
                db,
                provider=normalized_provider,
                market=market,
                now=now,
            ):
                values.update(self._profile_analysis_times(profile_schedule))
        if not values:
            values.update(
                str(item.get('time'))
                for item in self.session_service.get_entry_slots(market)
                if isinstance(item, dict) and item.get('time')
            )
        local_now = now.astimezone(timezone)
        result = []
        for value in sorted(values):
            try:
                hour, minute = (int(part) for part in value.split(':', 1))
            except (TypeError, ValueError):
                continue
            candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate <= local_now:
                candidate += timedelta(days=1)
            result.append((value, candidate))
        return result

    def _eligible_user_profiles(
        self,
        db: Session,
        *,
        provider: str,
        market: str,
        now: datetime,
    ) -> list[tuple[User, UserTradingSettings, dict[str, Any]]]:
        """Return active owner profiles that are allowed to drive dispatch slots."""
        rows: list[tuple[User, UserTradingSettings, dict[str, Any]]] = []
        users = (
            db.query(User)
            .filter(User.enabled.is_(True))
            .order_by(User.id.asc())
            .all()
        )
        for user in users:
            if str(user.role or '').strip().lower() == 'admin':
                continue
            settings = self._existing_settings(db, user)
            if (
                settings is None
                or not bool(settings.enabled)
                or not bool(settings.auto_trading_enabled)
            ):
                continue
            if str(settings.auto_trading_provider or '').strip().lower() != provider:
                continue
            profile_schedule = self._owned_profile_schedule(
                db,
                user=user,
                provider=provider,
                market=market,
                now=now,
            )
            if profile_schedule is None:
                continue
            if not self._profile_analysis_times(profile_schedule):
                continue
            rows.append((user, settings, profile_schedule))
        return rows

    def _owned_profile_schedule(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        market: str,
        now: datetime,
    ) -> dict[str, Any] | None:
        """Resolve only the active profile owned by this exact regular user."""
        try:
            schedule = self.automation_profiles.selected_owned_profile_schedule(
                db,
                owner_user_id=int(user.id),
                now=now,
            )
        except Exception:
            return None
        if not isinstance(schedule, dict) or schedule.get('status') != 'active':
            return None
        profile = schedule.get('profile')
        if not isinstance(profile, dict):
            return None
        try:
            owner_user_id = int(profile.get('owner_user_id'))
        except (TypeError, ValueError):
            return None
        if owner_user_id != int(user.id):
            return None
        if profile.get('enabled') is not True:
            return None
        if str(profile.get('custom_status') or '').strip().lower() != 'active':
            return None
        if str(profile.get('provider') or '').strip().lower() != provider:
            return None
        if str(profile.get('market') or '').strip().upper() != market:
            return None
        return schedule

    @staticmethod
    def _profile_analysis_times(
        profile_schedule: dict[str, Any] | None,
    ) -> set[str]:
        if not isinstance(profile_schedule, dict):
            return set()
        profile = profile_schedule.get('profile')
        if not isinstance(profile, dict):
            return set()
        effective = profile.get('effective_settings')
        effective = effective if isinstance(effective, dict) else profile.get('settings')
        entry = effective.get('entry') if isinstance(effective, dict) else None
        if not isinstance(entry, dict):
            return set()
        values: set[str] = set()
        for raw in entry.get('analysis_times') or []:
            try:
                hour, minute = (int(part) for part in str(raw).split(':', 1))
                if 0 <= hour <= 23 and 0 <= minute <= 59:
                    values.add(f'{hour:02d}:{minute:02d}')
            except (TypeError, ValueError):
                continue
        if 'analysis_times' in profile_schedule:
            canonical: set[str] = set()
            for raw in profile_schedule.get('analysis_times') or []:
                try:
                    hour, minute = (int(part) for part in str(raw).split(':', 1))
                    if 0 <= hour <= 23 and 0 <= minute <= 59:
                        canonical.add(f'{hour:02d}:{minute:02d}')
                except (TypeError, ValueError):
                    continue
            return values.intersection(canonical)
        return values

    @staticmethod
    def _settings(db: Session, user: User) -> UserTradingSettings:
        row = (
            db.query(UserTradingSettings)
            .filter(UserTradingSettings.user_id == int(user.id))
            .first()
        )
        if row is None:
            row = UserTradingSettings(user_id=int(user.id))
            db.add(row)
            db.commit()
            db.refresh(row)
        return row

    @staticmethod
    def _existing_settings(
        db: Session,
        user: User,
    ) -> UserTradingSettings | None:
        return (
            db.query(UserTradingSettings)
            .filter(UserTradingSettings.user_id == int(user.id))
            .first()
        )

    @staticmethod
    def _claim(db: Session, **values: Any) -> UserAutoTradingSlotClaim | None:
        user_id = int(values['user_id'])
        provider = str(values['provider'])
        market = str(values['market'])
        trading_date = str(values['trading_date'])
        slot = str(values['scheduler_slot'])
        run_key = f'uauto_{user_id}_{provider}_{trading_date}_{slot}'.replace(':', '')
        row = UserAutoTradingSlotClaim(
            user_id=user_id,
            provider=provider,
            market=market,
            trading_date=trading_date,
            scheduler_slot=slot,
            run_key=run_key[:64],
            status='claimed',
        )
        db.add(row)
        try:
            db.commit()
            db.refresh(row)
            return row
        except IntegrityError:
            db.rollback()
            return None

    @staticmethod
    def _finish_claim(db: Session, claim: UserAutoTradingSlotClaim, result: dict[str, Any]) -> None:
        row = db.get(UserAutoTradingSlotClaim, int(claim.id))
        if row is None:
            return
        was_retry = row.status == 'retry_pending'
        row.status = 'failed' if str(result.get('result') or '').lower() == 'failed' else 'completed'
        row.result = str(result.get('result') or '')[:40]
        row.reason = str(result.get('reason') or '')[:160]
        # Retry callbacks finish outside the original dispatcher worker. Update
        # only its still-active ledger row; never resurrect a timed-out slot.
        from app.services.scheduler_slot_dispatcher import SchedulerSlotDispatcher
        key = f'user-{row.user_id}:{row.provider}:{row.trading_date}:{row.scheduler_slot}'
        ledger = db.query(AutomationSchedulerSlot).filter_by(slot_key=key).first()
        if was_retry and ledger is not None and ledger.status in {'running', 'retry_pending'}:
            ledger.status, ledger.reason = SchedulerSlotDispatcher._outcome(result)
            ledger.finished_at = datetime.now(UTC).replace(tzinfo=None)
            ledger.result_json = json.dumps(result, ensure_ascii=False, default=str)
        db.commit()

    @staticmethod
    def _live_gate_reason(settings: UserTradingSettings, provider: str) -> str | None:
        if str(settings.trading_mode or 'paper').strip().lower() != 'live':
            return None
        if not bool(settings.live_trading_enabled):
            return 'live_trading_disabled'
        if (
            str(provider or '').strip().lower() != 'kis'
            or str(settings.auto_trading_provider or '').strip().lower() != 'kis'
        ):
            return 'auto_live_kis_provider_required'
        if settings.auto_live_confirmed_at is None:
            return 'auto_live_confirmation_required'
        if bool(settings.kill_switch):
            return 'user_kill_switch_enabled'
        return None

    def _record_profile_missing_skip(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        market: str,
        scheduler_slot: str,
        run_key: str,
    ) -> dict[str, Any]:
        """Record a scheduler outcome without creating a trading SignalLog."""
        run = db.query(TradeRunLog).filter(
            TradeRunLog.owner_user_id == int(user.id),
            TradeRunLog.run_key == run_key,
        ).first()
        if run is None:
            run = TradeRunLog(
                owner_user_id=int(user.id),
                run_key=run_key,
                trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                symbol='NONE',
                mode='user_scheduler',
                stage='done',
                result='skipped',
                reason='automation_profile_missing',
            )
            db.add(run)
        else:
            run.trigger_source = USER_SCHEDULER_TRIGGER_SOURCE
            run.symbol = 'NONE'
            run.mode = 'user_scheduler'
            run.stage = 'done'
            run.result = 'skipped'
            run.reason = 'automation_profile_missing'
            run.signal_id = None
            run.order_id = None
        run.request_payload = json.dumps({
            'provider': provider,
            'market': market,
            'scheduler_slot': scheduler_slot,
            'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
            'precondition': 'owner_automation_profile',
        }, ensure_ascii=False, default=str)
        run.response_payload = json.dumps({
            'owner_user_id': int(user.id),
            'result': 'skipped',
            'reason': 'automation_profile_missing',
            'trading_signal_created': False,
            'execution_service_called': False,
            **market_regime_diagnostics(get_run_market_regime_context(db)),
        }, ensure_ascii=False, default=str)
        db.commit()
        return {
            'owner_user_id': int(user.id),
            'provider': provider,
            'market': market,
            'symbol': 'NONE',
            'scheduler_slot': scheduler_slot,
            'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
            'result': 'skipped',
            'reason': 'automation_profile_missing',
            'run_id': run.id,
            'signal_id': None,
            'order_id': None,
            'real_order_submitted': False,
            'broker_submit_called': False,
        }

    def _record_result(
        self,
        db: Session,
        *,
        user: User,
        provider: str,
        market: str,
        scheduler_slot: str,
        run_key: str,
        result: str,
        reason: str,
        symbol: str,
        position_management: dict[str, Any] | None = None,
        profile_context: dict[str, Any] | None = None,
        create_signal: bool = True,
        failure_stage: str | None = None,
        failure_diagnostics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        failure_payload = dict(failure_diagnostics or {})
        if (position_management or {}).get('shadow_analysis_status'):
            failure_payload['shadow_analysis_status'] = position_management['shadow_analysis_status']
        if failure_stage:
            failure_payload['failure_stage'] = str(failure_stage)
        result_stage = (
            str(failure_payload.get('failure_stage') or 'done')[:20]
            if result.lower() == 'failed'
            else 'done'
        )
        run = db.query(TradeRunLog).filter(
            TradeRunLog.owner_user_id == int(user.id),
            TradeRunLog.run_key == run_key,
        ).first()
        if run is None:
            run = TradeRunLog(
                owner_user_id=int(user.id),
                run_key=run_key,
                trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                symbol=symbol[:20] or 'NONE',
                mode='user_scheduler',
                stage=result_stage,
                result=result,
                reason=reason,
                request_payload=json.dumps({
                    'provider': provider,
                    'market': market,
                    'scheduler_slot': scheduler_slot,
                    'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
                    'trading_mode': str(self._settings(db, user).trading_mode or 'paper'),
                    'profile_context': profile_context,
                }, ensure_ascii=False, default=str),
            )
            db.add(run)
        else:
            run.trigger_source = USER_SCHEDULER_TRIGGER_SOURCE
            run.symbol = symbol[:20] or 'NONE'
            run.mode = 'user_scheduler'
            run.stage = result_stage
            run.result = result
            run.reason = reason
        signal = None
        if create_signal:
            signal = SignalLog(
                owner_user_id=int(user.id),
                symbol=symbol[:20] or 'NONE',
                action='hold' if result.upper() != 'SELL' else 'sell',
                reason=reason,
                signal_status=result,
                trigger_source=USER_SCHEDULER_TRIGGER_SOURCE,
                timeframe=scheduler_slot,
                hard_blocked=result.lower() in {'blocked', 'failed'},
            )
            db.add(signal)
            db.flush()
        run.signal_id = signal.id if signal is not None else None
        response_payload = {
            'owner_user_id': int(user.id),
            'provider': provider,
            'market': market,
            'scheduler_slot': scheduler_slot,
            'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
            'result': result,
            'reason': reason,
            'position_management': position_management,
            'trading_signal_created': signal is not None,
            'profile_context': profile_context,
            **failure_payload,
            **market_regime_diagnostics(get_run_market_regime_context(db)),
        }
        run.response_payload = json.dumps(
            response_payload,
            ensure_ascii=False,
            default=str,
        )
        db.commit()
        return {
            'owner_user_id': int(user.id),
            'provider': provider,
            'market': market,
            'symbol': symbol,
            'scheduler_slot': scheduler_slot,
            'trigger_source': USER_SCHEDULER_TRIGGER_SOURCE,
            'result': result,
            'reason': reason,
            'run_id': run.id,
            'signal_id': signal.id if signal is not None else None,
            'order_id': None,
            'position_management': position_management,
            'trading_signal_created': signal is not None,
            'real_order_submitted': False,
            'broker_submit_called': False,
            'profile_context': profile_context,
            **failure_payload,
        }

    def _safe_failure(
        self,
        db: Session,
        *,
        exception: Exception | None = None,
        profile_context: dict[str, Any] | None = None,
        retry_diagnostics: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        details = _failure_details(exception)
        if getattr(exception, 'run_diagnostics', None):
            details['run_diagnostics'] = exception.run_diagnostics
        if retry_diagnostics:
            details.update(retry_diagnostics)
        return self._record_result(
            db,
            **kwargs,
            profile_context=profile_context,
            result='failed',
            reason='user_scheduler_processing_failed',
            symbol='NONE',
            failure_stage=details['failure_stage'],
            failure_diagnostics=details,
        )


def _profile_exit_settings(profile: dict[str, Any] | None) -> dict[str, float | None]:
    source = profile if isinstance(profile, dict) else {}
    settings = source.get('effective_settings')
    settings = settings if isinstance(settings, dict) else source.get('settings')
    settings = settings if isinstance(settings, dict) else {}
    exit_settings = settings.get('exit') if isinstance(settings.get('exit'), dict) else {}
    return {
        'stop_loss_pct': _number(exit_settings.get('stop_loss_pct')) or None,
        'take_profit_pct': _number(exit_settings.get('take_profit_pct')) or None,
    }


def _json_object(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float:
    try:
        return float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _symbol_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        raw = item.get('symbol') if isinstance(item, dict) else item
        symbol = normalize_symbol_identity(raw)
        if symbol and symbol not in seen:
            seen.add(symbol)
            result.append(symbol)
    return result


def _empty_fallback_diagnostics() -> dict[str, Any]:
    return {
        "fallback_attempted": False,
        "eligible_candidate_count": 0,
        "evaluated_candidate_count": 0,
        "affordability_blocked_count": 0,
        "risk_blocked_count": 0,
        "submitted_count": 0,
        "fallback_selected_rank": None,
        "fallback_selected_symbol": None,
        "fallback_candidate_results": [],
        "fallback_candidate_results_by_symbol": {},
    }


def _is_canonical_fallback_pipeline(
    *,
    provider: str,
    pipeline_diagnostics: Any,
    candidates: list[dict[str, Any]],
) -> bool:
    return (
        str(provider or "").strip().lower() == "kis"
        and isinstance(pipeline_diagnostics, dict)
        and pipeline_diagnostics.get("canonical_profile_pipeline") is True
        and str(pipeline_diagnostics.get("selection_mode") or "").strip().upper()
        == "A_TOP5_C_GPT"
        and any(
            isinstance(candidate.get("_pipeline_preview"), dict)
            and isinstance(candidate.get("_pipeline_snapshot"), dict)
            for candidate in candidates
        )
    )


def _candidate_rejection_payload(failure: dict[str, Any]) -> dict[str, Any]:
    return {
        'primary_block_reason': failure['reason'],
        'score_gate_candidate': failure['candidate'],
        'candidate_rejection_summary': failure['summary'],
        'candidate_rejections': failure['rejections'],
    }


def _canonical_preview_score_gate_failure(
    pipeline_candidate: Any,
    *,
    selection_mode: Any,
    required_c_score: float | None = None,
    required_final_score: float | None = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Explain retained preview rows without changing execution eligibility."""
    pipeline_candidate = pipeline_candidate if isinstance(pipeline_candidate, dict) else {}
    preview = pipeline_candidate.get('_pipeline_preview')
    preview = preview if isinstance(preview, dict) else {}
    rows = preview.get('items')
    if not isinstance(rows, list):
        rows = preview.get('quant_ranked_candidates')
    if not isinstance(rows, list):
        return None
    rows = [row for row in rows if isinstance(row, dict)]
    active_rows = [row for row in rows if row.get('selected_by_a_top5') is True]
    if not active_rows:
        active_rows = rows
    mode = str(selection_mode or preview.get('selection_mode') or '').strip().upper()
    settings = (profile or {}).get('effective_settings') or (profile or {}).get('settings') or {}
    entry = settings.get('entry') or {}
    profile_threshold = max(BUY_FINAL_MIN, _number(entry.get('min_final_score')))
    final_threshold = max(profile_threshold, _optional_number(required_final_score) or profile_threshold)
    rejections = []
    seen = set()
    for row in active_rows:
        symbol = normalize_symbol_identity(row.get('symbol'))
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        gate = evaluate_a_top5_score_gate(row)
        is_a_top5 = mode == 'A_TOP5_C_GPT' or row.get('selected_by_a_top5') is True
        status = str(row.get('gpt_analysis_status') or 'not_run').strip().lower()
        used = bool(row.get('gpt_used'))
        gpt_score = finite_score(row.get('ai_buy_score', row.get('gpt_buy_score')))
        final_score = finite_score(row.get('final_buy_score', row.get('final_entry_score')))
        reason = None
        stage = 0
        if is_a_top5 and not gate['quant_c_gate_passed']:
            reason = gate['a_top5_score_gate_reason']
        elif is_a_top5 and required_c_score is not None and gate['quant_c_score'] < float(required_c_score):
            reason = 'calendar_gap_c_below_threshold'
        elif status == 'failed':
            reason, stage = 'gpt_analysis_failed', 1
        elif not used or status == 'not_run':
            reason, stage = 'no_gpt_completed_candidate', 1
        elif status != 'completed':
            reason, stage = 'gpt_analysis_incomplete', 1
        elif gpt_score is None:
            reason, stage = ('gpt_buy_score_missing' if row.get('ai_buy_score') is None else 'gpt_buy_score_invalid'), 1
        elif gpt_score < A_TOP5_GPT_MIN_BUY_SCORE:
            reason, stage = 'gpt_buy_score_below_threshold', 2
        elif finite_score(row.get('ai_sell_score', row.get('gpt_sell_score'))) is None:
            reason, stage = 'gpt_analysis_incomplete', 1
        elif final_score is None:
            reason, stage = 'final_score_unavailable', 3
        elif final_score < final_threshold:
            reason, stage = (
                'below_profile_buy_threshold' if final_score < profile_threshold
                else 'calendar_gap_final_below_threshold'
            ), 3
        elif (
            row.get('data_sufficient') is False
            or (_optional_number(row.get('current_price')) or 0) <= 0
            or str(row.get('indicator_status') or '').strip().lower() not in {'ok', 'partial'}
        ):
            reason, stage = 'data_quality_blocked', 4
        elif row.get('hard_blocked') or row.get('hard_block_reason') or row.get('analysis_blocked'):
            reason, stage = str(row.get('hard_block_reason') or 'candidate_hard_blocked'), 5
        if reason is None:
            continue
        diagnostic = {
            'symbol': symbol,
            **gate,
            'quant_c_status': row.get('quant_c_status'),
            'required_c_score': required_c_score if required_c_score is not None else gate['quant_c_threshold'],
            'ai_buy_score': gpt_score,
            'gpt_used': used,
            'gpt_analysis_status': status,
            'required_gpt_buy_score': A_TOP5_GPT_MIN_BUY_SCORE,
            'final_buy_score': final_score,
            'required_final_buy_score': final_threshold,
            'data_sufficient': row.get('data_sufficient'),
            'indicator_status': row.get('indicator_status'),
            'skip_reason': reason,
            'block_reason': reason,
            'funnel_stage': stage,
        }
        rejections.append(diagnostic)
    if not rejections:
        return None
    primary = max(rejections, key=lambda item: item['funnel_stage'])
    summary = {}
    for rejection in rejections:
        reason = rejection['block_reason']
        summary[reason] = summary.get(reason, 0) + 1
    return {'reason': primary['block_reason'], 'candidate': primary, 'summary': summary, 'rejections': rejections}


def _canonical_c_score(candidate: dict[str, Any]) -> float | None:
    score = _optional_number(candidate.get("quant_c_score"))
    if score is None:
        score = _optional_number(candidate.get("entry_quant_score"))
    return score


def _canonical_gpt_completed(candidate: dict[str, Any]) -> bool:
    return (
        bool(candidate.get("gpt_used"))
        and str(candidate.get("gpt_analysis_status") or "").strip().lower()
        == "completed"
        and _optional_number(candidate.get("ai_buy_score")) is not None
        and _optional_number(candidate.get("ai_sell_score")) is not None
    )


def _canonical_hard_blocked(
    candidate: dict[str, Any],
    *,
    analysis_override: dict[str, Any],
) -> bool:
    gpt_context = candidate.get("gpt_context")
    gpt_context = gpt_context if isinstance(gpt_context, dict) else {}
    analysis = candidate.get("analysis")
    analysis = analysis if isinstance(analysis, dict) else {}
    event_risk = candidate.get("event_risk")
    event_risk = event_risk if isinstance(event_risk, dict) else {}
    candidate_risk_flags = {
        str(flag).strip()
        for flag in (candidate.get("risk_flags") or [])
        if str(flag).strip()
    }
    override_block_reason = str(
        analysis_override.get("block_reason") or ""
    ).strip()
    soft_score_blocks = {
        "below_profile_buy_threshold",
        "profile_final_candidate_below_entry_gate",
        "final_score_below_threshold",
    }
    return bool(
        candidate.get("hard_blocked")
        or candidate.get("analysis_blocked")
        or candidate.get("hard_block_reason")
        or gpt_context.get("hard_block_reason")
        or event_risk.get("entry_blocked")
        or "event_risk_entry_block" in candidate_risk_flags
        or analysis.get("hard_blocked")
        or analysis.get("block_reason")
        or analysis_override.get("hard_blocked")
        or (
            override_block_reason
            and override_block_reason not in soft_score_blocks
        )
    )


def _fallback_eligibility_reason(
    candidate: dict[str, Any],
    *,
    analysis_override: dict[str, Any],
    required_c_score: float | None = None,
    required_final_score: float | None = None,
) -> str | None:
    is_a_top5_c_gpt = (
        str(candidate.get("quant_selection_mode") or "").strip().upper()
        == "A_TOP5_C_GPT"
    )
    c_score = _canonical_c_score(candidate)
    if is_a_top5_c_gpt:
        candidate.setdefault("quant_c_score", c_score)
        gate_reason = apply_a_top5_score_gate(candidate)
        if gate_reason:
            return gate_reason
    elif (
        c_score is None
        or c_score < 70.0
        or candidate.get("quant_c_gate_passed") is False
    ):
        return "below_c_score_threshold"
    if required_c_score is not None and (
        c_score is None or c_score < float(required_c_score)
    ):
        return "calendar_gap_c_below_threshold"
    if not _canonical_gpt_completed(candidate):
        return "gpt_not_completed"
    final_score = (
        finite_score(candidate.get("final_buy_score"))
        if is_a_top5_c_gpt
        else _optional_number(candidate.get("final_buy_score"))
    )
    if final_score is None or final_score < 65.0:
        return "below_final_score_threshold"
    if required_final_score is not None and final_score < float(required_final_score):
        return "calendar_gap_final_below_threshold"
    if _canonical_hard_blocked(candidate, analysis_override=analysis_override):
        return "candidate_hard_blocked"
    if str(analysis_override.get("action") or "").strip().lower() != "buy":
        return str(
            analysis_override.get("reason")
            or analysis_override.get("block_reason")
            or "analysis_blocked"
        )
    return None


def _fallback_is_below_threshold_hold(candidate: dict[str, Any]) -> bool:
    analysis_override = candidate.get("_analysis_override")
    analysis_override = analysis_override if isinstance(analysis_override, dict) else {}
    final_score = _optional_number(candidate.get("final_buy_score"))
    is_a_top5_c_gpt = (
        str(candidate.get("quant_selection_mode") or "").strip().upper()
        == "A_TOP5_C_GPT"
    )
    c_score = _canonical_c_score(candidate)
    if is_a_top5_c_gpt:
        score_gate_passed = apply_a_top5_score_gate(candidate) is None
    else:
        score_gate_passed = bool(
            c_score is not None
            and c_score >= 70.0
            and candidate.get("quant_c_gate_passed") is not False
        )
    return (
        score_gate_passed
        and _canonical_gpt_completed(candidate)
        and not _canonical_hard_blocked(
            candidate,
            analysis_override=analysis_override,
        )
        and (
            is_a_top5_c_gpt
            or str(analysis_override.get("action") or "").strip().lower() == "hold"
        )
        and (
            final_score is None
            or final_score < 65.0
            or str(analysis_override.get("reason") or "").strip()
            in {
                "below_profile_buy_threshold",
                "profile_final_candidate_below_entry_gate",
            }
        )
    )


def _fallback_candidate_block_kind(result: dict[str, Any]) -> str | None:
    reason = str(result.get("reason") or "").strip()
    if reason in {"calendar_gap_c_below_threshold", "calendar_gap_final_below_threshold"}:
        return "risk"
    if reason in {"quantity_invalid", "kis_market_buy_qty_unavailable"}:
        return "affordability"
    if reason not in {"duplicate_position", "duplicate_open_order"}:
        return None
    risk = result.get("risk")
    risk = risk if isinstance(risk, dict) else {}
    flags = {
        str(flag).strip()
        for flag in (risk.get("risk_flags") or [])
        if str(flag).strip()
    }
    if flags and flags <= {"duplicate_position", "duplicate_open_order"}:
        return "risk"
    return None


def _candidate_final_quantity(result: dict[str, Any]) -> int | None:
    sizing = result.get("sizing")
    sizing = sizing if isinstance(sizing, dict) else {}
    for key in ("final_quantity", "quantity"):
        value = _int_or_none(sizing.get(key))
        if value is not None:
            return value
    return None


def _canonical_pipeline_lineage(
    preview: dict[str, Any],
    *,
    snapshot_items: list[dict[str, Any]],
) -> dict[str, Any]:
    snapshot_symbols = _symbol_list(snapshot_items)

    def values_or(name: str, fallback: list[str]) -> list[str]:
        values = preview.get(name)
        return _symbol_list(values) if isinstance(values, list) else list(fallback)

    runtime_input = values_or('runtime_input_symbols', snapshot_symbols)
    runtime_quant = values_or(
        'runtime_quant_candidate_symbols',
        _symbol_list(
            preview.get('quant_ranked_candidates')
            or preview.get('top_quant_candidates')
            or preview.get('items')
        ),
    )
    runtime_top5 = values_or('runtime_quant_top5_symbols', runtime_quant[:5])
    gpt_targets = values_or('gpt_target_symbols', runtime_top5)
    gpt_completed = values_or('gpt_completed_symbols', [])

    final_values = preview.get('final_ranked_candidates')
    final_candidates = final_values if isinstance(final_values, list) else []
    final_symbols = _symbol_list(
        final_candidates
        if final_candidates
        else preview.get('final_candidate_symbols')
    )
    final_rank_1 = next(
        (
            normalize_symbol_identity(item.get('symbol'))
            for item in final_candidates
            if isinstance(item, dict)
            and (
                _int_or_none(item.get('final_rank')) == 1
                or bool(item.get('final_selected'))
            )
        ),
        final_symbols[0] if final_symbols else None,
    )
    selected_symbol = normalize_symbol_identity(preview.get('selected_final_symbol'))
    if not selected_symbol:
        selected_symbol = final_rank_1

    return {
        'profile_snapshot_selected_symbols': snapshot_symbols,
        'runtime_input_symbols': runtime_input,
        'runtime_quant_candidate_symbols': runtime_quant,
        'runtime_quant_top5_symbols': runtime_top5,
        'gpt_target_symbols': gpt_targets,
        'gpt_completed_symbols': gpt_completed,
        'final_candidate_symbols': final_symbols,
        'selected_symbol': selected_symbol,
        'final_rank_1_symbol': final_rank_1,
        'final_selected_count': sum(
            1
            for item in final_candidates
            if isinstance(item, dict) and bool(item.get('final_selected'))
        ),
    }


def _validate_canonical_pipeline_lineage(lineage: dict[str, Any]) -> None:
    snapshot = set(lineage.get('profile_snapshot_selected_symbols') or [])
    runtime_input = set(lineage.get('runtime_input_symbols') or [])
    runtime_quant = set(lineage.get('runtime_quant_candidate_symbols') or [])
    runtime_top5 = set(lineage.get('runtime_quant_top5_symbols') or [])
    gpt_targets = set(lineage.get('gpt_target_symbols') or [])
    gpt_completed = set(lineage.get('gpt_completed_symbols') or [])
    final_candidates = set(lineage.get('final_candidate_symbols') or [])

    if runtime_input != snapshot:
        raise ValueError('runtime_input_outside_profile_snapshot')
    if not runtime_quant <= runtime_input:
        raise ValueError('runtime_quant_outside_runtime_input')
    if not runtime_top5 <= runtime_quant:
        raise ValueError('runtime_top5_outside_runtime_quant')
    if not gpt_targets <= runtime_top5:
        raise ValueError('gpt_target_outside_runtime_top5')
    if not gpt_completed <= gpt_targets:
        raise ValueError('gpt_completed_outside_gpt_target')
    if not final_candidates <= gpt_completed:
        raise ValueError('final_candidate_outside_gpt_completed')
    final_rank_1 = lineage.get('final_rank_1_symbol')
    selected = lineage.get('selected_symbol')
    if final_rank_1 is not None and selected != final_rank_1:
        raise ValueError('selected_symbol_is_not_final_rank_one')


def _infer_canonical_failure_stage(exc: Exception) -> str:
    explicit = getattr(exc, 'failure_stage', None) or getattr(exc, 'stage', None)
    if explicit:
        return str(explicit)
    text = f'{exc.__class__.__name__} {exc}'.lower()
    for marker, stage in (
        ('quant', 'runtime_quant'),
        ('gpt', 'gpt_analysis'),
        ('ai_', 'gpt_analysis'),
        ('final', 'final_ranking'),
    ):
        if marker in text:
            return stage
    return 'canonical_analysis'


def _failure_details(exception: Exception | None) -> dict[str, str]:
    current = exception or RuntimeError('unknown_scheduler_failure')
    stage = getattr(current, 'failure_stage', None)
    cause = getattr(current, 'cause', None)
    if isinstance(cause, Exception):
        stage = stage or getattr(cause, 'failure_stage', None)
        current = cause
    failure_stage = str(stage or _infer_canonical_failure_stage(current))[:40]
    raw = str(current).strip() or current.__class__.__name__
    lowered = raw.lower()
    sensitive_markers = (
        'appkey',
        'appsecret',
        'access_token',
        'approval_key',
        'authorization header',
        'broker credential',
        'account number',
    )
    sanitized = (
        'sensitive broker error details redacted'
        if any(marker in lowered for marker in sensitive_markers)
        else sanitize_kis_text(raw)
    )
    return {
        'failure_stage': failure_stage,
        'exception_type': current.__class__.__name__[:80],
        'sanitized_error': sanitized[:240],
    }


def _runtime_analysis_override(
    candidate: dict[str, Any],
    *,
    profile: dict[str, Any],
) -> dict[str, Any]:
    settings = profile.get("effective_settings")
    settings = settings if isinstance(settings, dict) else profile.get("settings")
    settings = settings if isinstance(settings, dict) else {}
    entry = settings.get("entry")
    entry = entry if isinstance(entry, dict) else {}
    threshold = max(65.0, _number(entry.get("min_final_score")))
    is_a_top5_c_gpt = (
        str(candidate.get("quant_selection_mode") or "").strip().upper()
        == "A_TOP5_C_GPT"
    )
    score = (
        finite_score(candidate.get("final_buy_score"))
        if is_a_top5_c_gpt
        else _optional_number(candidate.get("final_buy_score"))
    )
    price = _optional_number(candidate.get("current_price"))
    gpt_score = finite_score if is_a_top5_c_gpt else _optional_number
    gpt_completed = (
        bool(candidate.get("gpt_used"))
        and str(candidate.get("gpt_analysis_status") or "").strip().lower()
        == "completed"
        and gpt_score(candidate.get("ai_buy_score")) is not None
        and gpt_score(candidate.get("ai_sell_score")) is not None
    )
    data_sufficient = (
        price is not None
        and price > 0
        and str(candidate.get("indicator_status") or "").strip().lower()
        in {"ok", "partial"}
    )
    score_gate_reason = None
    if is_a_top5_c_gpt:
        score_gate_reason = apply_a_top5_score_gate(candidate)
    action = (
        "buy"
        if score_gate_reason is None
        and gpt_completed
        and data_sufficient
        and score is not None
        and score >= threshold
        else "hold"
    )
    reason = (
        "profile_final_candidate"
        if action == "buy"
        else (
            score_gate_reason
            or (
                "below_profile_buy_threshold"
                if score is not None and score < threshold
                else "profile_final_candidate_below_entry_gate"
            )
        )
    )
    score_gate = evaluate_a_top5_score_gate(candidate) if is_a_top5_c_gpt else {}
    gating_notes = list(candidate.get("gating_notes") or [])
    if score_gate_reason:
        gating_notes.append(score_gate_reason)
    return {
        "provider": "kis",
        "market": "KR",
        "symbol": candidate.get("symbol"),
        "analyzed_symbol": candidate.get("symbol"),
        "returned_symbol": candidate.get("symbol"),
        "action": action,
        "reason": reason,
        "block_reason": reason if action == "hold" else None,
        "current_price": candidate.get("current_price"),
        "final_buy_score": candidate.get("final_buy_score"),
        "final_sell_score": candidate.get("final_sell_score"),
        "quant_buy_score": candidate.get("quant_buy_score"),
        "quant_c_score": _canonical_c_score(candidate),
        "quant_c_status": candidate.get("quant_c_status"),
        "quant_c_threshold": score_gate.get("quant_c_threshold"),
        "quant_c_gate_passed": score_gate.get("quant_c_gate_passed"),
        "quant_sell_score": candidate.get("quant_sell_score"),
        "ai_buy_score": candidate.get("ai_buy_score"),
        "gpt_buy_score": candidate.get("ai_buy_score"),
        "gpt_buy_score_threshold": score_gate.get("gpt_buy_score_threshold"),
        "gpt_buy_score_gate_passed": score_gate.get("gpt_buy_score_gate_passed"),
        "a_top5_score_gate_passed": score_gate.get("a_top5_score_gate_passed"),
        "a_top5_score_gate_reason": score_gate_reason,
        "score_gate": score_gate or None,
        "ai_sell_score": candidate.get("ai_sell_score"),
        "confidence": candidate.get("confidence"),
        "ai_reason": candidate.get("ai_reason") or candidate.get("gpt_reason"),
        "quant_reason": candidate.get("quant_reason"),
        "indicator_payload": candidate.get("indicator_payload") or {},
        "indicator_status": candidate.get("indicator_status"),
        "data_sufficient": data_sufficient,
        "gpt_used": bool(candidate.get("gpt_used")),
        "gpt_analysis_status": candidate.get("gpt_analysis_status") or "not_run",
        "gpt_reason": candidate.get("gpt_reason"),
        "risk_flags": candidate.get("risk_flags") or [],
        "gating_notes": list(dict.fromkeys(gating_notes)),
        "hard_blocked": not gpt_completed or not data_sufficient,
        "entry_ready": action == "buy",
    }

def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
