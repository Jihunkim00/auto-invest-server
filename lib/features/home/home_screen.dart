import 'package:flutter/material.dart';

import '../../core/i18n/app_strings.dart';
import '../../core/theme/app_theme.dart';
import '../../core/widgets/section_card.dart';
import '../../core/widgets/responsive_layout.dart';
import '../../core/utils/timestamp_formatter.dart';
import '../../core/widgets/confirm_action_dialog.dart';
import '../assets/asset_metrics.dart';
import '../../models/portfolio_summary.dart';
import '../../models/user_broker_account_snapshot.dart';
import '../dashboard/dashboard_controller.dart';
import '../dashboard/widgets/broker_context_controls.dart';
import '../dashboard/widgets/home_latest_ai_decision_card.dart';
import 'widgets/market_regime_gauge_card.dart';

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
    this.accountName,
    this.onOpenAssets,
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
  final String? accountName;
  final VoidCallback? onOpenAssets;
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
        final portfolio = readOnlyUser
            ? userSummary
            : controller.portfolioLoaded
                ? controller.selectedPortfolioSummary
                : null;
        final environment = userSnapshot?.environment ??
            portfolio?.environment ??
            (!readOnlyUser && !controller.isKisSelected ? 'paper' : null);
        return SafeArea(
          child: LayoutBuilder(builder: (context, constraints) {
            final size = ResponsiveViewport.of(context, constraints);
            final desktop = size.isDesktop;
            final gap = desktop ? AppTheme.desktopGap : 12.0;
            final safetyAction = !readOnlyUser &&
                    onOpenAdmin != null &&
                    controller.schedulerStatusLoaded
                ? _HomeSafetyAction(controller: controller, desktop: desktop)
                : null;
            final decisions = HomeLatestAiDecisionCard(
              controller: controller,
              nowKst: nowKst,
              userScoped: readOnlyUser,
              compact: true,
              desktop: desktop,
            );
            final mode = _OperationModeCard(
              controller: controller,
              userMode: readOnlyUser ? userTradingMode : null,
              userLoading: readOnlyUser ? userTradingModeLoading : false,
              onUserModeChanged: readOnlyUser ? onUserModeChanged : null,
            );
            final market = controller.isKisSelected
                ? ExpansionTile(
                    key: const ValueKey('home-market-regime-details'),
                    tilePadding: desktop ? EdgeInsets.zero : null,
                    title: Text(controller.strings.isKorean
                        ? '시장 상황'
                        : 'Market conditions'),
                    children: [
                      MarketRegimeGaugeCard(
                        regime: controller.marketRegime,
                        loading: controller.marketRegimeLoading,
                        error: controller.marketRegimeError,
                      ),
                    ],
                  )
                : null;
            final operations = SectionCard(
              key: const ValueKey('home-automation-panel'),
              padding:
                  EdgeInsets.all(desktop ? AppTheme.desktopCardPadding : 16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  _AutomationStatus(
                      controller: controller, userScoped: readOnlyUser),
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
                  if (desktop && market != null) ...[
                    const Divider(height: 12),
                    market,
                  ],
                  if (!desktop) ...[
                    mode,
                    if (safetyAction != null) safetyAction
                  ],
                ],
              ),
            );
            final profile = _AutomationProfileCard(
              controller: controller,
              onOpen: onOpenAutomationProfile,
              userScoped: readOnlyUser,
              desktop: desktop,
              modeControl: desktop ? mode : null,
            );
            return RefreshIndicator(
              onRefresh: () => readOnlyUser
                  ? Future.wait([
                      controller.refreshSelectedAccount(),
                      controller.loadUserHomeRecentActivity(),
                      if (controller.isKisSelected)
                        controller.loadMarketRegime(silent: true),
                    ])
                  : controller.load(),
              child: Align(
                alignment: Alignment.topCenter,
                child: ConstrainedBox(
                  constraints: BoxConstraints(
                      maxWidth: desktop ? size.dashboardMaxWidth : 1040),
                  child: ListView(
                    key: const ValueKey('home-simple-scroll-view'),
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: EdgeInsets.all(
                        desktop ? AppTheme.desktopInset : AppTheme.pagePadding),
                    children: [
                      _HomeHeader(
                        controller: controller,
                        accountName: accountName,
                        environment: environment,
                        onOpenAdmin: desktop ? null : onOpenAdmin,
                        onOpenSettings: desktop ? null : onOpenSettings,
                        safetyAction: desktop ? safetyAction : null,
                        desktop: desktop,
                        onOpenAssets: desktop ? onOpenAssets : null,
                      ),
                      SizedBox(height: gap),
                      _CompactAssets(
                          controller: controller,
                          summary: portfolio,
                          desktop: desktop,
                          onOpen: desktop ? null : onOpenAssets),
                      SizedBox(height: gap),
                      if (desktop)
                        ResponsiveColumns(
                          key: const ValueKey('home-operations-and-profile'),
                          columns: 2,
                          spacing: AppTheme.desktopGap,
                          children: [operations, profile],
                        )
                      else ...[
                        operations,
                        const SizedBox(height: 12),
                        profile,
                        const SizedBox(height: 12),
                        decisions,
                      ],
                      if (desktop) ...[
                        SizedBox(height: gap),
                        decisions,
                      ] else if (market != null) ...[
                        SizedBox(height: gap),
                        Material(
                            type: MaterialType.transparency, child: market),
                      ],
                      if (!readOnlyUser && controller.error != null) ...[
                        const SizedBox(height: 12),
                        _InlineNotice(
                            message: controller.error!,
                            color: AppTheme.warning),
                      ],
                    ],
                  ),
                ),
              ),
            );
          }),
        );
      },
    );
  }
}

