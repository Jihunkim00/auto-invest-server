from __future__ import annotations

import json
import logging
import math
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Mapping

import requests
from sqlalchemy.orm import Session

from app.brokers.kis_balance_coordination import (
    current_request_source, invalidate_display_balance, observe_balance_request, safe_balance_response_fields,
    invalidate_owner_display, read_display_snapshot, share_display_balance,
)
from app.brokers.kis_request_diagnostics import tracked_kis_call
from app.db.models import User, UserBrokerCredential
from app.services.broker_credential_crypto_service import (
    BrokerCredentialCryptoService,
    BrokerCredentialEncryptionNotConfigured,
    BrokerCredentialPayloadError,
)


KIS_BASE_URLS = {
    'paper': 'https://openapivts.koreainvestment.com:29443',
    'live': 'https://openapi.koreainvestment.com:9443',
}
KIS_TOKEN_PATH = '/oauth2/tokenP'
KIS_BALANCE_PATH = '/uapi/domestic-stock/v1/trading/inquire-balance'
KIS_BALANCE_TR_IDS = {'paper': 'VTTC8434R', 'live': 'TTTC8434R'}
KIS_OPEN_ORDERS_PATH = '/uapi/domestic-stock/v1/trading/inquire-psbl-rvsecncl'
KIS_OPEN_ORDERS_TR_ID = 'TTTC0084R'
KIS_DAILY_EXECUTIONS_PATH = '/uapi/domestic-stock/v1/trading/inquire-daily-ccld'
KIS_POSSIBLE_ORDER_PATH = '/uapi/domestic-stock/v1/trading/inquire-psbl-order'
KIS_POSSIBLE_ORDER_TR_ID = 'TTTC8908R'
ALPACA_BASE_URLS = {
    'paper': 'https://paper-api.alpaca.markets',
    'live': 'https://api.alpaca.markets',
}
TOKEN_REFRESH_MARGIN = timedelta(seconds=30)
logger = logging.getLogger(__name__)


class UserBrokerAuthenticationError(RuntimeError):
    '''A user broker rejected authentication or the user token.'''

    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        self.details = dict(details or {})
        super().__init__(message)


class UserBrokerUnavailableError(RuntimeError):
    '''A user broker read failed for a non-authentication reason.'''

    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        self.details = dict(details or {})
        super().__init__(message)


class UserBrokerEncryptionUnavailableError(RuntimeError):
    '''The user credential encryption key is unavailable.'''


class UserBrokerCredentialsUnavailableError(RuntimeError):
    '''The encrypted user credentials cannot be decrypted.'''


@dataclass(frozen=True)
class _CachedKisToken:
    access_token: str
    expires_at: datetime


