import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:auto_invest_dashboard/app.dart';
import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:auto_invest_dashboard/core/theme/app_theme.dart';
import 'package:auto_invest_dashboard/features/dashboard/dashboard_controller.dart';
import 'package:auto_invest_dashboard/features/home/home_screen.dart';
import 'package:auto_invest_dashboard/models/auth_session.dart';
import 'package:auto_invest_dashboard/models/ops_settings.dart';
import 'package:auto_invest_dashboard/models/portfolio_summary.dart';
import 'package:auto_invest_dashboard/models/scheduler_status.dart';
import 'package:auto_invest_dashboard/models/trade_fill_history.dart';
import 'package:auto_invest_dashboard/models/user_broker_account_snapshot.dart';

void main() {
  testWidgets('active profile and canonical stop use the scheduler status',
      (tester) async {
    final controller = _SafetyController(_FakeApi())
      ..schedulerStatusLoaded = true
      ..schedulerStatus = SchedulerStatus.fromJson({
        'canonical_scheduler_active': true,
        'current_operation_mode': 'live',
        'next_profile_run_at': '2026-12-14T04:30:00Z',
        'active_profile': {
          'id': 4,
          'name': 'Production profile',
          'provider': 'kis',
          'market': 'KR',
          'gpt_analysis_runtime': {'v1_model': 'production-model'},
        },
      });
    await _mount(tester, controller, app: true);
    expect(find.text('Production profile'), findsOneWidget);
    expect(find.textContaining('Pattern C V1'), findsOneWidget);
    expect(find.textContaining('KST 13:30'), findsOneWidget);
    final stop = find.byKey(const ValueKey('home-emergency-stop'));
    await tester.tap(stop);
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(TextButton, 'Cancel'));
    await tester.pumpAndSettle();
    expect(controller.modeStops, 0);
    await tester.tap(stop);
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(FilledButton, 'Confirm'));
    await tester.pumpAndSettle();
    expect(controller.modeStops, 1);
    expect(controller.legacyStops, 0);
  });

  testWidgets('Home keeps compact account metrics, safety and the latest AI decision',
      (tester) async {
    final api = _FakeApi();
    final controller = _controller(api, positions: 5)..settings = _liveSettings;
    await _mount(tester, controller);
    final card = find.byKey(const ValueKey('home-portfolio-card'));
    for (final label in ['총자산', '평가손익', '보유 종목 수', '₩350,000']) {
      expect(find.descendant(of: card, matching: find.text(label)), findsOneWidget);
    }
    expect(find.text('현금 잔액'), findsNothing);
    expect(find.textContaining('FAKE0'), findsNothing);
    expect(find.byKey(const ValueKey('assets-completed-fills')), findsNothing);
    expect(find.byKey(const ValueKey('home-latest-ai-decision-card-surface')), findsOneWidget);
    final mode = find.byKey(const ValueKey('home-operation-mode-card'));
    for (final text in ['LIVE', '긴급 정지 ON', '실거래 차단']) {
      expect(find.descendant(of: mode, matching: find.text(text)), findsOneWidget);
    }
    controller.settings = _liveSettings.copyWith(killSwitch: false);
    controller.userTradingSettings = {
      'auto_trading_enabled': true,
      'auto_trading_provider': 'alpaca',
      'live_trading_enabled': true,
      'kill_switch': true,
    };
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.darkTheme,
      home: Scaffold(
        body: HomeScreen(
          controller: controller,
          readOnlyUser: true,
          userTradingMode: 'live',
        ),
      ),
    ));
    await tester.pumpAndSettle();
    for (final text in ['LIVE', '긴급 정지 ON · 실거래 차단', 'KIS 스케줄러 OFF']) {
      expect(find.descendant(of: mode, matching: find.text(text)), findsOneWidget);
    }
    expect(api.calls, isEmpty);
    controller.dispose();
  });

  for (final width in [320.0, 375.0, 1280.0]) {
    testWidgets('Home and Assets fit width $width and larger text', (tester) async {
      final api = _FakeApi();
      final controller = _controller(api, positions: 5)..settings = _liveSettings;
      await _mount(tester, controller, app: true, width: width, textScale: 1.3);
      await tester.tap(find.byKey(const ValueKey('home-open-assets')));
      await tester.pumpAndSettle();
      expect(find.byKey(const ValueKey('asset-holding-FAKE0')), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('asset-holding-FAKE0')));
      await tester.pumpAndSettle();
      if (width < 1024) {
        expect(find.text('평균 매입가'), findsOneWidget);
        await tester.tap(find.byKey(const ValueKey('assets-account-details')));
        await tester.pumpAndSettle();
      } else {
        expect(find.descendant(of: find.byType(AlertDialog), matching: find.text('평균 매입가')), findsOneWidget);
        await tester.tap(find.text('닫기'));
        await tester.pumpAndSettle();
        expect(find.byKey(const ValueKey('assets-desktop-account-details')), findsOneWidget);
      }
      expect(find.text('₩150,000'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('assets-performance-tab')));
      await tester.pumpAndSettle();
      expect(find.byKey(const ValueKey('assets-performance-limited')), findsOneWidget);
      expect(api.calls, isEmpty);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('Transactions loads on demand and keeps pending orders apart from fills', (tester) async {
    final api = _FakeApi();
    final controller = _controller(api, positions: 1);
    await _mount(tester, controller, app: true);
    await tester.tap(find.byKey(const ValueKey('home-open-assets')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('assets-completed-fills')), findsNothing);
    expect(api.calls, isEmpty);
    await tester.tap(find.byKey(const ValueKey('assets-transactions-tab')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('assets-open-order-pending-1')), findsOneWidget);
    expect(find.byKey(const ValueKey('trade-fill-kis:1')), findsOneWidget);
    expect(find.textContaining('2026-11-09 10:01:00 KST'), findsWidgets);
    expect(find.textContaining('부분 체결'), findsOneWidget);
    expect(api.calls.single['offset'], 0);
    await tester.tap(find.byIcon(Icons.home_outlined));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('desktop-destination-2')));
    await tester.pumpAndSettle();
    expect(api.calls, hasLength(1));

    for (final period in ['week', 'month', 'year', 'today']) {
      await tester.tap(find.byKey(ValueKey('trade-period-$period')));
      await tester.pumpAndSettle();
      expect(api.calls.last['period'], period);
    }
    final more = find.byKey(const ValueKey('trade-history-more'));
    await tester.ensureVisible(more);
    await tester.tap(more);
    await tester.pumpAndSettle();
    expect(api.calls.last['offset'], 20);
    expect(api.calls.last['asOf'], '2026-11-09T15:00:00+09:00');
    expect(controller.tradeFills.map((fill) => fill.id).toSet(), hasLength(4));
  });

  testWidgets('Loading and unavailable fills stay distinct from a verified empty period', (tester) async {
    final first = Completer<TradeFillPage>();
    final api = _FakeApi()..pending = first;
    final controller = _controller(api);
    await _mount(tester, controller, app: true);
    await tester.tap(find.byKey(const ValueKey('home-open-assets')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('assets-transactions-tab')));
    await tester.pump();
    await tester.pump();
    final empty = find.text('선택한 기간에 실제 체결 내역이 없습니다.');
    expect(find.byKey(const ValueKey('trade-history-loading')), findsOneWidget);
    expect(empty, findsNothing);
    api.pending = null;
    first.complete(_page(empty: true));
    await tester.pumpAndSettle();
    expect(empty, findsOneWidget);

    final refresh = find.byKey(const ValueKey('trade-history-refresh'));
    final retry = find.byKey(const ValueKey('trade-history-retry'));
    api.fail = true;
    await tester.tap(refresh);
    await tester.pumpAndSettle();
    expect(retry, findsOneWidget);
    api.fail = false;
    for (final error in {
      'not_connected': '한국투자증권 계좌 연결이 필요합니다.',
      'authentication_failed': '한국투자증권 인증을 확인해 주세요.',
      'error': '거래 내역을 불러오지 못했습니다.',
      'incomplete': '일부 거래 내역을 확인하지 못했습니다.',
    }.entries) {
      api.brokerStatus = error.key;
      await tester.tap(retry);
      await tester.pumpAndSettle();
      expect(find.text(error.value), findsOneWidget);
      expect(empty, findsNothing);
      expect(find.byKey(const ValueKey('trade-history-buy-total')), findsNothing);
      expect(find.text('₩350,000'), findsOneWidget);
    }
    api.brokerStatus = null;
    await tester.tap(retry);
    await tester.pumpAndSettle();
    expect(find.text('체결 25건'), findsOneWidget);
  });

  testWidgets('An empty stale account preserves legitimate zeros and the last successful timestamp', (tester) async {
    final controller = _controller(_FakeApi())
      ..krPortfolioSummary = PortfolioSummary(
        currency: 'KRW', positionsCount: 0, pendingOrdersCount: 0, totalCostBasis: 0,
        totalMarketValue: 0, totalUnrealizedPl: 0, totalUnrealizedPlpc: 0, cash: 0,
        positions: [], pendingOrders: [], totalAssetValue: 0,
        environment: 'live', isStale: true, staleAccountSnapshotAt: DateTime.utc(2026, 12, 14, 1),
      );
    await _mount(tester, controller, app: true);
    await tester.tap(find.byKey(const ValueKey('home-open-assets')));
    await tester.pumpAndSettle();
    final contextBar = find.byKey(const ValueKey('desktop-context-bar'));
    for (final label in ['KIS', 'KR', 'LIVE']) {
      expect(find.descendant(of: contextBar, matching: find.text(label)), findsOneWidget);
    }
    expect(find.text('KRW'), findsOneWidget);
    expect(find.textContaining('2026-12-14 10:00:00 KST'), findsOneWidget);
    expect(find.text('이전 계좌 정보'), findsOneWidget);
    expect(find.text('₩0'), findsWidgets);
    expect(find.text('보유 종목 없음'), findsOneWidget);
  });

  test('regular user KIS GET targets only the authenticated user endpoint',
      () async {
    final api = ApiClient(client: MockClient((request) async {
      expect(request.method, 'GET');
      expect(request.url.path, '/users/me/trading/executions');
      expect(request.url.queryParameters['period'], 'day');
      expect(request.url.queryParameters.containsKey('user_id'), isFalse);
      expect(request.url.queryParameters.containsKey('CANO'), isFalse);
      return http.Response(jsonEncode(_payload()), 200,
          headers: {'content-type': 'application/json; charset=utf-8'});
    }));
    await api.fetchTradeFills(provider: 'kis', userScoped: true);
  });

  test('malformed broker success cannot masquerade as zero', () {
    expect(() => TradeFillPage.fromJson({..._payload(), 'count': null}),
        throwsFormatException);
    expect(() => TradeFillPage.fromJson({..._payload(), 'complete': false}),
        throwsFormatException);
  });

  test('late responses never restore previous broker or account data',
      () async {
    final api = _FakeApi();
    final controller = _controller(api);
    final oldRequest = Completer<TradeFillPage>();
    api.pending = oldRequest;
    final first = controller.loadTradeFills();
    controller.setProvider(SelectedProvider.alpaca);
    expect(controller.tradeFills, isEmpty);
    api.pending = null;
    await controller.loadTradeFills();
    oldRequest.complete(_page());
    await first;
    expect(
        controller.tradeFills.every((fill) => fill.currency == 'USD'), isTrue);
    controller.beginAuthenticatedSession(const AuthUser(
        id: 1,
        username: 'admin',
        role: 'admin',
        enabled: true,
        setupCompleted: true));
    final next = controller.beginAuthenticatedSession(const AuthUser(
        id: 17,
        username: 'test01',
        role: 'user',
        enabled: true,
        setupCompleted: true));
    expect(controller.tradeFills, isEmpty);
    expect(next.tradeFills, isEmpty);
    next.dispose();
    controller.dispose();
  });

  test('API uses GET with period, offset and snapshot boundary only', () async {
    final api = ApiClient(client: MockClient((request) async {
      expect(request.method, 'GET');
      expect(request.url.path, '/kis/account/executions');
      expect(Map.of(request.url.queryParameters)..remove('_ts'), {
        'period': 'year',
        'limit': '20',
        'offset': '20',
        'as_of': '2026-11-09T15:00:00+09:00',
      });
      return http.Response(jsonEncode(_payload()), 200,
          headers: {'content-type': 'application/json; charset=utf-8'});
    }));
    await api.fetchTradeFills(
        provider: 'kis',
        period: 'year',
        offset: 20,
        asOf: '2026-11-09T15:00:00+09:00');
  });

  test(
      'older period and retired login requests cannot overwrite the current list',
      () async {
    final api = _FakeApi();
    final controller = _controller(api);
    final oldPeriod = Completer<TradeFillPage>();
    api.pending = oldPeriod;
    final first = controller.loadTradeFills();
    api.pending = null;
    await controller.loadTradeFills(period: 'year');
    oldPeriod.complete(_page(empty: true));
    await first;
    expect(controller.tradeFillPeriod, 'year');
    expect(controller.tradeFills, isNotEmpty);

    controller.beginAuthenticatedSession(const AuthUser(
        id: 1,
        username: 'admin',
        role: 'admin',
        enabled: true,
        setupCompleted: true));
    final oldAccount = Completer<TradeFillPage>();
    api.pending = oldAccount;
    final oldRead = controller.loadTradeFills(force: true);
    final next = controller.beginAuthenticatedSession(const AuthUser(
        id: 17,
        username: 'test01',
        role: 'user',
        enabled: true,
        setupCompleted: true));
    api.pending = null;
    await next.loadTradeFills();
    oldAccount.complete(_page(empty: true));
    await oldRead;
    expect(controller.tradeFills, isEmpty);
    expect(next.tradeFills, isNotEmpty);
    controller.dispose();
    next.dispose();
  });

  test('missing portfolio amounts remain unknown for user snapshots and JSON',
      () {
    final summary = PortfolioSummary.fromUserBrokerAccount(
        UserBrokerAccountSnapshot.fromJson({
      'provider': 'kis',
      'connected': true,
      'account': {'currency': 'KRW'},
      'positions': [
        {'symbol': 'FAKE', 'quantity': 1}
      ],
    }));
    expect(summary.cashKnown, isFalse);
    expect(summary.marketValueKnown, isFalse);
    expect(summary.unrealizedPlKnown, isFalse);
    expect(summary.positions.single.unrealizedPlKnown, isFalse);
    expect(PortfolioSummary.fromJson({}).unrealizedPlKnown, isFalse);
  });
}

