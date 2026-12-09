from __future__ import annotations

"""The only production scheduler for Custom Profile automation.

Historical scheduler services remain callable through their compatibility
routes, but are intentionally never started by the application.
"""

import hashlib
import json
import logging
import math
import threading
import time
import uuid
from app.services.automation_run_diagnostics import observe_gate
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import insert, literal, select, update
from sqlalchemy.exc import IntegrityError

from app.services.market_regime_trading_context import (
    begin_market_regime_run,
    end_market_regime_run,
    get_run_market_regime_context,
)
from app.services.market_regime_trading_policy import market_regime_diagnostics
from app.brokers.base import KisApiError
from app.brokers.kis_balance_coordination import balance_order_revision, balance_request_source
from app.services.position_exit_check_policy import REGULAR_MONITOR_POLICY, RETRY_CHECK_POLICY, SCHEDULED_SLOT_POLICY
from app.services.position_exit_checkpoint_service import ExitCheckContext, enqueue_exit_checks, slot_due_at
from app.services.user_exit_observer import UserExitObserver, observation_owners
from app.brokers.kis_auth_manager import KisAuthManager
from app.brokers.kis_broker import KisBroker
from app.brokers.kis_client import KisClient
from app.config import get_settings
from app.db.database import SessionLocal
from app.db.models import (
    OrderLog,
    PositionExitRetryJob,
    PositionLifecycle,
    StrategyLiveAutoExitAttempt,
    TradeRunLog,
)
from app.schemas.strategy_dry_run_auto_buy import ProfileAwareDryRunAutoBuyRequest
from app.services.automation_profile_watchlist_service import AutomationProfileWatchlistService
from app.services.account_snapshot_retry import (
    MAX_ATTEMPTS as ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
    RETRY_DELAY_SECONDS as ACCOUNT_SNAPSHOT_RETRY_DELAY_SECONDS,
    AccountSnapshotReadError,
    POSITION_EXIT_MAX_RETRIES,
    POSITION_EXIT_RETRY_DELAY_SECONDS,
    account_snapshot_failure_diagnostics,
    account_snapshot_retry_delay,
    account_snapshot_retry_timing,
    RETRY_DELAYS_SECONDS as ACCOUNT_SNAPSHOT_RETRY_DELAYS_SECONDS,
    account_snapshot_retry_coordinator,
    kis_exit_read_failure_diagnostics,
    retryable_kis_account_snapshot_error,
)
from app.services.kis_account_state_cache_service import KisAccountStateCacheService
from app.services.kis_automatic_order_reconciliation_service import AutomaticKisOrderSyncService as KisOrderSyncService
from app.services.kis_order_validation_service import KisOrderValidationService
from app.services.automation_execution_authority_service import (
    AutomationExecutionAuthorityService,
)
from app.services.profile_aware_dry_run_auto_buy_factory import (
    build_profile_aware_dry_run_auto_buy_service,
)
from app.services.kis_watchlist_update_service import (
    AUTOMATION_WATCHLIST_SOURCE_FILE,
    KisWatchlistUpdateService,
)

from app.services.market_session_service import MarketSessionService
from app.services.market_profile_service import MarketProfileService
from app.services.market_regime_service import MarketRegimeService
from app.services.kis_position_lifecycle_service import KisPositionLifecycleService
from app.services.kis_order_account_scope import kis_client_cache_scope
from app.services.profile_aware_guarded_live_auto_exit_service import (
    ProfileAwareGuardedLiveAutoExitService,
    build_scheduler_exit_cycle_key,
)
from app.services.scheduler_service import SchedulerService
from app.services.quant_ab_outcome_label_service import QuantABOutcomeLabelService
from app.services.user_auto_trading_scheduler_service import UserAutoTradingSchedulerService
from app.services.scheduler_task_supervisor import SchedulerTaskSupervisor, check_scheduler_watchlist_ready
from app.services.scheduler_slot_dispatcher import SchedulerSlotDispatcher
from app.services.user_watchlist_analysis_scheduler_service import (
    UserWatchlistAnalysisSchedulerService,
)


KST = ZoneInfo("Asia/Seoul")
POSITION_EXIT_POSITION_CACHE_SECONDS = 300
POSITION_EXIT_FRESH_READ_SECONDS = 5
CRITICAL_EXIT_ACTIONS = {"SELL_READY", "STOP_LOSS", "TAKE_PROFIT", "EXIT_SIGNAL"}
POSITION_EXIT_JOB_ACTIVE_STATUSES = {"pending", "running"}
ENTRY_SLOT_POSITION_GRACE_SECONDS = 120
ENTRY_SLOT_POSITION_RETRY_SECONDS = 20
ENTRY_SLOT_RECOVERY_MODE = "automation_entry_slot_recovery"
POSITION_EXIT_SUBMITTED_ATTEMPT_STATUSES = {
    "submitting", "submitted", "accepted", "pending", "pending_sync",
    "sync_required", "partially_filled", "partial", "filled",
}
POSITION_EXIT_SUBMITTED_ORDER_STATUSES = {
    "REQUESTED", "SUBMITTED", "ACCEPTED", "PENDING", "PENDING_SUBMIT",
    "PARTIALLY_FILLED", "UNKNOWN_STALE", "SYNC_FAILED", "FILLED",
}
logger = logging.getLogger(__name__)


def market_regime_scheduler_due(now: datetime) -> bool:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Market-regime scheduler requires an explicit timezone.")
    local = now.astimezone(KST)
    return (local.hour, local.minute) >= (8, 0)


CANONICAL_TRIGGER_SOURCE = 'automation_scheduler'
CANONICAL_JOB_ID = 'automation_scheduler.kis.profile_tick'
AUTOMATION_WATCHLIST_REFRESH_JOB_ID_PREFIX = (
    'automation_scheduler.kis.watchlist_refresh'
)
# Compatibility alias. Registered job ids are derived from the refresh slot.
AUTOMATION_WATCHLIST_REFRESH_JOB_ID = AUTOMATION_WATCHLIST_REFRESH_JOB_ID_PREFIX
AUTOMATION_WATCHLIST_REFRESH_LEAD = timedelta(minutes=10)
CANONICAL_STAGES = [
    'profile_slot_resolution',
    'execution_authority_and_emergency_gates',
    'positions_first',
    'exit_management',
    'sell_validation_and_submit_time_verification',
    'entry_analysis',
    'risk_decision',
    'persistence',
]


