import 'package:flutter/material.dart';

import '../../core/i18n/app_strings.dart';
import '../../core/theme/app_theme.dart';
import '../../core/widgets/section_card.dart';
import '../../models/portfolio_summary.dart';
import '../../models/user_broker_account_snapshot.dart';
import '../dashboard/dashboard_controller.dart';
import '../dashboard/widgets/broker_context_controls.dart';
import '../dashboard/widgets/home_latest_ai_decision_card.dart';
import 'widgets/market_regime_gauge_card.dart';
import 'widgets/trade_history_card.dart';

/// User-facing Home surface. Advanced diagnostics and raw runtime controls stay
/// behind Admin; this screen only reports the effective operation state.
class HomeScreen extends StatelessWidget {
  const HomeScreen({
    super.key,
    required this.controller,
    this.onOpenAdmin,
    this.onOpenSettings,
    this.onOpenAutomationProfile,
    this.nowKst,
    this.readOnlyUser = false,
    this.userTradingMode = 'paper',
    this.userTradingModeLoading = false,
    this.onUserModeChanged,
  });

  final DashboardController controller;
  final VoidCallback? onOpenAdmin;
  final VoidCallback? onOpenSettings;
  final VoidCallback? onOpenAutomationProfile;
  final DateTime Function()? nowKst;
  final bool readOnlyUser;
  final String userTradingMode;
  final bool userTradingModeLoading;
  final Future<void> Function(String mode)? onUserModeChanged;

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: controller,
      builder: (context, _) {
        final userSnapshot = readOnlyUser
            ? controller.userBrokerAccountFor(controller.selectedProvider)
            : null;
        final userSummary = readOnlyUser
            ? controller.userPortfolioSummaryFor(controller.selectedProvider)
            : null;
        final userBrokerConfigured = !readOnlyUser ||
            controller.userBrokerCredentials.any(
              (credential) =>
                  credential.configured &&
                  credential.provider.trim().toLowerCase() ==
                      controller.selectedProviderCode,
            );
        final userState = controller
            .userBrokerAccountLoadStateFor(controller.selectedProvider);
        final userLoading = readOnlyUser &&
            (controller.userHomeContextLoading ||
                controller.userBrokerAccountsLoading ||
                controller
                    .userBrokerAccountLoadingFor(controller.selectedProvider));
        final userError = readOnlyUser
            ? controller.userBrokerAccountErrorFor(controller.selectedProvider)
            : null;
        return SafeArea(
          child: RefreshIndicator(
            onRefresh: () async {
              await Future.wait([
                controller.loadTradeFills(force: true),
                if (readOnlyUser) ...[
                  controller.refreshUserBrokerAccounts(),
                  controller.loadUserHomeRecentActivity(),
                  if (controller.isKisSelected)
                    controller.loadMarketRegime(silent: true),
                ] else
                  controller.load(),
              ]);
            },
            child: ListView(
              key: const ValueKey('home-simple-scroll-view'),
              padding: const EdgeInsets.all(AppTheme.pagePadding),
              children: [
                _HomeHeader(
                  controller: controller,
                  onOpenAdmin: onOpenAdmin,
                  onOpenSettings: onOpenSettings,
                ),
                const SizedBox(height: 16),
                _AccountConnectionCard(
                  controller: controller,
                  readOnlyUser: readOnlyUser,
                  userSnapshot: userSnapshot,
                  userLoading: userLoading,
                  userError: userError,
                  userState: userState,
                  userBrokerConfigured: userBrokerConfigured,
                  onOpenSettings: readOnlyUser ? onOpenSettings : null,
                ),
                const SizedBox(height: 12),
                _OperationModeCard(
                  controller: controller,
                  userMode: readOnlyUser ? userTradingMode : null,
                  userLoading: readOnlyUser ? userTradingModeLoading : false,
                  onUserModeChanged: readOnlyUser ? onUserModeChanged : null,
                ),
                const SizedBox(height: 12),
                _AutomationProfileCard(
                  controller: controller,
                  onOpen: onOpenAutomationProfile,
                ),
                const SizedBox(height: 12),
                _PortfolioCard(
                  controller: controller,
                  summaryOverride: userSummary,
                  readOnlyUser: readOnlyUser,
                  providerOverride: userSnapshot == null
                      ? null
                      : userSnapshot.provider.trim().toLowerCase() == 'kis'
                          ? SelectedProvider.kis
                          : SelectedProvider.alpaca,
                  loadingOverride: userLoading,
                  userError: userError,
                ),
                const SizedBox(height: 12),
                _PositionsCard(
                  key: ValueKey('positions-${controller.tradeFillContextKey}'),
                  controller: controller,
                  summaryOverride: userSummary,
                  readOnlyUser: readOnlyUser,
                  loadingOverride: userLoading,
                  userError: userError,
                ),
                const SizedBox(height: 12),
                TradeHistoryCard(
                  key: ValueKey('history-${controller.tradeFillContextKey}'),
                  controller: controller,
                ),
                if (controller.isKisSelected) ...[
                  const SizedBox(height: 12),
                  MarketRegimeGaugeCard(
                    regime: controller.marketRegime,
                    loading: controller.marketRegimeLoading,
                    error: controller.marketRegimeError,
                  ),
                ],
                const SizedBox(height: 12),
                _DecisionCard(
                    controller: controller,
                    nowKst: nowKst,
                    userScoped: readOnlyUser),
                if (controller.error != null) ...[
                  const SizedBox(height: 12),
                  _InlineNotice(
                    message: controller.error!,
                    color: AppTheme.warning,
                  ),
                ],
              ],
            ),
          ),
        );
      },
    );
  }
}

