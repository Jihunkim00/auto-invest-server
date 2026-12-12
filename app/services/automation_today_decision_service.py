from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.constants import A_TOP5_GPT_MIN_BUY_SCORE
from app.db.models import (
    AutomationProfileAiCandidateResult,
    AutomationProfileBuyReservation,
    AutomationProfileWatchlistItem,
    AutomationProfileWatchlistSnapshot,
    AutomationSchedulerSlot,
    SignalLog,
    OrderLog,
    TradeRunLog,
)
from app.services.automation_profile_service import AutomationProfileService
from app.services.kis_daily_entry_accounting import simulated_order


KST = ZoneInfo('Asia/Seoul')
logger = logging.getLogger(__name__)
SYSTEM_AUTOMATION_RUN_MODES = (
    'automation_scheduler_profile_analysis', 'automation_entry_slot_recovery',
)
_INVALID_SYMBOLS = {'', 'NONE', 'NULL', 'UNKNOWN'}
_ANALYSIS_HOLD_REASONS = {
    'no_gpt_completed_execution_candidate', 'no_completed_gpt_final_candidate',
    'gpt_buy_score_below_threshold',
}


class AutomationTodayDecisionService:
    """Read-only, owner/profile/slot-scoped feed for the home decision card."""

    def __init__(self, *, profiles: AutomationProfileService | None = None) -> None:
        self.profiles = profiles or AutomationProfileService()

    def get_today(
        self,
        db: Session,
        *,
        owner_user_id: int | None = None,
        admin_user_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = _aware_utc(now or datetime.now(UTC))
        from app.services.kis_automatic_order_reconciliation_service import KisAutomaticOrderReconciliationService
        order_reconciliation = KisAutomaticOrderReconciliationService.status(db, owner_user_id=owner_user_id)
        schedule = self._schedule(
            db,
            owner_user_id=owner_user_id,
            admin_user_id=admin_user_id,
            now=current,
        )
        if schedule is None:
            return {
                'trade_date_kst': current.astimezone(KST).date().isoformat(),
                'timezone': 'Asia/Seoul',
                'provider': None,
                'market': None,
                'profile_id': None,
                'profile_key': None,
                'profile_name': None,
                'owner_user_id': owner_user_id,
                'profile_status': None,
                'slots': [],
                'order_reconciliation': order_reconciliation,
            }

        profile = schedule.get('profile') or {}
        timezone = _timezone(schedule.get('timezone'), profile.get('market'))
        local_date = current.astimezone(timezone).date()
        runs = self._runs_for_day(
            db,
            owner_user_id=owner_user_id,
            admin_user_id=admin_user_id,
            start=_local_boundary(local_date, timezone),
            end=_local_boundary(local_date + timedelta(days=1), timezone),
        )
        runs = [run for run in runs if _matches_profile(run, profile)]
        configured_slots = self._slots(schedule)
        decisions = [
            self._decision_for_slot(
                db,
                run=self._run_for_slot(runs, slot, current, timezone),
                profile=profile,
                schedule=schedule,
                slot=slot,
                local_date=local_date,
                now=current,
                admin_user_id=admin_user_id,
            )
            for slot in configured_slots
        ]
        decisions = [self._with_scheduler_outcome(db, decision, profile=profile,
            owner_user_id=owner_user_id, local_date=local_date) for decision in decisions]
        # Keep executions from an earlier schedule separate from today's configuration.
        historical_slots = sorted({
            _run_slot(run) for run in runs
            if _valid_slot(_run_slot(run)) and _run_slot(run) not in configured_slots
            and _profile_context(_json(run.request_payload), _json(run.response_payload))
        })
        history = [self._decision_for_slot(
            db, run=self._run_for_slot(runs, slot, current, timezone),
            profile=profile, schedule=schedule, slot=slot, local_date=local_date,
            now=current, admin_user_id=admin_user_id,
        ) for slot in historical_slots]
        history = [self._with_scheduler_outcome(db, decision, profile=profile,
            owner_user_id=owner_user_id, local_date=local_date) for decision in history]
        shadow_status = None
        if profile.get('provider') == 'kis' and profile.get('id') is not None:
            from app.services.kis_gpt_shadow_service import latest_shadow_slot_status
            key = 'admin' if owner_user_id is None else f'user-{owner_user_id}'
            try:
                with db.begin_nested():
                    shadow_status = latest_shadow_slot_status(db, profile['id'], key, now=current)
            except Exception as exc:
                logger.warning('Home C V3 slot status unavailable type=%s', type(exc).__name__)
        return {
            'trade_date_kst': local_date.isoformat(),
            'timezone': str(schedule.get('timezone') or 'Asia/Seoul'),
            'provider': profile.get('provider'),
            'market': profile.get('market'),
            'profile_id': _int_or_none(profile.get('id')),
            'profile_key': profile.get('profile_key'),
            'profile_name': profile.get('custom_name') or profile.get('display_name'),
            'owner_user_id': (
                profile.get('owner_user_id')
                if owner_user_id is None
                else owner_user_id
            ),
            'profile_status': schedule.get('status'),
            'slots': decisions,
            'execution_history': history,
            'c_v3_shadow': self._latest_shadow(db, profile, current, local_date),
            'shadow_analysis_status': shadow_status,
            'order_reconciliation': order_reconciliation if profile.get('provider') == 'kis' else None,
        }

    @staticmethod
    def _latest_shadow(db, profile, current, local_date):
        if profile.get('provider') != 'kis' or profile.get('id') is None:
            return []
        from app.services.kis_gpt_shadow_service import latest_shadow_results
        from app.services.reversal_quant_v3_service import C_SCORE_VERSION

        fields = (
            'symbol', 'c_score_version', 'legacy_c_score', 'reversal_score_c_v3', 'c_v3_components',
            'reversal_stage_c_v3', 'downtrend_continuation_risk_c_v3', 'chase_risk_c_v3',
            'stop_loss_fit_score_c_v3', 'data_quality_c_v3', 'c_v3_gate_passed', 'c_v3_block_reasons',
            'gpt_buy_score_v2', 'shadow_final_score', 'gpt_v2_status', 'duration_ms', 'failure_reason',
            'effective_stop_loss_pct', 'effective_take_profit_pct',
            'primary_failure_reason', 'all_detected_data_issues', 'quote_timestamp_source',
            'quote_age_seconds', 'quote_future_delta_seconds', 'historical_session_count',
            'historical_30m_count', 'historical_30m_required', 'historical_30m_target',
            'historical_readiness', 'c_input_version', 'historical_data_semantics',
            'runtime_a_rank', 'runtime_a_rank_source', 'gpt_v2_research',
            'current_session_expected_minutes', 'current_session_received_minutes',
            'current_session_missing_minutes', 'current_session_conflicting_duplicates', 'daily_bar_count',
        )
        # A shadow read failure must be isolated from the production Home feed.
        try:
            with db.begin_nested():
                shadow = latest_shadow_results(
                    db, profile['id'], profile.get('owner_user_id'), include_history=False,
                    day_start=datetime.combine(local_date, time.min, KST),
                    day_end=current.astimezone(KST),
                )
        except Exception as exc:
            logger.warning('Home C V3 shadow read failed type=%s', type(exc).__name__)
            return []
        return [{key: row.get(key) for key in fields} for row in shadow['items']
                if row.get('c_score_version') == C_SCORE_VERSION]

    @staticmethod
    def _with_scheduler_outcome(db, decision, *, profile, owner_user_id, local_date):
        decision = {**decision, 'trade_date_kst': local_date.isoformat(),
            'analysis_status': decision.get('status'),
            'analysis_execution_status': decision.get('analysis_execution_status') or decision.get('signal_status'),
            'analysis_reason': decision.get('reason')}
        account = 'admin' if owner_user_id is None else f'user-{owner_user_id}'
        key = f"{account}:{profile.get('provider')}:{local_date.isoformat()}:{decision['scheduler_slot']}"
        row = db.query(AutomationSchedulerSlot).filter_by(
            slot_key=key, profile_id=_int_or_none(profile.get('id')),
        ).first()
        if row is None:
            return decision
        result = {**decision, 'scheduler_status': row.status,
            'execution_reason': row.reason, 'analysis_reason': decision.get('reason'),
            'scheduled_at': _aware_utc(row.scheduled_at).isoformat(),
            'scheduler_finished_at': _aware_utc(row.finished_at).isoformat() if row.finished_at else None}
        # The ledger describes this execution, not a permanent account gate.
        # A later analysis in the same slot supersedes an older failed attempt.
        outcome_at = row.finished_at or row.started_at or row.scheduled_at
        analysis_at = decision.get('created_at')
        if analysis_at and _aware_utc(datetime.fromisoformat(analysis_at.replace('Z', '+00:00'))) > _aware_utc(outcome_at):
            result['scheduler_outcome_applied'] = False
            return result
        result['scheduler_outcome_applied'] = True
        # Read persisted canonical results only. A nested profile_buy is the
        # BUY outcome; outer submission flags can also describe an exit order.
        payload = _json(row.result_json)
        if isinstance(payload.get('items'), list):
            items = [item for item in payload['items'] if isinstance(item, dict)
                     and item.get('user_id') == owner_user_id]
            payload = items[0] if len(items) == 1 else {}
        buy = payload.get('profile_buy')
        buy = buy if isinstance(buy, dict) else payload
        if buy is payload and str(payload.get('action') or payload.get('side') or '').lower() in {'sell', 'would_sell'}:
            buy = {}  # User scheduler exits are not BUY submission evidence.
        for field in ('calendar_gap_risk', 'calendar_gap_candidate_diagnostics',
                      'broker_submit_called', 'real_order_submitted', 'buy_execution_allowed'):
            if field in buy:
                result[field] = buy[field]
        result['execution_status'] = buy.get('status') or buy.get('result')
        if row.status in {'failed', 'blocked', 'retry_pending'}:
            result.update(status=row.status, reason=row.reason)
        # A score gate is an analysis HOLD even if the executor's generic
        # blocked status was used. Keep scores and candidate analysis intact.
        if row.reason in _ANALYSIS_HOLD_REASONS:
            result.update(status='analysis_complete', signal_status='hold', action='hold', reason=row.reason)
        elif row.status == 'HOLD' and decision.get('status') in {'retry_pending', 'no_result'}:
            result.update(status='analysis_complete', signal_status='hold', action='hold', reason=row.reason)
        return result

    def _schedule(
        self,
        db: Session,
        *,
        owner_user_id: int | None,
        admin_user_id: int | None,
        now: datetime,
    ) -> dict[str, Any] | None:
        if owner_user_id is not None:
            return self.profiles.selected_owned_profile_schedule(
                db, owner_user_id=int(owner_user_id), now=now,
            )
        if admin_user_id is not None:
            return self.profiles.selected_profile_schedule(db, now=now)
        return None

    @staticmethod
    def _slots(schedule: dict[str, Any]) -> list[str]:
        values = schedule.get('analysis_times') or []
        return sorted({str(value) for value in values if _valid_slot(value)})

    @staticmethod
    def _runs_for_day(
        db: Session,
        *,
        owner_user_id: int | None,
        admin_user_id: int | None,
        start: datetime,
        end: datetime,
    ) -> list[TradeRunLog]:
        query = db.query(TradeRunLog).filter(
            TradeRunLog.created_at >= start,
            TradeRunLog.created_at < end,
        )
        if owner_user_id is not None:
            query = query.filter(
                TradeRunLog.owner_user_id == int(owner_user_id),
                TradeRunLog.trigger_source == 'user_scheduler',
            )
        elif admin_user_id is not None:
            query = query.filter(
                or_(
                    TradeRunLog.owner_user_id.is_(None),
                    TradeRunLog.owner_user_id == int(admin_user_id),
                ),
                TradeRunLog.trigger_source == 'automation_scheduler',
                TradeRunLog.mode.in_(SYSTEM_AUTOMATION_RUN_MODES),
            )
        else:
            return []
        return query.order_by(
            TradeRunLog.created_at.desc(), TradeRunLog.id.desc()
        ).all()

    def _run_for_slot(
        self,
        runs: list[TradeRunLog],
        slot: str,
        now: datetime,
        timezone: ZoneInfo,
    ) -> TradeRunLog | None:
        exact: list[TradeRunLog] = []
        for run in runs:
            request = _json(run.request_payload)
            response = _json(run.response_payload)
            value = (
                request.get('scheduler_slot')
                or response.get('scheduler_slot')
                or response.get('slot_kst')
            )
            if str(value or '') == slot:
                exact.append(run)
        if exact:
            return exact[0]

        # Legacy Admin rows had no explicit slot. Link them only when the
        # timestamp is close to this profile's slot on the same local date.
        hour, minute = (int(part) for part in slot.split(':', 1))
        target = now.astimezone(timezone).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        candidates = [
            run for run in runs
            if run.trigger_source == 'automation_scheduler'
            and not _run_slot(run)
            and abs(
                (_aware_utc(run.created_at) - target.astimezone(UTC)).total_seconds()
            ) <= 15 * 60
        ]
        return candidates[0] if candidates else None

    def _decision_for_slot(
        self,
        db: Session,
        *,
        run: TradeRunLog | None,
        profile: dict[str, Any],
        schedule: dict[str, Any],
        slot: str,
        local_date: date,
        now: datetime,
        admin_user_id: int | None,
    ) -> dict[str, Any]:
        profile_id = _int_or_none(profile.get('id'))
        owner = _int_or_none(profile.get('owner_user_id'))
        pipeline = self._pipeline_for_slot(
            db,
            profile_id=profile_id,
            owner_user_id=owner,
            admin_user_id=admin_user_id,
            local_date=local_date,
            slot=slot,
            run_id=run.id if run is not None else None,
        )
        base = {
            'scheduler_slot': slot,
            'profile_id': profile_id,
            'profile_key': profile.get('profile_key'),
            'profile_name': profile.get('custom_name') or profile.get('display_name'),
            'owner_user_id': owner,
            **pipeline,
            **self._order_state(db, profile=profile, slot=slot,
                                local_date=local_date, admin_user_id=admin_user_id, run=run),
            'status': (
                'analysis_pending'
                if _slot_future(slot, local_date, now, schedule)
                else 'no_result'
            ),
            'signal_status': None,
            'run_id': None,
            'run_key': None,
            'signal_id': None,
            'symbol': None,
            'symbol_name': None,
            'action': None,
            'final_buy_score': None,
            'final_sell_score': None,
            'confidence': None,
            'reason': None,
            'ai_reason': None,
            'created_at': None,
            'created_at_kst': None,
        }
        if run is None:
            return base

        request = _json(run.request_payload)
        response = _json(run.response_payload)
        context = _profile_context(request, response)
        if (
            profile_id is not None
            and context.get('profile_id') is not None
            and context['profile_id'] != profile_id
        ):
            return base
        profile_key = str(profile.get('profile_key') or '').strip().lower()
        context_key = str(context.get('profile_key') or '').strip().lower()
        if profile_key and context_key and profile_key != context_key:
            return base
        created_at = _aware_utc(run.created_at)
        execution = {
            'signal_status': run.result, 'run_id': run.id, 'run_key': run.run_key,
            'analysis_execution_status': run.result,
            'signal_id': run.signal_id,
            'created_at': created_at.isoformat().replace('+00:00', 'Z'),
            'created_at_kst': created_at.astimezone(KST).isoformat(),
        }
        # Snapshot failures can happen before any watchlist or GPT row exists.
        if (run.mode != 'automation_entry_slot_recovery'
                and str(run.result or '').lower() in {'failed', 'retry_pending', 'blocked'}):
            if not context and pipeline.get('profile_snapshot_id') is None:
                return base
            return {
                **base, **execution, 'status': str(run.result).lower(),
                'action': 'hold', 'reason': response.get('reason') or run.reason,
                **{key: response.get(key) for key in (
                    'failure_stage', 'http_status', 'msg_cd', 'attempts', 'max_attempts',
                    'retry_delay_seconds', 'next_retry_at', 'final_failure_reason',
                )},
            }
        if run.mode == 'automation_entry_slot_recovery':
            created_at = _aware_utc(run.created_at)
            return {
                **base,
                'status': 'retry_pending' if run.result in {'running', 'retry_pending', 'deferred'} else 'blocked',
                'signal_status': run.result,
                'run_id': run.id,
                'run_key': run.run_key,
                'action': 'hold',
                'reason': run.reason,
                'created_at': created_at.isoformat().replace('+00:00', 'Z'),
                'created_at_kst': created_at.astimezone(KST).isoformat(),
                'position_state': response.get('position_state', 'unknown'),
                'buy_execution_allowed': response.get('buy_execution_allowed') is True,
                'broker_submit_called': response.get('broker_submit_called') is True,
                'real_order_submitted': response.get('real_order_submitted') is True,
            }
        # Canonical no-candidate runs use WATCHLIST and may have no snapshot
        # item or GPT rows. Their persisted HOLD is still a completed analysis.
        run_reason = response.get('reason') or run.reason
        if run_reason == 'no_gpt_completed_execution_candidate' and str(run.result or '').lower() == 'hold':
            return {**base, **execution, 'status': 'analysis_complete',
                'signal_status': 'hold', 'action': 'hold', 'ai_decision': 'HOLD',
                'reason': run_reason}
        symbol = _normalize_symbol(
            response.get('returned_symbol')
            or response.get('analyzed_symbol')
            or run.symbol
        )
        if symbol in _INVALID_SYMBOLS:
            # A completed scheduler run may have no executable symbol when the
            # C gate produces no GPT/final candidate. This is not no_result.
            if (pipeline.get('profile_snapshot_id') is None
                    and not pipeline.get('analysis_candidates')):
                return base
            analyses = pipeline.get('analysis_candidates') or []
            completed = next((item for item in analyses
                              if item.get('gpt_analysis_status') == 'completed'), {})
            created_at = _aware_utc(run.created_at)
            return {
                **base,
                'status': 'analysis_complete',
                'analysis_execution_status': run.result,
                'signal_status': run.result,
                'run_id': run.id,
                'run_key': run.run_key,
                'signal_id': run.signal_id,
                'action': 'hold',
                'symbol': completed.get('symbol'),
                'symbol_name': completed.get('symbol_name'),
                'gpt_buy_score': completed.get('gpt_buy_score'),
                'gpt_analysis_status': completed.get('gpt_analysis_status'),
                'final_buy_score': completed.get('final_buy_score'),
                'final_sell_score': completed.get('final_sell_score'),
                'confidence': completed.get('confidence'),
                'ai_reason': completed.get('ai_reason'),
                'reason': (completed.get('block_reason')
                           or (run.reason if run.reason not in {'hold', 'HOLD'} else None)
                           or 'no_completed_gpt_final_candidate'),
                'created_at': created_at.isoformat().replace('+00:00', 'Z'),
                'created_at_kst': created_at.astimezone(KST).isoformat(),
            }
        signal = db.get(SignalLog, run.signal_id) if run.signal_id else None
        if (signal is not None and admin_user_id is None and owner is not None
                and signal.owner_user_id != owner):
            return base
        if (
            signal is not None
            and admin_user_id is not None
            and signal.owner_user_id not in {None, int(admin_user_id)}
        ):
            return base

        snapshot_item = self._snapshot_item(
            db,
            profile_id=profile_id,
            owner_user_id=owner,
            admin_user_id=admin_user_id,
            local_date=local_date,
            slot=slot,
            symbol=symbol,
        )
        # The snapshot is the authoritative profile link for old rows that did
        # not persist profile_id. It also supplies the display-name snapshot.
        if snapshot_item is None:
            return base
        analysis = (
            response.get('analysis')
            if isinstance(response.get('analysis'), dict)
            else {}
        )
        action = (
            signal.action
            if signal is not None
            else response.get('action') or response.get('result')
        )
        reason = signal.reason if signal is not None else response.get('reason')
        created_at = _aware_utc(run.created_at)
        return {
            **base,
            'status': 'result',
            'analysis_execution_status': run.result,
            'ai_decision': 'BUY APPROVED' if str(action or '').lower() in {'buy', 'would_buy'} else str(action or 'hold').upper(),
            'signal_status': signal.signal_status if signal is not None else run.result,
            'run_id': run.id,
            'run_key': run.run_key,
            'signal_id': signal.id if signal is not None else run.signal_id,
            'symbol': symbol,
            'symbol_name': (
                snapshot_item.name
                or response.get('selected_symbol_name')
                or response.get('symbol_name')
            ),
            'action': str(action or 'hold').lower(),
            'final_buy_score': _first(
                signal.final_buy_score if signal is not None else None,
                response.get('final_buy_score'),
                analysis.get('final_buy_score'),
                analysis.get('score'),
            ),
            'final_sell_score': _first(
                signal.final_sell_score if signal is not None else None,
                response.get('final_sell_score'),
                analysis.get('final_sell_score'),
            ),
            'confidence': _first(
                signal.confidence if signal is not None else None,
                response.get('confidence'),
                analysis.get('confidence'),
            ),
            'reason': reason,
            'ai_reason': _first(
                signal.ai_reason if signal is not None else None,
                analysis.get('ai_reason'),
                analysis.get('gpt_reason'),
            ),
            'created_at': created_at.isoformat().replace('+00:00', 'Z'),
            'created_at_kst': created_at.astimezone(KST).isoformat(),
            'quant_rank': snapshot_item.quant_rank,
            'ai_rank': snapshot_item.ai_rank,
            'profile_snapshot_id': snapshot_item.snapshot_id,
        }

    @staticmethod
    def _order_state(db, *, profile, slot, local_date, admin_user_id, run):
        empty = {'order_id': None, 'order_status': 'NOT SUBMITTED',
                 'fill_status': None, 'order_block_reason': None}
        owner = _int_or_none(profile.get('owner_user_id'))
        query = db.query(OrderLog).filter(OrderLog.broker == 'kis', OrderLog.side == 'buy')
        if admin_user_id is not None:
            query = query.filter(or_(OrderLog.owner_user_id.is_(None),
                                     OrderLog.owner_user_id == int(admin_user_id)))
        else:
            query = query.filter(OrderLog.owner_user_id == owner)
        reservations = db.query(AutomationProfileBuyReservation).filter_by(
            profile_key=profile.get('profile_key'), trade_date_kst=local_date.isoformat(),
            scheduler_slot_kst=slot,
        ).all()
        reserved_ids = {row.order_id for row in reservations}
        run_response = _json(run.response_payload) if run is not None else {}
        linked_id = (run.order_id or _int_or_none(run_response.get('order_id'))
                     or _int_or_none((run_response.get('profile_buy') or {}).get('order_id'))) if run is not None else None
        for order in query.order_by(OrderLog.id.desc()).all():
            if str(order.market or 'KR').upper() != 'KR':
                continue
            request = _json(order.request_payload)
            key = order.profile_key or request.get('automation_profile_key') or request.get('profile_key')
            request_profile_id = order.profile_id or _int_or_none((request.get('sizing') or {}).get('profile_id'))
            if key and key != profile.get('profile_key'):
                continue
            if request_profile_id and request_profile_id != profile.get('id'):
                continue
            event = order.submitted_at or order.created_at
            by_slot = ((key == profile.get('profile_key') or request_profile_id == profile.get('id'))
                       and request.get('scheduler_slot') == slot and event is not None
                       and _aware_utc(event).astimezone(KST).date() == local_date)
            if order.id not in reserved_ids and order.id != linked_id and not by_slot:
                continue
            status = str(order.internal_status or '').upper()
            response = _json(order.response_payload)
            fill = float(order.filled_qty or 0)
            display, fill_status = 'SYNC REQUIRED', None
            if simulated_order(order):
                display = 'SIMULATED'
            elif status == 'FILLED':
                display, fill_status = 'FILLED', 'FILLED'
            elif fill > 0:
                display, fill_status = 'PARTIALLY FILLED', status
            elif status in {'UNKNOWN_STALE', 'SYNC_FAILED'}:
                display = 'SYNC REQUIRED'
            elif order.broker_order_id or order.kis_odno:
                display, fill_status = 'BROKER SUBMITTED', status
            elif status == 'REJECTED_BY_SAFETY_GATE' or response.get('broker_submit_called') is False:
                display = 'NOT SUBMITTED'
            return {'order_id': order.id, 'order_status': display,
                    'fill_status': fill_status, 'order_block_reason': order.error_message,
                    'order_internal_status': status}
        return empty

    @staticmethod
    def _pipeline_for_slot(
        db: Session,
        *,
        profile_id: int | None,
        owner_user_id: int | None,
        admin_user_id: int | None,
        local_date: date,
        slot: str,
        run_id: int | None = None,
    ) -> dict[str, Any]:
        empty = {
            'profile_snapshot_id': None,
            'snapshot_source_count': None,
            'snapshot_eligible_count': None,
            'snapshot_selected_count': None,
            'runtime_quant_candidate_count': 0,
            'runtime_quant_top5_symbols': [],
            'gpt_target_symbols': [],
            'gpt_target_count': 0,
            'gpt_completed_symbols': [],
            'gpt_completed_count': 0,
            'gpt_failed_symbols': [],
            'gpt_failed_count': 0,
            'final_candidate_symbols': [],
            'final_candidate_count': 0,
            'final_ranked_top5': [],
            'score_gate_candidates': [],
            'analysis_candidates': [],
            'final_selected_symbol': None,
        }
        if profile_id is None:
            return empty
        snapshot_query = db.query(AutomationProfileWatchlistSnapshot).filter(
            AutomationProfileWatchlistSnapshot.profile_id == int(profile_id),
            AutomationProfileWatchlistSnapshot.snapshot_date == local_date.isoformat(),
            AutomationProfileWatchlistSnapshot.scheduler_slot == str(slot),
        )
        if admin_user_id is not None:
            snapshot_query = snapshot_query.filter(or_(
                AutomationProfileWatchlistSnapshot.owner_user_id.is_(None),
                AutomationProfileWatchlistSnapshot.owner_user_id == int(admin_user_id),
            ))
        elif owner_user_id is None:
            snapshot_query = snapshot_query.filter(
                AutomationProfileWatchlistSnapshot.owner_user_id.is_(None)
            )
        else:
            snapshot_query = snapshot_query.filter(
                AutomationProfileWatchlistSnapshot.owner_user_id == int(owner_user_id)
            )
        snapshot = snapshot_query.order_by(
            AutomationProfileWatchlistSnapshot.id.desc()
        ).first()
        query = db.query(AutomationProfileAiCandidateResult).filter(
            AutomationProfileAiCandidateResult.profile_id == int(profile_id),
            AutomationProfileAiCandidateResult.snapshot_date == local_date.isoformat(),
            AutomationProfileAiCandidateResult.scheduler_slot == str(slot),
        )
        if admin_user_id is not None:
            query = query.filter(or_(
                AutomationProfileAiCandidateResult.owner_user_id.is_(None),
                AutomationProfileAiCandidateResult.owner_user_id == int(admin_user_id),
            ))
        elif owner_user_id is None:
            query = query.filter(
                AutomationProfileAiCandidateResult.owner_user_id.is_(None)
            )
        else:
            query = query.filter(
                AutomationProfileAiCandidateResult.owner_user_id == int(owner_user_id)
            )
        rows = query.order_by(
            AutomationProfileAiCandidateResult.runtime_quant_rank.asc(),
            AutomationProfileAiCandidateResult.id.asc(),
        ).all()
        if run_id is not None:
            rows = [row for row in rows if row.run_id in {None, run_id}]
        if not rows:
            if snapshot is None:
                return empty
            return {
                **empty,
                'profile_snapshot_id': snapshot.id,
                'snapshot_source_count': snapshot.source_count,
                'snapshot_eligible_count': snapshot.eligible_count,
                'snapshot_selected_count': snapshot.selected_count,
            }

        def candidate(row: AutomationProfileAiCandidateResult) -> dict[str, Any]:
            final_score = row.final_buy_score
            try:
                diagnostics = json.loads(row.diagnostics_json or "{}")
            except (TypeError, ValueError):
                diagnostics = {}
            if not isinstance(diagnostics, dict):
                diagnostics = {}
            score_gate = diagnostics.get("candidate_score_gate")
            score_gate = score_gate if isinstance(score_gate, dict) else {}
            rejection = next((item for item in (diagnostics.get('candidate_rejections') or [])
                              if isinstance(item, dict) and item.get('symbol') == row.symbol), {})
            detail = {**rejection, **score_gate}
            gpt_score = _first(detail.get('gpt_buy_score'), row.ai_buy_score)
            reason = detail.get('block_reason') or detail.get('skip_reason')
            if (not reason and row.gpt_used and row.gpt_analysis_status == 'completed'
                    and isinstance(gpt_score, (int, float))
                    and gpt_score < A_TOP5_GPT_MIN_BUY_SCORE):
                reason = 'gpt_buy_score_below_threshold'
            return {
                'symbol': row.symbol,
                'name': row.symbol_name,
                'symbol_name': row.symbol_name,
                'snapshot_rank': row.snapshot_rank,
                'runtime_quant_rank': row.runtime_quant_rank,
                'quant_buy_score': row.runtime_quant_buy_score,
                'quant_sell_score': row.runtime_quant_sell_score,
                'gpt_target_rank': row.gpt_target_rank,
                'gpt_used': bool(row.gpt_used),
                'gpt_analysis_status': row.gpt_analysis_status,
                'ai_buy_score': row.ai_buy_score,
                'ai_sell_score': row.ai_sell_score,
                'confidence': row.confidence,
                'ai_reason': row.ai_reason,
                'final_buy_score': final_score,
                'final_sell_score': row.final_sell_score,
                'final_entry_score': final_score,
                'final_rank': row.final_rank,
                'final_selected': bool(row.final_selected),
                'score': final_score,
                'entry_ready': False,
                'action': 'watch',
                'action_hint': 'watch',
                'quant_c_score': detail.get('quant_c_score'),
                'quant_c_status': score_gate.get('quant_c_status'),
                'quant_c_threshold': score_gate.get('quant_c_threshold'),
                'quant_c_gate_passed': score_gate.get('quant_c_gate_passed'),
                'gpt_buy_score': gpt_score,
                'gpt_analysis_status': score_gate.get('gpt_analysis_status') or row.gpt_analysis_status,
                'gpt_buy_score_threshold': _first(detail.get('gpt_buy_score_threshold'),
                                                 detail.get('required_gpt_buy_score')),
                'gpt_buy_score_gate_passed': score_gate.get('gpt_buy_score_gate_passed'),
                'a_top5_score_gate_passed': score_gate.get('a_top5_score_gate_passed'),
                'a_top5_score_gate_reason': score_gate.get('a_top5_score_gate_reason'),
                'block_reason': reason,
                'candidate_score_gate': score_gate,
            }

        runtime_rows = [row for row in rows if row.runtime_quant_rank is not None]
        target_rows = sorted(
            [row for row in rows if row.gpt_target_rank is not None],
            key=lambda row: (row.gpt_target_rank, row.id),
        )
        completed_rows = [
            row for row in target_rows
            if bool(row.gpt_used)
            and str(row.gpt_analysis_status or '').lower() == 'completed'
            and row.ai_buy_score is not None
            and row.ai_sell_score is not None
        ]
        failed_rows = [row for row in target_rows if row not in completed_rows]
        final_rows = sorted(
            [row for row in rows if row.final_rank is not None],
            key=lambda row: (row.final_rank, row.id),
        )
        snapshot = (
            db.get(AutomationProfileWatchlistSnapshot, int(rows[0].snapshot_id))
            if rows[0].snapshot_id is not None
            else snapshot
        )
        final_items = [candidate(row) for row in final_rows[:5]]
        score_gate_items = [
            item
            for row in rows
            for item in [candidate(row)]
            if item.get('candidate_score_gate')
        ][:5]
        return {
            'profile_snapshot_id': rows[0].snapshot_id,
            'snapshot_source_count': snapshot.source_count if snapshot else None,
            'snapshot_eligible_count': snapshot.eligible_count if snapshot else None,
            'snapshot_selected_count': snapshot.selected_count if snapshot else None,
            'runtime_quant_candidate_count': len(runtime_rows),
            'runtime_quant_top5_symbols': [
                row.symbol for row in sorted(
                    runtime_rows,
                    key=lambda row: (row.runtime_quant_rank, row.id),
                )[:5]
            ],
            'gpt_target_symbols': [row.symbol for row in target_rows],
            'gpt_target_count': len(target_rows),
            'gpt_completed_symbols': [row.symbol for row in completed_rows],
            'gpt_completed_count': len(completed_rows),
            'gpt_failed_symbols': [row.symbol for row in failed_rows],
            'gpt_failed_count': len(failed_rows),
            'final_candidate_symbols': [row.symbol for row in final_rows],
            'final_candidate_count': len(final_rows),
            'final_ranked_top5': final_items,
            'score_gate_candidates': score_gate_items,
            'analysis_candidates': [
                item for row in rows for item in [candidate(row)]
                if row.gpt_used or row.gpt_target_rank is not None
                or item.get('quant_c_score') is not None
            ],
            'final_selected_symbol': next(
                (row.symbol for row in final_rows if row.final_selected),
                final_rows[0].symbol if final_rows else None,
            ),
        }
    @staticmethod
    def _snapshot_item(
        db: Session,
        *,
        profile_id: int | None,
        owner_user_id: int | None,
        admin_user_id: int | None,
        local_date: date,
        slot: str,
        symbol: str,
    ) -> AutomationProfileWatchlistItem | None:
        if profile_id is None:
            return None
        query = (
            db.query(AutomationProfileWatchlistItem)
            .join(
                AutomationProfileWatchlistSnapshot,
                AutomationProfileWatchlistItem.snapshot_id
                == AutomationProfileWatchlistSnapshot.id,
            )
            .filter(
                AutomationProfileWatchlistSnapshot.profile_id == profile_id,
                AutomationProfileWatchlistSnapshot.snapshot_date == local_date.isoformat(),
                AutomationProfileWatchlistSnapshot.scheduler_slot == slot,
                AutomationProfileWatchlistItem.symbol == symbol,
                AutomationProfileWatchlistItem.eligible.is_(True),
            )
        )
        if admin_user_id is not None:
            query = query.filter(
                or_(
                    AutomationProfileWatchlistSnapshot.owner_user_id.is_(None),
                    AutomationProfileWatchlistSnapshot.owner_user_id == int(admin_user_id),
                )
            )
        elif owner_user_id is None:
            query = query.filter(
                AutomationProfileWatchlistSnapshot.owner_user_id.is_(None)
            )
        else:
            query = query.filter(
                AutomationProfileWatchlistSnapshot.owner_user_id == owner_user_id
            )
        return query.first()


def _json(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or '{}')
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _run_slot(run: TradeRunLog) -> str:
    request, response = _json(run.request_payload), _json(run.response_payload)
    return str(request.get('scheduler_slot') or response.get('scheduler_slot')
               or response.get('slot_kst') or '')


def _matches_profile(run: TradeRunLog, profile: dict[str, Any]) -> bool:
    request, response = _json(run.request_payload), _json(run.response_payload)
    context = _profile_context(request, response)
    if context.get('profile_id') is not None and context['profile_id'] != _int_or_none(profile.get('id')):
        return False
    key = str(context.get('profile_key') or '').lower()
    if key and key != str(profile.get('profile_key') or '').lower():
        return False
    return all(
        not payload.get(field) or str(payload[field]).lower() == str(profile.get(field) or '').lower()
        for payload in (request, response) for field in ('provider', 'market')
    )


def _profile_context(*payloads: dict[str, Any]) -> dict[str, Any]:
    for payload in payloads:
        for key in ('profile_context', 'automation_profile', 'candidate'):
            value = payload.get(key)
            if isinstance(value, dict) and (
                _int_or_none(value.get('profile_id'))
                or value.get('automation_profile_id')
            ):
                return {
                    'profile_id': _int_or_none(
                        value.get('profile_id') or value.get('automation_profile_id')
                    ),
                    'profile_key': value.get('profile_key') or value.get(
                        'automation_profile_key'
                    ),
                }
        value = _int_or_none(
            payload.get('profile_id') or payload.get('automation_profile_id')
        )
        if value is not None:
            return {
                'profile_id': value,
                'profile_key': payload.get('profile_key') or payload.get(
                    'automation_profile_key'
                ),
            }
    for payload in payloads:
        if payload.get('profile_key') or payload.get('automation_profile_key'):
            return {
                'profile_id': _int_or_none(
                    payload.get('profile_id') or payload.get('automation_profile_id')
                ),
                'profile_key': payload.get('profile_key') or payload.get(
                    'automation_profile_key'
                ),
            }
    return {}


def _timezone(value: Any, market: Any) -> ZoneInfo:
    name = str(value or '').strip()
    if not name:
        name = (
            'Asia/Seoul'
            if str(market or '').upper() == 'KR'
            else 'America/New_York'
        )
    try:
        return ZoneInfo(name)
    except Exception:
        return KST


def _local_boundary(value: date, timezone: ZoneInfo) -> datetime:
    return datetime.combine(value, time.min, tzinfo=timezone).astimezone(UTC)


def _slot_future(
    slot: str,
    local_date: date,
    now: datetime,
    schedule: dict[str, Any],
) -> bool:
    timezone = _timezone(
        schedule.get('timezone'),
        (schedule.get('profile') or {}).get('market'),
    )
    hour, minute = (int(part) for part in slot.split(':', 1))
    return datetime.combine(
        local_date, time(hour, minute), tzinfo=timezone
    ) > now.astimezone(timezone)


def _valid_slot(value: Any) -> bool:
    try:
        hour, minute = (int(part) for part in str(value).split(':', 1))
        return 0 <= hour <= 23 and 0 <= minute <= 59
    except (TypeError, ValueError):
        return False


def _normalize_symbol(value: Any) -> str:
    return str(value or '').strip().upper()


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _aware_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