Future<void> _mount(WidgetTester tester, DashboardController controller,
    {double width = 1280, double textScale = 1, bool app = false}) async {
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = Size(width, 1600);
  tester.platformDispatcher.textScaleFactorTestValue = textScale;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  await tester.pumpWidget(app ? AutoInvestApp(controller: controller)
      : MaterialApp(theme: AppTheme.darkTheme, home: Scaffold(body: HomeScreen(controller: controller))));
  await tester.pumpAndSettle();
}

DashboardController _controller(_FakeApi api, {int positions = 0}) =>
    DashboardController(api, autoload: false)
      ..portfolioLoaded = true
      ..krPortfolioSummary = PortfolioSummary.fromJson({
        'currency': 'KRW',
        'total_asset_value': 350000,
        'total_market_value': 123456,
        'environment': 'live',
        'pending_orders': [
          {'id': 'pending-1', 'symbol': 'PENDING', 'status': 'accepted', 'qty': 1},
        ],
        'total_unrealized_pl': -123,
        'cash': 200000,
        'orderable_cash': 150000,
        'positions': [
          for (var i = 0; i < positions; i++)
            {
              'symbol': 'FAKE$i',
              'name': '가짜종목$i',
              'qty': 2,
              'unrealized_pl': i.isEven ? 123 : -123,
            }
        ],
      });

