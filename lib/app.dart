import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'core/i18n/app_language.dart';
import 'core/network/api_client.dart';
import 'core/theme/app_theme.dart';
import 'core/widgets/responsive_layout.dart';
import 'features/admin/admin_screen.dart';
import 'features/ai/ai_screen.dart';
import 'features/assets/assets_screen.dart';
import 'features/auth/auth_gate.dart';
import 'features/automation_profile/automation_profile_screen.dart';
import 'features/dashboard/dashboard_controller.dart';
import 'features/dashboard/widgets/broker_context_controls.dart';
import 'features/home/home_screen.dart';
import 'features/settings/settings_screen.dart';
import 'features/user/user_home_screen.dart';
import 'features/user/user_assets_screen.dart';
import 'features/user/user_settings_screen.dart';
import 'models/auth_session.dart';

class AutoInvestApp extends StatefulWidget {
  const AutoInvestApp({
    super.key,
    this.controller,
    this.authenticationEnabled,
  });

  final DashboardController? controller;

  /// Injected controllers are the existing app test seam. Production creates
  /// the controller internally and therefore enables authentication by default.
  final bool? authenticationEnabled;

  @override
  State<AutoInvestApp> createState() => _AutoInvestAppState();
}

class _AutoInvestAppState extends State<AutoInvestApp> {
  bool get _authEnabled =>
      widget.authenticationEnabled ?? widget.controller == null;

  late final ApiClient _apiClient = widget.controller?.apiClient ?? ApiClient();
  late DashboardController _controller = widget.controller ??
      DashboardController(
        _apiClient,
        autoload: !_authEnabled,
        persistProvider: true,
      );

  void _onAuthenticatedUserChanged(AuthUser? user) {
    final previous = _controller;
    final next = user == null
        ? previous.clearAuthenticatedSession()
        : previous.beginAuthenticatedSession(user);
    if (identical(previous, next)) return;
    setState(() => _controller = next);
    // Detach the old AnimatedBuilder/subtree before disposing its notifier.
    WidgetsBinding.instance.addPostFrameCallback((_) => previous.dispose());
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: _controller,
      builder: (context, _) {
        final strings = _controller.strings;
        return MaterialApp(
          debugShowCheckedModeBanner: false,
          title: strings.appTitle,
          locale: Locale(_controller.appLanguage.languageCode),
          localizationsDelegates: GlobalMaterialLocalizations.delegates,
          supportedLocales: const [
            Locale('ko', 'KR'),
            Locale('en', 'US'),
          ],
          theme: AppTheme.darkTheme,
          builder: (context, child) => LayoutBuilder(
            builder: (context, constraints) {
              final theme = Theme.of(context);
              return Theme(
                data: ViewportSize.fromWidth(constraints.maxWidth).isDesktop
                    ? AppTheme.desktopTheme(theme)
                    : theme,
                child: child!,
              );
            },
          ),
          home: _authEnabled
              ? AuthGate(
                  apiClient: _apiClient,
                  onAuthenticatedUserChanged: _onAuthenticatedUserChanged,
                  authenticatedBuilder: (context, onLogout) =>
                      _ExistingAutoInvestHome(
                    controller: _controller,
                    onLogout: onLogout,
                    loadOnMount: true,
                  ),
                  roleAuthenticatedBuilder: (context, onLogout, user) =>
                      _RoleAwareAuthenticatedHome(
                    key: ValueKey(
                        'auth-session-${user.role}-${user.id}-${user.username}'),
                    controller: _controller,
                    apiClient: _apiClient,
                    user: user,
                    onLogout: onLogout,
                  ),
                )
              : _ExistingAutoInvestHome(
                  controller: _controller,
                  loadOnMount: false,
                ),
        );
      },
    );
  }
}

class _RoleAwareAuthenticatedHome extends StatelessWidget {
  const _RoleAwareAuthenticatedHome({
    super.key,
    required this.controller,
    required this.apiClient,
    required this.user,
    required this.onLogout,
  });

