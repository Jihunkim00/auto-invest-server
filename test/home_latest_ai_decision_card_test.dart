import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:auto_invest_dashboard/core/utils/kr_stock_catalog.dart';
import 'package:auto_invest_dashboard/features/dashboard/dashboard_controller.dart';
import 'package:auto_invest_dashboard/features/dashboard/widgets/home_latest_ai_decision_card.dart';
import 'package:auto_invest_dashboard/models/market_watchlist.dart';
import 'package:auto_invest_dashboard/models/scheduler_status.dart';
import 'package:auto_invest_dashboard/models/watchlist_run_result.dart';
import 'package:auto_invest_dashboard/models/automation_today_decisions.dart';

void main() {
  for (final orderStatus in [
    'NOT SUBMITTED',
    'BROKER SUBMITTED',
    'FILLED',
    'BLOCKED'
  ]) {
    testWidgets('AI approval is separate from $orderStatus', (tester) async {
      final notSubmitted =
          orderStatus == 'NOT SUBMITTED' || orderStatus == 'BLOCKED';
      final controller = DashboardController(ApiClient(), autoload: false)
        ..todayAiDecisionsLoaded = true
        ..todayAiDecisions = AutomationTodayDecisions.fromJson({
          'trade_date_kst': '2026-10-28',
          'profile_id': 1,
          'slots': [
            {
              'scheduler_slot': '11:20',
              'status': orderStatus == 'BLOCKED' ? 'blocked' : 'result',
              'symbol': '036460',
              'action': 'buy',
              'signal_status': 'LIVE_READY',
              'approved_by_risk': true,
              'ai_decision': 'BUY APPROVED',
              'final_buy_score': 67.07,
              if (!notSubmitted) 'order_status': orderStatus,
              if (orderStatus == 'BROKER SUBMITTED') 'fill_status': 'PENDING',
              if (notSubmitted)
                'order_block_reason': 'scheduler_task_expired_before_buy',
            },
          ],
        });
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: HomeLatestAiDecisionCard(controller: controller),
          ),
        ),
      ));
      expect(find.text('AI 분석: 통과'), findsOneWidget);
      expect(find.textContaining('주문: ${notSubmitted ? '확인 불가' : '제출'}'),
          findsOneWidget);
      expect(
          find.text(
              '실제 매수: ${orderStatus == 'BLOCKED' ? '차단' : orderStatus == 'FILLED' ? '체결 확인' : orderStatus == 'BROKER SUBMITTED' ? '매수 제출' : '미확인'}'),
          findsOneWidget);
      if (orderStatus == 'BROKER SUBMITTED') {
        expect(find.textContaining('체결: 미확인'), findsOneWidget);
      }
      if (notSubmitted) {
        expect(find.textContaining('scheduler_task_expired_before_buy'),
            findsOneWidget);
        expect(find.textContaining('체결 확인'), findsNothing);
      }
      controller.dispose();
    });
  }

  testWidgets(
      'position recovery slots display retry and blocked without missing analysis',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..todayAiDecisionsLoaded = true
      ..todayAiDecisions = AutomationTodayDecisions.fromJson({
        'trade_date_kst': '2026-10-02',
        'profile_id': 1,
        'slots': [
          {
            'scheduler_slot': '09:50',
            'status': 'retry_pending',
            'reason': 'position_state_refresh_pending'
          },
          {
            'scheduler_slot': '13:30',
            'status': 'blocked',
            'reason': 'position_state_unavailable_after_entry_slot_grace'
          },
        ],
      });
    await tester.pumpWidget(MaterialApp(
        home: Scaffold(
      body: HomeLatestAiDecisionCard(controller: controller),
    )));
    expect(find.textContaining('09:50 · RETRY_PENDING'), findsOneWidget);
    expect(find.textContaining('13:30 · BLOCKED'), findsOneWidget);
    expect(find.text('포지션 확인 중'), findsOneWidget);
    expect(find.text('매수 진입 차단'), findsOneWidget);
    expect(find.text('분석 결과 없음'), findsNothing);
    controller.dispose();
  });

  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() async {
    await KrStockCatalog.shared.load();
  });

  testWidgets('Home detail resolves a known KR symbol from the catalog',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..runResult = WatchlistRunResult.fromJson({
        'final_ranked_candidates': [
          {'symbol': '005930', 'final_entry_score': 72},
        ],
      });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: HomeLatestAiDecisionCard(controller: controller),
        ),
      ),
    );
    await tester.tap(
      find.byKey(const ValueKey('home-latest-ai-decision-card-surface')),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    expect(find.text('삼성전자 (005930)'), findsWidgets);
    controller.dispose();
  });

  testWidgets('Home latest AI card stays compact and opens GPT detail',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..krWatchlist = MarketWatchlist.fromJson({
        'market': 'KR',
        'symbols': [
          {'symbol': '267250', 'name': 'HD현대일렉트릭'},
        ],
      })
      ..runResult = _runResult()
      ..schedulerStatus = _schedulerStatus();

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: HomeLatestAiDecisionCard(controller: controller),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    final card =
        find.byKey(const ValueKey('home-latest-ai-decision-card-surface'));
    expect(card, findsOneWidget);
    expect(tester.getSize(card).height, lessThan(180));

    await tester.tap(card);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    expect(find.byKey(const ValueKey('home-ai-decision-detail-dialog')),
        findsOneWidget);
    expect(find.text('HD현대일렉트릭 (267250)'), findsWidgets);
    expect(find.textContaining('GPT 79'), findsWidgets);
    expect(find.textContaining('Quant 61.8'), findsWidgets);
    expect(find.textContaining('Final 62'), findsWidgets);
    expect(find.byKey(const ValueKey('home-ai-slot-09:30')), findsOneWidget);
    expect(find.textContaining('프로필 최소 매수 점수 미달'), findsWidgets);

    await tester.tap(find.byKey(const ValueKey('home-ai-detail-close')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('home-ai-decision-detail-dialog')),
        findsNothing);
    controller.dispose();
  });

  testWidgets('Home detail uses the requested fallback for an unknown stock',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..runResult = WatchlistRunResult.fromJson({
        'final_ranked_candidates': [
          {'symbol': '123456', 'final_entry_score': 62},
        ],
      });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(body: HomeLatestAiDecisionCard(controller: controller)),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('종목명 미확인 (123456)'), findsOneWidget);
    controller.dispose();
  });

  testWidgets('Home detail keeps US tickers unchanged', (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..selectedProvider = SelectedProvider.alpaca
      ..runResult = WatchlistRunResult.fromJson({
        'final_ranked_candidates': [
          {'symbol': 'AAPL', 'name': 'Apple', 'final_entry_score': 72},
        ],
      });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: HomeLatestAiDecisionCard(controller: controller),
        ),
      ),
    );
    await tester.tap(
      find.byKey(const ValueKey('home-latest-ai-decision-card-surface')),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 350));

    expect(find.textContaining('AAPL'), findsWidgets);
    expect(find.textContaining('삼성전자'), findsNothing);
    controller.dispose();
  });
  testWidgets('today card shows exact three slots, missing result, and KST',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..todayAiDecisions = AutomationTodayDecisions.fromJson({
        'trade_date_kst': '2026-09-16',
        'timezone': 'Asia/Seoul',
        'profile_id': 8,
        'profile_name': 'test01-01',
        'owner_user_id': 2,
        'slots': [
          {
            'scheduler_slot': '09:10',
            'status': 'no_result',
          },
          {
            'scheduler_slot': '11:30',
            'status': 'result',
            'signal_status': 'hold',
            'symbol': '005930',
            'symbol_name': '삼성전자',
            'final_buy_score': 66,
            'final_sell_score': 12,
            'confidence': 0.8,
            'reason': '오늘 판단',
            'created_at_kst': '2026-09-16T11:30:12+09:00',
          },
          {
            'scheduler_slot': '13:30',
            'status': 'analysis_pending',
          },
        ],
      })
      ..todayAiDecisionsLoaded = true;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: HomeLatestAiDecisionCard(
            controller: controller,
            userScoped: true,
          ),
        ),
      ),
    );

    expect(
      find.byKey(const ValueKey('home-ai-slot-card-09:10')),
      findsOneWidget,
    );
    expect(
      find.byKey(const ValueKey('home-ai-slot-card-11:30')),
      findsOneWidget,
    );
    expect(
      find.byKey(const ValueKey('home-ai-slot-card-13:30')),
      findsOneWidget,
    );
    expect(find.text('분석 결과 없음'), findsOneWidget);
    expect(find.textContaining('13:30 · 분석 전'), findsOneWidget);
    expect(find.textContaining('삼성전자 (005930)'), findsOneWidget);
    expect(find.textContaining('11:30 KST'), findsOneWidget);
    expect(find.textContaining('Final Buy 66'), findsOneWidget);
    expect(find.textContaining('오늘 판단'), findsOneWidget);
    controller.dispose();
  });

  testWidgets('today card renders rejected A_TOP5 score-gate diagnostics',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..todayAiDecisions = AutomationTodayDecisions.fromJson({
        'trade_date_kst': '2026-09-16',
        'timezone': 'Asia/Seoul',
        'profile_id': 8,
        'slots': [
          {
            'scheduler_slot': '09:30',
            'status': 'analysis_complete',
            'action': 'hold',
            'reason': 'no_completed_gpt_final_candidate',
            'score_gate_candidates': [
              {
                'symbol': '005930',
                'name': 'Samsung Electronics',
                'gpt_buy_score': 53,
                'gpt_buy_score_threshold': 60,
                'quant_c_score': 76.16,
                'quant_c_threshold': 65,
                'final_buy_score': 70.37,
                'block_reason': 'gpt_buy_score_below_threshold',
              },
            ],
          },
        ],
      })
      ..todayAiDecisionsLoaded = true
      ..schedulerStatus = _schedulerStatus();

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: HomeLatestAiDecisionCard(
            controller: controller,
            userScoped: true,
          ),
        ),
      ),
    );

    final auditTile = find.byKey(
      const ValueKey('home-ai-score-gates-09:30'),
    );
    expect(auditTile, findsOneWidget);
    await tester.tap(auditTile);
    await tester.pumpAndSettle();
    expect(find.textContaining('GPT 53'), findsOneWidget);
    expect(find.text('GPT buy score below 60'), findsOneWidget);
    controller.dispose();
  });

  for (final userScoped in [false, true]) {
    final account = userScoped ? 'regular-user' : 'admin';
    testWidgets('$account Home slot tiles paint ink and expand on the glass cards',
        (tester) async {
      final controller = DashboardController(ApiClient(), autoload: false)
        ..todayAiDecisionsLoaded = true
        ..todayAiDecisions = AutomationTodayDecisions.fromJson({
          'trade_date_kst': '2026-12-07',
          'profile_id': userScoped ? 8 : 5,
          'owner_user_id': userScoped ? 2 : 1,
          'slots': [
            for (final time in ['11:10', '12:20'])
              {
                'scheduler_slot': time,
                'status': 'result',
                'symbol': '012750',
                'final_buy_score': 69.05,
                'final_ranked_top5': [
                  {
                    'symbol': '012750',
                    'name': 'S1',
                    'gpt_buy_score': 60,
                    'quant_score': 72.07,
                    'final_entry_score': 69.05,
                  },
                ],
              },
          ],
          'c_v3_shadow': [
            {
              'symbol': '012750',
              'c_score_version': 'c-sl-reversal-v3',
              'gpt_v2_status': 'unavailable',
              'primary_failure_reason': 'insufficient_historical_macd_warmup',
              'historical_session_count': 0,
              'historical_30m_count': 0,
              'historical_30m_required': 60,
              'historical_30m_target': 100,
              'historical_readiness': {
                'daily_request_budget': {'used': 42, 'limit': 160},
              },
            },
          ],
        });
      addTearDown(controller.dispose);

      await tester.pumpWidget(MaterialApp(
        theme: ThemeData.dark().copyWith(splashFactory: InkSplash.splashFactory),
        home: Scaffold(
          body: SingleChildScrollView(
            child: HomeLatestAiDecisionCard(
              controller: controller,
              userScoped: userScoped,
            ),
          ),
        ),
      ));
      expect(tester.takeException(), isNull);

      for (final time in ['11:10', '12:20']) {
        final expansion = find.byKey(ValueKey('home-ai-final-top5-$time'));
        final tile =
            find.descendant(of: expansion, matching: find.byType(ListTile));
        await tester.ensureVisible(tile);
        final inkSurface =
            tester.element(tile).findAncestorWidgetOfExactType<Material>()!;
        expect(inkSurface.type, MaterialType.transparency);
        final gesture = await tester.startGesture(tester.getCenter(tile));
        await tester.pump();
        await tester.pump(const Duration(milliseconds: 150));
        expect(tester.renderObject(find.byWidget(inkSurface)), paints..circle());
        await gesture.up();
        await tester.pumpAndSettle();
        expect(
          find.descendant(
              of: expansion, matching: find.textContaining('GPT 60')),
          findsOneWidget,
        );
        await tester.tap(tile);
        await tester.pumpAndSettle();
      }

      await tester.tap(find.byKey(const ValueKey('home-c-v3-shadow')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('012750 · C V3 섀도 전용'));
      await tester.pumpAndSettle();
      expect(find.text('과거 분봉 준비 중 0 / 60개'), findsOneWidget);
      expect(find.text('일일 조회 42 / 160회'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('analysis_complete quant hold is not shown as no result',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..todayAiDecisions = AutomationTodayDecisions.fromJson({
        'trade_date_kst': '2026-09-16',
        'timezone': 'Asia/Seoul',
        'profile_id': 8,
        'slots': [
          {
            'scheduler_slot': '09:30',
            'status': 'analysis_complete',
            'action': 'hold',
            'reason': 'no_completed_gpt_final_candidate',
            'snapshot_selected_count': 50,
            'runtime_quant_candidate_count': 0,
            'gpt_target_symbols': [],
            'gpt_completed_symbols': [],
            'final_candidate_symbols': [],
          },
        ],
      })
      ..todayAiDecisionsLoaded = true
      ..schedulerStatus = _schedulerStatus();

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: HomeLatestAiDecisionCard(
            controller: controller,
            userScoped: true,
          ),
        ),
      ),
    );

    expect(find.textContaining('09:30'), findsOneWidget);
    expect(
        find.byKey(const ValueKey('home-ai-slot-card-09:30')), findsOneWidget);
    expect(find.textContaining('09:30 · HOLD'), findsOneWidget);
    expect(find.text('AI 판단: HOLD'), findsOneWidget);
    expect(find.text('정상 분석 완료'), findsOneWidget);
    expect(find.text('C 기준 정량 통과 후보 없음 · GPT 분석 미실행'), findsOneWidget);
    expect(find.text('분석 결과 없음'), findsNothing);
    controller.dispose();
  });
}

WatchlistRunResult _runResult() {
  return WatchlistRunResult.fromJson({
    'final_ranked_candidates': [
      {
        'symbol': '267250',
        'company_name': 'HD현대일렉트릭',
        'gpt_buy_score': 79,
        'quant_score': 61.8,
        'final_entry_score': 62,
        'reason': '추세와 거래량을 확인하지만 프로필 기준 미달',
        'block_reason': 'below_profile_buy_threshold',
      },
    ],
    'trigger_block_reason': 'below_profile_buy_threshold',
    'reason': 'below_profile_buy_threshold',
  });
}

SchedulerStatus _schedulerStatus() {
  return const SchedulerStatus(
    runtimeSchedulerEnabled: false,
    us: MarketSchedulerStatus(
      enabledForScheduler: false,
      timezone: 'America/New_York',
      slots: [],
    ),
    kr: MarketSchedulerStatus(
      enabledForScheduler: false,
      timezone: 'Asia/Seoul',
      slots: [],
    ),
    profileAnalysisTimes: ['09:30', '12:00', '13:30'],
    lastProfileRunAt: '2026-09-08T13:30:00+09:00',
  );
}
