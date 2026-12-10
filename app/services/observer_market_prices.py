"""Public last-trade prices for research. Production never reads this cache."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
import math
import re
from threading import Lock

from app.services.observer_entry_anchor import aware_timestamp
from app.services.position_exit_check_policy import KST


MAX_PRICE_AGE = timedelta(seconds=60)


@dataclass(frozen=True)
class ObservedPrice:
    price: float
    received_at: datetime
    event_at: datetime | None
    source: str
    scope: str = 'market'


def fresh_price(price, due, now):
    if not price or not due <= price.received_at <= now or now - price.received_at > MAX_PRICE_AGE:
        return False
    return price.event_at is None or (
        due <= price.event_at <= price.received_at and now - price.event_at <= MAX_PRICE_AGE)


class MarketPriceObservations:
    def __init__(self, *, capacity=256, loader=None, request_budget=0, production_busy=None):
        self.capacity = max(1, min(int(capacity), 256))
        self._entries = OrderedDict()
        self._lock = Lock()
        self._active = False
        self._attempted = OrderedDict()
        self._provider_backoff_until = None
        # Runtime uses the cache-only instance below. Optional collection is an
        # injectable capability, with a fixed attempt budget for its lifetime.
        self._loader = loader
        self._budget = max(0, min(int(request_budget), 130))
        self._production_busy = production_busy or (lambda: False)

    def publish_domestic_quote(self, quote):
        env = {'real': 'live', 'prod': 'live'}.get(quote.get('environment'), quote.get('environment'))
        symbol = quote.get('symbol')
        if (quote.get('provider') != 'kis' or env not in ('live', 'paper')
                or not isinstance(symbol, str) or not re.fullmatch(r'[0-9]{6}', symbol)):
            return False
        received = aware_timestamp(quote.get('quote_received_at'))
        requested = aware_timestamp(quote.get('quote_request_started_at'))
        try:
            price = float(quote.get('current_price'))
        except (ValueError, TypeError, OverflowError):
            return False
        if (not received or (requested and requested > received) or not math.isfinite(price)
                or price <= 0 or quote.get('raw_status') != 'ok'):
            return False
        event = None
        if quote.get('quote_timestamp_source') == 'broker_trade_time':
            day, clock = quote.get('quote_broker_session_date'), quote.get('quote_broker_time')
            if day:
                if not (isinstance(day, str) and re.fullmatch(r'[0-9]{8}', day)
                        and isinstance(clock, str) and re.fullmatch(r'[0-9]{1,6}', clock)):
                    return False
                try:
                    event = datetime.strptime(day + clock.zfill(6), '%Y%m%d%H%M%S').replace(tzinfo=KST)
                except ValueError:
                    return False
                if event > received:
                    return False
        key = ('kis', 'KR', env, symbol, 'last_trade')
        with self._lock:
            prior = self._entries.get(key)
            if not prior or prior.received_at <= received:
                self._entries[key] = ObservedPrice(price, received, event, 'kis_domestic_quote')
                self._entries.move_to_end(key)
                if len(self._entries) > self.capacity:
                    self._entries.popitem(last=False)
        return True

    def read(self, symbol, *, environment, due, now, allow_injected=False):
        key = ('kis', 'KR', environment, symbol, 'last_trade')
        with self._lock:
            price = self._entries.get(key)
        if fresh_price(price, due, now):
            return price, 'fresh'
        if allow_injected and self._loader:
            return self._read_injected(key, due, now)
        return price, 'stale' if price else 'missing'

    def _read_injected(self, key, due, now):
        attempt_key = (key, due)
        with self._lock:
            if self._production_busy():
                return None, 'deferred_production'
            if self._provider_backoff_until and now < self._provider_backoff_until:
                return None, 'provider_backoff'
            if self._active:
                return None, 'deferred_inflight'
            if not self._budget:
                return None, 'budget_exhausted'
            if attempt_key in self._attempted:
                return None, 'already_attempted'
            self._attempted[attempt_key] = None
            if len(self._attempted) > 256:
                self._attempted.popitem(last=False)
            self._budget -= 1
            self._active = True
        failed = True
        try:
            quote = self._loader(key)
            if (quote.get('symbol') != key[3] or quote.get('environment') != key[2]
                    or not self.publish_domestic_quote(quote)):
                return None, 'provider_error'
            failed = False
            return self.read(key[3], environment=key[2], due=due, now=now)
        except Exception:
            return None, 'provider_error'
        finally:
            with self._lock:
                if failed:
                    self._provider_backoff_until = now + MAX_PRICE_AGE
                self._active = False


market_price_observations = MarketPriceObservations()
