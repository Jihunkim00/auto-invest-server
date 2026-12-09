"""Account-owned exit observations from scheduled production reads."""

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock

from app.config import get_settings
from app.db.models import OrderLog, PositionExitCheckEvent, PositionLifecycle, User, UserBrokerCredential, UserTradingSettings
from app.services.kis_persisted_fill_evidence import persisted_kis_fill_evidence
from app.services.kis_snapshot_order_state import broker_order_block
from app.services.market_session_service import MarketSessionService
from app.services.position_exit_check_policy import (
    KST, OBSERVER_POLICY, OBSERVER_TRIGGER, regular_exit_check_due_at, user_position_exit_policy,
)
from app.services.position_exit_checkpoint_service import (
    _digest, _json, _number, _stamp, _symbol, _token, checkpoint_database, enqueue_observer_checks,
)


MAX_OWNERS = 10
MAX_POSITIONS = 64
MAX_SNAPSHOT_AGE_SECONDS = 60
_POSITION_FIELDS = ('symbol', 'quantity', 'available_quantity', 'avg_price', 'current_price',
                    'market_value', 'cost_basis', 'unrealized_pl')
_ORDER_STATES = ('REQUESTED', 'PENDING_SUBMIT', 'SUBMITTED', 'ACCEPTED', 'PENDING',
                 'PARTIALLY_FILLED', 'SYNC_FAILED', 'UNKNOWN_STALE')
_cache = {}
_counts = Counter()
_lock = Lock()


@dataclass(frozen=True)
class ScheduledSnapshot:
    credential_version: str
    environment: str
    fetched_at: datetime
    positions: tuple
    orders_reliable: bool
    order_block: str | None


def observation_owners(settings=None):
    settings = settings or get_settings()
    if getattr(settings, 'kis_exit_observation_mode', None) != 'observe_only':
        return ()
    raw = getattr(settings, 'kis_exit_observation_owner_ids', '')
    values = [part.strip() for part in raw.split(',')]
    if len(values) > MAX_OWNERS or any(not re.fullmatch(r'[1-9][0-9]{0,15}', part) for part in values):
        return ()
    return tuple(sorted({int(part) for part in values}))


def observer_status():
    with _lock:
        return {'configured_owner_ids': observation_owners(),
                'additional_broker_read_budget': 0, 'snapshot_max_age_seconds': MAX_SNAPSHOT_AGE_SECONDS,
                'counts': dict(_counts)}


def observation_credential_version(credential):
    return _digest([credential.id, credential.encryption_version, credential.encrypted_payload])


def _count(reason, count=1):
    with _lock:
        _counts[reason] += count


def invalidate_scheduled_snapshot(db, owner):
    if owner in observation_owners():
        key = (checkpoint_database(db), owner)
        with _lock:
            _cache.pop(key, None)


def capture_scheduled_snapshot(db, owner, snapshot, credential_version, balance_received_at, *,
                               received_at=None):
    """Store only normalized research inputs from a successful scheduled account read."""
    if owner not in observation_owners():
        return
    database = checkpoint_database(db)
    age = ((received_at or datetime.now(UTC)) - balance_received_at).total_seconds()
    positions = snapshot.get('positions')
    if (not database or snapshot.get('positions_reliable') is not True
            or snapshot.get('connected') is not True or snapshot.get('owner_user_id') != owner
            or snapshot.get('broker_account_id') != f'user:{owner}:kis:KR'
            or snapshot.get('provider') != 'kis' or snapshot.get('market') != 'KR'
            or snapshot.get('environment') != 'live' or not 0 <= age <= MAX_SNAPSHOT_AGE_SECONDS
            or not isinstance(positions, list) or len(positions) > MAX_POSITIONS):
        invalidate_scheduled_snapshot(db, owner)
        _count('snapshot_rejected')
        return
    normalized = tuple({key: value for key in _POSITION_FIELDS
                        if isinstance(value := item.get(key), (str, int, float))}
                       for item in positions if isinstance(item, dict))
    if len(normalized) != len(positions):
        invalidate_scheduled_snapshot(db, owner)
        _count('snapshot_rejected')
        return
    block = broker_order_block(snapshot)
    value = ScheduledSnapshot(credential_version, snapshot['environment'], balance_received_at, normalized,
                              snapshot.get('open_orders_reliable') is True,
                              block.get('reason') if block else None)
    with _lock:
        key = (database, owner)
        previous = _cache.get(key)
        if previous and previous.fetched_at > balance_received_at:
            return
        _cache.pop(key, None)
        if len(_cache) >= MAX_OWNERS:
            _cache.pop(next(iter(_cache)))
        _cache[key] = value
        _counts['snapshot_captured'] += 1


