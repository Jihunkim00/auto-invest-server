import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:auto_invest_dashboard/features/dashboard/dashboard_controller.dart';
import 'package:auto_invest_dashboard/features/dashboard/manual_order_screen.dart';
import 'package:auto_invest_dashboard/features/dashboard/widgets/order_ticket_section.dart';
import 'package:auto_invest_dashboard/features/dashboard/widgets/watchlist_section.dart';
import 'package:auto_invest_dashboard/models/candidate.dart';
import 'package:auto_invest_dashboard/models/kis_auto_simulator_result.dart';
import 'package:auto_invest_dashboard/models/kis_manual_order_result.dart';
import 'package:auto_invest_dashboard/models/kis_manual_order_safety_status.dart';
import 'package:auto_invest_dashboard/models/market_watchlist.dart';
import 'package:auto_invest_dashboard/models/order_validation_result.dart';
import 'package:auto_invest_dashboard/models/portfolio_summary.dart';
import 'package:auto_invest_dashboard/models/trading_run.dart';
import 'package:auto_invest_dashboard/models/watchlist_run_result.dart';

const _samsungName = '\uC0BC\uC131\uC804\uC790';

void main() {
  testWidgets('KR order ticket is dry-run only and validates preview',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    expect(find.text('REAL KIS LIVE'), findsOneWidget);
    expect(find.text('MANUAL ONLY'), findsOneWidget);
    expect(find.text('NO AUTO KIS ORDERS'), findsOneWidget);
    expect(find.text('Submit Live KIS Order'), findsOneWidget);
    expect(find.text('Use dry-run validation first'), findsOneWidget);
    expect(find.text('RUNTIME SAFETY STATUS'), findsOneWidget);
    expect(find.text('PRE-SUBMIT CHECKLIST'), findsOneWidget);
    expect(find.text('DRY_RUN'), findsOneWidget);
    expect(find.text('KILL_SWITCH'), findsOneWidget);
    expect(find.text('KIS_ENABLED'), findsOneWidget);
    expect(find.text('KIS_REAL_ORDER_ENABLED'), findsOneWidget);
    expect(find.text('MARKET_OPEN'), findsOneWidget);
    expect(find.text('ENTRY_ALLOWED_NOW'), findsOneWidget);
    expect(find.text('NO_NEW_ENTRY_AFTER'), findsOneWidget);
    expect(
      find.text('Live submit available after validation + confirmation'),
      findsOneWidget,
    );

    expect(find.textContaining('recent validation passed'), findsOneWidget);
    expect(
      find.textContaining('validation matches current symbol / qty / side'),
      findsOneWidget,
    );
    expect(find.textContaining('runtime dry_run is OFF'), findsOneWidget);
    expect(find.textContaining('KIS enabled'), findsOneWidget);
    expect(find.textContaining('KIS real order enabled'), findsOneWidget);

    await tester.tap(find.text('Validate Buy'));
    await tester.pumpAndSettle();

    expect(api.validationCalls, 1);
    expect(find.text('NO REAL ORDER SUBMITTED'), findsOneWidget);
    expect(find.text('DRY-RUN VALIDATED'), findsOneWidget);

    expect(find.textContaining('recent validation passed'), findsOneWidget);
    expect(
      find.textContaining('validation matches current symbol / qty / side'),
      findsOneWidget,
    );

    controller.dispose();
  });

  testWidgets('KIS BUY live submit opens final confirmation before submit',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Submit Live KIS Order'));
    await tester.tap(find.text('Submit Live KIS Order'));
    await tester.pumpAndSettle();

    expect(api.validationCalls, 1);
    expect(api.submitCalls, 0);
    expect(find.text('Confirm KIS Live BUY'), findsOneWidget);
    expect(find.text('LIVE ORDER'), findsOneWidget);
    expect(find.text('MANUAL ONLY'), findsWidgets);
    expect(find.text('BUY ORDER'), findsOneWidget);
    expect(find.text('005930 - Samsung Electronics'), findsOneWidget);
    expect(find.text('KRW 72,000'), findsWidgets);
    expect(find.text('OFF'), findsWidgets);
    expect(find.text('3'), findsWidgets);
    expect(
      find.text(
        'This is a live KIS BUY order. It may use real cash in your broker account.',
      ),
      findsOneWidget,
    );
    expect(_filledButtonEnabled(tester, 'Submit Live Order'), isFalse);

    controller.dispose();
  });

  testWidgets('KIS manual live confirmation submits exactly once',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus
      ..kisLiveConfirmation = true;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Submit Live KIS Order'));
    await tester.tap(find.text('Submit Live KIS Order'));
    await tester.pumpAndSettle();

    expect(find.text('Confirm KIS Live BUY'), findsOneWidget);
    expect(_filledButtonEnabled(tester, 'Submit Live Order'), isTrue);
    await tester.tap(find.text('Submit Live Order'));
    await tester.pumpAndSettle();

    expect(api.validationCalls, 1);
    expect(api.submitCalls, 1);

    controller.dispose();
  });

  testWidgets('KIS blocked validation dialog disables submit', (tester) async {
    final api = _FakeApiClient(
      validationResult: _orderValidation(
        validated: false,
        submitAllowed: false,
        blockReasons: const ['insufficient_cash'],
        gatingNotes: const ['insufficient_cash'],
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus
      ..kisLiveConfirmation = true;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Submit Live KIS Order'));
    await tester.tap(find.text('Submit Live KIS Order'));
    await tester.pumpAndSettle();

    expect(find.text('Confirm KIS Live BUY'), findsOneWidget);
    expect(find.text('BLOCKED'), findsOneWidget);
    expect(find.textContaining('insufficient_cash'), findsWidgets);
    expect(_filledButtonEnabled(tester, 'Submit Live Order'), isFalse);
    expect(api.submitCalls, 0);

    controller.dispose();
  });

  testWidgets('KIS stale validation dialog shows re-validate state',
      (tester) async {
    final api = _FakeApiClient(
      validationResult: _orderValidation(
        validationExpiresAt: DateTime.now()
            .toUtc()
            .subtract(const Duration(minutes: 1))
            .toIso8601String(),
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus
      ..kisLiveConfirmation = true;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Submit Live KIS Order'));
    await tester.tap(find.text('Submit Live KIS Order'));
    await tester.pumpAndSettle();

    expect(find.text('Validation expired, validate again'), findsWidgets);
    expect(find.text('Re-validate'), findsOneWidget);
    expect(_filledButtonEnabled(tester, 'Submit Live Order'), isFalse);
    expect(api.submitCalls, 0);

    controller.dispose();
  });

  testWidgets('KIS SELL confirmation uses sell-specific warning',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus
      ..kisLiveConfirmation = true;
    controller.setOrderTicketSide('sell');

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Submit Manual Sell'));
    await tester.tap(find.text('Submit Manual Sell'));
    await tester.pumpAndSettle();

    expect(find.text('Confirm KIS Live SELL'), findsOneWidget);
    expect(find.text('SELL ORDER'), findsOneWidget);
    expect(
      find.text(
        'This is a live KIS SELL order. It may close or reduce a real broker position.',
      ),
      findsOneWidget,
    );
    expect(api.submitCalls, 0);

    controller.dispose();
  });

  testWidgets('KIS manual qty can be cleared without restoring default',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    final qtyField = _qtyField();
    expect(_fieldText(tester, qtyField), '1');

    await tester.enterText(qtyField, '');
    await tester.pumpAndSettle();

    expect(_fieldText(tester, qtyField), '');
    expect(controller.orderTicketQtyInput, '');
    expect(controller.orderTicketQty, 1);
    expect(find.text('Enter quantity 1 or higher.'), findsOneWidget);
    expect(_filledButtonEnabled(tester, 'Validate Buy'), isFalse);
    expect(_filledButtonEnabled(tester, 'Submit Live KIS Order'), isFalse);

    controller.setOrderTicketSide('sell');
    await tester.pumpAndSettle();

    expect(_filledButtonEnabled(tester, 'Validate Sell'), isFalse);

    controller.dispose();
  });

  testWidgets('KIS manual qty zero disables validation and live submit',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    final qtyField = _qtyField();
    await tester.enterText(qtyField, '0');
    await tester.pumpAndSettle();

    expect(_fieldText(tester, qtyField), '0');
    expect(controller.parsedOrderTicketQty, isNull);
    expect(find.text('Enter quantity 1 or higher.'), findsOneWidget);
    expect(_filledButtonEnabled(tester, 'Validate Buy'), isFalse);
    expect(_filledButtonEnabled(tester, 'Submit Live KIS Order'), isFalse);

    controller.dispose();
  });

  testWidgets('KIS manual qty accepts normal replacement and validates qty 2',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    final qtyField = _qtyField();
    await tester.enterText(qtyField, '');
    await tester.pumpAndSettle();
    await tester.enterText(qtyField, '2');
    await tester.pumpAndSettle();

    expect(_fieldText(tester, qtyField), '2');
    expect(controller.parsedOrderTicketQty, 2);
    expect(controller.orderTicketQty, 2);
    expect(_filledButtonEnabled(tester, 'Validate Buy'), isTrue);

    await tester.tap(find.text('Validate Buy'));
    await tester.pumpAndSettle();

    expect(api.validationCalls, 1);
    expect(api.lastValidationQty, 2);

    controller.dispose();
  });

  testWidgets('KIS manual qty accepts 10 and keeps Ctrl+A replacement working',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    final qtyField = _qtyField();
    await tester.enterText(qtyField, '10');
    await tester.pumpAndSettle();

    expect(_fieldText(tester, qtyField), '10');
    expect(controller.parsedOrderTicketQty, 10);

    await tester.tap(qtyField);
    await tester.pump();
    await tester.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
    await tester.sendKeyEvent(LogicalKeyboardKey.keyA);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
    await tester.enterText(qtyField, '2');
    await tester.pumpAndSettle();

    expect(_fieldText(tester, qtyField), '2');
    expect(controller.parsedOrderTicketQty, 2);

    controller.dispose();
  });

  testWidgets('KIS manual order card shows runtime safety blocks',
      (tester) async {
    final api = _FakeApiClient(
      safetyStatus: const KisManualOrderSafetyStatus(
        runtimeDryRun: true,
        killSwitch: true,
        kisEnabled: true,
        kisRealOrderEnabled: false,
        marketOpen: true,
        entryAllowedNow: true,
        noNewEntryAfter: '15:00',
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    expect(find.text('DRY_RUN'), findsOneWidget);
    expect(find.text('KILL_SWITCH'), findsOneWidget);
    expect(find.text('KIS_REAL_ORDER_ENABLED'), findsOneWidget);
    expect(find.text('Live submit blocked: dry-run is ON'), findsOneWidget);
    expect(
      find.text('Live submit available after validation + confirmation'),
      findsNothing,
    );

    controller.dispose();
  });

  testWidgets('KIS manual order card shows first non-dry-run block',
      (tester) async {
    final api = _FakeApiClient(
      safetyStatus: const KisManualOrderSafetyStatus(
        runtimeDryRun: false,
        killSwitch: true,
        kisEnabled: true,
        kisRealOrderEnabled: false,
        marketOpen: true,
        entryAllowedNow: true,
        noNewEntryAfter: '15:00',
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..kisSafetyStatus = api.safetyStatus;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    expect(
      find.text('Live submit blocked: kill switch is ON'),
      findsOneWidget,
    );
    expect(
      find.text('Live submit available after validation + confirmation'),
      findsNothing,
    );

    controller.dispose();
  });

  testWidgets('watchlist stays focused on scan and refresh actions',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    expect(find.text('Watchlist Symbols'), findsOneWidget);
    expect(find.text('Run Watchlist Analysis'), findsOneWidget);
    expect(find.text('Refresh Watchlist'), findsOneWidget);
    expect(find.text('Run Single Symbol'), findsNothing);
    expect(find.text('Watchlist Analyze & Buy'), findsNothing);
    expect(find.text('KIS Scheduler Guarded Buy'), findsNothing);
    expect(find.text('KIS Scheduler Guarded Sell'), findsNothing);
    expect(find.text('Validate'), findsNothing);
    expect(find.text('Submit'), findsNothing);
    expect(find.text('Live Submit'), findsNothing);
    expect(find.text('Scheduler Enable'), findsNothing);

    controller.setProvider(SelectedProvider.kis);
    await tester.pumpAndSettle();

    expect(find.text('KR watchlist / KIS'), findsOneWidget);
    expect(find.text('Watchlist Symbols'), findsOneWidget);
    expect(find.text('PREVIEW ONLY'), findsOneWidget);
    expect(find.text('NO DIRECT ORDER SUBMIT'), findsOneWidget);
    expect(find.text('CANDIDATE DETAIL'), findsOneWidget);
    expect(find.text('Run Watchlist Analysis'), findsOneWidget);
    expect(find.text('Refresh Watchlist'), findsOneWidget);
    expect(find.text('Run KIS Preview'), findsNothing);
    expect(find.text('Run Single Symbol'), findsNothing);
    expect(find.text('Analyze Watchlist & Buy'), findsNothing);
    expect(find.text('KIS Scheduler Guarded Buy'), findsNothing);
    expect(find.text('KIS Scheduler Guarded Sell'), findsNothing);

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(api.previewCalls, 1);
    expect(api.lastProvider, 'kis');
    expect(api.lastGateLevel, 2);
    expect(api.lastKisGateLevel, 2);
    expect(controller.runResult.result, 'preview_only');
    expect(controller.runResult.finalRankedCandidates.single.indicatorStatus,
        'price_only');
    expect(
        find.textContaining('submit real', findRichText: true), findsNothing);
    expect(api.validationCalls, 0);

    controller.dispose();
  });

  testWidgets('KR scan displays a readable top candidate summary',
      (tester) async {
    final api = _FakeApiClient(scoredPreview: true);
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    controller.setProvider(SelectedProvider.kis);
    await tester.pumpAndSettle();

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('PREVIEW ONLY'), findsWidgets);
    expect(find.text('NO DIRECT ORDER SUBMIT'), findsWidgets);
    expect(api.previewCalls, 1);

    final candidate = controller.runResult.finalRankedCandidates.single;
    expect(controller.runResult.result, 'preview_only');
    expect(controller.runResult.bestScore, 64);
    expect(candidate.indicatorStatus, 'ok');
    expect(candidate.quantBuyScore, 62);
    expect(candidate.quantSellScore, 18);
    expect(candidate.aiBuyScore, 70);
    expect(candidate.finalBuyScore, 64);
    expect(candidate.confidence, 0.72);
    expect(candidate.gptAnalysisStatus, 'completed');
    expect(find.text('Prepare Buy Ticket'), findsOneWidget);
    expect(find.text('Not ready'), findsWidgets);
    expect(find.text('0.72'), findsWidgets);
    expect(find.text('GPT / AI Analysis'), findsOneWidget);
    expect(find.text('COMPLETED'), findsOneWidget);
    expect(find.text('AI BUY SCORE'), findsOneWidget);
    expect(find.textContaining('KR \uC815\uB7C9 \uCC38\uACE0\uC6A9'),
        findsWidgets);
    expect(find.text('KIS GPT Advisory Context'), findsNothing);
    expect(find.text('AI_BUY_SCORE'), findsNothing);
    expect(find.textContaining('GPT approved'), findsNothing);
    expect(
        candidate.indicatorPayload.keys,
        containsAll(<String>[
          'ema20',
          'ema50',
          'rsi',
          'vwap',
          'atr',
          'volume_ratio',
          'momentum',
          'recent_return',
        ]));

    controller.dispose();
  });

  testWidgets('KR scan shows GPT not-run status for non-top candidates',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        symbol: '005930',
        name: 'Samsung Electronics',
        blockReason: 'kr_trading_disabled',
        entryScore: 58,
        quantBuyScore: 58,
        quantSellScore: 18,
        aiBuyScore: null,
        aiSellScore: null,
        gptUsed: false,
        gptAnalysisStatus: 'not_run',
        gptAnalysisReason:
            'Only top KIS watchlist candidates receive GPT analysis.',
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    final candidate = controller.runResult.finalRankedCandidates.single;
    expect(candidate.gptUsed, isFalse);
    expect(candidate.gptAnalysisStatus, 'not_run');
    expect(candidate.aiBuyScore, isNull);
    expect(find.text('GPT not run for this candidate'), findsOneWidget);
    expect(find.text('GPT / AI Analysis'), findsNothing);

    controller.dispose();
  });

  testWidgets('KR scan shows GPT failure status without losing quant preview',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        symbol: '005930',
        name: 'Samsung Electronics',
        blockReason: 'kr_trading_disabled',
        entryScore: 58,
        quantBuyScore: 58,
        quantSellScore: 18,
        aiBuyScore: null,
        aiSellScore: null,
        gptUsed: false,
        gptAnalysisStatus: 'failed',
        gptAnalysisReason: 'RuntimeError: gpt timeout',
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    final candidate = controller.runResult.finalRankedCandidates.single;
    expect(candidate.gptUsed, isFalse);
    expect(candidate.gptAnalysisStatus, 'failed');
    expect(candidate.finalBuyScore, 58);
    expect(find.text('GPT / AI Analysis'), findsOneWidget);
    expect(find.text('FAILED'), findsWidgets);
    expect(find.text('GPT analysis unavailable'), findsOneWidget);
    expect(find.text('RuntimeError: gpt timeout'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('KR scan renders KIS watchlist GPT operator summary',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        symbol: '005930',
        name: 'Samsung Electronics',
        blockReason: 'kr_trading_disabled',
        entryScore: 64,
        quantBuyScore: 62,
        quantSellScore: 18,
        aiBuyScore: 70,
        aiSellScore: 20,
        gptUsed: true,
        gptAnalysisStatus: 'completed',
        gptReason: 'KR preview advisory reason',
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('KIS Watchlist GPT Summary'), findsOneWidget);
    expect(find.text('GPT TOP 5'), findsOneWidget);
    expect(find.text('NO ORDER SUBMIT'), findsWidgets);
    expect(find.text('OPERATOR REVIEW'), findsWidgets);
    expect(find.text('COMPLETED GPT'), findsOneWidget);
    expect(find.text('NOT RUN'), findsOneWidget);
    expect(find.text('FAILED'), findsWidgets);
    expect(find.text('BEST CANDIDATE'), findsOneWidget);
    expect(find.text('GPT Top 5'), findsOneWidget);
    expect(find.textContaining('005930 / Samsung Electronics'), findsWidgets);
    expect(
      find.textContaining('review_top_gpt_candidates_in_trading_tab'),
      findsOneWidget,
    );

    controller.dispose();
  });

  testWidgets('Prepare Buy Ticket only prefills Manual Order state',
      (tester) async {
    final api = _FakeApiClient(scoredPreview: true);
    var openedManualOrder = false;
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(
        controller: controller,
        onOpenManualOrder: () => openedManualOrder = true,
      ),
    ));

    controller.setProvider(SelectedProvider.kis);
    await tester.pumpAndSettle();

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();
    await tester.dragUntilVisible(
      find.text('Prepare Buy Ticket'),
      find.byType(ListView),
      const Offset(0, -200),
    );
    await tester.tap(find.text('Prepare Buy Ticket'));
    await tester.pumpAndSettle();

    expect(openedManualOrder, isTrue);
    expect(controller.selectedOrderMarket, PortfolioMarket.kr);
    expect(controller.orderTicketSymbol, '005930');
    expect(controller.orderTicketSide, 'buy');
    expect(controller.kisLiveConfirmation, isFalse);
    expect(controller.orderValidationResult, isNull);
    expect(
        controller.orderTicketSourceMetadata?['source'], 'watchlist_candidate');
    expect(api.validationCalls, 0);
    expect(api.submitCalls, 0);

    controller.dispose();
  });

  testWidgets('Analyze in Trading only prefills KIS Trading state',
      (tester) async {
    final api = _FakeApiClient(scoredPreview: true);
    var openedTrading = false;
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(
        controller: controller,
        onOpenManualOrder: () => openedTrading = true,
      ),
    ));

    controller.setProvider(SelectedProvider.kis);
    await tester.pumpAndSettle();

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();
    await tester.dragUntilVisible(
      find.text('Analyze in Trading').first,
      find.byType(ListView),
      const Offset(0, -200),
    );
    await tester.tap(find.text('Analyze in Trading').first);
    await tester.pumpAndSettle();

    expect(openedTrading, isTrue);
    expect(controller.selectedProvider, SelectedProvider.kis);
    expect(controller.kisGuardedRunSymbol, '005930');
    expect(controller.kisGuardedRunConfirmation, isFalse);
    expect(
      controller.kisTradingSourceContext?['source'],
      'watchlist_candidate',
    );
    expect(controller.kisTradingSourceContext?['candidate_rank'], 1);
    expect(api.validationCalls, 0);
    expect(api.submitCalls, 0);

    controller.dispose();
  });

  testWidgets(
      'KIS watchlist Analyze in Trading opens Trading with a deduped selected symbol',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        symbol: '108490',
        name: 'Robostar',
        blockReason: 'kr_trading_disabled',
        entryScore: 64,
      ),
    );
    var openedTrading = false;
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..usWatchlist = _usWatchlist
      ..krWatchlist = const MarketWatchlist(
        market: 'KR',
        currency: 'KRW',
        timezone: 'Asia/Seoul',
        watchlistFile: 'config/watchlist_kr.yaml',
        count: 2,
        symbols: [
          WatchlistSymbol(symbol: '108490', name: 'Robostar', market: 'KOSDAQ'),
          WatchlistSymbol(
              symbol: '108490', name: 'Duplicate Robostar', market: 'KOSDAQ'),
        ],
      );

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(
        controller: controller,
        onOpenManualOrder: () => openedTrading = true,
      ),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();
    await tester.dragUntilVisible(
      find.text('Analyze in Trading').first,
      find.byType(ListView),
      const Offset(0, -200),
    );
    await tester.tap(find.text('Analyze in Trading').first);
    await tester.pumpAndSettle();

    expect(openedTrading, isTrue);
    expect(controller.selectedProvider, SelectedProvider.kis);
    expect(controller.kisGuardedRunSymbol, '108490');
    expect(controller.kisGuardedRunConfirmation, isFalse);
    expect(controller.kisTradingSourceContext?['company_name'], 'Robostar');
    expect(controller.kisTradingSourceContext?['market'], 'KR');
    expect(controller.kisTradingSourceContext?['broker'], 'kis');
    expect(controller.kisTradingSourceContext?['side'], 'buy');
    expect(controller.kisTradingSourceContext?['confirm_live'], isFalse);
    expect(api.validationCalls, 0);
    expect(api.submitCalls, 0);

    await tester.pumpWidget(_wrapFullScreen(
      controller,
      () => TradingScreen(controller: controller),
    ));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
    final dropdown = _krSymbolDropdown(tester);
    expect(dropdown.initialValue, '108490');
    expect(_dropdownValueCount(tester, '108490'), 1);
    expect(find.text('108490 · Robostar'), findsOneWidget);
    expect(find.text('Unknown Company'), findsNothing);
    expect(find.text('108490 · 108490'), findsNothing);

    controller.dispose();
  });

  testWidgets('KIS Trading injects a missing selected dropdown option once',
      (tester) async {
    final controller = DashboardController(_FakeApiClient(), autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..kisGuardedRunSymbol = '108490'
      ..kisTradingSourceContext = {
        'source': 'watchlist_candidate',
        'company_name': 'Robostar',
        'market': 'KR',
        'broker': 'kis',
        'confirm_live': false,
      }
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrapFullScreen(
      controller,
      () => TradingScreen(controller: controller),
    ));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
    final dropdown = _krSymbolDropdown(tester);
    expect(dropdown.initialValue, '108490');
    expect(_dropdownValueCount(tester, '108490'), 1);
    expect(find.text('108490 · Robostar'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('KIS Trading keeps short numeric symbols padded as strings',
      (tester) async {
    final controller = DashboardController(_FakeApiClient(), autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..krWatchlist = const MarketWatchlist(
        market: 'KR',
        currency: 'KRW',
        timezone: 'Asia/Seoul',
        watchlistFile: 'config/watchlist_kr.yaml',
        count: 1,
        symbols: [
          WatchlistSymbol(
              symbol: '5930', name: 'Samsung Electronics', market: 'KOSPI'),
        ],
      );
    final result = controller.prepareKisTradingFromWatchlistCandidate(
      const Candidate(
        symbol: '5930',
        score: 64,
        note: '',
        entryReady: false,
        actionHint: 'watch',
        blockReason: 'kr_trading_disabled',
        name: 'Samsung Electronics',
      ),
    );

    expect(result.success, isTrue);
    expect(controller.kisGuardedRunSymbol, '005930');

    await tester.pumpWidget(_wrapFullScreen(
      controller,
      () => TradingScreen(controller: controller),
    ));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
    final dropdown = _krSymbolDropdown(tester);
    expect(dropdown.initialValue, '005930');
    expect(_dropdownValueCount(tester, '005930'), 1);
    expect(_dropdownValueCount(tester, '5930'), 0);
    expect(find.text('005930 · Samsung Electronics'), findsOneWidget);

    controller.dispose();
  });

  testWidgets(
      'Watchlist Run Watchlist Analysis shows Alpaca summary and no order created',
      (tester) async {
    final api =
        _FakeApiClient(runWatchlistDelay: const Duration(milliseconds: 50));
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.alpaca
      ..selectedPortfolioMarket = PortfolioMarket.us
      ..selectedWatchlistMarket = PortfolioMarket.us
      ..selectedOrderMarket = PortfolioMarket.us
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pump(const Duration(milliseconds: 10));

    expect(find.text('Analyzing...'), findsOneWidget);
    await tester.pumpAndSettle();

    expect(api.lastProvider, 'alpaca');
    expect(find.text('WMT'), findsWidgets);
    expect(find.text('No order created'), findsWidgets);
    expect(find.text('SKIPPED'), findsOneWidget);
    expect(find.text('PRIMARY SCORE'), findsWidgets);
    expect(find.text('CONFIDENCE'), findsWidgets);
    expect(find.text('READINESS'), findsWidgets);
    expect(find.text('Not ready'), findsWidgets);

    controller.dispose();
  });

  testWidgets(
      'Watchlist Run Watchlist Analysis renders realistic result summary in place',
      (tester) async {
    tester.view.physicalSize = const Size(1200, 1800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        symbol: 'LRCX',
        entryScore: 72,
        quantBuyScore: 72,
        aiBuyScore: 72,
        aiSellScore: 21,
        blockReason: 'hard_blocked',
        entryPenalty: 999,
        hardBlockNewBuy: true,
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.alpaca
      ..selectedPortfolioMarket = PortfolioMarket.us
      ..selectedWatchlistMarket = PortfolioMarket.us
      ..selectedOrderMarket = PortfolioMarket.us
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(api.lastProvider, 'alpaca');
    expect(find.text('Latest Scan Summary'), findsOneWidget);
    expect(find.text('LRCX'), findsWidgets);
    expect(find.text('RESULT'), findsWidgets);
    expect(find.text('Blocked'), findsWidgets);
    expect(find.text('PRIMARY SCORE'), findsWidgets);
    expect(find.text('72'), findsWidgets);
    expect(find.text('CONFIDENCE'), findsWidgets);
    expect(find.text('0.81'), findsOneWidget);
    expect(find.text('QUANT BUY'), findsOneWidget);
    expect(find.text('AI BUY'), findsWidgets);
    expect(find.text('AI SELL'), findsWidgets);
    expect(find.text('21'), findsWidgets);
    expect(find.text('No order created'), findsWidgets);
    expect(find.textContaining('hard_blocked'), findsNothing);
    expect(find.text('Entry blocked by GPT/risk context'), findsWidgets);
    expect(find.text('999'), findsNothing);
    expect(find.text('Analysis Details'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('Watchlist skipped result renders no-order and block reason',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        result: 'skipped',
        blockReason: 'risk_gate_blocked',
        aiBuyScore: 63,
        aiSellScore: 19,
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('Skipped'), findsWidgets);
    expect(find.text('No order created'), findsWidgets);
    expect(find.text('Safety gate blocked'), findsWidgets);

    controller.dispose();
  });

  testWidgets('Watchlist candidate list preview shows top candidates',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _multiCandidateWatchlistPayload(),
    );
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('Top Watchlist Candidates'), findsOneWidget);
    expect(find.text('NVDA'), findsWidgets);
    expect(find.textContaining('AAPL'), findsWidgets);
    expect(find.textContaining('MSFT'), findsWidgets);
    expect(find.text('Score below entry threshold'), findsWidgets);

    controller.dispose();
  });

  testWidgets('Watchlist candidate expands company and technical details',
      (tester) async {
    tester.view.physicalSize = const Size(1200, 2600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        symbol: '005930',
        name: 'Samsung Electronics',
        blockReason: 'buy_sell_spread_too_weak',
        entryScore: 58,
        quantBuyScore: 58,
        quantSellScore: 18,
        aiBuyScore: 60,
        aiSellScore: 20,
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('005930 · Samsung Electronics'), findsWidgets);
    expect(find.textContaining('Watch · Buy 58 / Required 65 · Sell 18'),
        findsOneWidget);
    expect(find.text('Blocked: Buy-sell spread too weak'), findsWidgets);

    await tester.tap(find.text('005930 · Samsung Electronics').last);
    await tester.pumpAndSettle();

    expect(find.text('Candidate Identity'), findsOneWidget);
    expect(find.text('COMPANY'), findsOneWidget);
    expect(find.text('Samsung Electronics'), findsWidgets);
    expect(find.text('MARKET / PROVIDER'), findsOneWidget);
    expect(find.text('KIS / 코스피'), findsWidgets);
    expect(find.text('Score Detail'), findsOneWidget);
    expect(find.text('REQUIRED THRESHOLD'), findsOneWidget);
    expect(find.text('Technical Snapshot'), findsOneWidget);
    expect(find.text('EMA20'), findsOneWidget);
    expect(find.text('VWAP'), findsOneWidget);
    expect(find.text('RSI'), findsOneWidget);
    expect(find.text('Advisory / Risk'), findsOneWidget);
    expect(find.textContaining('Why not tradable: Buy-sell spread too weak'),
        findsOneWidget);

    controller.dispose();
  });

  testWidgets('Watchlist candidate with symbol only shows company fallback',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(symbol: 'AAPL'),
    );
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('AAPL · AAPL'), findsWidgets);

    controller.dispose();
  });

  testWidgets('Watchlist no-candidate result still shows skipped summary',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _noCandidateWatchlistPayload(),
    );
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('No top candidate'), findsOneWidget);
    expect(find.text('No order created'), findsWidgets);
    expect(find.text('Safety gate blocked'), findsWidgets);
    expect(
        find.text('No top candidate yet. Start a scan to rank the watchlist.'),
        findsOneWidget);

    controller.dispose();
  });

  testWidgets('Watchlist GPT score fallback is explicit when absent',
      (tester) async {
    final api = _FakeApiClient(
      watchlistPayload: _realisticWatchlistPayload(
        aiBuyScore: null,
        aiSellScore: null,
        buyScore: null,
        sellScore: null,
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedProvider = SelectedProvider.alpaca
      ..selectedPortfolioMarket = PortfolioMarket.us
      ..selectedWatchlistMarket = PortfolioMarket.us
      ..selectedOrderMarket = PortfolioMarket.us
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Run Watchlist Analysis'));
    await tester.pumpAndSettle();

    expect(find.text('AI BUY'), findsWidgets);
    expect(find.text('AI SELL'), findsWidgets);
    expect(find.text('GPT BUY'), findsOneWidget);
    expect(find.text('GPT SELL'), findsOneWidget);
    expect(find.text('No numeric GPT score returned'), findsNWidgets(2));

    controller.dispose();
  });

  test('WatchlistRunResult parses final_best_candidate map and list fallback',
      () {
    final fromMap = WatchlistRunResult.fromJson(
      _realisticWatchlistPayload(aiBuyScore: 68, aiSellScore: 21),
    );

    expect(fromMap.finalBestCandidate, 'AAPL');
    expect(fromMap.finalRankedCandidates.single.entryScore, 74);
    expect(fromMap.finalRankedCandidates.single.quantScore, 70);
    expect(fromMap.finalRankedCandidates.single.aiBuyScore, 68);
    expect(fromMap.finalRankedCandidates.single.softEntryAllowed, isFalse);
    expect(fromMap.finalRankedCandidates.single.noOrderReason,
        'risk gate blocked order creation');

    final fromList = WatchlistRunResult.fromJson({
      ..._realisticWatchlistPayload(aiBuyScore: 64, aiSellScore: 18),
      'final_ranked_candidates': null,
      'final_best_candidate': [
        _realisticCandidatePayload(aiBuyScore: 64, aiSellScore: 18),
      ],
    });

    expect(fromList.finalBestCandidate, 'AAPL');
    expect(fromList.finalRankedCandidates, hasLength(1));
    expect(fromList.finalRankedCandidates.single.finalEntryScore, 74);
    expect(fromList.finalRankedCandidates.single.aiSellScore, 18);
  });

  test('WatchlistRunResult parses KIS preview candidate fields', () {
    final result = WatchlistRunResult.fromJson(_kisPreviewPayload());

    expect(result.finalBestCandidate, '005930');
    expect(result.result, 'preview_only');
    expect(result.finalRankedCandidates, hasLength(1));
    final candidate = result.finalRankedCandidates.single;
    expect(candidate.symbol, '005930');
    expect(candidate.finalEntryScore, 52);
    expect(candidate.finalBuyScore, 52);
    expect(candidate.aiBuyScore, 37);
    expect(candidate.confidence, 0.69);
    expect(candidate.blockReason, 'kr_trading_disabled');
    expect(candidate.gptReason, 'KR preview advisory reason');
    expect(candidate.previewOnly, isTrue);
    expect(candidate.tradingEnabled, isFalse);
    expect(candidate.realOrderSubmitted, isFalse);
    expect(candidate.operatorSummary, contains('005930 remains hold'));
    expect(candidate.whyHold,
        'KIS watchlist preview is advisory-only and KR trading is disabled.');
    expect(candidate.whyNotBuy, contains('preview_only'));
    expect(candidate.nextManualActionHint, contains('Open Trading'));
    expect(result.operatorSummary, isNotNull);
    expect(result.operatorSummary!.completedGptCount, 1);
    expect(result.operatorSummary!.notRunCount, 45);
    expect(result.operatorSummary!.failedCount, 0);
    expect(result.operatorSummary!.topGptCandidates.single.symbol, '005930');
    expect(result.operatorSummary!.bestCandidate?.symbol, '005930');
    expect(result.operatorSummary!.previewOnly, isTrue);
  });

  testWidgets('Watchlist Refresh reloads watchlist and latest run summary',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => WatchlistSection(controller: controller),
    ));

    await tester.tap(find.text('Refresh Watchlist'));
    await tester.pumpAndSettle();

    expect(api.refreshLatestCalls, 1);
    expect(find.text('WMT'), findsWidgets);
    expect(find.text('Watchlist refreshed.'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('KIS Automation exposes advanced checks outside Watchlist',
      (tester) async {
    final controller = DashboardController(_FakeApiClient(), autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => TestLabSection(
          controller: controller, advancedInitiallyExpanded: true),
    ));

    expect(find.text('Run Buy Shadow'), findsOneWidget);
    expect(find.text('Run Exit Shadow'), findsOneWidget);
    expect(find.text('Run Scheduler Dry-run'), findsOneWidget);
    expect(find.text('Run KIS Preview'), findsOneWidget);
    expect(find.text('Run Limited Auto Buy Check'), findsOneWidget);
    expect(find.text('Run Stop-Loss Preflight'), findsWidgets);
    expect(find.text('Run Scheduler Live Guarded Check'), findsOneWidget);
    expect(find.text('Refresh Readiness'), findsOneWidget);
    expect(find.text('NO BROKER SUBMIT'), findsWidgets);
    expect(find.text('Live Submit'), findsNothing);

    controller.dispose();
  });

  testWidgets('KIS Auto Simulator runs dry-run auto and shows last result',
      (tester) async {
    final api = _FakeApiClient();
    final controller = DashboardController(api, autoload: false)
      ..usWatchlist = _usWatchlist
      ..krWatchlist = _krWatchlist;

    await tester.pumpWidget(_wrap(
      controller,
      () => TestLabSection(
          controller: controller, advancedInitiallyExpanded: true),
    ));

    controller.setProvider(SelectedProvider.kis);
    await tester.pumpAndSettle();

    expect(find.text('KIS Auto Simulator'), findsOneWidget);
    expect(find.text('Dry-run only'), findsOneWidget);
    expect(find.text('Run KIS Dry-Run Auto'), findsOneWidget);

    await tester.ensureVisible(find.text('Run KIS Dry-Run Auto'));
    await tester.tap(find.text('Run KIS Dry-Run Auto'));
    await tester.pumpAndSettle();

    expect(api.dryRunAutoCalls, 1);
    expect(api.lastDryRunGateLevel, 2);
    expect(controller.kisAutoSimulatorResult?.realOrderSubmitted, isFalse);
    expect(find.text('real_order_submitted=false'), findsWidgets);
    expect(find.text('simulated_order_created'), findsWidgets);
    expect(find.text('005930'), findsWidgets);
    expect(find.text('123'), findsOneWidget);
    expect(find.text('456'), findsOneWidget);
    expect(find.text('74'), findsOneWidget);
    expect(find.text('82'), findsOneWidget);
    expect(find.text('76'), findsOneWidget);
    expect(
      find.text('KIS dry-run auto completed: simulated_order_created.'),
      findsOneWidget,
    );

    controller.dispose();
  });

  testWidgets('Sync Open KIS Orders calls API and refreshes recent orders',
      (tester) async {
    final api = _FakeApiClient(
      syncOpenCount: 2,
      orders: [_kisOrder(orderId: 1, status: 'SUBMITTED')],
      refreshedOrders: [_kisOrder(orderId: 2, status: 'ACCEPTED')],
      summary: const KisOrderSummary(
        openOrders: 1,
        filledToday: 2,
        canceledToday: 1,
        rejectedToday: 0,
        lastOrderAt: '2026-05-08T00:04:00',
      ),
    );
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = _kisOrder(orderId: 1, status: 'SUBMITTED')
      ..selectedKisOrder = _kisOrder(orderId: 1, status: 'SUBMITTED')
      ..kisOrders = [_kisOrder(orderId: 1, status: 'SUBMITTED')];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Sync Open KIS Orders'));
    await tester.tap(find.text('Sync Open KIS Orders'));
    await tester.pumpAndSettle();

    expect(api.syncOpenCalls, 1);
    expect(api.fetchKisOrdersCalls, 1);
    expect(controller.kisOrders.first.orderId, 2);
    expect(find.text('Open KIS orders synced: 2 updated.'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('KIS order actions are visible only for syncable open orders',
      (tester) async {
    final api = _FakeApiClient();
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = openOrder
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    expect(find.text('Sync Status'), findsWidgets);
    expect(find.text('Cancel Order'), findsOneWidget);
    expect(find.text('INTERNAL STATUS'), findsOneWidget);
    expect(find.text('BROKER STATUS'), findsOneWidget);
    expect(find.text('CREATED'), findsOneWidget);
    expect(find.text('LAST SYNC'), findsOneWidget);
    expect(find.text('STATE'), findsOneWidget);

    final terminalOrder = _kisOrder(orderId: 2, status: 'FILLED');
    controller
      ..latestKisManualOrder = terminalOrder
      ..selectedKisOrder = terminalOrder
      ..kisOrders = [terminalOrder]
      ..notifyListeners();
    await tester.pumpAndSettle();

    expect(find.text('Sync Status'), findsNothing);
    expect(find.text('Cancel Order'), findsNothing);
    expect(find.text('FILLED'), findsWidgets);

    controller.dispose();
  });

  testWidgets('KIS cancel hides for rejected and missing ODNO orders',
      (tester) async {
    final api = _FakeApiClient();
    final rejectedOrder =
        _kisOrder(orderId: 1, status: 'REJECTED_BY_SAFETY_GATE');
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = rejectedOrder
      ..selectedKisOrder = rejectedOrder
      ..kisOrders = [rejectedOrder];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    expect(find.text('Cancel Order'), findsNothing);
    expect(find.text('REJECTED'), findsWidgets);

    final noOdnoOrder =
        _kisOrder(orderId: 2, status: 'SUBMITTED', kisOdno: null);
    controller
      ..latestKisManualOrder = noOdnoOrder
      ..selectedKisOrder = noOdnoOrder
      ..kisOrders = [noOdnoOrder]
      ..notifyListeners();
    await tester.pumpAndSettle();

    expect(find.text('Sync Status'), findsWidgets);
    expect(find.text('Cancel Order'), findsNothing);

    controller.dispose();
  });

  testWidgets('KIS cancel requires confirmation and refreshes orders',
      (tester) async {
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final canceledOrder = _kisOrder(orderId: 1, status: 'CANCELED');
    final api = _FakeApiClient(
      orders: [openOrder],
      cancelDetail: canceledOrder,
      refreshedOrders: [canceledOrder],
    );
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = openOrder
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Cancel Order').first);
    await tester.tap(find.text('Cancel Order').first);
    await tester.pumpAndSettle();

    expect(api.cancelCalls, 0);
    expect(
      find.text(
        'Cancel this KIS order? This only cancels the existing open order and will not create a new order.',
      ),
      findsOneWidget,
    );

    await tester.tap(find.widgetWithText(FilledButton, 'Cancel Order'));
    await tester.pumpAndSettle();

    expect(api.cancelCalls, 1);
    expect(api.fetchKisOrderDetailCalls, 1);
    expect(api.fetchKisOrdersCalls, 1);
    expect(controller.selectedKisOrder?.clearStatusLabel, 'CANCELED');
    expect(find.text('KIS order canceled.'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('KIS cancel error snackbar uses concise message', (tester) async {
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final api = _FakeApiClient(orders: [openOrder], throwCancel: true);
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = openOrder
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.ensureVisible(find.text('Cancel Order').first);
    await tester.tap(find.text('Cancel Order').first);
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(FilledButton, 'Cancel Order'));
    await tester.pumpAndSettle();

    expect(api.cancelCalls, 1);
    expect(
      find.descendant(
        of: find.byType(SnackBar),
        matching: find.text('Terminal orders cannot be canceled.'),
      ),
      findsOneWidget,
    );
    expect(find.text('Order error details'), findsOneWidget);

    controller.dispose();
  });

  testWidgets('KIS order polling stops on terminal state', (tester) async {
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final filledOrder = _kisOrder(orderId: 1, status: 'FILLED');
    final api = _FakeApiClient(
      orders: [openOrder],
      refreshedOrders: [filledOrder],
      syncResults: [filledOrder],
    );
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = openOrder
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.pump(const Duration(seconds: 21));
    await tester.pumpAndSettle();

    expect(api.syncOrderCalls, 1);
    expect(controller.selectedKisOrder?.clearStatusLabel, 'FILLED');

    await tester.pump(const Duration(seconds: 21));
    await tester.pump();

    expect(api.syncOrderCalls, 1);

    controller.dispose();
  });

  testWidgets('KIS order polling stops on dispose', (tester) async {
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final api = _FakeApiClient(
      orders: [openOrder],
      refreshedOrders: [openOrder],
      syncResults: [openOrder, openOrder],
    );
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = openOrder
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    await tester.pump(const Duration(seconds: 21));
    await tester.pump();
    expect(api.syncOrderCalls, 1);

    await tester.pumpWidget(const MaterialApp(home: SizedBox.shrink()));
    await tester.pump(const Duration(seconds: 21));
    await tester.pump();

    expect(api.syncOrderCalls, 1);

    controller.dispose();
  });

  test('KIS order filter and sort behavior', () {
    final controller = DashboardController(_FakeApiClient(), autoload: false)
      ..kisOrders = [
        _kisOrder(
          orderId: 1,
          status: 'SUBMITTED',
          createdAt: '2026-05-08T00:01:00',
        ),
        _kisOrder(
          orderId: 2,
          status: 'FILLED',
          createdAt: '2026-05-08T00:02:00',
        ),
        _kisOrder(
          orderId: 3,
          status: 'CANCELED',
          createdAt: '2026-05-08T00:03:00',
        ),
        _kisOrder(
          orderId: 4,
          status: 'REJECTED_BY_SAFETY_GATE',
          createdAt: '2026-05-08T00:04:00',
        ),
      ];

    expect(controller.visibleKisOrders.map((order) => order.orderId),
        [4, 3, 2, 1]);

    controller.setKisOrderFilter(KisOrderHistoryFilter.open);
    expect(controller.visibleKisOrders.map((order) => order.orderId), [1]);

    controller.setKisOrderFilter(KisOrderHistoryFilter.filled);
    expect(controller.visibleKisOrders.map((order) => order.orderId), [2]);

    controller.setKisOrderFilter(KisOrderHistoryFilter.canceled);
    expect(controller.visibleKisOrders.map((order) => order.orderId), [3]);

    controller.setKisOrderFilter(KisOrderHistoryFilter.rejected);
    expect(controller.visibleKisOrders.map((order) => order.orderId), [4]);

    controller.setKisOrderFilter(KisOrderHistoryFilter.all);
    controller.setKisOrderSort(KisOrderHistorySort.oldestFirst);
    expect(controller.visibleKisOrders.map((order) => order.orderId),
        [1, 2, 3, 4]);

    controller.dispose();
  });

  testWidgets('KIS order history shows three recent rows and hides older rows',
      (tester) async {
    tester.view.physicalSize = const Size(1200, 2600);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final orders = [
      _kisOrder(
        orderId: 5,
        status: 'SUBMITTED',
        symbol: '005935',
        side: 'buy',
        qty: 5,
        companyName: 'Latest Co',
        kisOdno: '0021629005',
        createdAt: '2026-05-08T05:05:00Z',
      ),
      _kisOrder(
        orderId: 4,
        status: 'FILLED',
        symbol: '091810',
        side: 'sell',
        qty: 1,
        companyName: 'Ceelab',
        kisOdno: '0021629004',
        createdAt: '2026-05-08T05:03:00Z',
      ),
      _kisOrder(
        orderId: 3,
        status: 'SUBMITTED',
        symbol: '005932',
        side: 'buy',
        qty: 2,
        companyName: null,
        kisOdno: '0021629003',
        createdAt: '2026-05-08T04:59:00Z',
      ),
      _kisOrder(
        orderId: 2,
        status: 'CANCELED',
        symbol: '005931',
        side: 'sell',
        qty: 4,
        companyName: 'Second Older',
        kisOdno: '0021629002',
        createdAt: '2026-05-08T04:45:00Z',
      ),
      _kisOrder(
        orderId: 1,
        status: 'REJECTED_BY_SAFETY_GATE',
        symbol: '000001',
        side: 'sell',
        qty: 7,
        companyName: 'Hidden Older',
        kisOdno: '0021629001',
        createdAt: '2026-05-08T04:30:00Z',
      ),
    ];
    final api = _FakeApiClient(orders: orders);
    final controller = DashboardController(api, autoload: false)
      ..latestKisManualOrder = orders.first
      ..selectedKisOrder = orders.first
      ..kisOrders = orders;

    await tester.pumpWidget(_wrap(
      controller,
      () => OrderTicketSection(controller: controller),
    ));

    expect(find.text('KIS Manual Buy/Sell Ticket'), findsOneWidget);
    expect(find.text('ORDER HISTORY'), findsOneWidget);
    expect(
        find.byKey(const ValueKey('kis-order-history-row-4')), findsOneWidget);
    expect(
        find.byKey(const ValueKey('kis-order-history-row-3')), findsOneWidget);
    expect(
        find.byKey(const ValueKey('kis-order-history-row-2')), findsOneWidget);
    expect(find.byKey(const ValueKey('kis-order-history-row-1')), findsNothing);
    expect(find.text('Ceelab · SELL 1 · FILLED'), findsOneWidget);
    expect(find.text('091810 · ODNO 0021629004 · KST 14:03'), findsOneWidget);
    expect(find.text('005932 · BUY 2 · SUBMITTED'), findsOneWidget);
    expect(find.textContaining('ODNO 0021629003'), findsOneWidget);
    expect(find.text('Older order history (1)'), findsOneWidget);
    expect(find.text('Hidden Older · SELL 7 · REJECTED'), findsNothing);

    await tester.tap(find.text('Older order history (1)'));
    await tester.pumpAndSettle();

    expect(
        find.byKey(const ValueKey('kis-order-history-row-1')), findsOneWidget);
    expect(find.text('Hidden Older · SELL 7 · REJECTED'), findsOneWidget);

    await tester.tap(find.text('Older order history (1)'));
    await tester.pumpAndSettle();

    expect(find.byKey(const ValueKey('kis-order-history-row-1')), findsNothing);

    await tester.tap(find.byKey(const ValueKey('kis-order-history-row-4')));
    await tester.pumpAndSettle();

    expect(api.fetchKisOrderDetailCalls, 1);
    expect(controller.selectedKisOrder?.orderId, 4);

    controller.dispose();
  });

  test('duplicate KIS cancel requests are ignored while in progress', () async {
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final canceledOrder = _kisOrder(orderId: 1, status: 'CANCELED');
    final api = _FakeApiClient(
      orders: [openOrder],
      refreshedOrders: [canceledOrder],
      cancelDetail: canceledOrder,
      cancelDelay: const Duration(milliseconds: 20),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    final first = controller.cancelKisOrderById(1);
    final second = await controller.cancelKisOrderById(1);
    final firstResult = await first;

    expect(api.cancelCalls, 1);
    expect(second.success, isFalse);
    expect(second.message, 'KIS cancel already in progress.');
    expect(firstResult.success, isTrue);

    controller.dispose();
  });

  test('duplicate KIS sync requests are ignored while in progress', () async {
    final openOrder = _kisOrder(orderId: 1, status: 'SUBMITTED');
    final api = _FakeApiClient(
      orders: [openOrder],
      refreshedOrders: [openOrder],
      syncResults: [openOrder],
      syncDelay: const Duration(milliseconds: 20),
    );
    final controller = DashboardController(api, autoload: false)
      ..selectedKisOrder = openOrder
      ..kisOrders = [openOrder];

    final first = controller.syncKisOrderById(1);
    final second = await controller.syncKisOrderById(1);
    final firstResult = await first;

    expect(api.syncOrderCalls, 1);
    expect(second.success, isFalse);
    expect(second.message, 'KIS sync already in progress.');
    expect(firstResult.success, isTrue);

    controller.dispose();
  });

  test('duplicate KIS dry-run auto requests are ignored while in progress',
      () async {
    final api = _FakeApiClient(
      dryRunAutoDelay: const Duration(milliseconds: 20),
    );
    final controller = DashboardController(api, autoload: false);

    final first = controller.runKisDryRunAuto();
    final second = await controller.runKisDryRunAuto();
    final firstResult = await first;

    expect(api.dryRunAutoCalls, 1);
    expect(second.success, isFalse);
    expect(second.message, 'KIS dry-run auto already in progress.');
    expect(firstResult.success, isTrue);
    expect(controller.kisAutoSimulatorResult?.realOrderSubmitted, isFalse);

    controller.dispose();
  });
}

Widget _wrap(DashboardController controller, Widget Function() buildChild) {
  return MaterialApp(
    theme: ThemeData.dark(),
    home: Scaffold(
      body: SingleChildScrollView(
        child: AnimatedBuilder(
          animation: controller,
          builder: (context, _) => buildChild(),
        ),
      ),
    ),
  );
}

Widget _wrapFullScreen(
  DashboardController controller,
  Widget Function() buildChild,
) {
  return MaterialApp(
    theme: ThemeData.dark(),
    home: Scaffold(
      body: AnimatedBuilder(
        animation: controller,
        builder: (context, _) => buildChild(),
      ),
    ),
  );
}

DropdownButtonFormField<String> _krSymbolDropdown(WidgetTester tester) {
  return tester.widget<DropdownButtonFormField<String>>(
    find.byType(DropdownButtonFormField<String>).first,
  );
}

int _dropdownValueCount(WidgetTester tester, String value) {
  return find
      .byWidgetPredicate(
        (widget) => widget is DropdownMenuItem<String> && widget.value == value,
      )
      .evaluate()
      .length;
}

Finder _qtyField() {
  return find.byWidgetPredicate(
    (widget) => widget is TextField && widget.decoration?.labelText == 'Qty',
  );
}

String _fieldText(WidgetTester tester, Finder finder) {
  return tester.widget<TextField>(finder).controller?.text ?? '';
}

bool _filledButtonEnabled(WidgetTester tester, String label) {
  final buttonFinder = find.ancestor(
    of: find.text(label),
    matching: find.byWidgetPredicate((widget) => widget is FilledButton),
  );
  final button = tester.widget<FilledButton>(
    buttonFinder.first,
  );
  return button.onPressed != null;
}

class _FakeApiClient extends ApiClient {
  _FakeApiClient({
    this.scoredPreview = false,
    this.watchlistPayload,
    this.syncOpenCount,
    this.orders = const [],
    this.refreshedOrders,
    this.syncResults = const [],
    this.syncDelay = Duration.zero,
    this.cancelDetail,
    this.cancelDelay = Duration.zero,
    this.summary = KisOrderSummary.empty,
    this.throwCancel = false,
    this.dryRunAutoDelay = Duration.zero,
    this.runWatchlistDelay = Duration.zero,
    this.validationResult,
    this.safetyStatus = const KisManualOrderSafetyStatus(
      runtimeDryRun: false,
      killSwitch: false,
      kisEnabled: true,
      kisRealOrderEnabled: true,
      marketOpen: true,
      entryAllowedNow: true,
      noNewEntryAfter: '15:00',
    ),
  });

  final bool scoredPreview;
  final Map<String, dynamic>? watchlistPayload;
  final int? syncOpenCount;
  final List<KisManualOrderResult> orders;
  final List<KisManualOrderResult>? refreshedOrders;
  final List<KisManualOrderResult> syncResults;
  final Duration syncDelay;
  final KisManualOrderResult? cancelDetail;
  final Duration cancelDelay;
  final KisOrderSummary summary;
  final bool throwCancel;
  final Duration dryRunAutoDelay;
  final Duration runWatchlistDelay;
  final OrderValidationResult? validationResult;
  final KisManualOrderSafetyStatus safetyStatus;
  int validationCalls = 0;
  int submitCalls = 0;
  int? lastValidationQty;
  int? lastSubmitQty;
  int previewCalls = 0;
  int dryRunAutoCalls = 0;
  int syncOpenCalls = 0;
  int syncOrderCalls = 0;
  int fetchKisOrdersCalls = 0;
  int fetchKisOrderSummaryCalls = 0;
  int cancelCalls = 0;
  int fetchKisOrderDetailCalls = 0;
  int _syncResultIndex = 0;
  String? lastProvider;
  int? lastGateLevel;
  int? lastKisGateLevel;
  int? lastDryRunGateLevel;
  int refreshLatestCalls = 0;

  @override
  Future<KisManualOrderSafetyStatus> fetchKisManualOrderSafetyStatus() async =>
      safetyStatus;

  @override
  Future<KisOpenOrderSyncResult> syncOpenKisOrders() async {
    syncOpenCalls += 1;
    return KisOpenOrderSyncResult(
      count: syncOpenCount,
      orders: orders,
    );
  }

  @override
  Future<KisManualOrderResult> syncKisOrder(int orderId) async {
    syncOrderCalls += 1;
    if (syncDelay > Duration.zero) {
      await Future<void>.delayed(syncDelay);
    }
    if (syncResults.isNotEmpty) {
      final index = _syncResultIndex >= syncResults.length
          ? syncResults.length - 1
          : _syncResultIndex;
      _syncResultIndex += 1;
      return syncResults[index];
    }
    return (refreshedOrders ?? orders).firstWhere(
      (order) => order.orderId == orderId,
      orElse: () => _kisOrder(orderId: orderId, status: 'SUBMITTED'),
    );
  }

  @override
  Future<List<KisManualOrderResult>> fetchKisOrders({
    int limit = 20,
    bool includeRejected = false,
  }) async {
    fetchKisOrdersCalls += 1;
    return refreshedOrders ?? orders;
  }

  @override
  Future<KisOrderSummary> fetchKisOrderSummary() async {
    fetchKisOrderSummaryCalls += 1;
    return summary;
  }

  @override
  Future<KisManualOrderResult> fetchKisOrderDetail(
    int orderId, {
    bool includeSyncPayload = false,
  }) async {
    fetchKisOrderDetailCalls += 1;
    if (cancelDetail != null) return cancelDetail!;
    return (refreshedOrders ?? orders).firstWhere(
      (order) => order.orderId == orderId,
      orElse: () => _kisOrder(orderId: orderId, status: 'UNKNOWN'),
    );
  }

  @override
  Future<Map<String, dynamic>> cancelKisOrder(int orderId) async {
    cancelCalls += 1;
    if (cancelDelay > Duration.zero) {
      await Future<void>.delayed(cancelDelay);
    }
    if (throwCancel) {
      throw const ApiRequestException(
        'HTTP 409: {"canceled":false,"message":"Terminal orders cannot be canceled.","raw_payload":{"CANO":"12****78"}}',
      );
    }
    return {
      'canceled': true,
      'order_id': orderId,
      'kis_odno': '0001234567',
      'internal_status': 'CANCELED',
      'broker_status': 'CANCELED',
      'message': 'KIS order canceled.',
    };
  }

  @override
  Future<PortfolioSummary> fetchPortfolioSummary() async =>
      PortfolioSummary.empty();

  @override
  Future<PortfolioSummary> fetchUsPortfolioSummary() async =>
      PortfolioSummary.empty(currency: 'USD');

  @override
  Future<PortfolioSummary> fetchKrPortfolioSummary(
          {bool loginRefresh = false}) async =>
      PortfolioSummary.empty(currency: 'KRW');

  @override
  Future<PortfolioSummary> fetchPortfolioSummaryForMarket(String market) {
    return market.trim().toUpperCase() == 'KR'
        ? fetchKrPortfolioSummary()
        : fetchUsPortfolioSummary();
  }

  @override
  Future<OrderValidationResult> validateKisOrder({
    required String symbol,
    required String side,
    required int qty,
    String orderType = 'market',
    Map<String, dynamic>? sourceMetadata,
  }) async {
    validationCalls += 1;
    lastValidationQty = qty;
    return validationResult ??
        _orderValidation(symbol: symbol, side: side, qty: qty);
  }

  @override
  Future<KisManualOrderResult> submitKisManualOrder({
    required String symbol,
    required String side,
    required int qty,
    String orderType = 'market',
    required bool confirmLive,
    Map<String, dynamic>? sourceMetadata,
  }) async {
    submitCalls += 1;
    lastSubmitQty = qty;
    return _kisOrder(orderId: 999, status: 'SUBMITTED');
  }

  @override
  Future<WatchlistRunResult> runWatchlistForProvider({
    required String provider,
    required int gateLevel,
  }) async {
    lastProvider = provider;
    lastGateLevel = gateLevel;

    if (watchlistPayload != null) {
      return WatchlistRunResult.fromJson(watchlistPayload!);
    }

    if (provider.trim().toLowerCase() == 'kis') {
      return runKisWatchlistPreview(gateLevel: gateLevel);
    }

    return runWatchlistOnce();
  }

  @override
  Future<WatchlistRunResult?> fetchLatestWatchlistRunResult() async {
    refreshLatestCalls += 1;
    return getMockRunResult();
  }

  @override
  Future<WatchlistRunResult> runWatchlistOnce() async {
    if (runWatchlistDelay > Duration.zero) {
      await Future<void>.delayed(runWatchlistDelay);
    }
    return getMockRunResult();
  }

  @override
  Future<WatchlistRunResult> runKisWatchlistPreview({
    int gateLevel = 2,
  }) async {
    previewCalls += 1;
    lastKisGateLevel = gateLevel;
    if (scoredPreview) return _scoredPreviewResult();
    return const WatchlistRunResult(
      configuredSymbolCount: 1,
      analyzedSymbolCount: 1,
      quantCandidatesCount: 0,
      researchedCandidatesCount: 0,
      finalBestCandidate: '',
      secondFinalCandidate: '',
      tiedFinalCandidates: [],
      nearTiedCandidates: [],
      tieBreakerApplied: false,
      finalCandidateSelectionReason: 'KR preview only; NO DIRECT ORDER SUBMIT.',
      bestScore: null,
      finalScoreGap: null,
      minEntryScore: null,
      minScoreGap: null,
      shouldTrade: false,
      triggeredSymbol: null,
      triggerBlockReason: 'kr_trading_disabled',
      finalEntryReady: false,
      finalActionHint: 'watch',
      action: 'hold',
      orderId: null,
      topQuantCandidates: [],
      researchedCandidates: [],
      finalRankedCandidates: [
        Candidate(
          symbol: '005930',
          name: _samsungName,
          market: 'KOSPI',
          currentPrice: 72000,
          currency: 'KRW',
          score: null,
          note: 'Price-only preview; technical indicators not calculated yet.',
          indicatorStatus: 'price_only',
          indicatorPayload: {
            'ema20': null,
            'ema50': null,
            'rsi': null,
          },
          quantBuyScore: null,
          quantSellScore: null,
          aiBuyScore: null,
          aiSellScore: null,
          finalBuyScore: null,
          finalSellScore: null,
          confidence: null,
          action: 'hold',
          actionHint: 'watch',
          entryReady: false,
          tradeAllowed: false,
          approvedByRisk: false,
          blockReason: 'insufficient_indicator_data',
          reason:
              'Only current price is available; technical indicator score was not calculated.',
          gptAnalysisStatus: 'not_run',
          gptAnalysisReason:
              'Only top KIS watchlist candidates receive GPT analysis.',
          eventRiskLevel: 'low',
          riskFlags: ['kr_trading_disabled', 'preview_only'],
          gatingNotes: [
            'KR preview uses the shared signal/risk vocabulary but trading is disabled.'
          ],
          blockReasons: ['preview_only', 'kr_trading_disabled'],
          warnings: ['preview_only', 'kr_trading_disabled'],
        ),
      ],
      result: 'preview_only',
      reason: 'kr_trading_disabled',
      triggerSource: 'manual_preview',
    );
  }

  WatchlistRunResult _scoredPreviewResult() {
    return const WatchlistRunResult(
      configuredSymbolCount: 1,
      analyzedSymbolCount: 1,
      quantCandidatesCount: 1,
      researchedCandidatesCount: 1,
      finalBestCandidate: '005930',
      secondFinalCandidate: '',
      tiedFinalCandidates: [],
      nearTiedCandidates: [],
      tieBreakerApplied: false,
      finalCandidateSelectionReason:
          'KR preview ranked by grounded KIS OHLCV scores; NO DIRECT ORDER SUBMIT.',
      bestScore: 64,
      finalScoreGap: 0,
      minEntryScore: 65,
      minScoreGap: 3,
      shouldTrade: false,
      triggeredSymbol: null,
      triggerBlockReason: 'kr_trading_disabled',
      finalEntryReady: false,
      finalActionHint: 'watch',
      action: 'hold',
      orderId: null,
      topQuantCandidates: [],
      researchedCandidates: [],
      finalRankedCandidates: [
        Candidate(
          symbol: '005930',
          name: _samsungName,
          market: 'KOSPI',
          currentPrice: 72000,
          currency: 'KRW',
          score: 64,
          note:
              'KIS OHLCV indicators available; quant score calculated for preview only.',
          indicatorStatus: 'ok',
          indicatorPayload: {
            'ema20': 70000.0,
            'ema50': 68000.0,
            'rsi': 58.5,
            'vwap': 70500.0,
            'atr': 1200.0,
            'volume_ratio': 1.2,
            'momentum': 0.018,
            'recent_return': 0.04,
          },
          quantBuyScore: 62,
          quantSellScore: 18,
          aiBuyScore: 70,
          aiSellScore: 20,
          finalBuyScore: 64,
          finalSellScore: 18.5,
          confidence: 0.72,
          action: 'hold',
          actionHint: 'watch',
          entryReady: false,
          tradeAllowed: false,
          approvedByRisk: false,
          blockReason: 'kr_trading_disabled',
          reason: 'KIS OHLCV quant indicators calculated for preview.',
          gptReason: 'KR \uC815\uB7C9 \uCC38\uACE0\uC6A9',
          aiReason: 'KR \uC815\uB7C9 \uCC38\uACE0\uC6A9',
          gptUsed: true,
          gptAnalysisStatus: 'completed',
          gptActionHint: 'watch',
          eventRiskLevel: 'low',
          riskFlags: ['kr_trading_disabled', 'preview_only', 'fx_pressure'],
          gatingNotes: [
            'gpt_advisory_context_visible',
            'KR preview uses the shared signal/risk vocabulary but trading is disabled.'
          ],
          blockReasons: ['preview_only', 'kr_trading_disabled'],
          warnings: ['preview_only', 'kr_trading_disabled'],
        ),
      ],
      result: 'preview_only',
      reason: 'kr_trading_disabled',
      triggerSource: 'manual_preview',
    );
  }

  @override
  Future<KisAutoSimulatorResult> runKisDryRunAuto({
    required int gateLevel,
  }) async {
    dryRunAutoCalls += 1;
    lastDryRunGateLevel = gateLevel;
    if (dryRunAutoDelay > Duration.zero) {
      await Future<void>.delayed(dryRunAutoDelay);
    }
    return const KisAutoSimulatorResult(
      provider: 'kis',
      market: 'KR',
      mode: 'kis_dry_run_auto',
      dryRun: true,
      simulated: true,
      realOrderSubmitted: false,
      brokerSubmitCalled: false,
      manualSubmitCalled: false,
      triggerSource: 'manual_kis_dry_run_auto',
      result: 'simulated_order_created',
      action: 'buy',
      triggeredSymbol: '005930',
      signalId: 123,
      orderId: 456,
      reason: 'dry_run_risk_approved',
      quantBuyScore: 74,
      quantSellScore: 12,
      aiBuyScore: 82,
      aiSellScore: 14,
      confidence: 0.74,
      finalEntryScore: 76,
      finalScoreGap: 5,
      riskFlags: ['simulated_only'],
      gatingNotes: ['Dry-run risk approved a simulated buy.'],
    );
  }

  @override
  Future<List<TradingRun>> getRecentTradingRuns() async => const [];
}

const _usWatchlist = MarketWatchlist(
  market: 'US',
  currency: 'USD',
  timezone: 'America/New_York',
  watchlistFile: 'config/watchlist_us.yaml',
  count: 2,
  symbols: [
    WatchlistSymbol(symbol: 'AAPL', name: '', market: 'US'),
    WatchlistSymbol(symbol: 'MSFT', name: '', market: 'US'),
  ],
);

const _krWatchlist = MarketWatchlist(
  market: 'KR',
  currency: 'KRW',
  timezone: 'Asia/Seoul',
  watchlistFile: 'config/watchlist_kr.yaml',
  count: 1,
  symbols: [
    WatchlistSymbol(symbol: '005930', name: _samsungName, market: 'KOSPI'),
  ],
);

Map<String, dynamic> _realisticCandidatePayload({
  String symbol = 'AAPL',
  String? name,
  String result = 'blocked',
  String blockReason = 'market_closed',
  double entryScore = 74,
  double quantScore = 70,
  double quantBuyScore = 70,
  double quantSellScore = 16,
  double? aiBuyScore,
  double? aiSellScore,
  double? buyScore,
  double? sellScore,
  int? entryPenalty,
  bool hardBlockNewBuy = false,
  bool? gptUsed,
  String? gptAnalysisStatus,
  String? gptAnalysisReason,
  String? gptReason,
  String? aiReason,
  String? gptActionHint,
}) {
  final isKr = RegExp(r'^\d{6}$').hasMatch(symbol);
  return {
    'symbol': symbol,
    if (name != null) 'company_name': name,
    'provider': isKr ? 'kis' : 'alpaca',
    'market': isKr ? 'KOSPI' : 'US',
    'currency': isKr ? 'KRW' : 'USD',
    'current_price': isKr ? 72000 : 189.45,
    'action': 'hold',
    'action_hint': 'watch',
    'entry_ready': false,
    'trade_allowed': false,
    'soft_entry_allowed': false,
    'block_reason': blockReason,
    'reason': 'Entry blocked by $blockReason',
    'entry_score': entryScore.toStringAsFixed(0),
    'final_entry_score': entryScore,
    'final_score': entryScore,
    'quant_score': quantScore,
    'operator_summary':
        '$symbol remains hold in KIS preview. GPT status=${gptAnalysisStatus ?? 'completed'}; final_buy_score=${entryScore.toStringAsFixed(2)}; blocker=$blockReason.',
    'why_hold':
        'KIS watchlist preview is advisory-only and KR trading is disabled.',
    'why_not_buy': [
      'preview_only',
      'kr_trading_disabled',
      blockReason,
    ],
    'next_manual_action_hint':
        'Open Trading, run KIS Analyze & Buy, validate manually, then confirm live only if all safety gates pass.',
    'final_buy_score': entryScore,
    'final_sell_score': 18,
    'effective_min_entry_score': 65,
    'buy_sell_spread': entryScore - 18,
    'buy_score': buyScore,
    'sell_score': sellScore,
    'ai_buy_score': aiBuyScore,
    'ai_sell_score': aiSellScore,
    'quant_buy_score': quantBuyScore,
    'quant_sell_score': quantSellScore,
    'confidence': '0.81',
    'indicator_status': 'ok',
    'indicator_bar_count': 100,
    'indicator_payload': {
      'ema20': isKr ? 70000 : 181.2,
      'ema50': isKr ? 68000 : 176.8,
      'vwap': isKr ? 70500 : 184.1,
      'rsi': 58.5,
      'atr': isKr ? 1200 : 3.2,
      'volume_ratio': 1.24,
      'recent_return': 0.041,
      'momentum': 0.018,
      'price_position': 'above EMA20 and VWAP',
    },
    'order_id': null,
    'result': result,
    'status': result,
    'skip_reason': blockReason,
    'no_order_reason': 'risk gate blocked order creation',
    'entry_penalty': entryPenalty,
    'hard_block_new_buy': hardBlockNewBuy,
    if (isKr) 'preview_only': true,
    if (isKr) 'trading_enabled': false,
    if (isKr) 'real_order_submitted': false,
    if (isKr) 'risk_flags': ['kr_trading_disabled', 'preview_only'],
    if (isKr)
      'gating_notes': [
        'KR preview uses the shared signal/risk vocabulary but trading is disabled.'
      ],
    if (gptUsed != null) 'gpt_used': gptUsed,
    if (gptAnalysisStatus != null) 'gpt_analysis_status': gptAnalysisStatus,
    if (gptAnalysisReason != null) 'gpt_analysis_reason': gptAnalysisReason,
    if (gptReason != null) 'gpt_reason': gptReason,
    if (aiReason != null) 'ai_reason': aiReason,
    if (gptActionHint != null) 'gpt_action_hint': gptActionHint,
    'gpt_context': {
      'hard_block_new_buy': hardBlockNewBuy,
      'entry_penalty': entryPenalty,
      'reason': gptReason ?? 'GPT hard block is active for this entry.',
      'gpt_buy_score': null,
      'gpt_sell_score': null,
    },
  };
}

Map<String, dynamic> _realisticWatchlistPayload({
  String symbol = 'AAPL',
  String? name,
  String result = 'blocked',
  String blockReason = 'market_closed',
  double entryScore = 74,
  double quantScore = 70,
  double quantBuyScore = 70,
  double quantSellScore = 16,
  double? aiBuyScore,
  double? aiSellScore,
  double? buyScore,
  double? sellScore,
  int? entryPenalty,
  bool hardBlockNewBuy = false,
  bool? gptUsed,
  String? gptAnalysisStatus,
  String? gptAnalysisReason,
  String? gptReason,
  String? aiReason,
  String? gptActionHint,
}) {
  final candidate = _realisticCandidatePayload(
    symbol: symbol,
    name: name,
    result: result,
    blockReason: blockReason,
    entryScore: entryScore,
    quantScore: quantScore,
    quantBuyScore: quantBuyScore,
    quantSellScore: quantSellScore,
    aiBuyScore: aiBuyScore,
    aiSellScore: aiSellScore,
    buyScore: buyScore,
    sellScore: sellScore,
    entryPenalty: entryPenalty,
    hardBlockNewBuy: hardBlockNewBuy,
    gptUsed: gptUsed,
    gptAnalysisStatus: gptAnalysisStatus,
    gptAnalysisReason: gptAnalysisReason,
    gptReason: gptReason,
    aiReason: aiReason,
    gptActionHint: gptActionHint,
  );

  return {
    'configured_symbol_count': 2,
    'analyzed_symbol_count': 2,
    'quant_candidates_count': 1,
    'researched_candidates_count': 1,
    'best_score': entryScore.toStringAsFixed(0),
    'should_trade': false,
    'final_entry_ready': false,
    'final_action_hint': 'watch',
    'result': result,
    'reason': blockReason,
    'order_id': null,
    'final_best_candidate': candidate,
    'final_ranked_candidates': [candidate],
    'operator_summary': _operatorSummaryPayload(candidate),
  };
}

Map<String, dynamic> _operatorSummaryPayload(Map<String, dynamic> candidate) {
  return {
    'mode': 'kis_watchlist_gpt_operator_summary',
    'preview_only': true,
    'trading_enabled': false,
    'real_order_submitted': false,
    'broker_submit_called': false,
    'manual_submit_called': false,
    'completed_gpt_count': 1,
    'not_run_count': 45,
    'failed_count': 0,
    'top_gpt_candidates': [
      {
        'rank': 1,
        'symbol': candidate['symbol'],
        'name': candidate['company_name'] ?? candidate['name'],
        'gpt_analysis_status': candidate['gpt_analysis_status'] ?? 'completed',
        'gpt_used': candidate['gpt_used'] ?? true,
        'quant_buy_score': candidate['quant_buy_score'],
        'quant_sell_score': candidate['quant_sell_score'],
        'ai_buy_score': candidate['ai_buy_score'],
        'ai_sell_score': candidate['ai_sell_score'],
        'final_buy_score': candidate['final_buy_score'],
        'final_sell_score': candidate['final_sell_score'],
        'confidence': candidate['confidence'],
        'action_hint': candidate['action_hint'],
        'main_risk_flags': candidate['risk_flags'] ?? ['preview_only'],
        'short_reason': candidate['reason'],
      },
    ],
    'best_candidate': {
      'rank': 1,
      'symbol': candidate['symbol'],
      'name': candidate['company_name'] ?? candidate['name'],
      'gpt_analysis_status': candidate['gpt_analysis_status'] ?? 'completed',
      'gpt_used': candidate['gpt_used'] ?? true,
      'quant_buy_score': candidate['quant_buy_score'],
      'quant_sell_score': candidate['quant_sell_score'],
      'ai_buy_score': candidate['ai_buy_score'],
      'ai_sell_score': candidate['ai_sell_score'],
      'final_buy_score': candidate['final_buy_score'],
      'final_sell_score': candidate['final_sell_score'],
      'confidence': candidate['confidence'],
      'action_hint': candidate['action_hint'],
      'main_risk_flags': candidate['risk_flags'] ?? ['preview_only'],
      'short_reason': candidate['reason'],
    },
    'top_risk_flags': candidate['risk_flags'] ?? ['preview_only'],
    'top_gating_notes': candidate['gating_notes'] ?? ['kr_trading_disabled'],
    'conservative_decision_summary':
        '${candidate['symbol']} is the current preview leader after GPT enrichment; this is advisory-only.',
    'next_manual_action_hint': 'review_top_gpt_candidates_in_trading_tab',
  };
}

Map<String, dynamic> _multiCandidateWatchlistPayload() {
  final candidates = [
    _realisticCandidatePayload(
      symbol: 'NVDA',
      blockReason: 'score_threshold_not_met',
      entryScore: 64,
      quantScore: 63,
      aiBuyScore: 67,
      aiSellScore: 20,
    ),
    _realisticCandidatePayload(
      symbol: 'AAPL',
      blockReason: 'score_threshold_not_met',
      entryScore: 61,
      quantScore: 60,
      aiBuyScore: 65,
      aiSellScore: 21,
    ),
    _realisticCandidatePayload(
      symbol: 'MSFT',
      blockReason: 'score_threshold_not_met',
      entryScore: 59,
      quantScore: 58,
      aiBuyScore: 60,
      aiSellScore: 24,
    ),
  ];

  return {
    'configured_symbol_count': 50,
    'analyzed_symbol_count': 50,
    'quant_candidates_count': 3,
    'researched_candidates_count': 3,
    'best_score': 64,
    'should_trade': false,
    'result': 'skipped',
    'reason': 'score_threshold_not_met',
    'final_best_candidate': candidates.first,
    'final_ranked_candidates': candidates,
  };
}

Map<String, dynamic> _kisPreviewPayload() {
  final candidate = {
    'symbol': '005930',
    'name': _samsungName,
    'market': 'KOSPI',
    'score': 52,
    'final_entry_score': 52,
    'final_buy_score': 52,
    'final_sell_score': 18,
    'quant_score': 55,
    'quant_buy_score': 54,
    'quant_sell_score': 14,
    'ai_buy_score': 37,
    'ai_sell_score': 9,
    'confidence': 0.69,
    'gpt_reason': 'KR preview advisory reason',
    'gpt_used': true,
    'gpt_analysis_status': 'completed',
    'operator_summary':
        '005930 remains hold in KIS preview. GPT status=completed; final_buy_score=52.00; blocker=kr_trading_disabled.',
    'why_hold':
        'KIS watchlist preview is advisory-only and KR trading is disabled.',
    'why_not_buy': ['preview_only', 'kr_trading_disabled'],
    'next_manual_action_hint':
        'Open Trading, run KIS Analyze & Buy, validate manually, then confirm live only if all safety gates pass.',
    'block_reason': 'kr_trading_disabled',
    'block_reasons': ['kr_trading_disabled'],
    'risk_flags': ['preview_only'],
    'gating_notes': ['NO DIRECT ORDER SUBMIT'],
    'preview_only': true,
    'trading_enabled': false,
    'real_order_submitted': false,
    'action_hint': 'watch',
    'entry_ready': false,
  };

  return {
    'configured_symbol_count': 1,
    'analyzed_symbol_count': 1,
    'quant_candidates_count': 1,
    'researched_candidates_count': 1,
    'result': 'preview_only',
    'reason': 'kr_trading_disabled',
    'final_best_candidate': candidate,
    'final_ranked_candidates': [candidate],
    'operator_summary': _operatorSummaryPayload(candidate),
  };
}

Map<String, dynamic> _noCandidateWatchlistPayload() {
  return {
    'configured_symbol_count': 2,
    'analyzed_symbol_count': 2,
    'quant_candidates_count': 0,
    'researched_candidates_count': 0,
    'best_score': null,
    'should_trade': false,
    'final_entry_ready': false,
    'final_action_hint': 'watch',
    'result': 'skipped',
    'reason': 'all_candidates_blocked',
    'trigger_block_reason': 'all_candidates_blocked',
    'order_id': null,
    'final_best_candidate': null,
    'final_ranked_candidates': [],
  };
}

OrderValidationResult _orderValidation({
  String symbol = '005930',
  String side = 'buy',
  int qty = 1,
  bool validated = true,
  bool submitAllowed = true,
  String? validationExpiresAt,
  List<String> blockReasons = const [],
  List<String> warnings = const [],
  List<String> riskFlags = const [],
  List<String> gatingNotes = const [],
}) {
  return OrderValidationResult(
    provider: 'kis',
    market: 'KR',
    environment: 'prod',
    dryRun: true,
    validatedForSubmission: validated,
    canSubmitLater: validated,
    symbol: symbol,
    side: side,
    qty: qty,
    orderType: 'market',
    currentPrice: 72000,
    estimatedAmount: 72000,
    availableCash: 1000000,
    heldQty: side == 'sell' ? 3 : null,
    warnings: warnings,
    blockReasons: blockReasons,
    marketSession: const MarketSessionStatus(
      market: 'KR',
      timezone: 'Asia/Seoul',
      isMarketOpen: true,
      isEntryAllowedNow: true,
      isNearClose: false,
      noNewEntryAfter: '15:00',
    ),
    orderPreview: OrderPreview(
      accountNoMasked: '12****78',
      productCode: '01',
      symbol: symbol,
      side: side,
      qty: qty,
      orderType: 'market',
      kisTrIdPreview: side == 'sell' ? 'TTTC0801U' : 'TTTC0802U',
      payloadPreview: {'CANO': '12****78', 'PDNO': symbol},
    ),
    companyName: 'Samsung Electronics',
    estimatedPrice: 72000,
    estimatedNotional: 72000,
    runtimeDryRun: false,
    killSwitch: false,
    kisEnabled: true,
    kisRealOrderEnabled: true,
    marketOpen: true,
    entryAllowedNow: true,
    noNewEntryAfter: '15:00',
    currentOperationMode: 'manual_live_trading',
    maxOrderNotionalPct: 0.03,
    dailyLiveOrderRemaining: 3,
    validatedAt: DateTime.now().toUtc().toIso8601String(),
    validationExpiresAt: validationExpiresAt,
    warningLevel: submitAllowed ? 'safe' : 'blocked',
    riskFlags: riskFlags,
    gatingNotes: gatingNotes,
    submitAllowed: submitAllowed,
    confirmLiveRequired: true,
    manualOnly: true,
  );
}

KisManualOrderResult _kisOrder({
  required int orderId,
  required String status,
  String? kisOdno = '0001234567',
  String createdAt = '2026-05-08T00:00:00',
  String symbol = '005930',
  String side = 'buy',
  double qty = 3,
  String? companyName,
}) {
  final internalStatus = status.toUpperCase();
  return KisManualOrderResult.fromJson({
    'order_id': orderId,
    'broker': 'kis',
    'market': 'KR',
    'symbol': symbol,
    'company_name': companyName,
    'side': side,
    'order_type': 'market',
    'requested_qty': qty,
    'filled_qty': internalStatus == 'FILLED' ? qty : 0,
    'remaining_qty': internalStatus == 'FILLED' ? 0 : qty,
    'avg_fill_price': internalStatus == 'FILLED' ? 72000 : null,
    'kis_odno': kisOdno,
    'internal_status': internalStatus,
    'broker_order_status': internalStatus == 'CANCELED'
        ? 'CANCELED'
        : internalStatus == 'FILLED'
            ? 'filled'
            : 'submitted',
    'created_at': createdAt,
    'submitted_at': '2026-05-08T00:01:00',
    'filled_at': internalStatus == 'FILLED' ? '2026-05-08T00:03:00' : null,
    'canceled_at': internalStatus == 'CANCELED' ? '2026-05-08T00:03:00' : null,
    'last_synced_at': '2026-05-08T00:02:00',
    'sync_error': null,
    'is_syncable': const {
      'SUBMITTED',
      'ACCEPTED',
      'PARTIALLY_FILLED',
      'UNKNOWN_STALE',
      'SYNC_FAILED',
    }.contains(internalStatus),
    'is_terminal': const {
      'FILLED',
      'REJECTED',
      'REJECTED_BY_SAFETY_GATE',
      'CANCELED',
      'FAILED',
    }.contains(internalStatus),
  });
}