class UserKisTokenManager:
    '''In-memory KIS tokens keyed by user, environment, and credential identity.'''

    def __init__(self):
        self._tokens: dict[tuple[int, str, str, str], _CachedKisToken] = {}
        self._locks: dict[tuple[int, str, str, str], threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def get_token(
        self,
        *,
        user_id: int,
        environment: str,
        credential_identity: str,
        credentials: Mapping[str, Any],
        http_client,
        timeout_seconds: float,
        force_refresh: bool = False,
        rejected_token: str | None = None,
    ) -> str:
        key = (int(user_id), 'kis', environment, credential_identity)
        lock = self._lock_for(key)
        with lock:
            cached = self._tokens.get(key)
            can_reuse = not force_refresh or (rejected_token is not None and cached and cached.access_token != rejected_token)
            if can_reuse and cached is not None and cached.expires_at > _now() + TOKEN_REFRESH_MARGIN:
                return cached.access_token
            token = _issue_kis_token(
                credentials=credentials,
                environment=environment,
                http_client=http_client,
                timeout_seconds=timeout_seconds,
                owner_user_id=user_id,
            )
            self._tokens[key] = token
            return token.access_token

    def invalidate(
        self,
        *,
        user_id: int,
        environment: str | None = None,
        credential_identity: str | None = None,
    ) -> None:
        user_id = int(user_id)
        for key in list(self._tokens):
            if key[0] != user_id:
                continue
            if environment is not None and key[2] != environment:
                continue
            if credential_identity is not None and key[3] != credential_identity:
                continue
            self._tokens.pop(key, None)

    def _lock_for(self, key: tuple[int, str, str, str]) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock


_USER_KIS_TOKEN_MANAGER = UserKisTokenManager()


def get_user_kis_token_manager() -> UserKisTokenManager:
    return _USER_KIS_TOKEN_MANAGER


def invalidate_user_kis_tokens(user_id: int) -> None:
    '''Invalidate all cached user KIS tokens after credential changes.'''

    _USER_KIS_TOKEN_MANAGER.invalidate(user_id=user_id)
    invalidate_owner_display(user_id)


class UserKisReadOnlyClient:
    '''KIS account reader using one users decrypted credentials.'''

    def __init__(
        self,
        *,
        user_id: int,
        credentials: Mapping[str, Any],
        credential_identity: str,
        http_client=None,
        token_manager: UserKisTokenManager | None = None,
        timeout_seconds: float = 10.0,
    ):
        self.user_id = int(user_id)
        self.credentials = dict(credentials)
        self.environment = str(credentials.get('environment') or '').strip().lower()
        self.credential_identity = credential_identity
        self.http_client = http_client or requests
        self.token_manager = token_manager or get_user_kis_token_manager()
        self.timeout_seconds = timeout_seconds

    def get_snapshot(self) -> dict[str, Any]:
        from app.services.kis_order_account_scope import kis_client_cache_scope

        balance_response = share_display_balance(
            kis_client_cache_scope(self),
            (KIS_BALANCE_PATH, KIS_BALANCE_TR_IDS[self.environment], id(self.http_client),
             self.timeout_seconds),
            lambda: self._snapshot_part(
                'balance', KIS_BALANCE_PATH, KIS_BALANCE_TR_IDS[self.environment],
                self._balance_params(), _require_kis_balance_shape,
            ),
        )
        self.balance_received_at = _now()
        orders_response = self._snapshot_part(
            'open_orders', KIS_OPEN_ORDERS_PATH, KIS_OPEN_ORDERS_TR_ID,
            self._open_orders_params(), _require_kis_open_orders_shape,
        )
        return _normalize_kis_snapshot(balance_response, orders_response)

    def inquire_account_executions_page(self, *, budget, **query):
        """Full account history with continuation; independent of order sync."""
        from app.brokers.kis_account_execution_reader import read_execution_page

        return read_execution_page(
            credentials=self.credentials,
            get_token=lambda refresh: self._token(force_refresh=refresh),
            send_get=self.http_client.get, budget=budget, account_scope=f'user:{self.user_id}', **query,
        )

    def inquire_daily_order_executions(
        self, *, order_no: str, start_date: date, end_date: date,
    ) -> dict[str, Any]:
        """Read this owner's order only; incomplete responses fail closed."""
        if not str(order_no or '').strip():
            raise ValueError('kis_order_number_required')
        payload = self._get(
            KIS_DAILY_EXECUTIONS_PATH,
            tr_id='TTTC0081R' if self.environment == 'live' else 'VTTC0081R',
            params={
                'CANO': str(self.credentials.get('account_no') or ''),
                'ACNT_PRDT_CD': str(self.credentials.get('account_product_code') or ''),
                'INQR_STRT_DT': start_date.strftime('%Y%m%d'),
                'INQR_END_DT': end_date.strftime('%Y%m%d'),
                'SLL_BUY_DVSN_CD': '00', 'INQR_DVSN': '00', 'PDNO': '',
                'CCLD_DVSN': '00', 'ORD_GNO_BRNO': '', 'ODNO': str(order_no).strip(),
                'INQR_DVSN_3': '00', 'INQR_DVSN_1': '',
                'CTX_AREA_FK100': '', 'CTX_AREA_NK100': '', 'EXCG_ID_DVSN_CD': 'ALL',
            },
        )
        rows = payload.get('output1')
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise UserBrokerUnavailableError('user KIS history shape invalid',
                details={'error_type': 'history_shape_invalid'})
        return {
            'provider': 'kis', 'owner_user_id': self.user_id,
            'broker_account_id': f'user:{self.user_id}:kis:KR',
            'environment': self.environment, 'complete': True,
            'orders': rows, 'raw_status': 'ok',
        }

    def _snapshot_part(self, operation, path, tr_id, params, validate):
        started = time.monotonic()
        try:
            payload = self._get(path, tr_id=tr_id, params=params)
            validate(payload)
            return payload
        except (UserBrokerUnavailableError, UserBrokerAuthenticationError) as exc:
            # Only fixed metadata and broker codes; never raw messages/headers.
            exc.details.update({
                'read_operation': exc.details.get('read_operation') or operation,
                'owner_user_id': self.user_id, 'environment': self.environment,
                'queried_at': _now().isoformat(),
                'duration_ms': round((time.monotonic() - started) * 1000, 3),
            })
            raise

    def _get(self, path: str, *, tr_id: str, params: dict[str, str]) -> dict[str, Any]:
        token = self._token()
        response = self._send_get(path, tr_id=tr_id, params=params, token=token)
        if _kis_auth_failure(response):
            token = self._token(force_refresh=True, rejected_token=token)
            response = self._send_get(path, tr_id=tr_id, params=params, token=token, token_retry_index=1)
            if _kis_auth_failure(response):
                raise UserBrokerAuthenticationError('user KIS authentication failed')
        try:
            payload = _require_kis_read_response(response)
        except UserBrokerUnavailableError as exc:
            try:
                data = response.json()
            except ValueError:
                data = None
            exc.details.update(safe_balance_response_fields(data, sensitive=(
                self.credentials.get('app_key'), self.credentials.get('app_secret'),
                self.credentials.get('account_no'), token,
            )))
            raise
        # A partial account read must never be represented as a complete empty
        # account. Keep the existing bounded read policy; do not hide later pages.
        if str(getattr(response, 'headers', {}).get('tr_cont', '')).upper() in {'M', 'F'}:
            raise UserBrokerUnavailableError('user KIS snapshot requires continuation',
                details={'error_type': 'incomplete_snapshot'})
        return payload

    def _token(self, *, force_refresh: bool = False, rejected_token: str | None = None) -> str:
        try:
            return self.token_manager.get_token(
                user_id=self.user_id,
                environment=self.environment,
                credential_identity=self.credential_identity,
                credentials=self.credentials,
                http_client=self.http_client,
                timeout_seconds=self.timeout_seconds,
                force_refresh=force_refresh,
                rejected_token=rejected_token,
            )
        except (UserBrokerUnavailableError, UserBrokerAuthenticationError) as exc:
            exc.details['read_operation'] = 'token'
            raise

    def _send_get(
        self,
        path: str,
        *,
        tr_id: str,
        params: dict[str, str],
        token: str,
        token_retry_index: int = 0,
    ):
        url = f'{KIS_BASE_URLS[self.environment]}{path}'
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'charset': 'UTF-8',
            'appkey': str(self.credentials.get('app_key') or ''),
            'appsecret': str(self.credentials.get('app_secret') or ''),
            'custtype': 'P',
            'authorization': f'Bearer {token}',
            'tr_id': tr_id,
        }
        from app.services.kis_gpt_shadow_market_data import production_kis_request
        from app.services.kis_order_account_scope import kis_client_cache_scope

        balance = path == KIS_BALANCE_PATH
        telemetry = observe_balance_request(
            kis_client_cache_scope(self), token_retry_index=token_retry_index,
            environment=self.environment,
        ) if balance else nullcontext({})
        with production_kis_request(), telemetry as details:
            try:
                response = tracked_kis_call(
                    self.http_client.get, url, account=f'user:{self.user_id}', app_key=self.credentials['app_key'],
                    environment=self.environment, params=params, headers=headers, timeout=self.timeout_seconds,
                    balance_details=details if balance else None,
                )
            except Exception as exc:
                details['error_type'] = type(exc).__name__
                raise UserBrokerUnavailableError(
                    'user KIS account request failed',
                    details={'error_type': type(exc).__name__},
                ) from exc
            if balance:
                details['http_status'] = _status_code(response)
                try:
                    data = response.json()
                except ValueError:
                    data = None
                details.update(safe_balance_response_fields(data, sensitive=(
                    self.credentials.get('app_key'), self.credentials.get('app_secret'),
                    self.credentials.get('account_no'), token,
                )))
            return response

    def _balance_params(self) -> dict[str, str]:
        return {
            'CANO': str(self.credentials.get('account_no') or ''),
            'ACNT_PRDT_CD': str(self.credentials.get('account_product_code') or ''),
            'AFHR_FLPR_YN': 'N',
            'OFL_YN': '',
            'INQR_DVSN': '02',
            'UNPR_DVSN': '01',
            'FUND_STTL_ICLD_YN': 'N',
            'FNCG_AMT_AUTO_RDPT_YN': 'N',
            'PRCS_DVSN': '00',
            'CTX_AREA_FK100': '',
            'CTX_AREA_NK100': '',
        }

    def _open_orders_params(self) -> dict[str, str]:
        return {
            'CANO': str(self.credentials.get('account_no') or ''),
            'ACNT_PRDT_CD': str(self.credentials.get('account_product_code') or ''),
            'INQR_DVSN_1': '1',
            'INQR_DVSN_2': '0',
            'CTX_AREA_FK100': '',
            'CTX_AREA_NK100': '',
        }