class UserExitObserver:
    def __init__(self, session_factory, profiles, *, session_service=None):
        self.session_factory = session_factory
        self.profiles = profiles
        self.sessions = session_service or MarketSessionService()

    def run_once(self, now, owners):
        owners = tuple(owner for owner in observation_owners() if owner in owners)
        if not owners:
            return
        day = now.astimezone(KST).date()
        bounds = self._session_bounds(day)
        if not bounds or not bounds[0] <= now < bounds[1]:
            return
        start, close = bounds
        rows = []
        with self.session_factory() as db:
            database = checkpoint_database(db)
            if not database:
                return
            for owner in owners:
                rows.extend(self._account(db, database, owner, now, start, close))
        for index in range(0, len(rows), 32):
            batch = rows[index:index + 32]
            if enqueue_observer_checks(database, batch):
                _count('checkpoint_candidates_queued', len(batch))
            else:
                _count('checkpoint_candidates_deferred', len(batch))

    def _session_bounds(self, day):
        session = self.sessions.get_session('KR')
        hours = self.sessions.calendar_service.krx_observation_hours(day, session.regular_open, session.regular_close)
        return tuple(datetime.combine(day, clock, KST) for clock in hours) if hours else None

    def _next_due(self, entry, now, start, close):
        due = regular_exit_check_due_at(entry, now, start)
        if due < close:
            return due
        day = self.sessions.get_next_valid_trading_date('KR', start)
        bounds = self._session_bounds(day)
        return bounds[0] if bounds else None

    def _account(self, db, database, owner, now, start, close):
        user = db.get(User, owner)
        settings = db.query(UserTradingSettings).filter_by(user_id=owner).one_or_none()
        if (not user or not user.enabled or user.role != 'user' or not settings
                or not (settings.enabled and settings.auto_trading_enabled)
                or settings.auto_trading_provider != 'kis' or settings.trading_mode != 'live' or settings.kill_switch):
            _count('account_disabled_or_out_of_scope')
            return []
        credential = db.query(UserBrokerCredential).filter_by(user_id=owner, provider='kis', environment='live').one_or_none()
        if not credential or not credential.encrypted_payload:
            _count('account_credential_unavailable')
            return []
        schedule = self.profiles.selected_owned_profile_schedule(db, owner_user_id=owner, now=now)
        profile = (schedule or {}).get('profile') or {}
        if ((schedule or {}).get('status') != 'active' or profile.get('owner_user_id') != owner
                or profile.get('provider') != 'kis' or profile.get('market') != 'KR'
                or profile.get('enabled') is not True or profile.get('custom_status') != 'active'):
            _count('account_profile_inactive')
            return []

        scope = f'user:{owner}'
        with _lock:
            snapshot = _cache.get((database, owner))
        if snapshot and snapshot.credential_version != observation_credential_version(credential):
            snapshot = None
        positions = (db.query(PositionLifecycle, OrderLog).join(OrderLog, OrderLog.id == PositionLifecycle.entry_order_id)
                     .filter(PositionLifecycle.owner_user_id == owner, PositionLifecycle.status.in_(('open', 'closing')),
                             OrderLog.owner_user_id == owner, OrderLog.broker == 'kis',
                             OrderLog.market == 'KR', OrderLog.side == 'buy')
                     .order_by(PositionLifecycle.id).limit(MAX_POSITIONS + 1).all())
        if len(positions) > MAX_POSITIONS:
            _count('position_capacity_exhausted')
            return []
        symbols = Counter(position.symbol for position, _ in positions)
        result = []
        for position, order in positions:
            if not _symbol(position.symbol) or order.symbol != position.symbol:
                _count('position_scope_unverified')
                continue
            event = self._position(db, scope, settings, profile, position, order, snapshot, symbols,
                                   now, start, close)
            if event:
                result.append(event)
        return result

    def _position(self, db, scope, settings, profile, position, order, snapshot, symbols, now, start, close):
        owner = settings.user_id
        profile_id = profile['id']
        common = db.query(PositionExitCheckEvent).filter_by(
            account_scope=scope, owner_user_id=owner, lifecycle_id=position.id, environment='live')
        complete = (common.filter_by(trigger=OBSERVER_TRIGGER, profile_id=profile_id)
                    .filter(PositionExitCheckEvent.decision.in_(
                        ('would_hold', 'would_sell_stop_loss', 'would_sell_take_profit')))
                    .order_by(PositionExitCheckEvent.evaluation_completed_at.desc()).first())
        entry, source = _entry_anchor(position, order)
        if entry and entry > now:
            entry, source = None, None
        previous = _aware(complete.evaluation_completed_at) if complete else None
        due = regular_exit_check_due_at(entry, previous, start) if entry else start
        if now < due:
            return None

        recent = (common.filter(PositionExitCheckEvent.trigger != OBSERVER_TRIGGER,
                                PositionExitCheckEvent.profile_id == profile_id,
                                PositionExitCheckEvent.evaluation_started_at >= _stamp(due),
                                PositionExitCheckEvent.evaluation_started_at <= _stamp(now))
                  .order_by(PositionExitCheckEvent.evaluation_started_at.desc()).first())
        age = (now - snapshot.fetched_at).total_seconds() if snapshot else None
        matches = [item for item in snapshot.positions if item.get('symbol') == position.symbol] if snapshot else []
        item = matches[0] if len(matches) == 1 else {}
        reasons, diagnostics = user_position_exit_policy(item, profile)
        decision, reason = 'unavailable', 'account_snapshot_unavailable'
        if not entry:
            reason = 'entry_anchor_unavailable'
        elif symbols[position.symbol] != 1 or len(matches) > 1:
            reason = 'position_scope_ambiguous'
        elif (position.status == 'closing' or db.query(OrderLog.id).filter(
                OrderLog.owner_user_id == owner, OrderLog.broker == 'kis', OrderLog.market == 'KR',
                OrderLog.symbol == position.symbol, OrderLog.side == 'sell',
                OrderLog.internal_status.in_(_ORDER_STATES)).first()):
            decision, reason = 'would_skip', 'pending_production_sell'
        elif not snapshot:
            pass
        elif not 0 <= age <= MAX_SNAPSHOT_AGE_SECONDS or snapshot.fetched_at < due:
            reason = 'scheduled_snapshot_stale_or_before_due'
        elif not item or not (_number(item.get('quantity')) or 0) > 0:
            reason = 'position_not_confirmed_in_snapshot'
        elif not snapshot.orders_reliable:
            reason = 'open_orders_unavailable'
        elif snapshot.order_block:
            decision, reason = 'would_skip', snapshot.order_block
        elif not (_number(item.get('current_price')) or 0) > 0:
            reason = 'observed_price_unavailable'
        elif diagnostics['pl_input_warning']:
            reason = 'cost_basis_unavailable'
        elif 'stop_loss_triggered' in reasons:
            decision, reason = 'would_sell_stop_loss', 'stop_loss_triggered'
        elif 'take_profit_triggered' in reasons:
            decision, reason = 'would_sell_take_profit', 'take_profit_triggered'
        else:
            decision, reason = 'would_hold', 'no_exit_condition'

        advance = decision not in {'unavailable', 'would_skip'}
        event_id = _digest([scope, OBSERVER_POLICY, profile_id, position.id, _stamp(due),
                            'completed' if advance else [decision, reason]])
        if db.get(PositionExitCheckEvent, event_id) is not None:
            return None
        next_due = self._next_due(entry, now, start, close) if advance else due
        stop, take = diagnostics['stop_loss_threshold_pct'], diagnostics['take_profit_threshold_pct']
        base = _number(item.get('avg_price'))
        reference = {'id': recent.id, 'decision': recent.decision, 'trigger': recent.trigger,
                     'slot': recent.scheduler_slot, 'attempt': recent.attempt} if recent else None
        evidence = {
            'observation': {
                'mode': 'observe_only', 'kind': 'hypothetical_decision_on_observed_snapshot',
                'advances_observer_due': advance, 'additional_broker_reads': 0, 'broker_read_budget': 0,
                'skipped': not advance, 'skip_reason': reason if not advance else None,
                'snapshot_reused': advance, 'snapshot_age_seconds': age,
                'snapshot_fetched_at': _stamp(snapshot.fetched_at) if snapshot else None,
                'snapshot_source': 'user_scheduled_balance' if snapshot else None,
                'price_freshness_basis': 'balance_receipt_time' if snapshot else None,
                'production_reference': reference,
                'account_settings': {'enabled': True, 'auto_trading_enabled': True, 'provider': 'kis',
                                     'trading_mode': 'live', 'kill_switch': False,
                                     'live_trading_enabled': bool(settings.live_trading_enabled),
                                     'auto_live_confirmed': settings.auto_live_confirmed_at is not None},
            },
            'position': {'quantity': _number(item.get('quantity')), 'entry_price': base,
                         'entry_at': _stamp(entry), 'entry_time_source': source,
                         'observed_price': _number(item.get('current_price')),
                         'cost_basis': diagnostics['cost_basis'],
                         'unrealized_return_fraction': diagnostics['unrealized_pl_pct']},
            'price': {'source': 'user_scheduled_balance' if item else None, 'event_at': None,
                      'received_at': _stamp(snapshot.fetched_at) if item else None, 'event_time_verified': False},
            'thresholds': {'source': diagnostics['threshold_source'], 'stop_loss_pct': -stop,
                           'take_profit_pct': take, 'stop_price': base * (1 - stop / 100) if base else None,
                           'take_profit_price': base * (1 + take / 100) if base else None,
                           'lifecycle_before_evaluation': {'stop_loss_raw': _number(position.stop_loss_threshold_pct),
                                                           'take_profit_raw': _number(position.take_profit_threshold_pct)},
                           'active_profile': {'stop_loss_pct': _number(diagnostics['profile_stop_loss_pct']),
                                              'take_profit_pct': _number(diagnostics['profile_take_profit_pct'])}},
            'execution': {'authority': 'none', 'status': 'not_submitted', 'order_submitted': False, 'fill': None},
            'reliability': {'account_snapshot': None if snapshot is None else 0 <= age <= MAX_SNAPSHOT_AGE_SECONDS,
                            'open_orders': snapshot.orders_reliable if snapshot else None, 'quote': advance},
            'decision_advances_regular_due': False, 'primary_reason': _token(reason),
            'missing_data_reasons': ['price_event_time_unavailable'] + (
                [reason, 'no_optional_broker_read_budget'] if decision == 'unavailable' else []),
            'coverage': 'position_observation',
        }
        return {'id': event_id, 'account_scope': scope, 'owner_user_id': owner, 'profile_id': profile_id,
                'profile_snapshot_version': _digest([_stamp(profile.get('updated_at')), stop, take]),
                'broker': 'kis', 'environment': 'live', 'symbol': position.symbol, 'lifecycle_id': position.id,
                'entry_order_id': order.id, 'exit_order_id': None, 'trade_run_id': None,
                'observation_key': event_id, 'parent_operation_id': _digest([scope, profile_id, _stamp(due)]),
                'trigger': OBSERVER_TRIGGER, 'policy_version': OBSERVER_POLICY, 'scheduled_due_at': _stamp(due),
                'evaluation_started_at': _stamp(now), 'decision_at': _stamp(now) if advance else None,
                'evaluation_completed_at': _stamp(now), 'persisted_at': _stamp(datetime.now(UTC)),
                'next_due_at': _stamp(next_due), 'decision': decision, 'evidence_json': _json(evidence)}


def _aware(value):
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def _entry_anchor(position, order):
    if order.internal_status not in {'FILLED', 'PARTIALLY_FILLED'}:
        return None, None
    try:
        request = json.loads(order.request_payload or '{}')
        sync = json.loads(order.last_sync_payload or '{}')
    except (ValueError, TypeError):
        return None, None
    if (not isinstance(request, dict) or request.get('paper') is True
            or any(request.get(key) not in (None, 'live') for key in ('credential_environment', 'environment'))
            or request.get('broker_account_id') not in (None, f'user:{order.owner_user_id}:kis:KR')):
        return None, None
    if isinstance(sync, dict):
        fill = persisted_kis_fill_evidence(order, sync, 'live')
        if fill and fill.get('filled_at'):
            return fill['filled_at'], 'kis_execution_evidence'
    recorded = _aware(order.filled_at or position.opened_at)
    submitted = _aware(order.submitted_at or order.created_at)
    if recorded and submitted and recorded >= submitted:
        return recorded, 'recorded_fill_time_fallback' if order.filled_at else 'lifecycle_time_fallback'
    return None, None