class _HomeHeader extends StatelessWidget {
  const _HomeHeader({
    required this.controller,
    required this.onOpenAdmin,
    required this.onOpenSettings,
  });

  final DashboardController controller;
  final VoidCallback? onOpenAdmin;
  final VoidCallback? onOpenSettings;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    return LayoutBuilder(
      builder: (context, constraints) {
        final controls = Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            GlobalBrokerSelector(controller: controller),
            if (onOpenSettings != null) ...[
              const SizedBox(width: 8),
              IconButton(
                key: const ValueKey('home-open-settings'),
                tooltip: '\uC124\uC815',
                onPressed: onOpenSettings,
                icon: const Icon(Icons.settings_outlined),
              ),
            ],
            if (onOpenAdmin != null) ...[
              const SizedBox(width: 8),
              IconButton(
                key: const ValueKey('home-open-admin'),
                tooltip: strings.adminTooltip,
                onPressed: onOpenAdmin,
                icon: const Icon(Icons.admin_panel_settings_outlined),
              ),
            ],
          ],
        );
        final title = Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              strings.home,
              style: Theme.of(context).textTheme.headlineMedium,
            ),
            const SizedBox(height: 4),
            Text(
              controller.isKisSelected
                  ? strings.homeKisSubtitle
                  : strings.homeAlpacaSubtitle,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                    color: Colors.white70,
                  ),
            ),
          ],
        );
        if (constraints.maxWidth < 650) {
          return Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [title, const SizedBox(height: 10), controls],
          );
        }
        return Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [Expanded(child: title), controls],
        );
      },
    );
  }
}

class _AccountConnectionCard extends StatelessWidget {
  const _AccountConnectionCard({
    required this.controller,
    this.readOnlyUser = false,
    this.userSnapshot,
    this.userLoading = false,
    this.userError,
    this.userState = UserBrokerAccountLoadState.idle,
    this.userBrokerConfigured = true,
    this.onOpenSettings,
  });

  final DashboardController controller;
  final bool readOnlyUser;
  final UserBrokerAccountSnapshot? userSnapshot;
  final bool userLoading;
  final String? userError;
  final UserBrokerAccountLoadState userState;
  final bool userBrokerConfigured;
  final VoidCallback? onOpenSettings;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final broker = readOnlyUser
        ? (userSnapshot?.provider.trim().toLowerCase() ??
                    controller.selectedProviderCode) ==
                'kis'
            ? 'KIS'
            : 'Alpaca'
        : controller.selectedProvider == SelectedProvider.kis
            ? strings.kisBroker
            : strings.alpacaBroker;
    final notConfigured = readOnlyUser &&
        !userLoading &&
        !userBrokerConfigured &&
        (userError == null || userError == 'broker_credentials_not_configured');
    final retrying = readOnlyUser &&
        userState == UserBrokerAccountLoadState.transientRetrying;
    final failed = readOnlyUser
        ? !notConfigured &&
            !userLoading &&
            !retrying &&
            userError != null &&
            userSnapshot == null
        : controller.portfolioLoadError != null ||
            (!controller.portfolioLoaded &&
                controller.selectedPortfolioUnavailable) ||
            (controller.selectedPortfolioSummary.balanceUnavailable &&
                controller.selectedPortfolioSummary.positionsUnavailable);
    final loading = readOnlyUser
        ? userLoading || userState == UserBrokerAccountLoadState.loading
        : !failed && !controller.portfolioLoaded;
    final connected = readOnlyUser
        ? userSnapshot?.connected == true
        : controller.portfolioLoaded && !failed;
    final staleAt = readOnlyUser
        ? userSnapshot?.isStale == true
            ? userSnapshot?.fetchedAt
            : null
        : controller.selectedPortfolioSummary.staleAccountSnapshotAt;
    final color = notConfigured
        ? Colors.white54
        : failed || retrying || staleAt != null
            ? AppTheme.warning
            : loading
                ? AppTheme.primaryAccent
                : AppTheme.positive;
    final label = staleAt != null && !failed
        ? '이전 계좌 정보 · 마지막 성공 조회 ${staleAt.toLocal().toString().split('.').first}'
        : notConfigured
            ? '계좌 미설정'
            : failed
                ? readOnlyUser
                    ? '\uC5F0\uACB0 \uC624\uB958'
                    : strings.connectionError
                : retrying
                    ? '\uC77C\uC2DC \uC624\uB958, \uB2E4\uC2DC \uC2DC\uB3C4 \uC911'
                    : loading
                        ? readOnlyUser
                            ? '\uC5F0\uACB0 \uC0C1\uD0DC \uD655\uC778 \uC911\u2026'
                            : strings.connectionLoading(broker)
                        : readOnlyUser
                            ? userState == UserBrokerAccountLoadState.loaded
                                ? connected
                                    ? '\uC5F0\uACB0\uB428'
                                    : '\uACC4\uC88C \uC815\uBCF4 \uB85C\uB4DC \uC644\uB8CC'
                                : '\uC870\uD68C \uC0C1\uD0DC \uD655\uC778 \uC911\u2026'
                            : strings.connectionSuccess(broker);
    final icon = notConfigured
        ? Icons.link_off
        : failed
            ? Icons.error_outline
            : retrying || loading
                ? Icons.sync
                : Icons.check_circle_outline;