class UserKisLiveTradingClient(UserKisReadOnlyClient):
    '''Explicit user-scoped KIS live client; it refuses paper credentials.'''

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.environment != 'live':
            raise ValueError('broker_environment_invalid')

    def get_possible_buy_order(self, *, symbol: str, order_type: str = 'market') -> dict[str, Any]:
        if str(order_type or '').strip().lower() != 'market':
            raise ValueError('unsupported_kis_order_type')
        normalized_symbol = str(symbol or '').strip()
        if len(normalized_symbol) != 6 or not normalized_symbol.isdigit():
            raise ValueError('invalid_kis_symbol')
        payload = self._get(
            KIS_POSSIBLE_ORDER_PATH,
            tr_id=KIS_POSSIBLE_ORDER_TR_ID,
            params={
                'CANO': str(self.credentials.get('account_no') or ''),
                'ACNT_PRDT_CD': str(self.credentials.get('account_product_code') or ''),
                'PDNO': normalized_symbol,
                'ORD_UNPR': '',
                'ORD_DVSN': '01',
                'CMA_EVLU_AMT_ICLD_YN': 'N',
                'OVRS_ICLD_YN': 'N',
            },
        )
        output = _first_dict(payload.get('output'))
        return {
            'symbol': normalized_symbol,
            'order_type': 'market',
            'queried_at': _now().isoformat(),
            'ord_psbl_cash': _first_number(output, ('ord_psbl_cash',)),
            'nrcvb_buy_amt': _first_number(output, ('nrcvb_buy_amt',)),
            'nrcvb_buy_qty': _first_number(output, ('nrcvb_buy_qty',)),
            'max_buy_amt': _first_number(output, ('max_buy_amt',)),
            'max_buy_qty': _first_number(output, ('max_buy_qty',)),
            'psbl_qty_calc_unpr': _first_number(output, ('psbl_qty_calc_unpr',)),
            'raw_status': 'ok',
        }

    def submit_market_buy_qty(self, *, symbol: str, qty: float) -> dict[str, Any]:
        quantity = int(qty)
        if quantity <= 0:
            raise ValueError('invalid_order_quantity')
        normalized_symbol = str(symbol or '').strip()
        if len(normalized_symbol) != 6 or not normalized_symbol.isdigit():
            raise ValueError('invalid_kis_symbol')
        response = self._post_order(
            '/uapi/domestic-stock/v1/trading/order-cash',
            tr_id='TTTC0802U',
            payload={
                'CANO': str(self.credentials.get('account_no') or ''),
                'ACNT_PRDT_CD': str(self.credentials.get('account_product_code') or ''),
                'PDNO': normalized_symbol,
                'ORD_DVSN': '01',
                'ORD_QTY': str(quantity),
                'ORD_UNPR': '0',
            },
        )
        output = _first_dict(response.get('output'))
        broker_order_id = _first_text(output, ('ODNO', 'odno', 'order_id'))
        if not broker_order_id:
            raise UserBrokerUnavailableError('user KIS order response missing order id')
        return {
            'id': broker_order_id,
            'order_id': broker_order_id,
            'status': 'submitted',
            'filled_qty': 0.0,
            'filled_avg_price': None,
            'submitted_at': _now(),
            'kis_odno': broker_order_id,
        }

    def submit_market_sell_qty(self, *, symbol: str, qty: float) -> dict[str, Any]:
        quantity = int(qty)
        if quantity <= 0:
            raise ValueError('invalid_order_quantity')
        normalized_symbol = str(symbol or '').strip()
        if len(normalized_symbol) != 6 or not normalized_symbol.isdigit():
            raise ValueError('invalid_kis_symbol')
        response = self._post_order(
            '/uapi/domestic-stock/v1/trading/order-cash',
            tr_id='TTTC0801U',
            payload={
                'CANO': str(self.credentials.get('account_no') or ''),
                'ACNT_PRDT_CD': str(self.credentials.get('account_product_code') or ''),
                'PDNO': normalized_symbol,
                'ORD_DVSN': '01',
                'ORD_QTY': str(quantity),
                'ORD_UNPR': '0',
            },
        )
        output = _first_dict(response.get('output'))
        broker_order_id = _first_text(output, ('ODNO', 'odno', 'order_id'))
        if not broker_order_id:
            raise UserBrokerUnavailableError('user KIS order response missing order id')
        return {
            'id': broker_order_id,
            'order_id': broker_order_id,
            'status': 'submitted',
            'filled_qty': 0.0,
            'filled_avg_price': None,
            'submitted_at': _now(),
            'kis_odno': broker_order_id,
        }

    def _post_order(self, path: str, *, tr_id: str, payload: dict[str, str]) -> dict[str, Any]:
        from app.services.kis_order_account_scope import kis_client_cache_scope

        scope = kis_client_cache_scope(self)
        invalidate_display_balance(scope)
        try:
            return self._submit_order_request(path, tr_id=tr_id, payload=payload)
        finally:
            invalidate_display_balance(scope)

    def _submit_order_request(self, path: str, *, tr_id: str, payload: dict[str, str]) -> dict[str, Any]:
        token = self._token()
        response = self._send_post(path, tr_id=tr_id, payload=payload, token=token)
        if _kis_auth_failure(response):
            token = self._token(force_refresh=True, rejected_token=token)
            response = self._send_post(path, tr_id=tr_id, payload=payload, token=token)
            if _kis_auth_failure(response):
                raise UserBrokerAuthenticationError('user KIS authentication failed')
        return _require_kis_order_response(response)

    def _send_post(
        self,
        path: str,
        *,
        tr_id: str,
        payload: dict[str, str],
        token: str,
    ):
        url = f'{KIS_BASE_URLS[self.environment]}{path}'
        headers = {
            'Content-Type': 'application/json; charset=utf-8',
            'Accept': 'application/json',
            'appkey': str(self.credentials.get('app_key') or ''),
            'appsecret': str(self.credentials.get('app_secret') or ''),
            'custtype': 'P',
            'authorization': f'Bearer {token}',
            'tr_id': tr_id,
        }
        try:
            return tracked_kis_call(
                self.http_client.post, url, account=f'user:{self.user_id}',
                app_key=self.credentials['app_key'], environment=self.environment,
                json=payload, headers=headers, timeout=self.timeout_seconds,
            )
        except Exception as exc:
            raise UserBrokerUnavailableError('user KIS order request failed', details={'error_type': 'http_error'}) from exc