class _HomeHeader extends StatelessWidget {
  const _HomeHeader(
      {required this.controller,
      this.accountName,
      this.environment,
      this.onOpenAdmin,
      this.onOpenSettings,
      this.safetyAction,
      required this.desktop,
      this.onOpenAssets});

  final DashboardController controller;
  final String? accountName;
  final String? environment;
  final VoidCallback? onOpenAdmin;
  final VoidCallback? onOpenSettings;
  final Widget? safetyAction;
  final bool desktop;
  final VoidCallback? onOpenAssets;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final hasContextBar = ResponsiveViewport.hasDesktopShell(context);
    final mode = switch (environment?.trim().toLowerCase()) {
      'live' => 'LIVE',
      'paper' => 'PAPER',
      _ => null,
    };
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(
            child: Text(strings.home,
                style: Theme.of(context).textTheme.headlineMedium)),
        if (desktop && onOpenAssets != null)
          TextButton.icon(
            key: const ValueKey('home-open-assets'),
            onPressed: onOpenAssets,
            icon: const Icon(Icons.arrow_outward, size: 17),
            label: Text(strings.isKorean ? '자산 보기' : 'View assets'),
          ),
        if (safetyAction != null) ...[
          const SizedBox(width: 8),
          safetyAction!,
        ],
        if (onOpenSettings != null || onOpenAdmin != null)
          IconButton(
            key: ValueKey(onOpenSettings == null
                ? 'home-open-admin'
                : 'home-open-settings'),
            tooltip: strings.settings,
            onPressed: onOpenSettings ?? onOpenAdmin,
            icon: const Icon(Icons.settings_outlined),
          ),
      ]),
      if (!hasContextBar) ...[
        if (accountName != null || mode != null)
          Text(
              [if (accountName != null) accountName!, if (mode != null) mode]
                  .join(' · '),
              key: const ValueKey('home-account-context')),
        const SizedBox(height: 6),
        GlobalBrokerSelector(controller: controller),
      ],
    ]);
  }
}