  final DashboardController controller;
  final ApiClient apiClient;
  final AuthUser user;
  final Future<void> Function(BuildContext originContext) onLogout;

  @override
  Widget build(BuildContext context) {
    if (user.role == 'admin') {
      return _ExistingAutoInvestHome(
        controller: controller,
        accountName: user.username,
        onLogout: onLogout,
        loadOnMount: true,
      );
    }
    return _RegularUserHome(
      controller: controller,
      apiClient: apiClient,
      user: user,
      onLogout: onLogout,
    );
  }
}

class _RegularUserHome extends StatefulWidget {
  const _RegularUserHome({
    required this.controller,
    required this.apiClient,
    required this.user,
    required this.onLogout,
  });

  final DashboardController controller;
  final ApiClient apiClient;
  final AuthUser user;
  final Future<void> Function(BuildContext originContext) onLogout;

  @override
  State<_RegularUserHome> createState() => _RegularUserHomeState();
}

class _RegularUserHomeState extends State<_RegularUserHome> {
  int _index = 0;
  int _userHomeRevision = 0;

  Future<void> _openSettings(BuildContext context) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => UserSettingsScreen(
          apiClient: widget.apiClient,
          user: widget.user,
          onLogout: () => widget.onLogout(context),
          onBrokerConnectionChanged: (provider) =>
              widget.controller.refreshChangedUserBrokerConnection(provider),
          onTradingSettingsLoaded:
              widget.controller.applyUserHomeTradingSettings,
          languageSettings:
              AppLanguageSettingsCard(controller: widget.controller),
        ),
      ),
    );
  }

  Future<void> _openAutomationProfile(BuildContext context) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AutomationProfileScreen(
          apiClient: widget.apiClient,
          appLanguage: widget.controller.appLanguage,
          userScoped: true,
          onProfilesLoaded: (profiles) => widget.controller
              .applyHomeAutomationProfiles(profiles, userScoped: true),
          onUserSettingsSaved: () async {
            if (mounted) {
              setState(() => _userHomeRevision += 1);
            }
          },
        ),
      ),
    );
  }

  @override
  void initState() {
    super.initState();
    unawaited(widget.controller.bootstrapRegularUserHome(widget.user));
  }

  @override
  Widget build(BuildContext context) {
    return _ResponsiveAppShell(
      controller: widget.controller,
      accountName: widget.user.username,
      index: _index,
      onSelect: (value) => setState(() => _index = value),
      onOpenSettings: () => _openSettings(context),
      pages: [
        UserHomeScreen(
          key: ValueKey('user-home-screen-$_userHomeRevision'),
          controller: widget.controller,
          user: widget.user,
          onOpenSettings: () => _openSettings(context),
          onOpenAutomationProfile: () => _openAutomationProfile(context),
          onOpenAssets: () => setState(() => _index = 2),
        ),
        AiScreen(
          controller: widget.controller,
          readOnly: true,
        ),
        UserAssetsScreen(
          key: const ValueKey('user-assets-screen'),
          controller: widget.controller,
          active: _index == 2,
        ),
      ],
    );
  }
}

class _ExistingAutoInvestHome extends StatefulWidget {
  const _ExistingAutoInvestHome({
    required this.controller,
    required this.loadOnMount,
    this.onLogout,
    this.accountName,
  });

  final DashboardController controller;
  final bool loadOnMount;
  final String? accountName;
  final Future<void> Function(BuildContext originContext)? onLogout;

  @override
  State<_ExistingAutoInvestHome> createState() =>
      _ExistingAutoInvestHomeState();
}

class _ExistingAutoInvestHomeState extends State<_ExistingAutoInvestHome> {
  int _index = 0;