    return SectionCard(
      key: const ValueKey('home-account-connection-status'),
      padding: const EdgeInsets.all(14),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(icon, color: color, size: 22),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  label,
                  key: ValueKey('home-account-state-${userState.name}'),
                  style: TextStyle(color: color, fontWeight: FontWeight.w800),
                ),
                const SizedBox(height: 3),
                Text(
                  notConfigured
                      ? '브로커 계좌가 연결되지 않았습니다. 계좌를 연결하면 자산을 조회할 수 있습니다.'
                      : failed
                          ? readOnlyUser
                              ? '\uACC4\uC88C \uC815\uBCF4 \uC870\uD68C\uC5D0 \uC2E4\uD328\uD588\uC2B5\uB2C8\uB2E4.'
                              : strings.connectionError
                          : retrying
                              ? '\uC7A0\uC2DC \uD6C4 \uACC4\uC88C \uC815\uBCF4\uB97C \uD55C \uBC88 \uB354 \uC870\uD68C\uD569\uB2C8\uB2E4.'
                              : readOnlyUser
                                  ? '\uACC4\uC88C \uC815\uBCF4\uB294 \uC870\uD68C \uC804\uC6A9\uC73C\uB85C \uD45C\uC2DC\uB429\uB2C8\uB2E4.'
                                  : strings.isKorean
                                      ? '브로커 계좌·자산 데이터를 성공적으로 조회해야 연결됨으로 표시됩니다.'
                                      : 'Connected means broker account and portfolio data was fetched successfully.',
                  style: const TextStyle(color: Colors.white60, height: 1.35),
                ),
                if (!readOnlyUser &&
                    !loading &&
                    !failed &&
                    staleAt == null &&
                    controller.portfolioLoadedAt != null) ...[
                  const SizedBox(height: 3),
                  Text(
                    strings
                        .updatedAt(_timeLabel(controller.portfolioLoadedAt!)),
                    style: const TextStyle(color: Colors.white54, fontSize: 12),
                  ),
                ],
              ],
            ),
          ),
          if (notConfigured && onOpenSettings != null)
            Padding(
              padding: const EdgeInsets.only(left: 8),
              child: OutlinedButton(
                key: const ValueKey('home-account-connect'),
                onPressed: onOpenSettings,
                child: const Text('계좌 연결'),
              ),
            )
          else if (failed && !readOnlyUser)
            Padding(
              padding: const EdgeInsets.only(left: 8),
              child: OutlinedButton(
                key: const ValueKey('home-account-connection-retry'),
                onPressed: controller.loading ? null : controller.load,
                child: Text(strings.retry),
              ),
            ),
        ],
      ),
    );
  }
}

class _AutomationProfileCard extends StatelessWidget {
  const _AutomationProfileCard({required this.controller, this.onOpen});

  final DashboardController controller;
  final VoidCallback? onOpen;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    return SectionCard(
      key: const ValueKey('home-automation-profile-card'),
      child: LayoutBuilder(
        builder: (context, constraints) {
          final narrow = constraints.maxWidth < 520;
          final content = Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Icon(Icons.tune_outlined, color: AppTheme.primaryAccent),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(strings.automationProfile,
                        style: Theme.of(context).textTheme.titleMedium),
                    const SizedBox(height: 4),
                    Text(strings.automationProfileDescription,
                        style: const TextStyle(
                            color: Colors.white70, height: 1.35)),
                  ],
                ),
              ),
              if (!narrow && onOpen != null) ...[
                const SizedBox(width: 12),
                OutlinedButton(
                  key: const ValueKey('home-open-automation-profile'),
                  onPressed: onOpen,
                  child: Text(strings.configure),
                ),
              ],
            ],
          );
          if (!narrow) return content;
          return Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              content,
              if (onOpen != null) ...[
                const SizedBox(height: 12),
                OutlinedButton(
                  key: const ValueKey('home-open-automation-profile'),
                  onPressed: onOpen,
                  child: Text(strings.configure),
                ),
              ],
            ],
          );
        },
      ),
    );
  }
}

class _OperationModeCard extends StatelessWidget {
  const _OperationModeCard({
    required this.controller,
    this.userMode,
    this.userLoading = false,
    this.onUserModeChanged,
  });

  final DashboardController controller;
  final String? userMode;
  final bool userLoading;
  final Future<void> Function(String mode)? onUserModeChanged;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final isUserMode = userMode != null;
    final mode = userMode ?? controller.settings.currentOperationMode;
    final color = isUserMode
        ? (mode == 'live' ? AppTheme.danger : AppTheme.positive)
        : _operationModeColor(mode);
    final loading =
        isUserMode ? userLoading : controller.kisAutomationSettingsLoading;