class _CompactAssets extends StatelessWidget {
  const _CompactAssets(
      {required this.controller,
      required this.summary,
      required this.desktop,
      this.onOpen});

  final DashboardController controller;
  final PortfolioSummary? summary;
  final bool desktop;
  final VoidCallback? onOpen;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final ko = strings.isKorean;
    final account = summary;
    final unknown = ko ? '미확인' : 'Unknown';
    final currency =
        account?.currency ?? (controller.isKisSelected ? 'KRW' : 'USD');
    final pnl = account != null &&
            account.unrealizedPlKnown &&
            (!account.balanceUnavailable || !account.positionsUnavailable)
        ? account.totalUnrealizedPl
        : null;
    final heading = Row(children: [
      Expanded(
          child: Text(strings.assets,
              style: Theme.of(context).textTheme.titleMedium)),
      if (onOpen != null)
        TextButton(
          key: const ValueKey('home-open-assets'),
          onPressed: onOpen,
          child: Text(ko ? '자산 보기' : 'View assets'),
        ),
    ]);
    final metrics = [
      AssetMetric(
          ko ? '총자산' : 'Total assets',
          assetMoney(
              currency,
              account?.balanceUnavailable == false
                  ? account?.totalAssetValue
                  : null,
              unknown),
          prominent: desktop,
          icon: desktop ? Icons.account_balance_wallet_outlined : null),
      AssetMetric(ko ? '평가손익' : 'Unrealized P/L',
          assetMoney(currency, pnl, unknown, signed: true),
          profit: pnl,
          prominent: desktop,
          icon: desktop ? Icons.show_chart_outlined : null),
      AssetMetric(
          ko ? '보유 종목 수' : 'Held positions',
          account != null && !account.positionsUnavailable
              ? '${account.positionsCount}'
              : unknown,
          prominent: desktop,
          icon: desktop ? Icons.layers_outlined : null),
    ];
    const key = ValueKey('home-portfolio-card');
    if (desktop) {
      return ResponsiveColumns(
        key: key,
        columns: MediaQuery.textScalerOf(context).scale(14) > 23 ? 1 : 3,
        spacing: AppTheme.desktopGap,
        children: [
          for (final metric in metrics)
            SectionCard(
                padding: const EdgeInsets.all(AppTheme.desktopCardPadding),
                child: metric),
        ],
      );
    }
    return SectionCard(
      key: key,
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        heading,
        AssetMetrics(minColumnWidth: 106, children: metrics),
      ]),
    );
  }
}

class _AutomationStatus extends StatelessWidget {
  const _AutomationStatus({required this.controller, required this.userScoped});
  final DashboardController controller;
  final bool userScoped;

