import 'package:flutter/material.dart';

import '../../core/widgets/responsive_layout.dart';
import '../analysis/analysis_screen.dart';
import '../dashboard/dashboard_controller.dart';
import '../dashboard/manual_order_screen.dart';
import '../dashboard/test_lab_screen.dart';
import '../dashboard/watchlist_screen.dart';
import '../dashboard/widgets/broker_context_controls.dart';
import '../logs/logs_screen.dart';
import '../settings/settings_screen.dart';
import 'admin_operation_screens.dart';
import 'admin_research_diagnostics.dart';
import 'admin_user_management_panel.dart';

class AdminScreen extends StatelessWidget {
  const AdminScreen(
      {super.key, required this.controller, this.onLogout, this.accountName});
  final DashboardController controller;
  final Future<void> Function()? onLogout;
  final String? accountName;

  void _open(BuildContext context, String title, Widget screen) {
    if (controller.isRegularUserSession) return;
    Navigator.of(context).push(MaterialPageRoute<void>(
        builder: (_) =>
            Scaffold(appBar: AppBar(title: Text(title)), body: screen)));
  }

  void _openOrder(BuildContext context, String side) {
    if (controller.isRegularUserSession) return;
    controller.setOrderTicketSide(side);
    controller.setKisLiveConfirmation(false);
    controller.setKisGuardedRunConfirmation(false);
    _open(
        context,
        controller.strings.isKorean
            ? (side == 'sell' ? '단일 종목 매도' : '단일 종목 매수')
            : (side == 'sell' ? 'Manual sell' : 'Manual buy'),
        AdminOperationScreen(
            controller: controller, operation: AdminOperation.manualOrder));
  }