    return SectionCard(
      key: const ValueKey('home-operation-mode-card'),
      padding: EdgeInsets.zero,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          key: const ValueKey('home-operation-mode-selector'),
          borderRadius: BorderRadius.circular(16),
          onTap: loading ? null : () => _selectOperationMode(context),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Icon(Icons.shield_outlined, color: color),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Wrap(
                        spacing: 10,
                        runSpacing: 4,
                        crossAxisAlignment: WrapCrossAlignment.center,
                        children: [
                          Text(isUserMode ? '거래 모드' : strings.operationMode,
                              style: Theme.of(context).textTheme.titleMedium),
                          Text(
                            isUserMode
                                ? _userOperationModeLabel(mode)
                                : _operationModeLabel(strings, mode),
                            style: TextStyle(
                                color: color,
                                fontSize: 16,
                                fontWeight: FontWeight.w800),
                          ),
                          if (mode.contains('live'))
                            const Text('LIVE',
                                style: TextStyle(
                                    color: AppTheme.danger,
                                    fontWeight: FontWeight.w900)),
                        ],
                      ),
                      const SizedBox(height: 4),
                      Text(
                        isUserMode
                            ? _userExecutionStatus(
                                mode, controller.userTradingSettings)
                            : _executionStatusLabel(strings, controller),
                        style: TextStyle(
                          color: isUserMode
                              ? color
                              : _executionStatusColor(controller),
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        runSpacing: 6,
                        children: _modeStatePills(
                          strings,
                          controller,
                          mode,
                          isUserMode,
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: 8),
                loading
                    ? const SizedBox(
                        width: 20,
                        height: 20,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : const Icon(Icons.chevron_right, color: Colors.white54),
              ],
            ),
          ),
        ),
      ),
    );
  }

  List<Widget> _modeStatePills(
    AppStrings strings,
    DashboardController controller,
    String mode,
    bool isUserMode,
  ) {
    if (isUserMode) {
      final settings = controller.userTradingSettings;
      return [
        _ModeStatePill(
          label: 'Dry-run',
          enabled: mode == 'paper',
        ),
        _ModeStatePill(
          label: 'KIS 스케줄러',
          enabled: settings['auto_trading_provider'] == null
              ? null
              : settings['auto_trading_provider'] == 'kis' &&
                  settings['auto_trading_enabled'] == true,
        ),
        _ModeStatePill(
          label: '실주문 허용',
          enabled: settings['live_trading_enabled'] as bool?,
          alert: settings['live_trading_enabled'] == true,
        ),
        const _ModeStatePill(label: '브로커 동기화', enabled: null),
        _ModeStatePill(
          label: '긴급 정지',
          enabled: settings['kill_switch'] as bool?,
          alert: settings['kill_switch'] == true,
        ),
      ];
    }
    return [
      _ModeStatePill(
        label: strings.isKorean ? 'Dry-run' : 'Dry-run',
        enabled: controller.settings.dryRun,
      ),
      _ModeStatePill(
        label: strings.isKorean ? 'KIS 스케줄러' : 'KIS scheduler',
        enabled: controller.settings.kisSchedulerEnabled,
      ),
      _ModeStatePill(
        label: strings.isKorean ? '실주문 허용' : 'Real orders',
        enabled: controller.settings.kisSchedulerAllowRealOrders,
        alert: controller.settings.kisSchedulerAllowRealOrders,
      ),
      _ModeStatePill(
        label: strings.isKorean ? '브로커 동기화' : 'Broker sync',
        enabled: controller.automationModeStatus?.brokerSyncHealth == 'healthy',
        alert: controller.automationModeStatus != null &&
            controller.automationModeStatus!.brokerSyncHealth != 'healthy',
      ),
      _ModeStatePill(
        label: strings.isKorean ? '긴급 정지' : 'Kill switch',
        enabled: controller.settings.killSwitch,
        alert: controller.settings.killSwitch,
      ),
    ];
  }

  Future<void> _selectOperationMode(BuildContext context) async {
    final isUserMode = userMode != null;
    final currentMode = userMode ?? controller.settings.currentOperationMode;
    final options =
        isUserMode ? _userOperationModeOptions : _homeOperationModeOptions;
    final selected = await showModalBottomSheet<String>(
      context: context,
      backgroundColor: AppTheme.surface,
      isScrollControlled: true,
      builder: (sheetContext) {
        var selectedMode = currentMode;
        return StatefulBuilder(
          builder: (context, setState) => SafeArea(
            child: Padding(
              padding: const EdgeInsets.fromLTRB(20, 20, 20, 16),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    controller.strings.isKorean
                        ? '운영 모드 변경'
                        : 'Change operation mode',
                    style: Theme.of(context).textTheme.titleLarge,
                  ),
                  const SizedBox(height: 12),
                  RadioGroup<String>(
                    groupValue: selectedMode,
                    onChanged: (value) {
                      if (isUserMode
                          ? userLoading
                          : controller.kisAutomationSettingsLoading) {
                        return;
                      }
                      setState(() => selectedMode = value!);
                    },
                    child: Column(
                      children: [
                        for (final option in options)
                          RadioListTile<String>(
                            key:
                                ValueKey('home-operation-mode-${option.value}'),
                            value: option.value,
                            activeColor: isUserMode
                                ? (option.value == 'live'
                                    ? AppTheme.danger
                                    : AppTheme.positive)
                                : _operationModeColor(option.value),
                            contentPadding: EdgeInsets.zero,
                            title: Text(
                              isUserMode
                                  ? _userOperationModeLabel(option.value)
                                  : _operationModeLabel(
                                      controller.strings,
                                      option.value,
                                    ),
                            ),
                            subtitle: Text(
                              isUserMode
                                  ? _userOperationModeDetail(option.value)
                                  : _operationModeDetail(
                                      controller.strings,
                                      option.value,
                                    ),
                              style: const TextStyle(color: Colors.white60),
                            ),
                          ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 8),
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton(
                          key: const ValueKey('home-operation-mode-cancel'),
                          onPressed: () => Navigator.of(sheetContext).pop(),
                          child: Text(controller.strings.cancel),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: FilledButton(
                          key: const ValueKey('home-operation-mode-apply'),
                          onPressed: isUserMode
                              ? userLoading
                                  ? null
                                  : () => Navigator.of(sheetContext)
                                      .pop(selectedMode)
                              : controller.kisAutomationSettingsLoading
                                  ? null
                                  : () => Navigator.of(sheetContext)
                                      .pop(selectedMode),
                          child: Text(
                              controller.strings.isKorean ? '적용' : 'Apply'),
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
    if (!context.mounted || selected == null || selected == currentMode) {
      return;
    }

    if (isUserMode) {
      if (selected == 'live' && !await _confirmUserLiveMode(context)) return;
      if (!context.mounted) return;
      await onUserModeChanged?.call(selected);
      return;
    }

    var confirmed = selected != 'full_live_test_mode';
    if (!confirmed) {
      confirmed = await _confirmLiveMode(context);
    }
    if (!context.mounted || !confirmed) return;

    final result = await controller.applyOperationModePreset(
      selected,
      confirmDangerous: selected == 'full_live_test_mode',
    );
    if (!context.mounted) return;
    // Home is normally hosted by the application Scaffold. Keep widget-level
    // usage safe as well (for previews and isolated tests).
    if (Scaffold.maybeOf(context) != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(result.message),
          backgroundColor: result.success ? AppTheme.positive : AppTheme.danger,
        ),
      );
    }
  }

  Future<bool> _confirmLiveMode(BuildContext context) async {
    final korean = controller.strings.isKorean;
    return await showDialog<bool>(
          context: context,
          builder: (dialogContext) => AlertDialog(
            title: Text(korean ? '실거래 모드로 변경' : 'Change to live mode'),
            content: Text(
              korean
                  ? '한국투자증권 실제 계좌 주문이 가능한 자동매매 모드입니다.\n\n자동매매 조건과 리스크 기준을 모두 충족한 경우 실제 주문이 제출될 수 있습니다.'
                  : 'This automation mode can place orders for a real KIS account. Real orders are submitted only after every risk and safety gate passes.',
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.of(dialogContext).pop(false),
                child: Text(controller.strings.cancel),
              ),
              FilledButton(
                key: const ValueKey('home-operation-mode-live-confirm'),
                onPressed: () => Navigator.of(dialogContext).pop(true),
                child: Text(korean ? '실거래 모드로 변경' : 'Change to live mode'),
              ),
            ],
          ),
        ) ??
        false;
  }

  Future<bool> _confirmUserLiveMode(BuildContext context) async {
    return await showDialog<bool>(
          context: context,
          builder: (dialogContext) => AlertDialog(
            title: const Text('실거래 모드로 변경'),
            content: const Text(
              '실거래 모드에서는 안전 조건을 통과한 경우 실제 주문이 제출될 수 있습니다.',
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.of(dialogContext).pop(false),
                child: const Text('취소'),
              ),
              FilledButton(
                key: const ValueKey('home-operation-mode-live-confirm'),
                onPressed: () => Navigator.of(dialogContext).pop(true),
                child: const Text('실거래 모드로 변경'),
              ),
            ],
          ),
        ) ??
        false;
  }
}

class _HomeOperationModeOption {
  const _HomeOperationModeOption(this.value);

  final String value;
}

const _homeOperationModeOptions = [
  _HomeOperationModeOption('safe_mode'),
  _HomeOperationModeOption('dry_run_simulation'),
  _HomeOperationModeOption('full_live_test_mode'),
];

const _userOperationModeOptions = [
  _HomeOperationModeOption('paper'),
  _HomeOperationModeOption('live'),
];

class _ModeStatePill extends StatelessWidget {
  const _ModeStatePill({
    required this.label,
    required this.enabled,
    this.alert = false,
  });

  final String label;
  final bool? enabled;
  final bool alert;

  @override
  Widget build(BuildContext context) {
    final color = alert
        ? AppTheme.danger
        : enabled == true
            ? AppTheme.positive
            : Colors.white54;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(20),
      ),
      child: Text(
        '$label ${enabled == null ? '미확인' : enabled! ? 'ON' : 'OFF'}',
        style:
            TextStyle(color: color, fontSize: 11, fontWeight: FontWeight.w700),
      ),
    );
  }
}

String _operationModeLabel(AppStrings strings, String mode) {
  final korean = strings.isKorean;
  return switch (mode.trim()) {
    'safe_mode' => korean ? '테스트' : 'Test',
    'dry_run_simulation' => korean ? '모의투자' : 'Paper',
    'full_live_test_mode' => korean ? '실거래' : 'Live',
    'manual_live_trading' => korean ? '수동 실거래' : 'Manual live trading',
    'kis_sell_only_automation' => korean ? '매도 전용 실거래' : 'Sell-only live',
    _ => korean ? '사용자 설정' : 'Custom',
  };
}

String _operationModeDetail(AppStrings strings, String mode) {
  final korean = strings.isKorean;
  return switch (mode.trim()) {
    'safe_mode' => korean
        ? '주문을 제출하지 않는 안전한 운영 모드'
        : 'Safe operation mode that never submits an order.',
    'dry_run_simulation' => korean
        ? '실제 주문 없이 자동 분석과 시뮬레이션을 실행합니다.'
        : 'Runs automated analysis and simulation without real orders.',
    'full_live_test_mode' => korean
        ? '모든 안전 게이트 통과 후 KIS 실제 주문이 가능합니다.'
        : 'KIS real orders remain possible only after all safety gates pass.',
    _ => korean
        ? '서버 설정과 안전 게이트가 현재 실행을 결정합니다.'
        : 'Server settings and safety gates determine current execution.',
  };
}

String _userOperationModeLabel(String mode) => switch (mode.trim()) {
      'paper' => '모의투자',
      'live' => '실거래',
      _ => '모의투자',
    };

String _userOperationModeDetail(String mode) => switch (mode.trim()) {
      'live' => '안전 조건을 통과한 경우 실제 주문이 가능합니다.',
      _ => '실제 주문 없이 안전하게 시뮬레이션합니다.',
    };

String _userExecutionStatus(String mode, Map<String, dynamic> settings) {
  if (settings['kill_switch'] == true) return '긴급 정지 ON · 실거래 차단';
  if (mode.trim() != 'live') return '모의투자 실행 가능';
  if (settings['live_trading_enabled'] != true ||
      settings['kill_switch'] != false) {
    return '실거래 모드 선택됨 · 실주문 차단 또는 상태 미확인';
  }
  return '실거래 모드 선택됨 · 안전 조건 통과 시 실제 주문 가능';
}

Color _operationModeColor(String mode) => switch (mode.trim()) {
      'full_live_test_mode' => AppTheme.danger,
      'dry_run_simulation' => AppTheme.primaryAccent,
      'safe_mode' => AppTheme.positive,
      _ => AppTheme.warning,
    };

String _executionStatusLabel(
    AppStrings strings, DashboardController controller) {
  final korean = strings.isKorean;
  final mode = controller.settings.currentOperationMode;
  if (controller.settings.killSwitch) return korean ? '실거래 차단' : 'Live blocked';
  if (mode.contains('live')) {
    return controller.automationModeStatus?.canSubmitLiveOrder == true
        ? (korean ? '실거래 준비됨' : 'Live ready')
        : (korean ? '실거래 준비 점검 필요' : 'Live readiness required');
  }
  if (mode == 'dry_run_simulation') {
    return korean ? '모의투자 실행 가능' : 'Paper simulation ready';
  }
  return korean ? '테스트/안전 실행' : 'Test/safe execution';
}

Color _executionStatusColor(DashboardController controller) {
  if (controller.settings.killSwitch) return AppTheme.danger;
  if (controller.settings.currentOperationMode == 'full_live_test_mode') {
    return controller.automationModeStatus?.canSubmitLiveOrder == true
        ? AppTheme.positive
        : AppTheme.warning;
  }
  return AppTheme.primaryAccent;
}

class _PortfolioCard extends StatelessWidget {
  const _PortfolioCard({
    required this.controller,
    this.summaryOverride,
    this.readOnlyUser = false,
    this.providerOverride,
    this.loadingOverride = false,
    this.userError,
  });

  final DashboardController controller;
  final PortfolioSummary? summaryOverride;
  final bool readOnlyUser;
  final SelectedProvider? providerOverride;
  final bool loadingOverride;
  final String? userError;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final isKis = providerOverride == null
        ? controller.isKisSelected
        : providerOverride == SelectedProvider.kis;
    final summary = summaryOverride ??
        (readOnlyUser
            ? PortfolioSummary.empty(currency: isKis ? 'KRW' : 'USD')
            : controller.selectedPortfolioSummary);
    final unavailable = summaryOverride == null
        ? !readOnlyUser && controller.selectedPortfolioUnavailable ||
            summary.hasUnavailableKisData
        : summary.hasUnavailableKisData;
    final loaded = readOnlyUser
        ? summaryOverride != null
        : summaryOverride != null || controller.portfolioLoaded;
    if (!loaded || loadingOverride) {
      return SectionCard(
        key: const ValueKey('home-portfolio-card'),
        child: Row(
          children: [
            const Icon(
              Icons.hourglass_empty_outlined,
              size: 20,
              color: AppTheme.primaryAccent,
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                userError == null
                    ? strings.connectionLoading(
                        isKis ? strings.kisBroker : strings.alpacaBroker)
                    : '\uACC4\uC88C \uC815\uBCF4 \uC870\uD68C\uC5D0 \uC2E4\uD328\uD588\uC2B5\uB2C8\uB2E4.',
              ),
            ),
          ],
        ),
      );
    }
    final total = summary.totalAssetValue ??
        (!summary.balanceUnavailable &&
                summary.marketValueKnown &&
                summary.cashKnown
            ? (summary.stockEvaluationAmount ?? summary.totalMarketValue) +
                summary.cash
            : null);
    return SectionCard(
      key: const ValueKey('home-portfolio-card'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(strings.portfolio,
              style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 10),
          if (unavailable)
            _InlineNotice(
              message: strings.unavailablePortfolio,
              color: AppTheme.warning,
            ),
          if (isKis)
            _KisPortfolioMetrics(
              summary: summary,
              totalAssets: total,
              isKorean: strings.isKorean,
              unknownValue: strings.unknownValue,
              readOnlyUser: summaryOverride != null,
            )
          else
            _ResponsiveMetrics(
              children: [
                _Metric(
                    strings.value,
                    total == null
                        ? strings.unknownValue
                        : _money(summary.currency, total)),
                _Metric(
                    strings.isKorean ? '보유주식 평가액' : 'Stock Value',
                    summary.marketValueKnown && !summary.positionsUnavailable
                        ? _money(summary.currency, summary.totalMarketValue)
                        : strings.unknownValue),
                _Metric(
                    strings.cash,
                    summary.cashKnown && !summary.balanceUnavailable
                        ? _money(summary.currency, summary.cash)
                        : strings.unknownValue),
                _Metric(
                    strings.isKorean ? '주문가능' : 'Orderable Cash',
                    summary.orderableCash == null
                        ? strings.unknownValue
                        : _money(summary.currency, summary.orderableCash!)),
                _Metric(
                    strings.pnl,
                    summary.unrealizedPlKnown && !summary.positionsUnavailable
                        ? _signedMoney(
                            summary.currency, summary.totalUnrealizedPl)
                        : strings.unknownValue,
                    color: summary.totalUnrealizedPl >= 0
                        ? AppTheme.positive
                        : AppTheme.danger),
              ],
            ),
        ],
      ),
    );
  }
}