  @override
  void initState() {
    super.initState();
    if (widget.loadOnMount) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) {
          unawaited(
              widget.controller.load(loginRefresh: widget.onLogout != null));
        }
      });
    }
  }

  void _selectTab(int index) {
    setState(() => _index = index);
  }

  void _openAdmin(BuildContext context) {
    final onLogout =
        widget.onLogout == null ? null : () => widget.onLogout!(context);
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AdminScreen(
          controller: widget.controller,
          onLogout: onLogout,
          accountName: widget.accountName,
        ),
      ),
    );
  }

  void _openAutomationProfile(BuildContext context) {
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AutomationProfileScreen(
          apiClient: widget.controller.apiClient,
          appLanguage: widget.controller.appLanguage,
          onProfilesLoaded: (profiles) => widget.controller
              .applyHomeAutomationProfiles(profiles, userScoped: false),
        ),
      ),
    );
  }

  void _openSettings(BuildContext context) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => Scaffold(
        appBar: AppBar(title: Text(widget.controller.strings.settings)),
        body: SettingsScreen(
          controller: widget.controller,
          accountName: widget.accountName,
          onLogout:
              widget.onLogout == null ? null : () => widget.onLogout!(context),
        ),
      ),
    ));
  }

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    return _ResponsiveAppShell(
      controller: controller,
      accountName: widget.accountName,
      index: _index,
      onSelect: _selectTab,
      onOpenSettings: () => _openSettings(context),
      onOpenAdmin: () => _openAdmin(context),
      pages: [
        HomeScreen(
          controller: controller,
          accountName: widget.accountName,
          onOpenAdmin: () => _openAdmin(context),
          onOpenAssets: () => _selectTab(2),
          onOpenAutomationProfile: () => _openAutomationProfile(context),
        ),
        AiScreen(controller: controller),
        AssetsScreen(
          controller: controller,
          active: _index == 2,
        ),
      ],
    );
  }
}

class _ResponsiveAppShell extends StatelessWidget {
  const _ResponsiveAppShell({
    required this.controller,
    required this.index,
    required this.pages,
    required this.onSelect,
    required this.onOpenSettings,
    this.accountName,
    this.onOpenAdmin,
  });

  final DashboardController controller;
  final String? accountName;
  final int index;
  final List<Widget> pages;
  final ValueChanged<int> onSelect;
  final VoidCallback onOpenSettings;
  final VoidCallback? onOpenAdmin;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (context, constraints) {
          final size = ViewportSize.fromWidth(constraints.maxWidth);
          final strings = controller.strings;
          final destinations = [
            (Icons.home_outlined, Icons.home, strings.home),
            (
              Icons.auto_awesome_outlined,
              Icons.auto_awesome,
              strings.aiAssistant
            ),
            (
              Icons.account_balance_wallet_outlined,
              Icons.account_balance_wallet,
              strings.assets
            ),
          ];
          return ResponsiveViewport(
            size: size,
            child: Scaffold(
              body: Row(children: [
                if (size.isDesktop)
                  _DesktopSidebar(
                    controller: controller,
                    size: size,
                    accountName: accountName,
                    index: index,
                    onSelect: onSelect,
                    onOpenSettings: onOpenSettings,
                    onOpenAdmin: onOpenAdmin,
                    destinations: destinations,
                  ),
                Expanded(
                  key: const ValueKey('responsive-app-pages'),
                  child: Column(children: [
                    if (size.isDesktop)
                      _DesktopContextBar(
                          controller: controller,
                          size: size,
                          showSelector: index == 0),
                    Expanded(
                      key: const ValueKey('responsive-page-stack'),
                      child: IndexedStack(index: index, children: pages),
                    ),
                  ]),
                ),
              ]),
              bottomNavigationBar: size.isDesktop
                  ? null
                  : NavigationBar(
                      key: const ValueKey('compact-navigation'),
                      selectedIndex: index,
                      onDestinationSelected: onSelect,
                      destinations: [
                        for (final (icon, selected, label) in destinations)
                          NavigationDestination(
                              icon: Icon(icon),
                              selectedIcon: Icon(selected),
                              label: label),
                      ],
                    ),
            ),
          );
        },
      );
}

