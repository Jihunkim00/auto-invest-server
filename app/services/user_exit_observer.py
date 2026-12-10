"""Account-owned exit observations from scheduled production reads."""

import logging
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock

from app.config import get_settings
from app.db.models import OrderLog, PositionExitCheckEvent, PositionLifecycle, User, UserBrokerCredential, UserTradingSettings
from app.services.kis_snapshot_order_state import broker_order_block
from app.services.market_session_service import MarketSessionService
from app.services.observer_entry_anchor import observer_entry_anchor
from app.services.observer_market_prices import MAX_PRICE_AGE, ObservedPrice, fresh_price, market_price_observations
from app.services.position_exit_check_policy import (
    EXIT_CHECK_INTERVAL_MINUTES, KST, OBSERVER_POLICY, OBSERVER_TRIGGER, STANDARD_COVERAGE_POLICY,
    STANDARD_COVERAGE_TRIGGER, observer_exit_due_at, user_position_exit_policy,
)
from app.services.position_exit_checkpoint_service import (
    _digest, _json, _number, _stamp, _symbol, _token, checkpoint_database, enqueue_observer_checks,
)


MAX_OWNERS = 10
MAX_POSITIONS = 64
MAX_SNAPSHOT_AGE_SECONDS = 60
_INTERVAL = timedelta(minutes=EXIT_CHECK_INTERVAL_MINUTES)
_MAX_DUE_KEYS = 10 * MAX_POSITIONS * 14 * 2
_COMPLETED = ('would_hold', 'would_sell_stop_loss', 'would_sell_take_profit')
_POSITION_FIELDS = ('symbol', 'quantity', 'available_quantity', 'avg_price', 'current_price',
                    'market_value', 'cost_basis', 'unrealized_pl')
_ORDER_STATES = ('REQUESTED', 'PENDING_SUBMIT', 'SUBMITTED', 'ACCEPTED', 'PENDING',
                 'PARTIALLY_FILLED', 'SYNC_FAILED', 'UNKNOWN_STALE')
_cache = {}
_counts = Counter()
_due_keys = OrderedDict()
_standard_horizons = OrderedDict()
_lock = Lock()
_logger = logging.getLogger(__name__)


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
        unique = Counter(key[0] for key in _due_keys)
        return {'configured_owner_ids': observation_owners(),
                'additional_broker_read_budget': 0, 'snapshot_max_age_seconds': MAX_SNAPSHOT_AGE_SECONDS,
                'counts': dict(_counts), 'recent_unique_due_checkpoints': dict(unique),
                'unique_due_key_capacity': _MAX_DUE_KEYS,
                'recent_standard_opportunities_through_latest_tick': sum(_standard_horizons.values())}


def observation_credential_version(credential):
    return _digest([credential.id, credential.encryption_version, credential.encrypted_payload])


def _count(reason, count=1):
    with _lock:
        _counts[reason] += count