class _KisPortfolioMetrics extends StatelessWidget {
  const _KisPortfolioMetrics({
    required this.summary,
    required this.totalAssets,
    required this.isKorean,
    required this.unknownValue,
    this.readOnlyUser = false,
  });

  final PortfolioSummary summary;
  final double? totalAssets;
  final bool isKorean;
  final String unknownValue;
  final bool readOnlyUser;

  @override
  Widget build(BuildContext context) {
    final stockValue =
        summary.stockEvaluationAmount ?? summary.totalMarketValue;
    final cashBalance = summary.cashBalance ?? summary.cash;
    final cashKnown = summary.cashBalance != null || summary.cashKnown;
    final plLabel = isKorean ? '평가손익' : 'Unrealized P/L';

    return _ResponsiveMetrics(
      children: [
        _Metric(
          isKorean ? '총자산' : 'Total Assets',
          totalAssets == null || summary.balanceUnavailable
              ? unknownValue
              : _kisMoney(summary.currency, totalAssets!),
        ),
        _Metric(
          isKorean ? '보유주식 평가액' : 'Stock Value',
          summary.positionsUnavailable || !summary.marketValueKnown
              ? unknownValue
              : _kisMoney(summary.currency, stockValue),
        ),
        _Metric(
          isKorean ? '예수금' : 'Cash Balance',
          cashKnown && !summary.balanceUnavailable
              ? _kisMoney(summary.currency, cashBalance)
              : unknownValue,
        ),
        _Metric(
          readOnlyUser
              ? '\uB9E4\uC218\uAC00\uB2A5\uAE08\uC561'
              : isKorean
                  ? '주문가능'
                  : 'Orderable Cash',
          summary.balanceUnavailable
              ? unknownValue
              : _kisOrderableCash(summary, isKorean: isKorean),
        ),
        _Metric(
          plLabel,
          summary.positionsUnavailable || !summary.unrealizedPlKnown
              ? unknownValue
              : _signedKisMoney(summary.currency, summary.totalUnrealizedPl),
          color: summary.totalUnrealizedPl >= 0
              ? AppTheme.positive
              : AppTheme.danger,
        ),
      ],
    );
  }
}