class UserAlpacaReadOnlyClient:
    '''Alpaca account reader using only one users decrypted credentials.'''

    def __init__(self, *, credentials: Mapping[str, Any], http_client=None, timeout_seconds: float = 10.0):
        self.credentials = dict(credentials)
        self.environment = str(credentials.get('environment') or '').strip().lower()
        self.http_client = http_client or requests
        self.timeout_seconds = timeout_seconds

    def get_snapshot(self) -> dict[str, Any]:
        account = self._get('/v2/account')
        positions = self._get('/v2/positions')
        orders = self._get(
            '/v2/orders',
            params={'status': 'open', 'limit': '100', 'nested': 'true'},
        )
        return _normalize_alpaca_snapshot(account, positions, orders)

    def _get(self, path: str, *, params: dict[str, str] | None = None):
        url = f'{ALPACA_BASE_URLS[self.environment]}{path}'
        try:
            response = self.http_client.get(
                url,
                params=params or {},
                headers={
                    'APCA-API-KEY-ID': str(self.credentials.get('api_key') or ''),
                    'APCA-API-SECRET-KEY': str(self.credentials.get('secret_key') or ''),
                },
                timeout=self.timeout_seconds,
            )
        except Exception as exc:
            raise UserBrokerUnavailableError('user Alpaca account request failed') from exc

        status = _status_code(response)
        if status in {401, 403}:
            raise UserBrokerAuthenticationError('user Alpaca authentication failed')
        if status >= 400:
            raise UserBrokerUnavailableError('user Alpaca account request failed')
        try:
            payload = response.json()
        except Exception as exc:
            raise UserBrokerUnavailableError('user Alpaca response was invalid') from exc
        if not isinstance(payload, (dict, list)):
            raise UserBrokerUnavailableError('user Alpaca response had an unexpected shape')
        return payload


