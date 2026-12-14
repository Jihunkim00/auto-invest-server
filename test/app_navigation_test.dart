import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:auto_invest_dashboard/app.dart';
import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:auto_invest_dashboard/features/dashboard/dashboard_controller.dart';
import 'package:auto_invest_dashboard/models/portfolio_summary.dart';

void main() {
  testWidgets('user shell exposes Home, AI, and Assets only', (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false);

    await tester.pumpWidget(
      MaterialApp(home: AutoInvestApp(controller: controller)),
    );
    await tester.pumpAndSettle();

    final destinations = tester
        .widgetList<NavigationDestination>(
          find.byType(NavigationDestination),
        )
        .toList();
    expect(
      destinations.map((destination) => destination.label).toList(),
      [
        controller.strings.home,
        controller.strings.aiAssistant,
        controller.strings.assets,
      ],
    );

    expect(find.text('AI 도우미'), findsOneWidget);
    expect(find.text('자산'), findsWidgets);
    expect(find.byKey(const ValueKey('home-open-admin')), findsOneWidget);
    expect(find.text('Watchlist'), findsNothing);
    expect(find.text('Manual'), findsNothing);
  });

  testWidgets('AI and Assets tabs render their user-facing entry points',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false);

    await tester.pumpWidget(
      MaterialApp(home: AutoInvestApp(controller: controller)),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('AI 도우미'));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('ai-v2-welcome-card')), findsOneWidget);
    expect(find.byKey(const ValueKey('ai-quick-종목 분석')), findsOneWidget);

    await tester.tap(find.byIcon(Icons.account_balance_wallet_outlined));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('assets-summary-card')), findsOneWidget);
    expect(find.byKey(const ValueKey('assets-open-admin')), findsNothing);
  });

  testWidgets('Assets does not show zero for unavailable KIS holdings',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false)
      ..selectedProvider = SelectedProvider.kis
      ..krPortfolioSummary = PortfolioSummary.empty(
        currency: 'KRW',
        cashKnown: false,
        balanceUnavailable: true,
        positionsUnavailable: true,
        openOrdersUnavailable: true,
      );

    await tester.pumpWidget(
      MaterialApp(home: AutoInvestApp(controller: controller)),
    );
    await tester.tap(find.byKey(const ValueKey('home-open-assets')));
    await tester.pumpAndSettle();

    expect(find.text('보유 종목을 조회할 수 없습니다.'), findsOneWidget);
    expect(find.text('보유 종목 없음'), findsNothing);
    expect(find.text('₩0'), findsNothing);
    expect(
        find.byKey(const ValueKey('assets-snapshot-warning')), findsOneWidget);
  });

  testWidgets('Admin keeps legacy operational screens accessible',
      (tester) async {
    final controller = DashboardController(ApiClient(), autoload: false);

    await tester.pumpWidget(
      MaterialApp(home: AutoInvestApp(controller: controller)),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('home-open-admin')));
    await tester.pumpAndSettle();

    expect(find.text('관리자 도구'), findsOneWidget);
    expect(find.byKey(const ValueKey('admin-open-test4')), findsNothing);
    for (final key in ['admin-open-settings', 'admin-advanced-tools']) {
      final entry = find.byKey(ValueKey(key));
      await tester.scrollUntilVisible(entry, 350,
          scrollable: find.byType(Scrollable).last);
      expect(entry, findsOneWidget);
    }
    await tester.tap(find.byKey(const ValueKey('admin-advanced-tools')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('admin-open-test4')), findsOneWidget);
    expect(find.byKey(const ValueKey('admin-open-logs')), findsOneWidget);
    expect(find.byKey(const ValueKey('admin-open-decision-review')),
        findsOneWidget);
  });
}