class _PositionsCard extends StatefulWidget {
  const _PositionsCard({
    super.key,
    required this.controller,
    this.summaryOverride,
    this.readOnlyUser = false,
    this.loadingOverride = false,
    this.userError,
  });

  final DashboardController controller;
  final PortfolioSummary? summaryOverride;
  final bool readOnlyUser;
  final bool loadingOverride;
  final String? userError;

  @override
  State<_PositionsCard> createState() => _PositionsCardState();
}

class _PositionsCardState extends State<_PositionsCard>
    with AutomaticKeepAliveClientMixin {
  bool _expanded = false;
  @override
  bool get wantKeepAlive => true;

  @override
  Widget build(BuildContext context) {
    super.build(context);
    final controller = widget.controller;
    final summaryOverride = widget.summaryOverride;
    final readOnlyUser = widget.readOnlyUser;
    final loadingOverride = widget.loadingOverride;
    final userError = widget.userError;
    final strings = controller.strings;
    final providedSummary = summaryOverride;
    final isKis = providedSummary == null
        ? controller.isKisSelected
        : providedSummary.currency.toUpperCase() == 'KRW';
    final summary = providedSummary ??
        (readOnlyUser
            ? PortfolioSummary.empty(currency: isKis ? 'KRW' : 'USD')
            : controller.selectedPortfolioSummary);
    final positions =
        (_expanded ? summary.positions : summary.positions.take(3))
            .toList(growable: false);
    return SectionCard(
      key: const ValueKey('home-positions-card'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(strings.currentPositions,
              style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 8),
          if (loadingOverride ||
              (!readOnlyUser &&
                  summaryOverride == null &&
                  !controller.portfolioLoaded))
            Text(
                strings.connectionLoading(
                    isKis ? strings.kisBroker : strings.alpacaBroker),
                style: const TextStyle(color: Colors.white70))
          else if (readOnlyUser && summaryOverride == null && userError != null)
            const Text(
              '\uACC4\uC88C \uC815\uBCF4\uB97C \uC870\uD68C\uD558\uC9C0 \uBABB\uD588\uC2B5\uB2C8\uB2E4.',
              style: TextStyle(color: AppTheme.warning),
            )
          else if (summary.positionsUnavailable)
            Text(strings.unavailablePortfolio,
                style: const TextStyle(color: AppTheme.warning))
          else if (positions.isEmpty)
            Text(strings.noHeldPositions,
                style: const TextStyle(color: Colors.white70))
          else
            for (final position in positions)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 4),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Text(
                        position.name.isEmpty
                            ? position.symbol
                            : '${position.name} (${position.symbol})',
                        softWrap: true,
                      ),
                    ),
                    const SizedBox(width: 8),
                    Text('${strings.qty} ${_number(position.qty)}',
                        style: const TextStyle(color: Colors.white70)),
                    const SizedBox(width: 10),
                    Flexible(
                      child: Text(
                        position.unrealizedPlKnown
                            ? _signedMoney(
                                summary.currency, position.unrealizedPl)
                            : strings.unknownValue,
                        textAlign: TextAlign.right,
                        style: TextStyle(
                          color: position.unrealizedPl >= 0
                              ? AppTheme.positive
                              : AppTheme.danger,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
          if (summary.positions.length > 3 && !loadingOverride)
            TextButton(
              key: const ValueKey('home-positions-toggle'),
              onPressed: () => setState(() => _expanded = !_expanded),
              child:
                  Text(_expanded ? '접기' : '전체 ${summary.positions.length}개 보기'),
            ),
        ],
      ),
    );
  }
}