def _track_due(kind, scope, profile, position, due, standard_index):
    key = (kind, scope, profile, position, due)
    with _lock:
        _due_keys[key] = None
        _due_keys.move_to_end(key)
        if len(_due_keys) > _MAX_DUE_KEYS:
            _due_keys.popitem(last=False)
        if standard_index is not None:
            session = (scope, profile, position, due.astimezone(KST).date())
            _standard_horizons[session] = max(_standard_horizons.get(session, 0), standard_index + 1)
            _standard_horizons.move_to_end(session)
            if len(_standard_horizons) > 2 * MAX_OWNERS * MAX_POSITIONS:
                _standard_horizons.popitem(last=False)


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
    def __init__(self, session_factory, profiles, *, session_service=None, price_source=None):
        self.session_factory = session_factory
        self.profiles = profiles
        self.sessions = session_service or MarketSessionService()
        self.prices = price_source if price_source is not None else market_price_observations
        self._injected_price_source = price_source is not None

    def run_once(self, now, owners):
        owners = tuple(owner for owner in observation_owners() if owner in owners)
        if not owners:
            return
        day = now.astimezone(KST).date()
        bounds = self._session_bounds(day)
        if not bounds or not bounds[0] <= now < bounds[1]:
            return
        _count('scheduler_evaluation_ticks')
        start, close = bounds
        rows = []
        with self.session_factory() as db:
            database = checkpoint_database(db)
            if not database:
                return
            for owner in owners:
                try:
                    rows.extend(self._account(db, database, owner, now, start, close))
                except Exception as exc:
                    db.rollback()
                    _count('account_observer_errors')
                    _logger.warning('Exit observer account evaluation failed owner_id=%s error=%s', owner,
                                    type(exc).__name__)
        # Keep kinds separate so the writer can report durably inserted rows.
        for trigger in (OBSERVER_TRIGGER, STANDARD_COVERAGE_TRIGGER):
            selected = [row for row in rows if row['trigger'] == trigger]
            for index in range(0, len(selected), 32):
                batch = selected[index:index + 32]
                if enqueue_observer_checks(database, batch):
                    _count('checkpoint_candidates_queued', len(batch))
                else:
                    _count('checkpoint_candidates_deferred', len(batch))

    def _session_bounds(self, day):
        session = self.sessions.get_session('KR')
        hours = self.sessions.calendar_service.krx_observation_hours(day, session.regular_open, session.regular_close)
        return tuple(datetime.combine(day, clock, KST) for clock in hours) if hours else None

    def _next_due(self, entry, now, start, close):
        due = observer_exit_due_at(entry, now, start)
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
            result.extend(self._position(db, scope, settings, profile, position, order, snapshot, symbols,
                                         now, start, close))
        return result

    def _position(self, db, scope, settings, profile, position, order, snapshot, symbols, now, start, close):
        profile_id = profile['id']
        common = db.query(PositionExitCheckEvent).filter_by(
            account_scope=scope, owner_user_id=settings.user_id, lifecycle_id=position.id, environment='live')
        anchor = observer_entry_anchor(position, order, now, start, self._session_bounds)
        first_due = observer_exit_due_at(anchor, None, start) if anchor else start
        if now < first_due:
            return []

        complete = (common.filter_by(trigger=OBSERVER_TRIGGER, profile_id=profile_id)
                    .filter(PositionExitCheckEvent.decision.in_(_COMPLETED))
                    .order_by(PositionExitCheckEvent.evaluation_completed_at.desc()).first())
        previous = complete.evaluation_completed_at if complete else None
        if previous and previous.tzinfo is None:
            previous = previous.replace(tzinfo=UTC)
        policy_due = observer_exit_due_at(anchor, previous, start) if anchor else start

        pending_sell = (position.status == 'closing' or db.query(OrderLog.id).filter(
            OrderLog.owner_user_id == settings.user_id, OrderLog.broker == 'kis', OrderLog.market == 'KR',
            OrderLog.symbol == position.symbol, OrderLog.side == 'sell',
            OrderLog.internal_status.in_(_ORDER_STATES)).first() is not None)
        matches = [item for item in snapshot.positions if item.get('symbol') == position.symbol] if snapshot else []
        ambiguous = symbols[position.symbol] != 1 or len(matches) > 1
        item = matches[0] if len(matches) == 1 else {}
        rows = []
        if now >= policy_due:
            assessed = self._assess(position, profile, snapshot, item, policy_due, now, anchor, pending_sell,
                                    ambiguous, allow_injected=self._injected_price_source)
            row = self._event(db, common, scope, settings, profile, position, order, anchor, policy_due, now,
                              assessed, start, close)
            if row:
                rows.append(row)

        # The standardized clock is independent of policy completion. Only the
        # current window is sampled; its index accounts for earlier missed windows.
        if anchor:
            index = (now - first_due) // _INTERVAL
            standard_due = first_due + index * _INTERVAL
            assessed = self._assess(position, profile, snapshot, item, standard_due, now, anchor, pending_sell,
                                    ambiguous)
            row = self._event(db, common, scope, settings, profile, position, order, anchor, standard_due, now,
                              assessed, start, close, standard_index=index)
            if row:
                rows.append(row)
        return rows

    def _assess(self, position, profile, snapshot, item, due, now, anchor, pending_sell, ambiguous, *,
                allow_injected=False):
        age = (now - snapshot.fetched_at).total_seconds() if snapshot else None
        fresh_account = bool(snapshot and snapshot.fetched_at >= due and 0 <= age <= MAX_SNAPSHOT_AGE_SECONDS)
        account_state = ('ambiguous' if ambiguous else 'unknown' if not snapshot else 'stale' if not fresh_account
                         else 'not_confirmed' if not (_number(item.get('quantity')) or 0) > 0 else 'confirmed')
        orders_state = ('blocked' if pending_sell else 'unknown' if not fresh_account or not snapshot.orders_reliable else
                        'blocked' if snapshot.order_block else 'clear')
        market, market_state = self.prices.read(position.symbol, environment='live', due=due, now=now)
        if market_state != 'fresh' and snapshot and (_number(item.get('current_price')) or 0) > 0:
            price = ObservedPrice(float(item['current_price']), snapshot.fetched_at, None,
                                  'user_scheduled_balance', 'account')
            if fresh_price(price, due, now):
                market, market_state = price, 'fresh'
            elif market is None:
                market, market_state = price, 'stale'
        if market_state != 'fresh' and allow_injected:
            injected, status = self.prices.read(position.symbol, environment='live', due=due, now=now,
                                                allow_injected=True)
            if injected or status not in {'missing', 'stale'}:
                market, market_state = injected, status

        basis = item if account_state == 'confirmed' else {
            'quantity': position.quantity, 'avg_price': position.entry_price, 'cost_basis': position.cost_basis,
        }
        if market_state == 'fresh':
            if market.scope == 'market':
                # Reprice the independently scoped basis. KIS account valuation
                # belongs to the original account receipt and its original price.
                basis = {key: value for key, value in basis.items() if key not in {'market_value', 'unrealized_pl'}}
            basis = {**basis, 'current_price': market.price}
        else:
            basis = {key: value for key, value in basis.items()
                     if key not in {'market_value', 'unrealized_pl', 'current_price'}}
        reasons, diagnostics = user_position_exit_policy(basis, profile)
        threshold = None
        if anchor and not ambiguous and market_state == 'fresh' and not diagnostics['pl_input_warning']:
            threshold = ('would_sell_stop_loss' if 'stop_loss_triggered' in reasons else
                         'would_sell_take_profit' if 'take_profit_triggered' in reasons else 'would_hold')
        decision, reason = 'unavailable', 'account_snapshot_unavailable'
        if not anchor:
            reason = 'entry_anchor_unavailable'
        elif ambiguous:
            reason = 'position_scope_ambiguous'
        elif pending_sell:
            decision, reason = 'would_skip', 'pending_production_sell'
        elif account_state == 'stale':
            reason = 'scheduled_snapshot_stale_or_before_due'
        elif account_state == 'not_confirmed':
            reason = 'position_not_confirmed_in_snapshot'
        elif account_state == 'confirmed':
            if orders_state == 'unknown':
                reason = 'open_orders_unavailable'
            elif orders_state == 'blocked':
                decision, reason = 'would_skip', snapshot.order_block
            elif market_state != 'fresh':
                reason = 'observed_price_unavailable'
            elif not threshold:
                reason = 'cost_basis_unavailable'
            else:
                decision = threshold
                reason = reasons[0] if reasons else 'no_exit_condition'

        price_data = {'state': market_state, 'provider': 'kis', 'market': 'KR', 'environment': 'live',
                      'symbol': position.symbol,
                      'basis': 'balance_current_price' if market and market.scope == 'account' else 'last_trade',
                      'scope': market.scope if market else None, 'source': market.source if market else None,
                      'quality': ('verified_exchange_time' if market.event_at else 'receipt_only') if market else None,
                      'event_at': _stamp(market.event_at) if market else None,
                      'received_at': _stamp(market.received_at) if market else None,
                      'event_time_verified': bool(market and market.event_at),
                      'version': _digest([position.symbol, market.source, _stamp(market.received_at),
                                          _stamp(market.event_at), market.price]) if market else None}
        return {'account_state': account_state, 'orders_state': orders_state, 'account_age': age,
                'account_timestamp': _stamp(snapshot.fetched_at) if snapshot else None, 'item': item,
                'basis': basis, 'diagnostics': diagnostics, 'threshold': threshold, 'price': price_data,
                'observed_price': market.price if market_state == 'fresh' else None,
                'decision': decision, 'reason': reason}

    def _event(self, db, common, scope, settings, profile, position, order, anchor, due, now, assessed, start, close,
               *, standard_index=None):
        standard = standard_index is not None
        profile_id = profile['id']
        trigger = STANDARD_COVERAGE_TRIGGER if standard else OBSERVER_TRIGGER
        policy = STANDARD_COVERAGE_POLICY if standard else OBSERVER_POLICY
        _count('standard_candidates' if standard else 'policy_candidates')
        if anchor:
            _track_due('standard' if standard else 'policy', scope, profile_id, position.id, due, standard_index)
        fresh = assessed['price']['state'] == 'fresh'
        confirmed = assessed['account_state'] == 'confirmed'
        decision, reason = assessed['decision'], assessed['reason']
        complete = decision in _COMPLETED
        if standard:
            # A late policy evaluation may use a fresh quote. The same quote
            # cannot backfill a missed standardized opportunity.
            inside_window = now - due <= MAX_PRICE_AGE
            fresh, confirmed, complete = fresh and inside_window, confirmed and inside_window, complete and inside_window
            if not inside_window:
                reason = 'standard_window_elapsed'
            identity = ('sample', fresh, confirmed, complete)
        else:
            identity = 'completed' if complete else [decision, reason, fresh, assessed['threshold']]
        event_id = _digest([scope, policy, profile_id, position.id, _stamp(due), identity])
        if db.get(PositionExitCheckEvent, event_id) is not None:
            _count('standard_duplicates_suppressed' if standard else 'policy_duplicates_suppressed')
            return None

        advance = complete and not standard
        if not standard:
            _count('policy_outcome_' + decision)
            _count('policy_price_' + assessed['price']['state'])
            _count('policy_account_' + assessed['account_state'])
            if not anchor:
                _count('entry_anchor_unavailable')
        next_due = self._next_due(anchor, now, start, close) if advance else due if not standard else None
        recent = None if standard else (common.filter(
            PositionExitCheckEvent.trigger.notin_((OBSERVER_TRIGGER, STANDARD_COVERAGE_TRIGGER)),
            PositionExitCheckEvent.profile_id == profile_id, PositionExitCheckEvent.evaluation_started_at >= _stamp(due),
            PositionExitCheckEvent.evaluation_started_at <= _stamp(now))
            .order_by(PositionExitCheckEvent.evaluation_started_at.desc()).first())
        reference = {'id': recent.id, 'decision': recent.decision, 'trigger': recent.trigger,
                     'slot': recent.scheduler_slot, 'attempt': recent.attempt} if recent else None
        diagnostics, basis = assessed['diagnostics'], assessed['basis']
        stop, take = diagnostics['stop_loss_threshold_pct'], diagnostics['take_profit_threshold_pct']
        base = _number(basis.get('avg_price'))
        price_data = assessed['price']
        evidence = {
            'observation': {
                'mode': 'observe_only',
                'kind': 'standardized_coverage' if standard else 'hypothetical_decision_on_observed_snapshot',
                'advances_observer_due': advance, 'additional_broker_reads': 0, 'broker_read_budget': 0,
                'skipped': not complete, 'skip_reason': reason if not complete else None,
                'snapshot_reused': confirmed, 'snapshot_age_seconds': assessed['account_age'],
                'snapshot_fetched_at': assessed['account_timestamp'],
                'snapshot_source': 'user_scheduled_balance' if assessed['account_timestamp'] else None,
                'price_freshness_basis': price_data['quality'],
                'production_reference': reference,
                'account_settings': {'enabled': True, 'auto_trading_enabled': True, 'provider': 'kis',
                                     'trading_mode': 'live', 'kill_switch': False,
                                     'live_trading_enabled': bool(settings.live_trading_enabled),
                                     'auto_live_confirmed': settings.auto_live_confirmed_at is not None},
            },
            'coverage_measurement': {'standard_index': standard_index, 'market_price_available': fresh,
                                     'account_position_confirmed': confirmed, 'complete_observation': complete},
            'account_evidence': {'position_state': assessed['account_state'], 'open_orders_state': assessed['orders_state'],
                                 'execution_readiness': 'unavailable', 'receipt_at': assessed['account_timestamp'],
                                 'quantity': _number(assessed['item'].get('quantity')) if confirmed else None,
                                 'available_quantity': _number(assessed['item'].get('available_quantity')) if confirmed else None},
            'research_threshold_decision': assessed['threshold'] if fresh else None,
            'position': {'quantity': _number(basis.get('quantity')) if confirmed else None, 'entry_price': base,
                         'entry_at': _stamp(anchor.timestamp) if anchor and anchor.precision != 'holding_observed' else None,
                         'entry_trading_date': anchor.trading_date.isoformat() if anchor else None,
                         'entry_time_source': anchor.source if anchor else None,
                         'entry_precision': anchor.precision if anchor else None,
                         'holding_first_observed_at': _stamp(anchor.timestamp)
                         if anchor and anchor.precision == 'holding_observed' else None,
                         'observed_price': assessed['observed_price'] if fresh else None,
                         'basis_source': 'account_snapshot' if confirmed else 'stored_lifecycle_research_only',
                         'cost_basis': diagnostics['cost_basis'],
                         'unrealized_return_fraction': diagnostics['unrealized_pl_pct'] if fresh else None},
            'price': price_data,
            'thresholds': {'source': diagnostics['threshold_source'], 'stop_loss_pct': -stop,
                           'take_profit_pct': take, 'stop_price': base * (1 - stop / 100) if base else None,
                           'take_profit_price': base * (1 + take / 100) if base else None,
                           'lifecycle_before_evaluation': {'stop_loss_raw': _number(position.stop_loss_threshold_pct),
                                                           'take_profit_raw': _number(position.take_profit_threshold_pct)},
                           'active_profile': {'stop_loss_pct': _number(diagnostics['profile_stop_loss_pct']),
                                              'take_profit_pct': _number(diagnostics['profile_take_profit_pct'])}},
            'execution': {'authority': 'none', 'status': 'not_submitted', 'order_submitted': False, 'fill': None},
            'reliability': {'account_snapshot': confirmed,
                            'open_orders': assessed['orders_state'] in {'clear', 'blocked'}, 'quote': fresh},
            'decision_advances_regular_due': False, 'primary_reason': _token(reason),
            'missing_data_reasons': ([] if price_data['event_time_verified'] else ['price_event_time_unavailable'])
            + ([reason, 'no_optional_broker_read_budget'] if not complete else []),
            'coverage': 'standardized_opportunity' if standard else 'position_observation',
        }
        return {'id': event_id, 'account_scope': scope, 'owner_user_id': settings.user_id, 'profile_id': profile_id,
                'profile_snapshot_version': _digest([_stamp(profile.get('updated_at')), stop, take]),
                'broker': 'kis', 'environment': 'live', 'symbol': position.symbol, 'lifecycle_id': position.id,
                'entry_order_id': order.id, 'exit_order_id': None, 'trade_run_id': None,
                'observation_key': event_id, 'parent_operation_id': _digest([scope, profile_id, _stamp(due)]),
                'trigger': trigger, 'policy_version': policy, 'scheduled_due_at': _stamp(due),
                'evaluation_started_at': _stamp(now), 'decision_at': _stamp(now) if complete else None,
                'evaluation_completed_at': _stamp(now), 'persisted_at': _stamp(datetime.now(UTC)),
                'next_due_at': _stamp(next_due), 'decision': decision if not standard or complete else 'unavailable',
                'evidence_json': _json(evidence)}
