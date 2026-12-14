import 'dart:convert';

import 'package:http/http.dart' as http;

import '../config/app_config.dart';
import 'default_http_client.dart';
import '../../models/agent_chat_conversation.dart';
import '../../models/agent_chat_live_order_action.dart';
import '../../models/agent_chat_live_order_readiness.dart';
import '../../models/agent_chat_message.dart';
import '../../models/agent_chat_send_response.dart';
import '../../models/agent_chat_v2_response.dart';
import '../../models/agent_chat_strategy_action.dart';
import '../../models/agent_command.dart';
import '../../models/agent_operations.dart';
import '../../models/agent_plan.dart';
import '../../models/agent_review_queue.dart';
import '../../models/agent_run.dart';
import '../../models/automation_mode_control.dart';
import '../../models/automation_today_decisions.dart';
import '../../models/automation_release.dart';
import '../../models/automation_soak_test.dart';
import '../../models/auto_exit_candidate.dart';
import '../../models/auto_buy_live_phase1.dart';
import '../../models/auto_sell_live_phase1.dart';
import '../../models/broker_sync_watchdog.dart';
import '../../models/candidate.dart';
import '../../models/daily_ops_summary.dart';
import '../../models/agent_live_prefill.dart';
import '../../models/kis_auto_readiness.dart';
import '../../models/kis_auto_simulator_result.dart';
import '../../models/kis_buy_shadow_decision.dart';
import '../../models/kis_exit_shadow_decision.dart';
import '../../models/kis_limited_auto_buy.dart';
import '../../models/kis_limited_auto_buy_execution_review.dart';
import '../../models/kis_limited_auto_buy_review.dart';
import '../../models/kis_limited_auto_sell.dart';
import '../../models/kis_single_symbol_trading_result.dart';
import '../../models/kis_shadow_exit_review.dart';
import '../../models/kis_shadow_exit_review_queue.dart';
import '../../models/kis_live_exit_preflight.dart';
import '../../models/kis_scheduler_dry_run_orchestration.dart';
import '../../models/kis_scheduler_dry_run_review.dart';
import '../../models/kis_scheduler_guarded_sell.dart';
import '../../models/kis_scheduler_guarded_buy.dart';
import '../../models/kis_scheduler_guarded_sell_review.dart';
import '../../models/kis_scheduler_readiness.dart';
import '../../models/kis_scheduler_simulation.dart';
import '../../models/kis_scheduler_live.dart';
import '../../models/kis_manual_order_result.dart';
import '../../models/kis_manual_order_safety_status.dart';
import '../../models/log_items.dart';
import '../../models/managed_position.dart';
import '../../models/market_watchlist.dart';
import '../../models/market_regime.dart';
import '../../models/manual_trading_run_result.dart';
import '../../models/order_validation_result.dart';
import '../../models/operator_alerts.dart';
import '../../models/ops_production_readiness.dart';
import '../../models/ops_settings.dart';
import '../../models/operation_mode.dart';
import '../../models/portfolio_orchestrator.dart';
import '../../models/portfolio_summary.dart';
import '../../models/trade_fill_history.dart';
import '../../models/position_exit_review.dart';
import '../../models/position_lifecycle.dart';
import '../../models/position_management_dry_run.dart';
import '../../models/scheduler_status.dart';
import '../../models/strategy_profile.dart';
import '../../models/automation_strategy_profile.dart';
import '../../models/strategy_auto_buy_operations.dart';
import '../../models/strategy_auto_buy_promotion.dart';
import '../../models/strategy_auto_buy_scheduler.dart';
import '../../models/strategy_performance.dart';
import '../../models/strategy_risk.dart';
import '../../models/strategy_dry_run_auto_buy.dart';
import '../../models/strategy_live_auto_buy.dart';
import '../../models/strategy_live_auto_exit.dart';
import '../../models/trading_run.dart';
import '../../models/watchlist_run_result.dart';
import '../../models/auth_session.dart';
import '../../models/user_broker_credential.dart';
import '../../models/user_broker_account_snapshot.dart';
import '../../models/user_watchlist_item.dart';

class ApiRequestException implements Exception {
  const ApiRequestException(this.message, {this.statusCode, this.detail});

  final String message;
  final int? statusCode;
  final Map<String, dynamic>? detail;

  @override
  String toString() => message;
}

class ApiClient {
  ApiClient({http.Client? client})
      : _client = client ?? createDefaultHttpClient();

  final http.Client _client;

  Future<TradeFillPage> fetchTradeFills({
    required String provider,
    bool userScoped = false,
    String period = 'today',
    int offset = 0,
    String? asOf,
  }) async {
    final query = Uri(queryParameters: {
      if (provider != 'kis') 'provider': provider,
      'period': provider == 'kis' && period == 'today' ? 'day' : period,
      'limit': '20',
      'offset': '$offset',
      if (asOf != null) 'as_of': asOf,
    }).query;
    final path = provider == 'kis'
        ? userScoped
            ? '/users/me/trading/executions'
            : '/kis/account/executions'
        : '/trading/fills';
    return TradeFillPage.fromJson(await _getJsonNoCache('$path?$query'));
  }

  static const _kisLiveConfirmationPhrase =
      'I UNDERSTAND THIS WILL PLACE A REAL KIS ORDER';

  static int _readInt(Object? value, int fallback) {
    if (value is num) return value.toInt();
    return int.tryParse(value?.toString() ?? '') ?? fallback;
  }

  static double? _readNullableDouble(Object? value) {
    if (value == null) return null;
    if (value is num) return value.toDouble();
    final text = value.toString().trim().replaceAll(',', '');
    if (text.isEmpty) return null;
    return double.tryParse(text);
  }

  static String? _readNullableString(Object? value) {
    final text = value?.toString().trim();
    if (text == null || text.isEmpty) return null;
    return text;
  }

  static bool _looksLikeTokenExpired(String? value) {
    final text = value?.toLowerCase() ?? '';
    return text.contains('egw00123') ||
        text.contains('token expired') ||
        text.contains('expired token') ||
        text.contains('기간만료 token') ||
        text.contains('만료 token');
  }

  Future<Map<String, dynamic>> _getJson(String path) async {
    final r = await _client.get(Uri.parse('${AppConfig.baseUrl}$path'));
    if (r.statusCode >= 400) throw _apiRequestExceptionFromResponse(r);
    return _decodeJsonMapResponse(r);
  }

  Future<Map<String, dynamic>> _getJsonNoCache(String path) async {
    final baseUri = Uri.parse('${AppConfig.baseUrl}$path');
    final queryParameters = Map<String, String>.from(baseUri.queryParameters);
    queryParameters['_ts'] = DateTime.now().millisecondsSinceEpoch.toString();
    final uri = baseUri.replace(queryParameters: queryParameters);
    final r = await _client.get(uri, headers: const {
      'Cache-Control': 'no-cache',
      'Pragma': 'no-cache',
    });
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return _decodeJsonMapResponse(r);
  }

  Future<Map<String, dynamic>> _postJson(String path) async {
    final r = await _client.post(Uri.parse('${AppConfig.baseUrl}$path'));
    if (r.statusCode >= 400) throw _apiRequestExceptionFromResponse(r);
    return _decodeJsonMapResponse(r);
  }