class _DesktopSidebar extends StatelessWidget {
  const _DesktopSidebar({
    required this.controller,
    required this.size,
    required this.accountName,
    required this.index,
    required this.onSelect,
    required this.onOpenSettings,
    required this.onOpenAdmin,
    required this.destinations,
  });

  final DashboardController controller;
  final ViewportSize size;
  final String? accountName;
  final int index;
  final ValueChanged<int> onSelect;
  final VoidCallback onOpenSettings;
  final VoidCallback? onOpenAdmin;
  final List<(IconData, IconData, String)> destinations;

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final strings = controller.strings;
    final extended = size == ViewportSize.wideDesktop ||
        MediaQuery.sizeOf(context).width >= 1200;
    final brand = Container(
      width: 36,
      height: 36,
      decoration: BoxDecoration(
        color: AppTheme.desktopAccent,
        borderRadius: BorderRadius.circular(10),
      ),
      child: const Icon(Icons.show_chart_rounded,
          size: 24, color: AppTheme.desktopCanvas),
    );
    final identity = accountName;
    return Container(
      key: const ValueKey('desktop-navigation'),
      width: extended ? 212 : 76,
      decoration: const BoxDecoration(
        color: AppTheme.desktopNav,
        border: Border(right: BorderSide(color: AppTheme.desktopBorder)),
      ),
      child: SafeArea(
        right: false,
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Padding(
            padding: EdgeInsets.fromLTRB(
                extended ? 16 : 0, 21, extended ? 12 : 0, 24),
            child: extended
                ? Row(children: [
                    brand,
                    const SizedBox(width: 10),
                    Expanded(
                        child: Text('Auto Invest', style: text.titleMedium)),
                  ])
                : Center(child: Tooltip(message: 'Auto Invest', child: brand)),
          ),
          Expanded(
            child: ListView(
              padding: const EdgeInsets.symmetric(horizontal: 8),
              children: [
                for (var i = 0; i < destinations.length; i++)
                  _SidebarDestination(
                    key: ValueKey('desktop-destination-$i'),
                    icon: index == i ? destinations[i].$2 : destinations[i].$1,
                    label: destinations[i].$3,
                    selected: index == i,
                    extended: extended,
                    onTap: () => onSelect(i),
                  ),
                const Padding(
                    padding: EdgeInsets.symmetric(horizontal: 8, vertical: 8),
                    child: Divider()),
                _SidebarDestination(
                  key: const ValueKey('desktop-settings'),
                  icon: Icons.settings_outlined,
                  label: strings.settings,
                  extended: extended,
                  onTap: onOpenSettings,
                ),
                if (onOpenAdmin case final open?)
                  _SidebarDestination(
                    key: const ValueKey('desktop-admin'),
                    icon: Icons.admin_panel_settings_outlined,
                    label: strings.isKorean ? '관리자 도구' : 'Administration',
                    extended: extended,
                    onTap: open,
                  ),
              ],
            ),
          ),
          if (identity != null)
            Padding(
              padding: const EdgeInsets.fromLTRB(12, 8, 12, 16),
              child: Tooltip(
                message: identity,
                child: Container(
                  padding:
                      const EdgeInsets.symmetric(horizontal: 8, vertical: 10),
                  decoration: BoxDecoration(
                    color: AppTheme.desktopRaised,
                    borderRadius: BorderRadius.circular(10),
                  ),
                  child: Row(
                      mainAxisAlignment: extended
                          ? MainAxisAlignment.start
                          : MainAxisAlignment.center,
                      children: [
                        const Icon(Icons.account_circle_outlined,
                            size: 23, color: AppTheme.desktopMuted),
                        if (extended) ...[
                          const SizedBox(width: 8),
                          Expanded(
                              child: Text(identity,
                                  style: text.labelLarge,
                                  maxLines: 2,
                                  overflow: TextOverflow.ellipsis)),
                        ],
                      ]),
                ),
              ),
            ),
        ]),
      ),
    );
  }
}