class _DecisionCard extends StatelessWidget {
  const _DecisionCard(
      {required this.controller, this.nowKst, this.userScoped = false});

  final DashboardController controller;
  final DateTime Function()? nowKst;
  final bool userScoped;

  @override
  Widget build(BuildContext context) {
    return HomeLatestAiDecisionCard(
        controller: controller, nowKst: nowKst, userScoped: userScoped);
  }
}

class _Metric extends StatelessWidget {
  const _Metric(this.label, this.value, {this.color});

  final String label;
  final String value;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(label, style: const TextStyle(color: Colors.white54)),
        const SizedBox(height: 3),
        Text(value,
            style: TextStyle(fontWeight: FontWeight.w800, color: color)),
      ],
    );
  }
}

class _ResponsiveMetrics extends StatelessWidget {
  const _ResponsiveMetrics({required this.children});
  final List<Widget> children;

  @override
  Widget build(BuildContext context) =>
      LayoutBuilder(builder: (context, constraints) {
        final scale = MediaQuery.textScalerOf(context).scale(14) / 14;
        final columns = constraints.maxWidth >= 850 * scale
            ? 5
            : constraints.maxWidth >= 500 * scale
                ? 3
                : 2;
        const gap = 12.0;
        final width = (constraints.maxWidth - gap * (columns - 1)) / columns;
        return Wrap(spacing: gap, runSpacing: 10, children: [
          for (final child in children) SizedBox(width: width, child: child),
        ]);
      });
}