class UserBrokerAccountService:
    '''Resolve one authenticated users encrypted credentials and read a snapshot.'''

    SUPPORTED_PROVIDERS = {'kis', 'alpaca'}

    def __init__(
        self,
        *,
        crypto=None,
        http_client=None,
        token_manager: UserKisTokenManager | None = None,
        timeout_seconds: float = 10.0,
    ):
        self.crypto = crypto or BrokerCredentialCryptoService()
        self.http_client = http_client or requests
        self.token_manager = token_manager or get_user_kis_token_manager()
        self.timeout_seconds = timeout_seconds

    def get_broker_snapshot(
        self,
        db: Session,
        user: User,
        provider: str,
    ) -> dict[str, Any]:
        normalized_provider = self._provider(provider)
        if user.enabled is False:
            raise LookupError('broker_account_inactive')
        row = (
            db.query(UserBrokerCredential)
            .filter(
                UserBrokerCredential.user_id == user.id,
                UserBrokerCredential.provider == normalized_provider,
            )
            .first()
        )
        if row is None:
            raise LookupError('broker_credentials_not_configured')

        try:
            self.crypto.ensure_configured()
        except BrokerCredentialEncryptionNotConfigured as exc:
            raise UserBrokerEncryptionUnavailableError from exc
        try:
            credentials = self.crypto.decrypt(
                row.encrypted_payload,
                encryption_version=row.encryption_version,
            )
        except BrokerCredentialPayloadError as exc:
            raise UserBrokerCredentialsUnavailableError from exc
        environment = str(credentials.get('environment') or row.environment or '').strip().lower()
        if environment not in {'paper', 'live'}:
            raise UserBrokerUnavailableError('user broker environment is invalid')
        if credentials.get('environment') != row.environment:
            raise UserBrokerUnavailableError('user broker credential scope mismatch',
                details={'error_type': 'credential_scope_mismatch'})

        if normalized_provider == 'kis':
            client = UserKisReadOnlyClient(
                user_id=user.id,
                credentials={**credentials, 'environment': environment},
                credential_identity=_credential_identity(row),
                http_client=self.http_client,
                token_manager=self.token_manager,
                timeout_seconds=self.timeout_seconds,
            )
        else:
            client = UserAlpacaReadOnlyClient(
                credentials={**credentials, 'environment': environment},
                http_client=self.http_client,
                timeout_seconds=self.timeout_seconds,
            )

        metadata = {}
        if normalized_provider == 'kis' and current_request_source() in {'user_dashboard', 'login_account_refresh'}:
            from app.services.kis_order_account_scope import kis_client_cache_scope

            snapshot, metadata = read_display_snapshot(
                kis_client_cache_scope(client), ('account_snapshot', id(self.http_client), self.timeout_seconds),
                client.get_snapshot,
            )
            if snapshot is None:
                snapshot = {'account': None, 'positions': None, 'open_orders': None}
        else:
            snapshot = client.get_snapshot()
        unavailable = metadata.get('data_status') == 'unavailable'
        snapshot.update({
            'provider': normalized_provider,
            'owner_user_id': int(user.id),
            'market': 'KR' if normalized_provider == 'kis' else 'US',
            'broker_account_id': f'user:{user.id}:{normalized_provider}:{"KR" if normalized_provider == "kis" else "US"}',
            'environment': environment,
            'connected': not unavailable,
            'connection_status': 'temporarily_unavailable' if unavailable else 'connected',
            'fetched_at': metadata.get('last_success_at') if metadata else _now().isoformat(),
            **metadata,
        })
        if (normalized_provider == 'kis' and getattr(client, 'balance_received_at', None)
                and current_request_source() == 'user_scheduler'):
            try:
                from app.services.user_exit_observer import (
                    capture_scheduled_snapshot, observation_credential_version, observation_owners,
                )
                if user.id in observation_owners():
                    capture_scheduled_snapshot(db, user.id, snapshot, observation_credential_version(row),
                                               client.balance_received_at, received_at=_now())
            except Exception as exc:
                logger.warning('KIS exit observer snapshot capture failed type=%s', type(exc).__name__)
        return snapshot

    def get_kis_read_only_client(self, db: Session, user: User) -> UserKisReadOnlyClient:
        if user.enabled is False:
            raise LookupError('broker_account_inactive')
        if user.role == 'admin':
            raise ValueError('regular_user_required')
        row = db.query(UserBrokerCredential).filter_by(user_id=user.id, provider='kis').one_or_none()
        if row is None:
            raise LookupError('broker_credentials_not_configured')
        try:
            self.crypto.ensure_configured()
            credentials = self.crypto.decrypt(row.encrypted_payload, encryption_version=row.encryption_version)
        except BrokerCredentialEncryptionNotConfigured as exc:
            raise UserBrokerEncryptionUnavailableError from exc
        except BrokerCredentialPayloadError as exc:
            raise UserBrokerCredentialsUnavailableError from exc
        if credentials.get('environment') != row.environment or row.environment not in {'live', 'paper'}:
            raise UserBrokerUnavailableError('user broker credential scope mismatch',
                details={'error_type': 'credential_scope_mismatch'})
        return UserKisReadOnlyClient(
            user_id=user.id, credentials=credentials, credential_identity=_credential_identity(row),
            http_client=self.http_client, token_manager=self.token_manager, timeout_seconds=self.timeout_seconds,
        )

    def get_live_trading_client(
        self,
        db: Session,
        user: User,
        provider: str,
    ) -> Any:
        if user.enabled is False:
            raise LookupError('broker_account_inactive')
        normalized_provider = self._provider(provider)
        if normalized_provider != 'kis':
            raise ValueError('unsupported_live_trading_provider')
        row = (
            db.query(UserBrokerCredential)
            .filter(
                UserBrokerCredential.user_id == user.id,
                UserBrokerCredential.provider == normalized_provider,
            )
            .first()
        )
        if row is None:
            raise LookupError('broker_credentials_not_configured')
        try:
            self.crypto.ensure_configured()
            credentials = self.crypto.decrypt(
                row.encrypted_payload,
                encryption_version=row.encryption_version,
            )
        except BrokerCredentialEncryptionNotConfigured as exc:
            raise UserBrokerEncryptionUnavailableError from exc
        except BrokerCredentialPayloadError as exc:
            raise UserBrokerCredentialsUnavailableError from exc
        environment = str(credentials.get('environment') or row.environment or '').strip().lower()
        if environment != 'live':
            raise ValueError('broker_environment_invalid')
        return UserKisLiveTradingClient(
            user_id=user.id,
            credentials={**credentials, 'environment': environment},
            credential_identity=_credential_identity(row),
            http_client=self.http_client,
            token_manager=self.token_manager,
            timeout_seconds=self.timeout_seconds,
        )
    @classmethod
    def _provider(cls, provider: str) -> str:
        normalized = str(provider or '').strip().lower()
        if normalized not in cls.SUPPORTED_PROVIDERS:
            raise ValueError('unsupported_broker_provider')
        return normalized