  Future<Map<String, dynamic>> _postJsonBody(
      String path, Map<String, dynamic> body) async {
    final r = await _client.post(
      Uri.parse('${AppConfig.baseUrl}$path'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return _decodeJsonMapResponse(r);
  }

  Future<Map<String, dynamic>> _putJsonBody(
      String path, Map<String, dynamic> body) async {
    final r = await _client.put(
      Uri.parse('${AppConfig.baseUrl}$path'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return _decodeJsonMapResponse(r);
  }

  Future<Map<String, dynamic>> _patchJsonBody(
      String path, Map<String, dynamic> body) async {
    final r = await _client.patch(
      Uri.parse('${AppConfig.baseUrl}$path'),
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return _decodeJsonMapResponse(r);
  }

  Future<Map<String, dynamic>> _deleteJson(String path) async {
    final r = await _client.delete(
      Uri.parse('${AppConfig.baseUrl}$path'),
      headers: const {'Content-Type': 'application/json'},
    );
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return _decodeJsonMapResponse(r);
  }

  Future<void> _post(String path) async {
    final r = await _client.post(Uri.parse('${AppConfig.baseUrl}$path'));
    if (r.statusCode >= 400) throw _apiRequestExceptionFromResponse(r);
  }

  Future<AuthSessionState> fetchAuthMe() async {
    final payload = await _getJsonNoCache('/auth/me');
    return AuthSessionState.fromJson(payload);
  }

  Future<AuthSessionState> fetchAuthState() => fetchAuthMe();

  Future<void> setupAdmin({
    required String username,
    required String setupCode,
    required String newPassword,
    required String confirmPassword,
  }) async {
    await _postJsonBody('/auth/setup', {
      'username': username,
      'setup_code': setupCode,
      'new_password': newPassword,
      'confirm_password': confirmPassword,
    });
  }

  Future<void> resetAdminPassword({
    required String username,
    required String setupCode,
    required String newPassword,
    required String confirmPassword,
  }) async {
    await _postJsonBody('/auth/reset-password', {
      'username': username,
      'setup_code': setupCode,
      'new_password': newPassword,
      'confirm_password': confirmPassword,
    });
  }

  Future<void> registerUser({
    required String username,
    required String setupCode,
    required String newPassword,
    required String confirmPassword,
  }) async {
    await _postJsonBody('/auth/register', {
      'username': username,
      'setup_code': setupCode,
      'new_password': newPassword,
      'confirm_password': confirmPassword,
    });
  }

  Future<void> loginAdmin({
    required String username,
    required String password,
  }) async {
    await _postJsonBody('/auth/login', {
      'username': username,
      'password': password,
    });
  }

  Future<void> login({
    required String username,
    required String password,
  }) =>
      loginAdmin(username: username, password: password);

  Future<void> logout() async {
    await _postJson('/auth/logout');
  }

  Future<void> changeAdminPassword({
    required String currentPassword,
    required String newPassword,
    required String confirmPassword,
  }) async {
    await _putJsonBody('/auth/password', {
      'current_password': currentPassword,
      'new_password': newPassword,
      'confirm_password': confirmPassword,
    });
  }

  Future<void> changePassword({
    required String currentPassword,
    required String newPassword,
    required String confirmPassword,
  }) =>
      changeAdminPassword(
        currentPassword: currentPassword,
        newPassword: newPassword,
        confirmPassword: confirmPassword,
      );

  Future<List<AuthUser>> fetchAdminUsers() async {
    final payload = await _getJsonNoCache('/admin/users');
    final raw = payload['users'] ?? payload['items'];
    if (raw is! List) return const [];
    return raw
        .whereType<Map>()
        .map((item) => AuthUser.fromJson(Map<String, dynamic>.from(item)))
        .toList();
  }

  Future<AuthUser> createAdminUser({required String username}) async {
    final payload = await _postJsonBody('/admin/users', {'username': username});
    return AuthUser.fromJson(payload);
  }

  Future<AuthUser> updateAdminUserStatus({
    required int userId,
    required bool enabled,
  }) async {
    final payload = await _putJsonBody(
      '/admin/users/$userId/status',
      {'enabled': enabled},
    );
    return AuthUser.fromJson(payload);
  }

  Future<Map<String, dynamic>> fetchAdminAccountDetail(int userId) =>
      _getJsonNoCache('/admin/users/$userId');

  Future<Map<String, dynamic>> fetchAdminAccountLimitUsage(int userId) =>
      _getJsonNoCache('/admin/users/$userId/trading-limits/usage');

  Future<Map<String, dynamic>> updateAdminAccountTradingLimits({
    required int userId,
    required double? maxTotalExposureKrw,
    required double? maxPositionNotionalKrw,
  }) =>
      _putJsonBody('/admin/users/$userId/trading-limits', {
        'max_total_exposure_krw': maxTotalExposureKrw,
        'max_position_notional_krw': maxPositionNotionalKrw,
      });

  Future<Map<String, dynamic>> fetchUserSettings() async {
    final payload = await _getJsonNoCache('/users/me/settings');
    final raw = payload['settings'] ?? payload['settings_json'];
    return raw is Map ? Map<String, dynamic>.from(raw) : <String, dynamic>{};
  }

  Future<Map<String, dynamic>> updateUserSettings(
    Map<String, dynamic> settings,
  ) async {
    final payload = await _putJsonBody(
      '/users/me/settings',
      {'settings': settings},
    );
    final raw = payload['settings'] ?? payload['settings_json'];
    return raw is Map ? Map<String, dynamic>.from(raw) : settings;
  }

  Future<Map<String, dynamic>> fetchUserTradingSettings() async {
    return _getJsonNoCache('/users/me/trading/settings');
  }

  Future<Map<String, dynamic>> fetchUserTradingRiskStatus({
    required String provider,
    required String market,
  }) =>
      _getJsonNoCache(
          '/users/me/trading/risk-status?provider=$provider&market=$market');

  Future<Map<String, dynamic>> updateUserTradingSettings({
    String? tradingMode,
    int? maxDailyTrades,
    double? maxDailyLossPct,
    double? maxPositionPct,
    int? maxOpenPositions,
    bool? liveTradingEnabled,
    bool? killSwitch,
    bool? autoTradingEnabled,
    String? autoTradingProvider,
    bool? autoLiveConfirmed,
    bool confirmAutoLive = false,
  }) async {
    final body = <String, dynamic>{
      if (tradingMode != null) 'trading_mode': tradingMode,
      if (maxDailyTrades != null) 'max_daily_trades': maxDailyTrades,
      if (maxDailyLossPct != null) 'max_daily_loss_pct': maxDailyLossPct,
      if (maxPositionPct != null) 'max_position_pct': maxPositionPct,
      if (maxOpenPositions != null) 'max_open_positions': maxOpenPositions,
      if (liveTradingEnabled != null)
        'live_trading_enabled': liveTradingEnabled,
      if (killSwitch != null) 'kill_switch': killSwitch,
      if (autoTradingEnabled != null)
        'auto_trading_enabled': autoTradingEnabled,
      if (autoTradingProvider != null)
        'auto_trading_provider': autoTradingProvider,
      if (autoLiveConfirmed != null) 'auto_live_confirmed': autoLiveConfirmed,
      if (confirmAutoLive) 'confirm_auto_live': true,
    };
    return _patchJsonBody('/users/me/trading/settings', body);
  }

  Future<Map<String, dynamic>> enableUserLiveTrading() {
    return _postJsonBody(
      '/users/me/trading/settings/live-order/enable',
      const <String, dynamic>{},
    );
  }

  Future<Map<String, dynamic>> disableUserLiveTrading() {
    return _postJsonBody(
      '/users/me/trading/settings/live-order/disable',
      const <String, dynamic>{},
    );
  }

  Future<Map<String, dynamic>> confirmUserAutomaticLiveTrading() {
    return _postJsonBody(
      '/users/me/trading/settings/auto-live/confirm',
      const <String, dynamic>{},
    );
  }

  Future<Map<String, dynamic>> runUserTradingOnce({
    required String provider,
    required String symbol,
    bool confirmLive = false,
  }) async {
    return _postJsonBody('/users/me/trading/run-once', {
      'provider': provider,
      'symbol': symbol,
      'confirm_live': confirmLive,
    });
  }

  Future<List<UserWatchlistItem>> fetchUserWatchlist() async {
    final payload = await _getJsonNoCache('/users/me/watchlist');
    final raw = payload['watchlist'] ?? payload['items'];
    if (raw is! List) return const [];
    return raw
        .whereType<Map>()
        .map((item) => UserWatchlistItem.fromJson(
              Map<String, dynamic>.from(item),
            ))
        .toList();
  }

  Future<UserWatchlistItem> addUserWatchlist({
    required String symbol,
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _postJsonBody('/users/me/watchlist', {
      'symbol': symbol,
      'provider': provider,
      'market': market,
    });
    return UserWatchlistItem.fromJson(payload);
  }

  Future<void> removeUserWatchlist(String symbol) async {
    await _deleteJson('/users/me/watchlist/${Uri.encodeComponent(symbol)}');
  }

  Future<List<UserBrokerCredential>> fetchUserBrokers() async {
    final payload = await _getJsonNoCache('/users/me/brokers');
    final raw = payload['brokers'] ?? payload['items'];
    if (raw is! List) return const [];
    return raw
        .whereType<Map>()
        .map((item) => UserBrokerCredential.fromJson(
              Map<String, dynamic>.from(item),
            ))
        .toList();
  }

  Future<UserBrokerCredential> fetchUserBroker(String provider) async {
    final payload = await _getJsonNoCache('/users/me/brokers/$provider');
    return UserBrokerCredential.fromJson(payload);
  }

  Future<UserBrokerAccountSnapshot> getMyBrokerAccountSnapshot(
    String provider, {
    bool loginRefresh = false,
  }) async {
    final normalizedProvider = provider.trim().toLowerCase();
    final payload = await _getJsonNoCache(
      '/users/me/brokers/${Uri.encodeComponent(normalizedProvider)}/account'
      '${loginRefresh ? '?refresh_source=login' : ''}',
    );
    return UserBrokerAccountSnapshot.fromJson(payload);
  }

  Future<UserBrokerCredential> saveUserBroker(
    String provider,
    Map<String, dynamic> credentials,
  ) async {
    final payload = await _putJsonBody(
      '/users/me/brokers/$provider',
      credentials,
    );
    return UserBrokerCredential.fromJson(payload);
  }

  Future<Map<String, dynamic>> validateUserBroker(String provider) async {
    return _postJson('/users/me/brokers/$provider/validate');
  }

  Future<void> removeUserBroker(String provider) async {
    await _deleteJson('/users/me/brokers/$provider');
  }

  Future<PortfolioSummary> fetchPortfolioSummary() async {
    final uri = Uri.parse('${AppConfig.baseUrl}/portfolio/summary').replace(
      queryParameters: {
        '_ts': DateTime.now().millisecondsSinceEpoch.toString(),
      },
    );

    Future<Map<String, dynamic>?> loadAccount() async {
      try {
        return await _getJsonNoCache('/account')
            .timeout(const Duration(seconds: 10));
      } on Exception {
        return null;
      }
    }

    try {
      final [portfolioResponse, accountResponse] = await Future.wait<Object?>([
        _client.get(uri, headers: const {
          'Cache-Control': 'no-cache',
          'Pragma': 'no-cache',
        }),
        loadAccount(),
      ]);
      final r = portfolioResponse as http.Response;
      final account = accountResponse as Map<String, dynamic>?;
      final portfolioUnavailable = r.statusCode == 404 || r.statusCode == 204;
      if (r.statusCode >= 400 && !portfolioUnavailable) {
        throw _apiRequestExceptionFromResponse(r);
      }

      final portfolio = portfolioUnavailable
          ? const <String, dynamic>{}
          : _decodeJsonMapResponse(r,
              invalidMessage: 'Invalid portfolio summary response.');
      final cash =
          account?['cash'] ?? portfolio['cash'] ?? portfolio['cash_balance'];
      final equity = account?['portfolio_value'] ??
          account?['equity'] ??
          portfolio['total_asset_value'];
      final buyingPower =
          account?['buying_power'] ?? portfolio['orderable_cash'];
      return PortfolioSummary.fromJson({
        ...portfolio,
        'environment': 'paper',
        'cash': cash,
        'total_asset_value': equity,
        'orderable_cash': buyingPower,
        'balance_unavailable':
            cash == null && equity == null && buyingPower == null,
        'positions_unavailable': portfolioUnavailable ||
            portfolio['positions'] is! List ||
            portfolio['positions_unavailable'] == true,
        'open_orders_unavailable': portfolioUnavailable ||
            portfolio['pending_orders'] is! List ||
            portfolio['open_orders_unavailable'] == true,
      });
    } on http.ClientException {
      return PortfolioSummary.empty(
        cashKnown: false,
        balanceUnavailable: true,
        positionsUnavailable: true,
        openOrdersUnavailable: true,
      );
    }
  }

  Future<PortfolioSummary> fetchUsPortfolioSummary() => fetchPortfolioSummary();
  Future<MarketRegime> fetchMarketRegime() async {
    final payload = await _getJsonNoCache('/market-regime/current');
    return MarketRegime.fromJson(payload);
  }

  Future<PortfolioSummary> fetchPortfolioSummaryForMarket(String market) {
    return market.trim().toUpperCase() == 'KR'
        ? fetchKrPortfolioSummary()
        : fetchUsPortfolioSummary();
  }

  Future<PortfolioSummary> fetchKrPortfolioSummary(
      {bool loginRefresh = false}) async {
    final query = loginRefresh ? '?refresh_source=login' : '';
    final results = await Future.wait([
      _fetchKrPortfolioEndpoint('/kis/account/balance$query'),
      _fetchKrPortfolioEndpoint('/kis/account/positions$query'),
      _fetchKrPortfolioEndpoint('/kis/account/open-orders$query'),
    ]);
    final [balanceResult, positionsResult, ordersResult] = results;

    Map<String, dynamic>? knownPayload(_KrPortfolioEndpointResult result) {
      return result.payload?['data_status'] == 'unavailable'
          ? null
          : result.payload;
    }

    final balance = knownPayload(balanceResult);
    final positionsResponse = knownPayload(positionsResult);
    final ordersResponse = knownPayload(ordersResult);
    final positionsPayload =
        positionsResponse?['positions'] is List ? positionsResponse : null;
    final ordersPayload =
        ordersResponse?['orders'] is List ? ordersResponse : null;

    final rawPositions =
        positionsPayload?['positions'] as List<dynamic>? ?? const [];
    final positions = rawPositions
        .whereType<Map>()
        .map((item) => PositionSummary.fromJson(
            Map<String, dynamic>.from(item.cast<String, dynamic>())))
        .map(_normalizeKrPositionSummary)
        .toList();

    final rawOrders = ordersPayload?['orders'] as List<dynamic>? ?? const [];
    final pendingOrders = rawOrders
        .whereType<Map>()
        .map((item) => PendingOrderSummary.fromJson(
            Map<String, dynamic>.from(item.cast<String, dynamic>())))
        .toList();

    final summedCostBasis = positions.fold<double>(
        0, (total, position) => total + position.costBasis);
    final summedMarketValue = positions.fold<double>(
        0, (total, position) => total + position.marketValue);
    final summedUnrealizedPl = positions.fold<double>(
        0, (total, position) => total + position.unrealizedPl);

    final totalCostBasis =
        _readNullableDouble(balance?['purchase_amount']) ?? summedCostBasis;
    final totalAssetValue = _readNullableDouble(balance?['total_asset_value']);
    final stockEvaluationAmount =
        _readNullableDouble(balance?['stock_evaluation_amount']);
    final totalMarketValue = stockEvaluationAmount ??
        _readNullableDouble(balance?['total_market_value']) ??
        summedMarketValue;
    final totalUnrealizedPl =
        _readNullableDouble(balance?['unrealized_pl']) ?? summedUnrealizedPl;
    final totalUnrealizedPlpc =
        totalCostBasis > 0 ? totalUnrealizedPl / totalCostBasis : 0.0;
    final cashBalance = _readNullableDouble(balance?['cash_balance']) ??
        _readNullableDouble(balance?['cash']) ??
        _readNullableDouble(balance?['dnca_tot_amt']);
    final authDetails = _krPortfolioAuthDetails([
      balanceResult.error,
      positionsResult.error,
      ordersResult.error,
    ]);
    final stalePayloads = [balance, positionsPayload, ordersPayload]
        .where((payload) => payload?['data_status'] == 'stale');
    final staleDates = stalePayloads
        .map((payload) => DateTime.tryParse(
            _readNullableString(payload?['last_success_at']) ?? ''))
        .whereType<DateTime>()
        .toList()
      ..sort();
    final accountSnapshotAt = DateTime.tryParse(
        _readNullableString(balance?['last_success_at']) ?? '');

    return PortfolioSummary(
      currency: 'KRW',
      positionsCount: _readInt(positionsPayload?['count'], positions.length),
      pendingOrdersCount:
          _readInt(ordersPayload?['count'], pendingOrders.length),
      totalCostBasis: totalCostBasis,
      totalMarketValue: totalMarketValue,
      totalUnrealizedPl: totalUnrealizedPl,
      totalUnrealizedPlpc: totalUnrealizedPlpc,
      cash: cashBalance ?? 0,
      positions: positions,
      pendingOrders: pendingOrders,
      totalAssetValue: totalAssetValue,
      stockEvaluationAmount: stockEvaluationAmount,
      cashBalance: cashBalance,
      withdrawableCash: _readNullableDouble(balance?['withdrawable_cash']),
      orderableCash: _readNullableDouble(balance?['orderable_cash']),
      orderableCashStatus:
          _readNullableString(balance?['orderable_cash_status']),
      orderableCashSource:
          _readNullableString(balance?['orderable_cash_source']),
      d1Cash: _readNullableDouble(balance?['d1_cash']),
      d2Cash: _readNullableDouble(balance?['d2_cash']),
      cashKnown: cashBalance != null,
      costBasisKnown:
          _readNullableDouble(balance?['purchase_amount']) != null ||
              (positionsPayload != null &&
                  positions.every((p) => p.costBasisKnown)),
      marketValueKnown: stockEvaluationAmount != null ||
          _readNullableDouble(balance?['total_market_value']) != null ||
          (positionsPayload != null &&
              positions.every((p) => p.marketValueKnown)),
      unrealizedPlKnown:
          _readNullableDouble(balance?['unrealized_pl']) != null ||
              (positionsPayload != null &&
                  positions.every((position) => position.unrealizedPlKnown)),
      balanceUnavailable: balance == null,
      positionsUnavailable: positionsPayload == null,
      openOrdersUnavailable: ordersPayload == null,
      kisAuthErrorMessage: authDetails.message,
      nextRefreshAllowedAt: authDetails.nextRefreshAllowedAt,
      tokenExpired: authDetails.tokenExpired,
      staleAccountSnapshotAt: staleDates.isEmpty ? null : staleDates.first,
      isStale: stalePayloads.isNotEmpty,
      accountSnapshotAt: accountSnapshotAt,
      environment: _readNullableString(balanceResult.payload?['environment'] ??
          positionsResult.payload?['environment'] ??
          ordersResult.payload?['environment']),
    );
  }

  Future<_KrPortfolioEndpointResult> _fetchKrPortfolioEndpoint(
      String path) async {
    try {
      return _KrPortfolioEndpointResult.success(await _getJsonNoCache(path));
    } on ApiRequestException catch (error) {
      return _KrPortfolioEndpointResult.failure(error);
    } on http.ClientException catch (error) {
      return _KrPortfolioEndpointResult.failure(
        ApiRequestException('KIS endpoint unavailable: ${error.message}'),
      );
    } on FormatException catch (_) {
      return _KrPortfolioEndpointResult.failure(
        const ApiRequestException('Invalid KIS endpoint response.'),
      );
    }
  }

  _KrPortfolioAuthDetails _krPortfolioAuthDetails(
      Iterable<ApiRequestException?> errors) {
    var tokenExpired = false;
    String? nextRefreshAllowedAt;
    String? refreshGuardReason;
    String? msgCd;
    String? msg1;

    for (final error in errors.whereType<ApiRequestException>()) {
      final detail = error.detail ?? _apiErrorDetailFromMessage(error.message);
      final code = _readNullableString(detail['msg_cd']);
      final message = _readNullableString(detail['msg1']);
      if (msgCd == null && code != null) msgCd = code;
      if (msg1 == null && message != null) msg1 = message;
      nextRefreshAllowedAt ??=
          _readNullableString(detail['next_refresh_allowed_at']);
      refreshGuardReason ??=
          _readNullableString(detail['refresh_guard_reason']);
      tokenExpired = tokenExpired ||
          code == 'EGW00123' ||
          _looksLikeTokenExpired(message) ||
          _looksLikeTokenExpired(error.message);
    }

    if (!tokenExpired && msgCd == null && msg1 == null) {
      return const _KrPortfolioAuthDetails();
    }

    final message = tokenExpired
        ? 'KIS token expired. Portfolio data is unavailable until token refresh succeeds.'
        : [msgCd, msg1].whereType<String>().join(' ').trim();
    return _KrPortfolioAuthDetails(
      message: message.isEmpty ? 'KIS portfolio data is unavailable.' : message,
      nextRefreshAllowedAt:
          refreshGuardReason == 'too_recent' ? nextRefreshAllowedAt : null,
      tokenExpired: tokenExpired,
    );
  }

  Future<List<ManagedPosition>> fetchKisManagedPositions() async {
    final payload = await _getJsonNoCache('/kis/positions/manage');
    return KisManagedPositions.fromJson(payload).positions;
  }

  Future<ManualSellPreparation> prepareKisManualSell(String symbol) async {
    final normalized = symbol.trim();
    final payload = await _postJsonBody(
      '/kis/positions/$normalized/prepare-manual-sell',
      const {},
    );
    return ManualSellPreparation.fromJson(payload);
  }

  Future<AgentCommandParseResult> parseAgentCommand({
    required String message,
    String? conversationId,
    Map<String, dynamic>? context,
  }) async {
    final payload = await _postJsonBody('/agent/commands/parse', {
      if (conversationId != null) 'conversation_id': conversationId,
      'message': message,
      'context': context ?? const <String, dynamic>{},
    });
    return AgentCommandParseResult.fromJson(payload);
  }

  Future<AgentChatSendResponse> sendAgentChatMessage({
    required String message,
    String? conversationKey,
    Map<String, dynamic>? context,
    bool autoCreateConversation = true,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody('/agent/chat/send', {
      'conversation_key': conversationKey,
      'message': message,
      'context': context ?? const <String, dynamic>{},
      'auto_create_conversation': autoCreateConversation,
      'language': language,
      'locale': locale,
    });
    return AgentChatSendResponse.fromJson(payload);
  }

  Future<AgentChatV2Response> sendAgentChatV2Message({
    required String message,
    String? conversationKey,
    Map<String, dynamic>? context,
    bool autoCreateConversation = true,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody('/agent/chat/v2/message', {
      'conversation_key': conversationKey,
      'message': message,
      'context': context ?? const <String, dynamic>{},
      'auto_create_conversation': autoCreateConversation,
      'language': language,
      'locale': locale,
    });
    return AgentChatV2Response.fromJson(payload);
  }

  Future<StrategyProfileList> fetchStrategyProfiles() async {
    final payload = await _getJsonNoCache('/strategy/profiles');
    return StrategyProfileList.fromJson(payload);
  }

  Future<StrategyProfile> fetchActiveStrategyProfile() async {
    final payload = await _getJsonNoCache('/strategy/profiles/active');
    return StrategyProfile.fromJson(
      Map<String, dynamic>.from(payload['active_profile'] as Map),
    );
  }

  Future<StrategyProfileApplyResult> applyStrategyProfilePreset(
    String profileName,
  ) async {
    final payload = await _postJsonBody(
      '/strategy/profiles/apply-preset',
      {
        'profile_name': profileName,
        'confirm_operator_ack': true,
        'source': 'settings_ui',
      },
    );
    return StrategyProfileApplyResult.fromJson(payload);
  }

  Future<AutomationStrategyProfileList> fetchAutomationProfiles() async {
    final payload = await _getJsonNoCache('/strategy-profiles');
    return AutomationStrategyProfileList.fromJson(payload);
  }

  Future<AutomationStrategyProfileList> fetchUserAutomationProfiles() async {
    final payload = await _getJsonNoCache('/users/me/automation-profiles');
    return AutomationStrategyProfileList.fromJson(payload);
  }

  Future<AutomationStrategyProfile> fetchAutomationProfile(
      int profileId) async {
    final payload = await _getJsonNoCache('/strategy-profiles/$profileId');
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<Map<String, dynamic>> fetchAutomationCapitalState(
      int profileId) async {
    final payload =
        await _getJsonNoCache('/strategy-profiles/$profileId/capital-state');
    final state = payload['capital_state'];
    return state is Map
        ? Map<String, dynamic>.from(state)
        : <String, dynamic>{};
  }

  Future<Map<String, dynamic>> fetchUserAutomationCapitalState(
      int profileId) async {
    final payload = await _getJsonNoCache(
        '/users/me/automation-profiles/$profileId/capital-state');
    final state = payload['capital_state'];
    return state is Map
        ? Map<String, dynamic>.from(state)
        : <String, dynamic>{};
  }

  Future<Map<String, dynamic>> fetchAutomationProfileWatchlistDiagnostics(
      int profileId) {
    return _getJsonNoCache(
        '/strategy-profiles/$profileId/watchlist-diagnostics');
  }

  Future<Map<String, dynamic>> fetchAutomationProfileGptShadow(int profileId,
      {required bool userScoped}) {
    final prefix =
        userScoped ? '/users/me/automation-profiles' : '/strategy-profiles';
    return _getJsonNoCache('$prefix/$profileId/gpt-shadow');
  }

  Future<Map<String, dynamic>> fetchKisExitObservationDiagnostics() =>
      _getJsonNoCache('/kis/exit-observation/diagnostics');

  Future<Map<String, dynamic>> fetchUserAutomationProfileWatchlistDiagnostics(
      int profileId) {
    return _getJsonNoCache(
        '/users/me/automation-profiles/$profileId/watchlist-diagnostics');
  }

  Future<AutomationStrategyProfile> createAutomationProfile(
      Map<String, dynamic> body) async {
    final payload = await _postJsonBody('/strategy-profiles', body);
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<AutomationStrategyProfile> createUserAutomationProfile(
      Map<String, dynamic> body) async {
    final payload = await _postJsonBody('/users/me/automation-profiles', body);
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<AutomationStrategyProfile> updateAutomationProfile(
      int profileId, Map<String, dynamic> body) async {
    final payload = await _putJsonBody('/strategy-profiles/$profileId', body);
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<AutomationStrategyProfile> updateUserAutomationProfile(
      int profileId, Map<String, dynamic> body) async {
    final payload =
        await _putJsonBody('/users/me/automation-profiles/$profileId', body);
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<AutomationStrategyProfile> archiveAutomationProfile(
      int profileId) async {
    final payload = await _deleteJson('/strategy-profiles/$profileId');
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<AutomationStrategyProfile> archiveUserAutomationProfile(
      int profileId) async {
    final payload =
        await _deleteJson('/users/me/automation-profiles/$profileId');
    return AutomationStrategyProfile.fromJson(payload);
  }

  Future<Map<String, dynamic>> validateAutomationProfile(int profileId) {
    return _postJson('/strategy-profiles/$profileId/validate');
  }

  Future<Map<String, dynamic>> validateUserAutomationProfile(int profileId) {
    return _postJson('/users/me/automation-profiles/$profileId/validate');
  }

  Future<Map<String, dynamic>> activateAutomationProfile(int profileId,
      {bool confirmOperatorAck = true}) {
    return _postJsonBody('/strategy-profiles/$profileId/activate', {
      'confirm_operator_ack': confirmOperatorAck,
    });
  }

  Future<Map<String, dynamic>> activateUserAutomationProfile(int profileId,
      {bool confirmOperatorAck = true}) {
    return _postJsonBody('/users/me/automation-profiles/$profileId/activate', {
      'confirm_operator_ack': confirmOperatorAck,
    });
  }

  Future<Map<String, dynamic>> pauseAutomationProfile(int profileId,
      {bool confirmOperatorAck = true}) {
    return _postJsonBody('/strategy-profiles/$profileId/pause', {
      'confirm_operator_ack': confirmOperatorAck,
    });
  }

  Future<Map<String, dynamic>> pauseUserAutomationProfile(int profileId,
      {bool confirmOperatorAck = true}) {
    return _postJsonBody('/users/me/automation-profiles/$profileId/pause', {
      'confirm_operator_ack': confirmOperatorAck,
    });
  }

  Future<Map<String, dynamic>> fetchAutomationProfileReadiness(int profileId) {
    return _getJsonNoCache('/strategy-profiles/$profileId/readiness');
  }

  Future<Map<String, dynamic>> previewAutomationProfileSizing(
      int profileId, Map<String, dynamic> body) {
    return _postJsonBody('/strategy-profiles/$profileId/sizing-preview', body);
  }

  Future<Map<String, dynamic>> fetchAutomationProfileWatchlist(int profileId) {
    return _getJsonNoCache('/strategy-profiles/$profileId/watchlist');
  }

  Future<Map<String, dynamic>> updateAutomationProfileWatchlist(
      int profileId, Map<String, dynamic> body) {
    return _putJsonBody('/strategy-profiles/$profileId/watchlist', body);
  }

  Future<List<Map<String, dynamic>>> searchSymbols(String query,
      {String? market}) async {
    final params = <String, String>{'q': query};
    if (market != null && market.trim().isNotEmpty) params['market'] = market;
    final uri = Uri.parse('${AppConfig.baseUrl}/symbols/search')
        .replace(queryParameters: params);
    final r = await _client.get(uri);
    if (r.statusCode >= 400) throw _apiRequestExceptionFromResponse(r);
    final payload = _decodeJsonMapResponse(r);
    final items = payload['results'];
    if (items is! List) return const [];
    return [
      for (final item in items)
        if (item is Map) Map<String, dynamic>.from(item),
    ];
  }

  Future<StrategyDailyPerformance> fetchStrategyDailyPerformance({
    String provider = 'kis',
    String market = 'KR',
    String? date,
  }) async {
    final query = <String, String>{
      'provider': provider,
      'market': market,
      if (date != null && date.trim().isNotEmpty) 'date': date.trim(),
    };
    final payload = await _getJsonNoCache(
      Uri(
        path: '/performance/daily',
        queryParameters: query,
      ).toString(),
    );
    return StrategyDailyPerformance.fromJson(payload);
  }

  Future<StrategyMonthlyPerformance> fetchStrategyMonthlyPerformance({
    String provider = 'kis',
    String market = 'KR',
    String? month,
  }) async {
    final query = <String, String>{
      'provider': provider,
      'market': market,
      if (month != null && month.trim().isNotEmpty) 'month': month.trim(),
    };
    final payload = await _getJsonNoCache(
      Uri(
        path: '/performance/monthly',
        queryParameters: query,
      ).toString(),
    );
    return StrategyMonthlyPerformance.fromJson(payload);
  }

  Future<StrategyTradePerformanceList> fetchStrategyTradePerformance({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    int limit = 20,
  }) async {
    final query = <String, String>{
      'provider': provider,
      'market': market,
      'limit': limit.toString(),
      if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
    };
    final payload = await _getJsonNoCache(
      Uri(
        path: '/performance/trades',
        queryParameters: query,
      ).toString(),
    );
    return StrategyTradePerformanceList.fromJson(payload);
  }

  Future<StrategyRiskState> fetchStrategyRiskState({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/risk-state',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return StrategyRiskState.fromJson(payload);
  }

  Future<StrategyDryRunAutoBuyResult> runStrategyDryRunAutoBuy({
    String? profileName,
    String? symbol,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/dry-run/auto-buy-once',
      {
        if (profileName != null && profileName.trim().isNotEmpty)
          'profile_name': profileName.trim(),
        if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
        'trigger_source': 'flutter_dashboard',
        'use_watchlist': true,
        'save_logs': true,
      },
    );
    return StrategyDryRunAutoBuyResult.fromJson(payload);
  }

  Future<StrategyDryRunAutoBuyRecent> fetchStrategyDryRunAutoBuyRecent({
    String provider = 'kis',
    String market = 'KR',
    String? profileName,
    String? symbol,
    int limit = 20,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/dry-run/recent',
        queryParameters: {
          'provider': provider,
          'market': market,
          'limit': limit.toString(),
          if (profileName != null && profileName.trim().isNotEmpty)
            'profile_name': profileName.trim(),
          if (symbol != null && symbol.trim().isNotEmpty)
            'symbol': symbol.trim(),
        },
      ).toString(),
    );
    return StrategyDryRunAutoBuyRecent.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyReadiness> fetchStrategyLiveAutoBuyReadiness({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    int? sourceDryRunId,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/live/auto-buy/readiness',
        queryParameters: {
          'provider': provider,
          'market': market,
          if (symbol != null && symbol.trim().isNotEmpty)
            'symbol': symbol.trim(),
          if (sourceDryRunId != null)
            'source_dry_run_id': sourceDryRunId.toString(),
        },
      ).toString(),
    );
    return StrategyLiveAutoBuyReadiness.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyRunResult> runStrategyLiveAutoBuyOnce({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    int? promotionId,
    int? sourceDryRunId,
    double? maxNotionalKrw,
    String triggerSource = 'flutter_dashboard',
    String? clientRequestId,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/live/auto-buy/run-once',
      {
        'provider': provider,
        'market': market,
        'confirm_operator_ack': true,
        if (promotionId != null) 'promotion_id': promotionId,
        if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
        if (sourceDryRunId != null) 'source_dry_run_id': sourceDryRunId,
        if (maxNotionalKrw != null) 'max_notional_krw': maxNotionalKrw,
        'trigger_source': triggerSource,
        if (clientRequestId != null && clientRequestId.trim().isNotEmpty)
          'client_request_id': clientRequestId.trim(),
      },
    );
    return StrategyLiveAutoBuyRunResult.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyPreflightResult> preflightStrategyLiveAutoBuy({
    required int promotionId,
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    int? sourceDryRunId,
    double? maxNotionalKrw,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/strategy/live-auto-buy/preflight',
      {
        'promotion_id': promotionId,
        'provider': provider,
        'market': market,
        if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
        if (sourceDryRunId != null) 'source_dry_run_id': sourceDryRunId,
        if (maxNotionalKrw != null) 'max_notional_krw': maxNotionalKrw,
        'language': language,
        'locale': locale,
      },
    );
    return StrategyLiveAutoBuyPreflightResult.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyResult> fetchStrategyLiveAutoBuyResult(
    int attemptId,
  ) async {
    final payload = await _getJsonNoCache(
      '/strategy/live-auto-buy/results/$attemptId',
    );
    return StrategyLiveAutoBuyResult.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyResult> syncStrategyLiveAutoBuyResult(
    int attemptId,
  ) async {
    final payload = await _postJsonBody(
      '/strategy/live-auto-buy/results/$attemptId/sync',
      const {},
    );
    return StrategyLiveAutoBuyResult.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyRecent> fetchStrategyLiveAutoBuyRecent({
    String provider = 'kis',
    String market = 'KR',
    int limit = 20,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/live/auto-buy/recent',
        queryParameters: {
          'provider': provider,
          'market': market,
          'limit': limit.toString(),
        },
      ).toString(),
    );
    return StrategyLiveAutoBuyRecent.fromJson(payload);
  }

  Future<PositionExitReview> fetchPositionExitReview() async {
    final payload = await _getJsonNoCache('/strategy/positions/exit-review');
    return PositionExitReview.fromJson(payload);
  }

  Future<AutoExitCandidates> fetchAutoExitCandidates({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    bool includeDetails = true,
    String? minSeverity,
  }) async {
    final queryParameters = <String, String>{
      'provider': provider,
      'market': market,
      'include_details': includeDetails.toString(),
    };
    final normalizedSymbol = symbol?.trim();
    if (normalizedSymbol != null && normalizedSymbol.isNotEmpty) {
      queryParameters['symbol'] = normalizedSymbol;
    }
    final severity = minSeverity?.trim();
    if (severity != null && severity.isNotEmpty) {
      queryParameters['min_severity'] = severity;
    }
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/positions/exit-candidates',
        queryParameters: queryParameters,
      ).toString(),
    );
    return AutoExitCandidates.fromJson(payload);
  }

  Future<PositionManagementDryRun> fetchPositionManagementDryRunLatest({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/positions/management/dry-run/latest',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return PositionManagementDryRun.fromJson(payload);
  }

  Future<PositionManagementDryRun> runPositionManagementDryRunOnce({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    bool includeSellPreflight = true,
  }) async {
    final normalizedSymbol = symbol?.trim();
    final payload = await _postJsonBody(
      '/strategy/positions/management/run-dry-run-once',
      {
        'provider': provider,
        'market': market,
        'trigger_source': 'manual_position_management_dry_run',
        'include_sell_preflight': includeSellPreflight,
        if (normalizedSymbol != null && normalizedSymbol.isNotEmpty)
          'symbol': normalizedSymbol,
      },
    );
    return PositionManagementDryRun.fromJson(payload);
  }

  Future<PositionSellPreflightResult> runPositionSellPreflight({
    required String symbol,
    String provider = 'kis',
    String market = 'KR',
    String quantityMode = 'full',
    double? quantity,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final normalized = symbol.trim();
    final payload = await _postJsonBody(
      '/strategy/positions/$normalized/sell-preflight',
      {
        'provider': provider,
        'market': market,
        'quantity_mode': quantityMode,
        if (quantityMode == 'partial' && quantity != null) 'quantity': quantity,
        'language': language,
        'locale': locale,
      },
    );
    return PositionSellPreflightResult.fromJson(payload);
  }

  Future<GuardedPositionSellResult> runGuardedPositionSell({
    required String symbol,
    String provider = 'kis',
    String market = 'KR',
    String quantityMode = 'full',
    double? quantity,
    required bool confirmLive,
    String? clientRequestId,
    String language = 'ko',
    String locale = 'ko-KR',
    String? preflightId,
    String reason = 'manual_exit',
  }) async {
    final normalized = symbol.trim();
    final payload = await _postJsonBody(
      '/strategy/positions/$normalized/guarded-sell',
      {
        'symbol': normalized,
        'provider': provider,
        'market': market,
        'quantity_mode': quantityMode,
        if (quantityMode == 'partial' && quantity != null) 'quantity': quantity,
        'confirm_live': confirmLive,
        if (clientRequestId != null && clientRequestId.trim().isNotEmpty)
          'client_request_id': clientRequestId.trim(),
        'language': language,
        'locale': locale,
        if (preflightId != null && preflightId.trim().isNotEmpty)
          'preflight_id': preflightId.trim(),
        'reason': reason,
      },
    );
    return GuardedPositionSellResult.fromJson(payload);
  }

  Future<GuardedPositionSellResult> fetchGuardedPositionSellResult(
    int attemptId,
  ) async {
    final payload = await _getJsonNoCache(
      '/strategy/positions/sell-results/$attemptId',
    );
    return GuardedPositionSellResult.fromJson(payload);
  }

  Future<GuardedPositionSellResult> syncGuardedPositionSellResult(
    int attemptId,
  ) async {
    final payload = await _postJsonBody(
      '/strategy/positions/sell-results/$attemptId/sync',
      const {},
    );
    return GuardedPositionSellResult.fromJson(payload);
  }

  Future<PositionLifecycle> fetchPositionLifecycle({
    String? symbol,
    String provider = 'kis',
    String market = 'KR',
    String status = 'all',
    int limit = 50,
    bool includeEvents = true,
  }) async {
    final queryParameters = <String, String>{
      'provider': provider,
      'market': market,
      'status': status,
      'limit': limit.toString(),
      'include_events': includeEvents.toString(),
    };
    final normalizedSymbol = symbol?.trim();
    if (normalizedSymbol != null && normalizedSymbol.isNotEmpty) {
      queryParameters['symbol'] = normalizedSymbol;
    }
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/positions/lifecycle',
        queryParameters: queryParameters,
      ).toString(),
    );
    return PositionLifecycle.fromJson(payload);
  }

  Future<StrategyAutoBuyOperationsStatus> fetchStrategyAutoBuyOperationsStatus({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/auto-buy/operations/status',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return StrategyAutoBuyOperationsStatus.fromJson(payload);
  }

  Future<DailyOpsSummary> fetchDailyOpsSummary({
    String provider = 'kis',
    String market = 'KR',
    String? date,
    bool includeDetails = true,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/ops/daily-summary',
        queryParameters: {
          'provider': provider,
          'market': market,
          'include_details': includeDetails.toString(),
          if (date != null && date.trim().isNotEmpty) 'date': date.trim(),
        },
      ).toString(),
    );
    return DailyOpsSummary.fromJson(payload);
  }

  Future<OperatorAlerts> fetchOperatorAlerts({
    String provider = 'kis',
    String market = 'KR',
    String severity = 'all',
    String status = 'active',
    int limit = 50,
    bool includeDetails = true,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/ops/alerts',
        queryParameters: {
          'provider': provider,
          'market': market,
          'severity': severity,
          'status': status,
          'limit': limit.toString(),
          'include_details': includeDetails.toString(),
        },
      ).toString(),
    );
    return OperatorAlerts.fromJson(payload);
  }

  Future<StrategyAutoBuySchedulerStatus> fetchStrategyAutoBuySchedulerStatus({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/auto-buy/scheduler/status',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return StrategyAutoBuySchedulerStatus.fromJson(payload);
  }

  Future<StrategyAutoBuySchedulerRunResult>
      runStrategyAutoBuySchedulerDryRunOnce({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/auto-buy/scheduler/run-dry-run-once',
      {
        'provider': provider,
        'market': market,
        if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
        'trigger_source': 'flutter_scheduler_panel',
      },
    );
    return StrategyAutoBuySchedulerRunResult.fromJson(payload);
  }

  Future<AutoBuyLivePhase1Result> fetchAutoBuyLivePhase1Status({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/auto-buy/live-phase1/status',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return AutoBuyLivePhase1Result.fromJson(payload);
  }

  Future<AutoBuyLivePhase1Result> runAutoBuyLivePhase1Once({
    String provider = 'kis',
    String market = 'KR',
    int? promotionId,
    String triggerSource = 'manual_phase1_test',
    String language = 'ko',
    String locale = 'ko-KR',
    bool confirmPhase1Run = true,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/auto-buy/live-phase1/run-once',
      {
        'provider': provider,
        'market': market,
        if (promotionId != null) 'promotion_id': promotionId,
        'trigger_source': triggerSource,
        'language': language,
        'locale': locale,
        'confirm_phase1_run': confirmPhase1Run,
      },
    );
    return AutoBuyLivePhase1Result.fromJson(payload);
  }

  Future<AutoSellLivePhase1Result> fetchAutoSellLivePhase1Status({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/positions/auto-sell/live-phase1/status',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return AutoSellLivePhase1Result.fromJson(payload);
  }

  Future<AutoSellLivePhase1Result> runAutoSellLivePhase1Once({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    String? candidateId,
    String triggerSource = 'manual_phase1_test',
    String language = 'ko',
    String locale = 'ko-KR',
    bool confirmPhase1Run = true,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/positions/auto-sell/live-phase1/run-once',
      {
        'provider': provider,
        'market': market,
        if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
        if (candidateId != null && candidateId.trim().isNotEmpty)
          'candidate_id': candidateId.trim(),
        'trigger_source': triggerSource,
        'language': language,
        'locale': locale,
        'confirm_phase1_run': confirmPhase1Run,
      },
    );
    return AutoSellLivePhase1Result.fromJson(payload);
  }

  Future<PortfolioOrchestratorResult> fetchPortfolioOrchestratorLatest({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/automation/portfolio/latest',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return PortfolioOrchestratorResult.fromJson(payload);
  }

  Future<PortfolioOrchestratorResult> runPortfolioOrchestratorOnce({
    String provider = 'kis',
    String market = 'KR',
    String triggerSource = 'manual_orchestrator_test',
    String mode = 'dry_run_monitoring',
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/automation/portfolio/run-once',
      {
        'provider': provider,
        'market': market,
        'trigger_source': triggerSource,
        'mode': mode,
        'language': language,
        'locale': locale,
      },
    );
    return PortfolioOrchestratorResult.fromJson(payload);
  }

  Future<BrokerSyncWatchdogResult> fetchBrokerSyncWatchdogStatus({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/broker-sync/watchdog/status',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return BrokerSyncWatchdogResult.fromJson(payload);
  }

  Future<BrokerSyncWatchdogResult> fetchBrokerSyncWatchdogLatest({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/broker-sync/watchdog/latest',
        queryParameters: {
          'provider': provider,
          'market': market,
        },
      ).toString(),
    );
    return BrokerSyncWatchdogResult.fromJson(payload);
  }

  Future<BrokerSyncWatchdogResult> runBrokerSyncWatchdogOnce({
    String provider = 'kis',
    String market = 'KR',
  }) async {
    final path = Uri(
      path: '/broker-sync/watchdog/run-once',
      queryParameters: {
        'provider': provider,
        'market': market,
      },
    ).toString();
    final payload = await _postJsonBody(path, const <String, dynamic>{});
    return BrokerSyncWatchdogResult.fromJson(payload);
  }

  Future<AutomationSoakStatus> fetchAutomationSoakStatus() async {
    final payload = await _getJsonNoCache('/automation/soak/status');
    return AutomationSoakStatus.fromJson(payload);
  }

  Future<AutomationSoakRunResult> runAutomationSoakOnce({
    String provider = 'kis',
    String market = 'KR',
    String mode = 'dry_run_monitoring',
    String triggerSource = 'manual_soak_test',
    String language = 'ko',
    String locale = 'ko-KR',
    bool operatorAcknowledgedRisks = false,
  }) async {
    final payload = await _postJsonBody(
      '/automation/soak/run-once',
      {
        'provider': provider,
        'market': market,
        'mode': mode,
        'trigger_source': triggerSource,
        'language': language,
        'locale': locale,
        'operator_acknowledged_risks': operatorAcknowledgedRisks,
      },
    );
    return AutomationSoakRunResult.fromJson(payload);
  }

  Future<AutomationSoakStatus> resetAutomationSoakKillLatch({
    required bool operatorAcknowledgedRisks,
    String? reason,
  }) async {
    final payload = await _postJsonBody(
      '/automation/soak/reset-kill-latch',
      {
        'operator_acknowledged_risks': operatorAcknowledgedRisks,
        if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
      },
    );
    return AutomationSoakStatus.fromJson(payload);
  }

  Future<AutomationReleaseStatus> fetchAutomationReleaseStatus() async {
    final payload = await _getJsonNoCache('/automation/release/status');
    return AutomationReleaseStatus.fromJson(payload);
  }

  Future<AutomationReleaseStatus> runAutomationReleasePreflight() async {
    final payload = await _postJsonBody(
      '/automation/release/preflight',
      const <String, dynamic>{},
    );
    return AutomationReleaseStatus.fromJson(payload);
  }

  Future<AutomationReleaseStatus> armAutomationRelease({
    required bool operatorAcknowledgedRisks,
    String? reason,
    String releaseMode = 'controlled_phase1',
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/automation/release/arm',
      {
        'operator_acknowledged_risks': operatorAcknowledgedRisks,
        'release_mode': releaseMode,
        if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
        'language': language,
        'locale': locale,
      },
    );
    return AutomationReleaseStatus.fromJson(payload);
  }

  Future<AutomationReleaseStatus> disarmAutomationRelease({
    String? reason,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/automation/release/disarm',
      {
        if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
        'language': language,
        'locale': locale,
      },
    );
    return AutomationReleaseStatus.fromJson(payload);
  }

  Future<AutomationReleaseCycleResult> runAutomationReleaseCycleOnce({
    String mode = 'monitoring',
    bool operatorAcknowledgedRisks = false,
    String triggerSource = 'manual_release_cycle',
    String provider = 'kis',
    String market = 'KR',
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/automation/release/run-cycle-once',
      {
        'mode': mode,
        'operator_acknowledged_risks': operatorAcknowledgedRisks,
        'trigger_source': triggerSource,
        'provider': provider,
        'market': market,
        'language': language,
        'locale': locale,
      },
    );
    return AutomationReleaseCycleResult.fromJson(payload);
  }

  Future<AutomationModeControlStatus> fetchAutomationModeStatus() async {
    final payload = await _getJsonNoCache('/automation/mode/status');
    return AutomationModeControlStatus.fromJson(payload);
  }

  Future<AutomationModeControlStatus> setAutomationMode({
    required String automationMode,
    String? reason,
    bool operatorAcknowledgedRisks = false,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/automation/mode/set',
      {
        'automation_mode': automationMode,
        if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
        'operator_acknowledged_risks': operatorAcknowledgedRisks,
        'language': language,
        'locale': locale,
      },
    );
    return AutomationModeControlStatus.fromJson(payload);
  }

  Future<AutomationModeControlStatus> turnOffAutomationMode({
    String? reason,
    String language = 'ko',
    String locale = 'ko-KR',
  }) async {
    final payload = await _postJsonBody(
      '/automation/mode/off',
      {
        if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
        'language': language,
        'locale': locale,
      },
    );
    return AutomationModeControlStatus.fromJson(payload);
  }

  Future<StrategyAutoBuyPromotions> fetchStrategyAutoBuyPromotions({
    String provider = 'kis',
    String market = 'KR',
    String status = 'pending',
    String? symbol,
    int limit = 20,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/auto-buy/promotions',
        queryParameters: {
          'provider': provider,
          'market': market,
          if (status.trim().isNotEmpty && status != 'all')
            'status': status.trim(),
          'limit': limit.toString(),
          if (symbol != null && symbol.trim().isNotEmpty)
            'symbol': symbol.trim(),
        },
      ).toString(),
    );
    return StrategyAutoBuyPromotions.fromJson(payload);
  }

  Future<StrategyAutoBuyPromotionActionResult>
      acknowledgeStrategyAutoBuyPromotion(int promotionId) async {
    final payload = await _postJsonBody(
      '/strategy/auto-buy/promotions/$promotionId/acknowledge',
      const {},
    );
    return StrategyAutoBuyPromotionActionResult.fromJson(payload);
  }

  Future<StrategyAutoBuyPromotionActionResult>
      markStrategyAutoBuyPromotionReviewed(int promotionId) async {
    final payload = await _postJsonBody(
      '/strategy/auto-buy/promotions/$promotionId/mark-reviewed',
      const {},
    );
    return StrategyAutoBuyPromotionActionResult.fromJson(payload);
  }

  Future<StrategyAutoBuyPromotionActionResult> dismissStrategyAutoBuyPromotion(
      int promotionId) async {
    final payload = await _postJsonBody(
      '/strategy/auto-buy/promotions/$promotionId/dismiss',
      const {},
    );
    return StrategyAutoBuyPromotionActionResult.fromJson(payload);
  }

  Future<StrategyAutoBuyPromotionActionResult>
      markStrategyAutoBuyPromotionConverted(
    int promotionId, {
    int? promotedToLiveAttemptId,
    int? relatedLiveOrderId,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/auto-buy/promotions/$promotionId/mark-converted',
      {
        if (promotedToLiveAttemptId != null)
          'promoted_to_live_attempt_id': promotedToLiveAttemptId,
        if (relatedLiveOrderId != null)
          'related_live_order_id': relatedLiveOrderId,
      },
    );
    return StrategyAutoBuyPromotionActionResult.fromJson(payload);
  }

  Future<StrategyLiveAutoBuyRunResult> syncStrategyLiveAutoBuyAttempt(
    int attemptId,
  ) async {
    final payload = await _postJsonBody(
      '/strategy/live/auto-buy/$attemptId/sync',
      const {},
    );
    return StrategyLiveAutoBuyRunResult.fromJson(payload);
  }

  Future<StrategyLiveAutoExitReadiness> fetchStrategyLiveAutoExitReadiness({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/live/auto-exit/readiness',
        queryParameters: {
          'provider': provider,
          'market': market,
          if (symbol != null && symbol.trim().isNotEmpty)
            'symbol': symbol.trim(),
        },
      ).toString(),
    );
    return StrategyLiveAutoExitReadiness.fromJson(payload);
  }

  Future<StrategyLiveAutoExitRunResult> runStrategyLiveAutoExitOnce({
    String provider = 'kis',
    String market = 'KR',
    String? symbol,
    int? quantity,
    String triggerSource = 'flutter_dashboard',
    String? clientRequestId,
  }) async {
    final payload = await _postJsonBody(
      '/strategy/live/auto-exit/run-once',
      {
        'provider': provider,
        'market': market,
        'confirm_operator_ack': true,
        if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
        if (quantity != null) 'quantity': quantity,
        'trigger_source': triggerSource,
        if (clientRequestId != null && clientRequestId.trim().isNotEmpty)
          'client_request_id': clientRequestId.trim(),
      },
    );
    return StrategyLiveAutoExitRunResult.fromJson(payload);
  }

  Future<StrategyLiveAutoExitRecent> fetchStrategyLiveAutoExitRecent({
    String provider = 'kis',
    String market = 'KR',
    int limit = 20,
  }) async {
    final payload = await _getJsonNoCache(
      Uri(
        path: '/strategy/live/auto-exit/recent',
        queryParameters: {
          'provider': provider,
          'market': market,
          'limit': limit.toString(),
        },
      ).toString(),
    );
    return StrategyLiveAutoExitRecent.fromJson(payload);
  }

  Future<StrategyLiveAutoExitRunResult> syncStrategyLiveAutoExitAttempt(
    int attemptId,
  ) async {
    final payload = await _postJsonBody(
      '/strategy/live/auto-exit/$attemptId/sync',
      const {},
    );
    return StrategyLiveAutoExitRunResult.fromJson(payload);
  }

  Future<AgentChatStrategyActionResponse> confirmAgentChatStrategyAction(
    AgentChatStrategyAction action,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/strategy-actions/${action.actionId}/confirm',
      const {
        'confirmation': true,
        'confirm_operator_ack': true,
      },
    );
    return AgentChatStrategyActionResponse.fromJson(payload);
  }

  Future<AgentChatStrategyActionResponse> cancelAgentChatStrategyAction(
    int actionId,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/strategy-actions/$actionId/cancel',
      const {},
    );
    return AgentChatStrategyActionResponse.fromJson(payload);
  }

  Future<AgentChatLiveOrderResponse> confirmAgentChatLiveOrder(
    AgentChatLiveOrderAction action,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/live-orders/${action.actionId}/confirm',
      {
        'confirmation': true,
        if (action.confirmationToken != null)
          'confirmation_token': action.confirmationToken,
        if (action.confirmationPhrase != null)
          'confirmation_phrase': action.confirmationPhrase,
        'user_acknowledged_live_order': true,
      },
    );
    return AgentChatLiveOrderResponse.fromJson(payload);
  }

  Future<AgentChatLiveOrderResponse> cancelAgentChatLiveOrder(
    int actionId,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/live-orders/$actionId/cancel',
      const {},
    );
    return AgentChatLiveOrderResponse.fromJson(payload);
  }

  Future<AgentChatLiveOrderAction> fetchAgentChatLiveOrder(int actionId) async {
    final payload = await _getJsonNoCache('/agent/chat/live-orders/$actionId');
    return AgentChatLiveOrderAction.fromJson(payload);
  }

  Future<List<AgentChatLiveOrderAction>> fetchRecentAgentChatLiveOrders({
    int limit = 20,
    String? status,
    String? symbol,
    String? conversationKey,
  }) async {
    final params = <String>[
      'limit=$limit',
      if (status != null && status.trim().isNotEmpty)
        'status=${Uri.encodeQueryComponent(status.trim())}',
      if (symbol != null && symbol.trim().isNotEmpty)
        'symbol=${Uri.encodeQueryComponent(symbol.trim())}',
      if (conversationKey != null && conversationKey.trim().isNotEmpty)
        'conversation_key=${Uri.encodeQueryComponent(conversationKey.trim())}',
    ];
    final payload = await _getJsonNoCache(
      '/agent/chat/live-orders/recent?${params.join('&')}',
    );
    final items = payload['actions'] as List<dynamic>? ?? const [];
    return [
      for (final item in items)
        if (item is Map)
          AgentChatLiveOrderAction.fromJson(Map<String, dynamic>.from(item)),
    ];
  }

  Future<AgentChatLiveOrderReadiness> fetchAgentChatLiveOrderReadiness() async {
    final payload = await _getJsonNoCache('/agent/chat/live-orders/readiness');
    return AgentChatLiveOrderReadiness.fromJson(payload);
  }

  Future<AgentChatLiveOrderSettingsApplyResult> applyAgentChatLiveOrderPreset(
      String preset) async {
    final payload = await _postJsonBody(
      '/agent/chat/live-orders/settings/preset',
      {
        'preset': preset,
        'confirm_operator_ack': true,
      },
    );
    return AgentChatLiveOrderSettingsApplyResult.fromJson(payload);
  }

  Future<AgentChatLiveOrderSettingsApplyResult>
      updateAgentChatLiveOrderSettings(Map<String, dynamic> settings) async {
    final payload = await _putJsonBody(
      '/agent/chat/live-orders/settings',
      {
        ...settings,
        'confirm_operator_ack': true,
      },
    );
    return AgentChatLiveOrderSettingsApplyResult.fromJson(payload);
  }

  Future<AgentChatLiveOrderResponse> syncAgentChatLiveOrder(
    int actionId,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/live-orders/$actionId/sync',
      const {},
    );
    return AgentChatLiveOrderResponse.fromJson(payload);
  }

  Future<AgentChatConversation> createAgentChatConversation({
    String? title,
    String source = 'flutter_dashboard',
    Map<String, dynamic>? metadata,
  }) async {
    final payload = await _postJsonBody('/agent/chat/conversations', {
      'title': title,
      'source': source,
      'metadata': metadata ?? const <String, dynamic>{},
    });
    return AgentChatConversation.fromJson(
      Map<String, dynamic>.from(payload['conversation'] as Map),
    );
  }

  Future<List<AgentChatConversation>> fetchAgentChatConversations({
    String status = 'active',
    int limit = 20,
  }) async {
    final payload = await _getJsonNoCache(
      '/agent/chat/conversations?status=$status&limit=$limit',
    );
    return AgentChatConversationList.fromJson(payload).conversations;
  }

  Future<AgentChatConversation> fetchAgentChatConversation(
    String conversationKey,
  ) async {
    final payload = await _getJsonNoCache(
      '/agent/chat/conversations/$conversationKey',
    );
    return AgentChatConversation.fromJson(
      Map<String, dynamic>.from(payload['conversation'] as Map),
    );
  }

  Future<List<AgentChatMessage>> fetchAgentChatMessages(
    String conversationKey, {
    int limit = 100,
    int? beforeId,
  }) async {
    final path = beforeId == null
        ? '/agent/chat/conversations/$conversationKey/messages?limit=$limit'
        : '/agent/chat/conversations/$conversationKey/messages?limit=$limit&before_id=$beforeId';
    final payload = await _getJsonNoCache(path);
    final items = payload['messages'] as List<dynamic>? ?? const [];
    return items
        .whereType<Map>()
        .map((item) =>
            AgentChatMessage.fromJson(Map<String, dynamic>.from(item)))
        .toList();
  }

  Future<AgentChatMessage> appendAgentChatMessage({
    required String conversationKey,
    required String role,
    required String text,
    String messageType = 'plain_text',
    String status = 'completed',
    int? commandLogId,
    int? planId,
    int? planRunId,
    int? authApprovalRequestId,
    int? prefillSourcePlanId,
    String? modelName,
    String? parserStatus,
    Map<String, dynamic>? safety,
    Map<String, dynamic>? metadata,
  }) async {
    final payload = await _postJsonBody(
      '/agent/chat/conversations/$conversationKey/messages',
      {
        'role': role,
        'text': text,
        'message_type': messageType,
        'status': status,
        'command_log_id': commandLogId,
        'plan_id': planId,
        'plan_run_id': planRunId,
        'auth_approval_request_id': authApprovalRequestId,
        'prefill_source_plan_id': prefillSourcePlanId,
        'model_name': modelName,
        'parser_status': parserStatus,
        'safety': safety ?? const <String, dynamic>{},
        'metadata': metadata ?? const <String, dynamic>{},
      },
    );
    return AgentChatMessage.fromJson(
      Map<String, dynamic>.from(payload['message'] as Map),
    );
  }

  Future<AgentChatConversation> archiveAgentChatConversation(
    String conversationKey,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/conversations/$conversationKey/archive',
      const {},
    );
    return AgentChatConversation.fromJson(
      Map<String, dynamic>.from(payload['conversation'] as Map),
    );
  }

  Future<AgentChatConversation> clearAgentChatConversation(
    String conversationKey,
  ) async {
    final payload = await _postJsonBody(
      '/agent/chat/conversations/$conversationKey/clear',
      const {},
    );
    return AgentChatConversation.fromJson(
      Map<String, dynamic>.from(payload['conversation'] as Map),
    );
  }

  Future<AgentOperationsSnapshot> fetchAgentOperationsSummary() async {
    final payload = await _getJsonNoCache('/agent/operations/summary');
    return AgentOperationsSnapshot.fromJson(payload);
  }

  Future<AgentReviewQueue> fetchAgentReviewQueue({
    String status = 'open',
    String queueType = 'all',
    String? conversationKey,
    int limit = 50,
  }) async {
    final params = <String>[
      'status=$status',
      'queue_type=$queueType',
      'limit=$limit',
      if (conversationKey != null && conversationKey.trim().isNotEmpty)
        'conversation_key=${Uri.encodeQueryComponent(conversationKey.trim())}',
    ];
    final payload = await _getJsonNoCache(
      '/agent/operations/review-queue?${params.join('&')}',
    );
    return AgentReviewQueue.fromJson(payload);
  }

  Future<AgentReviewQueueStateResult> markAgentReviewQueueItemReviewed(
    String queueKey, {
    String? reviewerNote,
  }) async {
    final payload = await _postJsonBody(
      '/agent/operations/review-queue/$queueKey/reviewed',
      {
        if (reviewerNote != null) 'reviewer_note': reviewerNote,
      },
    );
    return AgentReviewQueueStateResult.fromJson(payload);
  }

  Future<AgentReviewQueueStateResult> dismissAgentReviewQueueItem(
    String queueKey, {
    String? reviewerNote,
  }) async {
    final payload = await _postJsonBody(
      '/agent/operations/review-queue/$queueKey/dismiss',
      {
        if (reviewerNote != null) 'reviewer_note': reviewerNote,
      },
    );
    return AgentReviewQueueStateResult.fromJson(payload);
  }

  Future<AgentPlanCreateResult> createAgentPlanFromCommand(
    int commandLogId, {
    String? planTitle,
    int expiresInMinutes = 60,
  }) async {
    final payload = await _postJsonBody(
      '/agent/plans/from-command/$commandLogId',
      {
        if (planTitle != null) 'plan_title': planTitle,
        'expires_in_minutes': expiresInMinutes,
      },
    );
    return AgentPlanCreateResult.fromJson(payload);
  }

  Future<AgentPlanRunResult> runAgentPlan(
    int planId, {
    String? operatorNote,
  }) async {
    final payload = await _postJsonBody('/agent/plans/$planId/run', {
      'dry_run': true,
      'trigger_source': 'flutter_agent_chat',
      if (operatorNote != null) 'operator_note': operatorNote,
    });
    return AgentPlanRunResult.fromJson(payload);
  }

  Future<AgentLivePrefill> prepareAgentManualTicket(
    int planId, {
    String? operatorNote,
    bool requireAuthApproval = true,
  }) async {
    final payload = await _postJsonBody(
      '/agent/plans/$planId/prepare-manual-ticket',
      {
        'operator_note': operatorNote,
        'require_auth_approval': requireAuthApproval,
      },
    );
    return AgentLivePrefill.fromJson(payload);
  }

  Future<MarketWatchlist> fetchMarketWatchlist(String market) async {
    final normalizedMarket = market.trim().toUpperCase();
    try {
      final payload =
          await _getJsonNoCache('/market-profiles/$normalizedMarket/watchlist');
      return MarketWatchlist.fromJson(payload);
    } catch (_) {
      return MarketWatchlist.empty(normalizedMarket);
    }
  }

  /// Read-only current KIS price lookup for a single domestic symbol.
  Future<Map<String, dynamic>> fetchKisMarketPrice(String symbol) async {
    final normalized = symbol.trim();
    if (normalized.isEmpty) {
      throw const ApiRequestException('A KIS symbol is required.');
    }
    return _getJsonNoCache(
      '/kis/market/price/${Uri.encodeComponent(normalized)}',
    );
  }

  Future<KisManualOrderSafetyStatus> fetchKisManualOrderSafetyStatus() async {
    final payload = await _getJsonNoCache('/kis/manual-order/status');
    return KisManualOrderSafetyStatus.fromJson(payload);
  }

  Future<OrderValidationResult> validateKisOrder({
    required String symbol,
    required String side,
    required int qty,
    String orderType = 'market',
    Map<String, dynamic>? sourceMetadata,
  }) async {
    final auditMetadata = _safeKisAuditSourceMetadata(sourceMetadata);
    final body = {
      'market': 'KR',
      'symbol': symbol.trim(),
      'side': side.trim().toLowerCase(),
      'qty': qty,
      'order_type': orderType,
      'dry_run': true,
      'reason': 'manual Flutter dashboard dry-run',
      if (auditMetadata.isNotEmpty) 'source_metadata': auditMetadata,
    };
    final payload = await _postJsonBody('/kis/orders/validate', body);
    return OrderValidationResult.fromJson(payload);
  }

  Future<KisManualOrderResult> submitKisManualOrder({
    required String symbol,
    required String side,
    required int qty,
    String orderType = 'market',
    required bool confirmLive,
    Map<String, dynamic>? sourceMetadata,
  }) async {
    final auditMetadata = _safeKisAuditSourceMetadata(sourceMetadata);
    final body = {
      'market': 'KR',
      'symbol': symbol.trim(),
      'side': side.trim().toLowerCase(),
      'qty': qty,
      'order_type': orderType,
      'dry_run': false,
      'confirm_live': confirmLive,
      'confirmation': confirmLive ? _kisLiveConfirmationPhrase : null,
      'reason': 'manual Flutter dashboard live KIS order',
      if (auditMetadata.isNotEmpty) 'source_metadata': auditMetadata,
    };
    final payload = await _postJsonBody('/kis/orders/manual-submit', body);
    return KisManualOrderResult.fromJson(payload);
  }

  Future<KisManualOrderResult> syncKisOrder(int orderId) async {
    final payload = await _postJsonBody('/kis/orders/$orderId/sync', const {});
    return KisManualOrderResult.fromJson(payload);
  }

  Future<KisOpenOrderSyncResult> syncOpenKisOrders() async {
    final payload = await _postJsonBody('/kis/orders/sync-open', const {});
    return KisOpenOrderSyncResult.fromJson(payload);
  }

  Future<Map<String, dynamic>> cancelKisOrder(int orderId) async {
    return _postJsonBody('/kis/orders/$orderId/cancel', const {});
  }

  Future<KisOrderSummary> fetchKisOrderSummary() async {
    final payload = await _getJsonNoCache('/kis/orders/summary');
    return KisOrderSummary.fromJson(payload);
  }

  Future<List<KisManualOrderResult>> fetchKisOrders({
    int limit = 20,
    bool includeRejected = false,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/kis/orders').replace(
      queryParameters: {
        'limit': limit.toString(),
        if (includeRejected) 'include_rejected': 'true',
        '_ts': DateTime.now().millisecondsSinceEpoch.toString(),
      },
    );
    final r = await _client.get(uri, headers: const {
      'Cache-Control': 'no-cache',
      'Pragma': 'no-cache',
    });
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    final decoded = _decodeJsonMapResponse(
      r,
      invalidMessage: 'Invalid KIS orders response.',
    );
    final rawOrders = decoded['orders'] as List<dynamic>? ?? const [];
    return rawOrders
        .whereType<Map>()
        .map((item) =>
            KisManualOrderResult.fromJson(Map<String, dynamic>.from(item)))
        .toList();
  }

  Future<KisManualOrderResult> fetchKisOrderDetail(
    int orderId, {
    bool includeSyncPayload = false,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/kis/orders/$orderId').replace(
      queryParameters: {
        if (includeSyncPayload) 'include_sync_payload': 'true',
        '_ts': DateTime.now().millisecondsSinceEpoch.toString(),
      },
    );
    final r = await _client.get(uri);
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return KisManualOrderResult.fromJson(_decodeJsonMapResponse(r));
  }

  Future<WatchlistRunResult> runKisWatchlistPreview({
    required int gateLevel,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/kis/watchlist/preview').replace(
      queryParameters: {'gate_level': gateLevel.toString()},
    );
    final r = await _client.post(
      uri,
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode(const {}),
    );
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    final payload = _decodeJsonMapResponse(r);
    return WatchlistRunResult.fromJson(payload);
  }

  Future<Map<String, dynamic>> previewKosdaqTop50Watchlist() async {
    return _getJsonNoCache('/kis/watchlist/kosdaq-top50/preview');
  }

  Future<Map<String, dynamic>> updateKosdaqTop50Watchlist() async {
    return _postJsonBody('/kis/watchlist/kosdaq-top50/update', const {});
  }

  Future<KisAutoSimulatorResult> runKisDryRunAuto({
    required int gateLevel,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/kis/auto/dry-run-once').replace(
      queryParameters: {'gate_level': gateLevel.toString()},
    );
    final r = await _client.post(
      uri,
      headers: const {'Content-Type': 'application/json'},
      body: jsonEncode(const {}),
    );
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return KisAutoSimulatorResult.fromJson(_decodeJsonMapResponse(r));
  }

  Future<KisSchedulerSimulationStatus> fetchKisSchedulerStatus() async {
    final payload = await _getJsonNoCache('/kis/scheduler/status');
    return KisSchedulerSimulationStatus.fromJson(payload);
  }

  Future<KisSchedulerReadiness> fetchKisSchedulerReadiness({
    bool includeModules = true,
    bool includeRecentRuns = true,
    bool includeRaw = false,
  }) async {
    final query = Uri(queryParameters: {
      'include_modules': includeModules.toString(),
      'include_recent_runs': includeRecentRuns.toString(),
      if (includeRaw) 'include_raw': 'true',
    }).query;
    final payload = await _getJsonNoCache('/kis/scheduler/readiness?$query');
    return KisSchedulerReadiness.fromJson(payload);
  }

  Future<KisSchedulerDryRunOrchestration>
      runKisSchedulerDryRunOrchestrationOnce({
    String? slotLabel,
    bool includeBuy = true,
    bool includeSell = true,
    bool includeRaw = false,
  }) async {
    final body = <String, dynamic>{
      if (slotLabel != null) 'slot_label': slotLabel,
      'include_buy': includeBuy,
      'include_sell': includeSell,
      'include_raw': includeRaw,
    };
    final payload = await _postJsonBody(
      '/kis/scheduler/run-dry-run-orchestration-once',
      body,
    );
    return KisSchedulerDryRunOrchestration.fromJson(payload);
  }

  Future<KisSchedulerDryRunReview> fetchKisSchedulerDryRunReview({
    int limit = 20,
    int days = 30,
    bool includeRaw = false,
    String? slotLabel,
    String? module,
  }) async {
    final query = Uri(queryParameters: {
      'limit': limit.toString(),
      'days': days.toString(),
      if (includeRaw) 'include_raw': 'true',
      if (slotLabel != null && slotLabel.trim().isNotEmpty)
        'slot_label': slotLabel.trim(),
      if (module != null && module.trim().isNotEmpty) 'module': module.trim(),
    }).query;
    final payload =
        await _getJsonNoCache('/kis/scheduler/dry-run-review?$query');
    return KisSchedulerDryRunReview.fromJson(payload);
  }

  Future<KisSchedulerRunResult> runKisSchedulerDryRunOnce() async {
    final payload =
        await _postJsonBody('/kis/scheduler/run-dry-run-auto-once', const {});
    return KisSchedulerRunResult.fromJson(payload);
  }

  Future<KisAutoReadiness> fetchKisAutoReadiness() async {
    final payload = await _getJsonNoCache('/kis/auto/readiness');
    return KisAutoReadiness.fromJson(payload);
  }

  Future<KisAutoReadiness> runKisAutoPreflightOnce() async {
    final payload = await _postJsonBody('/kis/auto/preflight-once', const {});
    return KisAutoReadiness.fromJson(payload);
  }

  static PositionSummary _normalizeKrPositionSummary(PositionSummary position) {
    final canDeriveCost = position.quantityKnown && position.avgEntryPriceKnown;
    final canDeriveValue =
        position.quantityKnown && position.currentPrice != null;
    final costBasis = position.costBasisKnown
        ? position.costBasis
        : position.qty > 0 && position.avgEntryPrice > 0
            ? position.qty * position.avgEntryPrice
            : 0.0;
    final marketValue = position.marketValueKnown
        ? position.marketValue
        : position.qty > 0 &&
                position.currentPrice != null &&
                position.currentPrice! > 0
            ? position.qty * position.currentPrice!
            : 0.0;
    final canDerivePl = (position.costBasisKnown || canDeriveCost) &&
        (position.marketValueKnown || canDeriveValue);
    final unrealizedPl = position.unrealizedPlKnown
        ? position.unrealizedPl
        : canDerivePl
            ? marketValue - costBasis
            : 0.0;
    final unrealizedPlpc = costBasis > 0 ? unrealizedPl / costBasis : 0.0;

    return PositionSummary(
      symbol: position.symbol,
      name: position.name,
      broker: position.broker,
      market: position.market,
      side: position.side,
      qty: position.qty,
      avgEntryPrice: position.avgEntryPrice,
      costBasis: costBasis,
      currentPrice: position.currentPrice,
      marketValue: marketValue,
      unrealizedPl: unrealizedPl,
      unrealizedPlpc: unrealizedPlpc,
      quantityKnown: position.quantityKnown,
      avgEntryPriceKnown: position.avgEntryPriceKnown,
      costBasisKnown: position.costBasisKnown || canDeriveCost,
      marketValueKnown: position.marketValueKnown || canDeriveValue,
      unrealizedPlKnown: position.unrealizedPlKnown || canDerivePl,
      unrealizedReturnKnown:
          costBasis > 0 && (position.unrealizedPlKnown || canDerivePl),
    );
  }

  Future<KisLiveExitPreflightResult> runKisLiveExitPreflight() async {
    final payload =
        await _postJsonBody('/kis/live-exit/preflight-once', const {});
    return KisLiveExitPreflightResult.fromJson(payload);
  }

  Future<KisExitShadowDecision> runKisExitShadowOnce() async {
    final payload = await _postJsonBody('/kis/exit-shadow/run-once', const {});
    return KisExitShadowDecision.fromJson(payload);
  }

  Future<KisShadowExitReview> fetchKisShadowExitReview({
    int days = 30,
    int limit = 20,
    String? symbol,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/kis/exit-shadow/review')
        .replace(queryParameters: {
      'days': days.toString(),
      'limit': limit.toString(),
      if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
      '_ts': DateTime.now().millisecondsSinceEpoch.toString(),
    });
    final r = await _client.get(uri, headers: const {
      'Cache-Control': 'no-cache',
      'Pragma': 'no-cache',
    });
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return KisShadowExitReview.fromJson(
      _decodeJsonMapResponse(
        r,
        invalidMessage: 'Invalid KIS shadow review response.',
      ),
    );
  }

  Future<KisShadowExitReviewQueue> fetchKisShadowExitReviewQueue({
    int days = 30,
    int limit = 50,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/kis/exit-shadow/review-queue')
        .replace(queryParameters: {
      'days': days.toString(),
      'limit': limit.toString(),
      '_ts': DateTime.now().millisecondsSinceEpoch.toString(),
    });
    final r = await _client.get(uri, headers: const {
      'Cache-Control': 'no-cache',
      'Pragma': 'no-cache',
    });
    if (r.statusCode >= 400) {
      throw _apiRequestExceptionFromResponse(r);
    }
    return KisShadowExitReviewQueue.fromJson(
      _decodeJsonMapResponse(
        r,
        invalidMessage: 'Invalid KIS shadow review queue response.',
      ),
    );
  }

  Future<KisShadowExitReviewQueueAction> markKisShadowExitQueueItemReviewed(
    String queueId, {
    String? note,
  }) async {
    final encodedQueueId = Uri.encodeComponent(queueId);
    final payload = await _postJsonBody(
      '/kis/exit-shadow/review-queue/$encodedQueueId/mark-reviewed',
      {
        if (note != null && note.trim().isNotEmpty)
          'operator_note': note.trim(),
      },
    );
    return KisShadowExitReviewQueueAction.fromJson(payload);
  }

  Future<KisShadowExitReviewQueueAction> dismissKisShadowExitQueueItem(
    String queueId, {
    String? note,
  }) async {
    final encodedQueueId = Uri.encodeComponent(queueId);
    final payload = await _postJsonBody(
      '/kis/exit-shadow/review-queue/$encodedQueueId/dismiss',
      {
        if (note != null && note.trim().isNotEmpty)
          'operator_note': note.trim(),
      },
    );
    return KisShadowExitReviewQueueAction.fromJson(payload);
  }

  Future<KisLimitedAutoSell> runKisLimitedAutoSellOnce() async {
    final payload =
        await _postJsonBody('/kis/limited-auto-sell/run-once', const {});
    return KisLimitedAutoSell.fromJson(payload);
  }

  Future<KisLimitedAutoSell> fetchKisLimitedAutoSellStatus() async {
    final payload = await _getJsonNoCache('/kis/limited-auto-sell/status');
    return KisLimitedAutoSell.fromJson(payload);
  }

  Future<KisLimitedAutoSell> runKisLimitedAutoSellPreflightOnce() async {
    final payload = await _postJsonBody(
      '/kis/limited-auto-sell/preflight-once',
      const {},
    );
    return KisLimitedAutoSell.fromJson(payload);
  }

  Future<KisBuyShadowDecision> runKisBuyShadowOnce() async {
    final payload = await _postJsonBody('/kis/buy-shadow/run-once', const {});
    return KisBuyShadowDecision.fromJson(payload);
  }

  Future<KisLimitedAutoBuy> fetchKisLimitedAutoBuyStatus({
    int? gateLevel,
  }) async {
    final path = gateLevel == null
        ? '/kis/limited-auto-buy/status'
        : '/kis/limited-auto-buy/status?gate_level=$gateLevel';
    final payload = await _getJsonNoCache(path);
    return KisLimitedAutoBuy.fromJson(payload);
  }

  Future<KisLimitedAutoBuy> runKisLimitedAutoBuyPreflightOnce({
    int? gateLevel,
  }) async {
    final path = gateLevel == null
        ? '/kis/limited-auto-buy/preflight-once'
        : '/kis/limited-auto-buy/preflight-once?gate_level=$gateLevel';
    final payload = await _postJsonBody(path, const {});
    return KisLimitedAutoBuy.fromJson(payload);
  }

  Future<KisLimitedAutoBuy> runKisLimitedAutoBuyOnce({int? gateLevel}) async {
    final path = gateLevel == null
        ? '/kis/limited-auto-buy/run-once'
        : '/kis/limited-auto-buy/run-once?gate_level=$gateLevel';
    final payload = await _postJsonBody(path, const {});
    return KisLimitedAutoBuy.fromJson(payload);
  }

  Future<KisLimitedAutoBuyReview> fetchKisLimitedAutoBuyReview({
    int limit = 20,
    int days = 30,
    String? symbol,
    bool includeRaw = false,
  }) async {
    final query = Uri(queryParameters: {
      'limit': limit.toString(),
      'days': days.toString(),
      if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
      if (includeRaw) 'include_raw': 'true',
    }).query;
    final payload =
        await _getJsonNoCache('/kis/limited-auto-buy/review?$query');
    return KisLimitedAutoBuyReview.fromJson(payload);
  }

  Future<KisLimitedAutoBuyExecutionReview>
      fetchKisLimitedAutoBuyExecutionReview({
    int limit = 20,
    int days = 30,
    String? symbol,
    bool includeRaw = false,
  }) async {
    final query = Uri(queryParameters: {
      'limit': limit.toString(),
      'days': days.toString(),
      if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
      if (includeRaw) 'include_raw': 'true',
    }).query;
    final payload = await _getJsonNoCache(
      '/kis/limited-auto-buy/execution-review?$query',
    );
    return KisLimitedAutoBuyExecutionReview.fromJson(payload);
  }

  Future<KisSingleSymbolTradingResult> runKisSingleSymbolAnalyzeBuy({
    required String symbol,
    int? gateLevel,
    int? quantity,
    double? amount,
    required bool confirmLive,
    bool? dryRun,
    String requestedAction = 'analyze_then_maybe_buy',
    String sourceEndpoint = 'flutter_trading',
    Map<String, dynamic>? sourceContext,
  }) async {
    final body = {
      'symbol': symbol.trim(),
      if (gateLevel != null) 'gate_level': gateLevel,
      if (quantity != null) 'quantity': quantity,
      if (amount != null) 'amount': amount,
      'confirm_live': confirmLive,
      if (dryRun != null) 'dry_run': dryRun,
      'requested_action': requestedAction,
      'source_endpoint': sourceEndpoint,
      if (sourceContext != null && sourceContext.isNotEmpty)
        'source_context': sourceContext,
      'trigger_source': 'manual_kis_single_symbol',
      'mode': 'kis_single_symbol_analyze_buy',
    };
    final payload = await _postJsonBody('/kis/trading/run-once', body);
    return KisSingleSymbolTradingResult.fromJson(payload);
  }

  Future<KisSchedulerLiveResult> runKisSchedulerLiveOnce() async {
    final payload =
        await _postJsonBody('/kis/scheduler/run-live-once', const {});
    return KisSchedulerLiveResult.fromJson(payload);
  }

  Future<KisSchedulerGuardedSellResult>
      fetchKisSchedulerGuardedSellStatus() async {
    final payload = await _getJsonNoCache('/kis/scheduler/guarded-sell/status');
    return KisSchedulerGuardedSellResult.fromJson(payload);
  }

  Future<KisSchedulerGuardedSellResult> runKisSchedulerGuardedSellOnce({
    String? slotLabel,
    bool includeRaw = false,
    String triggerSource = 'scheduler_manual_test',
  }) async {
    final body = <String, dynamic>{
      if (slotLabel != null && slotLabel.trim().isNotEmpty)
        'slot_label': slotLabel.trim(),
      'include_raw': includeRaw,
      'trigger_source': triggerSource,
    };
    final payload = await _postJsonBody(
      '/kis/scheduler/run-guarded-sell-once',
      body,
    );
    return KisSchedulerGuardedSellResult.fromJson(payload);
  }

  Future<KisSchedulerGuardedSellReview> fetchKisSchedulerGuardedSellReview({
    int limit = 20,
    int days = 30,
    String? symbol,
    bool includeRaw = false,
    String? result,
  }) async {
    final query = Uri(queryParameters: {
      'limit': limit.toString(),
      'days': days.toString(),
      if (symbol != null && symbol.trim().isNotEmpty) 'symbol': symbol.trim(),
      if (includeRaw) 'include_raw': 'true',
      if (result != null && result.trim().isNotEmpty) 'result': result.trim(),
    }).query;
    final payload =
        await _getJsonNoCache('/kis/scheduler/guarded-sell/review?$query');
    return KisSchedulerGuardedSellReview.fromJson(payload);
  }

  Future<KisSchedulerGuardedBuyResult>
      fetchKisSchedulerGuardedBuyStatus() async {
    final payload = await _getJsonNoCache('/kis/scheduler/guarded-buy/status');
    return KisSchedulerGuardedBuyResult.fromJson(payload);
  }

  Future<KisSchedulerGuardedBuyResult> runKisSchedulerGuardedBuyOnce({
    String? slotLabel,
    bool includeRaw = false,
    String triggerSource = 'scheduler_manual_test',
  }) async {
    final body = <String, dynamic>{
      if (slotLabel != null && slotLabel.trim().isNotEmpty)
        'slot_label': slotLabel.trim(),
      'include_raw': includeRaw,
      'trigger_source': triggerSource,
    };
    final payload = await _postJsonBody(
      '/kis/scheduler/run-guarded-buy-once',
      body,
    );
    return KisSchedulerGuardedBuyResult.fromJson(payload);
  }

  Future<OpsProductionReadiness> fetchOpsProductionReadiness({
    String provider = 'kis',
    String market = 'KR',
    bool includeDetails = true,
    bool includeRaw = false,
    int days = 7,
    bool includeRecent = true,
  }) async {
    final query = Uri(queryParameters: {
      'provider': provider,
      'market': market,
      'include_details': includeDetails.toString(),
      'include_raw': includeRaw.toString(),
      'days': days.toString(),
      'include_recent': includeRecent.toString(),
    }).query;
    final payload = await _getJsonNoCache('/ops/production-readiness?$query');
    return OpsProductionReadiness.fromJson(payload);
  }

  Future<WatchlistRunResult> runWatchlistForProvider({
    required String provider,
    required int gateLevel,
  }) {
    final normalized = provider.trim().toLowerCase();
    if (normalized == 'kis') {
      return runKisWatchlistPreview(gateLevel: gateLevel);
    }
    return runWatchlistOnce();
  }

  Future<OpsSettings> getOpsSettings() async {
    try {
      final j = await _getJson('/ops/settings');
      final krNoNewEntryAfter = (j['kr_no_new_entry_after'] ??
              j['no_new_entry_after'] ??
              j['kis_limited_auto_buy_no_new_entry_after'] ??
              '14:50')
          .toString();
      final usNoNewEntryAfter =
          (j['us_no_new_entry_after'] ?? '15:45').toString();
      return OpsSettings(
        schedulerEnabled: j['scheduler_enabled'] == true,
        botEnabled: j['bot_enabled'] == true,
        dryRun: j['dry_run'] != false,
        killSwitch: j['kill_switch'] == true,
        brokerMode: (j['broker_mode'] ?? 'Paper').toString(),
        defaultGateLevel: _readInt(j['default_gate_level'], 2),
        maxDailyTrades:
            _readInt(j['max_daily_trades'] ?? j['max_trades_per_day'], 5),
        maxDailyEntries: _readInt(
            j['max_daily_entries'] ?? j['global_daily_entry_limit'], 2),
        minEntryScore: _readInt(j['min_entry_score'], 65),
        minScoreGap: _readInt(j['min_score_gap'], 3),
        currentOperationMode:
            (j['current_operation_mode'] ?? 'safe_mode').toString(),
        maxLiveOrdersPerDay: _readInt(
            j['max_live_orders_per_day'] ??
                j['kis_scheduler_max_live_orders_per_day'],
            1),
        maxPositions: _readInt(
            j['max_positions'] ??
                j['max_open_positions'] ??
                j['kis_limited_auto_buy_max_positions'],
            3),
        maxPositionPct: _readNullableDouble(j['max_position_pct']) ?? 0.03,
        maxOrderNotionalPct:
            _readNullableDouble(j['max_order_notional_pct']) ?? 0.03,
        dailyMaxLossPct: _readNullableDouble(j['daily_max_loss_pct']) ?? 0,
        noNewEntryAfter: krNoNewEntryAfter,
        krNoNewEntryAfter: krNoNewEntryAfter,
        usNoNewEntryAfter: usNoNewEntryAfter,
        usNoNewEntryAfterReadOnly:
            j['us_no_new_entry_after_read_only'] != false,
        usNoNewEntryAfterDerived: j['us_no_new_entry_after_derived'] != false,
        stopLossPct: _readNullableDouble(j['stop_loss_pct']) ?? 0.015,
        takeProfitPct: _readNullableDouble(j['take_profit_pct']) ?? 0.03,
        kisLiveAutoEnabled: j['kis_live_auto_enabled'] == true,
        kisLiveAutoBuyEnabled: j['kis_live_auto_buy_enabled'] == true,
        kisLiveAutoSellEnabled: j['kis_live_auto_sell_enabled'] == true,
        kisLiveAutoRequiresManualConfirm:
            j['kis_live_auto_requires_manual_confirm'] != false,
        kisLiveAutoMaxOrdersPerDay:
            _readInt(j['kis_live_auto_max_orders_per_day'], 1),
        kisLiveAutoMaxNotionalPct:
            _readNullableDouble(j['kis_live_auto_max_notional_pct']) ?? 0.03,
        kisLimitedAutoSellEnabled: j['kis_limited_auto_sell_enabled'] == true,
        kisLimitedAutoStopLossEnabled:
            j['kis_limited_auto_stop_loss_enabled'] == true ||
                j['kis_limited_auto_sell_stop_loss_enabled'] == true,
        kisLimitedAutoTakeProfitEnabled:
            j['kis_limited_auto_take_profit_enabled'] == true ||
                j['kis_limited_auto_sell_take_profit_enabled'] == true,
        kisLimitedAutoSellStopLossEnabled:
            j['kis_limited_auto_stop_loss_enabled'] == true ||
                j['kis_limited_auto_sell_stop_loss_enabled'] == true,
        kisLimitedAutoSellTakeProfitEnabled:
            j['kis_limited_auto_take_profit_enabled'] == true ||
                j['kis_limited_auto_sell_take_profit_enabled'] == true,
        kisLimitedAutoSellRequiresQueueReview:
            j['kis_limited_auto_sell_requires_queue_review'] != false,
        kisLimitedAutoSellMaxOrdersPerDay:
            _readInt(j['kis_limited_auto_sell_max_orders_per_day'], 1),
        kisLimitedAutoSellMaxNotionalPct:
            _readNullableDouble(j['kis_limited_auto_sell_max_notional_pct']) ??
                0.03,
        kisLimitedAutoSellMinShadowOccurrences:
            _readInt(j['kis_limited_auto_sell_min_shadow_occurrences'], 1),
        kisLimitedAutoSellAllowManualReviewTrigger:
            j['kis_limited_auto_sell_allow_manual_review_trigger'] == true,
        kisLimitedAutoSellAllowTakeProfitTrigger:
            j['kis_limited_auto_sell_allow_take_profit_trigger'] == true,
        kisLimitedAutoBuyEnabled: j['kis_limited_auto_buy_enabled'] == true,
        kisLimitedAutoBuyReadinessEnabled:
            j['kis_limited_auto_buy_readiness_enabled'] != false,
        kisLimitedAutoBuyShadowEnabled:
            j['kis_limited_auto_buy_shadow_enabled'] != false,
        kisLimitedAutoBuyRequiresShadowReview:
            j['kis_limited_auto_buy_requires_shadow_review'] != false,
        kisLimitedAutoBuyMaxOrdersPerDay:
            _readInt(j['kis_limited_auto_buy_max_orders_per_day'], 1),
        kisLimitedAutoBuyMaxNotionalPct:
            _readNullableDouble(j['kis_limited_auto_buy_max_notional_pct']) ??
                0.03,
        kisLimitedAutoBuyMinCashBufferKrw: _readNullableDouble(
                j['kis_limited_auto_buy_min_cash_buffer_krw']) ??
            0,
        kisLimitedAutoBuyRequiresExistingSellGuards:
            j['kis_limited_auto_buy_requires_existing_sell_guards'] != false,
        kisLimitedAutoBuyMinFinalScore:
            _readNullableDouble(j['kis_limited_auto_buy_min_final_score']) ??
                75,
        kisLimitedAutoBuyMinConfidence:
            _readNullableDouble(j['kis_limited_auto_buy_min_confidence']) ??
                0.70,
        kisLimitedAutoBuyMaxPositions:
            _readInt(j['kis_limited_auto_buy_max_positions'], 3),
        kisLimitedAutoBuyBlockIfPositionExists:
            j['kis_limited_auto_buy_block_if_position_exists'] != false,
        kisLimitedAutoBuyBlockIfOpenOrderExists:
            j['kis_limited_auto_buy_block_if_open_order_exists'] != false,
        kisLimitedAutoBuyAllowReentrySameDay:
            j['kis_limited_auto_buy_allow_reentry_same_day'] == true,
        kisLimitedAutoBuyRequireMarketOpen:
            j['kis_limited_auto_buy_require_market_open'] != false,
        kisLimitedAutoBuyNoNewEntryAfter:
            (j['kis_limited_auto_buy_no_new_entry_after'] ?? krNoNewEntryAfter)
                .toString(),
        kisLimitedAutoBuyAllowGptHardBlock:
            j['kis_limited_auto_buy_allow_gpt_hard_block'] == true,
        kisSchedulerEnabled: j['kis_scheduler_enabled'] == true,
        kisSchedulerDryRun: j['kis_scheduler_dry_run'] != false,
        kisSchedulerLiveEnabled: j['kis_scheduler_live_enabled'] == true,
        kisSchedulerAllowRealOrders:
            j['kis_scheduler_allow_real_orders'] == true,
        kisSchedulerConfiguredAllowRealOrders:
            j['kis_scheduler_configured_allow_real_orders'] == true,
        kisSchedulerBuyEnabled: j['kis_scheduler_buy_enabled'] == true,
        kisSchedulerSellEnabled: j['kis_scheduler_sell_enabled'] == true,
        kisSchedulerAllowLimitedAutoBuy:
            j['kis_scheduler_allow_limited_auto_buy'] == true,
        kisSchedulerAllowLimitedAutoSell:
            j['kis_scheduler_allow_limited_auto_sell'] == true,
        kisSchedulerMaxLiveOrdersPerDay:
            _readInt(j['kis_scheduler_max_live_orders_per_day'], 1),
        kisSchedulerLiveRequiresDryRunFalse:
            j['kis_scheduler_live_requires_dry_run_false'] != false,
        kisSchedulerLiveRespectKillSwitch:
            j['kis_scheduler_live_respect_kill_switch'] != false,
      );
    } catch (_) {
      return const OpsSettings(
        schedulerEnabled: false,
        botEnabled: false,
        dryRun: true,
        killSwitch: false,
        brokerMode: 'Paper',
        defaultGateLevel: 2,
        maxDailyTrades: 5,
        maxDailyEntries: 2,
        minEntryScore: 65,
        minScoreGap: 3,
      );
    }
  }

  Future<void> updateOpsSettings(Map<String, dynamic> values) async {
    await _putJsonBody('/ops/settings', values);
  }

  Future<OperationModeStatus> fetchOperationMode() async {
    final payload = await _getJsonNoCache('/app/operation-mode');
    return OperationModeStatus.fromJson(payload);
  }

  Future<OperationModeChangeResult> updateOperationMode({
    required String mode,
    required bool acknowledged,
    String? reason,
  }) async {
    final payload = await _putJsonBody('/app/operation-mode', {
      'mode': OperationModeStatus.normalizeMode(mode),
      'acknowledged': acknowledged,
      if (reason != null && reason.trim().isNotEmpty) 'reason': reason.trim(),
    });
    return OperationModeChangeResult.fromJson(payload);
  }

  Future<Map<String, dynamic>> applyOpsSettingsPreset({
    required String preset,
    bool confirmDangerous = false,
  }) async {
    return _postJsonBody('/ops/settings/apply-preset', {
      'preset': preset,
      'confirm_dangerous': confirmDangerous,
    });
  }

  Future<SchedulerStatus> fetchSchedulerStatus() async {
    final payload = await _getJsonNoCache('/scheduler/status');
    return SchedulerStatus.fromJson(payload);
  }

  Future<void> schedulerOn() => _post('/ops/scheduler/on');
  Future<void> schedulerOff() => _post('/ops/scheduler/off');
  Future<void> botOn() => _post('/ops/bot/on');
  Future<void> botOff() => _post('/ops/bot/off');
  Future<void> killSwitchOn() => _post('/ops/kill-switch/on');
  Future<void> killSwitchOff() => _post('/ops/kill-switch/off');
  Future<WatchlistRunResult> runWatchlistOnce() async {
    final j = await _postJson('/trading/run-watchlist-once');
    return WatchlistRunResult.fromJson(j);
  }

  Future<WatchlistRunResult?> fetchLatestWatchlistRunResult() async {
    final uri = Uri.parse('${AppConfig.baseUrl}/trading/watchlist/latest')
        .replace(queryParameters: {
      '_ts': DateTime.now().millisecondsSinceEpoch.toString(),
    });

    try {
      final r = await _client.get(uri, headers: const {
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
      });
      if (r.statusCode == 404 || r.statusCode == 204) return null;
      if (r.statusCode >= 400) {
        throw _apiRequestExceptionFromResponse(r);
      }

      final body = _decodeJsonMapResponse(
        r,
        invalidMessage: 'Invalid latest run response.',
      );
      final rawItem = body.containsKey('item') ? body['item'] : body;
      if (body['has_data'] == false || rawItem == null) return null;
      if (rawItem is! Map) {
        throw const ApiRequestException('Invalid latest run item.');
      }

      return WatchlistRunResult.fromJson(Map<String, dynamic>.from(rawItem));
    } on ApiRequestException {
      rethrow;
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend response: $e');
    } on http.ClientException {
      throw const ApiRequestException(
          'Backend unreachable. Check API_BASE_URL and server status.');
    } catch (e) {
      throw ApiRequestException('Latest watchlist run unavailable: $e');
    }
  }

  Future<ManualTradingRunResult> runTradingOnce({
    required String symbol,
    required int gateLevel,
  }) async {
    final uri = Uri.parse('${AppConfig.baseUrl}/trading/run-once').replace(
      queryParameters: {
        'symbol': symbol.trim().toUpperCase(),
        'gate_level': gateLevel.toString(),
        'trigger_source': 'manual',
      },
    );

    try {
      final r = await _client.post(uri);
      if (r.statusCode == 404) {
        throw const ApiRequestException(
            'Manual trading endpoint is not available on this backend.');
      }
      if (r.statusCode == 422) {
        final body = _decodeUtf8Body(r);
        throw ApiRequestException(
          'Validation failed: $body',
          statusCode: r.statusCode,
          detail: _apiErrorDetailFromBody(body),
        );
      }
      if (r.statusCode >= 400) {
        throw _apiRequestExceptionFromResponse(r);
      }
      return ManualTradingRunResult.fromJson(
        _decodeJsonMapResponse(r),
      );
    } on ApiRequestException {
      rethrow;
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend response: $e');
    } on http.ClientException {
      throw const ApiRequestException(
          'Backend unreachable. Check API_BASE_URL and server status.');
    } catch (_) {
      throw const ApiRequestException(
          'Backend unreachable. Check API_BASE_URL and server status.');
    }
  }

  Future<List<TradingRun>> getRecentTradingRuns() async {
    try {
      final runs = await fetchRecentRuns(limit: 50);
      return runs.map((e) {
        return TradingRun(
          timestamp: e.createdAt,
          triggerSource: e.triggerSource,
          symbol: e.symbol,
          result: e.result,
          reason: e.reason,
          bestScore: 0,
          orderId: e.relatedOrderId,
          action: e.action,
          gateLevel: e.gateLevel,
        );
      }).toList();
    } catch (_) {
      return mockRuns;
    }
  }

  Future<List<TradingLogItem>> fetchAdminAutomationRecentRuns({
    int limit = 20,
  }) async {
    final j = await _getJson('/runs/automation/recent?limit=$limit');
    final items = j['items'] as List<dynamic>? ?? [];
    return items
        .whereType<Map>()
        .map((item) => TradingLogItem.fromJson(Map<String, dynamic>.from(item)))
        .toList();
  }

  Future<AutomationTodayDecisions> fetchUserTodayAiDecisions() async {
    final payload =
        await _getJsonNoCache('/users/me/trading/ai-decisions/today');
    return AutomationTodayDecisions.fromJson(payload);
  }

  Future<AutomationTodayDecisions> fetchAdminTodayAiDecisions() async {
    final payload =
        await _getJsonNoCache('/runs/automation/ai-decisions/today');
    return AutomationTodayDecisions.fromJson(payload);
  }

  Future<List<TradingLogItem>> fetchUserTradingRuns({int limit = 20}) async {
    final j = await _getJsonNoCache('/users/me/trading/runs?limit=$limit');
    final items = j['items'] as List<dynamic>? ?? [];
    return items
        .whereType<Map>()
        .map((item) => TradingLogItem.fromJson(Map<String, dynamic>.from(item)))
        .toList();
  }

  Future<List<SignalLogItem>> fetchUserTradingSignals({int limit = 20}) async {
    final j = await _getJsonNoCache('/users/me/trading/signals?limit=$limit');
    final items = j['items'] as List<dynamic>? ?? [];
    return items
        .whereType<Map>()
        .map((item) => SignalLogItem.fromJson(Map<String, dynamic>.from(item)))
        .toList();
  }

  Future<List<TradingLogItem>> fetchRecentRuns({int limit = 20}) async {
    try {
      final j = await _getJson('/runs/recent?limit=$limit');
      final items = j['items'] as List<dynamic>? ?? [];
      return items
          .whereType<Map>()
          .map((item) =>
              TradingLogItem.fromJson(Map<String, dynamic>.from(item)))
          .toList();
    } on http.ClientException {
      return mockTradingLogs;
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend logs response: $e');
    }
  }

  Future<List<OrderLogItem>> fetchRecentOrders({int limit = 20}) async {
    try {
      final j = await _getJson('/orders/recent?limit=$limit');
      final items = j['items'] as List<dynamic>? ?? [];
      return items
          .whereType<Map>()
          .map((item) => OrderLogItem.fromJson(Map<String, dynamic>.from(item)))
          .toList();
    } on http.ClientException {
      return mockOrderLogs;
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend orders response: $e');
    }
  }

  Future<List<SignalLogItem>> fetchRecentSignals({int limit = 20}) async {
    try {
      final j = await _getJson('/signals/recent?limit=$limit');
      final items = j['items'] as List<dynamic>? ?? [];
      return items
          .whereType<Map>()
          .map(
              (item) => SignalLogItem.fromJson(Map<String, dynamic>.from(item)))
          .toList();
    } on http.ClientException {
      return mockSignalLogs;
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend signals response: $e');
    }
  }

  Future<List<Map<String, dynamic>>> fetchRecentSignalPayloads({
    int limit = 20,
  }) async {
    try {
      final j = await _getJson('/signals/recent?limit=$limit');
      final items = j['items'] as List<dynamic>? ?? [];
      return items
          .whereType<Map>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList();
    } on http.ClientException {
      return const [];
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend signals response: $e');
    }
  }

  Future<LogsSummary> fetchLogsSummary() async {
    try {
      final j = await _getJson('/logs/summary');
      return LogsSummary.fromJson(j);
    } on http.ClientException {
      return mockLogsSummary;
    } on FormatException catch (e) {
      throw ApiRequestException('Invalid backend logs summary: $e');
    }
  }

  WatchlistRunResult getMockRunResult() {
    return const WatchlistRunResult(
      configuredSymbolCount: 50,
      analyzedSymbolCount: 50,
      quantCandidatesCount: 5,
      researchedCandidatesCount: 5,
      finalBestCandidate: 'WMT',
      secondFinalCandidate: 'CSCO',
      tiedFinalCandidates: ['WMT', 'CSCO', 'APP'],
      nearTiedCandidates: ['WMT', 'CSCO', 'APP'],
      tieBreakerApplied: true,
      finalCandidateSelectionReason:
          'Tie-breaker prioritized stability and volume momentum among near-tied final candidates.',
      bestScore: 68,
      finalScoreGap: 0,
      minEntryScore: 65,
      minScoreGap: 3,
      shouldTrade: false,
      triggeredSymbol: null,
      triggerBlockReason: 'weak_final_score_gap',
      finalEntryReady: false,
      finalActionHint: 'watch',
      action: 'hold',
      orderId: null,
      topQuantCandidates: [
        Candidate(
            symbol: 'WMT',
            score: 68,
            note: 'Low drawdown',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap'),
        Candidate(
            symbol: 'CSCO',
            score: 68,
            note: 'Stable trend',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap'),
        Candidate(
            symbol: 'APP',
            score: 68,
            note: 'Momentum',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap')
      ],
      researchedCandidates: [
        Candidate(
            symbol: 'WMT',
            score: 68,
            note: 'Defensive retail signal',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap'),
        Candidate(
            symbol: 'CSCO',
            score: 67,
            note: 'Earnings resilience',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap'),
        Candidate(
            symbol: 'APP',
            score: 67,
            note: 'AI demand',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap')
      ],
      finalRankedCandidates: [
        Candidate(
            symbol: 'WMT',
            score: 68,
            note: 'Selected after tie-breaker',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap'),
        Candidate(
            symbol: 'CSCO',
            score: 68,
            note: 'Near tied',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap'),
        Candidate(
            symbol: 'APP',
            score: 68,
            note: 'Near tied',
            entryReady: false,
            actionHint: 'watch',
            blockReason: 'weak_final_score_gap')
      ],
      result: 'skipped',
      reason: 'weak_final_score_gap',
      triggerSource: 'manual',
    );
  }
}

class _KrPortfolioEndpointResult {
  const _KrPortfolioEndpointResult._({this.payload, this.error});

  factory _KrPortfolioEndpointResult.success(Map<String, dynamic> payload) =>
      _KrPortfolioEndpointResult._(payload: payload);

  factory _KrPortfolioEndpointResult.failure(ApiRequestException error) =>
      _KrPortfolioEndpointResult._(error: error);

  final Map<String, dynamic>? payload;
  final ApiRequestException? error;
}

class _KrPortfolioAuthDetails {
  const _KrPortfolioAuthDetails({
    this.message,
    this.nextRefreshAllowedAt,
    this.tokenExpired = false,
  });

  final String? message;
  final String? nextRefreshAllowedAt;
  final bool tokenExpired;
}

String _decodeUtf8Body(http.Response response) {
  return utf8.decode(response.bodyBytes, allowMalformed: false);
}

Map<String, dynamic> _decodeJsonMapResponse(
  http.Response response, {
  String invalidMessage = 'Invalid backend response.',
}) {
  final decoded = jsonDecode(_decodeUtf8Body(response));
  if (decoded is! Map) {
    throw ApiRequestException(invalidMessage);
  }
  return Map<String, dynamic>.from(decoded);
}

ApiRequestException _apiRequestExceptionFromResponse(http.Response response) {
  final body = _decodeUtf8Body(response);
  final detail = _apiErrorDetailFromBody(body);
  return ApiRequestException(
    'HTTP ${response.statusCode}: $body',
    statusCode: response.statusCode,
    detail: detail,
  );
}

Map<String, dynamic> _apiErrorDetailFromMessage(String message) {
  final marker = RegExp(r'^HTTP\s+\d+:\s*');
  final body = message.replaceFirst(marker, '');
  return _apiErrorDetailFromBody(body);
}

Map<String, dynamic> _apiErrorDetailFromBody(String body) {
  final result = <String, dynamic>{};
  try {
    final decoded = jsonDecode(body);
    if (decoded is! Map) return result;
    final root = Map<String, dynamic>.from(decoded);
    final detail = root['detail'];
    if (detail is Map) {
      final detailMap = Map<String, dynamic>.from(detail);
      _copyKnownKisErrorFields(result, detailMap);
      final nested = detailMap['details'];
      if (nested is Map) {
        _copyKnownKisErrorFields(result, Map<String, dynamic>.from(nested));
      }
    } else if (detail is String) {
      result['msg1'] = detail;
    }
    _copyKnownKisErrorFields(result, root);
  } catch (_) {
    return result;
  }
  return result;
}

void _copyKnownKisErrorFields(
  Map<String, dynamic> target,
  Map<String, dynamic> source,
) {
  const keys = [
    'msg_cd',
    'msg1',
    'rt_cd',
    'token_expired',
    'refresh_guard_reason',
    'next_refresh_allowed_at',
    'refresh_attempted',
    'refresh_guard_bypassed_for_token_expired',
    'retry_failed',
  ];
  for (final key in keys) {
    final value = source[key];
    if (value != null && target[key] == null) target[key] = value;
  }
}

Map<String, dynamic> _safeKisAuditSourceMetadata(
    Map<String, dynamic>? sourceMetadata) {
  if (sourceMetadata == null) return const <String, dynamic>{};
  final source = sourceMetadata['source'];
  final isExitPreflight = source == 'kis_live_exit_preflight';
  final isExitShadow = source == 'kis_exit_shadow_decision';
  final isPortfolioManualSell = source == 'kis_portfolio_manual_sell';
  final isWatchlistPrefill = source == 'watchlist_candidate';
  final isDirectManualTicket = source == 'single_symbol_trading';
  final isAgentPlanPrefill = source == 'agent_plan';
  if (!isExitPreflight &&
      !isExitShadow &&
      !isPortfolioManualSell &&
      !isWatchlistPrefill &&
      !isDirectManualTicket &&
      !isAgentPlanPrefill) {
    return const <String, dynamic>{};
  }

  final result = <String, dynamic>{};
  const stringKeys = {
    'source',
    'source_type',
    'source_context',
    'operator_action_source',
    'market',
    'broker',
    'preflight_id',
    'preflight_run_key',
    'preflight_checked_at',
    'shadow_decision_run_key',
    'shadow_decision_checked_at',
    'checked_at',
    'exit_trigger',
    'trigger_source',
    'symbol',
    'company_name',
    'exit_reason',
    'action_hint',
    'block_reason',
    'candidate_reason',
    'candidate_action_hint',
    'candidate_block_reason',
    'agent_plan_key',
    'command_type',
    'domain',
    'plan_status',
    'scope_hash',
    'auth_type',
    'auth_status',
  };
  const numberKeys = {
    'gate_level',
    'score',
    'candidate_rank',
    'candidate_score',
    'unrealized_pl',
    'unrealized_pl_pct',
    'cost_basis',
    'current_value',
    'current_price',
    'suggested_quantity',
    'quantity',
    'estimated_amount',
    'agent_plan_id',
    'command_log_id',
    'auth_approval_request_id',
    'notional',
  };
  const boolKeys = {
    'manual_confirm_required',
    'auto_buy_enabled',
    'auto_sell_enabled',
    'scheduler_real_order_enabled',
    'real_order_submit_allowed',
    'real_order_submitted',
    'broker_submit_called',
    'manual_submit_called',
    'preflight_real_order_submitted',
    'preflight_broker_submit_called',
    'preflight_manual_submit_called',
    'shadow_real_order_submitted',
    'shadow_broker_submit_called',
    'shadow_manual_submit_called',
    'entry_ready',
    'candidate_entry_ready',
    'watchlist_click_submits_order',
    'requires_auth',
    'requires_user_review',
    'requires_user_validation',
    'requires_confirm_live',
  };
  const listKeys = {'risk_flags', 'gating_notes'};

  for (final key in stringKeys) {
    final text = _auditString(sourceMetadata[key]);
    if (text != null) result[key] = text;
  }
  for (final key in numberKeys) {
    final number = _auditNumber(sourceMetadata[key]);
    if (number != null) result[key] = number;
  }
  for (final key in boolKeys) {
    final value = _auditBool(sourceMetadata[key]);
    if (value != null) result[key] = value;
  }
  for (final key in listKeys) {
    final values = _auditStringList(sourceMetadata[key]);
    if (values.isNotEmpty) result[key] = values;
  }
  for (final key in const {
    'trigger_flags',
    'position_snapshot',
    'runtime_safety_snapshot',
  }) {
    final value = sourceMetadata[key];
    if (value is Map) {
      result[key] = Map<String, dynamic>.from(value.cast<String, dynamic>());
    }
  }

  result['source'] = isPortfolioManualSell
      ? 'kis_portfolio_manual_sell'
      : isExitShadow
          ? 'kis_exit_shadow_decision'
          : isExitPreflight
              ? 'kis_live_exit_preflight'
              : isWatchlistPrefill
                  ? 'watchlist_candidate'
                  : isAgentPlanPrefill
                      ? 'agent_plan'
                      : 'single_symbol_trading';
  result['source_type'] = isPortfolioManualSell
      ? 'operator_confirmed_position_exit'
      : isExitShadow
          ? 'dry_run_sell_simulation'
          : isExitPreflight
              ? 'manual_confirm_exit'
              : isWatchlistPrefill
                  ? (_auditString(sourceMetadata['source_type']) ??
                      'manual_buy_ticket_prefill')
                  : isAgentPlanPrefill
                      ? 'agent_manual_ticket_prefill'
                      : 'manual_buy_ticket_prefill';
  result['source_context'] = isPortfolioManualSell
      ? 'audit_sell_manual_ticket'
      : isExitShadow
          ? 'shadow_exit_manual_sell'
          : isExitPreflight
              ? 'exit_preflight_manual_sell'
              : isWatchlistPrefill
                  ? 'watchlist_analyze_in_trading'
                  : isAgentPlanPrefill
                      ? 'agent_manual_prefill'
                      : 'direct_manual_ticket';
  result['operator_action_source'] = result['source_context'];
  result['manual_confirm_required'] = true;
  result['auto_buy_enabled'] = false;
  result['auto_sell_enabled'] = false;
  result['scheduler_real_order_enabled'] = false;
  result['real_order_submit_allowed'] = isPortfolioManualSell
      ? (_auditBool(sourceMetadata['real_order_submit_allowed']) ?? false)
      : false;
  result['real_order_submitted'] = false;
  result['broker_submit_called'] = false;
  result['manual_submit_called'] = false;
  if (isPortfolioManualSell) {
    return result;
  } else if (isExitShadow) {
    result['shadow_real_order_submitted'] = false;
    result['shadow_broker_submit_called'] = false;
    result['shadow_manual_submit_called'] = false;
  } else {
    result['preflight_real_order_submitted'] = false;
    result['preflight_broker_submit_called'] = false;
    result['preflight_manual_submit_called'] = false;
  }
  return result;
}

String? _auditString(Object? value) {
  final text = value?.toString().trim();
  if (text == null || text.isEmpty || text == 'null') return null;
  return text.length > 200 ? text.substring(0, 200) : text;
}

num? _auditNumber(Object? value) {
  if (value is num) return value;
  final text = value?.toString().trim().replaceAll(',', '');
  if (text == null || text.isEmpty || text == 'null') return null;
  return num.tryParse(text);
}

bool? _auditBool(Object? value) {
  if (value == null) return null;
  if (value is bool) return value;
  if (value is num) return value != 0;
  final text = value.toString().trim().toLowerCase();
  if (text == 'true' || text == '1' || text == 'yes') return true;
  if (text == 'false' || text == '0' || text == 'no') return false;
  return null;
}

List<String> _auditStringList(Object? value) {
  if (value is! List) return const [];
  return [
    for (final item in value)
      if (_auditString(item) != null) _auditString(item)!,
  ];
}

const mockRuns = <TradingRun>[
  TradingRun(
      timestamp: '2026-04-26T12:20:00Z',
      triggerSource: 'manual',
      symbol: 'WMT',
      result: 'skipped',
      reason: 'weak_final_score_gap',
      bestScore: 68,
      orderId: null,
      action: 'hold',
      gateLevel: 2),
  TradingRun(
      timestamp: '2026-04-26T09:00:00Z',
      triggerSource: 'scheduler',
      symbol: 'CSCO',
      result: 'skipped',
      reason: 'weak_final_score_gap',
      bestScore: 67,
      orderId: null,
      action: 'hold',
      gateLevel: 2),
];