const _liveSettings = OpsSettings(
    schedulerEnabled: true,
    botEnabled: true,
    dryRun: false,
    killSwitch: true,
    brokerMode: 'Live',
    defaultGateLevel: 2,
    maxDailyTrades: 5,
    maxDailyEntries: 2,
    minEntryScore: 65,
    minScoreGap: 3,
    currentOperationMode: 'full_live_test_mode',
    kisSchedulerAllowRealOrders: true);

Map<String, dynamic> _payload(
        {bool empty = false, bool more = false, String provider = 'kis'}) =>
    {
      'environment': 'live',
      'end_at': '2026-11-09T15:00:00+09:00',
      'source': 'kis_broker_executions',
      'status': 'success',
      'complete': true,
      'count': empty ? 0 : 25,
      'total_buy_amount': empty ? 0 : 30000,
      'total_sell_amount': empty ? 0 : 15000,
      'unknown_amount_count': 0,
      'next_offset': empty || more ? null : 20,
      'items': [
        if (!empty)
          for (final i in more ? [3, 4] : [1, 2, 3])
            {
              'id': '$provider:$i',
              'symbol': 'FAKE$i',
              'name': '가짜종목$i',
              'side': i.isEven ? 'sell' : 'buy',
              'filled_qty': 2,
              'avg_fill_price': 15000,
              'filled_amount': 30000,
              'currency': provider == 'kis' ? 'KRW' : 'USD',
              'partial': i == 1,
              'trade_date': '2026-11-09',
              'executed_at': '2026-11-09T01:01:00Z',
            }
      ],
    };