  @override
  Widget build(BuildContext context) {
    final ko = controller.strings.isKorean;
    final scheduler = controller.schedulerStatus;
    final statusKnown = controller.schedulerStatusLoaded &&
        controller.schedulerStatusError == null;
    final isKis = controller.isKisSelected;
    final market = isKis ? scheduler.kr : scheduler.us;
    final settings = controller.userTradingSettings;
    final accountEnabled = settings['auto_trading_enabled'] as bool?;
    final configuredProvider = settings['auto_trading_provider'];
    final userRisk = userScoped ? controller.userHomeRiskStatus : null;
    final userUsage = userRisk?['daily_trade_count'];
    final userLimit = userRisk?['max_daily_trades'];
    final enabled = userScoped
        ? null
        : !statusKnown
            ? null
            : isKis && scheduler.canonicalSchedulerActive != null
                ? scheduler.canonicalSchedulerActive
                : scheduler.runtimeSchedulerEnabled &&
                    market.enabledForScheduler;
    final requested =
        accountEnabled == null || !controller.userTradingSettingsLoaded
            ? null
            : accountEnabled &&
                configuredProvider == controller.selectedProviderCode;
    final accountBlocked = settings['enabled'] == false ||
        (settings['trading_mode'] == 'live' &&
            (settings['kill_switch'] == true ||
                settings['live_trading_enabled'] == false ||
                settings['auto_live_confirmed'] == false)) ||
        (settings['trading_mode'] == 'paper' &&
            settings['paper_trading_enabled'] == false);
    final accountStatus = switch (requested) {
      null => ko ? '계좌 자동매매 설정 미확인' : 'Account automation preference unknown',
      false => ko
          ? '선택 브로커의 계좌 자동매매 꺼짐'
          : 'Account automation off for selected broker',
      true when accountBlocked =>
        ko ? '계좌 권한으로 자동매매 차단' : 'Account permissions block automation',
      true => ko ? '계좌 자동매매 요청 켜짐' : 'Account automation requested',
    };
    final next = !userScoped && enabled == true
        ? (isKis && scheduler.nextProfileRunAt != null
            ? formatTimestampWithKst(scheduler.nextProfileRunAt)
            : market.nextSlotTimeLocal != null
                ? market.displayNextRun ?? market.nextSlotTimeLocal
                : null)
        : null;
    final remaining = scheduler.dailyLiveOrderRemaining;
    final limit = scheduler.dailyOrderLimit;
    final warning = !userScoped && statusKnown && isKis
        ? scheduler.warningMessage.trim()
        : '';
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(ko ? '자동매매 상태' : 'Automated trading',
          style: Theme.of(context).textTheme.titleLarge),
      const SizedBox(height: 6),
      Text(
          userScoped
              ? accountStatus
              : switch (enabled) {
                  true => ko ? '스케줄러 활성' : 'Scheduler active',
                  false => ko ? '스케줄러 비활성' : 'Scheduler inactive',
                  null => ko ? '스케줄러 상태 미확인' : 'Scheduler status unknown',
                },
          key: const ValueKey('home-automation-state')),
      if (!userScoped &&
          isKis &&
          statusKnown &&
          scheduler.canonicalSchedulerActive == true)
        Text(
            '${ko ? '프로필 실행 모드' : 'Profile execution mode'} · ${scheduler.currentOperationMode.toUpperCase()}'),
      if (next != null) Text('${ko ? '다음 실행' : 'Next scheduled run'} · $next'),
      if (userUsage is int && userLimit is int)
        Text(
            '${ko ? '오늘 계좌 체결 주문 한도' : 'Today’s account filled-order quota'} · $userUsage / $userLimit'),
      if (!userScoped &&
          isKis &&
          statusKnown &&
          remaining != null &&
          limit != null)
        Text(
            '${ko ? '오늘 KIS 실주문 (매수·매도)' : 'Today’s KIS live orders (buys and sells)'} · ${scheduler.dailyOrderCount} / $limit'),
      if (warning.isNotEmpty)
        _InlineNotice(message: warning, color: AppTheme.warning),
    ]);
  }
}

class _HomeSafetyAction extends StatelessWidget {
  const _HomeSafetyAction({required this.controller, required this.desktop});

  final DashboardController controller;
  final bool desktop;

