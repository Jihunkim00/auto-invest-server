from __future__ import annotations

from app.services.scheduler_task_supervisor import SchedulerTaskExpired, check_scheduler_buy_allowed, check_scheduler_watchlist_ready, scheduler_now

import json
import time
from datetime import UTC, datetime
from typing import Any, Callable

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.brokers.kis_balance_coordination import balance_request_source
from app.core.enums import InternalOrderStatus
from app.core.automation_mode import automation_mode_authority
from app.services.automation_execution_authority_service import (
    AutomationExecutionAuthorityService,
)
from app.services.account_snapshot_retry import kis_exit_read_failure_diagnostics
from app.db.models import OrderLog, StrategyProfile
from app.services.account_trading_limit_service import AccountTradingLimitError, AccountTradingLimitService
from app.services.kis_order_account_scope import (
    KisOrderAccountScope, order_matches_account, position_sell_block_reason, resolve_order_account_scope,
)
from app.services.kis_manual_order_service import KisManualOrderSubmitRequest
from app.services.kis_order_validation_service import (
    KisOrderValidationRequest,
    record_kis_order_validation,
)
from app.services.kis_payload_sanitizer import sanitize_kis_payload
from app.services.automation_run_diagnostics import observe_gate, record_gate


class KisAutomationExecutionCore:
    POSSIBLE_ORDER_MAX_AGE_SECONDS = 10.0
    HARD_MAX_POSITIONS = 1

    OPEN_ORDER_INTERNAL_STATUSES = {
        InternalOrderStatus.REQUESTED.value,
        InternalOrderStatus.SUBMITTED.value,
        InternalOrderStatus.ACCEPTED.value,
        InternalOrderStatus.PENDING.value,
        InternalOrderStatus.PARTIALLY_FILLED.value,
        InternalOrderStatus.UNKNOWN_STALE.value,
        InternalOrderStatus.SYNC_FAILED.value,
    }

    def __init__(
        self,
        client: Any | None = None,
        *,
        broker: Any | None = None,
        validation_service: Any | None = None,
        order_sync_service: Any | None = None,
        lifecycle_service: Any | None = None,
        runtime_settings: Any | None = None,
        positions_loader: Callable[[Session], list[dict[str, Any]]] | None = None,
        open_orders_loader: Callable[[Session], list[dict[str, Any]]] | None = None,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = client
        self.broker = broker
        self.validation_service = validation_service
        self.order_sync_service = order_sync_service
        self.lifecycle_service = lifecycle_service
        self.runtime_settings = runtime_settings
        self.positions_loader = positions_loader
        self.open_orders_loader = open_orders_loader
        self.now_provider = now_provider or (lambda: datetime.now(UTC))

    def validate_order(
        self,
        db: Session,
        request: KisOrderValidationRequest,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if self.validation_service is None:
            return {
                "validated_for_submission": False,
                "can_submit_later": False,
                "block_reasons": ["kis_validation_service_unavailable"],
                "primary_block_reason": "kis_validation_service_unavailable",
            }

        try:
            try:
                result = self.validation_service.validate(request, now=now)
            except TypeError:
                result = self.validation_service.validate(request)

            payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)

            try:
                payload["validation_id"] = record_kis_order_validation(
                    db,
                    request=request,
                    result=result,
                ).id
            except Exception:
                pass

            return sanitize_kis_payload(payload)

        except Exception as exc:
            reason = str(exc) if isinstance(exc, SchedulerTaskExpired) else 'validation_failed'
            return {
                "validated_for_submission": False,
                "can_submit_later": False,
                "block_reasons": [reason],
                "primary_block_reason": reason,
                "error": _error(exc),
            }

    def submit_manual(
        self,
        db: Session,
        request: KisManualOrderSubmitRequest,
        *,
        manual_order_service: Any,
        now: datetime | None = None,
    ) -> tuple[int, dict[str, Any]]:
        status_code, response = manual_order_service.submit_manual(
            db,
            request,
            now=now or self.now_provider(),
        )

        payload = dict(response or {})
        order_id = _int(payload.get("order_id") or payload.get("order_log_id"))
        order = db.get(OrderLog, order_id) if order_id is not None else None

        if order is not None:
            payload.update(
                {
                    "execution_core": "kis_automation_execution_core",
                    "kis_odno": order.kis_odno or order.broker_order_id,
                    "internal_status": order.internal_status,
                    "lifecycle": self._reconcile_filled_order(
                        db,
                        order,
                        now=now,
                    ),
                }
            )

        return int(status_code), sanitize_kis_payload(payload)

    def submit_market_buy(self, db: Session, **kwargs) -> dict[str, Any]:
        order = kwargs['order']
        if order.internal_status != InternalOrderStatus.REQUESTED.value:
            return {'status': 'sync_required', 'reason': 'order_already_attempted',
                    'submitted': False, 'broker_submit_called': False,
                    'real_order_submitted': False, 'order_id': order.id,
                    'internal_status': order.internal_status}
        try:
            check_scheduler_buy_allowed()
            check_scheduler_watchlist_ready(db, self.now_provider())
            if scheduler_now() is not None:
                kwargs['now'] = scheduler_now()
            with AccountTradingLimitService().buy_execution_claim(
                db, owner_user_id=order.owner_user_id,
            ):
                return self._submit_market_buy_with_claim(db, **kwargs)
        except Exception as exc:
            # The dispatch boundary below changes REQUESTED durably before
            # calling the broker. Never reject an ambiguous/acknowledged POST.
            if order.internal_status != InternalOrderStatus.REQUESTED.value:
                raise
            reason = str(exc) if isinstance(exc, (AccountTradingLimitError, SchedulerTaskExpired)) else 'pre_submit_safety_blocked'
            return self._blocked(db, order, {'allowed': False, 'reason': reason,
                                            'error': _error(exc)})

    def _submit_market_buy_with_claim(
        self,
        db: Session,
        *,
        order: OrderLog,
        symbol: str,
        qty: int,
        submitter: Callable[[], dict[str, Any]] | None = None,
        now: datetime | None = None,
        expected_price: float | None = None,
        max_positions: int = 1,
        max_order_notional_krw: float | None = None,
        min_price_krw: float | None = None,
        max_price_krw: float | None = None,
    ) -> dict[str, Any]:
        authority = self._execution_authority(db)

        if authority.get("automation_mode") == "off":
            return self._blocked(
                db,
                order,
                {
                    "allowed": False,
                    "reason": "automation_mode_off",
                    "automation_mode": "off",
                },
            )

        with balance_request_source('buy_submit_verification'):
            guard = self._buy_jit_guard(
                db,
                order_id=order.id,
                symbol=symbol,
                qty=qty,
                expected_price=expected_price,
                max_positions=max_positions,
                max_order_notional_krw=max_order_notional_krw,
                min_price_krw=min_price_krw,
                max_price_krw=max_price_krw,
                now=now,
            )

        if not guard.get("allowed"):
            return self._blocked(db, order, guard)

        # KIS possible-order API may return a smaller executable quantity
        # than the quantity initially calculated from the fixed budget.
        #
        # Example:
        # planned qty = 8
        # KIS orderable qty = 6
        # effective qty = 6
        effective_qty = int(guard.get("effective_quantity") or qty)

        if effective_qty <= 0:
            return self._blocked(
                db,
                order,
                {
                    "allowed": False,
                    "reason": "possible_order_quantity_unavailable",
                    "possible_order": guard.get("possible_order"),
                },
            )

        # Persist the quantity that will actually be sent to KIS.
        # planned_quantity remains available inside guard for observability.
        order.qty = effective_qty
        order.requested_qty = effective_qty
        order.remaining_qty = effective_qty

        current_price = _number(guard.get("current_price"))

        if current_price is not None and current_price > 0:
            order.notional = current_price * effective_qty

        db.flush()

        if authority.get("automation_mode") == "test":
            return self._simulate_market(
                db,
                order=order,
                side="buy",
                symbol=symbol,
                qty=effective_qty,
                now=now,
                guard=guard,
            )

        if submitter is None and self.broker is None:
            return self._blocked(db, order, {'allowed': False, 'reason': 'broker_unavailable'})

        return self._submit_market(
            db,
            order=order,
            side="buy",
            symbol=symbol,
            qty=effective_qty,
            submitter=submitter or self._broker_buy(symbol, effective_qty),
            now=now,
            guard=guard,
        )

    def submit_market_sell(
        self,
        db: Session,
        *,
        order: OrderLog,
        symbol: str,
        qty: int,
        submitter: Callable[[], dict[str, Any]] | None = None,
        now: datetime | None = None,
        live_only: bool = False,
    ) -> dict[str, Any]:
        authority = self._execution_authority(db)
        mode = authority.get("automation_mode")

        if mode == "off" or (live_only and mode != "live"):
            return self._blocked(
                db,
                order,
                {
                    "allowed": False,
                    "reason": "automation_mode_off" if mode == "off" else "automation_mode_not_live",
                    "automation_mode": mode,
                },
            )

        with balance_request_source('sell_submit_verification'):
            guard = self._sell_jit_guard(db, order_id=order.id, symbol=symbol, qty=qty)

        effective_qty = int(guard.get('effective_quantity') or qty)
        if guard.get('allowed') and effective_qty <= 0:
            guard = {
                **guard,
                'allowed': False,
                'reason': 'insufficient_holdings',
            }
        if guard.get('allowed') and effective_qty != int(qty):
            order.qty = effective_qty
            order.requested_qty = effective_qty
            order.remaining_qty = effective_qty
            db.flush()

        if guard.get("allowed") and mode == "test":
            return self._simulate_market(
                db,
                order=order,
                side="sell",
                symbol=symbol,
                qty=effective_qty,
                now=now,
                guard=guard,
            )

        return (
            self._blocked(db, order, guard)
            if not guard.get("allowed")
            else self._submit_market(
                db,
                order=order,
                side="sell",
                symbol=symbol,
                qty=effective_qty,
                submitter=submitter or self._broker_sell(symbol, effective_qty),
                now=now,
                guard=guard,
                live_exit=live_only,
            )
        )

    def _execution_authority(self, db: Session) -> dict[str, Any]:
        return AutomationExecutionAuthorityService(
            self.runtime_settings
        ).snapshot(db)

        if self.runtime_settings is None:
            try:
                from app.services.runtime_setting_service import (
                    RuntimeSettingService,
                )

                settings = RuntimeSettingService().get_settings_read_only(db)
                return automation_mode_authority(
                    settings.get("automation_mode")
                )
            except Exception:
                return {
                    "automation_mode": "off",
                    "execution_authority": "OFF",
                    "broker_submit_allowed": False,
                    "source_of_truth": "automation_mode",
                    "reason": "automation_mode_unavailable",
                }

        reader = getattr(
            self.runtime_settings,
            "get_automation_execution_authority_read_only",
            None,
        )

        if callable(reader):
            try:
                return dict(reader(db))
            except Exception:
                return {
                    "automation_mode": "off",
                    "execution_authority": "OFF",
                    "broker_submit_allowed": False,
                    "source_of_truth": "automation_mode",
                    "reason": "automation_mode_unavailable",
                }

        try:
            settings = self.runtime_settings.get_settings_read_only(db)

            return automation_mode_authority(
                settings.get("automation_mode")
            )

        except Exception:
            return {
                "automation_mode": "off",
                "execution_authority": "OFF",
                "broker_submit_allowed": False,
                "source_of_truth": "automation_mode",
                "reason": "automation_mode_unavailable",
            }

    def _simulate_market(
        self,
        db: Session,
        *,
        order: OrderLog,
        side: str,
        symbol: str,
        qty: int,
        now: datetime | None,
        guard: dict[str, Any],
    ) -> dict[str, Any]:
        now_utc = _aware_utc(now or self.now_provider())

        fill_price = (
            _number(guard.get("current_price"))
            or _number(getattr(order, "limit_price", None))
            or 0
        )

        simulation_order_id = f"SIM-{side.upper()}-{order.id}"

        order.symbol = order.symbol or symbol
        order.side = order.side or side
        order.qty = order.qty or qty
        order.requested_qty = order.requested_qty or qty
        order.broker_order_id = order.kis_odno = simulation_order_id
        order.broker_status = order.broker_order_status = "simulated_filled"
        order.internal_status = InternalOrderStatus.FILLED.value
        order.submitted_at = now_utc
        order.filled_qty = int(qty)
        order.remaining_qty = 0
        order.avg_fill_price = order.filled_avg_price = fill_price
        order.filled_at = now_utc

        order.response_payload = _json(
            {
                "execution_core": "kis_automation_execution_core",
                "status": "simulated_filled",
                "simulation": True,
                "real_order_submitted": False,
                "broker_submit_called": False,
                "source_metadata": _source_metadata(order),
                "guard": guard,
            }
        )

        db.commit()

        return {
            "status": "filled",
            "submitted": True,
            "simulated": True,
            "real_order_submitted": False,
            "broker_submit_called": False,
            "manual_submit_called": False,
            "order_id": order.id,
            "broker_order_id": simulation_order_id,
            "kis_odno": simulation_order_id,
            "broker_status": "simulated_filled",
            "internal_status": order.internal_status,
            "lifecycle": self._reconcile_filled_order(
                db,
                order,
                now=now_utc,
            ),
            "guard": guard,
        }

    def _broker_buy(
        self,
        symbol: str,
        qty: int,
    ) -> Callable[[], dict[str, Any]]:
        if self.broker is None:
            return lambda: {}

        return lambda: self.broker.submit_market_buy(
            symbol=symbol,
            qty=qty,
        )

    def _broker_sell(
        self,
        symbol: str,
        qty: int,
    ) -> Callable[[], dict[str, Any]]:
        if self.broker is None:
            return lambda: {}

        return lambda: self.broker.submit_market_sell(
            symbol=symbol,
            qty=qty,
        )

    def sync_order(
        self,
        db: Session,
        order_id: int,
    ) -> OrderLog:
        if self.order_sync_service is None:
            raise ValueError("kis_order_sync_service_unavailable")

        order = self.order_sync_service.sync_order(
            db,
            int(order_id),
        )

        self._reconcile_filled_order(
            db,
            order,
            now=self.now_provider(),
        )

        return order

    def _blocked(
        self,
        db: Session,
        order: OrderLog,
        guard: dict[str, Any],
    ) -> dict[str, Any]:
        reason = guard.get("reason") or "execution_core_gate_blocked"
        guard = {**guard, 'block_reason': reason,
                 'requested_order_owner_user_id': order.owner_user_id}

        from app.services.kis_unsubmitted_order_reconciliation_service import record_pre_submit_abort
        record_pre_submit_abort(db, order, reason)

        order.internal_status = (
            InternalOrderStatus.REJECTED_BY_SAFETY_GATE.value
        )

        order.error_message = reason
        order.broker_status = order.broker_order_status = 'not_submitted'

        order.response_payload = _json(
            {
                "execution_core": "kis_automation_execution_core",
                "status": "blocked",
                "reason": reason,
                "order_id": order.id,
                "broker_submit_called": False,
                "real_order_submitted": False,
                "source_metadata": _source_metadata(order),
                "guard": guard,
            }
        )

        db.commit()

        return {
            "status": "blocked",
            "reason": reason,
            "submitted": False,
            "real_order_submitted": False,
            "broker_submit_called": False,
            "manual_submit_called": False,
            "order_id": order.id,
            "internal_status": order.internal_status,
            "guard": guard,
        }

    def _submit_market(
        self,
        db: Session,
        *,
        order: OrderLog,
        side: str,
        symbol: str,
        qty: int,
        submitter: Callable[[], dict[str, Any]],
        now: datetime | None,
        guard: dict[str, Any],
        live_exit: bool = False,
    ) -> dict[str, Any]:
        authority = self._execution_authority(db)

        if authority.get("automation_mode") != "live":
            reason = (
                "automation_mode_off"
                if authority.get("automation_mode") == "off"
                else "automation_mode_not_live"
            )

            return self._blocked(
                db,
                order,
                {
                    "allowed": False,
                    "reason": reason,
                    "automation_mode": authority.get("automation_mode"),
                    "execution_authority": authority.get(
                        "execution_authority"
                    ),
                },
            )

        if live_exit:
            flags = authority.get("legacy_flags") or {}
            if flags.get("dry_run") or flags.get("kill_switch"):
                return self._blocked(db, order, {
                    "allowed": False,
                    "reason": "dry_run_enabled" if flags.get("dry_run") else "kill_switch_enabled",
                })

        now_utc = _aware_utc(now or self.now_provider())

        if side == 'buy' and time.monotonic() - guard.get('possible_order_checked_clock', 0) > self.POSSIBLE_ORDER_MAX_AGE_SECONDS:
            return self._blocked(db, order, {'allowed': False, 'reason': 'possible_order_snapshot_stale'})
        if side == 'buy':
            from app.services.scheduler_task_supervisor import SchedulerTaskExpired
            try:
                check_scheduler_buy_allowed()
                check_scheduler_watchlist_ready(db, self.now_provider())
            except SchedulerTaskExpired as exc:
                return self._blocked(db, order, {'allowed': False, 'reason': str(exc)})
            from app.services.automation_entry_safety import global_buy_block_reason, account_buy_block_reason
            reason = account_buy_block_reason(db, owner_user_id=order.owner_user_id) or global_buy_block_reason(db)
            if reason:
                return self._blocked(db, order, {'allowed': False, 'reason': reason})
            reason = self._scheduler_entry_block_reason(db, order)
            if reason:
                return self._blocked(db, order, {'allowed': False, 'reason': reason})
            record_gate('SUBMIT_SAFETY', actual={'quantity': qty, 'authority': authority},
                        required='fresh possible order, watchlist, current slot and live authority')
        if side == 'buy':
            # A crash or transport timeout after this durable boundary is
            # ambiguous and must be reconciled, never automatically retried.
            order.internal_status = InternalOrderStatus.UNKNOWN_STALE.value
            order.broker_status = order.broker_order_status = 'sync_required'
            order.response_payload = _json({
                'execution_core': 'kis_automation_execution_core',
                'status': 'sync_required', 'reason': 'broker_submit_in_progress',
                'broker_submit_called': True, 'real_order_submitted': False,
                'guard': guard, 'source_metadata': _source_metadata(order),
            })
            db.commit()
            try:
                check_scheduler_buy_allowed()
                check_scheduler_watchlist_ready(db, self.now_provider())
                reason = (account_buy_block_reason(db, owner_user_id=order.owner_user_id)
                          or global_buy_block_reason(db)
                          or self._scheduler_entry_block_reason(db, order))
                if self._execution_authority(db).get('automation_mode') != 'live':
                    reason = 'automation_mode_not_live'
                if time.monotonic() - guard.get('possible_order_checked_clock', 0) > self.POSSIBLE_ORDER_MAX_AGE_SECONDS:
                    reason = 'possible_order_snapshot_stale'
                if reason:
                    return self._blocked(db, order, {'allowed': False, 'reason': reason})
            except Exception as exc:
                reason = str(exc) if isinstance(exc, SchedulerTaskExpired) else 'pre_submit_safety_blocked'
                return self._blocked(db, order, {'allowed': False, 'reason': reason, 'error': _error(exc)})
        try:
            response = submitter()
            if side == 'buy':
                acknowledged = isinstance(response, dict) and bool(_broker_order_id(response))
                record_gate('BROKER_BUY', actual={'symbol': symbol, 'quantity': qty,
                    'broker_acknowledged': acknowledged}, required='broker acknowledgment',
                    status='PASS' if acknowledged else 'FAILED', reason=None if acknowledged else 'broker_order_id_missing')

        except Exception as exc:
            error = _error(exc)

            order.internal_status = InternalOrderStatus.UNKNOWN_STALE.value
            order.broker_status = order.broker_order_status = "sync_required"
            order.error_message = error

            order.response_payload = _json(
                {
                    "execution_core": "kis_automation_execution_core",
                    "status": "sync_required",
                    "error": error,
                    "broker_submit_called": True,
                    "real_order_submitted": False,
                    "source_metadata": _source_metadata(order),
                    "guard": guard,
                }
            )

            db.commit()

            return {
                "status": "sync_required",
                "reason": "broker_submit_sync_required",
                "error": error,
                "submitted": False,
                "real_order_submitted": False,
                "broker_submit_called": True,
                "manual_submit_called": False,
                "order_id": order.id,
                "internal_status": order.internal_status,
                "guard": guard,
            }

        response = response if isinstance(response, dict) else {}

        broker_id = _broker_order_id(response)

        if not broker_id:
            reason = "broker_order_id_missing"

            order.internal_status = InternalOrderStatus.UNKNOWN_STALE.value
            order.broker_status = order.broker_order_status = "sync_required"
            order.error_message = reason

            order.response_payload = _json(
                {
                    "execution_core": "kis_automation_execution_core",
                    "status": "sync_required",
                    "reason": reason,
                    "broker_submit_called": True,
                    "real_order_submitted": False,
                    "source_metadata": _source_metadata(order),
                    "broker_response": response,
                    "guard": guard,
                }
            )

            db.commit()

            return {
                "status": "sync_required",
                "reason": reason,
                "submitted": False,
                "real_order_submitted": False,
                "broker_submit_called": True,
                "manual_submit_called": False,
                "order_id": order.id,
                "internal_status": order.internal_status,
                "guard": guard,
            }

        status = _broker_status(response)
        filled = _filled(status, response)

        order.symbol = order.symbol or symbol
        order.side = order.side or side
        order.qty = order.qty or qty
        order.requested_qty = order.requested_qty or qty

        order.broker_order_id = order.kis_odno = broker_id
        order.broker_status = order.broker_order_status = status

        order.internal_status = (
            InternalOrderStatus.FILLED.value
            if filled
            else InternalOrderStatus.SUBMITTED.value
        )

        order.submitted_at = now_utc

        if filled:
            order.filled_qty = _number(
                response.get("filled_qty")
                or response.get("executed_qty")
                or qty
            )

            fill_price = _number(
                response.get("avg_fill_price")
                or response.get("filled_avg_price")
                or response.get("price")
                or response.get("executed_price")
            )

            if fill_price and fill_price > 0:
                order.avg_fill_price = order.filled_avg_price = fill_price

            order.remaining_qty = 0
            order.filled_at = now_utc

        order.response_payload = _json(
            {
                "execution_core": "kis_automation_execution_core",
                "broker_response": response,
                "source_metadata": _source_metadata(order),
                "guard": guard,
                "real_order_submitted": True,
                "broker_submit_called": True,
            }
        )

        db.commit()

        return {
            "status": "filled" if filled else "submitted",
            "submitted": True,
            "real_order_submitted": True,
            "broker_submit_called": True,
            "manual_submit_called": False,
            "order_id": order.id,
            "broker_order_id": broker_id,
            "kis_odno": order.kis_odno,
            "broker_status": status,
            "internal_status": order.internal_status,
            "broker_response": response,
            "lifecycle": self._reconcile_filled_order(
                db,
                order,
                now=now_utc,
            ),
            "guard": guard,
        }

    def _scheduler_entry_block_reason(self, db, order):
        current = scheduler_now()
        if current is None:
            return None
        from zoneinfo import ZoneInfo
        from app.services.market_session_service import MarketSessionService
        session = MarketSessionService().get_session_status('KR', now=current)
        if session.get('is_market_open') is not True:
            return 'market_session_closed'
        if session.get('is_entry_allowed_now') is not True:
            return 'entry_window_closed'
        payload = json.loads(order.request_payload or '{}')
        key = order.profile_key or payload.get('automation_profile_key')
        profile = db.query(StrategyProfile).filter_by(profile_key=key).populate_existing().first() if key else None
        if profile is None:
            return 'profile_status_not_active'
        from app.services.automation_profile_service import AutomationProfileService
        current_profile = AutomationProfileService().serialize(profile, now=current)
        if current_profile['status'] != 'active':
            return 'profile_status_not_active'
        settings = current_profile['effective_settings']
        cutoff = str((settings.get('entry') or {}).get('no_new_entry_after') or '14:00')
        if current.astimezone(ZoneInfo('Asia/Seoul')).strftime('%H:%M') >= cutoff:
            return 'entry_window_closed'
        from app.services.kis_daily_entry_accounting import daily_entry_counts
        filled, unresolved = daily_entry_counts(
            db, now=current, owner_user_id=order.owner_user_id, exclude_order_id=order.id,
        )
        maximum = min(int(profile.max_trades_per_day or 0),
                      max(1, int((settings.get('entry') or {}).get('max_new_entries_per_day') or 1)))
        if filled >= maximum:
            return 'daily_trade_limit_hit'
        if filled + unresolved >= maximum:
            return 'unresolved_entry_limit_hit'
        return None

    @observe_gate('BROKER_PREFLIGHT', allowed_key='allowed')
    def _buy_jit_guard(
        self,
        db: Session,
        *,
        order_id: int | None,
        symbol: str,
        qty: int,
        expected_price: float | None,
        max_positions: int,
        max_order_notional_krw: float | None,
        min_price_krw: float | None,
        max_price_krw: float | None,
        now: datetime | None,
    ) -> dict[str, Any]:
        if self.client is None:
            return {'allowed': False, 'reason': 'account_exposure_state_unavailable'}

        order = db.get(OrderLog, order_id) if order_id is not None else None
        try:
            if order is None:
                raise AccountTradingLimitError('account_scope_unavailable')
            scope = resolve_order_account_scope(db, order=order, client=self.client)
        except AccountTradingLimitError as exc:
            return {'allowed': False, 'reason': str(exc)}

        try:
            positions = self._positions(db)
            open_orders = self._open_orders(db)

        except Exception as exc:
            return {
                "allowed": False,
                "reason": "account_snapshot_unavailable",
                "error": _error(exc),
            }

        active = [
            item
            for item in positions
            if _position_qty(item) > 0
        ]

        if len(active) >= min(
            max(1, int(max_positions or 1)),
            self.HARD_MAX_POSITIONS,
        ):
            return {
                "allowed": False,
                "reason": "max_positions_reached",
            }

        if any(
            _symbol(item) == str(symbol).strip().upper()
            for item in active
        ):
            return {
                "allowed": False,
                "reason": "position_already_exists",
            }

        duplicate = self._duplicate_guard(
            db, open_orders=open_orders, order=order, scope=scope, symbol=symbol, side='buy',
        )
        if duplicate:
            return duplicate

        price = self._current_price(symbol)

        if not price or price <= 0:
            return {
                "allowed": False,
                "reason": "current_price_unavailable",
            }

        if (
            max_price_krw is not None
            and price > float(max_price_krw)
        ):
            return {
                "allowed": False,
                "reason": "profile_max_price_exceeded",
                "current_price": price,
                "profile_max_price_krw": float(max_price_krw),
            }

        if (
            min_price_krw is not None
            and price < float(min_price_krw)
        ):
            return {
                "allowed": False,
                "reason": "profile_min_price_not_met",
                "current_price": price,
                "profile_min_price_krw": float(min_price_krw),
            }

        possible_clock = time.monotonic()
        possible = self._possible_order(
            symbol,
            price,
        )

        if possible.get("raw_status") != "ok":
            return {
                "allowed": False,
                "reason": "possible_order_unavailable",
                "possible_order": possible,
            }

        queried_at = _parse_datetime(
            possible.get("queried_at")
        )

        if (
            queried_at is None
            or (
                _aware_utc(now or self.now_provider())
                - queried_at
            ).total_seconds()
            > self.POSSIBLE_ORDER_MAX_AGE_SECONDS
        ):
            return {
                "allowed": False,
                "reason": "possible_order_snapshot_stale",
                "possible_order": possible,
            }

        cash = _number(
            possible.get("orderable_cash")
        )

        orderable_qty = _number(
            possible.get("orderable_quantity")
        )

        if cash is None or orderable_qty is None:
            return {
                "allowed": False,
                "reason": "possible_order_unavailable",
                "possible_order": possible,
            }

        planned_qty = int(qty)
        available_qty = int(orderable_qty)

        if planned_qty <= 0:
            return {
                "allowed": False,
                "reason": "possible_order_quantity_unavailable",
                "possible_order": possible,
            }

        if available_qty <= 0:
            return {
                "allowed": False,
                "reason": "possible_order_quantity_unavailable",
                "possible_order": possible,
            }

        # IMPORTANT:
        # Market-order possible quantity returned by KIS is the final
        # executable quantity ceiling.
        #
        # The quantity originally calculated from fixed_budget may be larger.
        #
        # Example:
        # planned_qty = 8
        # available_qty = 6
        # effective_qty = 6
        owner_user_id = order.owner_user_id if order is not None else None
        strategy_budget = _number(max_order_notional_krw)
        profile_pct_cap = None
        strategy_entry_budget = None
        sizing_multiplier = 1.0
        profile = None
        source = _source_metadata(order) if order is not None else {}
        profile_key = (order.profile_key if order is not None else None) or source.get('automation_profile_key') or source.get('profile_key')
        if order is not None and (order.profile_id or profile_key):
            query = db.query(StrategyProfile).populate_existing()
            profile = (query.filter(StrategyProfile.id == order.profile_id).one_or_none()
                       if order.profile_id else query.filter(StrategyProfile.profile_key == profile_key).one_or_none())
            if profile is None and not order.profile_id and profile_key:
                profile = query.filter(StrategyProfile.profile_name == profile_key).one_or_none()
            if profile is None or (owner_user_id is not None and profile.owner_user_id != owner_user_id):
                return {'allowed': False, 'reason': 'account_scope_mismatch'}
            if (str(profile.provider or 'kis').lower() != 'kis'
                    or str(profile.market or 'KR').upper() != 'KR'):
                return {'allowed': False, 'reason': 'account_scope_mismatch'}
            if owner_user_id is None:
                account_owner = AccountTradingLimitService.resolve_account(db)
                if profile.owner_user_id not in {None, account_owner.owner_user_id}:
                    return {'allowed': False, 'reason': 'account_scope_mismatch'}
            from app.services.strategy_profile_service import StrategyProfileService
            from app.services.strategy_risk_budget_service import StrategyRiskBudgetService
            fresh_profile = StrategyProfileService().serialize_profile(profile)
            strategy_budget = _number(fresh_profile.get('max_order_notional_krw'))
            # Recompute compound/percentage/risk sizing with the freshly read
            # positions and balance; UI and preview caps are only advisory.
            balance_reader = getattr(self.client, 'get_account_balance', None)
            if not callable(balance_reader):
                return {'allowed': False, 'reason': 'account_exposure_state_unavailable'}
            try:
                balance = balance_reader()
                if not isinstance(balance, dict):
                    raise AccountTradingLimitError('account_exposure_state_unavailable')
                risk_budget = StrategyRiskBudgetService(
                    position_loader=lambda *_: positions,
                    balance_loader=lambda *_: balance,
                ).calculate(db, profile_name=profile.profile_key or profile.profile_name, symbol=symbol, owner_user_id=owner_user_id, exclude_order_id=order_id)
                if risk_budget['_sizing_mode'] == 'fixed_budget':
                    strategy_entry_budget = risk_budget['_profile_sizing_budget_krw']
                else:
                    profile_pct_cap = risk_budget['_profile_sizing_budget_krw']
                sizing_multiplier = risk_budget['_sizing_multiplier']
            except Exception:
                return {'allowed': False, 'reason': 'account_exposure_state_unavailable'}
        if strategy_budget is None or strategy_budget <= 0:
            return {'allowed': False, 'reason': 'profile_order_cap_unavailable'}
        try:
            limits = AccountTradingLimitService().calculate(
                db, symbol=symbol, positions=positions, owner_user_id=owner_user_id,
                profile_order_cap=strategy_budget, profile_pct_cap=profile_pct_cap,
                strategy_entry_budget_krw=strategy_entry_budget,
                available_cash=cash, risk_sizing_multiplier=sizing_multiplier,
                exclude_order_id=order_id,
            )
        except AccountTradingLimitError as exc:
            return {'allowed': False, 'reason': str(exc)}
        effective_budget = limits['effective_order_cap_krw']
        if limits['reason']:
            return {'allowed': False, 'reason': limits['reason'], 'account_trading_limits': limits}
        effective_qty = min(
            planned_qty,
            available_qty,
            max(0, int(effective_budget / price)),
        )
        if effective_qty <= 0:
            return {
                "allowed": False,
                "reason": "possible_order_quantity_unavailable",
                "possible_order": possible,
                "effective_budget_krw": effective_budget,
            }

        cap = effective_budget

        estimated = price * effective_qty

        if estimated > cash:
            return {
                "allowed": False,
                "reason": "insufficient_cash",
                "possible_order": possible,
            }

        if estimated > cap:
            return {
                "allowed": False,
                "reason": "max_order_notional_exceeded",
                "possible_order": possible,
            }

        return {
            "allowed": True,
            "current_price": price,
            "orderable_cash": cash,
            "strategy_budget_krw": strategy_budget,
            "account_trading_limits": limits,
            "possible_order_checked_clock": possible_clock,
            "effective_budget_krw": effective_budget,
            "orderable_quantity": available_qty,
            "planned_quantity": planned_qty,
            "effective_quantity": effective_qty,
            "quantity_adjusted": effective_qty < planned_qty,
            "possible_order": possible,
            "checks": [
                "latest_account_snapshot",
                "latest_price",
                "possible_order_fresh",
                "cash_only",
                "duplicate_protection",
                "orderable_quantity_reconciled",
            ],
        }

    def _sell_jit_guard(
        self,
        db: Session,
        *,
        order_id: int | None,
        symbol: str,
        qty: int,
    ) -> dict[str, Any]:
        if self.client is None:
            return {'allowed': False, 'reason': 'account_scope_unavailable'}

        order = db.get(OrderLog, order_id) if order_id is not None else None
        try:
            if order is None:
                raise AccountTradingLimitError('account_scope_unavailable')
            scope = resolve_order_account_scope(db, order=order, client=self.client)
        except AccountTradingLimitError as exc:
            return {'allowed': False, 'reason': str(exc)}

        try:
            positions = self._positions(db)
        except Exception as exc:
            return {
                "allowed": False,
                "reason": "positions_unavailable",
                "read_failure": kis_exit_read_failure_diagnostics(
                    exc,
                    read_operation="positions",
                    retry_index=0,
                ),
            }
        try:
            open_orders = self._open_orders(db)
        except Exception as exc:
            return {
                "allowed": False,
                "reason": "open_orders_unavailable",
                "read_failure": kis_exit_read_failure_diagnostics(
                    exc,
                    read_operation="open_orders",
                    retry_index=0,
                ),
            }

        matches = [item for item in positions if _symbol(item) == str(symbol).strip().upper()]
        if len(matches) > 1:
            return {'allowed': False, 'reason': 'position_lifecycle_quantity_mismatch'}
        held = matches[0] if matches else None
        held_qty = int(_position_qty(held)) if held is not None else 0

        if (
            held is None
            or held_qty <= 0
            or int(qty) <= 0
        ):
            return {
                "allowed": False,
                "reason": "insufficient_holdings",
            }

        duplicate = self._duplicate_guard(
            db, open_orders=open_orders, order=order, scope=scope, symbol=symbol, side='sell',
        )
        if duplicate:
            return duplicate
        try:
            position_reason = position_sell_block_reason(
                db, owner_user_id=order.owner_user_id, symbol=symbol, broker_quantity=_position_qty(held),
            )
        except AccountTradingLimitError as exc:
            position_reason = str(exc)
        if position_reason:
            return {'allowed': False, 'reason': position_reason}

        return {
            "allowed": True,
            "held_quantity": held_qty,
            "effective_quantity": min(int(qty), held_qty),
            "quantity_reconciled": min(int(qty), held_qty) != int(qty),
            "checks": [
                "held_position_reconciled",
                "current_broker_quantity",
                "sell_quantity_reconciled",
                "duplicate_protection",
            ],
        }

    def _duplicate_guard(
        self, db: Session, *, open_orders: list[dict[str, Any]], order: OrderLog,
        scope: KisOrderAccountScope, symbol: str, side: str,
    ) -> dict[str, Any] | None:
        reason = 'duplicate_open_order' if side == 'buy' else 'duplicate_open_sell_order'
        diagnostics = {'requested_order_owner_user_id': order.owner_user_id}
        if side == 'buy':
            from app.services.kis_snapshot_order_state import broker_order_block
            block = broker_order_block({'open_orders': open_orders})
            if block:
                return {'allowed': False, **block, 'block_reason': block['reason'], **diagnostics}
        matched_broker = next((item for item in open_orders if _has_open_order([item], symbol, side)), None)
        if matched_broker is not None:
            return {'allowed': False, 'reason': reason, 'block_reason': reason,
                    'duplicate_check_source': 'broker',
                    'broker_order_id_masked': '***' + str(matched_broker.get('broker_order_id') or
                        matched_broker.get('order_id') or matched_broker.get('odno') or '')[-4:],
                    'symbol': symbol, 'side': side, 'order_status': matched_broker.get('status'),
                    'remaining_quantity': matched_broker.get('remaining_quantity'),
                    'matched_order_owner_user_id': order.owner_user_id, **diagnostics}
        try:
            matched = _has_db_open_order(
                db, symbol=symbol, side=side, scope=scope, exclude_order_id=order.id,
            )
        except AccountTradingLimitError as exc:
            return {'allowed': False, 'reason': str(exc), 'block_reason': str(exc),
                    'duplicate_check_source': 'local_db', **diagnostics}
        if matched is not None:
            if matched.internal_status in {'UNKNOWN_STALE', 'SYNC_FAILED'}:
                reason = 'order_status_unverified'
            return {'allowed': False, 'reason': reason, 'block_reason': reason,
                    'duplicate_check_source': 'local_db', 'matched_order_id': matched.id,
                    'order_status': matched.internal_status, 'remaining_quantity': matched.remaining_qty,
                    'matched_order_owner_user_id': matched.owner_user_id, **diagnostics}
        return None

    def _positions(
        self,
        db: Session,
    ) -> list[dict[str, Any]]:
        values = (
            self.positions_loader(db)
            if self.positions_loader is not None
            else self.client.list_positions()
        )

        if not isinstance(values, list) or any(not isinstance(item, dict) for item in values):
            raise ValueError('positions_unavailable')
        return values

    def _open_orders(
        self,
        db: Session,
    ) -> list[dict[str, Any]]:
        values = (
            self.open_orders_loader(db)
            if self.open_orders_loader is not None
            else self.client.list_open_orders()
        )

        if (not isinstance(values, list)
                or any(not isinstance(item, dict) or not _symbol(item) for item in values)):
            raise ValueError('open_orders_unavailable')
        return values

    def _current_price(
        self,
        symbol: str,
    ) -> float | None:
        reader = getattr(
            self.client,
            "get_domestic_stock_price",
            None,
        )

        if not callable(reader):
            return None

        payload = reader(symbol)

        if not isinstance(payload, dict):
            return None

        return _number(
            payload.get("current_price")
            or payload.get("price")
            or payload.get("stck_prpr")
        )

    def _possible_order(
        self,
        symbol: str,
        price: float,
    ) -> dict[str, Any]:
        reader = getattr(
            self.client,
            "get_domestic_possible_order",
            None,
        )

        if not callable(reader):
            return {
                "raw_status": "error",
                "error": "possible_order_provider_unavailable",
            }

        payload = reader(
            symbol=symbol,
            order_type="market",
            order_price=price,
            side="buy",
            market="KR",
        )

        if isinstance(payload, dict):
            return payload

        return {
            "raw_status": "error",
            "error": "possible_order_invalid_response",
        }

    def _reconcile_filled_order(
        self,
        db: Session,
        order: OrderLog,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        if (
            str(order.internal_status or "").upper()
            != InternalOrderStatus.FILLED.value
        ):
            return None

        service = self.lifecycle_service

        if service is None:
            try:
                from app.services.kis_position_lifecycle_service import (
                    KisPositionLifecycleService,
                )

                service = KisPositionLifecycleService(
                    self.client,
                    runtime_settings=self.runtime_settings,
                )

            except Exception:
                return None

        try:
            if str(order.side or "").lower() == "buy":
                method = getattr(
                    service,
                    "sync_filled_buy",
                    None,
                )

                return (
                    method(
                        db,
                        order,
                        now=now,
                    )
                    if callable(method)
                    else None
                )

            if str(order.side or "").lower() == "sell":
                method = getattr(
                    service,
                    "sync_filled_sell",
                    None,
                )

                if not callable(method):
                    return None

                return method(
                    db,
                    order,
                    now=now,
                    positions=(
                        self._positions(db)
                        if self.client is not None
                        else None
                    ),
                )

        except TypeError:
            return method(
                db,
                order,
            )

        except Exception as exc:
            return {
                "closed": False,
                "reason": "lifecycle_reconciliation_failed",
                "error": _error(exc),
            }

        return None



def _broker_order_id(payload: dict[str, Any]) -> str | None:
    for key in (
        "broker_order_id",
        "kis_odno",
        "odno",
        "order_id",
        "ODNO",
    ):
        value = payload.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()

    output = payload.get("output")

    if isinstance(output, dict):
        for key in (
            "broker_order_id",
            "kis_odno",
            "odno",
            "order_id",
            "ODNO",
        ):
            value = output.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()

    return None


def _broker_status(
    payload: dict[str, Any],
) -> str:
    return str(
        payload.get("broker_status")
        or payload.get("broker_order_status")
        or payload.get("status")
        or "submitted"
    ).strip().lower()


def _filled(
    status: str,
    payload: dict[str, Any],
) -> bool:
    return (
        str(status).lower()
        in {
            "filled",
            "executed",
            "완료",
            "체결",
        }
        or payload.get("filled") is True
        or payload.get("is_filled") is True
    )


def _symbol(
    value: dict[str, Any],
) -> str:
    return str(
        value.get("symbol")
        or value.get("pdno")
        or ""
    ).strip().upper()


def _position_qty(
    value: dict[str, Any],
) -> float:
    return (
        _number(
            value.get("qty")
            or value.get("quantity")
            or value.get("hold_qty")
            or value.get("hldg_qty")
        )
        or 0.0
    )


def _has_open_order(
    values: list[dict[str, Any]],
    symbol: str,
    side: str,
) -> bool:
    normalized = str(
        symbol or ""
    ).strip().upper()

    for item in values:
        status = str(item.get('status') or '').upper()
        if status in {'FILLED', 'CANCELED', 'CANCELLED', 'REJECTED', 'EXPIRED', 'INACTIVE'}:
            continue
        if item.get('remaining_quantity') == 0:
            continue
        if _symbol(item) != normalized:
            continue

        item_side = str(
            item.get("side")
            or item.get("order_side")
            or item.get("sll_buy_dvsn_cd_name")
            or ""
        ).lower()

        if (
            not item_side
            or side in item_side
            or (
                side == "buy"
                and "매수" in item_side
            )
            or (
                side == "sell"
                and "매도" in item_side
            )
        ):
            return True

    return False


def _has_db_open_order(
    db: Session,
    *,
    symbol: str,
    side: str,
    scope: KisOrderAccountScope,
    exclude_order_id: int | None = None,
) -> OrderLog | None:
    query = (
        db.query(OrderLog)
        .filter(
            OrderLog.broker == "kis"
        )
        .filter(
            func.upper(OrderLog.symbol)
            == str(symbol or "").strip().upper()
        )
        .filter(
            func.lower(OrderLog.side)
            == str(side or "").strip().lower()
        )
        .filter(
            OrderLog.internal_status.in_(
                sorted(
                    KisAutomationExecutionCore.OPEN_ORDER_INTERNAL_STATUSES
                )
            )
        )
    )

    if exclude_order_id is not None:
        query = query.filter(
            OrderLog.id != int(exclude_order_id)
        )

    for order in query.order_by(OrderLog.id).all():
        if order_matches_account(db, order=order, scope=scope):
            return order
    return None


def _number(
    value: Any,
) -> float | None:
    if (
        value is None
        or (
            isinstance(value, str)
            and not value.strip()
        )
    ):
        return None

    try:
        return float(
            str(value)
            .replace(",", "")
            .strip()
        )

    except (TypeError, ValueError):
        return None


def _int(
    value: Any,
) -> int | None:
    try:
        return (
            int(value)
            if value is not None
            else None
        )

    except (TypeError, ValueError):
        return None


def _parse_datetime(
    value: Any,
) -> datetime | None:
    if isinstance(value, datetime):
        return _aware_utc(value)

    if not value:
        return None

    try:
        return _aware_utc(
            datetime.fromisoformat(
                str(value).replace(
                    "Z",
                    "+00:00",
                )
            )
        )

    except (TypeError, ValueError):
        return None


def _aware_utc(
    value: datetime,
) -> datetime:
    return (
        value.replace(tzinfo=UTC)
        if value.tzinfo is None
        else value.astimezone(UTC)
    )


def _error(
    exc: Exception,
) -> str:
    return (
        f"{exc.__class__.__name__}: {exc}"
    )


def _json(
    value: Any,
) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        default=str,
    )


def _source_metadata(
    order: OrderLog,
) -> dict[str, Any]:
    try:
        payload = json.loads(
            order.request_payload or "{}"
        )

    except (TypeError, ValueError):
        payload = {}

    if not isinstance(payload, dict):
        payload = {}

    keys = (
        "source",
        "source_type",
        "mode",
        "trigger_source",
        "automation_profile",
        "automation_profile_key",
        "profile_key",
        "reservation_id",
        "scheduler_slot",
    )

    return {
        key: payload[key]
        for key in keys
        if key in payload
    }