class AutomationSchedulerService(SchedulerService):
    """Runs exactly one profile-defined KST automation tick per due slot."""

    _is_production_scheduler_authority = True

    def __init__(
        self,
        *,
        retry_scheduler=None,
        retry_service_factory=None,
        retry_now_provider=None,
    ):
        super().__init__()
        self.retry_scheduler = retry_scheduler or account_snapshot_retry_coordinator.schedule
        self.retry_service_factory = retry_service_factory
        self.retry_now_provider = retry_now_provider or (lambda: datetime.now(KST))
        self._task_supervisor = SchedulerTaskSupervisor(now_provider=self.retry_now_provider)
        self._iteration_failed = False
        self._slot_dispatcher = SchedulerSlotDispatcher(
            lambda: SessionLocal(), self._task_supervisor, self.retry_now_provider,
        )
        self.profile_aware_dry_run_auto_buy_service = None
        self.profile_aware_guarded_live_auto_exit_service = None
        self._canonical_slot_lock = threading.Lock()
        self._entry_slot_recovery_lock = threading.Lock()
        self._monitoring_due_at: datetime | None = None
        self._position_exit_monitor_due_at: datetime | None = None
        self._position_exit_positions_lock = threading.Lock()
        self._position_exit_positions_cache: dict[str, tuple[datetime, list[dict[str, Any]]]] = {}
        self._position_exit_snapshot_revisions: dict[str, int] = {}
        self._position_exit_read_status: dict[str, tuple[datetime | None, bool]] = {}
        self._position_exit_scope_locks: dict[str, Any] = {}
        self._last_position_exit_monitor_run_at: datetime | None = None
        self._last_position_exit_monitor_result: str | None = None
        self._position_exit_monitor_active = False
        self._position_exit_monitor_state = "unknown"
        self._held_position_count: int | None = None
        self._position_state_known = False
        self._position_exit_monitor_reason: str | None = None
        self._position_monitor_duration_ms = 0.0
        self._position_snapshot_duration_ms = 0.0
        self._entry_position_snapshot_duration_ms = 0.0
        self._last_entry_position_diagnostics: dict[str, Any] = {}
        self._position_exit_retry_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="kis-position-exit-retry",
        )
        self._last_monitoring_run_at: datetime | None = None
        self._last_monitoring_result: str | None = None
        self._last_automatic_sync_at: datetime | None = None
        self._automatic_sync_due_at: datetime | None = None
        self._outcome_labeling_due_at: datetime | None = None
        self._outcome_labeling_lock = threading.Lock()
        self._outcome_labeling_inflight = False
        self._last_outcome_labeling_at: datetime | None = None
        self._last_outcome_labeling_result: str | None = None
        self.automation_watchlist_update_service = None
        self.market_regime_service = MarketRegimeService()
        self.user_auto_trading_scheduler_service = UserAutoTradingSchedulerService(
            automation_profiles=self.automation_profiles,
        )
        self.user_watchlist_analysis_scheduler_service = (
            UserWatchlistAnalysisSchedulerService()
        )
        self._automation_watchlist_refresh_lock = threading.Lock()
        self._automation_watchlist_refresh_slots: set[str] = set()
        self._automation_watchlist_refresh_inflight: set[str] = set()
        self._automation_watchlist_status: dict[str, Any] = {
            'last_watchlist_refresh_at': None,
            'last_watchlist_refresh_slot': None,
            'last_watchlist_refresh_analysis_slot': None,
            'last_watchlist_refresh_result': None,
            'last_watchlist_refresh_reason': None,
            'source_universe_file': AUTOMATION_WATCHLIST_SOURCE_FILE,
            'source_universe_count': 0,
            'source_kospi_count': 0,
            'source_kosdaq_count': 0,
            'configured_max_price_krw': None,
            'budget_max_price_krw': None,
            'effective_max_price_krw': None,
            'price_lookup_success_count': 0,
            'price_lookup_failure_count': 0,
            'eligible_kospi_count': 0,
            'eligible_kosdaq_count': 0,
            'selected_kospi_count': 0,
            'selected_kosdaq_count': 0,
            'final_watchlist_count': 0,
            'max_price_in_final_watchlist': None,
            'over_budget_price_count': 0,
            'watchlist_file': 'config/watchlist_kr.yaml',
            'backup_file': None,
        }

    def production_trading_jobs(self) -> list[dict[str, object]]:
        return [
            {
                'job_id': CANONICAL_JOB_ID,
                'authority': self.__class__.__name__,
                'provider': 'kis',
                'market': 'KR',
                'recurring': True,
                'automatic': True,
                'stages': list(CANONICAL_STAGES),
            }
        ]

    def user_auto_trading_jobs(
        self,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, object]]:
        db = SessionLocal()
        try:
            return self.user_auto_trading_scheduler_service.dispatcher_jobs(
                db,
                now=now,
            )
        finally:
            db.close()

    def maintenance_jobs(
        self,
        *,
        now: datetime | None = None,
    ) -> list[dict[str, object]]:
        now_kst = self._as_kst(now)
        schedule = self._selected_profile_schedule(now_kst)
        if not self._is_kis_kr_schedule(schedule):
            return []
        return [
            {
                'job_id': self._automation_watchlist_job_id(context['refresh_slot']),
                'authority': self.__class__.__name__,
                'scheduler_authority': self.__class__.__name__,
                'provider': 'kis',
                'market': 'KR',
                'slot': context['refresh_slot'],
                'analysis_slot': context['analysis_slot'],
                'scheduled_refresh_at': context['refresh_at'].isoformat(),
                'timezone': 'Asia/Seoul',
                'recurring': True,
                'automatic': True,
                'trading': False,
                'order_submission': False,
            }
            for context in self._derived_watchlist_refresh_slots(
                schedule,
                now_kst,

            )
        ]

    def runtime_status(self, *, now: datetime | None = None) -> dict[str, object]:
        status = super().runtime_status()
        status.update(self.scheduler_health(now=now))
        try:
            status.update(self._slot_dispatcher.summary())
        except Exception as exc:
            status.update(scheduler_health_status='degraded' if self.is_running() else 'stopped',
                          scheduler_last_error=f'slot_status:{type(exc).__name__}')
        user_jobs = self._runtime_read('user_jobs', lambda: self.user_auto_trading_jobs(now=now), [], status)
        watchlist_analysis_jobs = (
            self._runtime_read('watchlist_jobs', lambda: self.user_watchlist_analysis_scheduler_service.dispatcher_jobs(now=now), [], status)
        )
        status.update({
            'account_snapshot_retry': {
                'max_attempts': ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                'retry_delay_seconds': ACCOUNT_SNAPSHOT_RETRY_DELAY_SECONDS,
                'retry_delays_seconds': list(ACCOUNT_SNAPSHOT_RETRY_DELAYS_SECONDS),
                'pending_count': account_snapshot_retry_coordinator.pending_count(),
                'admin_pending_count': account_snapshot_retry_coordinator.pending_count('admin'),
                'user_pending_count': account_snapshot_retry_coordinator.pending_count('user'),
            },
            'user_auto_trading_jobs': user_jobs,
            'user_auto_trading_job_count': len(user_jobs),
            'user_watchlist_analysis_jobs': watchlist_analysis_jobs,
            'user_watchlist_analysis_job_count': len(watchlist_analysis_jobs),
        })
        now_kst = self._as_kst(now)
        status['position_exit_retry'] = self._runtime_read('exit_retries',
            lambda: self._position_exit_retry_runtime_status(now=now_kst), {}, status)
        maintenance = self._runtime_read('maintenance_jobs', lambda: self.maintenance_jobs(now=now_kst), [], status)
        status.update(self._automation_watchlist_status)
        status.update(
            {
                'maintenance_jobs': maintenance,
                'maintenance_job_count': len(maintenance),
                'next_watchlist_refresh_at': self._runtime_read('next_refresh', lambda: self._next_watchlist_refresh_at(now_kst), None, status),
                'last_monitoring_run_at': self._last_monitoring_run_at.isoformat() if self._last_monitoring_run_at else None,
                'last_monitoring_result': self._last_monitoring_result,
                'monitoring_due_at': self._monitoring_due_at.isoformat() if self._monitoring_due_at else None,
                'position_exit_monitor_interval_minutes': 30,
                'position_exit_monitor_poll_seconds': 20,
                'position_exit_interval_minutes': 30,
                'poll_interval_seconds': 20,
                'position_exit_monitor_active': self._position_exit_monitor_active,
                'position_exit_monitor_state': self._position_exit_monitor_state,
                'position_monitor_duration_ms': self._position_monitor_duration_ms,
                'position_snapshot_duration_ms': self._position_snapshot_duration_ms,
                'last_entry_position_diagnostics': dict(self._last_entry_position_diagnostics),
                'held_position_count': self._held_position_count,
                'position_state_known': self._position_state_known,
                'position_exit_monitor_reason': self._position_exit_monitor_reason,
                'position_exit_monitor_due_at': self._position_exit_monitor_due_at.isoformat() if self._position_exit_monitor_due_at else None,
                'last_position_exit_monitor_run_at': self._last_position_exit_monitor_run_at.isoformat() if self._last_position_exit_monitor_run_at else None,
                'last_position_exit_monitor_result': self._last_position_exit_monitor_result,
                'last_automatic_sync_at': self._last_automatic_sync_at.isoformat() if self._last_automatic_sync_at else None,
                'automatic_sync_due_at': self._automatic_sync_due_at.isoformat() if self._automatic_sync_due_at else None,
                'automatic_order_sync_enabled': True,
                'quant_ab_auto_labeling_enabled': bool(getattr(get_settings(), 'quant_ab_auto_labeling_enabled', False)),
                'last_quant_ab_labeling_at': self._last_outcome_labeling_at.isoformat() if self._last_outcome_labeling_at else None,
                'last_quant_ab_labeling_result': self._last_outcome_labeling_result,
                'quant_ab_labeling_due_at': self._outcome_labeling_due_at.isoformat() if self._outcome_labeling_due_at else None,
            }
        )
        return status

    def _runtime_read(self, stage, callback, default, status):
        try:
            return callback()
        except Exception as exc:
            status['scheduler_last_error'] = f'{stage}:{type(exc).__name__}'
            if status.get('scheduler_health_status') == 'healthy':
                status['scheduler_health_status'] = 'degraded'
                status['scheduler_health_reason'] = 'runtime_status_read_failed'
            return default

    def _profile_buy_scheduler_service(self, db, *, kis_client=None):
        if self.automation_profile_buy_scheduler_service is not None:
            return self.automation_profile_buy_scheduler_service
        from app.services.automation_profile_buy_scheduler_service import AutomationProfileBuySchedulerService
        settings = get_settings()
        client = kis_client or KisClient(settings, KisAuthManager(settings, db))
        return AutomationProfileBuySchedulerService(
            client=client, broker=KisBroker(client), validation_service=KisOrderValidationService(client),
            order_sync_service=KisOrderSyncService(client), runtime_settings=self.runtime_settings,
            strategy_profiles=self.automation_profiles,
        )

    def _position_exit_retry_runtime_status(
        self,
        *,
        now: datetime,
    ) -> dict[str, Any]:
        now_utc = self._as_kst(now).astimezone(UTC)
        db = SessionLocal()
        try:
            client = KisClient(get_settings())
            scope = kis_client_cache_scope(client)
            with self._position_exit_positions_lock:
                last_read, unavailable = self._position_exit_read_status.get(scope, (None, False))
            schedule = self.automation_profiles.selected_profile_schedule(db, now=now)
            profile = (schedule or {}).get("profile") or {}
            scoped = db.query(PositionExitRetryJob).filter_by(
                owner_user_id=_safe_int(profile.get("owner_user_id")), profile_id=_safe_int(profile.get("id")),
                profile_key=str((schedule or {}).get("profile_key") or profile.get("profile_key") or ""),
                provider="kis", market="KR",
            )
            scoped_job = scoped.order_by(PositionExitRetryJob.updated_at.desc(), PositionExitRetryJob.id.desc()).first()
            active_job = scoped.filter(PositionExitRetryJob.status.in_(POSITION_EXIT_JOB_ACTIVE_STATUSES)).first()
            if not MarketSessionService().is_market_open("KR", now):
                monitor_status = "outside_regular_hours"
            elif active_job is not None:
                monitor_status = "retrying"
            elif scoped_job is not None and scoped_job.status == "exhausted":
                monitor_status = ("recovered" if last_read and
                                  last_read > self._retry_datetime_to_kst(scoped_job.updated_at) and not unavailable
                                  else "retry_exhausted")
            elif unavailable or not last_read:
                monitor_status = "positions_unavailable"
            elif scoped_job is not None and scoped_job.status in {"resolved_hold", "resolved_submitted"}:
                monitor_status = "recovered"
            else:
                monitor_status = "healthy"
            active = (
                db.query(PositionExitRetryJob)
                .filter(PositionExitRetryJob.status.in_(sorted(POSITION_EXIT_JOB_ACTIVE_STATUSES)))
                .order_by(PositionExitRetryJob.next_retry_at.asc(), PositionExitRetryJob.id.asc())
                .limit(10)
                .all()
            )
            latest = (
                db.query(PositionExitRetryJob)
                .order_by(PositionExitRetryJob.updated_at.desc(), PositionExitRetryJob.id.desc())
                .limit(1)
                .first()
            )
            def public_job(job: PositionExitRetryJob) -> dict[str, Any]:
                try:
                    diagnostics = json.loads(job.diagnostics_json or "{}")
                except (TypeError, ValueError):
                    diagnostics = {}
                return {
                    "id": job.id,
                    "status": job.status,
                    "exit_cycle_key": job.exit_cycle_key,
                    "owner_user_id": job.owner_user_id,
                    "profile_id": job.profile_id,
                    "profile_key": job.profile_key,
                    "symbol": job.symbol,
                    "retry_count": job.retry_count,
                    "retry_index": min(
                        int(job.retry_count or 0) + 1,
                        int(job.max_retries or POSITION_EXIT_MAX_RETRIES),
                    ),
                    "max_retries": job.max_retries,
                    "retry_scheduled_for": self._retry_datetime_to_kst(job.next_retry_at).isoformat(),
                    "last_block_reason": job.last_block_reason,
                    "read_operation": diagnostics.get("read_operation"),
                    "http_status": diagnostics.get("http_status"),
                    "tr_id": diagnostics.get("tr_id"),
                    "path": diagnostics.get("path"),
                    "msg_cd": diagnostics.get("msg_cd"),
                    "retry_succeeded": diagnostics.get("retry_succeeded"),
                }
            return {
                "position_monitoring_status": monitor_status,
                "last_successful_account_read_at": last_read.isoformat() if last_read else None,
                "last_verified_account_snapshot_age_seconds": (
                    max(0, (now_utc - last_read).total_seconds()) if last_read else None
                ),
                "retry_delay_seconds": POSITION_EXIT_RETRY_DELAY_SECONDS,
                "max_retries": POSITION_EXIT_MAX_RETRIES,
                "attempt_semantics": "original_plus_max_retries",
                "pending_count": sum(1 for job in active if job.status == "pending"),
                "running_count": sum(1 for job in active if job.status == "running"),
                "due_count": sum(
                    1
                    for job in active
                    if job.status == "pending"
                    and self._retry_datetime_to_kst(job.next_retry_at).astimezone(UTC) <= now_utc
                ),
                "jobs": [public_job(job) for job in active],
                "last_job": public_job(latest) if latest is not None else None,
            }
        finally:
            db.close()

    def _safe_call(self, callback, *args):
        result = super()._safe_call(callback, *args)
        if callback.__name__ == '_run_automation_tick':
            self._last_profile_run_at = datetime.now(UTC)
            if isinstance(result, dict):
                self._last_profile_run_result = str(
                    result.get('result')
                    or result.get('action')
                    or result.get('status')
                    or result.get('reason')
                    or 'completed'
                )
            else:
                self._last_profile_run_result = 'error' if result is None else 'completed'
        return result

    def _run_loop(self) -> None:
        # Only dispatch here. Every slow lane is bounded and single-flight.
        while not self._stop_event.is_set():
            try:
                now_kst = self._as_kst(self.retry_now_provider())
                self._last_heartbeat_at = now_kst.astimezone(UTC)
                self._dispatch_scheduler_iteration(now_kst)
                self._iteration_failed = False
            except Exception as exc:
                self._iteration_failed = True
                self._last_scheduler_error = f"dispatch:{type(exc).__name__}"
                logger.exception("scheduler_iteration_failed stage=dispatch error_type=%s", type(exc).__name__)
            self._stop_event.wait(20)

    def _dispatch_scheduler_iteration(self, now_kst):
        self._task_supervisor.snapshot(now_kst)
        self._task_supervisor.launch('admin-planner', lambda: self._plan_admin_slots(now_kst),
                                     timeout=30, critical=True)
        self._task_supervisor.launch('user-planner', lambda: self._plan_user_slots(now_kst),
                                     timeout=30, critical=True)
        self._task_supervisor.launch('maintenance-planner', lambda: self._plan_maintenance(now_kst),
                                     timeout=30)

    def _plan_admin_slots(self, now):
        self._slot_dispatcher.expire_overdue(now)
        schedule = self._selected_profile_schedule(now)
        if self._is_kis_kr_schedule(schedule):
            slots = [context['analysis_at'] for context in self._derived_watchlist_analysis_slots(schedule, now)]
            self._slot_dispatcher.reconcile(account='admin', provider='kis',
                profile_id=(schedule.get('profile') or {}).get('id'), slots=slots, now=now,
                callback=self._run_scheduled_admin_slot)
        self._next_profile_run_at = self._next_automation_run_at(now)
        self._last_tick_at = self._as_kst(self.retry_now_provider()).astimezone(UTC)

    def _run_scheduled_admin_slot(self, slot, started):
        try:
            result = self._run_automation_tick(slot, started)
            self._last_profile_run_result = str(
                result.get('result') or result.get('status') or 'completed'
            ) if isinstance(result, dict) else str(getattr(result, 'status', 'skipped'))
            return result
        except Exception:
            self._last_profile_run_result = 'failed'
            raise
        finally:
            self._last_profile_run_at = self._as_kst(self.retry_now_provider()).astimezone(UTC)

    def _plan_user_slots(self, now):
        # Discovery owns its DB session. Workers receive ids, never ORM objects.
        plans = []
        db = SessionLocal()
        try:
            for provider, market, timezone in (
                ('kis', 'KR', KST), ('alpaca', 'US', ZoneInfo('America/New_York')),
            ):
                # Keep due_slots in discovery so its errors are visible and isolated.
                self.user_auto_trading_scheduler_service.due_slots(db, provider=provider, now=now)
                for user, _settings, schedule in self.user_auto_trading_scheduler_service._eligible_user_profiles(
                    db, provider=provider, market=market, now=now,
                ):
                    slots = []
                    for slot in sorted(self.user_auto_trading_scheduler_service._profile_analysis_times(schedule)):
                        hour, minute = map(int, slot.split(':'))
                        slots.append(now.astimezone(timezone).replace(hour=hour, minute=minute, second=0, microsecond=0))
                    plans.append((int(user.id), provider, (schedule.get('profile') or {}).get('id'), slots))
        finally:
            db.close()
        for user_id, provider, profile_id, slots in plans:
            self._slot_dispatcher.reconcile(account=f'user-{user_id}', provider=provider,
                profile_id=profile_id, slots=slots, now=now,
                callback=lambda slot, started, user_id=user_id, provider=provider:
                    self._run_user_account_slot(user_id, provider, slot, started))
        self._last_tick_at = self._as_kst(self.retry_now_provider()).astimezone(UTC)

    def _run_user_account_slot(self, user_id, provider, slot, now):
        # Candidate/analysis services hold mutable per-run diagnostics, so each
        # account gets an independent service and an independent DB session.
        with SessionLocal() as db, balance_request_source("user_scheduler"):
            service = UserAutoTradingSchedulerService(automation_profiles=self.automation_profiles)
            return service.run_provider_once(db, provider=provider, scheduler_slot=slot,
                                             now=now, owner_user_id=user_id)

    def _plan_maintenance(self, now):
        self._task_supervisor.launch('order-sync', lambda: self._run_automatic_order_sync_once(now), timeout=60)
        schedule = self._selected_profile_schedule(now)
        # Dispatch synchronously inside its single-flight lane: do not enqueue
        # retry Futures every poll while the previous retry is still blocked.
        self._task_supervisor.launch('exit-retries',
            lambda: self._dispatch_due_position_exit_retries(now, asynchronous=False), timeout=120)
        self._task_supervisor.launch('position-monitor', lambda: self._run_position_exit_monitor_once(now), timeout=120)
        if 8 <= now.hour < 9 and now.weekday() < 5:
            from app.services.kis_gpt_shadow_service import shadow_worker
            if (worker := shadow_worker()) is not None:
                worker.prefetch_premarket(now, SessionLocal)
        day_key = now.date().isoformat()
        regime_key = f'{day_key}:KR:market_regime:08:00'
        if market_regime_scheduler_due(now) and regime_key not in self._slot_runs:
            def regime():
                self._run_market_regime_scheduled_once(now)
                self._slot_runs.add(regime_key)
            self._task_supervisor.launch('market-regime', regime, timeout=120)
        if self._monitoring_due_at is None or now >= self._monitoring_due_at:
            self._monitoring_due_at = now + timedelta(seconds=self._monitoring_interval_seconds(schedule))
            self._task_supervisor.launch('monitoring', lambda: self._run_automation_monitoring_tick(now), timeout=30)
        for context in self._derived_watchlist_refresh_slots(schedule, now, include_next_day=True):
            if context['refresh_at'] <= now < context['analysis_at']:
                slot = context['analysis_slot']
                self._task_supervisor.launch('watchlist-refresh',
                    lambda slot=slot: self._run_automation_watchlist_refresh_scheduled_once(slot, now), timeout=600)
        if self._outcome_labeling_due_at is None or now >= self._outcome_labeling_due_at:
            self._outcome_labeling_due_at = now + timedelta(minutes=1)
            self._task_supervisor.launch('outcome-labeling', lambda: self.run_quant_ab_labeling_once(now=now), timeout=60)
        for slot in self.user_watchlist_analysis_scheduler_service.due_slots(now=now):
            key = f'{day_key}:KR:user_watchlist_analysis:{slot}'
            if key not in self._slot_runs:
                if self._task_supervisor.launch('user-watchlist',
                    lambda slot=slot: self._run_user_watchlist_analysis_dispatcher(slot, now), timeout=600):
                    self._slot_runs.add(key)
        if owners := observation_owners(get_settings()):
            self._task_supervisor.launch('user-exit-observer',
                lambda: UserExitObserver(SessionLocal, self.automation_profiles).run_once(now, owners), timeout=30)

    def scheduler_health(self, *, now=None):
        current = self._as_kst(now)
        tasks = self._task_supervisor.snapshot(current)
        heartbeat_age = None if self._last_heartbeat_at is None else max(
            0, (current - self._last_heartbeat_at).total_seconds())
        tick_age = None if self._last_tick_at is None else max(0, (current - self._last_tick_at).total_seconds())
        expired = [task for task in tasks if task['expired']]
        if not self.is_running():
            health, reason = 'stopped', 'thread_stopped'
        elif heartbeat_age is None or heartbeat_age >= 90 or (tick_age is None and heartbeat_age >= 30):
            health, reason = 'stalled', 'heartbeat_or_first_tick_overdue'
        elif any(task['critical'] for task in expired) or (tick_age is not None and tick_age >= 90):
            health, reason = 'stalled', 'critical_task_or_tick_overdue'
        elif expired or self._task_supervisor.errors or self._iteration_failed:
            health, reason = 'degraded', 'task_or_dispatch_failure'
        elif self._last_tick_at is None:
            health, reason = 'degraded', 'awaiting_first_completed_tick'
        else:
            health, reason = 'healthy', None
        stage = max(tasks, key=lambda task: task['duration_ms']) if tasks else None
        return {'scheduler_health_status': health,
                'scheduler_health_reason': reason,
                'scheduler_heartbeat_age_seconds': heartbeat_age,
                'scheduler_tick_age_seconds': tick_age,
                'scheduler_last_error': self._last_scheduler_error or self._task_supervisor.last_error,
                'scheduler_current_stage': stage['lane'] if stage else 'idle',
                'scheduler_stage_started_at': stage['started_at'] if stage else None,
                'scheduler_stage_duration_ms': stage['duration_ms'] if stage else 0,
                'scheduler_tasks': tasks}

    def start(self):
        self._task_supervisor.resume()
        return super().start()

    def stop(self):
        self._stop_event.set()
        self._task_supervisor.cancel_all()
        super().stop()

    def _run_market_regime_scheduled_once(self, now_kst: datetime | None = None):
        db = SessionLocal()
        try:
            return self.market_regime_service.calculate_and_persist(
                db,
                now=now_kst or datetime.now(KST),
            )
        finally:
            db.close()

    def run_user_auto_once(
        self,
        *,
        provider: str,
        slot: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        db = SessionLocal()
        try:
            return self.user_auto_trading_scheduler_service.run_provider_once(
                db,
                provider=provider,
                scheduler_slot=slot,
                now=now,
            )
        finally:
            db.close()

    def _run_user_auto_dispatcher(
        self,
        provider: str,
        slot: str,
        now: datetime,
    ) -> dict[str, Any]:
        return self.run_user_auto_once(provider=provider, slot=slot, now=now)

    def run_user_watchlist_analysis_once(
        self,
        *,
        slot: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        db = SessionLocal()
        try:
            return self.user_watchlist_analysis_scheduler_service.run_once(
                db,
                scheduler_slot=slot,
                now=now,
            )
        finally:
            db.close()

    def _run_user_watchlist_analysis_dispatcher(
        self,
        slot: str,
        now: datetime,
    ) -> dict[str, Any]:
        return self.run_user_watchlist_analysis_once(slot=slot, now=now)

    def _schedule_quant_ab_labeling(self, now_kst: datetime) -> dict[str, Any]:
        """Start a bounded analytics job without blocking the trading loop."""
        if not bool(getattr(get_settings(), 'quant_ab_auto_labeling_enabled', False)):
            self._last_outcome_labeling_result = 'disabled_by_default'
            return {
                'status': 'disabled',
                'reason': 'quant_ab_auto_labeling_disabled',
                'broker_submit_called': False,
                'real_order_submitted': False,
            }
        with self._outcome_labeling_lock:
            if self._outcome_labeling_inflight:
                return {'status': 'skipped', 'reason': 'quant_ab_labeling_inflight'}
            self._outcome_labeling_inflight = True
        thread = threading.Thread(
            target=self._run_quant_ab_labeling_background,
            args=(now_kst,),
            daemon=True,
            name='quant-ab-outcome-labeler',
        )
        thread.start()
        return {'status': 'started', 'reason': 'quant_ab_labeling_background_started'}

    def _run_quant_ab_labeling_background(self, now_kst: datetime) -> None:
        try:
            self.run_quant_ab_labeling_once(now=now_kst)
        finally:
            with self._outcome_labeling_lock:
                self._outcome_labeling_inflight = False

    def run_quant_ab_labeling_once(
        self,
        *,
        now: datetime | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Run read-only outcome labeling; errors are fail-soft."""
        if not bool(getattr(get_settings(), 'quant_ab_auto_labeling_enabled', False)):
            self._last_outcome_labeling_result = 'disabled_by_default'
            return {
                'status': 'disabled',
                'reason': 'quant_ab_auto_labeling_disabled',
                'safety': {
                    'analytics_only': True,
                    'broker_submit_called': False,
                    'real_order_submitted': False,
                },
            }
        db = SessionLocal()
        try:
            settings = get_settings()
            client = KisClient(settings, KisAuthManager(settings, db))
            result = QuantABOutcomeLabelService(client=client).label_mature_observations(
                db,
                now=now,
                limit=limit,
            )
            self._last_outcome_labeling_at = datetime.now(UTC)
            self._last_outcome_labeling_result = str(result.get('status') or 'ok')
            return result
        except Exception as exc:
            self._last_outcome_labeling_at = datetime.now(UTC)
            self._last_outcome_labeling_result = 'fail_soft_error'
            return {
                'status': 'error',
                'reason': f'quant_ab_labeling_failed:{exc.__class__.__name__}',
                'safety': {
                    'analytics_only': True,
                    'broker_submit_called': False,
                    'real_order_submitted': False,
                },
            }
        finally:
            db.close()

    def _run_automatic_order_sync_once(self, now_kst: datetime | None = None) -> dict[str, Any]:
        db = SessionLocal()
        try:
            from app.services.kis_automatic_order_reconciliation_service import KisAutomaticOrderReconciliationService
            result = KisAutomaticOrderReconciliationService().reconcile_all(db, trigger='startup_or_periodic')
            self._last_automatic_sync_at = datetime.now(UTC)
            return result
        except Exception as exc:
            self._last_automatic_sync_at = datetime.now(UTC)
            return {
                'status': 'error',
                'reason': f'automatic_order_sync_failed:{exc.__class__.__name__}',
                'synced_count': 0,
            }
        finally:
            db.close()


    def _run_automation_monitoring_tick(
        self,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Publish a monitoring heartbeat without any broker side effect."""
        db = SessionLocal()
        now_kst = self._as_kst(now)
        self._last_monitoring_run_at = datetime.now(UTC)
        try:
            authority = AutomationExecutionAuthorityService(
                self.runtime_settings
            ).snapshot(db)
            runtime = self.runtime_settings.get_settings_read_only(db)
            schedule = self.automation_profiles.selected_profile_schedule(
                db,
                now=now_kst,
            )
            session = MarketSessionService().get_session_status('KR')
            if not schedule or schedule.get('status') != 'active':
                status = 'skipped'
                reason = 'active_profile_unavailable'
            elif not authority.get('scheduler_allowed'):
                status = 'blocked'
                reason = 'automation_mode_off'
            elif not runtime.get('automation_profile_scheduler_enabled'):
                status = 'blocked'
                reason = 'automation_disabled'
            elif not session.get('is_market_open'):
                status = 'skipped'
                reason = 'market_session_closed'
            else:
                status = 'evaluated'
                reason = 'monitoring_heartbeat_only'
            self._last_monitoring_result = status
            return {
                'scheduler': self.__class__.__name__,
                'trigger_source': CANONICAL_TRIGGER_SOURCE,
                'status': status,
                'reason': reason,
                'market_session': session,
                'buy_execution_allowed': False,
                'broker_submit_called': False,
                'manual_submit_called': False,
                'real_order_submitted': False,
            }
        finally:
            db.close()

    def _monitoring_interval_seconds(self, schedule: dict[str, Any] | None) -> int:
        settings = ((schedule or {}).get('profile') or {}).get('effective_settings') or {}
        monitoring = settings.get('monitoring') if isinstance(settings, dict) else {}
        try:
            return max(30, int((monitoring or {}).get('interval_seconds') or 60))
        except (TypeError, ValueError):
            return 60

    def _profile_slots(self, now_kst: datetime) -> list[tuple[str, int, int]]:
        schedule = self._selected_profile_schedule(now_kst)
        if not self._is_kis_kr_schedule(schedule):
            return []
        db = SessionLocal()
        try:
            authority = AutomationExecutionAuthorityService(
                self.runtime_settings
            ).snapshot(db)
            runtime = self.runtime_settings.get_settings_read_only(db)
            if (
                schedule.get('status') != 'active'
                or not authority.get('scheduler_allowed')
                or not runtime.get('automation_profile_scheduler_enabled')
            ):
                return []
        finally:
            db.close()
        return [
            (
                context['analysis_slot'],
                context['analysis_at'].hour,
                context['analysis_at'].minute,
            )
            for context in self._derived_watchlist_analysis_slots(
                schedule,
                now_kst,
            )
        ]

    @staticmethod
    def _as_kst(value: datetime | None) -> datetime:
        if value is None:
            return datetime.now(KST)
        if value.tzinfo is None:
            return value.replace(tzinfo=KST)
        return value.astimezone(KST)

    @staticmethod
    def _retry_datetime_to_kst(value: datetime | None) -> datetime:
        """Interpret naive retry-job timestamps as UTC, as SQLite returns them."""
        if value is None:
            return datetime.now(KST)
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(KST)

    def _selected_profile_schedule(
        self,
        now_kst: datetime,
    ) -> dict[str, Any] | None:
        db = SessionLocal()
        try:
            return self.automation_profiles.selected_profile_schedule(
                db,
                now=now_kst,
            )
        finally:
            db.close()

    @staticmethod
    def _is_kis_kr_schedule(schedule: dict[str, Any] | None) -> bool:
        if not isinstance(schedule, dict):
            return False
        profile = schedule.get('profile')
        if not isinstance(profile, dict):
            return False
        return (
            str(profile.get('provider') or '').lower() == 'kis'
            and str(profile.get('market') or '').upper() == 'KR'
        )

    @staticmethod
    def _automation_watchlist_job_id(refresh_slot: str) -> str:
        return f'{AUTOMATION_WATCHLIST_REFRESH_JOB_ID_PREFIX}.{refresh_slot}'

    def _derived_watchlist_refresh_slots(
        self,
        schedule: dict[str, Any] | None,
        now_kst: datetime,
        *,
        include_next_day: bool = False,
    ) -> list[dict[str, Any]]:
        if not self._is_kis_kr_schedule(schedule):
            return []
        contexts: list[dict[str, Any]] = []
        day_offsets = range(2) if include_next_day else range(1)
        for value in schedule.get('analysis_times') or []:
            slot = self._profile_scheduler_slot(str(value))
            if slot is None:
                continue
            try:
                hour, minute = (int(part) for part in slot.split(':', 1))
            except (TypeError, ValueError):
                continue
            for day_offset in day_offsets:
                try:
                    analysis_at = now_kst.replace(
                        hour=hour,
                        minute=minute,
                        second=0,
                        microsecond=0,
                    ) + timedelta(days=day_offset)
                except (TypeError, ValueError):
                    continue
                refresh_at = analysis_at - AUTOMATION_WATCHLIST_REFRESH_LEAD
                contexts.append(
                    {
                        'analysis_slot': slot,
                        'refresh_slot': refresh_at.strftime('%H:%M'),
                        'analysis_at': analysis_at,
                        'refresh_at': refresh_at,
                        'idempotency_key': (
                            f'{analysis_at.date().isoformat()}:{slot}'
                        ),
                    }
                )
        return contexts

    def _derived_watchlist_analysis_slots(
        self,
        schedule: dict[str, Any] | None,
        now_kst: datetime,
    ) -> list[dict[str, Any]]:
        return self._derived_watchlist_refresh_slots(schedule, now_kst)

    def _next_watchlist_refresh_at(self, now_kst: datetime) -> str | None:
        schedule = self._selected_profile_schedule(now_kst)
        if not self._is_kis_kr_schedule(schedule):
            return None
        next_run = schedule.get('next_run_at')
        if not isinstance(next_run, datetime):
            return None
        next_run = self._as_kst(next_run)
        candidate = next_run - AUTOMATION_WATCHLIST_REFRESH_LEAD
        if candidate <= now_kst:
            # At the refresh minute itself the profile service quite correctly
            # still reports that analysis as the next run. Probe after that
            # analysis to move to the following canonical slot.
            next_schedule = self._selected_profile_schedule(
                now_kst + AUTOMATION_WATCHLIST_REFRESH_LEAD,
            )
            next_run = (
                next_schedule.get('next_run_at')
                if self._is_kis_kr_schedule(next_schedule)
                else None
            )
            if not isinstance(next_run, datetime):
                return None
            candidate = self._as_kst(next_run) - AUTOMATION_WATCHLIST_REFRESH_LEAD
        return candidate.isoformat() if candidate > now_kst else None

    def _next_automation_run_at(self, now_kst: datetime) -> datetime | None:
        slots = self._profile_slots(now_kst)
        for _, hour, minute in slots:
            candidate = now_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate > now_kst:
                return candidate
        if not slots:
            return None
        _, hour, minute = slots[0]
        return (
            now_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
            + timedelta(days=1)
        )

    def run_once(self, *, slot: str | None = None, now: datetime | None = None) -> dict[str, Any]:
        current = now.astimezone(KST) if now and now.tzinfo else (now or datetime.now(KST))
        resolved_slot = self._profile_scheduler_slot(slot or f"{current.hour:02d}:{current.minute:02d}")
        if resolved_slot is None:
            return {"status": "blocked", "reason": "invalid_profile_slot"}
        return self._safe_call(self._run_automation_tick, resolved_slot, current)

    def _run_automation_tick(self, slot_name, now=None, slot_claimed=False, **kwargs):
        from app.services.automation_run_diagnostics import capture_run, new_trace, finish_trace, record_gate, set_gate_scope
        trace = new_trace(owner_user_id=None, scheduler_slot=self._profile_scheduler_slot(slot_name),
                          now_provider=self.retry_now_provider)
        with capture_run(trace):
            original = self._run_automation_tick_observed(slot_name, now, slot_claimed, **kwargs)
            # The implementation closes its session before returning. Only
            # plain values (including the canonical skip audit id) cross it.
            result = original
            existing_run_id = result.get('scheduler_skip_run_id')
            if str(result.get('result') or result.get('status')).lower() in {'blocked', 'failed', 'hold', 'skipped'}:
                result.setdefault('submission_eligible', False)
                result.setdefault('real_order_submitted', False)
                result.setdefault('broker_submit_called', False)
                result.setdefault('validation_called', False)
            if not any(row['gate_name'] == 'SCHEDULER' for row in trace['gates']):
                with SessionLocal() as db:
                    schedule = self.automation_profiles.selected_profile_schedule(db, now=now or self.retry_now_provider())
                    set_gate_scope(((schedule or {}).get('profile') or {}).get('id'))
                record_gate('SCHEDULER', actual={'slot': trace['scheduler_slot'], 'result': result.get('result')},
                            required='active configured current slot', reason=result.get('reason') or 'slot_not_due')
            finish_trace(trace, result)
        result['run_diagnostics'] = trace
        if result.get('entry_blocked_by_position_management') and result.get('held_position_count'):
            result['shadow_analysis_status'] = 'position_management_only'
        # Dedicated audit also covers early HOLD/BLOCK paths with no analysis run.
        with SessionLocal() as db:
            if existing_run_id is not None:
                row = db.get(TradeRunLog, existing_run_id)
                payload = json.loads(row.response_payload or '{}')
                payload['run_diagnostics'] = trace
                serialized = json.dumps(payload, ensure_ascii=False, default=str)
                row.response_payload = serialized
            else:
                db.add(TradeRunLog(run_key='gate-audit:' + uuid.uuid4().hex,
                    trigger_source='automation_gate_audit', symbol='WATCHLIST', mode='automation_gate_audit',
                    stage='done', result=str(result.get('result') or result.get('status') or 'unknown'),
                    reason=str(result.get('reason') or ''),
                    request_payload=json.dumps({'scheduler_slot': trace['scheduler_slot']}),
                    response_payload=json.dumps({'run_diagnostics': trace}, ensure_ascii=False, default=str)))
            db.commit()
        return result

    def _run_automation_tick_observed(
        self, slot_name: str, now: datetime | None = None,
        slot_claimed: bool = False, **kwargs,
    ) -> dict[str, Any]:
        entry_started_at = self._as_kst(self.retry_now_provider())
        nominal = self._as_kst(now or entry_started_at).replace(second=0, microsecond=0)
        scheduled_slot = self._profile_scheduler_slot(slot_name)
        if scheduled_slot:
            hour, minute = map(int, scheduled_slot.split(':'))
            nominal = nominal.replace(hour=hour, minute=minute)
        self._entry_position_snapshot_duration_ms = 0.0
        recovery: dict[str, Any] = {}
        try:
            with balance_request_source('admin_entry_scan', slot=scheduled_slot):
                result = self._run_automation_tick_impl(
                    slot_name, now, slot_claimed,
                    entry_recovery_context=recovery, **kwargs,
                )
        except Exception:
            if recovery:
                self._finish_entry_slot_recovery(
                    recovery, self._entry_slot_position_block(
                        "entry_slot_position_recovery_failed"
                    ),
                )
            raise
        if recovery:
            result = self._finish_entry_slot_recovery(recovery, result)
            if (
                result.get("reason") == "position_state_refresh_pending"
                and kwargs.get("entry_recovery_log_id") is None
            ):
                try:
                    accepted = self._schedule_deferred_entry_slot_recovery(recovery)
                except Exception:
                    accepted = False
                if not accepted:
                    return self._finish_entry_slot_recovery(
                        recovery, self._entry_slot_position_block(
                            "entry_slot_position_recovery_unavailable"
                        ),
                    )
        if not isinstance(result, dict):
            return result
        reason = str(result.get('reason') or '')
        held = (result.get('portfolio') or {}).get('broker_held_count')
        blocked = bool('position' in reason or 'exit_read_retry' in reason)
        diagnostics = {
            'position_monitor_state': ('active' if held else 'idle') if held is not None else 'unknown',
            'held_position_count': held,
            'position_snapshot_duration_ms': self._entry_position_snapshot_duration_ms,
            'position_monitor_duration_ms': self._position_monitor_duration_ms,
            'entry_slot_delay_ms': max(0.0, (entry_started_at - nominal).total_seconds() * 1000),
            'entry_started_at': entry_started_at.isoformat(),
            'entry_finished_at': self._as_kst(self.retry_now_provider()).isoformat(),
            'entry_blocked_by_position_management': blocked,
            'position_block_reason': reason if blocked else None,
        }
        self._last_entry_position_diagnostics = diagnostics
        return {**result, **diagnostics}

    def _run_automation_tick_impl(
        self,
        slot_name: str,
        now: datetime | None = None,
        slot_claimed: bool = False,
        *,
        retry_attempt: int = 1,
        retry_started_at: datetime | None = None,
        expected_profile_key: str | None = None,
        expected_profile_id: int | None = None,
        entry_recovery_log_id: int | None = None,
        entry_recovery_context: dict[str, Any],
    ) -> dict[str, Any]:
        db = SessionLocal()
        regime_token = begin_market_regime_run(db, now or datetime.now(KST))
        owned_exit_retry = None
        exit_observation = None
        exit_snapshot_reliable = None
        try:
            now_kst = (now or datetime.now(KST)).astimezone(KST)
            slot = self._profile_scheduler_slot(slot_name)
            if slot is not None and not slot_claimed and not self._claim_slot(slot, now_kst):
                return {
                    'scheduler': self.__class__.__name__,
                    'status': 'skipped',
                    'reason': 'scheduler_slot_already_run',
                    'slot': slot,
                }
            authority = AutomationExecutionAuthorityService(self.runtime_settings).snapshot(db)
            runtime = self.runtime_settings.get_settings_read_only(db)
            schedule = self.automation_profiles.selected_profile_schedule(db, now=now_kst)
            if not authority.get("scheduler_allowed"):
                return self._create_scheduler_skip_log(
                    db, slot_name, "automation_mode_off", market="KR", provider="kis"
                )
            if not runtime.get("automation_profile_scheduler_enabled"):
                return self._create_scheduler_skip_log(
                    db, slot_name, "automation_disabled", market="KR", provider="kis"
                )
            if not schedule or schedule.get("status") != "active" or slot is None:
                return self._create_scheduler_skip_log(
                    db, slot_name, "active_profile_or_slot_unavailable", market="KR", provider="kis"
                )
            profile = (schedule.get('profile') or {})
            profile_key = str(schedule.get('profile_key') or profile.get('profile_key') or '')
            profile_id = _safe_int(profile.get('id'))
            from app.services.automation_run_diagnostics import record_gate, set_gate_scope
            set_gate_scope(profile_id)
            record_gate('SCHEDULER', actual={'slot': slot, 'profile_key': profile_key},
                        required='active configured current slot')
            record_gate('ACCOUNT_SCOPE', actual={'owner_user_id': profile.get('owner_user_id'),
                        'broker_account_id': 'admin:kis:KR'}, required='legacy admin account')
            configured_slots = {
                self._profile_scheduler_slot(str(value))
                for value in (schedule.get('analysis_times') or [])
            }
            retry_slot_expired = (
                retry_started_at is not None
                and self._as_kst(retry_started_at).date() != now_kst.date()
            )
            if (
                expected_profile_key is not None
                and (
                    profile_key != expected_profile_key
                    or (expected_profile_id is not None and profile_id != expected_profile_id)
                    or slot not in configured_slots
                    or retry_slot_expired
                )
            ):
                return {
                    'scheduler': self.__class__.__name__,
                    'status': 'skipped',
                    'result': 'SKIPPED',
                    'reason': 'automation_profile_changed_before_account_snapshot_retry',
                    'slot': slot,
                    'real_order_submitted': False,
                    'broker_submit_called': False,
                }

            market_session = MarketSessionService().get_session_status(
                'KR',
                now=now_kst,
            )
            pending_exit_retry = self._active_position_exit_retry_job(
                db,
                profile_id=profile_id,
                owner_user_id=_safe_int(profile.get('owner_user_id')),
                profile_key=profile_key,
            )
            recovery_log = self._find_entry_slot_recovery(db, profile, slot, now_kst)
            recoverable_retry = bool(
                pending_exit_retry is not None
                and self._can_resume_entry_after_position_retry(pending_exit_retry)
            )
            if recovery_log is not None or recoverable_retry:
                if not self._claim_entry_slot_recovery(
                    db, profile, slot, now_kst, entry_recovery_context,
                    existing=recovery_log, expected_log_id=entry_recovery_log_id,
                    position_retry_job=pending_exit_retry,
                ):
                    return self._entry_slot_position_block("scheduler_slot_already_run", status="skipped")
                source_job_id = entry_recovery_context["payload"].get("position_retry_job_id")
                source_job = db.get(PositionExitRetryJob, source_job_id) if source_job_id else None
                if source_job is not None and (
                    self._exit_cycle_has_submit_progress(db, source_job.exit_cycle_key)
                    or source_job.status not in {"pending", "running", "resolved_hold"}
                ):
                    return self._entry_slot_position_block("position_retry_exit_unresolved")
                if now_kst >= entry_recovery_context["deadline"]:
                    return self._entry_slot_position_block(
                        "position_state_unavailable_after_entry_slot_grace"
                    )
            if pending_exit_retry is not None:
                if not recoverable_retry:
                    return self._position_exit_retry_pending_result(pending_exit_retry)
                if not self._claim_entry_position_retry(db, pending_exit_retry, now_kst):
                    return self._entry_slot_position_block("position_state_refresh_pending", status="retry_pending")
                owned_exit_retry = pending_exit_retry

            from app.services.kis_automatic_order_reconciliation_service import KisAutomaticOrderReconciliationService
            sync_client = getattr(self._profile_buy_scheduler_service(db), 'client', None)
            KisAutomaticOrderReconciliationService(now_provider=lambda: now_kst).reconcile_account(
                db, client=sync_client, trigger='pre_entry')
            exit_started_at = datetime.now(UTC)
            exit_operation = f'{now_kst.date()}:{slot}'
            exit_checkpoint = ExitCheckContext(
                'admin', _safe_int(profile.get('owner_user_id')), profile, 'admin_scheduled_slot',
                SCHEDULED_SLOT_POLICY, exit_started_at, exit_operation, slot=slot,
                due_at=slot_due_at(now_kst, slot), environment=getattr(get_settings(), 'kis_env', None),
                retry_job_id=owned_exit_retry.id if owned_exit_retry is not None else None,
                attempt=int(owned_exit_retry.retry_count or 0) + 1 if owned_exit_retry is not None else retry_attempt,
            )
            try:
                with balance_request_source('admin_entry_positions', operation=exit_operation, slot=slot):
                    positions = self._positions_first(db)
            except Exception as exc:
                if owned_exit_retry is not None:
                    self._release_entry_position_retry(db, owned_exit_retry)
                    owned_exit_retry = None
                failure = self._position_snapshot_failure_result(
                    db,
                    profile=profile,
                    profile_id=profile_id,
                    profile_key=profile_key,
                    scheduler_slot=slot,
                    now=now_kst,
                    error=exc,
                )
                exit_observation, exit_snapshot_reliable = failure, False
                if (failure.get("read_failure") or {}).get("retryable") is True:
                    if not entry_recovery_context:
                        self._claim_entry_slot_recovery(
                            db, profile, slot, now_kst, entry_recovery_context,
                            position_retry_job=self._active_position_exit_retry_job(
                                db, profile_id=profile_id,
                                owner_user_id=_safe_int(profile.get("owner_user_id")),
                                profile_key=profile_key,
                            ),
                        )
                    return {
                        **failure,
                        "reason": "position_state_refresh_pending",
                        "owner_user_id": _safe_int(profile.get("owner_user_id")),
                    }
                return failure
            if owned_exit_retry is not None:
                if self._exit_cycle_has_submit_progress(db, owned_exit_retry.exit_cycle_key):
                    return self._entry_slot_position_block("position_state_refresh_pending", status="retry_pending")
                if _position_exit_held_position_count(positions) == 0:
                    self._finish_position_exit_retry_job(
                        db, owned_exit_retry,
                        {"block_reason": "no_exit_candidate"},
                        now=now_kst, retry_index=int(owned_exit_retry.retry_count or 0),
                    )
                    owned_exit_retry = None
            account_snapshot = {'positions': positions}
            try:
                portfolio = self._manage_portfolio_first(
                    db,
                    slot=slot,
                    now=now_kst,
                    account_snapshot=account_snapshot,
                )
            except Exception as exc:
                exit_observation = self._position_snapshot_failure_result(
                    db,
                    profile=profile,
                    profile_id=profile_id,
                    profile_key=profile_key,
                    scheduler_slot=slot,
                    now=now_kst,
                    error=exc,
                    read_operation="account_snapshot",
                )
                exit_snapshot_reliable = False
                return exit_observation
            held_positions = list((portfolio or {}).get('broker_positions') or [])
            critical_item = next(
                (
                    item
                    for item in (portfolio or {}).get('items', [])
                    if isinstance(item, dict)
                    and str(item.get('action') or '').upper() in CRITICAL_EXIT_ACTIONS
                ),
                None,
            )
            effective_profile = (schedule.get('profile') or {}).get('effective_settings') or {}
            max_open_positions = int(effective_profile.get('max_open_positions') or 1)
            position_capacity_reached = len(held_positions) >= max_open_positions
            execution_mode = str(authority.get("automation_mode") or "test").strip().lower()
            should_evaluate_guarded_exit = bool(
                held_positions
                and (
                    execution_mode == "live"
                    or critical_item is not None
                    or position_capacity_reached
                )
            ) or critical_item is not None or position_capacity_reached
            exit_result = None
            exit_symbol = (critical_item or {}).get("symbol") if critical_item else None
            retry_job = None
            if should_evaluate_guarded_exit:
                exit_service = self._profile_guarded_live_auto_exit_service(db)
                exit_cycle_key = (
                    owned_exit_retry.exit_cycle_key if owned_exit_retry is not None
                    else build_scheduler_exit_cycle_key(
                        profile=profile, now=now_kst, scheduler_slot=slot, symbol=exit_symbol,
                    )
                )
                retry_kwargs = (
                    {"retry_index": int(owned_exit_retry.retry_count or 0) + 1}
                    if owned_exit_retry is not None else {}
                )
                with balance_request_source('admin_scheduled_exit', operation=exit_cycle_key, slot=slot):
                    exit_result = exit_service.run_scheduler_once(
                        db,
                        scheduler_slot=slot,
                        symbol=exit_symbol,
                        now=now_kst,
                        exit_cycle_key=exit_cycle_key,
                        **retry_kwargs,
                    )
                if owned_exit_retry is not None:
                    self._finish_position_exit_retry_job(
                        db, owned_exit_retry, exit_result,
                        now=now_kst, retry_index=retry_kwargs["retry_index"],
                    )
                    owned_exit_retry = None
                retry_job = self._schedule_position_exit_retry_from_result(
                    db,
                    result=exit_result,
                    profile=profile,
                    scheduler_slot=slot,
                    symbol=exit_symbol,
                    now=now_kst,
                )

            portfolio = {
                **(portfolio or {}),
                'sell_result': exit_result,
                'buy_blocked': bool(
                    critical_item is not None
                    or position_capacity_reached
                    or retry_job is not None
                ),
                'buy_block_reason': (
                    'position_management_priority_buy_skipped'
                    if critical_item is not None or position_capacity_reached
                    else 'kis_exit_read_retry_pending'
                    if retry_job is not None
                    else None
                ),
                'exit_retry': self._retry_job_summary(retry_job) if retry_job else None,
            }
            exit_observation = portfolio
            exit_snapshot_reliable = True
            exit_block_reason = str((exit_result or {}).get('block_reason') or '')
            sell_submitted = bool(
                (exit_result or {}).get('submitted')
                or (exit_result or {}).get('real_order_submitted')
            )
            sell_status = (
                'SELL_SUBMITTED'
                if sell_submitted
                else (
                    'blocked'
                    if exit_block_reason not in {'', 'no_exit_candidate', 'no_exit_trigger'}
                    else 'HOLD'
                )
            )
            sell_reason = str(
                (exit_result or {}).get('exit_reason')
                or (exit_result or {}).get('block_reason')
                or (exit_result or {}).get('reason')
                or 'position_management_priority_buy_skipped'
            )
            transient_retry_pending = bool(
                retry_job is not None
                and retry_job.status in POSITION_EXIT_JOB_ACTIVE_STATUSES
            )
            exit_unresolved = bool(
                exit_result is not None
                and not sell_submitted
                and exit_block_reason not in {'', 'no_exit_candidate', 'no_exit_trigger'}
            )
            block_entry_for_exit = bool(
                critical_item is not None
                or position_capacity_reached
                or transient_retry_pending
                or exit_unresolved
                or (exit_result or {}).get('status') == 'retry_pending'
            )
            if block_entry_for_exit:
                record_gate('POSITION', actual={'portfolio': portfolio, 'exit_result': exit_result},
                            required='no critical or unresolved exit', reason=sell_reason)
                safety = (exit_result or {}).get('safety')
                safety = safety if isinstance(safety, dict) else {}
                return {
                    'scheduler': self.__class__.__name__,
                    'mode': str(authority.get('automation_mode') or 'test'),
                    'execution_mode': str(authority.get('automation_mode') or 'test'),
                    'execution_authority': str(
                        authority.get('execution_authority')
                        or str(authority.get('automation_mode') or 'test').upper()
                    ),
                    'profile_key': schedule.get('profile_key'),
                    'profile_id': profile_id,
                    'owner_user_id': _safe_int(profile.get('owner_user_id')),
                    'slot': slot,
                    'result': 'retry_pending' if transient_retry_pending else sell_status,
                    'status': 'retry_pending' if transient_retry_pending else (exit_result or {}).get('status'),
                    'reason': (
                        'kis_exit_read_retry_scheduled'
                        if transient_retry_pending
                        else sell_reason
                    ),
                    'retry': self._retry_job_summary(retry_job) if retry_job else None,
                    'read_failure': safety.get('read_failure'),
                    'submission_eligible': False,
                    'real_order_submitted': sell_submitted,
                    'validation_called': bool(safety.get('validation_called')),
                    'broker_submit_called': bool(safety.get('broker_submit_called')),
                    'manual_submit_called': False,
                    'position_state_known': True,
                    'buy_execution_allowed': False,
                    'portfolio': portfolio,
                    'position_management': portfolio,
                    'dry_run': None,
                    'profile_buy': {
                        'status': 'blocked',
                        'action': 'hold',
                        'reason': (
                            'kis_exit_read_retry_pending'
                            if transient_retry_pending
                            else 'position_management_priority_buy_skipped'
                        ),
                        'broker_submit_called': False,
                        'broker_buy_call_count': 0,
                        'real_external_kis_submit_count': 0,
                    },
                }

            record_gate('POSITION', actual=portfolio, required='no pending or critical exit',
                        reason=portfolio.get('buy_block_reason') if portfolio.get('buy_blocked') else None)
            record_gate('MARKET_SESSION', actual=market_session, required={'is_market_open': True},
                        reason=None if market_session.get('is_market_open') is True else 'market_session_closed')
            if market_session.get('is_market_open') is not True:
                return {
                    'scheduler': self.__class__.__name__,
                    'status': 'blocked',
                    'result': 'blocked',
                    'reason': 'market_session_closed',
                    'profile_key': profile_key,
                    'slot': slot,
                    'submission_eligible': False,
                    'real_order_submitted': False,
                    'broker_submit_called': False,
                    'position_state_known': True,
                }

            try:
                account_snapshot = self._account_snapshot_preflight(
                    db,
                    positions_override=positions,
                )
            except AccountSnapshotReadError as exc:
                if entry_recovery_context:
                    return {
                        **self._entry_slot_position_block("account_snapshot_unavailable"),
                        "position_state": "known", "position_state_known": True,
                    }
                return self._account_snapshot_retry_result(
                    slot=slot,
                    now_kst=now_kst,
                    profile_key=profile_key,
                    profile_id=profile_id,
                    error=exc,
                    attempt=retry_attempt,
                    retry_started_at=retry_started_at or now_kst,
                )

            if entry_recovery_context:
                elapsed = time.monotonic() - entry_recovery_context["execution_started_monotonic"]
                now_kst += timedelta(seconds=max(0, elapsed))
                if now_kst >= entry_recovery_context["deadline"]:
                    return self._entry_slot_position_block(
                        "position_state_unavailable_after_entry_slot_grace"
                    )
            entry_settings = effective_profile.get('entry') or {}
            cutoff = str(entry_settings.get('no_new_entry_after') or '').strip()
            cutoff_reached = bool(
                len(cutoff) == 5
                and cutoff[2] == ':'
                and now_kst.strftime('%H:%M') >= cutoff
            )
            record_gate('ENTRY_WINDOW', actual={'time': now_kst.strftime('%H:%M'),
                'entry_allowed': market_session.get('is_entry_allowed_now')},
                required={'no_new_entry_after': cutoff}, reason='entry_window_closed'
                if market_session.get('is_entry_allowed_now') is not True or cutoff_reached else None)
            if (
                market_session.get('is_entry_allowed_now') is not True
                or cutoff_reached
            ):
                return {
                    'scheduler': self.__class__.__name__,
                    'status': 'blocked',
                    'mode': str(authority.get('automation_mode') or 'test'),
                    'execution_mode': str(authority.get('automation_mode') or 'test'),
                    'profile_key': schedule.get('profile_key'),
                    'slot': slot,
                    'result': 'blocked',
                    'reason': 'entry_window_closed',
                    'risk_decision': {
                        'approved': False,
                        'reason': 'entry_window_closed',
                        'source': 'market_session_gate',
                    },
                    'submission_eligible': False,
                    'real_order_submitted': False,
                    'broker_submit_called': False,
                    'manual_submit_called': False,
                    'portfolio': portfolio,
                    'dry_run': None,
                    'profile_buy': {
                        'status': 'blocked',
                        'action': 'hold',
                        'reason': 'entry_window_closed',
                        'broker_submit_called': False,
                        'broker_buy_call_count': 0,
                        'real_external_kis_submit_count': 0,
                    },
                }

            from app.services.automation_entry_safety import global_buy_block_reason, account_buy_block_reason, snapshot_block_reason
            reason = snapshot_block_reason(account_snapshot, now=self.retry_now_provider())
            if reason:
                record_gate('KIS_SNAPSHOT', actual=account_snapshot, required={'max_age_seconds': 10}, reason=reason)
                return {'result': 'blocked', 'reason': reason, 'broker_submit_called': False}
            from app.services.kis_snapshot_order_state import broker_order_block
            order_block = broker_order_block(account_snapshot)
            if order_block:
                record_gate('POSITION', actual=order_block, required='verified orders and no active sell',
                            reason=order_block['reason'])
                return {'result': 'blocked', **order_block, 'broker_submit_called': False}
            reason = account_buy_block_reason(db) or global_buy_block_reason(db)
            if reason:
                return {'result': 'blocked', 'reason': reason, 'broker_submit_called': False}
            mode = str(authority.get("automation_mode") or "test").strip().lower()
            execution_authority = str(
                authority.get("execution_authority") or mode.upper()
            )
            dry_result = self._run_profile_analysis(
                db,
                schedule=schedule,
                slot=slot,
                now=now_kst,
                execution_mode=mode,
            )
            if entry_recovery_context:
                recovery_metadata = {
                    "recovered_from_position_retry": True,
                    "original_scheduler_slot": slot,
                }
                dry_result.update(recovery_metadata)
                analysis_log_id = _safe_int(dry_result.get("trade_run_id") or dry_result.get("id"))
                analysis_log = db.get(TradeRunLog, analysis_log_id) if analysis_log_id else None
                if analysis_log is not None:
                    analysis_payload = json.loads(analysis_log.response_payload or "{}")
                    analysis_log.response_payload = json.dumps(
                        {**analysis_payload, **recovery_metadata}, ensure_ascii=False,
                    )
                    db.commit()
            dry_run = self._canonical_analysis_response(
                dry_result,
                schedule=schedule,
                slot=slot,
                now=now_kst,
                execution_mode=mode,
                execution_authority=execution_authority,
            )
            if mode == "live" and dry_result.get("action") == "would_buy":
                profile_buy = self._profile_buy_scheduler_service(db).run_once(
                    db,
                    dry_result,
                    scheduler_slot=slot,
                    trigger_source="automation_scheduler",
                    now=now_kst,
                    enforce_custom_profile_live_guard=True,
                    trusted_scheduler_authority=True,
                    account_snapshot_override=account_snapshot,
                    allow_retry_slot_replay=retry_attempt > 1,
                    retry_started_at=retry_started_at,
                )
            elif mode == "live":
                profile_buy = {
                    "status": "blocked",
                    "action": "hold",
                    "reason": dry_result.get("reason") or "analysis_blocked",
                    "broker_submit_called": False,
                    "broker_buy_call_count": 0,
                    "real_external_kis_submit_count": 0,
                }
            else:
                profile_buy = {
                    "status": "simulated" if mode == "paper" else "analyzed",
                    "action": "hold",
                    "reason": "paper_mode_no_broker_submit" if mode == "paper" else "test_mode_no_broker_submit",
                    "broker_submit_called": False,
                    "broker_buy_call_count": 0,
                    "real_external_kis_submit_count": 0,
                }
            profile_buy_blocked = profile_buy.get("status") == "blocked"
            if mode == "live":
                canonical_result = (
                    "blocked" if profile_buy_blocked else
                    "SYNC_REQUIRED" if profile_buy.get('status') == 'sync_required' else "LIVE_READY"
                )
                canonical_reason = (
                    profile_buy.get("reason")
                    if profile_buy_blocked
                    else profile_buy.get("reason") or "canonical_live_ready"
                )
            else:
                canonical_result = dry_run.get("result") or (
                    "blocked" if dry_result.get("action") == "blocked" else dry_result.get("action")
                )
                canonical_reason = dry_result.get("reason") or "analysis_completed"
            risk_decision = dict(dry_run.get("risk_decision") or {})
            calendar_gap_risk = profile_buy.get("calendar_gap_risk")
            if profile_buy_blocked:
                risk_decision.update(
                    {
                        "approved": False,
                        "reason": canonical_reason,
                        "source": "canonical_execution_gate",
                    }
                )
            if isinstance(calendar_gap_risk, dict):
                risk_decision.update(calendar_gap_risk)
                risk_decision["calendar_gap_risk"] = calendar_gap_risk
                risk_decision["required_entry_score"] = calendar_gap_risk.get(
                    "required_final_score"
                )
            submission_eligible = bool(
                mode == "live"
                and canonical_result == "LIVE_READY"
                and dry_run.get("submission_eligible")
            )
            return {
                **market_regime_diagnostics(get_run_market_regime_context(db, now_kst)),
                "scheduler": "AutomationSchedulerService",
                "mode": mode,
                "execution_mode": mode,
                "execution_authority": execution_authority,
                "profile_key": schedule.get("profile_key"),
                "slot": slot,
                "result": canonical_result,
                "reason": canonical_reason,
                "risk_decision": risk_decision,
                "submission_eligible": submission_eligible,
                "effective_min_entry_score": (
                    calendar_gap_risk.get("required_final_score")
                    if isinstance(calendar_gap_risk, dict)
                    else dry_run.get("effective_min_entry_score")
                ),
                "risk_flags": list(dict.fromkeys(
                    list(dry_run.get("risk_flags") or [])
                    + (list(calendar_gap_risk.get("risk_flags") or []) if isinstance(calendar_gap_risk, dict) else [])
                )),
                "gating_notes": list(dict.fromkeys(
                    list(dry_run.get("gating_notes") or [])
                    + (list(calendar_gap_risk.get("gating_notes") or []) if isinstance(calendar_gap_risk, dict) else [])
                )),
                "calendar_gap_risk": calendar_gap_risk,
                "safety": dry_run.get("safety", {}),
                "portfolio": portfolio,
                "dry_run": dry_run,
                "profile_buy": profile_buy,
            }
        finally:
            end_market_regime_run(regime_token)
            if owned_exit_retry is not None:
                self._release_entry_position_retry(db, owned_exit_retry)
            db.close()
            if exit_observation is not None:
                enqueue_exit_checks(db, exit_checkpoint, exit_observation, snapshot_reliable=exit_snapshot_reliable)

    @staticmethod
    def _can_resume_entry_after_position_retry(job: PositionExitRetryJob) -> bool:
        try:
            diagnostics = json.loads(job.diagnostics_json or "{}")
        except (TypeError, ValueError):
            return False
        return bool(
            isinstance(diagnostics, dict)
            and diagnostics.get("read_operation") == "positions"
            and diagnostics.get("retryable") is True
        )

    def _claim_entry_position_retry(self, db, job, now: datetime) -> bool:
        if self._exit_cycle_has_submit_progress(db, job.exit_cycle_key):
            return False
        claimed = db.execute(
            update(PositionExitRetryJob)
            .where(PositionExitRetryJob.id == job.id)
            .where(PositionExitRetryJob.status == "pending")
            .values(status="running", claimed_at=now.astimezone(UTC))
            .execution_options(synchronize_session=False)
        )
        db.commit()
        db.refresh(job)
        return claimed.rowcount == 1

    def _release_entry_position_retry(self, db, job) -> None:
        job_id, claimed_at = job.id, job.claimed_at
        db.rollback()
        db.execute(
            update(PositionExitRetryJob)
            .where(PositionExitRetryJob.id == job_id)
            .where(PositionExitRetryJob.status == "running")
            .where(PositionExitRetryJob.claimed_at == claimed_at)
            .values(status="pending", claimed_at=None)
            .execution_options(synchronize_session=False)
        )
        db.commit()

    @staticmethod
    def _entry_slot_position_block(reason: str, *, status: str = "blocked") -> dict[str, Any]:
        return {
            "status": status, "result": status, "reason": reason,
            "position_state": "unknown", "position_state_known": False,
            "buy_execution_allowed": False, "broker_submit_called": False,
            "real_order_submitted": False,
        }

    @staticmethod
    def _entry_slot_recovery_key(profile, slot: str, now: datetime) -> str:
        scope = json.dumps([
            profile.get("owner_user_id"), profile.get("id"),
            profile.get("profile_key"), now.date().isoformat(), slot,
        ], separators=(",", ":"))
        return "entry_position_" + hashlib.sha256(scope.encode()).hexdigest()[:40]

    def _find_entry_slot_recovery(self, db, profile, slot, now):
        return db.query(TradeRunLog).filter_by(
            run_key=self._entry_slot_recovery_key(profile, slot, now),
            trigger_source=CANONICAL_TRIGGER_SOURCE,
        ).first()

    def _claim_entry_slot_recovery(
        self, db, profile, slot, now, context, *,
        existing=None, expected_log_id=None, position_retry_job=None,
    ) -> bool:
        # Production has one scheduler authority. Serialize record creation;
        # callbacks additionally use a DB compare-and-set on the existing row.
        with self._entry_slot_recovery_lock:
            log = existing or self._find_entry_slot_recovery(db, profile, slot, now)
            if log is None:
                if expected_log_id is not None:
                    return False
                payload = {
                    "scheduler_slot": slot, "original_scheduler_slot": slot,
                    "profile_id": _safe_int(profile.get("id")),
                    "profile_key": str(profile.get("profile_key") or ""),
                    "owner_user_id": _safe_int(profile.get("owner_user_id")),
                    "provider": "kis", "market": "KR",
                    "position_retry_job_id": position_retry_job.id if position_retry_job is not None else None,
                    "started_at": now.isoformat(),
                    "grace_deadline": (now + timedelta(seconds=ENTRY_SLOT_POSITION_GRACE_SECONDS)).isoformat(),
                    "position_state": "unknown", "buy_execution_allowed": False,
                }
                log = TradeRunLog(
                    run_key=self._entry_slot_recovery_key(profile, slot, now),
                    owner_user_id=payload["owner_user_id"],
                    trigger_source=CANONICAL_TRIGGER_SOURCE, symbol="WATCHLIST",
                    mode=ENTRY_SLOT_RECOVERY_MODE, stage="positions_first", result="running",
                    reason="position_state_refresh_pending",
                    request_payload=json.dumps(payload, separators=(",", ":")),
                )
                db.add(log)
                db.commit()
                db.refresh(log)
            else:
                if expected_log_id != log.id:
                    return False
                claimed = db.execute(
                    update(TradeRunLog).where(TradeRunLog.id == log.id)
                    .where(TradeRunLog.result == "retry_pending")
                    .values(result="running")
                    .execution_options(synchronize_session=False)
                )
                db.commit()
                if claimed.rowcount != 1:
                    return False
                db.refresh(log)
                payload = json.loads(log.request_payload)
            context.update(
                log_id=log.id, payload=payload,
                started_at=self._as_kst(datetime.fromisoformat(payload["started_at"])),
                deadline=self._as_kst(datetime.fromisoformat(payload["grace_deadline"])),
                execution_started_monotonic=time.monotonic(),
            )
            return True

    def _finish_entry_slot_recovery(self, context, result):
        if not isinstance(result, dict):
            result = self._entry_slot_position_block(
                str(getattr(result, "reason", None) or "entry_slot_recovery_disabled")
            )
        pending = result.get("reason") == "position_state_refresh_pending"
        recovered = result.get("position_state_known") is True or result.get("dry_run") is not None
        payload = context["payload"]
        result = {
            **result,
            **{key: payload[key] for key in (
                "scheduler_slot", "original_scheduler_slot",
                "profile_id", "profile_key", "owner_user_id",
            )},
            "recovered_from_position_retry": recovered,
        }
        profile_buy = result.get("profile_buy") or {}
        result.setdefault("broker_submit_called", profile_buy.get("broker_submit_called") is True)
        result.setdefault("real_order_submitted", profile_buy.get("real_order_submitted") is True)
        # Only persist slot diagnostics, never broker snapshots or credentials.
        public = {
            key: result.get(key) for key in (
                "scheduler_slot", "original_scheduler_slot", "profile_id",
                "profile_key", "owner_user_id", "result", "reason",
                "recovered_from_position_retry", "broker_submit_called",
                "real_order_submitted",
            )
        }
        public.update(
            position_state="known" if recovered else "unknown",
            buy_execution_allowed=bool(
                result.get("buy_execution_allowed") is True
                or (recovered and result.get("mode") == "live"
                    and result.get("result") == "LIVE_READY"
                    and profile_buy.get("status") != "blocked")
            ),
        )
        result.setdefault("position_state", public["position_state"])
        result.setdefault("position_state_known", recovered)
        result.setdefault("buy_execution_allowed", public["buy_execution_allowed"])
        db = SessionLocal()
        try:
            db.query(TradeRunLog).filter(
                TradeRunLog.id == context["log_id"],
                TradeRunLog.result.in_(["running", "retry_pending"]),
            ).update({
                TradeRunLog.result: "retry_pending" if pending else str(result.get("result") or result.get("status") or "blocked"),
                TradeRunLog.reason: str(result.get("reason") or ""),
                TradeRunLog.stage: "positions_first" if pending else "done",
                TradeRunLog.response_payload: json.dumps(public, separators=(",", ":")),
            }, synchronize_session=False)
            db.commit()
        finally:
            db.close()
        return result

    def _schedule_deferred_entry_slot_recovery(self, context) -> bool:
        payload = context["payload"]
        def recover() -> int | None:
            now = self._as_kst(self.retry_now_provider())
            result = self._run_automation_tick(
                payload["scheduler_slot"], now, True,
                retry_attempt=2, retry_started_at=context["started_at"],
                expected_profile_key=payload["profile_key"],
                expected_profile_id=payload["profile_id"],
                entry_recovery_log_id=context["log_id"],
            )
            if isinstance(result, dict) and result.get("reason") == "scheduler_slot_already_run":
                return None
            if isinstance(result, dict) and result.get("reason") == "position_state_refresh_pending":
                return max(1, min(
                    ENTRY_SLOT_POSITION_RETRY_SECONDS,
                    int((context["deadline"] - now).total_seconds()),
                ))
            self._finish_entry_slot_recovery(context, result)
            self._slot_dispatcher.finish_retry(
                account='admin', provider='kis', profile_id=payload['profile_id'],
                trading_date=context['started_at'].date().isoformat(),
                slot=payload['scheduler_slot'], result=result, now=self.retry_now_provider(),
            )
            return None

        accepted = bool(self.retry_scheduler(
            ("admin-position-slot", payload["owner_user_id"], payload["profile_id"],
             payload["profile_key"], context["started_at"].date().isoformat(), payload["scheduler_slot"]),
            recover, delay_seconds=ENTRY_SLOT_POSITION_RETRY_SECONDS,
        ))
        if not accepted:
            self._finish_entry_slot_recovery(
                context, self._entry_slot_position_block("entry_slot_position_recovery_unavailable"),
            )
        return accepted

    def run_automation_watchlist_refresh_once(
        self,
        *,
        now: datetime | None = None,
        analysis_slot: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        '''Run one derived, non-trading Automation watchlist maintenance job.'''
        now_kst = self._as_kst(now)
        schedule = self._selected_profile_schedule(now_kst)
        context = self._resolve_watchlist_refresh_context(
            schedule,
            now_kst,
            analysis_slot=analysis_slot,
        )
        if context is None:
            reason = (
                'no_active_profile'
                if schedule is None
                else 'automation_watchlist_refresh_slot_unavailable'
            )
            return self._automation_watchlist_skip(now_kst, reason)

        refresh_key = context['idempotency_key']
        if not force:
            with self._automation_watchlist_refresh_lock:
                if (
                    refresh_key in self._automation_watchlist_refresh_slots
                    or refresh_key in self._automation_watchlist_refresh_inflight
                ):
                    return self._automation_watchlist_already_run(
                        now_kst,
                        context,
                    )
                self._automation_watchlist_refresh_inflight.add(refresh_key)
        try:
            result = self._execute_automation_watchlist_refresh(
                now_kst,
                context=context,
            )
            outcome = str(
                result.get('result') or result.get('status') or ''
            ).lower()
            if not force and outcome in {'success', 'degraded'}:
                with self._automation_watchlist_refresh_lock:
                    self._automation_watchlist_refresh_slots.add(refresh_key)
            return result
        finally:
            if not force:
                with self._automation_watchlist_refresh_lock:
                    self._automation_watchlist_refresh_inflight.discard(refresh_key)

    def _run_automation_watchlist_refresh_scheduled_once(
        self,
        analysis_slot: str | datetime | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        # Preserve the old private callback shape where now was the only
        # positional argument.
        if isinstance(analysis_slot, datetime) and now is None:
            now = analysis_slot
            analysis_slot = None
        return self.run_automation_watchlist_refresh_once(
            now=now,
            analysis_slot=(
                str(analysis_slot) if analysis_slot is not None else None
            ),
        )

    def _run_automation_watchlist_maintenance_once(
        self,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        '''Compatibility name for the same canonical maintenance job.'''
        return self._run_automation_watchlist_refresh_scheduled_once(now=now)

    def _resolve_watchlist_refresh_context(
        self,
        schedule: dict[str, Any] | None,
        now_kst: datetime,
        *,
        analysis_slot: str | None,
    ) -> dict[str, Any] | None:
        contexts = self._derived_watchlist_refresh_slots(
            schedule,
            now_kst,
            include_next_day=True,
        )
        if analysis_slot is not None:
            normalized_slot = self._profile_scheduler_slot(analysis_slot)
            return next(
                (
                    context
                    for context in contexts
                    if context['analysis_slot'] == normalized_slot
                ),
                None,
            )
        return next(
            (
                context
                for context in contexts
                if context['refresh_at'] <= now_kst < context['analysis_at']
            ),
            None,
        )

    @staticmethod
    def _automation_watchlist_metadata(
        now_kst: datetime,
        context: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not context:
            return {
                'scheduler': 'AutomationSchedulerService',
                'job_type': 'maintenance',
                'refresh_at': now_kst.isoformat(),
            }
        return {
            'scheduler': 'AutomationSchedulerService',
            'job_id': AutomationSchedulerService._automation_watchlist_job_id(
                context['refresh_slot']
            ),
            'job_type': 'maintenance',
            'slot': context['refresh_slot'],
            'analysis_slot': context['analysis_slot'],
            'scheduled_refresh_at': context['refresh_at'].isoformat(),
            'refresh_at': now_kst.isoformat(),
            'scheduler_authority': 'AutomationSchedulerService',
            'trading': False,
            'order_submission': False,
        }

    def _automation_watchlist_already_run(
        self,
        now_kst: datetime,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        result = {
            **self._automation_watchlist_metadata(now_kst, context),
            'status': 'skipped',
            'result': 'skipped',
            'reason': 'automation_watchlist_refresh_already_run',
            'updated': False,
            'real_order_submitted': False,
            'broker_submit_called': False,
            'manual_submit_called': False,
        }
        return result

    def _execute_automation_watchlist_refresh(
        self,
        now_kst: datetime,
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        db = SessionLocal()
        try:
            authority = AutomationExecutionAuthorityService(
                self.runtime_settings
            ).snapshot(db)
            runtime = self.runtime_settings.get_settings_read_only(db)
            schedule = self.automation_profiles.selected_profile_schedule(
                db,
                now=now_kst,
            )
            if not schedule:
                return self._automation_watchlist_skip(
                    now_kst,
                    'no_active_profile',
                    context=context,
                )
            profile = schedule.get('profile') or {}
            profile_key = str(schedule.get('profile_key') or profile.get('profile_key') or '')
            if self._active_position_exit_retry_job(
                db,
                profile_id=_safe_int(profile.get('id')),
                owner_user_id=_safe_int(profile.get('owner_user_id')),
                profile_key=profile_key,
            ) is not None:
                return self._automation_watchlist_skip(
                    now_kst,
                    'position_exit_retry_pending',
                    context=context,
                )
            if (
                str(profile.get('provider') or '').lower() != 'kis'
                or str(profile.get('market') or '').upper() != 'KR'
            ):
                return self._automation_watchlist_skip(
                    now_kst,
                    'automation_not_active',
                    context=context,
                )
            if not authority.get('scheduler_allowed'):
                return self._automation_watchlist_skip(
                    now_kst,
                    'automation_not_active',
                    context=context,
                )
            if not runtime.get('automation_profile_scheduler_enabled'):
                return self._automation_watchlist_skip(
                    now_kst,
                    'automation_not_active',
                    context=context,
                )
            if schedule.get('status') != 'active':
                reason = (
                    'profile_outside_operation_window'
                    if schedule.get('status') in {'scheduled', 'ended'}
                    else 'automation_not_active'
                )
                return self._automation_watchlist_skip(
                    now_kst,
                    reason,
                    context=context,
                )

            updater = self._automation_watchlist_updater(db)
            result = updater.update_automation_watchlist(
                profile,
                now=now_kst,
            )
            # Raw market data may be common, but ranked selection is owned by
            # this exact Admin/system profile and never shared with user rows.
            profile_watchlist = AutomationProfileWatchlistService().build(
                db,
                profile=profile,
                owner_user_id=(
                    int(profile.get('owner_user_id'))
                    if profile.get('owner_user_id') is not None
                    else None
                ),
                scheduler_slot=str((context or {}).get('analysis_slot') or 'refresh'),
                now=now_kst,
            )
            result = {
                **result,
                **self._automation_watchlist_metadata(now_kst, context),
                'automation_profile_watchlist_snapshot': profile_watchlist.get('snapshot'),
            }
            self._record_automation_watchlist_status(result)
            if runtime.get("quant_selection_mode") == "A_TOP5_C_GPT" and (
                (profile.get("gpt_analysis") or {}).get("gpt_v2_shadow_enabled", True)
            ):
                try:
                    from app.services.kis_gpt_shadow_service import shadow_worker
                    worker = shadow_worker()
                    if worker is not None:
                        analysis_date = (context or {}).get("analysis_date", (context or {}).get("analysis_at"))
                        if isinstance(analysis_date, datetime):
                            analysis_date = self._as_kst(analysis_date).date()
                        elif isinstance(analysis_date, str):
                            try:
                                parsed_date = date.fromisoformat(analysis_date)
                                analysis_date = parsed_date if parsed_date.isoformat() == analysis_date else None
                            except ValueError:
                                analysis_date = None
                        if not isinstance(analysis_date, date):
                            analysis_date = self._as_kst(now_kst).date()
                        worker.prefetch_dividends(
                            [item["symbol"] for item in profile_watchlist.get("items", []) if item.get("symbol")],
                            analysis_date, db.get_bind(),
                        )
                except Exception:
                    logger.exception("Could not enqueue shadow dividend prefetch")
            return result
        except Exception as exc:
            return self._automation_watchlist_failure(
                now_kst,
                self._automation_watchlist_failure_reason(exc),
                exc,
                context=context,
            )
        finally:
            db.close()
    def _automation_watchlist_updater(self, db):
        if self.automation_watchlist_update_service is not None:
            return self.automation_watchlist_update_service
        settings_obj = get_settings()
        client = KisClient(settings_obj, KisAuthManager(settings_obj, db))
        return KisWatchlistUpdateService(client, profile_service=MarketProfileService())

    def _automation_watchlist_skip(
        self,
        now_kst: datetime,
        reason: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = {
            **self._automation_watchlist_metadata(now_kst, context),
            'status': 'skipped',
            'result': 'skipped',
            'reason': reason,
            'updated': False,
            'real_order_submitted': False,
            'broker_submit_called': False,
            'manual_submit_called': False,
        }
        self._record_automation_watchlist_status(result)
        return result

    def _automation_watchlist_failure(
        self,
        now_kst: datetime,
        reason: str,
        exc: Exception,
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = {
            **self._automation_watchlist_metadata(now_kst, context),
            'status': 'failed',
            'result': 'failed',
            'reason': reason,
            'error': f'{exc.__class__.__name__}: {exc}',
            'updated': False,
            'real_order_submitted': False,
            'broker_submit_called': False,
            'manual_submit_called': False,
        }
        self._record_automation_watchlist_status(result)
        return result
    @staticmethod
    def _automation_watchlist_failure_reason(exc: Exception) -> str:
        message = str(exc).lower()
        if 'source universe' in message:
            return 'source_universe_load_failed'
        if 'profile' in message and 'budget' in message:
            return 'invalid_profile_budget'
        if 'file update' in message or 'watchlist refresh file' in message:
            return 'watchlist_file_write_failed'
        if 'zero usable' in message:
            return 'zero_usable_symbols'
        return 'automation_watchlist_refresh_failed'

    def _record_automation_watchlist_status(
        self,
        result: dict[str, Any],
    ) -> None:
        field_names = (
            'refresh_at',
            'slot',
            'analysis_slot',
            'source_universe_file',
            'source_universe_count',
            'source_kospi_count',
            'source_kosdaq_count',
            'configured_max_price_krw',
            'budget_max_price_krw',
            'effective_max_price_krw',
            'price_lookup_success_count',
            'price_lookup_failure_count',
            'eligible_kospi_count',
            'eligible_kosdaq_count',
            'selected_kospi_count',
            'selected_kosdaq_count',
            'final_watchlist_count',
            'max_price_in_final_watchlist',
            'over_budget_price_count',
            'watchlist_file',
            'backup_file',
        )
        for field_name in field_names:
            if field_name in result:
                target_name = {
                    'refresh_at': 'last_watchlist_refresh_at',
                    'slot': 'last_watchlist_refresh_slot',
                    'analysis_slot': 'last_watchlist_refresh_analysis_slot',
                }.get(field_name, field_name)
                self._automation_watchlist_status[target_name] = result[field_name]
        self._automation_watchlist_status['last_watchlist_refresh_result'] = (
            result.get('result') or result.get('status')
        )
        self._automation_watchlist_status['last_watchlist_refresh_reason'] = (
            result.get('reason')
        )

    def _create_scheduler_skip_log(self, db, *args, **kwargs):
        # Capture scalar values while the creating session is still open.
        # commit() expires the ORM row; returning it used to fail in the outer
        # diagnostics wrapper after _run_automation_tick_impl closed the DB.
        run = super()._create_scheduler_skip_log(db, *args, **kwargs)
        response = json.loads(run.response_payload or "{}")
        response.update(market_regime_diagnostics(get_run_market_regime_context(db)))
        result = {
            'scheduler_skip_run_id': run.id,
            'result': run.result,
            'reason': run.reason,
            'slot': response.get('scheduler_slot'),
        }
        run.response_payload = json.dumps(response, ensure_ascii=False, default=str)
        db.commit()
        return result

    def _run_profile_analysis(
        self,
        db,
        *,
        schedule: dict[str, Any],
        slot: str,
        now: datetime,
        execution_mode: str,
    ) -> dict[str, Any]:
        check_scheduler_watchlist_ready(db, now)
        service = self.profile_aware_dry_run_auto_buy_service
        if service is None:
            service = build_profile_aware_dry_run_auto_buy_service(db)
        profile = schedule.get('profile') or {}
        request = ProfileAwareDryRunAutoBuyRequest(
            provider='kis',
            market='KR',
            automation_profile_key=str(schedule.get('profile_key') or '') or None,
            automation_profile_name=str(profile.get('display_name') or '') or None,
            scheduler_slot=slot,
            trigger_source=CANONICAL_TRIGGER_SOURCE,
            use_watchlist=True,
            save_logs=True,
        )
        return service.run_once(
            db,
            request,
            now=now,
            execution_mode=execution_mode,
        )

    def _canonical_analysis_response(
        self,
        result: dict[str, Any],
        *,
        schedule: dict[str, Any],
        slot: str,
        now: datetime,
        execution_mode: str,
        execution_authority: str,
    ) -> dict[str, Any]:
        result_name = result.get("result") or result.get("action", "hold")
        return {
            'status': 'ok',
            'action': result.get('action', 'hold'),
            'result': result_name,
            'reason': result.get('reason'),
            'provider': 'kis',
            'market': 'KR',
            'profile_key': schedule.get('profile_key'),
            'slot': slot,
            'scheduled_slot_key': (
                f"{schedule.get('profile_key')}:{now.date().isoformat()}:{slot}"
            ),
            'analysis_completed': True,
            'scheduled_analysis_counted': True,
            'execution_mode': execution_mode,
            'execution_authority': execution_authority,
            'risk_decision': result.get('risk_decision', {}),
            'submission_eligible': bool(result.get('submission_eligible')),
            'effective_min_entry_score': result.get('effective_min_entry_score'),
            'final_buy_score': result.get('final_buy_score'),
            'required_entry_score': result.get('required_entry_score'),
            'risk_flags': result.get('risk_flags', []),
            'gating_notes': result.get('gating_notes', []),
            'dry_run_only': result.get('dry_run_only'),
            'preview_only': result.get('preview_only'),
            'market_regime': result.get('market_regime'),
            'market_regime_shadow_policy': result.get('market_regime_shadow_policy'),
            'market_regime_shadow_candidates': result.get('market_regime_shadow_candidates') or [],
            'dry_run_result': result,
            'real_order_submitted': False,
            'validation_called': False,
            'broker_submit_called': False,
            'manual_submit_called': False,
        }

    def _claim_slot(self, slot: str, now_kst: datetime) -> bool:
        run_key = f"{now_kst.date().isoformat()}:KR:automation:{slot}"
        with self._canonical_slot_lock:
            if run_key in self._slot_runs:
                return False
            self._slot_runs.add(run_key)
            return True

    def _run_position_exit_monitor_once(
        self,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Poll held positions independently and delegate SELLs to guarded execution."""
        now_kst = self._as_kst(now)
        evaluation_started_at = datetime.now(UTC)
        slot = f"position_exit_{now_kst.strftime('%Y%m%d_%H%M')}"
        monitor_started = time.monotonic()
        snapshot_duration_ms = 0.0
        self._last_position_exit_monitor_run_at = datetime.now(UTC)
        monitor_state = "unknown"
        position_state_known = False
        held_position_count: int | None = None
        monitor_reason: str | None = None
        db = SessionLocal()
        try:
            runtime = self.runtime_settings.get_settings_read_only(db)
            authority = AutomationExecutionAuthorityService(
                self.runtime_settings
            ).snapshot(db)
            monitor_schedule = self.automation_profiles.selected_profile_schedule(
                db,
                now=now_kst,
            )
            monitor_profile = (monitor_schedule or {}).get("profile") or {}
            monitor_profile_key = str(
                (monitor_schedule or {}).get("profile_key")
                or monitor_profile.get("profile_key")
                or ""
            )
            pending_exit_retry = (
                self._active_position_exit_retry_job(
                    db,
                    profile_id=_safe_int(monitor_profile.get("id")),
                    owner_user_id=_safe_int(monitor_profile.get("owner_user_id")),
                    profile_key=monitor_profile_key,
                )
                if monitor_profile_key
                else None
            )
            if pending_exit_retry is not None:
                result = self._position_exit_retry_pending_result(pending_exit_retry)
                result["items"] = []
                position_state_known = result.get("position_state_known") is True
                monitor_state = "active" if position_state_known else "unknown"
                monitor_reason = "kis_exit_read_retry_pending"
                if position_state_known:
                    held_position_count = self._held_position_count
            elif not runtime.get("scheduler_enabled"):
                result = {"status": "blocked", "reason": "scheduler_disabled", "items": []}
            elif not authority.get("scheduler_allowed"):
                result = {"status": "blocked", "reason": "automation_mode_off", "items": []}
            else:
                settings_obj = get_settings()
                kis_client = KisClient(settings_obj, KisAuthManager(settings_obj, db))
                snapshot_started = time.monotonic()
                try:
                    with balance_request_source('held_position_monitor', operation=slot, slot=slot):
                        broker_positions = self._load_position_exit_positions(
                            kis_client, now=now_kst, force_refresh=True,
                        )
                    snapshot_duration_ms = max(0.0, (time.monotonic() - snapshot_started) * 1000)
                    held_position_count = _position_exit_held_position_count(
                        broker_positions
                    )
                except Exception as exc:
                    snapshot_duration_ms = max(0.0, (time.monotonic() - snapshot_started) * 1000)
                    retry_result = self._position_snapshot_failure_result(
                        db,
                        profile=monitor_profile,
                        profile_id=_safe_int(monitor_profile.get("id")),
                        profile_key=monitor_profile_key,
                        scheduler_slot=slot,
                        now=now_kst,
                        error=exc,
                        read_operation="positions",
                        monitor_only=True,
                    )
                    monitor_reason = (
                        retry_result.get("reason")
                        if retry_result.get("status") == "retry_pending"
                        else "broker_position_snapshot_unavailable"
                    )
                    result = {
                        **retry_result,
                        "status": (
                            "retry_pending"
                            if retry_result.get("status") == "retry_pending"
                            else "skipped"
                        ),
                        "result": (
                            "retry_pending"
                            if retry_result.get("status") == "retry_pending"
                            else "skipped"
                        ),
                        "reason": (
                            retry_result.get("reason")
                            if retry_result.get("status") == "retry_pending"
                            else "broker_position_snapshot_unavailable"
                        ),
                        "snapshot_error": exc.__class__.__name__,
                        "items": [],
                    }
                else:
                    position_state_known = True
                    if held_position_count == 0:
                        monitor_state = "idle"
                        monitor_reason = "no_position"
                        result = {
                            "status": "skipped",
                            "reason": monitor_reason,
                            "items": [],
                        }
                    else:
                        monitor_state = "active"
                        lifecycle = KisPositionLifecycleService(
                            kis_client,
                            runtime_settings=self.runtime_settings,
                            automation_profiles=self.automation_profiles,
                            position_snapshot_loader=(
                                lambda *, force_refresh=False: self._load_position_exit_positions(
                                    kis_client,
                                    now=now_kst,
                                    force_refresh=force_refresh,
                                )
                            ),
                        )
                        try:
                            result = lifecycle.run_due_management_once(
                                db,
                                trigger_source="position_exit_monitor",
                                scheduler_slot=slot,
                                now=now_kst,
                            )
                        except Exception as exc:
                            retry_result = self._position_snapshot_failure_result(
                                db,
                                profile=monitor_profile,
                                profile_id=_safe_int(monitor_profile.get("id")),
                                profile_key=monitor_profile_key,
                                scheduler_slot=slot,
                                now=now_kst,
                                error=exc,
                                read_operation="account_snapshot",
                            )
                            monitor_reason = retry_result.get("reason")
                            result = {
                                **retry_result,
                                "reason": monitor_reason or "position_exit_monitor_failed",
                                "error": exc.__class__.__name__,
                                "items": [],
                            }
                        else:
                            result = self._route_position_exit_monitor_sells(
                                db,
                                lifecycle=lifecycle,
                                result=result,
                                scheduler_slot=slot,
                                now=now_kst,
                                dry_run=bool(runtime.get("dry_run", True)),
                            )
                        if not isinstance(result, dict):
                            result = {
                                "status": "failed",
                                "reason": "position_exit_monitor_failed",
                                "items": [],
                            }
                        result["automation_mode"] = authority.get("automation_mode")
            result["position_exit_monitor_interval_minutes"] = 30
            result["poll_interval_seconds"] = 20
            result["position_exit_interval_minutes"] = 30
            result["position_exit_monitor_active"] = monitor_state == "active"
            result["position_exit_monitor_state"] = monitor_state
            result["held_position_count"] = held_position_count
            result['position_snapshot_duration_ms'] = snapshot_duration_ms
            result['position_monitor_duration_ms'] = max(0.0, (time.monotonic() - monitor_started) * 1000)
            result["position_state_known"] = position_state_known
            result["sell_only"] = True
            result["monitor_independent_of_buy_scheduler"] = True
            result.setdefault("monitor_execution_mode", "guarded_live_exit")
            result["real_order_submitted"] = bool(
                result.get("real_order_submitted")
                or any(
                    item.get("real_order_submitted") is True
                    for item in result.get("items", [])
                    if isinstance(item, dict)
                )
            )
            result["broker_submit_called"] = bool(
                result.get("broker_submit_called")
                or any(
                    item.get("broker_submit_called") is True
                    for item in result.get("items", [])
                    if isinstance(item, dict)
                )
            )
            result.setdefault("buy_execution_allowed", False)
            if monitor_reason is not None:
                result["reason"] = monitor_reason
            self._position_exit_monitor_active = monitor_state == "active"
            self._position_exit_monitor_state = monitor_state
            self._held_position_count = held_position_count
            self._position_state_known = position_state_known
            self._position_exit_monitor_reason = monitor_reason or result.get("reason")
            self._position_snapshot_duration_ms = snapshot_duration_ms
            self._position_monitor_duration_ms = result['position_monitor_duration_ms']
            self._last_position_exit_monitor_result = str(
                result.get("reason") or result.get("status") or "completed"
            )
            retry_details = result.get('retry') or {}
            checkpoint = ExitCheckContext(
                'admin', _safe_int(monitor_profile.get('owner_user_id')), monitor_profile,
                'admin_regular_monitor', REGULAR_MONITOR_POLICY, evaluation_started_at,
                f'{slot}:{result.get("reason")}', slot=slot, environment=getattr(get_settings(), 'kis_env', None),
                retry_job_id=retry_details.get('job_id'), attempt=retry_details.get('retry_count'),
            )
            snapshot_reliable = (False if result.get('read_failure') or result.get('snapshot_error')
                                 or monitor_reason == 'kis_exit_read_retry_pending'
                                 else True if position_state_known else None)
            enqueue_exit_checks(db, checkpoint, result, snapshot_reliable=snapshot_reliable)
            return result
        finally:
            db.close()

    def _load_position_exit_positions(
        self,
        kis_client: Any,
        *,
        now: datetime,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Refresh discovery on each poll and reuse only a fresh snapshot for evaluation."""
        now_utc = self._as_kst(now).astimezone(UTC)
        scope = kis_client_cache_scope(kis_client)
        # Unidentifiable clients never reuse a cache populated by another read.
        if scope is None:
            result = kis_client.list_positions()
            if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
                raise ValueError('kis_position_snapshot_invalid')
            return [dict(item) for item in result]
        with self._position_exit_positions_lock:
            scope_lock = self._position_exit_scope_locks.setdefault(scope, threading.Lock())
        # A slow account read must not hold a lock for unrelated accounts.
        with scope_lock:
            cached_at, cached = self._position_exit_positions_cache.get(scope, (None, None))
            revision = balance_order_revision(scope)
            age = (now_utc - cached_at) if cached_at is not None else None
            cache_fresh = (
                age is not None
                and timedelta(0) <= age
                and age.total_seconds() < POSITION_EXIT_POSITION_CACHE_SECONDS
            )
            force_read_fresh = (
                force_refresh
                and (age is None or age < timedelta(0)
                     or age.total_seconds() > POSITION_EXIT_FRESH_READ_SECONDS)
            )
            if (cached is not None and cache_fresh and not force_read_fresh
                    and self._position_exit_snapshot_revisions.get(scope, 0) == revision):
                return [dict(item) for item in cached]
            try:
                with balance_request_source("held_position_monitor"):
                    result = kis_client.list_positions()
                if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
                    raise ValueError("kis_position_snapshot_invalid")
                _position_exit_held_position_count(result)
            except Exception:
                self._position_exit_positions_cache.pop(scope, None)
                with self._position_exit_positions_lock:
                    last_read, _ = self._position_exit_read_status.get(scope, (None, False))
                    self._position_exit_read_status[scope] = (last_read, True)
                raise
            snapshot = [dict(item) for item in result]
            self._position_exit_positions_cache[scope] = (now_utc, snapshot)
            self._position_exit_snapshot_revisions[scope] = revision
            with self._position_exit_positions_lock:
                self._position_exit_read_status[scope] = (now_utc, False)
            return [dict(item) for item in snapshot]

    def _route_position_exit_monitor_sells(
        self,
        db,
        *,
        lifecycle: KisPositionLifecycleService,
        result: dict[str, Any],
        scheduler_slot: str,
        now: datetime,
        dry_run: bool,
    ) -> dict[str, Any]:
        """Delegate due SELL recommendations to the existing guarded exit path."""
        if not isinstance(result, dict):
            return result
        items = result.get("items")
        if not isinstance(items, list):
            return result

        sell_items = [
            item
            for item in items
            if isinstance(item, dict)
            and str(item.get("action") or "").upper() == "SELL"
            and item.get("exit_check_due") is True
            and item.get("status") == "checked"
        ]
        if not sell_items:
            result["real_order_submitted"] = any(
                item.get("real_order_submitted") is True
                for item in items
                if isinstance(item, dict)
            )
            result["broker_submit_called"] = any(
                item.get("broker_submit_called") is True
                for item in items
                if isinstance(item, dict)
            )
            return result

        exit_service = self._profile_guarded_live_auto_exit_service(db)
        for item in sell_items:
            symbol = str(item.get("symbol") or "").strip().upper()
            if not symbol:
                continue
            try:
                with balance_request_source('admin_regular_guarded_exit', operation=scheduler_slot, slot=scheduler_slot):
                    exit_result = exit_service.run_scheduler_once(
                        db,
                        scheduler_slot=scheduler_slot,
                        symbol=symbol,
                        now=now,
                    )
            except Exception as exc:
                exit_result = {
                    "status": "failed",
                    "action": "blocked",
                    "block_reason": "guarded_live_exit_exception",
                    "reason": exc.__class__.__name__,
                    "submitted": False,
                    "real_order_submitted": False,
                    "broker_submit_called": False,
                    "manual_submit_called": False,
                    "safety": {
                        "real_order_submitted": False,
                        "broker_submit_called": False,
                        "manual_submit_called": False,
                    },
                }

            retry_job = self._schedule_position_exit_retry_from_result(
                db,
                result=exit_result,
                profile=None,
                scheduler_slot=scheduler_slot,
                symbol=symbol,
                now=now,
            )
            if retry_job is not None and retry_job.status == "pending":
                exit_result["status"] = "retry_pending"
                exit_result["reason"] = "kis_exit_read_retry_scheduled"
                exit_result["retry"] = self._retry_job_summary(retry_job)
            submitted = bool(
                exit_result.get("submitted") or exit_result.get("real_order_submitted")
            )
            safety = exit_result.get("safety")
            broker_submit_called = bool(
                exit_result.get("broker_submit_called")
                or (safety.get("broker_submit_called") if isinstance(safety, dict) else False)
            )
            if dry_run:
                execution_action = "BLOCKED_DRY_RUN"
            elif submitted:
                execution_action = "SUBMITTED"
            elif broker_submit_called:
                execution_action = "SUBMIT_ATTEMPTED"
            else:
                execution_action = "BLOCKED"
            execution_reason = str(
                exit_result.get("block_reason")
                or exit_result.get("reason")
                or exit_result.get("status")
                or "guarded_exit_not_submitted"
            )
            lifecycle.record_monitor_execution_result(
                db,
                item,
                execution_action=execution_action,
                execution_reason=execution_reason,
                execution_result=exit_result,
            )

        result["guarded_sell_recommendation_count"] = len(sell_items)
        result["real_order_submitted"] = any(
            item.get("real_order_submitted") is True
            for item in items
            if isinstance(item, dict)
        )
        result["broker_submit_called"] = any(
            item.get("broker_submit_called") is True
            for item in items
            if isinstance(item, dict)
        )
        result["manual_submit_called"] = any(
            item.get("manual_submit_called") is True
            for item in items
            if isinstance(item, dict)
        )
        result["guarded_sell_submitted_count"] = sum(
            1
            for item in items
            if isinstance(item, dict) and item.get("real_order_submitted") is True
        )
        return result

    def _profile_guarded_live_auto_exit_service(self, db):
        if self.profile_aware_guarded_live_auto_exit_service is not None:
            return self.profile_aware_guarded_live_auto_exit_service
        profile_buy = self._profile_buy_scheduler_service(db)
        client = getattr(profile_buy, 'client', None)
        service = (
            ProfileAwareGuardedLiveAutoExitService(
                client=client,
                broker=getattr(profile_buy, 'broker', None),
                validation_service=getattr(profile_buy, 'validation_service', None),
                order_sync_service=getattr(profile_buy, 'order_sync_service', None),
                runtime_settings=self.runtime_settings,
                strategy_profiles=self.automation_profiles,
                positions_loader=getattr(profile_buy, 'positions_loader', None),
                open_orders_loader=getattr(profile_buy, 'open_orders_loader', None),
                execution_core=getattr(profile_buy, 'execution_core', None),
            )
        )
        return service

    def _positions_first(self, db) -> list[dict[str, Any]]:
        """Read and validate held KIS positions before any entry-side account work."""
        service = self._profile_buy_scheduler_service(db)
        loader = getattr(service, 'positions_loader', None)
        client = getattr(service, 'client', None)
        started = time.monotonic()
        try:
            # Reuse only a completed, credential-bound discovery read <= 5s
            # old. A pending monitor never delays this entry-side read. The
            # execution core still performs its separate fresh JIT checks.
            cached = (self._fresh_position_exit_snapshot(client, now=self.retry_now_provider())
                      if not callable(loader) else None)
            with balance_request_source("admin_entry_positions"):
                positions = cached if cached is not None else loader(db) if callable(loader) else client.list_positions()
        finally:
            self._entry_position_snapshot_duration_ms = max(0.0, (time.monotonic() - started) * 1000)
        if not isinstance(positions, list) or any(not isinstance(item, dict) for item in positions):
            raise ValueError('kis_position_snapshot_invalid')
        _position_exit_held_position_count(positions)
        return [dict(item) for item in positions]

    def _fresh_position_exit_snapshot(self, client: Any, *, now: datetime) -> list[dict[str, Any]] | None:
        scope = kis_client_cache_scope(client)
        if scope is None:
            return None
        with self._position_exit_positions_lock:
            lock = self._position_exit_scope_locks.get(scope)
        if lock is None or not lock.acquire(blocking=False):
            return None
        try:
            cached_at, cached = self._position_exit_positions_cache.get(scope, (None, None))
            age = (self._as_kst(now).astimezone(UTC) - cached_at).total_seconds() if cached_at else None
            if (cached is not None and age is not None and 0 <= age <= POSITION_EXIT_FRESH_READ_SECONDS
                    and self._position_exit_snapshot_revisions.get(scope, 0) == balance_order_revision(scope)):
                return [dict(item) for item in cached]
            return None
        finally:
            lock.release()

    @observe_gate('KIS_SNAPSHOT', allowed_key='fetch_success')
    def _account_snapshot_preflight(
        self,
        db,
        *,
        positions_override: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Load entry account data after position management has completed."""
        service = self._profile_buy_scheduler_service(db)
        client = getattr(service, 'client', None)
        positions_loader = getattr(service, 'positions_loader', None)
        orders_loader = getattr(service, 'open_orders_loader', None)
        balance_loader = getattr(service, 'balance_loader', None)
        try:
            if any(callable(loader) for loader in (positions_loader, orders_loader, balance_loader)):
                positions = (
                    positions_override
                    if positions_override is not None
                    else positions_loader(db)
                    if callable(positions_loader)
                    else client.list_positions()
                )
                open_orders = (
                    orders_loader(db)
                    if callable(orders_loader)
                    else client.list_open_orders()
                )
                balance = (
                    balance_loader(db)
                    if callable(balance_loader)
                    else client.get_account_balance()
                )
                if (
                    not isinstance(positions, list)
                    or not all(isinstance(item, dict) for item in positions)
                    or not isinstance(open_orders, list)
                    or not all(isinstance(item, dict) for item in open_orders)
                    or not isinstance(balance, dict)
                ):
                    raise ValueError('kis_account_snapshot_invalid')
                return {
                    'positions': [dict(item) for item in positions],
                    'open_orders': [dict(item) for item in open_orders],
                    'balance': dict(balance),
                    'fetch_success': True,
                    'account_state_live_verified': True,
                    'read_at': self.retry_now_provider().isoformat(),
                }

            if positions_override is not None:
                open_orders = client.list_open_orders()
                balance = client.get_account_balance()
                if (
                    not isinstance(open_orders, list)
                    or any(not isinstance(item, dict) for item in open_orders)
                    or not isinstance(balance, dict)
                ):
                    raise ValueError('kis_account_snapshot_invalid')
                return {
                    'positions': [dict(item) for item in positions_override],
                    'open_orders': [dict(item) for item in open_orders],
                    'balance': dict(balance),
                    'fetch_success': True,
                    'account_state_live_verified': True,
                    'read_at': self.retry_now_provider().isoformat(),
                }

            state = KisAccountStateCacheService.get_or_create(client).get_account_state(
                read_only=True,
                require_fresh=True,
                max_attempts=1,
            )
            if (
                not isinstance(state, dict)
                or state.get('fetch_success') is not True
                or state.get('account_state_status') != 'available'
                or state.get('account_state_live_verified') is not True
            ):
                details = state.get('error_details') if isinstance(state, dict) else {}
                details = details if isinstance(details, dict) else {}
                cause = KisApiError(
                    'KIS account snapshot unavailable',
                    details={
                        'account_state_retryable': (
                            (
                                state.get('account_state_retryable') is True
                                or state.get('account_state_error_category') == 'invalid_response'
                            )
                            if isinstance(state, dict)
                            else False
                        ),
                        'error_type': (
                            state.get('account_state_error_category')
                            if isinstance(state, dict)
                            else 'unknown'
                        ),
                        'http_status': (
                            state.get('account_state_http_status')
                            if isinstance(state, dict)
                            else None
                        ),
                        'msg_cd': details.get('error_code'),
                    },
                )
                raise AccountSnapshotReadError(
                    cause,
                    diagnostics={
                        'failed_component': (
                            state.get('account_state_failed_component')
                            if isinstance(state, dict)
                            else 'unknown'
                        ),
                        'error_category': (
                            state.get('account_state_error_category')
                            if isinstance(state, dict)
                            else 'unknown'
                        ),
                    },
                )
            return state
        except AccountSnapshotReadError:
            raise
        except Exception as exc:
            raise AccountSnapshotReadError(exc) from exc

    def _position_snapshot_failure_result(
        self,
        db,
        *,
        profile: dict[str, Any],
        profile_id: int | None,
        profile_key: str,
        scheduler_slot: str,
        now: datetime,
        error: Exception,
        read_operation: str = "positions",
        monitor_only: bool = False,
    ) -> dict[str, Any]:
        read_failure = kis_exit_read_failure_diagnostics(
            error,
            read_operation=read_operation,
            retry_index=0,
        )
        retry_job = None
        # Normal monitoring already polls again. An empty, recently verified
        # account needs no SELL job on every transient positions read failure.
        # The failed read stays unknown and never grants BUY authority.
        empty_monitor = monitor_only and self._recently_empty_without_exit_exposure(db, profile, now)
        if read_failure.get("retryable") is True and profile_key and not empty_monitor:
            retry_job = self._schedule_position_exit_retry(
                db,
                profile=profile,
                profile_id=profile_id,
                profile_key=profile_key,
                scheduler_slot=scheduler_slot,
                symbol=None,
                exit_cycle_key=build_scheduler_exit_cycle_key(
                    profile=profile,
                    now=now,
                    scheduler_slot=scheduler_slot,
                    symbol=None,
                ),
                block_reason="positions_unavailable",
                read_failure=read_failure,
                now=now,
            )
        pending = retry_job is not None and retry_job.status in POSITION_EXIT_JOB_ACTIVE_STATUSES
        position_state_known = read_operation != "positions"
        return {
            "scheduler": self.__class__.__name__,
            "status": "retry_pending" if pending else "failed",
            "result": "retry_pending" if pending else "failed",
            "reason": "kis_exit_read_retry_scheduled" if pending else "positions_unavailable",
            "block_reason": "positions_unavailable" if read_operation == "positions" else "account_snapshot_unavailable",
            "read_failure": read_failure,
            "retry": self._retry_job_summary(retry_job) if retry_job else None,
            "profile_id": profile_id,
            "profile_key": profile_key,
            "slot": scheduler_slot,
            "position_state": "known" if position_state_known else "unknown",
            "position_state_known": position_state_known,
            "buy_execution_allowed": False,
            "real_order_submitted": False,
            "broker_submit_called": False,
        }

    def _recently_empty_without_exit_exposure(self, db, profile, now):
        from app.services.kis_daily_entry_accounting import FINAL_STATUSES
        from app.db.models import User
        owner = _safe_int(profile.get('owner_user_id'))
        user = db.get(User, owner) if owner is not None else None
        if owner is not None and (user is None or user.role != 'admin'):
            return False
        if owner is None and db.query(User.id).filter_by(role='admin').count() != 1:
            return False
        order_owner = None if user is not None and user.role == 'admin' else owner
        if db.query(PositionLifecycle.id).filter(
            PositionLifecycle.owner_user_id == order_owner,
            PositionLifecycle.status != 'closed',
        ).first() is not None:
            return False
        if db.query(OrderLog.id).filter(
            OrderLog.owner_user_id == order_owner, OrderLog.broker == 'kis',
            OrderLog.market == 'KR', OrderLog.side == 'sell',
            OrderLog.internal_status.notin_(sorted(FINAL_STATUSES)),
        ).first() is not None:
            return False
        # Scope keys are credential-bound; never reuse another account's zero.
        settings_obj = get_settings()
        client = KisClient(settings_obj, KisAuthManager(settings_obj, db))
        scope = kis_client_cache_scope(client)
        if scope is None:
            return False
        cached_at, positions = self._position_exit_positions_cache.get(scope, (None, None))
        if cached_at is None or positions is None:
            return False
        age = (self._as_kst(now).astimezone(UTC) - cached_at).total_seconds()
        return 0 <= age < POSITION_EXIT_POSITION_CACHE_SECONDS and positions == []

    def _schedule_position_exit_retry_from_result(
        self,
        db,
        *,
        result: dict[str, Any] | None,
        profile: dict[str, Any] | None,
        scheduler_slot: str,
        symbol: str | None,
        now: datetime,
    ) -> PositionExitRetryJob | None:
        if not isinstance(result, dict):
            return None
        safety = result.get("safety") if isinstance(result.get("safety"), dict) else {}
        if result.get("broker_submit_called") is True or safety.get("broker_submit_called") is True:
            return None
        read_failure = safety.get("read_failure")
        if not isinstance(read_failure, dict) or read_failure.get("retryable") is not True:
            return None
        if profile is None:
            schedule = self.automation_profiles.selected_profile_schedule(db, now=now)
            profile = (schedule or {}).get("profile") or {}
        profile_key = str(profile.get("profile_key") or "").strip()
        if not profile_key:
            return None
        exit_cycle_key = str(
            result.get("exit_cycle_key")
            or build_scheduler_exit_cycle_key(
                profile=profile,
                now=now,
                scheduler_slot=scheduler_slot,
                symbol=symbol,
            )
        )
        return self._schedule_position_exit_retry(
            db,
            profile=profile,
            profile_id=_safe_int(profile.get("id") or profile.get("profile_id")),
            profile_key=profile_key,
            scheduler_slot=scheduler_slot,
            symbol=symbol,
            exit_cycle_key=exit_cycle_key,
            block_reason=str(result.get("block_reason") or "account_snapshot_unavailable"),
            read_failure=read_failure,
            now=now,
        )

    def _schedule_position_exit_retry(
        self,
        db,
        *,
        profile: dict[str, Any],
        profile_id: int | None,
        profile_key: str,
        scheduler_slot: str,
        symbol: str | None,
        exit_cycle_key: str,
        block_reason: str,
        read_failure: dict[str, Any],
        now: datetime,
    ) -> PositionExitRetryJob | None:
        if read_failure.get("retryable") is not True:
            return None
        owner_user_id = _safe_int(profile.get("owner_user_id"))
        profile_name = str(profile.get("display_name") or profile_key)
        now_utc = self._as_kst(now).astimezone(UTC)
        scoped = db.query(PositionExitRetryJob).filter_by(
            provider="kis",
            market="KR",
            owner_user_id=owner_user_id,
            profile_id=profile_id,
            profile_key=profile_key,
        )
        existing_active = scoped.filter(
            PositionExitRetryJob.status.in_(sorted(POSITION_EXIT_JOB_ACTIVE_STATUSES))
        ).order_by(PositionExitRetryJob.created_at.asc()).first()
        if existing_active is not None:
            if existing_active.status == "pending":
                existing_active.last_block_reason = block_reason[:160]
                existing_active.diagnostics_json = self._retry_diagnostics_json(
                    existing_active,
                    block_reason=block_reason,
                    read_failure=read_failure,
                    now=now,
                    retry_scheduled_for=existing_active.next_retry_at,
                )
                if existing_active.symbol != symbol:
                    existing_active.symbol = None
                db.commit()
                db.refresh(existing_active)
            return existing_active

        job = scoped.filter(
            PositionExitRetryJob.exit_cycle_key == exit_cycle_key
        ).first()
        if job is not None:
            return job
        next_retry_at = now_utc + timedelta(seconds=POSITION_EXIT_RETRY_DELAY_SECONDS)
        job = PositionExitRetryJob(
            exit_cycle_key=exit_cycle_key[:180],
            owner_user_id=owner_user_id,
            profile_id=profile_id,
            profile_key=profile_key[:80],
            profile_name=profile_name[:80],
            provider="kis",
            market="KR",
            scheduler_slot=scheduler_slot[:80],
            symbol=(str(symbol).strip().upper()[:20] or None) if symbol else None,
            retry_count=0,
            max_retries=POSITION_EXIT_MAX_RETRIES,
            next_retry_at=next_retry_at,
            status="pending",
            last_block_reason=block_reason[:160],
            claimed_at=None,
        )
        # A fresh cycle key alone cannot prevent concurrent entry and monitor
        # lanes from queuing simultaneous work for the same profile.
        fields = {
            key: getattr(job, key) for key in (
                "exit_cycle_key", "owner_user_id", "profile_id", "profile_key", "profile_name",
                "provider", "market", "scheduler_slot", "symbol", "retry_count", "max_retries",
                "next_retry_at", "status", "last_block_reason", "claimed_at",
            )
        }
        fields["diagnostics_json"] = self._retry_diagnostics_json(
            job, block_reason=block_reason, read_failure=read_failure,
            now=now, retry_scheduled_for=next_retry_at,
        )
        try:
            inserted = db.execute(insert(PositionExitRetryJob).from_select(
                list(fields),
                select(*(literal(value, type_=PositionExitRetryJob.__table__.c[key].type)
                         for key, value in fields.items())).where(
                    ~scoped.filter(PositionExitRetryJob.status.in_(POSITION_EXIT_JOB_ACTIVE_STATUSES)).exists(),
                ),
            ))
        except IntegrityError:
            db.rollback()
            return db.query(PositionExitRetryJob).filter_by(
                exit_cycle_key=exit_cycle_key[:180]
            ).first()
        db.commit()
        if inserted.rowcount != 1:
            return scoped.filter(PositionExitRetryJob.status.in_(POSITION_EXIT_JOB_ACTIVE_STATUSES)).first()
        job = scoped.filter_by(exit_cycle_key=job.exit_cycle_key).one()
        logger.warning(
            "KIS held-position exit read failed; retry scheduled owner_user_id=%s profile_id=%s profile_key=%s symbol=%s read_operation=%s retry_index=1 max_retries=%s retry_scheduled_for=%s http_status=%s tr_id=%s path=%s",
            owner_user_id,
            profile_id,
            profile_key,
            job.symbol,
            read_failure.get("read_operation"),
            POSITION_EXIT_MAX_RETRIES,
            self._as_kst(next_retry_at).isoformat(),
            read_failure.get("http_status"),
            read_failure.get("tr_id"),
            read_failure.get("path"),
        )
        return job

    def _retry_diagnostics_json(
        self,
        job: PositionExitRetryJob,
        *,
        block_reason: str,
        read_failure: dict[str, Any],
        now: datetime,
        retry_scheduled_for: datetime | None,
        retry_succeeded: bool = False,
    ) -> str:
        payload = {
            "block_reason": str(block_reason)[:160],
            "read_operation": read_failure.get("read_operation"),
            "http_status": read_failure.get("http_status"),
            "tr_id": read_failure.get("tr_id"),
            "path": read_failure.get("path"),
            "msg_cd": read_failure.get("msg_cd"),
            **{key: read_failure.get(key) for key in (
                "msg1", "request_source", "duration_ms", "rate_limit_wait_ms",
                "account_scope", "concurrent_requests", "token_retry_index",
            )},
            "error_type": read_failure.get("error_type"),
            "retryable": read_failure.get("retryable") is True,
            "retry_index": int(read_failure.get("retry_index") or 0),
            "max_retries": int(read_failure.get("max_retries") or POSITION_EXIT_MAX_RETRIES),
            "retry_scheduled_for": (
                self._retry_datetime_to_kst(retry_scheduled_for).isoformat()
                if retry_scheduled_for is not None
                else None
            ),
            "retry_succeeded": bool(retry_succeeded),
            "exit_cycle_key": job.exit_cycle_key,
            "owner_user_id": job.owner_user_id,
            "profile_id": job.profile_id,
            "profile_key": job.profile_key,
            "symbol": job.symbol,
            "recorded_at": self._as_kst(now).isoformat(),
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def _retry_job_summary(
        self,
        job: PositionExitRetryJob | None,
    ) -> dict[str, Any] | None:
        if job is None:
            return None
        retry_scheduled_for = self._retry_datetime_to_kst(job.next_retry_at).isoformat()
        return {
            "status": job.status,
            "job_id": job.id,
            "retry_index": min(int(job.retry_count or 0) + 1, int(job.max_retries or POSITION_EXIT_MAX_RETRIES)),
            "retry_count": int(job.retry_count or 0),
            "max_retries": int(job.max_retries or POSITION_EXIT_MAX_RETRIES),
            "next_retry_at": retry_scheduled_for,
            "retry_scheduled_for": retry_scheduled_for,
            "last_block_reason": job.last_block_reason,
            "exit_cycle_key": job.exit_cycle_key,
            "profile_id": job.profile_id,
            "profile_key": job.profile_key,
            "symbol": job.symbol,
        }

    def _position_exit_retry_pending_result(
        self,
        job: PositionExitRetryJob,
    ) -> dict[str, Any]:
        summary = self._retry_job_summary(job) or {}
        diagnostics = {}
        try:
            diagnostics = json.loads(job.diagnostics_json or "{}")
        except (TypeError, ValueError):
            diagnostics = {}
        read_operation = str(diagnostics.get("read_operation") or "")
        return {
            "scheduler": self.__class__.__name__,
            "status": "retry_pending",
            "result": "retry_pending",
            "reason": "kis_exit_read_retry_pending",
            "retry": summary,
            "read_failure": diagnostics,
            "position_state": "unknown" if read_operation == "positions" else "known",
            "position_state_known": read_operation != "positions",
            "buy_execution_allowed": False,
            "real_order_submitted": False,
            "broker_submit_called": False,
        }

    def _active_position_exit_retry_job(
        self,
        db,
        *,
        profile_id: int | None,
        owner_user_id: int | None,
        profile_key: str,
    ) -> PositionExitRetryJob | None:
        return (
            db.query(PositionExitRetryJob)
            .filter_by(
                provider="kis",
                market="KR",
                owner_user_id=owner_user_id,
                profile_id=profile_id,
                profile_key=profile_key,
            )
            .filter(PositionExitRetryJob.status.in_(sorted(POSITION_EXIT_JOB_ACTIVE_STATUSES)))
            .order_by(PositionExitRetryJob.next_retry_at.asc(), PositionExitRetryJob.id.asc())
            .first()
        )

    def _has_active_position_exit_retry_for_schedule(
        self,
        schedule: dict[str, Any] | None,
    ) -> bool:
        profile = (schedule or {}).get("profile") or {}
        profile_key = str((schedule or {}).get("profile_key") or profile.get("profile_key") or "")
        if not profile_key:
            return False
        db = SessionLocal()
        try:
            return self._active_position_exit_retry_job(
                db,
                profile_id=_safe_int(profile.get("id")),
                owner_user_id=_safe_int(profile.get("owner_user_id")),
                profile_key=profile_key,
            ) is not None
        finally:
            db.close()

    def _dispatch_due_position_exit_retries(
        self,
        now: datetime,
        *,
        asynchronous: bool = True,
    ) -> list[dict[str, Any]]:
        now_utc = self._as_kst(now).astimezone(UTC)
        db = SessionLocal()
        claimed: list[int] = []
        try:
            self._recover_stale_position_exit_retry_jobs(db, now=now_utc)
            rows = (
                db.query(PositionExitRetryJob)
                .filter(PositionExitRetryJob.provider == "kis")
                .filter(PositionExitRetryJob.market == "KR")
                .filter(PositionExitRetryJob.status == "pending")
                .filter(PositionExitRetryJob.next_retry_at <= now_utc)
                .order_by(PositionExitRetryJob.next_retry_at.asc(), PositionExitRetryJob.id.asc())
                .limit(16)
                .all()
            )
            for row in rows:
                result = db.execute(
                    update(PositionExitRetryJob)
                    .where(PositionExitRetryJob.id == row.id)
                    .where(PositionExitRetryJob.status == "pending")
                    .where(PositionExitRetryJob.next_retry_at <= now_utc)
                    .values(status="running", claimed_at=now_utc, updated_at=now_utc)
                    .execution_options(synchronize_session=False)
                )
                db.commit()
                if result.rowcount == 1:
                    claimed.append(int(row.id))
        finally:
            db.close()

        output = []
        for job_id in claimed:
            if asynchronous:
                try:
                    # Use the worker's actual start time for fresh market/session
                    # evaluation; the scheduler tick timestamp is only for claiming.
                    self._position_exit_retry_executor.submit(
                        self._run_claimed_position_exit_retry_job,
                        job_id,
                        expected_claimed_at=now_utc,
                    )
                    output.append({"job_id": job_id, "status": "running"})
                except RuntimeError:
                    self._reset_position_exit_retry_claim(job_id, now_utc)
                    output.append({"job_id": job_id, "status": "pending"})
            else:
                output.append(
                    self._run_claimed_position_exit_retry_job(
                        job_id, now_utc, expected_claimed_at=now_utc,
                    )
                )
        return output

    def _reset_position_exit_retry_claim(
        self,
        job_id: int,
        now_utc: datetime,
    ) -> None:
        db = SessionLocal()
        try:
            db.query(PositionExitRetryJob).filter(
                PositionExitRetryJob.id == job_id,
                PositionExitRetryJob.status == "running",
            ).update(
                {
                    PositionExitRetryJob.status: "pending",
                    PositionExitRetryJob.claimed_at: None,
                    PositionExitRetryJob.next_retry_at: now_utc,
                },
                synchronize_session=False,
            )
            db.commit()
        finally:
            db.close()

    def _recover_stale_position_exit_retry_jobs(
        self,
        db,
        *,
        now: datetime,
    ) -> None:
        cutoff = now - timedelta(minutes=2)
        stale_jobs = (
            db.query(PositionExitRetryJob)
            .filter(PositionExitRetryJob.status == "running")
            .filter(PositionExitRetryJob.claimed_at <= cutoff)
            .all()
        )
        for job in stale_jobs:
            retry_index = int(job.retry_count or 0) + 1
            if self._exit_cycle_has_submit_progress(db, job.exit_cycle_key):
                job.status = "resolved_existing_order"
                job.last_block_reason = "previous_attempt_submit_or_sync_pending"
                job.claimed_at = None
                continue
            attempt = (
                db.query(StrategyLiveAutoExitAttempt)
                .filter(StrategyLiveAutoExitAttempt.exit_cycle_key == job.exit_cycle_key)
                .filter(StrategyLiveAutoExitAttempt.retry_index == retry_index)
                .order_by(StrategyLiveAutoExitAttempt.id.desc())
                .first()
            )
            if attempt is None:
                job.status = "pending"
                job.claimed_at = None
                job.next_retry_at = now
                continue
            try:
                payload = json.loads(attempt.response_payload or "{}")
            except (TypeError, ValueError):
                payload = {}
            safety = payload.get("safety") if isinstance(payload.get("safety"), dict) else {}
            read_failure = safety.get("read_failure")
            if isinstance(read_failure, dict) and read_failure.get("retryable") is True:
                job.retry_count = retry_index
                job.last_block_reason = str(attempt.block_reason or "account_snapshot_unavailable")[:160]
                if retry_index >= int(job.max_retries or POSITION_EXIT_MAX_RETRIES):
                    job.status = "exhausted"
                    job.claimed_at = None
                else:
                    job.status = "pending"
                    job.claimed_at = None
                    job.next_retry_at = now + timedelta(seconds=POSITION_EXIT_RETRY_DELAY_SECONDS)
                continue
            job.status = "resolved_hold" if str(attempt.block_reason or "") in {
                "no_exit_candidate", "no_exit_trigger", "position_not_found",
            } else "hard_blocked"
            job.last_block_reason = str(attempt.block_reason or "retry_worker_interrupted")[:160]
            job.claimed_at = None
        db.commit()

    def _claim_and_run_position_exit_retry(
        self,
        db,
        job: PositionExitRetryJob,
        *,
        now: datetime,
    ) -> None:
        now_utc = self._as_kst(now).astimezone(UTC)
        claimed = db.execute(
            update(PositionExitRetryJob)
            .where(PositionExitRetryJob.id == job.id)
            .where(PositionExitRetryJob.status == "pending")
            .where(PositionExitRetryJob.next_retry_at <= now_utc)
            .values(status="running", claimed_at=now_utc, updated_at=now_utc)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        if claimed.rowcount == 1:
            self._run_claimed_position_exit_retry_job(
                int(job.id), now_utc, expected_claimed_at=now_utc,
            )

    def _run_claimed_position_exit_retry_job(
        self,
        job_id: int,
        now: datetime | None = None,
        *,
        expected_claimed_at: datetime | None = None,
    ) -> dict[str, Any]:
        # The asynchronous worker may start after its job was claimed. Re-evaluate
        # market/session gates against execution time, never the stale tick time.
        now = self._as_kst(now or self.retry_now_provider())
        db = SessionLocal()
        checkpoint = None
        exit_observation = None
        snapshot_reliable = None
        started_at = datetime.now(UTC)
        try:
            job = db.query(PositionExitRetryJob).filter(
                PositionExitRetryJob.id == job_id
            ).first()
            if (
                job is None or job.status != "running"
                or (expected_claimed_at is not None and (
                    job.claimed_at is None
                    or self._retry_datetime_to_kst(job.claimed_at) != self._as_kst(expected_claimed_at)
                ))
            ):
                return {"job_id": job_id, "status": "skipped", "reason": "retry_job_not_running"}
            if self._exit_cycle_has_submit_progress(db, job.exit_cycle_key):
                checkpoint = ExitCheckContext(
                    'admin', job.owner_user_id, {'id': job.profile_id}, 'admin_exit_retry', RETRY_CHECK_POLICY,
                    started_at, job.exit_cycle_key, slot=job.scheduler_slot, due_at=self._retry_datetime_to_kst(job.next_retry_at),
                    environment=getattr(get_settings(), 'kis_env', None), retry_job_id=job.id,
                    attempt=int(job.retry_count or 0) + 1,
                )
                job.status = "resolved_existing_order"
                job.last_block_reason = "previous_attempt_submit_or_sync_pending"
                job.claimed_at = None
                db.commit()
                exit_observation = {"job_id": job_id, "status": job.status, "reason": job.last_block_reason}
                return exit_observation

            schedule = self.automation_profiles.selected_profile_schedule(db, now=now)
            profile = (schedule or {}).get("profile") or {}
            current_profile_key = str((schedule or {}).get("profile_key") or profile.get("profile_key") or "")
            current_profile_id = _safe_int(profile.get("id"))
            current_owner_user_id = _safe_int(profile.get("owner_user_id"))
            if (
                not schedule
                or schedule.get("status") != "active"
                or current_profile_key != job.profile_key
                or current_profile_id != job.profile_id
                or current_owner_user_id != job.owner_user_id
            ):
                job.status = "cancelled"
                job.last_block_reason = "automation_profile_changed_before_exit_retry"
                job.claimed_at = None
                db.commit()
                return {"job_id": job_id, "status": job.status, "reason": job.last_block_reason}

            runtime = self.runtime_settings.get_settings_read_only(db)
            authority = AutomationExecutionAuthorityService(self.runtime_settings).snapshot(db)
            if (
                not runtime.get("automation_profile_scheduler_enabled")
                or not authority.get("scheduler_allowed")
            ):
                job.status = "hard_blocked"
                job.last_block_reason = "automation_exit_retry_authority_unavailable"
                job.claimed_at = None
                db.commit()
                return {"job_id": job_id, "status": job.status, "reason": job.last_block_reason}

            retry_index = int(job.retry_count or 0) + 1
            checkpoint = ExitCheckContext(
                'admin', job.owner_user_id, profile, 'admin_exit_retry', RETRY_CHECK_POLICY,
                started_at, job.exit_cycle_key, slot=job.scheduler_slot, due_at=self._retry_datetime_to_kst(job.next_retry_at),
                environment=getattr(get_settings(), 'kis_env', None), retry_job_id=job.id, attempt=retry_index,
            )
            try:
                settings = get_settings()
                client = KisClient(settings, KisAuthManager(settings, db))
                exit_service = ProfileAwareGuardedLiveAutoExitService(
                    client=client,
                    broker=KisBroker(client),
                    validation_service=KisOrderValidationService(client),
                    order_sync_service=KisOrderSyncService(client),
                    runtime_settings=self.runtime_settings,
                    strategy_profiles=self.automation_profiles,
                )
                with balance_request_source('held_position_retry', retry_index=retry_index,
                                            operation=job.exit_cycle_key, slot=job.scheduler_slot):
                    result = exit_service.run_scheduler_once(
                        db, scheduler_slot=job.scheduler_slot, symbol=job.symbol, now=now,
                        exit_cycle_key=job.exit_cycle_key, retry_index=retry_index,
                    )
                scope = kis_client_cache_scope(client)
                if scope is not None:
                    safety = result.get("safety") or {}
                    failure = safety.get("read_failure") or {}
                    reason = result.get("block_reason") or result.get("reason")
                    with self._position_exit_positions_lock:
                        lock = self._position_exit_scope_locks.setdefault(scope, threading.Lock())
                    with lock, self._position_exit_positions_lock:
                        self._position_exit_positions_cache.pop(scope, None)
                        last_read, unavailable = self._position_exit_read_status.get(scope, (None, False))
                        if failure.get("read_operation") == "positions":
                            self._position_exit_read_status[scope] = (last_read, True)
                        elif not failure and (result.get("submitted") or result.get("real_order_submitted") or reason in {
                            "no_exit_candidate", "no_exit_trigger", "position_not_found", "insufficient_holdings",
                        }):
                            self._position_exit_read_status[scope] = (now.astimezone(UTC), False)
            except Exception as exc:
                job.status = "hard_blocked"
                job.last_block_reason = f"exit_retry_worker_failed:{type(exc).__name__}"[:160]
                job.claimed_at = None
                db.commit()
                logger.error(
                    "KIS held-position retry worker failed job_id=%s profile_id=%s profile_key=%s retry_index=%s exception_type=%s",
                    job.id,
                    job.profile_id,
                    job.profile_key,
                    retry_index,
                    type(exc).__name__,
                )
                exit_observation = {"job_id": job_id, "status": 'error', "reason": job.last_block_reason}
                return {"job_id": job_id, "status": job.status, "reason": job.last_block_reason}

            retry_outcome = self._finish_position_exit_retry_job(
                db, job, result, now=now, retry_index=retry_index,
            )
            read_failure = (result.get('safety') or {}).get('read_failure')
            snapshot_reliable = False if read_failure else True if result.get('current_price') is not None or (
                result.get('reason') in {'no_exit_candidate', 'no_exit_trigger'}
                or result.get('block_reason') in {'no_exit_candidate', 'no_exit_trigger'}
            ) else None
            exit_observation = {**result, 'retry_status': retry_outcome.get('status'), 'read_failure': read_failure}
            return retry_outcome
        finally:
            db.close()
            if checkpoint is not None and exit_observation is not None:
                enqueue_exit_checks(db, checkpoint, exit_observation, snapshot_reliable=snapshot_reliable)

    def _finish_position_exit_retry_job(
        self, db, job, result, *, now: datetime, retry_index: int,
    ) -> dict[str, Any]:
        safety = result.get("safety") if isinstance(result.get("safety"), dict) else {}
        read_failure = safety.get("read_failure")
        submit_called = bool(
            result.get("broker_submit_called") is True
            or safety.get("broker_submit_called") is True
        )
        submitted = bool(
            result.get("submitted") is True
            or result.get("real_order_submitted") is True
        )
        now_utc = self._as_kst(now).astimezone(UTC)
        if submitted:
            job.status = "resolved_submitted"
            job.last_block_reason = None
            if isinstance(read_failure, dict):
                read_failure["retry_succeeded"] = True
            job.diagnostics_json = json.dumps(
                {
                    **(read_failure or {}),
                    "retry_succeeded": True,
                    "exit_cycle_key": job.exit_cycle_key,
                    "owner_user_id": job.owner_user_id,
                    "profile_id": job.profile_id,
                    "profile_key": job.profile_key,
                    "symbol": result.get("symbol") or job.symbol,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        elif submit_called:
            job.status = "hard_blocked"
            job.last_block_reason = str(result.get("block_reason") or result.get("reason") or "broker_submit_attempted")[:160]
        elif isinstance(read_failure, dict) and read_failure.get("retryable") is True:
            job.retry_count = retry_index
            job.last_block_reason = str(result.get("block_reason") or "account_snapshot_unavailable")[:160]
            if retry_index >= int(job.max_retries or POSITION_EXIT_MAX_RETRIES):
                job.status = "exhausted"
                job.next_retry_at = now_utc
                read_failure["retry_succeeded"] = False
                job.diagnostics_json = json.dumps(
                    {
                        **read_failure,
                        "block_reason": job.last_block_reason,
                        "exit_cycle_key": job.exit_cycle_key,
                        "owner_user_id": job.owner_user_id,
                        "profile_id": job.profile_id,
                        "profile_key": job.profile_key,
                        "symbol": job.symbol,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                logger.error(
                    "KIS held-position exit retry exhausted job_id=%s profile_id=%s profile_key=%s retry_index=%s max_retries=%s block_reason=%s read_operation=%s http_status=%s",
                    job.id,
                    job.profile_id,
                    job.profile_key,
                    retry_index,
                    job.max_retries,
                    job.last_block_reason,
                    read_failure.get("read_operation"),
                    read_failure.get("http_status"),
                )
            else:
                job.status = "pending"
                job.next_retry_at = now_utc + timedelta(seconds=POSITION_EXIT_RETRY_DELAY_SECONDS)
                read_failure["retry_succeeded"] = False
                job.diagnostics_json = json.dumps(
                    {
                        **read_failure,
                        "block_reason": job.last_block_reason,
                        "retry_scheduled_for": self._retry_datetime_to_kst(job.next_retry_at).isoformat(),
                        "exit_cycle_key": job.exit_cycle_key,
                        "owner_user_id": job.owner_user_id,
                        "profile_id": job.profile_id,
                        "profile_key": job.profile_key,
                        "symbol": job.symbol,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                logger.warning(
                    "KIS held-position exit retry failed; next retry scheduled job_id=%s profile_id=%s profile_key=%s symbol=%s retry_index=%s max_retries=%s retry_scheduled_for=%s read_operation=%s http_status=%s tr_id=%s path=%s",
                    job.id,
                    job.profile_id,
                    job.profile_key,
                    job.symbol,
                    retry_index,
                    job.max_retries,
                    self._retry_datetime_to_kst(job.next_retry_at).isoformat(),
                    read_failure.get("read_operation"),
                    read_failure.get("http_status"),
                    read_failure.get("tr_id"),
                    read_failure.get("path"),
                )
        else:
            reason = str(result.get("block_reason") or result.get("reason") or "exit_retry_no_sell")
            job.last_block_reason = reason[:160]
            job.claimed_at = None
            if reason in {
                "duplicate_open_sell_order",
                "no_exit_candidate",
                "no_exit_trigger",
                "position_not_found",
                "insufficient_holdings",
            }:
                job.status = (
                    "resolved_existing_order"
                    if reason == "duplicate_open_sell_order"
                    else "resolved_hold"
                )
            else:
                job.status = "hard_blocked"
            job.diagnostics_json = json.dumps(
                {
                    "block_reason": job.last_block_reason,
                    "retry_succeeded": job.status in {"resolved_hold", "resolved_existing_order"},
                    "exit_cycle_key": job.exit_cycle_key,
                    "owner_user_id": job.owner_user_id,
                    "profile_id": job.profile_id,
                    "profile_key": job.profile_key,
                    "symbol": result.get("symbol") or job.symbol,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        job.claimed_at = None
        job.updated_at = now_utc
        db.commit()
        logger.info(
            "KIS held-position exit retry completed job_id=%s profile_id=%s profile_key=%s retry_index=%s status=%s block_reason=%s broker_submit_called=%s",
            job.id,
            job.profile_id,
            job.profile_key,
            retry_index,
            job.status,
            job.last_block_reason,
            submit_called,
        )
        return {
            "job_id": job.id,
            "status": job.status,
            "retry_index": retry_index,
            "reason": job.last_block_reason,
            "broker_submit_called": submit_called,
        }

    def _exit_cycle_has_submit_progress(
        self,
        db,
        exit_cycle_key: str,
    ) -> bool:
        attempts = (
            db.query(StrategyLiveAutoExitAttempt)
            .filter(StrategyLiveAutoExitAttempt.exit_cycle_key == exit_cycle_key)
            .all()
        )
        for attempt in attempts:
            if str(attempt.status or "").lower() in POSITION_EXIT_SUBMITTED_ATTEMPT_STATUSES:
                return True
            try:
                safety = json.loads(attempt.safety_flags or "{}")
            except (TypeError, ValueError):
                safety = {}
            if isinstance(safety, dict) and safety.get("broker_submit_called") is True:
                return True
            if attempt.related_order_id:
                order = db.query(OrderLog).filter(OrderLog.id == attempt.related_order_id).first()
                if order and str(order.internal_status or "").upper() in POSITION_EXIT_SUBMITTED_ORDER_STATUSES:
                    return True
        return False

    def _account_snapshot_retry_result(
        self,
        *,
        slot: str,
        now_kst: datetime,
        profile_key: str,
        profile_id: int | None,
        error: AccountSnapshotReadError,
        attempt: int,
        retry_started_at: datetime,
    ) -> dict[str, Any]:
        retryable = retryable_kis_account_snapshot_error(error)
        diagnostics = account_snapshot_failure_diagnostics(
            error,
            attempt=attempt,
            retryable=retryable,
            now=self.retry_now_provider(),
        )
        logger.info('kis_account_snapshot_attempt scope=admin %s', json.dumps(diagnostics, ensure_ascii=False))
        if retryable and attempt < ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS:
            if attempt == 1:
                accepted = self._schedule_admin_account_snapshot_retry(
                    slot=slot,
                    trading_date=now_kst.date().isoformat(),
                    profile_key=profile_key,
                    profile_id=profile_id,
                    retry_started_at=retry_started_at,
                )
                if not accepted:
                    retryable = False
                    diagnostics['retryable'] = False
            if retryable:
                logger.warning(
                    'kis account snapshot retry scheduled scope=admin provider=kis market=KR profile_id=%s profile_key=%s slot=%s attempt=%s max_attempts=%s retry_in_seconds=%s retryable=true failure_stage=account_snapshot exception_type=%s',
                    profile_id,
                    profile_key,
                    slot,
                    attempt,
                    ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                    account_snapshot_retry_delay(attempt),
                    diagnostics['exception_type'],
                )
                return {
                    'scheduler': self.__class__.__name__,
                    'status': 'retry_pending',
                    'result': 'retry_pending',
                    'reason': f'account_snapshot_retry_pending_{attempt}_of_{ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS}',
                    'profile_id': profile_id,
                    'profile_key': profile_key,
                    'slot': slot,
                    'retry_policy': 'kis_account_snapshot',
                    'attempts': attempt,
                    'max_attempts': ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                    **diagnostics,
                    'failure_stage': 'account_snapshot',
                    'real_order_submitted': False,
                    'broker_submit_called': False,
                }
        reason = (
            'account_snapshot_retry_exhausted'
            if attempt >= ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS and retryable
            else 'account_snapshot_unavailable'
        )
        event_name = (
            'kis account snapshot retry exhausted'
            if retryable and attempt >= ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS
            else 'kis account snapshot failed without retry'
        )
        logger.error(
            '%s scope=admin provider=kis market=KR profile_id=%s profile_key=%s slot=%s attempts=%s max_attempts=%s retry_delay_seconds=%s retryable=%s failure_stage=account_snapshot final_failure_stage=account_snapshot exception_type=%s',
            event_name,
            profile_id,
            profile_key,
            slot,
            attempt,
            ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
            account_snapshot_retry_delay(attempt),
            retryable,
            diagnostics['exception_type'],
        )
        return {
            'scheduler': self.__class__.__name__,
            'status': 'failed',
            'result': 'failed',
            'reason': reason,
            'profile_id': profile_id,
            'profile_key': profile_key,
            'slot': slot,
            **diagnostics,
            'real_order_submitted': False,
            'broker_submit_called': False,
        }

    def _schedule_admin_account_snapshot_retry(
        self,
        *,
        slot: str,
        trading_date: str,
        profile_key: str,
        profile_id: int | None,
        retry_started_at: datetime,
    ) -> bool:
        state = {'attempt': 2}

        def retry_callback() -> int | None:
            attempt = int(state['attempt'])
            try:
                retry_service = (
                    self.retry_service_factory()
                    if self.retry_service_factory is not None
                    else self._new_account_snapshot_retry_service()
                )
                retry_now = retry_service.retry_now_provider()
                from app.services.scheduler_task_supervisor import check_scheduler_task_active
                check_scheduler_task_active()
                result = retry_service._run_automation_tick(
                    slot,
                    retry_now,
                    True,
                    retry_attempt=attempt,
                    retry_started_at=retry_started_at,
                    expected_profile_key=profile_key,
                    expected_profile_id=profile_id,
                )
            except Exception as exc:
                logger.error(
                    'kis account snapshot retry worker failed scope=admin provider=kis market=KR profile_id=%s profile_key=%s slot=%s attempt=%s max_attempts=%s exception_type=%s',
                    profile_id,
                    profile_key,
                    slot,
                    attempt,
                    ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                    type(exc).__name__,
                )
                from app.services.scheduler_task_supervisor import SchedulerTaskExpired
                self._slot_dispatcher.finish_retry(
                    account='admin', provider='kis', profile_id=profile_id,
                    trading_date=trading_date, slot=slot, now=self.retry_now_provider(),
                    result={'result': 'failed', 'reason': str(exc) if isinstance(exc, SchedulerTaskExpired)
                            else 'account_snapshot_retry_worker_failed'},
                )
                return None
            self._slot_dispatcher.finish_retry(
                account='admin', provider='kis', profile_id=profile_id,
                trading_date=trading_date, slot=slot, result=result, now=self.retry_now_provider(),
            )
            if (
                isinstance(result, dict)
                and result.get('status') == 'retry_pending'
                and attempt < ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS
            ):
                state['attempt'] = attempt + 1
                return account_snapshot_retry_delay(attempt)
            if (
                isinstance(result, dict)
                and result.get('status') != 'failed'
                and result.get('status') != 'skipped'
                and result.get('result') != 'failed'
            ):
                logger.info('kis_account_snapshot_attempt scope=admin %s', json.dumps({
                    **account_snapshot_retry_timing(attempt=attempt, now=retry_now, retry_pending=False),
                    'outcome': 'success', 'failure_stage': None, 'http_status': None,
                    'msg_cd': None, 'final_failure_reason': None,
                }, ensure_ascii=False))
                logger.info(
                    'kis account snapshot retry recovered scope=admin provider=kis market=KR profile_id=%s profile_key=%s slot=%s attempt=%s max_attempts=%s',
                    profile_id,
                    profile_key,
                    slot,
                    attempt,
                    ACCOUNT_SNAPSHOT_RETRY_MAX_ATTEMPTS,
                )
            return None

        retry_key = (
            'admin',
            profile_id if profile_id is not None else profile_key,
            trading_date,
            slot,
        )
        return bool(
            self.retry_scheduler(
                retry_key,
                retry_callback,
                delay_seconds=account_snapshot_retry_delay(1),
            )
        )

    def _new_account_snapshot_retry_service(self):
        retry_service = AutomationSchedulerService(
            retry_scheduler=self.retry_scheduler,
            retry_now_provider=self.retry_now_provider,
        )
        retry_service.runtime_settings = self.runtime_settings
        retry_service.automation_profiles = self.automation_profiles
        return retry_service

    def _manage_portfolio_first(
        self,
        db,
        *,
        slot: str,
        now: datetime,
        account_snapshot: dict[str, Any],
    ) -> dict[str, Any] | None:
        service = self._profile_buy_scheduler_service(db)
        positions = account_snapshot.get('positions') or []
        held_positions = [
            item
            for item in (positions if isinstance(positions, list) else [])
            if isinstance(item, dict)
            and float(item.get('qty') or item.get('quantity') or item.get('hold_qty') or 0) > 0
        ]
        lifecycle = getattr(service, "lifecycle_service", None)
        if lifecycle is not None and db.query(PositionLifecycle).filter(
            PositionLifecycle.owner_user_id == getattr(getattr(service, 'client', None), 'user_id', None),
            PositionLifecycle.status.in_(["open", "closing"])
        ).count():
            result = lifecycle.run_management_once(
                db,
                execute=False,
                trigger_source="automation_scheduler",
                scheduler_slot=slot,
                now=now,
                positions_snapshot=positions,
            )
        else:
            result = {
                'managed_count': 0,
                'items': [],
                'reason': 'no_open_lifecycle',
            }
        return {
            **(result or {}),
            'broker_positions': held_positions,
            'broker_held_count': len(held_positions),
        }

    @staticmethod
    def _critical_exit(result: dict[str, Any] | None) -> bool:
        return any(
            str(item.get("action") or "").upper() in CRITICAL_EXIT_ACTIONS
            for item in (result or {}).get("items", [])
            if isinstance(item, dict)
        )

def _safe_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _position_exit_held_position_count(positions: Any) -> int:
    if not isinstance(positions, list):
        raise ValueError("kis_position_snapshot_invalid")

    held_count = 0
    for position in positions:
        if not isinstance(position, dict):
            raise ValueError("kis_position_snapshot_invalid")
        symbol = str(
            position.get("symbol") or position.get("pdno") or position.get("code") or ""
        ).strip()
        raw_qty = position.get("qty")
        if raw_qty is None:
            raw_qty = position.get("hldg_qty")
        if not symbol or raw_qty is None:
            raise ValueError("kis_position_snapshot_invalid")
        try:
            quantity = float(str(raw_qty).replace(",", ""))
        except (TypeError, ValueError) as exc:
            raise ValueError("kis_position_snapshot_invalid") from exc
        if not math.isfinite(quantity) or quantity < 0:
            raise ValueError("kis_position_snapshot_invalid")
        if quantity > 0:
            held_count += 1
    return held_count