def _issue_kis_token(
    *,
    credentials: Mapping[str, Any],
    environment: str,
    http_client,
    timeout_seconds: float,
    owner_user_id: int,
) -> _CachedKisToken:
    url = f'{KIS_BASE_URLS[environment]}{KIS_TOKEN_PATH}'
    try:
        response = tracked_kis_call(
            http_client.post, url, account=f'user:{owner_user_id}', app_key=credentials.get('app_key'),
            environment=environment, sensitive=(credentials.get('app_secret'),),
            data=json.dumps({
                'grant_type': 'client_credentials',
                'appkey': str(credentials.get('app_key') or ''),
                'appsecret': str(credentials.get('app_secret') or ''),
            }),
            headers={
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'charset': 'UTF-8',
            },
            timeout=timeout_seconds,
        )
    except Exception as exc:
        raise UserBrokerUnavailableError('user KIS token request failed',
            details={'error_type': type(exc).__name__, 'read_operation': 'token'}) from exc

    payload = _require_kis_read_response(response)
    if not isinstance(payload, dict) or not payload.get('access_token'):
        raise UserBrokerAuthenticationError('user KIS authentication failed')

    issued_at = _now()
    return _CachedKisToken(
       str(payload['access_token']),
       _parse_expiration(payload, issued_at),
   )


def _normalize_kis_snapshot(
    balance_response: Mapping[str, Any],
    orders_response: Mapping[str, Any],
) -> dict[str, Any]:
    summary = _first_dict(balance_response.get('output2'))
    positions = [_normalize_kis_position(row) for row in _as_list(balance_response.get('output1'))]
    positions = [item for item in positions if item is not None]
    orders = [_normalize_kis_order(row) for row in _as_list(orders_response.get('output'))]
    orders = [item for item in orders if item is not None]

    cost_basis = _first_number(summary, ('pchs_amt_smtl_amt', 'pchs_amt'))
    if cost_basis is None:
        cost_basis = _snapshot_total(positions, 'cost_basis')
    unrealized_pl = _first_number(summary, ('evlu_pfls_smtl_amt', 'evlu_pfls_amt'))
    if unrealized_pl is None:
        unrealized_pl = _snapshot_total(positions, 'unrealized_pl')
    total_asset_value = _first_number(summary, ('tot_evlu_amt', 'nass_amt', 'tot_asst_amt'))
    stock_value = _first_number(summary, ('scts_evlu_amt',))
    cash = _first_number(summary, ('dnca_tot_amt', 'cash'))
    buying_power = _first_number(summary, ('ord_psbl_cash', 'ord_psbl_amt', 'ord_psbl_cash_amt'))

    return {
        'account': {
            'currency': 'KRW',
            'cash': cash,
            'buying_power': buying_power,
            'equity': total_asset_value,
            'portfolio_value': total_asset_value,
            'stock_evaluation_amount': stock_value,
            'withdrawable_cash': _first_number(summary, ('wdrw_psbl_tot_amt',)),
            'd1_cash': _first_number(summary, ('nxdy_excc_amt',)),
            'd2_cash': _first_number(summary, ('d2_cash', 'd2_excc_amt')),
            'unrealized_pl': unrealized_pl,
            'unrealized_pl_pct': _percentage(unrealized_pl, cost_basis),
        },
        'positions': positions,
        'positions_reliable': all(
            quantity is not None and math.isfinite(quantity) and quantity >= 0
            for quantity in (_first_number(row, ('hldg_qty', 'qty')) for row in _as_list(balance_response.get('output1')))
        ),
        'open_orders': orders,
        'open_orders_reliable': all(item['order_status_verified'] for item in orders),
    }


def _normalize_kis_position(row: Any) -> dict[str, Any] | None:
    item = _as_dict(row)
    quantity = _first_number(item, ('hldg_qty', 'qty')) or 0
    if quantity <= 0:
        return None
    avg_price = _first_number(item, ('pchs_avg_pric', 'avg_prvs'))
    cost_basis = _first_number(item, ('pchs_amt', 'pchs_amt_smtl_amt'))
    if cost_basis is None and avg_price is not None:
        cost_basis = quantity * avg_price
    current_price = _first_number(item, ('prpr', 'stck_prpr'))
    market_value = _first_number(item, ('evlu_amt', 'scts_evlu_amt'))
    if market_value is None and current_price is not None:
        market_value = quantity * current_price
    unrealized_pl = _first_number(item, ('evlu_pfls_amt', 'evlu_pfls'))
    symbol = _first_text(item, ('pdno', 'symbol')) or ''
    return {
        'symbol': symbol,
        'name': _first_text(item, ('prdt_name', 'name')),
        'quantity': quantity,
        'available_quantity': _first_number(item, ('ord_psbl_qty', 'hldg_qty', 'qty')),
        'avg_price': avg_price,
        'current_price': current_price,
        'market_value': market_value,
        'cost_basis': cost_basis,
        'unrealized_pl': unrealized_pl,
        'unrealized_pl_pct': _percentage(unrealized_pl, cost_basis),
    }


def _normalize_alpaca_order(row: Any) -> dict[str, Any] | None:
    item = _as_dict(row)
    quantity = _number(item.get('qty'))
    filled = _number(item.get('filled_qty'))
    remaining = None
    if quantity is not None and filled is not None:
        remaining = max(quantity - filled, 0)
    return {
        'broker_order_id': _first_text(item, ('id', 'order_id')) or '',
        'symbol': _first_text(item, ('symbol',)) or '',
        'side': _first_text(item, ('side',)) or '',
        'quantity': quantity,
        'filled_quantity': filled,
        'remaining_quantity': remaining,
        'order_type': _first_text(item, ('type', 'order_type')),
        'status': _first_text(item, ('status',)) or '',
        'submitted_at': _first_text(item, ('submitted_at',)),
    }