  Widget _item(BuildContext context, String key, IconData icon, String title,
      Widget screen,
      {String? subtitle}) {
    return _AdminItem(
        key: ValueKey(key),
        icon: icon,
        title: title,
        subtitle: subtitle,
        onTap: () => _open(context, title, screen));
  }

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: controller,
      builder: (context, _) {
        final ko = controller.strings.isKorean;
        String label(String korean, String english) => ko ? korean : english;
        return Scaffold(
          appBar: AppBar(title: Text(label('관리자 도구', 'Administration'))),
          body: controller.isRegularUserSession
              ? Center(
                  child: Text(label(
                      '관리자 권한이 필요합니다.', 'Administrator access required.')))
              : LayoutBuilder(builder: (context, constraints) {
                  final size = ViewportSize.fromWidth(constraints.maxWidth);
                  return Align(
                    alignment: Alignment.topCenter,
                    child: ConstrainedBox(
                      constraints: BoxConstraints(
                          maxWidth:
                              size.isDesktop ? size.dashboardMaxWidth : 1040),
                      child: ListView(
                          padding: const EdgeInsets.all(16),
                          children: [
                            GlobalBrokerSelector(controller: controller),
                            const SizedBox(height: 12),
                            ResponsiveColumns(
                              key: const ValueKey('admin-operation-groups'),
                              columns: size == ViewportSize.wideDesktop
                                  ? 3
                                  : size.isDesktop
                                      ? 2
                                      : 1,
                              children: [
                                _AdminGroup(
                                    title: label('시스템 운영', 'System operations'),
                                    items: [
                                      _item(
                                          context,
                                          'admin-open-settings',
                                          Icons.settings_outlined,
                                          label('안전 제어 및 운영 설정',
                                              'Safety and operation settings'),
                                          SettingsScreen(
                                              controller: controller,
                                              onLogout: onLogout,
                                              accountName: accountName)),
                                      _item(
                                          context,
                                          'admin-open-orders',
                                          Icons.receipt_long_outlined,
                                          label('KIS 주문 관리',
                                              'KIS order management'),
                                          AdminOperationScreen(
                                              controller: controller,
                                              operation: AdminOperation.orders),
                                          subtitle: label('주문 상태, 동기화, 취소',
                                              'Order status, reconciliation and cancellation')),
                                      _item(
                                          context,
                                          'admin-open-portfolio',
                                          Icons.monitor_heart_outlined,
                                          label('계좌 운영 점검',
                                              'Account operations review'),
                                          AdminOperationScreen(
                                              controller: controller,
                                              operation:
                                                  AdminOperation.account),
                                          subtitle: label('보유 종목 관리 및 점검',
                                              'Position review and diagnostics')),
                                    ]),
                                _AdminGroup(
                                    title: label(
                                        '사용자 및 계좌 관리', 'Users and accounts'),
                                    items: [
                                      _item(
                                          context,
                                          'admin-open-accounts',
                                          Icons.manage_accounts_outlined,
                                          label('사용자 권한 및 계좌 한도',
                                              'User authorization and account limits'),
                                          ListView(
                                              padding: const EdgeInsets.all(16),
                                              children: [
                                                AdminUserManagementPanel(
                                                    apiClient:
                                                        controller.apiClient),
                                              ])),
                                    ]),
                                _AdminGroup(
                                    title: label('수동 거래', 'Manual trading'),
                                    items: [
                                      _item(
                                          context,
                                          'admin-open-analysis',
                                          Icons.analytics_outlined,
                                          label('단일 종목 분석',
                                              'Single-symbol analysis'),
                                          AdminSingleSymbolAnalysisScreen(
                                              controller: controller)),
                                      _AdminItem(
                                          key: const ValueKey(
                                              'admin-open-manual-trading'),
                                          icon: Icons.add_shopping_cart,
                                          title: label('단일 종목 매수',
                                              'Buy a single symbol'),
                                          subtitle: label(
                                              'KIS 실거래 · 검증과 최종 확인 필요',
                                              'KIS live · validation and confirmation required'),
                                          onTap: () =>
                                              _openOrder(context, 'buy')),
                                      _AdminItem(
                                          key: const ValueKey(
                                              'admin-open-manual-sell'),
                                          icon: Icons.sell_outlined,
                                          title: label('단일 종목 매도',
                                              'Sell a single symbol'),
                                          subtitle: label(
                                              'KIS 실거래 · 보유 수량 검증과 최종 확인 필요',
                                              'KIS live · holdings validation and confirmation required'),
                                          onTap: () =>
                                              _openOrder(context, 'sell')),
                                    ]),
                              ],
                            ),
                            const SizedBox(height: 12),
                            Card(
                                child: ExpansionTile(
                              key: const ValueKey('admin-advanced-tools'),
                              leading: const Icon(Icons.bug_report_outlined),
                              title: Text(label('연구 및 API 진단',
                                  'Research and API diagnostics')),
                              children: [
                                _item(
                                    context,
                                    'admin-open-request-diagnostics',
                                    Icons.insights_outlined,
                                    label('KIS 요청 및 GPT 연구 상태',
                                        'KIS requests and GPT research'),
                                    AdminResearchDiagnostics(
                                        controller: controller)),
                                _item(
                                    context,
                                    'admin-open-logs',
                                    Icons.monitor_heart_outlined,
                                    label('운영 로그 및 준비 상태',
                                        'Operations logs and readiness'),
                                    LogsScreen(controller: controller)),
                                _item(
                                    context,
                                    'admin-open-watchlist',
                                    Icons.manage_search,
                                    label('관심종목 분석', 'Watchlist analysis'),
                                    WatchlistScreen(
                                        controller: controller,
                                        onOpenManualOrder: () => _open(
                                            context,
                                            label('수동 주문', 'Manual order'),
                                            TradingScreen(
                                                controller: controller)))),
                                _item(
                                    context,
                                    'admin-open-decision-review',
                                    Icons.rule_outlined,
                                    label('후보 분석 상세', 'Candidate analysis'),
                                    AnalysisScreen(
                                        controller: controller,
                                        onOpenManualOrder: () => _open(
                                            context,
                                            label('수동 주문', 'Manual order'),
                                            TradingScreen(
                                                controller: controller)),
                                        onOpenDashboard: () =>
                                            Navigator.of(context).pop())),
                                _item(
                                    context,
                                    'admin-open-test4',
                                    Icons.tune,
                                    label('KIS 자동매매 고급 도구',
                                        'Advanced KIS automation tools'),
                                    TestLabScreen(controller: controller)),
                              ],
                            )),
                          ]),
                    ),
                  );
                }),
        );
      },
    );
  }
}

class _AdminGroup extends StatelessWidget {
  const _AdminGroup({required this.title, required this.items});
  final String title;
  final List<Widget> items;

  @override
  Widget build(BuildContext context) {
    return Card(
        margin: const EdgeInsets.only(bottom: 14),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(12, 12, 12, 8),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(title,
                style: const TextStyle(
                    color: Colors.lightBlueAccent,
                    fontWeight: FontWeight.w800)),
            const SizedBox(height: 6),
            ...items,
          ]),
        ));
  }
}

class _AdminItem extends StatelessWidget {
  const _AdminItem(
      {super.key,
      required this.icon,
      required this.title,
      required this.onTap,
      this.subtitle});
  final IconData icon;
  final String title;
  final String? subtitle;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return ListTile(
        leading: Icon(icon),
        title: Text(title),
        subtitle: subtitle == null ? null : Text(subtitle!),
        trailing: const Icon(Icons.chevron_right),
        onTap: onTap);
  }
}