class _InlineNotice extends StatelessWidget {
  const _InlineNotice({required this.message, required this.color});

  final String message;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(Icons.info_outline, size: 18, color: color),
          const SizedBox(width: 8),
          Expanded(
              child:
                  Text(message, style: TextStyle(color: color, height: 1.35))),
        ],
      ),
    );
  }
}

String _money(String currency, double value) {
  final code = currency.trim().toUpperCase();
  if (code == 'KRW') return '₩${value.toStringAsFixed(0)}';
  return '${code == 'USD' || code.isEmpty ? '\$' : '$code '}${value.toStringAsFixed(2)}';
}

String _signedMoney(String currency, double value) {
  final sign = value > 0 ? '+' : '';
  return '$sign${_money(currency, value)}';
}

String _kisMoney(String currency, double value) {
  final normalizedCurrency = currency.trim().toUpperCase();
  if (normalizedCurrency != 'KRW') return _money(currency, value);

  const won = '\u20a9';
  final sign = value < 0 ? '-' : '';
  return '$sign$won${_groupedWhole(value.abs())}';
}

String _signedKisMoney(String currency, double value) {
  if (currency.trim().toUpperCase() != 'KRW') {
    return _signedMoney(currency, value);
  }

  final sign = value > 0
      ? '+'
      : value < 0
          ? '-'
          : '';
  return '$sign${_kisMoney(currency, value.abs())}';
}

String _kisOrderableCash(
  PortfolioSummary summary, {
  required bool isKorean,
}) {
  final value = summary.orderableCash;
  if (value != null) return _kisMoney(summary.currency, value);
  if (summary.orderableCashStatus?.trim().toLowerCase() ==
      'candidate_required') {
    return isKorean ? '종목 선택 후 계산' : 'Calculated per order';
  }
  return '--';
}

String _groupedWhole(double value) {
  final digits = value.round().toString();
  return digits.replaceAllMapped(
    RegExp(r'(\d)(?=(\d{3})+(?!\d))'),
    (match) => '${match[1]},',
  );
}

String _number(double value) {
  if (value == value.roundToDouble()) return value.toStringAsFixed(0);
  return value.toStringAsFixed(2);
}

String _timeLabel(DateTime value) {
  final local = value.toLocal();
  return '${local.hour.toString().padLeft(2, '0')}:${local.minute.toString().padLeft(2, '0')}';
}
