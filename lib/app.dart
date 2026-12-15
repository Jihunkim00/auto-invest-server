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
                if (size.isDesktop) ...[
                  _DesktopRail(
                    controller: controller,
                    size: size,
                    accountName: accountName,
                    index: index,
                    onSelect: onSelect,
                    onOpenSettings: onOpenSettings,
                    onOpenAdmin: onOpenAdmin,
                    destinations: destinations,
                  ),
                  const VerticalDivider(width: 1),
                ],
                Expanded(
                  key: const ValueKey('responsive-app-pages'),
                  child: IndexedStack(index: index, children: pages),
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

class _DesktopRail extends StatelessWidget {
  const _DesktopRail({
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
    final strings = controller.strings;
    final extended = size == ViewportSize.wideDesktop;
    final scope = controller.isRegularUserSession
        ? controller
            .userBrokerAccountFor(controller.selectedProvider)
            ?.environment
        : (controller.portfolioLoaded
                ? controller.selectedPortfolioSummary.environment
                : null) ??
            (controller.isKisSelected ? null : 'paper');
    final environment = switch (scope?.trim().toLowerCase()) {
      'live' => 'LIVE',
      'paper' => 'PAPER',
      _ => strings.unknownValue,
    };
    final broker = controller.isKisSelected ? 'KIS / KR' : 'Alpaca / US';
    final adminLabel = strings.isKorean ? '관리자 도구' : 'Administration';
    Widget action(
            String key, String label, IconData icon, VoidCallback onTap) =>
        extended
            ? TextButton.icon(
                key: ValueKey(key),
                onPressed: onTap,
                icon: Icon(icon),
                label: Text(label))
            : IconButton(
                key: ValueKey(key),
                tooltip: label,
                onPressed: onTap,
                icon: Icon(icon));

    return NavigationRail(
      key: const ValueKey('desktop-navigation'),
      extended: extended,
      minWidth: 88,
      minExtendedWidth: 192,
      scrollable: true,
      groupAlignment: -1,
      labelType:
          extended ? NavigationRailLabelType.none : NavigationRailLabelType.all,
      selectedIndex: index,
      onDestinationSelected: onSelect,
      leading: SizedBox(
        width: extended ? 168 : 76,
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 12),
          child: Column(children: [
            const Icon(Icons.account_circle_outlined),
            if (accountName case final name?)
              Tooltip(
                  message: name,
                  child:
                      Text(name, maxLines: 1, overflow: TextOverflow.ellipsis)),
            Text(broker, style: Theme.of(context).textTheme.labelSmall),
            Text(environment,
                key: const ValueKey('desktop-account-environment')),
          ]),
        ),
      ),
      destinations: [
        for (final (icon, selected, label) in destinations)
          NavigationRailDestination(
              icon: Icon(icon),
              selectedIcon: Icon(selected),
              label: Text(label)),
      ],
      trailing: Column(children: [
        action('desktop-settings', strings.settings, Icons.settings_outlined,
            onOpenSettings),
        if (onOpenAdmin case final open?)
          action('desktop-admin', adminLabel,
              Icons.admin_panel_settings_outlined, open),
      ]),
    );
  }
}