class _SidebarDestination extends StatelessWidget {
  const _SidebarDestination(
      {super.key,
      required this.icon,
      required this.label,
      required this.extended,
      required this.onTap,
      this.selected = false});

  final IconData icon;
  final String label;
  final bool extended;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final color = selected ? AppTheme.desktopText : AppTheme.desktopMuted;
    final radius = BorderRadius.circular(10);
    return Padding(
      padding: const EdgeInsets.only(bottom: 4),
      child: Tooltip(
        message: extended ? '' : label,
        child: Material(
          color: selected
              ? AppTheme.desktopAccent.withValues(alpha: .17)
              : Colors.transparent,
          borderRadius: radius,
          child: Semantics(
            button: true,
            selected: selected,
            label: label,
            child: InkWell(
              borderRadius: radius,
              onTap: onTap,
              child: ExcludeSemantics(
                child: Container(
                  constraints: const BoxConstraints(minHeight: 46),
                  padding:
                      const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                  child: Row(
                      mainAxisAlignment: extended
                          ? MainAxisAlignment.start
                          : MainAxisAlignment.center,
                      children: [
                        Icon(icon,
                            size: 21,
                            color: selected ? AppTheme.desktopAccent : color),
                        if (extended) ...[
                          const SizedBox(width: 10),
                          Expanded(
                              child: Text(label,
                                  style: Theme.of(context)
                                      .textTheme
                                      .labelLarge
                                      ?.copyWith(color: color))),
                        ],
                      ]),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _DesktopContextBar extends StatelessWidget {
  const _DesktopContextBar(
      {required this.controller,
      required this.size,
      required this.showSelector});

  final DashboardController controller;
  final ViewportSize size;
  final bool showSelector;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final scope = controller.isRegularUserSession
        ? controller
            .userBrokerAccountFor(controller.selectedProvider)
            ?.environment
        : (controller.portfolioLoaded
                ? controller.selectedPortfolioSummary.environment
                : null) ??
            (controller.isKisSelected ? null : 'paper');
    final (environment, color) = switch (scope?.trim().toLowerCase()) {
      'live' => ('LIVE', AppTheme.warning),
      'paper' => ('PAPER', AppTheme.desktopAccent),
      _ => (strings.unknownValue, AppTheme.desktopMuted),
    };
    final market = controller.isKisSelected ? 'KR' : 'US';
    final broker = controller.isKisSelected ? 'KIS' : 'Alpaca';
    return Container(
      key: const ValueKey('desktop-context-bar'),
      decoration: const BoxDecoration(
        color: AppTheme.desktopNav,
        border: Border(bottom: BorderSide(color: AppTheme.desktopBorder)),
      ),
      child: Center(
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: size.dashboardMaxWidth),
          child: Padding(
            padding: const EdgeInsets.symmetric(
                horizontal: AppTheme.desktopInset, vertical: 7),
            child: Row(children: [
              if (showSelector)
                GlobalBrokerSelector(controller: controller)
              else
                Text(broker, style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(width: 14),
              Text(market, style: Theme.of(context).textTheme.labelMedium),
              const Spacer(),
              Container(
                padding:
                    const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                decoration: BoxDecoration(
                  color: color.withValues(alpha: .10),
                  border: Border.all(color: color.withValues(alpha: .45)),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(environment,
                    key: const ValueKey('desktop-account-environment'),
                    style: Theme.of(context)
                        .textTheme
                        .labelLarge
                        ?.copyWith(color: color, letterSpacing: .6)),
              ),
            ]),
          ),
        ),
      ),
    );
  }
}