def _require_kis_read_response(response) -> dict[str, Any]:
    from app.brokers.kis_request_coordinator import classify_kis_failure

    status = _status_code(response)
    if status in {401, 403}:
        raise UserBrokerAuthenticationError('user KIS authentication failed',
            details={'http_status': status, 'error_type': 'authentication_error'})
    if status >= 400:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        fields = safe_balance_response_fields(payload)
        failure = classify_kis_failure(status=status, payload=fields, headers=getattr(response, 'headers', None))
        raise UserBrokerUnavailableError(
            'user KIS account request failed',
            details={'http_status': status, 'error_type': 'http_error', 'msg_cd': fields.get('msg_cd'),
                     'retry_after_seconds': failure.retry_after if failure and failure.retry_after else None},
        )
    try:
        payload = response.json()
    except Exception as exc:
        raise UserBrokerUnavailableError(
            'user KIS response was invalid',
            details={'error_type': 'invalid_json'},
        ) from exc
    if not isinstance(payload, dict):
        raise UserBrokerUnavailableError(
            'user KIS response had an unexpected shape',
            details={'error_type': 'unexpected_shape'},
        )
    if str(payload.get('rt_cd', '0') or '0') not in {'', '0'}:
        if _kis_auth_failure(payload):
            raise UserBrokerAuthenticationError('user KIS authentication failed')
        raise UserBrokerUnavailableError(
            'user KIS account request failed',
            details={
                'msg_cd': str(payload.get('msg_cd') or ''),
                'error_type': 'kis_read_rejected',
            },
        )
    return payload


def _require_kis_balance_shape(payload: Mapping[str, Any]) -> None:
    summary = payload.get('output2')
    positions = payload.get('output1')
    summary_rows = summary if isinstance(summary, list) else [summary]
    if (
        not isinstance(positions, list)
        or not isinstance(summary, (list, dict))
        or any(not isinstance(row, dict) for row in positions)
        or any(not isinstance(row, dict) for row in summary_rows)
    ):
        raise UserBrokerUnavailableError(
            'user KIS account response had an unexpected shape',
            details={'error_type': 'unexpected_shape'},
        )


def _require_kis_open_orders_shape(payload: Mapping[str, Any]) -> None:
    orders = payload.get('output')
    if (
        not isinstance(orders, list)
        or any(not isinstance(row, dict) for row in orders)
    ):
        raise UserBrokerUnavailableError(
            'user KIS open orders response had an unexpected shape',
            details={'error_type': 'unexpected_shape'},
        )


def _require_kis_order_response(response) -> dict[str, Any]:
    status = _status_code(response)
    if status in {401, 403}:
        raise UserBrokerAuthenticationError('user KIS authentication failed')
    if status >= 400:
        raise UserBrokerUnavailableError(
            'user KIS order request failed',
            details={'error_type': 'http_error', 'http_status': status},
        )
    try:
        payload = response.json()
    except Exception as exc:
        raise UserBrokerUnavailableError(
            'user KIS order response was invalid',
            details={'error_type': 'invalid_json', 'http_status': status},
        ) from exc
    if not isinstance(payload, dict):
        raise UserBrokerUnavailableError(
            'user KIS order response had an unexpected shape',
            details={'error_type': 'unexpected_shape', 'http_status': status},
        )
    if str(payload.get('rt_cd', '0') or '0') not in {'', '0'}:
        if _kis_auth_failure(payload):
            raise UserBrokerAuthenticationError('user KIS authentication failed')
        raise UserBrokerUnavailableError(
            'user KIS order request rejected',
            details={
                'error_type': 'kis_order_rejected',
                'http_status': status,
                'rt_cd': payload.get('rt_cd'),
                'msg_cd': payload.get('msg_cd'),
                'msg1': payload.get('msg1'),
            },
        )
    return payload

def _kis_auth_failure(value: Any) -> bool:
    status = _status_code(value)
    if not hasattr(value, 'get'):
        try:
            value = value.json()
        except Exception:
            return status in {401, 403}
    if not isinstance(value, Mapping):
        return status in {401, 403}
    msg_cd = str(value.get('msg_cd') or '').strip()
    if msg_cd in {'EGW00201', 'EGW00215'} or status == 429:
        return False
    message = str(value.get('msg1') or '').strip().lower()
    return status in {401, 403} or msg_cd == 'EGW00123' or 'token expired' in message or 'expired token' in message


def _parse_expiration(payload: Mapping[str, Any], issued_at: datetime) -> datetime:
    raw = payload.get('access_token_token_expired') or payload.get('expires_at')
    if raw:
        text = str(raw).strip()
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y%m%d%H%M%S'):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=UTC)
            except ValueError:
                pass
        try:
            return datetime.fromisoformat(text.replace('Z', '+00:00')).astimezone(UTC)
        except ValueError:
            pass
    try:
        return issued_at + timedelta(seconds=int(payload.get('expires_in')))
    except (TypeError, ValueError):
        return issued_at + timedelta(hours=23)


def _credential_identity(row: UserBrokerCredential) -> str:
    updated_at = getattr(row, 'updated_at', None) or getattr(row, 'created_at', None)
    identity_value = updated_at.isoformat() if updated_at is not None else 'unknown'
    return f'{row.id}:{identity_value}'