  @override
  Widget build(BuildContext context) {
    final canonical =
        controller.schedulerStatus.canonicalSchedulerActive == true;
    if (!canonical && controller.settings.killSwitch) {
      return const SizedBox.shrink();
    }
    final ko = controller.strings.isKorean;
    final label = canonical
        ? (ko ? '프로필 자동매매 정지' : 'Stop profile automation')
        : (ko ? '전역 킬 스위치 켜기' : 'Enable global kill switch');
    final stop =
        controller.killSwitchLoading || controller.automationModeLoading
            ? null
            : () async {
                final confirmed = await showConfirmActionDialog(
                  context,
                  title: label,
                  description: canonical
                      ? (ko
                          ? '프로필 자동매매 모드를 끕니다.'
                          : 'Turn off the profile automation mode.')
                      : (ko
                          ? '전역 킬 스위치 적용 대상의 주문 경로를 차단합니다.'
                          : 'Block order paths governed by the global kill switch.'),
                );
                if (!confirmed || !context.mounted) return;
                final result = canonical
                    ? await controller.turnOffAutomationMode()
                    : await controller.toggleKillSwitch(true);
                if (context.mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    SnackBar(content: Text(result.message)),
                  );
                }
              };
    const key = ValueKey('home-emergency-stop');
    const icon = Icon(Icons.stop_circle_outlined, color: AppTheme.danger);
    if (desktop) {
      return OutlinedButton.icon(
        key: key,
        style: OutlinedButton.styleFrom(
          foregroundColor: AppTheme.danger,
          side: BorderSide(color: AppTheme.danger.withValues(alpha: .65)),
          backgroundColor: AppTheme.danger.withValues(alpha: .07),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(9)),
        ),
        onPressed: stop,
        icon: icon,
        label: Text(label),
      );
    }
    return Align(
      alignment: Alignment.centerLeft,
      child: TextButton.icon(
          key: key, onPressed: stop, icon: icon, label: Text(label)),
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
        : controller.selectedPortfolioSummary.staleAccountSnapshotAt ??
            (failed ? controller.portfolioLoadedAt : null);
    final color = notConfigured
        ? Colors.white54
        : failed || retrying || staleAt != null
            ? AppTheme.warning
            : loading
                ? AppTheme.primaryAccent
                : AppTheme.positive;
    final label = staleAt != null
        ? '${strings.isKorean ? '이전 계좌 정보 · 마지막 성공 조회' : 'Previous account data · Last successful refresh'} ${assetKst(staleAt, strings.unknownValue)}'
        : notConfigured
            ? (strings.isKorean ? '계좌 미설정' : 'Account not configured')
            : failed
                ? readOnlyUser
                    ? (strings.isKorean ? '연결 오류' : 'Connection error')
                    : strings.connectionError
                : retrying
                    ? (strings.isKorean
                        ? '일시 오류, 다시 시도 중'
                        : 'Temporary error, retrying')
                    : loading
                        ? readOnlyUser
                            ? '\uC5F0\uACB0 \uC0C1\uD0DC \uD655\uC778 \uC911\u2026'
                            : strings.connectionLoading(broker)
                        : readOnlyUser
                            ? userState == UserBrokerAccountLoadState.loaded
                                ? connected
                                    ? (strings.isKorean ? '연결됨' : 'Connected')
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

    return Padding(
      key: const ValueKey('home-account-connection-status'),
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Row(crossAxisAlignment: CrossAxisAlignment.center, children: [
        Icon(icon, color: color, size: 18),
        const SizedBox(width: 8),
        Expanded(
            child: Text(
          label,
          key: ValueKey('home-account-state-${userState.name}'),
          style: TextStyle(color: color, fontWeight: FontWeight.w700),
        )),
        if (notConfigured && onOpenSettings != null)
          TextButton(
            key: const ValueKey('home-account-connect'),
            onPressed: onOpenSettings,
            child: Text(strings.isKorean ? '계좌 연결' : 'Connect account'),
          )
        else if (failed && !readOnlyUser)
          TextButton(
            key: const ValueKey('home-account-connection-retry'),
            onPressed: controller.portfolioLoading
                ? null
                : controller.refreshSelectedAccount,
            child: Text(strings.retry),
          ),
      ]),
    );
  }
}

class _AutomationProfileCard extends StatelessWidget {
  const _AutomationProfileCard(
      {required this.controller,
      required this.userScoped,
      required this.desktop,
      this.onOpen,
      this.modeControl});

