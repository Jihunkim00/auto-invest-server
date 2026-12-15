import 'package:auto_invest_dashboard/app.dart';
import 'package:auto_invest_dashboard/core/i18n/app_language.dart';
import 'package:auto_invest_dashboard/core/utils/kr_stock_catalog.dart';
import 'package:auto_invest_dashboard/features/dashboard/dashboard_controller.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/responsive_dashboard_fixture.dart';

Finder keyed(String key) => find.byKey(ValueKey(key));

Future<void> mountDashboard(
    WidgetTester tester, ResponsiveDashboardFixture fixture,
    {AppLanguage language = AppLanguage.english,
    Size size = const Size(1280, 720)}) async {
  await tester.runAsync(KrStockCatalog.shared.load);
  tester.view.devicePixelRatio = 1;
  tester.view.physicalSize = size;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(AutoInvestApp(
    authenticationEnabled: true,
    controller: DashboardController(fixture.api,
        autoload: false, initialLanguage: language),
  ));
  await tester.pumpAndSettle();
}

Future<void> resize(WidgetTester tester, Size size) async {
  tester.view.physicalSize = size;
  await tester.pumpAndSettle();
  expect(tester.takeException(), isNull);
}

void main() {
  testWidgets(
      'failed analysis takes precedence over HOLD and keeps its diagnostic code',
      (tester) async {
    final fixture = ResponsiveDashboardFixture(failedAnalysis: true);
    await mountDashboard(tester, fixture, size: const Size(1920, 1080));
    final timeline = keyed('home-daily-analysis-timeline');
    final status = keyed('home-timeline-result-13:30');
    expect(find.descendant(of: status, matching: find.text('Failed')),
        findsOneWidget);
    expect(
        find.descendant(of: status, matching: find.text('Hold')), findsNothing);
    expect(
        find.descendant(
            of: timeline, matching: find.textContaining('time limit')),
        findsOneWidget);
    expect(
        tester.getSize(timeline).width,
        greaterThan(
            tester.getSize(keyed('home-automation-profile-card')).width));
    await tester.tap(keyed('home-ai-slot-history'));
    await tester.pumpAndSettle();
    final details = keyed('home-ai-slot-card-13:30');
    expect(
        find.descendant(
            of: details,
            matching: find.textContaining('scheduler_task_timeout')),
        findsWidgets);
    expect(
        find.descendant(
            of: details, matching: find.textContaining('AI decision: HOLD')),
        findsNothing);
  });

  testWidgets(
      'admin viewport switches navigation and Home columns without requests',
      (tester) async {
    final fixture = ResponsiveDashboardFixture();
    const mobile = Size(390, 844);
    await mountDashboard(tester, fixture, size: mobile);
    expect(keyed('compact-navigation'), findsOneWidget);
    final compact = tester.getSize(keyed('home-simple-scroll-view'));
    final requestCount = fixture.requests.length;
    for (final size in [
      const Size(768, 1024),
      const Size(1023, 720),
      const Size(1024, 720),
      const Size(1280, 720),
      const Size(1366, 768),
      const Size(1920, 1080),
      const Size(2560, 1440),
      mobile,
    ]) {
      await resize(tester, size);
      final desktop = size.width >= 1024;
      expect(
          keyed('desktop-navigation'), desktop ? findsOneWidget : findsNothing);
      expect(
          keyed('compact-navigation'), desktop ? findsNothing : findsOneWidget);
      expect(keyed('home-emergency-stop'), findsOneWidget);
      if (desktop) {
        expect(keyed('desktop-admin'), findsOneWidget);
        expect(tester.getSize(keyed('home-operations-and-profile')).width,
            greaterThan(compact.width * 2));
        expect(
            tester.getTopLeft(keyed('home-automation-panel')).dx,
            lessThan(
                tester.getTopLeft(keyed('home-automation-profile-card')).dx));
        expect(
            find.descendant(
                of: keyed('desktop-context-bar'), matching: find.text('LIVE')),
            findsOneWidget);
      }
      expect(fixture.requests, hasLength(requestCount));
    }
  });

  testWidgets(
      'desktop allocation reconciles and holding rows sort without requests',
      (tester) async {
    final fixture = ResponsiveDashboardFixture();
    await mountDashboard(tester, fixture);
    final requestCount = fixture.requests.length;
    await tester.tap(keyed('home-open-assets'));
    await tester.pumpAndSettle();
    expect(keyed('assets-desktop-allocation'), findsOneWidget);
    expect(keyed('assets-desktop-holdings'), findsOneWidget);
    final pnlColumn = find.descendant(
        of: keyed('assets-desktop-holdings'),
        matching: find.text('Unrealized P/L'));
    await tester.ensureVisible(pnlColumn);
    await tester.pumpAndSettle();
    expect(pnlColumn.hitTestable(), findsOneWidget);
    await tester.tap(pnlColumn);
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(keyed('asset-holding-035420')).dy,
        lessThan(tester.getTopLeft(keyed('asset-holding-000660')).dy));
    expect(fixture.requests, hasLength(requestCount));
  });

  testWidgets(
      'regular user keeps selected broker and Assets across live resize',
      (tester) async {
    final fixture = ResponsiveDashboardFixture(role: 'user');
    await mountDashboard(tester, fixture, language: AppLanguage.korean);
    expect(keyed('desktop-admin'), findsNothing);
    expect(keyed('home-emergency-stop'), findsNothing);
    expect(keyed('desktop-settings'), findsOneWidget);
    await tester.tap(keyed('broker-option-alpaca'));
    await tester.pumpAndSettle();
    await tester.tap(keyed('home-open-assets'));
    await tester.pumpAndSettle();
    expect(keyed('assets-desktop-holdings'), findsOneWidget);
    expect(keyed('asset-holding-AAPL'), findsOneWidget);
    expect(
        tester
            .widget<ChoiceChip>(keyed('assets-holdings-tab'))
            .labelStyle
            ?.fontFamilyFallback,
        contains('Noto Sans KR'));
    final requestCount = fixture.requests.length;
    await resize(tester, const Size(390, 844));
    expect(keyed('assets-desktop-holdings'), findsNothing);
    expect(keyed('asset-holding-AAPL'), findsOneWidget);
    await resize(tester, const Size(1920, 1080));
    expect(keyed('assets-desktop-holdings'), findsOneWidget);
    expect(keyed('asset-holding-AAPL'), findsOneWidget);
    expect(
        find.descendant(
            of: keyed('desktop-context-bar'), matching: find.text('PAPER')),
        findsOneWidget);
    expect(fixture.requests, hasLength(requestCount));
    expect(
        fixture.requests.where((s) =>
            s.contains('/kis/account/') ||
            s == 'GET /account' ||
            s.contains('/portfolio/summary')),
        isEmpty);
  });

  testWidgets(
      'holds stale financial values as unknown and keeps transactions on demand',
      (tester) async {
    final fixture = ResponsiveDashboardFixture(stale: true);
    await mountDashboard(tester, fixture);
    await tester.tap(keyed('home-open-assets'));
    await tester.pumpAndSettle();
    expect(keyed('assets-snapshot-warning'), findsOneWidget);
    expect(keyed('assets-desktop-allocation'), findsNothing);
    expect(
        find.descendant(
            of: keyed('assets-total-value'), matching: find.text('Unknown')),
        findsOneWidget);
    expect(
        find.descendant(
            of: keyed('assets-total-value'), matching: find.text('₩0')),
        findsNothing);
    int executionReads() =>
        fixture.requests.where((s) => s.endsWith('/executions')).length;
    expect(executionReads(), 0);
    await tester.tap(keyed('assets-transactions-tab'));
    await tester.pumpAndSettle();
    expect(executionReads(), 1);
    expect(keyed('assets-completed-fills'), findsOneWidget);
    await resize(tester, const Size(768, 1024));
    await resize(tester, const Size(1366, 768));
    expect(executionReads(), 1);
  });

  testWidgets(
      'admin settings categories and safety survive the compact transition',
      (tester) async {
    final fixture = ResponsiveDashboardFixture();
    await mountDashboard(tester, fixture);
    await tester.tap(keyed('desktop-settings'));
    await tester.pumpAndSettle();
    final categories = keyed('settings-desktop-categories');
    expect(categories, findsOneWidget);
    expect(find.text('Kill switch'), findsOneWidget);
    await tester.tap(find.descendant(
        of: categories, matching: find.text('Risk management')));
    await tester.pumpAndSettle();
    await tester.tap(keyed('settings-risk-management'));
    await tester.pumpAndSettle();
    await resize(tester, const Size(390, 844));
    expect(categories, findsNothing);
    expect(keyed('settings-risk-management'), findsOneWidget);
    expect(fixture.requests.where((request) => !request.startsWith('GET ')),
        isEmpty);
  });

  testWidgets('AI draft and authorized manual panel stay mounted during resize',
      (tester) async {
    final fixture = ResponsiveDashboardFixture(role: 'user');
    await mountDashboard(tester, fixture, size: const Size(390, 844));
    await tester.tap(find.byType(NavigationDestination).at(1));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull,
        reason: 'opening AI at mobile width');
    final draft = find.descendant(
        of: keyed('ai-conversation'), matching: find.byType(TextField));
    await tester.enterText(draft, 'A draft question');
    expect(tester.takeException(), isNull,
        reason: 'entering a draft on mobile');
    final count = fixture.requests.length;
    await resize(tester, const Size(1366, 768));
    expect(find.text('A draft question'), findsOneWidget);
    expect(keyed('ai-user-manual-trading'), findsOneWidget);
    expect(fixture.requests, hasLength(count));
  });
}
