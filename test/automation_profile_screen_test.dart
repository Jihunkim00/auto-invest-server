import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:auto_invest_dashboard/features/automation_profile/automation_profile_screen.dart';

class _ProfileClient extends http.BaseClient {
  final List<Map<String, dynamic>> writes = <Map<String, dynamic>>[];
  final requestedPaths = <String>[];
  bool failGptSave = false;
  bool persistGptEdits = false;
  Map<String, dynamic>? gptShadowResponse;
  final Map<String, dynamic> profile = {
    'id': 1,
    'profile_key': 'demo',
    'name': 'Demo profile',
    'provider': 'kis',
    'market': 'KR',
    'enabled': false,
    'status': 'disabled',
    'settings': {
      'max_open_positions': 1,
      'capital': {
        'sizing_mode': 'fixed_budget',
        'target_position_pct': 10,
        'max_position_pct': 12,
        'max_total_exposure_pct': 30,
        'fixed_budget': 500000,
        'max_order_notional_krw': 500000,
      },
      'universe': {'watchlist_size': 50},
      'entry': {
        'analysis_times': ['09:10']
      },
      'operation': {'start_date': '2026-08-17', 'end_date': '2026-09-18'},
      'exit': {'stop_loss_pct': 2, 'take_profit_pct': 3},
    },
  };

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    requestedPaths.add(request.url.path);
    final path = request.url.path.replaceFirst(
      '/users/me/automation-profiles',
      '/strategy-profiles',
    );
    if (request is http.Request &&
        request.method != 'GET' &&
        request.body.isNotEmpty) {
      writes.add(Map<String, dynamic>.from(jsonDecode(request.body) as Map));
    }
    dynamic body;
    if (persistGptEdits &&
        request.method == 'PUT' &&
        request.url.path == '/strategy-profiles/1') {
      if (failGptSave) {
        return http.StreamedResponse(
          Stream.value(utf8.encode('{"detail":"validation_failed"}')),
          422,
          headers: {'content-type': 'application/json'},
        );
      }
      (profile['settings'] as Map)['gpt_analysis'] = writes.last['gpt_analysis'];
    }
    if (path == '/strategy-profiles') {
      body = request.method == 'GET'
          ? {
              'profiles': [profile],
              'active_profile': null
            }
          : profile;
    } else if (request.url.path == '/symbols/search') {
      body = {
        'results': [
          {'symbol': '005930', 'name': '삼성전자'}
        ]
      };
    } else if (path == '/strategy-profiles/1/gpt-shadow') {
      body = gptShadowResponse ?? {'items': []};
    } else if (path == '/strategy-profiles/1/capital-state') {
      body = {
        'capital_state': {
          'initial_budget_krw': 500000,
          'cumulative_realized_pnl_krw': -12000,
          'current_strategy_budget_krw': 488000,
          'broker_orderable_cash_krw': 450000,
          'effective_next_entry_budget_krw': 300000,
        },
      };
    } else {
      body = profile;
    }
    final bytes = utf8.encode(jsonEncode(body));
    return http.StreamedResponse(Stream.value(bytes), 200,
        headers: {'content-type': 'application/json'});
  }
}