  final DashboardController controller;
  final bool userScoped;
  final bool desktop;
  final VoidCallback? onOpen;
  final Widget? modeControl;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final scheduler = controller.schedulerStatus;
    final profiles = userScoped
        ? controller.userHomeAutomationProfiles
        : controller.adminHomeAutomationProfiles;
    final profile = profiles != null
        ? profiles.activeProfile
        : (!userScoped &&
                controller.schedulerStatusLoaded &&
                controller.schedulerStatusError == null
            ? scheduler.activeProfile
            : null);
    final matchesBroker =
        profile?.provider.toLowerCase() == controller.selectedProviderCode;
    final model = matchesBroker
        ? profile?.gptAnalysisRuntime['v1_model']?.toString()
        : null;
    final profileName = matchesBroker
        ? profile?.name
        : profiles == null &&
                !userScoped &&
                controller.schedulerStatusLoaded &&
                scheduler.activeProfileProvider ==
                    controller.selectedProviderCode
            ? scheduler.activeProfileName
            : null;
    return SectionCard(
      key: const ValueKey('home-automation-profile-card'),
      padding: EdgeInsets.all(desktop ? AppTheme.desktopCardPadding : 16),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          if (desktop) ...[
            const Icon(Icons.tune_rounded,
                size: 19, color: AppTheme.desktopAccent),
            const SizedBox(width: 8),
          ],
          Expanded(
              child: Text(strings.automationProfile,
                  style: Theme.of(context).textTheme.titleMedium)),
          if (onOpen != null)
            TextButton(
              key: const ValueKey('home-open-automation-profile'),
              onPressed: onOpen,
              child: Text(strings.configure),
            ),
        ]),
        if (desktop) const SizedBox(height: 8),
        Text(
          profileName?.trim().isNotEmpty == true
              ? profileName!
              : (strings.isKorean
                  ? '활성 프로필 미확인'
                  : 'Active profile unavailable'),
          style: desktop ? Theme.of(context).textTheme.titleMedium : null,
        ),
        if (profileName?.trim().isNotEmpty == true && controller.isKisSelected)
          Padding(
            padding: EdgeInsets.only(top: desktop ? 8 : 0),
            child: Text(
                [
                  'Pattern A',
                  'Pattern C V1',
                  if (model != null && model.isNotEmpty) 'GPT V1 ($model)'
                ].join(' · '),
                style: desktop ? Theme.of(context).textTheme.bodySmall : null),
          ),
        if (modeControl case final control?) ...[
          const SizedBox(height: 10),
          control,
        ],
      ]),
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
    final modeLabel = isUserMode
        ? (strings.isKorean ? '거래 모드' : 'Trading mode')
        : controller.schedulerStatus.canonicalSchedulerActive == true
            ? (strings.isKorean ? '레거시 운영 모드' : 'Legacy operation mode')
            : strings.operationMode;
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
                          Text(modeLabel,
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
    bool isUserMode,
  ) {
    if (isUserMode) {
      final settings = controller.userTradingSettings;
      return [
        _ModeStatePill(
          label: strings.isKorean ? 'KIS 스케줄러' : 'KIS scheduler',
          enabled: settings['auto_trading_provider'] == null
              ? null
              : settings['auto_trading_provider'] == 'kis' &&
                  settings['auto_trading_enabled'] == true,
        ),
        _ModeStatePill(
          label: strings.isKorean ? '실주문 허용' : 'Live permission',
          enabled: settings['live_trading_enabled'] as bool?,
          alert: settings['live_trading_enabled'] == true,
        ),
        _ModeStatePill(
          label: strings.isKorean ? '긴급 정지' : 'Kill switch',
          enabled: settings['kill_switch'] as bool?,
          alert: settings['kill_switch'] == true,
        ),
      ];
    }
    return [
      _ModeStatePill(
        label: 'Dry-run',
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
        enabled: controller.automationModeStatus == null
            ? null
            : controller.automationModeStatus?.brokerSyncHealth == 'healthy',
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
        '$label ${enabled == null ? '–' : enabled! ? 'ON' : 'OFF'}',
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