def _first_dict(value: Any) -> dict[str, Any]:
    rows = _as_list(value)
    return _as_dict(rows[0]) if rows else {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _first_text(item: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = item.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _first_number(item: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = _number(item.get(key))
        if value is not None:
            return value
    return None


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        text = str(value).strip().replace(',', '')
        return None if not text else float(text)
    except (TypeError, ValueError):
        return None


def _snapshot_total(positions: list[dict], key: str) -> float | None:
    values = [position[key] for position in positions]
    if current_request_source() in {'user_dashboard', 'login_account_refresh'} and any(
        value is None or not math.isfinite(value) for value in values
    ):
        return None
    return sum(value or 0 for value in values)


def _percentage(value: float | None, cost_basis: float | None) -> float | None:
    if value is None or cost_basis is None or cost_basis == 0:
        return None
    return (value / cost_basis) * 100.0


def _normalize_side(value: str | None) -> str:
    text = str(value or '').strip().lower()
    if text in {'02', 'buy'}:
        return 'buy'
    if text in {'01', 'sell'}:
        return 'sell'
    return text or 'unknown'


def _status_code(value: Any) -> int:
    try:
        return int(getattr(value, 'status_code', 0) or 0)
    except (TypeError, ValueError):
        return 0


def _now() -> datetime:
    return datetime.now(UTC)


def _normalize_kis_order(row: Any) -> dict[str, Any] | None:
    item = _as_dict(row)
    quantity = _first_number(item, ('ord_qty',))
    # TTTC0084R supplies tot_ccld_qty and psbl_qty, not a status field.
    # psbl_qty is amend/cancel capacity; q - psbl_qty is NOT filled quantity.
    filled = _first_number(item, ('tot_ccld_qty', 'filled_quantity'))
    remaining = _first_number(item, ('rmn_qty', 'remaining_quantity', 'psbl_qty'))
    cancelable = _first_number(item, ('psbl_qty',))
    explicit = str(item.get('status') or '').strip().lower()
    status = 'unknown'
    values = [value for value in (quantity, filled, remaining, cancelable) if value is not None]
    valid = all(math.isfinite(value) and value >= 0 for value in values)
    if quantity is not None and filled is not None and filled > quantity:
        valid = False
    if quantity is not None and remaining is not None and remaining > quantity:
        valid = False
    if valid:
        if explicit in {'canceled', 'cancelled', 'rejected', 'expired'}:
            status = explicit
        elif str(item.get('cncl_yn') or '').upper() == 'Y':
            status = 'canceled'
        elif quantity is not None and filled is not None and filled >= quantity > 0:
            status = 'filled' if remaining in {None, 0} else 'unknown'
        elif explicit == 'filled' and remaining in {None, 0} and filled is None:
            status = 'filled'
        elif remaining == 0 and ('rmn_qty' in item or 'remaining_quantity' in item):
            # No executable remainder is established; do not invent a fill or
            # cancellation when the broker supplies neither.
            status = 'inactive'
        elif remaining is not None and remaining > 0 and explicit != 'filled':
            status = 'partially_filled' if filled is not None and filled > 0 else 'pending'
    side = _normalize_side(_first_text(item, ('sll_buy_dvsn_cd', 'sll_buy_dvsn_name')))
    broker_order_id = _first_text(item, ('odno', 'order_id')) or ''
    symbol = _first_text(item, ('pdno', 'symbol')) or ''
    verified = (valid and status != 'unknown' and side in {'buy', 'sell'}
                and bool(broker_order_id) and len(symbol) == 6 and symbol.isdigit())
    return {
        'broker_order_id': broker_order_id,
        'symbol': symbol,
        'name': _first_text(item, ('prdt_name', 'name')),
        'side': side,
        'quantity': quantity,
        'filled_quantity': filled,
        'remaining_quantity': remaining,
        'order_price': _first_number(item, ('ord_unpr', 'order_price')),
        'cancelable_quantity': cancelable,
        'status': status,
        'order_status_verified': verified,
        'order_state_source': 'kis_quantities',
        'submitted_at': _first_text(item, ('ord_tmd', 'submitted_at')),
    }


def _normalize_alpaca_snapshot(
    account_raw: Any,
    positions_raw: Any,
    orders_raw: Any,
) -> dict[str, Any]:
    account_item = _as_dict(account_raw)
    positions = [_normalize_alpaca_position(row) for row in _as_list(positions_raw)]
    positions = [item for item in positions if item is not None]
    orders = [_normalize_alpaca_order(row) for row in _as_list(orders_raw)]
    orders = [item for item in orders if item is not None]
    cost_basis = _snapshot_total(positions, 'cost_basis')
    unrealized_pl = _snapshot_total(positions, 'unrealized_pl')
    return {
        'account': {
            'currency': _first_text(account_item, ('currency',)) or 'USD',
            'cash': _number(account_item.get('cash')),
            'buying_power': _number(account_item.get('buying_power')),
            'equity': _number(account_item.get('equity')),
            'portfolio_value': _number(account_item.get('portfolio_value')),
            'unrealized_pl': unrealized_pl,
            'unrealized_pl_pct': _percentage(unrealized_pl, cost_basis),
        },
        'positions': positions,
        'open_orders': orders,
    }


def _normalize_alpaca_position(row: Any) -> dict[str, Any] | None:
    item = _as_dict(row)
    quantity = _number(item.get('qty'))
    if quantity is None or quantity == 0:
        return None
    avg_price = _number(item.get('avg_entry_price'))
    cost_basis = _number(item.get('cost_basis'))
    if cost_basis is None and avg_price is not None:
        cost_basis = abs(quantity) * avg_price
    unrealized_pl = _number(item.get('unrealized_pl'))
    return {
        'symbol': _first_text(item, ('symbol',)) or '',
        'name': _first_text(item, ('name',)),
        'quantity': quantity,
        'available_quantity': quantity,
        'avg_price': avg_price,
        'current_price': _number(item.get('current_price')),
        'market_value': _number(item.get('market_value')),
        'cost_basis': cost_basis,
        'unrealized_pl': unrealized_pl,
        'unrealized_pl_pct': _percentage(unrealized_pl, cost_basis),
    }