TradeFillPage _page(
        {bool empty = false, bool more = false, String provider = 'kis'}) =>
    TradeFillPage.fromJson(
        _payload(empty: empty, more: more, provider: provider));

class _FakeApi extends ApiClient {
  _FakeApi() : super(client: MockClient((_) async => http.Response('{}', 503)));
  bool fail = false;
  String? brokerStatus;
  Completer<TradeFillPage>? pending;
  final calls = <Map<String, Object?>>[];

  @override
  Future<TradeFillPage> fetchTradeFills(
      {required String provider,
      bool userScoped = false,
      String period = 'today',
      int offset = 0,
      String? asOf}) async {
    calls.add({
      'provider': provider,
      'period': period,
      'offset': offset,
      'asOf': asOf
    });
    if (fail) throw const ApiRequestException('fake failure');
    if (brokerStatus != null) {
      return TradeFillPage.fromJson({
        ..._payload(empty: true),
        'status': brokerStatus,
        'complete': false,
        'count': null,
        'total_buy_amount': null,
        'total_sell_amount': null
      });
    }
    if (pending != null) return pending!.future;
    return _page(more: offset > 0, provider: provider);
  }
}

class _SafetyController extends DashboardController {
  _SafetyController(super.apiClient) : super(autoload: false);

  int modeStops = 0;
  int legacyStops = 0;

  @override
  Future<ActionResult> turnOffAutomationMode({String? reason}) async {
    modeStops += 1;
    return const ActionResult(success: true, message: 'Stopped');
  }

  @override
  Future<ActionResult> toggleKillSwitch(bool value) async {
    legacyStops += 1;
    return const ActionResult(success: true, message: 'Stopped');
  }
}