void main() {
  testWidgets('Regular-user Schedule opens its scoped C V3 readiness',
      (tester) async {
    tester.view.physicalSize = const Size(800, 3200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient()
      ..gptShadowResponse = {
        'items': [
          {
            'symbol': '012750',
            'c_score_version': 'c-sl-reversal-v3',
            'gpt_v2_status': 'unavailable',
            'primary_failure_reason': 'insufficient_historical_macd_warmup',
            'historical_30m_count': 24,
            'historical_30m_required': 60,
            'historical_readiness': {
              'daily_request_budget': {'used': 42, 'limit': 160},
            },
          },
        ],
      };
    await tester.pumpWidget(MaterialApp(
      home: AutomationProfileScreen(
        apiClient: ApiClient(client: client),
        userScoped: true,
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pumpAndSettle();
    final results = find.byKey(const ValueKey('gpt-shadow-results-1'));
    await tester.ensureVisible(results);
    await tester.tap(results);
    await tester.pumpAndSettle();
    await tester.tap(find.text('012750 · C V3 섀도 전용'));
    await tester.pumpAndSettle();
    expect(find.textContaining('과거 분봉 준비 중 24 / 60개'), findsWidgets);
    expect(find.text('일일 조회 42 / 160회'), findsOneWidget);
    expect(client.requestedPaths,
        contains('/users/me/automation-profiles/1/gpt-shadow'));
    expect(client.requestedPaths,
        isNot(contains('/strategy-profiles/1/gpt-shadow')));
    expect(client.writes, isEmpty);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Schedule displays server GPT models, budget and estimated usage',
      (tester) async {
    tester.view.physicalSize = const Size(800, 3200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    client.profile['gpt_analysis_runtime'] = {
      'v1_model': 'gpt-6-luna', 'v1_reasoning_effort': 'xhigh',
      'v2_model': 'gpt-6.2-sol', 'v2_reasoning_effort': 'medium',
      'v2_configuration_status': 'configured', 'monthly_budget_usd': 15,
    };
    client.gptShadowResponse = {
      'usage': {'monthly_estimated_v2_usd': .045},
      'shadow_analysis_status': 'position_management_only',
      'items': [
        {
          'symbol': '000660',
          'c_score_version': 'c-sl-reversal-v3',
          'legacy_c_score': 72,
          'reversal_score_c_v3': 82.92,
          'reversal_stage_c_v3': 'reversal_confirmed',
          'gpt_v2_status': 'skipped_c_gate',
          'data_quality_c_v3': 'partial',
          'c_v3_gate_passed': false,
          'c_v3_block_reasons': ['limited_reward_to_risk'],
          'c_v3_components': {'daily_oversold': 35, 'stop_loss_fit': 81},
        },
        {
          'symbol': '022100',
          'c_score_version': 'c-sl-reversal-v3',
          'gpt_v2_status': 'unavailable',
          'primary_failure_reason': 'stale_or_future_quote',
          'historical_30m_count': 39,
          'historical_30m_required': 60,
          'historical_30m_target': 100,
          'historical_session_count': 3,
          'historical_readiness': {
            'verified_sessions': 3,
            'daily_request_budget': {'used': 42, 'limit': 160},
            'last_prefetch_failure': {
              'date': '2026-12-04',
              'reason': 'provider_unavailable',
            },
            'sessions': [
              {
                'date': '2026-12-04',
                'status': 'incomplete_pagination',
                'pages': 2,
                'completed_30m': 0,
                'next_cursor': '2026-12-04T11:18:00+09:00',
                'received_minutes': 240,
                'expected_minutes': 380,
                'auction_excluded_minutes': 10,
                'auction_rows': 0,
                'missing_intervals': [
                  ['2026-12-04T09:00:00+09:00', '2026-12-04T11:18:00+09:00'],
                  ['2026-12-04T12:36:00+09:00', '2026-12-04T12:36:00+09:00'],
                ],
              },
            ],
          },
          'current_session_expected_minutes': 120,
          'current_session_received_minutes': 118,
          'current_session_missing_minutes': 2,
        },
      ],
      'historical_c_v2': [
        {'symbol': '005930', 'gpt_v2_status': 'partial', 'c_v2_score': 77},
      ],
    };
    await tester.pumpWidget(MaterialApp(
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pumpAndSettle();
    expect(find.text('V1 gpt-6-luna · xhigh'), findsOneWidget);
    expect(find.text('V2 gpt-6.2-sol · medium'), findsOneWidget);
    expect(find.textContaining('USD 15.00'), findsOneWidget);
    final panel = find.byKey(const ValueKey('gpt-shadow-results-1'));
    await tester.ensureVisible(panel);
    await tester.tap(panel);
    await tester.pumpAndSettle();
    expect(find.textContaining('USD 0.0450'), findsOneWidget);
    expect(find.text('보유 종목 관리 중 — 신규 진입 분석 미실행'), findsOneWidget);
    final current = find.text('000660 · C V3 섀도 전용');
    await tester.ensureVisible(current);
    await tester.pumpAndSettle();
    await tester.tap(find.ancestor(of: current, matching: find.byType(ListTile)).first);
    await tester.pumpAndSettle();
    expect(find.textContaining('C V1 실거래 점수 72.00 · C V3 82.92'), findsOneWidget);
    expect(find.text('손익비 부족'), findsOneWidget);
    expect(find.text('일봉 과매도 35.00'), findsOneWidget);
    final readiness = find.text('022100 · C V3 섀도 전용');
    final readinessTile =
        find.ancestor(of: readiness, matching: find.byType(ListTile)).first;
    await tester.ensureVisible(readinessTile);
    await tester.pumpAndSettle();
    await tester.tap(readinessTile);
    await tester.pumpAndSettle();
    expect(find.textContaining('시세 시각 검증 실패'), findsWidgets);
    expect(find.text('과거 분봉 준비 중 39 / 60개'), findsOneWidget);
    expect(find.text('연속 검증 거래일 3일 · 목표 39 / 100개'), findsOneWidget);
    expect(find.text('일일 조회 42 / 160회'), findsOneWidget);
    expect(find.text('최근 과거 분봉 오류 2026-12-04 · 시세 조회 실패'), findsOneWidget);
    final coverage = find.text('과거 분봉 검증 내역 (3일 완료)');
    final coverageTile =
        find.ancestor(of: coverage, matching: find.byType(ListTile)).first;
    await tester.ensureVisible(coverageTile);
    await tester.pumpAndSettle();
    await tester.tap(coverageTile);
    await tester.pumpAndSettle();
    expect(find.textContaining('연속매매 240 / 380개 · 종가 단일가 10분 제외'),
        findsOneWidget);
    expect(find.textContaining('페이지 2 · 30분봉 0개 · 커서 11:18'), findsOneWidget);
    expect(find.textContaining('누락 09:00–11:18, 12:36'), findsOneWidget);
    expect(find.text('당일 분봉 118 / 120개'), findsOneWidget);
    final history = find.text('이전 C V2 분석 기록');
    await tester.ensureVisible(history);
    await tester.pumpAndSettle();
    await tester.tap(find.ancestor(of: history, matching: find.byType(ListTile)).first);
    await tester.pumpAndSettle();
    expect(find.text('005930 · partial'), findsOneWidget);
    expect(find.textContaining('C V2 77'), findsOneWidget);
    expect(client.writes, isEmpty);
  });

  testWidgets('GPT shadow settings validate, save, refresh and roll back',
      (tester) async {
    tester.view.physicalSize = const Size(800, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient()..persistGptEdits = true;
    await tester.pumpWidget(MaterialApp(
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pumpAndSettle();
    final short = find.byKey(const ValueKey('gpt-horizon-short'));
    final long = find.byKey(const ValueKey('gpt-horizon-long'));
    final save = find.byKey(const ValueKey('automation-profile-save'));
    final toggle = find.byKey(const ValueKey('gpt-v2-shadow'));
    await tester.ensureVisible(short);
    await tester.enterText(short, '61');
    await tester.ensureVisible(save);
    await tester.tap(save);
    await tester.pumpAndSettle();
    expect(client.writes, isEmpty);
    await tester.ensureVisible(short);
    await tester.enterText(short, '20');
    await tester.enterText(long, '50');
    await tester.tap(toggle);
    await tester.ensureVisible(save);
    await tester.tap(save);
    await tester.pumpAndSettle();
    expect(client.writes.single['gpt_analysis'], {
      'gpt_v2_shadow_enabled': false,
      'gpt_short_horizon_minutes': 20,
      'gpt_long_horizon_minutes': 50,
      'gpt_event_lookahead_days': 7,
    });
    expect(tester.widget<TextField>(short).controller!.text, '20');
    expect(tester.widget<SwitchListTile>(toggle).value, isFalse);
    client.failGptSave = true;
    await tester.ensureVisible(short);
    await tester.enterText(short, '21');
    await tester.ensureVisible(save);
    await tester.tap(save);
    await tester.pumpAndSettle();
    expect(client.writes, hasLength(2));
    expect(tester.widget<TextField>(short).controller!.text, '20');
  });

  testWidgets('fixed budget profile loads with mode-aware controls',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    await tester.pumpWidget(MaterialApp(
      supportedLocales: const [Locale('ko', 'KR'), Locale('en', 'US')],
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('automation-profile-1')), findsOneWidget);
    expect(
        find.byKey(const ValueKey('automation-profile-save')), findsOneWidget);
    expect(find.text('Start Live Auto'), findsNothing);

    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pump();
    final target = tester.widget<TextField>(
      find.byKey(const ValueKey('automation-profile-target-pct')),
    );
    final fixed = tester.widget<TextField>(
      find.byKey(const ValueKey('automation-profile-fixed-budget')),
    );
    expect(target.enabled, isFalse);
    expect(fixed.enabled, isTrue);
    expect(find.byKey(const ValueKey('automation-profile-target-pct-helper')),
        findsOneWidget);
    expect(find.byKey(const ValueKey('automation-profile-fixed-budget-helper')),
        findsNothing);

    await tester.tap(find
        .byKey(const ValueKey('automation-profile-sizing-mode-fixed_budget')));
    await tester.pumpAndSettle();
    await tester.tap(
      find.byKey(const ValueKey('automation-profile-sizing-equity-pct')),
      warnIfMissed: false,
    );
    await tester.pump();
    expect(
        tester
            .widget<TextField>(
                find.byKey(const ValueKey('automation-profile-target-pct')))
            .enabled,
        isTrue);
    expect(
        tester
            .widget<TextField>(
                find.byKey(const ValueKey('automation-profile-fixed-budget')))
            .enabled,
        isFalse);
    expect(find.byKey(const ValueKey('automation-profile-fixed-budget-helper')),
        findsOneWidget);
    expect(find.byKey(const ValueKey('automation-profile-target-pct-helper')),
        findsNothing);

    await tester
        .tap(find.byKey(const ValueKey('automation-profile-max-positions')));
    await tester.enterText(
        find.byKey(const ValueKey('automation-profile-max-positions')), '2');
    await tester.pump();
    expect(
        find.byKey(const ValueKey('automation-profile-multi-position-warning')),
        findsOneWidget);
  });

  testWidgets('date fields open a calendar and keep API date serialization',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    await tester.pumpWidget(MaterialApp(
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      supportedLocales: const [Locale('ko', 'KR'), Locale('en', 'US')],
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pump();

    final startField = tester.widget<TextField>(
      find.byKey(const ValueKey('automation-profile-start-date')),
    );
    expect(startField.readOnly, isTrue);
    expect(find.byIcon(Icons.calendar_month_outlined), findsNWidgets(2));

    await tester.tap(
      find.byKey(const ValueKey('automation-profile-start-date')),
    );
    await tester.pumpAndSettle();
    expect(find.byType(CalendarDatePicker), findsOneWidget);
    expect(find.text('시작일 선택'), findsOneWidget);

    await tester.tap(find.text('취소'));
    await tester.pumpAndSettle();
    final saveButton = find.byKey(const ValueKey('automation-profile-save'));
    await tester.ensureVisible(saveButton);
    await tester.pumpAndSettle();
    await tester.tap(saveButton);
    await tester.pumpAndSettle();

    expect(client.writes, isNotEmpty);
    final operation = client.writes.last['operation'] as Map;
    expect(operation['start_date'], '2026-08-17');
    expect(operation['end_date'], '2026-09-18');
  });

  testWidgets(
      'save payload preserves selected sizing mode and unrelated capital settings',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    await tester.pumpWidget(MaterialApp(
        home: AutomationProfileScreen(apiClient: ApiClient(client: client))));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pump();
    await tester.enterText(
        find.byKey(const ValueKey('automation-profile-fixed-budget')),
        '600000');
    final saveButton = find.byKey(const ValueKey('automation-profile-save'));
    await tester.ensureVisible(saveButton);
    await tester.pumpAndSettle();
    await tester.tap(saveButton);
    await tester.pumpAndSettle();
    expect(client.writes, isNotEmpty);
    final operation = client.writes.last['operation'] as Map;
    expect(operation['start_date'], '2026-08-17');
    expect(operation['end_date'], '2026-09-18');
    final fixedCapital = client.writes.last['capital'] as Map;
    expect(fixedCapital['sizing_mode'], 'fixed_budget');
    expect(fixedCapital['fixed_budget'], 600000);
    expect(fixedCapital['max_position_pct'], 12);
    expect(fixedCapital['max_total_exposure_pct'], 30);

    await tester.drag(find.byType(ListView), const Offset(0, 600));
    await tester.pump();
    await tester.tap(find
        .byKey(const ValueKey('automation-profile-sizing-mode-fixed_budget')));
    await tester.pumpAndSettle();
    await tester.tap(
      find.byKey(const ValueKey('automation-profile-sizing-equity-pct')),
      warnIfMissed: false,
    );
    await tester.pump();
    await tester.enterText(
        find.byKey(const ValueKey('automation-profile-target-pct')), '12');
    await tester.ensureVisible(saveButton);
    await tester.pumpAndSettle();
    await tester.tap(saveButton);
    await tester.pumpAndSettle();
    expect(client.writes, isNotEmpty);
    final equityCapital = client.writes.last['capital'] as Map;
    expect(equityCapital['sizing_mode'], 'equity_pct');
    expect(equityCapital['target_position_pct'], 12);
    expect(equityCapital['fixed_budget'], 600000);
  });

  testWidgets('profile fields use external labels and comfortable controls',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    await tester.pumpWidget(MaterialApp(
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      supportedLocales: const [Locale('ko', 'KR'), Locale('en', 'US')],
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pump();

    for (final key in [
      'automation-profile-name',
      'automation-profile-start-date',
      'automation-profile-end-date',
      'automation-profile-target-pct',
      'automation-profile-max-order',
      'automation-profile-fixed-budget',
      'automation-profile-take-profit',
    ]) {
      final field = tester.widget<TextField>(find.byKey(ValueKey(key)));
      expect(field.decoration?.labelText, isNull, reason: key);
      expect(tester.getSize(find.byKey(ValueKey(key))).height,
          greaterThanOrEqualTo(48),
          reason: key);
    }
    expect(find.text('프로필 이름'), findsOneWidget);
    expect(find.text('시작일'), findsOneWidget);
    expect(find.text('종료일'), findsOneWidget);
    expect(find.text('관심종목 수'), findsOneWidget);
    expect(find.text('최대 보유 종목'), findsOneWidget);
    expect(find.text('목표 포지션 비율'), findsOneWidget);
    expect(find.byType(InputChip), findsOneWidget);
    expect(find.byIcon(Icons.calendar_month_outlined), findsNWidgets(2));
  });

  testWidgets('profile controls stack at phone width with larger text',
      (tester) async {
    tester.view.physicalSize = const Size(430, 2200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    await tester.pumpWidget(MaterialApp(
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      supportedLocales: const [Locale('ko', 'KR'), Locale('en', 'US')],
      builder: (context, child) => MediaQuery(
        data:
            MediaQuery.of(context).copyWith(textScaler: const TextScaler.linear(1.3)),
        child: child!,
      ),
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pumpAndSettle();

    final start = find.byKey(const ValueKey('automation-profile-start-date'));
    final end = find.byKey(const ValueKey('automation-profile-end-date'));
    expect(tester.getTopLeft(start).dy, lessThan(tester.getTopLeft(end).dy));
    expect(tester.takeException(), isNull);
  });

  testWidgets('profile page exposes Korean capital labels and aligned controls',
      (tester) async {
    tester.view.physicalSize = const Size(800, 1600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final client = _ProfileClient();
    await tester.pumpWidget(MaterialApp(
      home: AutomationProfileScreen(apiClient: ApiClient(client: client)),
    ));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('automation-profile-scroll-view')),
        findsOneWidget);
    expect(find.byType(Scrollbar), findsOneWidget);
    expect(find.byKey(const ValueKey('automation-profile-chevron-1')),
        findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('automation-profile-1')));
    await tester.pumpAndSettle();

    expect(find.text('백엔드 자본 상태'), findsOneWidget);
    expect(find.text('초기 운용 예산 (KRW)'), findsOneWidget);
    expect(find.text('누적 실현 손익 (KRW)'), findsOneWidget);
    expect(find.text('현재 전략 예산 (KRW)'), findsOneWidget);
    expect(find.text('증권사 주문가능금액 (KRW)'), findsOneWidget);
    expect(find.text('다음 진입 가능 예산 (KRW)'), findsOneWidget);
    expect(find.text('₩500,000'), findsOneWidget);
    expect(find.text('-₩12,000'), findsOneWidget);

    final chevron = find.byKey(const ValueKey('automation-profile-chevron-1'));
    final play = find.byKey(const ValueKey('automation-profile-activate-1'));
    final pause = find.byKey(const ValueKey('automation-profile-pause-1'));
    expect(tester.getSize(chevron), tester.getSize(play));
    expect(tester.getSize(chevron), tester.getSize(pause));
  });
}
