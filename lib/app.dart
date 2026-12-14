import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'core/i18n/app_language.dart';
import 'core/network/api_client.dart';
import 'core/theme/app_theme.dart';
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
    return Scaffold(
      body: IndexedStack(
        index: _index,
        children: [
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
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _index,
        onDestinationSelected: (value) => setState(() => _index = value),
        destinations: [
          NavigationDestination(
            icon: const Icon(Icons.home_outlined),
            selectedIcon: const Icon(Icons.home),
            label: widget.controller.strings.home,
          ),
          NavigationDestination(
            icon: const Icon(Icons.auto_awesome_outlined),
            selectedIcon: const Icon(Icons.auto_awesome),
            label: widget.controller.strings.aiAssistant,
          ),
          NavigationDestination(
            icon: const Icon(Icons.account_balance_wallet_outlined),
            selectedIcon: const Icon(Icons.account_balance_wallet),
            label: widget.controller.strings.assets,
          ),
        ],
      ),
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

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    return Builder(
      builder: (appContext) => Scaffold(
        body: IndexedStack(
          index: _index,
          children: [
            HomeScreen(
              controller: controller,
              accountName: widget.accountName,
              onOpenAdmin: () => _openAdmin(appContext),
              onOpenAssets: () => _selectTab(2),
              onOpenAutomationProfile: () => _openAutomationProfile(appContext),
            ),
            AiScreen(controller: controller),
            AssetsScreen(
              controller: controller,
              active: _index == 2,
            ),
          ],
        ),
        bottomNavigationBar: NavigationBar(
          selectedIndex: _index,
          onDestinationSelected: _selectTab,
          destinations: [
            NavigationDestination(
              icon: const Icon(Icons.home_outlined),
              selectedIcon: const Icon(Icons.home),
              label: controller.strings.home,
            ),
            NavigationDestination(
              icon: const Icon(Icons.auto_awesome_outlined),
              selectedIcon: const Icon(Icons.auto_awesome),
              label: controller.strings.aiAssistant,
            ),
            NavigationDestination(
              icon: const Icon(Icons.account_balance_wallet_outlined),
              selectedIcon: const Icon(Icons.account_balance_wallet),
              label: controller.strings.assets,
            ),
          ],
        ),
      ),
    );
  }
}
