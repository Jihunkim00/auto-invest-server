import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../../core/i18n/app_language.dart';
import '../../core/network/api_client.dart';
import '../../core/theme/app_theme.dart';
import '../../core/widgets/section_card.dart';
import '../../models/automation_strategy_profile.dart';
import '../dashboard/widgets/c_v3_shadow_result.dart';

class AutomationProfileScreen extends StatefulWidget {
  const AutomationProfileScreen({
    super.key,
    required this.apiClient,
    this.appLanguage = AppLanguage.korean,
    this.userScoped = false,
    this.onUserSettingsSaved,
    this.onProfilesLoaded,
  });

  final ApiClient apiClient;
  final AppLanguage appLanguage;
  final bool userScoped;
  final Future<void> Function()? onUserSettingsSaved;
  final ValueChanged<AutomationStrategyProfileList>? onProfilesLoaded;

  @override
  State<AutomationProfileScreen> createState() =>
      _AutomationProfileScreenState();
}

class _AutomationProfileScreenState extends State<AutomationProfileScreen> {
  static const _defaultStartDate = '2026-08-17';
  static const _defaultEndDate = '2026-09-18';

  AutomationStrategyProfileList? _list;
  AutomationStrategyProfile? _selected;
  Map<String, dynamic> _capitalState = <String, dynamic>{};
  Map<String, dynamic> _watchlistDiagnostics = <String, dynamic>{};
  bool _compoundEnabled = false;
  String? _error;
  bool _busy = false;
  String _newProfileRequestId = _newClientRequestId();
  final _pageScrollController = ScrollController();
  final _nameController = TextEditingController();
  final _startController = TextEditingController(text: _defaultStartDate);
  final _endController = TextEditingController(text: _defaultEndDate);
  List<String> _analysisTimes = <String>['09:10', '11:30', '13:30'];
  final _watchlistController = TextEditingController(text: '50');
  final _maxPositionsController = TextEditingController(text: '1');
  final _targetPctController = TextEditingController(text: '10');
  final _maxPositionPctController = TextEditingController(text: '12');
  final _maxExposurePctController = TextEditingController(text: '30');
  final _fixedBudgetController = TextEditingController(text: '500000');
  final _maxOrderController = TextEditingController(text: '500000');
  final _stopLossController = TextEditingController(text: '2');
  final _takeProfitController = TextEditingController(text: '3');
  final _gptShortController = TextEditingController(text: '30');
  final _gptLongController = TextEditingController(text: '60');
  final _gptEventController = TextEditingController(text: '7');
  bool _gptShadowEnabled = true;
  Future<Map<String, dynamic>>? _gptShadowResults;
  final _maxEntriesController = TextEditingController(text: '1');
  String _sizingMode = 'equity_pct';
  double _maxPositionPct = 12;
  double _maxTotalExposurePct = 30;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    for (final controller in [
      _nameController,
      _startController,
      _endController,
      _watchlistController,
      _maxPositionsController,
      _targetPctController,
      _maxPositionPctController,
      _maxExposurePctController,
      _fixedBudgetController,
      _maxOrderController,
      _stopLossController,
      _takeProfitController,
      _gptShortController,
      _gptLongController,
      _gptEventController,
      _maxEntriesController,
    ]) {
      controller.dispose();
    }
    _pageScrollController.dispose();
    super.dispose();
  }

  Future<AutomationStrategyProfileList?> _load({bool keepBusy = false}) async {
    if (!keepBusy) setState(() => _busy = true);
    try {
      final result = await _fetchProfiles();
      if (!mounted) return result;
      setState(() {
        _list = result;
        _error = null;
        if (!keepBusy) _busy = false;
      });
      widget.onProfilesLoaded?.call(result);
      return result;
    } catch (error) {
      if (!mounted) return null;
      setState(() {
        _error = error.toString();
        if (!keepBusy) _busy = false;
      });
      return null;
    }
  }

  Future<void> _loadCapitalState(AutomationStrategyProfile profile) async {
    try {
      final state = widget.userScoped
          ? await widget.apiClient.fetchUserAutomationCapitalState(profile.id)
          : await widget.apiClient.fetchAutomationCapitalState(profile.id);
      if (!mounted || _selected?.id != profile.id) return;
      setState(() => _capitalState = state);
    } catch (_) {
      if (mounted && _selected?.id == profile.id) {
        setState(() => _capitalState = <String, dynamic>{});
      }
    }
  }

  Future<void> _loadWatchlistDiagnostics(
      AutomationStrategyProfile profile) async {
    try {
      final state = widget.userScoped
          ? await widget.apiClient
              .fetchUserAutomationProfileWatchlistDiagnostics(profile.id)
          : await widget.apiClient
              .fetchAutomationProfileWatchlistDiagnostics(profile.id);
      if (!mounted || _selected?.id != profile.id) return;
      setState(() => _watchlistDiagnostics = state);
    } catch (_) {
      if (mounted && _selected?.id == profile.id) {
        setState(() => _watchlistDiagnostics = <String, dynamic>{});
      }
    }
  }

  void _newProfile() {
    setState(() {
      _selected = null;
      _newProfileRequestId = _newClientRequestId();
      _capitalState = <String, dynamic>{};
      _watchlistDiagnostics = <String, dynamic>{};
      _compoundEnabled = false;
      _setGptSettings(null);
      _gptShadowResults = null;
      _nameController.text = '';
      _startController.text = _defaultStartDate;
      _endController.text = _defaultEndDate;
      _sizingMode = 'equity_pct';
      _maxPositionsController.text = '1';
      _analysisTimes = <String>['09:10', '11:30', '13:30'];
      _targetPctController.text = '10';
      _maxPositionPctController.text = '12';
      _maxExposurePctController.text = '30';
      _fixedBudgetController.text = '500000';
      _maxOrderController.text = '500000';
      _maxPositionPct = 12;
      _maxTotalExposurePct = 30;
    });
  }

  void _edit(AutomationStrategyProfile profile) {
    setState(() {
      _selected = profile;
      _nameController.text = profile.name;
      _startController.text =
          '${profile.operation['start_date'] ?? '2026-08-17'}';
      _endController.text = '${profile.operation['end_date'] ?? '2026-09-18'}';
      final times = profile.entry['analysis_times'];
      _analysisTimes = times is List
          ? times.map((value) => value.toString()).toSet().toList()
          : <String>['09:10', '11:30', '13:30'];
      _analysisTimes.sort();
      _watchlistController.text = '${profile.universe['watchlist_size'] ?? 50}';
      _maxPositionsController.text = '${profile.maxOpenPositions}';
      _targetPctController.text =
          '${profile.capital['target_position_pct'] ?? 10}';
      _maxPositionPctController.text =
          '${profile.capital['max_position_pct'] ?? 12}';
      _maxExposurePctController.text =
          '${profile.capital['max_total_exposure_pct'] ?? 30}';
      _fixedBudgetController.text =
          '${profile.capital['fixed_budget'] ?? 500000}';
      _compoundEnabled = profile.capital['compound_enabled'] == true;
      _maxOrderController.text =
          '${profile.capital['max_order_notional_krw'] ?? 500000}';
      _stopLossController.text = '${profile.exit['stop_loss_pct'] ?? 2}';
      _takeProfitController.text = '${profile.exit['take_profit_pct'] ?? 3}';
      _setGptSettings(profile);
      _gptShadowResults = null;
      _maxEntriesController.text =
          '${profile.entry['max_new_entries_per_day'] ?? 1}';
      _sizingMode = profile.capital['sizing_mode'] == 'fixed_budget'
          ? 'fixed_budget'
          : 'equity_pct';
      _maxPositionPct = _asDouble(profile.capital['max_position_pct'], 12);
      _maxTotalExposurePct =
          _asDouble(profile.capital['max_total_exposure_pct'], 30);
    });
    _loadCapitalState(profile);
    _loadWatchlistDiagnostics(profile);
  }

  void _setGptSettings(AutomationStrategyProfile? profile) {
    final settings = profile?.gptAnalysis ?? const <String, dynamic>{};
    _gptShadowEnabled = settings['gpt_v2_shadow_enabled'] != false;
    _gptShortController.text = '${settings['gpt_short_horizon_minutes'] ?? 30}';
    _gptLongController.text = '${settings['gpt_long_horizon_minutes'] ?? 60}';
    _gptEventController.text = '${settings['gpt_event_lookahead_days'] ?? 7}';
  }

  Future<void> _addAnalysisTime() async {
    final seed = _analysisTimes.isEmpty
        ? const TimeOfDay(hour: 9, minute: 10)
        : _timeOfDayFromValue(_analysisTimes.last) ??
            const TimeOfDay(hour: 9, minute: 10);
    final picked = await showTimePicker(context: context, initialTime: seed);
    if (!mounted || picked == null) return;
    final value = _formatTime(picked);
    if (_analysisTimes.contains(value)) {
      setState(() => _error = "분석 시각은 중복될 수 없습니다.");
      return;
    }
    setState(() {
      _analysisTimes = [..._analysisTimes, value]..sort();
      _error = null;
    });
  }

  Future<void> _pickDate({required bool start}) async {
    final controller = start ? _startController : _endController;
    final current = _parseDate(controller.text) ??
        _parseDate(start ? _defaultStartDate : _defaultEndDate)!;
    final picked = await showDatePicker(
      context: context,
      initialDate: current,
      firstDate: DateTime(2020),
      lastDate: DateTime(2100),
      locale: widget.appLanguage == AppLanguage.korean
          ? const Locale('ko', 'KR')
          : const Locale('en', 'US'),
      helpText: start ? '시작일 선택' : '종료일 선택',
    );
    if (!mounted || picked == null) return;
    setState(() {
      controller.text = _formatDate(picked);
      _error = _dateRangeError();
    });
  }

  DateTime? _parseDate(String value) {
    final text = value.trim();
    final match = RegExp(r'^(\d{4})-(\d{2})-(\d{2})$').firstMatch(text);
    if (match == null) return null;
    final date = DateTime.tryParse(text);
    if (date == null ||
        date.year != int.parse(match.group(1)!) ||
        date.month != int.parse(match.group(2)!) ||
        date.day != int.parse(match.group(3)!)) {
      return null;
    }
    return date;
  }

  String _formatDate(DateTime value) =>
      '${value.year.toString().padLeft(4, '0')}-'
      '${value.month.toString().padLeft(2, '0')}-'
      '${value.day.toString().padLeft(2, '0')}';

  String? _dateRangeError() {
    final start = _parseDate(_startController.text);
    final end = _parseDate(_endController.text);
    if (start == null || end == null) {
      return '시작일과 종료일은 yyyy-MM-dd 형식이어야 합니다.';
    }
    if (start.isAfter(end)) return '시작일은 종료일보다 늦을 수 없습니다.';
    return null;
  }

  void _removeAnalysisTime(String value) {
    if (_analysisTimes.length <= 1) {
      setState(() => _error = "분석 시각은 최소 1개가 필요합니다.");
      return;
    }
    setState(() => _analysisTimes =
        _analysisTimes.where((item) => item != value).toList());
  }

  TimeOfDay? _timeOfDayFromValue(String value) {
    final parts = value.split(":");
    if (parts.length != 2) return null;
    final hour = int.tryParse(parts[0]);
    final minute = int.tryParse(parts[1]);
    if (hour == null ||
        minute == null ||
        hour < 0 ||
        hour > 23 ||
        minute < 0 ||
        minute > 59) {
      return null;
    }
    return TimeOfDay(hour: hour, minute: minute);
  }

  String _formatTime(TimeOfDay value) =>
      "${value.hour.toString().padLeft(2, "0")}:${value.minute.toString().padLeft(2, "0")}";

  String? _validateEditor() {
    final short = int.tryParse(_gptShortController.text.trim());
    final long = int.tryParse(_gptLongController.text.trim());
    final days = int.tryParse(_gptEventController.text.trim());
    if (short == null ||
        long == null ||
        short < 1 ||
        long > 120 ||
        short >= long) {
      return 'GPT 단기·장기 분석 시간은 1~120분이며 단기가 장기보다 짧아야 합니다.';
    }
    if (days == null || days < 0 || days > 30) {
      return '기업 이벤트 조회 기간은 0~30일이어야 합니다.';
    }
    final dateError = _dateRangeError();
    if (dateError != null) return dateError;
    if (_analysisTimes.isEmpty) return "분석 시각은 최소 1개가 필요합니다.";
    final seen = <String>{};
    for (final value in _analysisTimes) {
      final time = _timeOfDayFromValue(value);
      if (time == null) return "분석 시각은 HH:mm 형식이어야 합니다.";
      final minutes = time.hour * 60 + time.minute;
      if (minutes < 9 * 60 || minutes > 15 * 60 + 30) {
        return "분석 시각은 KST 09:00~15:30 범위여야 합니다.";
      }
      if (minutes >= 14 * 60) return "분석 시각은 신규 진입 cutoff 14:00 전이어야 합니다.";
      if (!seen.add(value)) return "분석 시각은 중복될 수 없습니다.";
    }
    final takeProfit = double.tryParse(_takeProfitController.text);
    if (takeProfit == null || takeProfit < 1 || takeProfit > 15) {
      return "Take Profit은 1%~15% 범위여야 합니다.";
    }
    return null;
  }

  double _asDouble(Object? value, double fallback) {
    if (value is num) return value.toDouble();
    return double.tryParse(value?.toString() ?? '') ?? fallback;
  }

  Map<String, dynamic> _body() {
    final target = double.tryParse(_targetPctController.text) ?? 10;
    _maxPositionPct =
        double.tryParse(_maxPositionPctController.text) ?? _maxPositionPct;
    _maxTotalExposurePct =
        double.tryParse(_maxExposurePctController.text) ?? _maxTotalExposurePct;
    return {
      // The backend assigns and preserves profile identity; normal UI omits it.
      'name': _nameController.text.trim(),
      'provider': 'kis',
      'market': 'KR',
      'enabled': _selected?.status == 'active',
      'status': _selected?.status == 'active' ? 'active' : 'disabled',
      'capital': {
        'sizing_mode': _sizingMode,
        'target_position_pct': target,
        'max_position_pct': _maxPositionPct,
        'max_total_exposure_pct': _maxTotalExposurePct,
        'max_order_notional_krw':
            double.tryParse(_maxOrderController.text) ?? 500000,
        'fixed_budget': double.tryParse(_fixedBudgetController.text) ?? 500000,
        'initial_budget_krw':
            double.tryParse(_fixedBudgetController.text) ?? 500000,
        'compound_enabled': _compoundEnabled,
        'compound_basis': 'realized_pnl',
        'cash_only': true,
      },
      'universe': {
        'universe_mode': 'auto',
        'watchlist_size': int.tryParse(_watchlistController.text) ?? 50,
        'min_price_krw': 5000,
        'max_price_krw': 500000,
        'include_kospi': true,
        'include_kosdaq': true,
        'exclude_preferred': true,
        'exclude_etf': true,
        'exclude_etn': true,
        'exclude_spac': true,
      },
      'entry': {
        'analysis_times': List<String>.from(_analysisTimes),
        'no_new_entry_after': '14:00',
        'max_new_entries_per_day':
            int.tryParse(_maxEntriesController.text) ?? 1,
        'max_entries_per_scan': 1,
        'min_final_score': 65,
        'gate_level': 2,
      },
      'monitoring': {'interval_seconds': 60},
      'gpt_analysis': {
        'gpt_v2_shadow_enabled': _gptShadowEnabled,
        'gpt_short_horizon_minutes': int.parse(_gptShortController.text.trim()),
        'gpt_long_horizon_minutes': int.parse(_gptLongController.text.trim()),
        'gpt_event_lookahead_days': int.parse(_gptEventController.text.trim()),
      },
      'exit': {
        'stop_loss_enabled': true,
        'stop_loss_pct': double.tryParse(_stopLossController.text) ?? 2,
        'take_profit_enabled': true,
        'take_profit_pct': double.tryParse(_takeProfitController.text) ?? 3,
      },
      'operation': {
        'start_date': _startController.text.trim(),
        'end_date': _endController.text.trim(),
        'timezone': 'Asia/Seoul',
        'weekdays_only': true,
        'auto_start': false,
        'end_policy': 'manage_until_exit',
      },
      'max_open_positions': int.tryParse(_maxPositionsController.text) ?? 1,
      if (_selected == null) 'client_request_id': _newProfileRequestId,
    };
  }

  static String _newClientRequestId() {
    final random = Random.secure();
    final bytes = List<int>.generate(16, (_) => random.nextInt(256));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    final hex =
        bytes.map((value) => value.toRadixString(16).padLeft(2, '0')).join();
    return '${hex.substring(0, 8)}-${hex.substring(8, 12)}-'
        '${hex.substring(12, 16)}-${hex.substring(16, 20)}-'
        '${hex.substring(20)}';
  }

  Future<AutomationStrategyProfileList> _fetchProfiles() {
    return widget.userScoped
        ? widget.apiClient.fetchUserAutomationProfiles()
        : widget.apiClient.fetchAutomationProfiles();
  }

  Future<AutomationStrategyProfile> _createProfile(Map<String, dynamic> body) {
    return widget.userScoped
        ? widget.apiClient.createUserAutomationProfile(body)
        : widget.apiClient.createAutomationProfile(body);
  }

  Future<AutomationStrategyProfile> _updateProfile(
      int profileId, Map<String, dynamic> body) {
    return widget.userScoped
        ? widget.apiClient.updateUserAutomationProfile(profileId, body)
        : widget.apiClient.updateAutomationProfile(profileId, body);
  }

  Future<Map<String, dynamic>> _activateProfile(int profileId) {
    return widget.userScoped
        ? widget.apiClient.activateUserAutomationProfile(profileId)
        : widget.apiClient.activateAutomationProfile(profileId);
  }

  Future<Map<String, dynamic>> _pauseProfile(int profileId) {
    return widget.userScoped
        ? widget.apiClient.pauseUserAutomationProfile(profileId)
        : widget.apiClient.pauseAutomationProfile(profileId);
  }

  Future<AutomationStrategyProfile> _archiveProfile(int profileId) {
    return widget.userScoped
        ? widget.apiClient.archiveUserAutomationProfile(profileId)
        : widget.apiClient.archiveAutomationProfile(profileId);
  }

  Future<Map<String, dynamic>> _validateProfile(int profileId) {
    return widget.userScoped
        ? widget.apiClient.validateUserAutomationProfile(profileId)
        : widget.apiClient.validateAutomationProfile(profileId);
  }

  Future<void> _notifyUserProfileChanged() async {
    if (!widget.userScoped) return;
    try {
      await widget.onUserSettingsSaved?.call();
    } catch (_) {
      // A Home refresh failure must not turn a successful profile mutation
      // into a failed profile mutation.
    }
  }

  Future<void> _save() async {
    if (_busy) return;
    final validation = _validateEditor();
    if (validation != null) {
      setState(() => _error = validation);
      return;
    }
    setState(() => _busy = true);
    try {
      final body = _body();
      if (_selected == null) {
        final created = await _createProfile(body);
        if (!mounted) return;
        setState(() {
          _selected = created;
          _capitalState = <String, dynamic>{};
        });
        final refreshed = await _load(keepBusy: true);
        if (!mounted) return;
        final refreshedProfiles =
            refreshed?.profiles ?? const <AutomationStrategyProfile>[];
        final matches = refreshedProfiles
            .where((profile) => profile.id == created.id)
            .toList();
        final selected = matches.isEmpty ? created : matches.first;
        setState(() {
          _selected = selected;
          _setGptSettings(selected);
        });
        _loadCapitalState(selected);
      } else {
        final saved = await _updateProfile(_selected!.id, body);
        final refreshed = await _load(keepBusy: true);
        if (!mounted) return;
        final selected = refreshed?.profiles.where((profile) => profile.id == saved.id).firstOrNull ?? saved;
        setState(() {
          _selected = selected;
          _setGptSettings(selected);
          _gptShadowResults = null;
        });
      }
      await _notifyUserProfileChanged();
      if (mounted) {
        setState(() => _error = null);
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('일정 설정을 저장했습니다.')),
        );
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _setGptSettings(_selected);
          _error = error.toString();
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _activate(AutomationStrategyProfile profile) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      await _activateProfile(profile.id);
      await _load(keepBusy: true);
      await _notifyUserProfileChanged();
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
            content: Text('프로필을 활성화했습니다. 주문 권한과 안전 게이트는 별도로 유지됩니다.')),
      );
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _pause(AutomationStrategyProfile profile) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      await _pauseProfile(profile.id);
      await _load(keepBusy: true);
      await _notifyUserProfileChanged();
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('프로필을 일시정지했습니다.')),
      );
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _confirmArchive(AutomationStrategyProfile profile) async {
    if (_busy) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        key: const ValueKey('automation-profile-archive-dialog'),
        title: const Text('\u{D504}\u{B85C}\u{D544} \u{C0AD}\u{C81C}'),
        content: Text(
          '"${profile.name}" \u{D504}\u{B85C}\u{D544}\u{C744} \u{C0AD}\u{C81C}\u{D558}\u{C2DC}\u{ACA0}\u{C2B5}\u{B2C8}\u{AE4C}?\n\n'
          '\u{AE30}\u{C874} \u{B9E4}\u{B9E4}/\u{BD84}\u{C11D} \u{C774}\u{B825}\u{C740} \u{BCF4}\u{C874}\u{B418}\u{BA70} \u{C774} \u{D504}\u{B85C}\u{D544}\u{C740} \u{B354} \u{C774}\u{C0C1} \u{C0AC}\u{C6A9}\u{B418}\u{C9C0} \u{C54A}\u{C2B5}\u{B2C8}\u{B2E4}.',
        ),
        actions: [
          TextButton(
            key: const ValueKey('automation-profile-archive-cancel'),
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('\u{CDE8}\u{C18C}'),
          ),
          FilledButton(
            key: const ValueKey('automation-profile-archive-confirm'),
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('\u{C0AD}\u{C81C}'),
          ),
        ],
      ),
    );
    if (confirmed == true) await _archive(profile);
  }

  Future<void> _archive(AutomationStrategyProfile profile) async {
    if (_busy) return;
    setState(() => _busy = true);
    try {
      await _archiveProfile(profile.id);
      if (!mounted) return;
      if (_selected?.id == profile.id) {
        setState(() {
          _selected = null;
          _capitalState = <String, dynamic>{};
        });
      }
      await _load(keepBusy: true);
      await _notifyUserProfileChanged();
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _validate() async {
    if (_selected == null) {
      setState(() => _error = '검증하려면 먼저 프로필을 저장하세요.');
      return;
    }
    try {
      final result = await _validateProfile(_selected!.id);
      if (mounted) {
        setState(() =>
            _error = result['valid'] == true ? null : '${result['errors']}');
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
              content: Text(
                  result['valid'] == true ? '프로필이 유효합니다.' : '프로필 검증에 실패했습니다.')),
        );
      }
    } catch (error) {
      if (mounted) setState(() => _error = error.toString());
    }
  }

  bool _isSelected(AutomationStrategyProfile profile) =>
      _list?.selectedProfile?.id == profile.id;

  bool _isArmed(AutomationStrategyProfile profile) {
    if (!_isSelected(profile)) return false;
    final status = _list?.selectedProfileStatus;
    return status == "scheduled" || status == "active";
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('자동화 프로필'),
        actions: [
          IconButton(
            key: const ValueKey('automation-profile-create'),
            onPressed: _busy ? null : _newProfile,
            tooltip: '새 프로필',
            icon: const Icon(Icons.add),
          ),
        ],
      ),
      body: _busy && _list == null
          ? const Center(child: CircularProgressIndicator())
          : Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 1100),
                child: Scrollbar(
                  controller: _pageScrollController,
                  thumbVisibility: kIsWeb ||
                      defaultTargetPlatform == TargetPlatform.windows ||
                      defaultTargetPlatform == TargetPlatform.macOS ||
                      defaultTargetPlatform == TargetPlatform.linux,
                  child: ListView(
                    key: const ValueKey('automation-profile-scroll-view'),
                    controller: _pageScrollController,
                    primary: false,
                    padding: const EdgeInsets.all(16),
                    children: [
                      if (_error != null)
                        Text(
                          _error!,
                          key: const ValueKey('automation-profile-error'),
                          style: const TextStyle(color: Colors.orangeAccent),
                        ),
                      const Text(
                        '자동화 프로필은 종목 탐색, 자금 배분, 분석, 모니터링을 정의합니다. 주문 권한과 기존 안전 게이트는 별도로 유지됩니다.',
                        style: TextStyle(color: Colors.white70),
                      ),
                      const SizedBox(height: 12),
                      for (final profile in (_list?.profiles ??
                              const <AutomationStrategyProfile>[])
                          .where((profile) => profile.status != 'archived'))
                        SectionCard(
                          key: ValueKey('automation-profile-${profile.id}'),
                          padding: const EdgeInsets.symmetric(
                              horizontal: 16, vertical: 4),
                          child: ListTile(
                            contentPadding: EdgeInsets.zero,
                            title: Text(profile.name),
                            subtitle: Text(
                                '${profile.provider.toLowerCase() == 'kis' ? '한국투자증권' : '알파카'} / ${profile.market.toUpperCase()} · ${_statusLabel(profile.status)} · 최대 보유 ${profile.maxOpenPositions}종목'),
                            trailing: Wrap(
                              spacing: 0,
                              children: [
                                SizedBox.square(
                                    dimension: 40,
                                    child: IconButton(
                                      key: ValueKey(
                                          'automation-profile-archive-${profile.id}'),
                                      tooltip:
                                          '\u{D504}\u{B85C}\u{D544} \u{C0AD}\u{C81C}',
                                      onPressed: _busy
                                          ? null
                                          : () => _confirmArchive(profile),
                                      icon: const Icon(Icons.delete_outline),
                                      padding: EdgeInsets.zero,
                                      constraints:
                                          const BoxConstraints.tightFor(
                                              width: 40, height: 40),
                                      visualDensity: VisualDensity.standard,
                                    )),
                                SizedBox.square(
                                    dimension: 40,
                                    child: IconButton(
                                      key: ValueKey(
                                          'automation-profile-activate-${profile.id}'),
                                      tooltip: '프로필 활성화',
                                      onPressed: _busy ||
                                              profile.status == 'active' ||
                                              _isArmed(profile)
                                          ? null
                                          : () => _activate(profile),
                                      icon:
                                          const Icon(Icons.play_arrow_outlined),
                                      padding: EdgeInsets.zero,
                                      constraints:
                                          const BoxConstraints.tightFor(
                                              width: 40, height: 40),
                                      visualDensity: VisualDensity.standard,
                                    )),
                                SizedBox.square(
                                    dimension: 40,
                                    child: IconButton(
                                      key: ValueKey(
                                          'automation-profile-pause-${profile.id}'),
                                      tooltip: '프로필 일시정지',
                                      onPressed: _busy ||
                                              (!_isSelected(profile) &&
                                                  profile.status != 'active')
                                          ? null
                                          : () => _pause(profile),
                                      icon: const Icon(Icons.pause_outlined),
                                      padding: EdgeInsets.zero,
                                      constraints:
                                          const BoxConstraints.tightFor(
                                              width: 40, height: 40),
                                      visualDensity: VisualDensity.standard,
                                    )),
                                SizedBox.square(
                                  dimension: 40,
                                  child: IconButton(
                                    key: ValueKey(
                                        'automation-profile-chevron-${profile.id}'),
                                    tooltip: '프로필 편집',
                                    onPressed:
                                        _busy ? null : () => _edit(profile),
                                    icon: const Icon(Icons.chevron_right),
                                    padding: EdgeInsets.zero,
                                    constraints: const BoxConstraints.tightFor(
                                        width: 40, height: 40),
                                    visualDensity: VisualDensity.standard,
                                  ),
                                ),
                              ],
                            ),
                            onTap: _busy ? null : () => _edit(profile),
                          ),
                        ),
                      const SizedBox(height: 16),
                      _editor(context),
                    ],
                  ),
                ),
              ),
            ),
    );
  }

  String _statusLabel(String status) {
    switch (status) {
      case 'active':
        return '활성';
      case 'paused':
        return '일시정지';
      case 'archived':
        return '보관';
      default:
        return '비활성';
    }
  }

  String _capitalValue(String key) {
    final value = _capitalState[key];
    if (value == null) return '-';
    if (value is num) return _formatKrw(value);
    final parsed = double.tryParse(value.toString().replaceAll(',', ''));
    if (parsed != null) return _formatKrw(parsed);
    return value.toString();
  }

  String _formatKrw(num value) {
    final digits = value.round().abs().toString();
    final grouped = digits.replaceAllMapped(
      RegExp(r'\B(?=(\d{3})+(?!\d))'),
      (_) => ',',
    );
    final sign = value < 0 ? '-' : '';
    return '$sign₩$grouped';
  }

  Widget _capitalStateView() {
    if (_capitalState.isEmpty) return const SizedBox.shrink();
    const rows = <MapEntry<String, String>>[
      MapEntry('초기 운용 예산 (KRW)', 'initial_budget_krw'),
      MapEntry('누적 실현 손익 (KRW)', 'cumulative_realized_pnl_krw'),
      MapEntry('현재 전략 예산 (KRW)', 'current_strategy_budget_krw'),
      MapEntry('증권사 주문가능금액 (KRW)', 'broker_orderable_cash_krw'),
      MapEntry('다음 진입 가능 예산 (KRW)', 'effective_next_entry_budget_krw'),
    ];
    return Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: DecoratedBox(
        decoration: BoxDecoration(
          color: Colors.white.withValues(alpha: 0.04),
          borderRadius: BorderRadius.circular(12),
        ),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text('백엔드 자본 상태'),
              const SizedBox(height: 8),
              for (final row in rows)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 2),
                  child: Row(
                    children: [
                      Expanded(
                        child: Text(
                          row.key,
                          style: const TextStyle(color: Colors.white70),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Flexible(
                        child: Text(
                          _capitalValue(row.value),
                          textAlign: TextAlign.right,
                        ),
                      ),
                    ],
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _watchlistDiagnosticsView() {
    final snapshot = _watchlistDiagnostics['snapshot'];
    if (snapshot is! Map) return const SizedBox.shrink();
    final values = Map<String, dynamic>.from(snapshot);
    final items = _watchlistDiagnostics['items'];
    final count = items is List ? items.length : values['selected_count'] ?? 0;
    return Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: DecoratedBox(
        decoration: BoxDecoration(
          color: Colors.white.withValues(alpha: 0.04),
          borderRadius: BorderRadius.circular(12),
        ),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Text(
            'Profile watchlist: $count ranked symbols · '
            'eligible ${values['eligible_count'] ?? 0} · '
            'max price ${_formatKrw(_asDouble(values['effective_max_candidate_price'], 0))}',
            key: const ValueKey('automation-profile-watchlist-diagnostics'),
            style: const TextStyle(color: Colors.white70),
          ),
        ),
      ),
    );
  }

  Widget _editor(BuildContext context) {
    return SectionCard(
      key: const ValueKey('automation-profile-editor'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(_selected == null ? '프로필 생성' : '프로필 편집',
              style: Theme.of(context).textTheme.titleLarge),
          const SizedBox(height: 16),
          _capitalStateView(),
          _watchlistDiagnosticsView(),
          const _FormSectionHeading(
            icon: Icons.tune_outlined,
            title: '기본 설정',
            topSpacing: 0,
          ),
          _LabeledField(
            label: '프로필 이름',
            field: TextField(
              key: const ValueKey('automation-profile-name'),
              controller: _nameController,
              decoration: const InputDecoration(),
            ),
          ),
          const SizedBox(height: 16),
          const ListTile(
            contentPadding: EdgeInsets.zero,
            leading: Icon(Icons.account_balance_outlined),
            title: Text('증권사 / 시장'),
            subtitle: Text('한국투자증권 · 국내주식'),
          ),
          const SizedBox(height: 12),
          _ProfileFieldRow(
            fields: [
              _LabeledField(
                label: '시작일',
                field: _DateField(
                  fieldKey: const ValueKey('automation-profile-start-date'),
                  controller: _startController,
                  onTap: () => _pickDate(start: true),
                ),
              ),
              _LabeledField(
                label: '종료일',
                field: _DateField(
                  fieldKey: const ValueKey('automation-profile-end-date'),
                  controller: _endController,
                  onTap: () => _pickDate(start: false),
                ),
              ),
            ],
          ),
          const _FormSectionHeading(
            icon: Icons.schedule_outlined,
            title: '실행 일정',
          ),
          _LabeledField(
            label: '일일 신규 진입 횟수',
            field: TextField(
              key: const ValueKey('automation-profile-max-daily-trades'),
              controller: _maxEntriesController,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(),
            ),
          ),
          const SizedBox(height: 16),
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '분석 시각 (KST)',
                style: Theme.of(context).textTheme.labelLarge,
              ),
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  OutlinedButton.icon(
                    key: const ValueKey("automation-profile-add-analysis-time"),
                    onPressed: _busy ? null : _addAnalysisTime,
                    icon: const Icon(Icons.add, size: 16),
                    label: const Text("시간 추가"),
                  ),
                ],
              ),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  for (final value in _analysisTimes)
                    InputChip(
                      label: Text(value),
                      padding: const EdgeInsets.symmetric(
                          horizontal: 6, vertical: 8),
                      labelPadding: const EdgeInsets.symmetric(horizontal: 6),
                      materialTapTargetSize: MaterialTapTargetSize.padded,
                      onDeleted: () => _removeAnalysisTime(value),
                    ),
                ],
              ),
              const SizedBox(height: 8),
              const Text(
                "중복 금지 · 최소 1개 · 09:00~15:30 · 신규 진입 마감 14:00 전",
                style: TextStyle(color: Colors.white54, height: 1.4),
              ),
            ],
          ),
          const _FormSectionHeading(
            icon: Icons.search_outlined,
            title: '탐색 범위',
          ),
          _ProfileFieldRow(
            fields: [
              _LabeledField(
                label: '관심종목 수',
                field: TextField(
                  key: const ValueKey('automation-profile-watchlist-size'),
                  controller: _watchlistController,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(),
                ),
              ),
              _LabeledField(
                label: '최대 보유 종목',
                field: TextField(
                  key: const ValueKey('automation-profile-max-positions'),
                  controller: _maxPositionsController,
                  keyboardType: TextInputType.number,
                  onChanged: (_) => setState(() {}),
                  decoration: const InputDecoration(),
                ),
              ),
            ],
          ),
          const _FormSectionHeading(
            icon: Icons.account_balance_wallet_outlined,
            title: '자금 관리',
          ),
          _LabeledField(
            label: '자금 배분 방식',
            field: DropdownButtonFormField<String>(
              key: ValueKey('automation-profile-sizing-mode-$_sizingMode'),
              initialValue: _sizingMode,
              items: const [
                DropdownMenuItem(
                    key: ValueKey('automation-profile-sizing-equity-pct'),
                    value: 'equity_pct',
                    child: Text('자산 비율')),
                DropdownMenuItem(
                    key: ValueKey('automation-profile-sizing-fixed-budget'),
                    value: 'fixed_budget',
                    child: Text('고정 예산')),
              ],
              onChanged: (value) => setState(() => _sizingMode =
                  value == 'fixed_budget' ? 'fixed_budget' : 'equity_pct'),
              decoration: const InputDecoration(),
            ),
          ),
          const SizedBox(height: 18),
          _ProfileFieldRow(
            fields: [
              _LabeledField(
                label: '목표 포지션 비율',
                helper: _sizingMode == 'fixed_budget'
                    ? '고정 예산 방식에서는 목표 자산 비율을 사용하지 않습니다.'
                    : null,
                helperKey: _sizingMode == 'fixed_budget'
                    ? const ValueKey('automation-profile-target-pct-helper')
                    : null,
                field: TextField(
                  key: const ValueKey('automation-profile-target-pct'),
                  enabled: _sizingMode == 'equity_pct',
                  controller: _targetPctController,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(),
                ),
              ),
              _LabeledField(
                label: '최대 주문 금액 (원)',
                field: TextField(
                  key: const ValueKey('automation-profile-max-order'),
                  controller: _maxOrderController,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(),
                ),
              ),
            ],
          ),
          const SizedBox(height: 18),
          _ProfileFieldRow(
            fields: [
              _LabeledField(
                label: '최대 포지션 비율',
                field: TextField(
                  key: const ValueKey('automation-profile-max-position-pct'),
                  controller: _maxPositionPctController,
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  onChanged: (value) => _maxPositionPct =
                      double.tryParse(value) ?? _maxPositionPct,
                  decoration: const InputDecoration(),
                ),
              ),
              _LabeledField(
                label: '최대 총 노출 비율',
                field: TextField(
                  key: const ValueKey('automation-profile-max-exposure-pct'),
                  controller: _maxExposurePctController,
                  keyboardType: const TextInputType.numberWithOptions(
                    decimal: true,
                  ),
                  onChanged: (value) => _maxTotalExposurePct =
                      double.tryParse(value) ?? _maxTotalExposurePct,
                  decoration: const InputDecoration(),
                ),
              ),
            ],
          ),
          const SizedBox(height: 18),
          _LabeledField(
            label: '고정 예산 (원)',
            helper: _sizingMode == 'equity_pct'
                ? '자산 비율 방식에서는 고정 예산을 사용하지 않습니다.'
                : null,
            helperKey: _sizingMode == 'equity_pct'
                ? const ValueKey('automation-profile-fixed-budget-helper')
                : null,
            field: TextField(
              key: const ValueKey('automation-profile-fixed-budget'),
              enabled: _sizingMode == 'fixed_budget',
              controller: _fixedBudgetController,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(),
            ),
          ),
          CheckboxListTile(
            key: const ValueKey('automation-profile-compound-enabled'),
            contentPadding: EdgeInsets.zero,
            value: _compoundEnabled,
            onChanged: (value) =>
                setState(() => _compoundEnabled = value == true),
            title: const Text('Compound realized P/L'),
            subtitle: const Text('초기 예산에 프로필별 확정 실현손익을 반영합니다.'),
            controlAffinity: ListTileControlAffinity.leading,
          ),
          const _FormSectionHeading(
            icon: Icons.shield_outlined,
            title: '리스크 관리',
          ),
          _ProfileFieldRow(
            fields: [
              _LabeledField(
                label: '손절 비율',
                field: TextField(
                  key: const ValueKey('automation-profile-stop-loss'),
                  controller: _stopLossController,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(),
                ),
              ),
              _LabeledField(
                label: '익절 비율',
                field: TextField(
                  key: const ValueKey("automation-profile-take-profit"),
                  controller: _takeProfitController,
                  keyboardType: TextInputType.number,
                  decoration: const InputDecoration(),
                ),
              ),
            ],
          ),
          if ((int.tryParse(_maxPositionsController.text) ?? 1) > 1)
            const Padding(
              padding: EdgeInsets.only(top: 12),
              child: Text(
                '다중 포지션 실행은 아직 지원되지 않습니다. PR109 포트폴리오 엔진이 필요합니다.',
                key: ValueKey('automation-profile-multi-position-warning'),
                style: TextStyle(color: Colors.orangeAccent),
              ),
            ),
          const SizedBox(height: 20),
          Wrap(
            spacing: 8,
            children: [
              FilledButton(
                  key: const ValueKey('automation-profile-save'),
                  onPressed: _busy ? null : _save,
                  child: const Text('저장')),
              OutlinedButton(
                  key: const ValueKey('automation-profile-validate'),
                  onPressed: _busy || _selected == null ? null : _validate,
                  child: const Text('검증')),
              if (_selected != null && _selected!.status != 'active')
                OutlinedButton(
                    key: const ValueKey('automation-profile-start'),
                    onPressed: _busy ? null : () => _activate(_selected!),
                    child: const Text('사용 시작')),
              if (_selected != null && _selected!.status == 'active')
                OutlinedButton(
                    key: const ValueKey('automation-profile-stop'),
                    onPressed: _busy ? null : () => _pause(_selected!),
                    child: const Text('사용 중지')),
            ],
          ),
          const SizedBox(height: 24),
          _LabeledField(
            label: '종목 검색 (조회 전용)',
            field: TextField(
              key: const ValueKey('automation-profile-search'),
              decoration: const InputDecoration(hintText: '종목명 또는 종목코드'),
              onSubmitted: (query) async {
                if (query.trim().isEmpty) return;
                final results =
                    await widget.apiClient.searchSymbols(query, market: 'KR');
                if (!context.mounted) return;
                ScaffoldMessenger.of(context).showSnackBar(
                  SnackBar(
                      content: Text(results
                          .map((item) => '${item['name']} (${item['symbol']})')
                          .join(', '))),
                );
              },
            ),
          ),
          const Padding(
            padding: EdgeInsets.only(top: 8),
            child: Text(
              '종목 검색과 수동 관심종목은 프로필별로 관리되며 주문 제출 권한과는 분리됩니다.',
              style: TextStyle(color: Colors.white54, height: 1.4),
            ),
          ),
          _gptAnalysisSettings(),
        ],
      ),
    );
  }

  Widget _gptAnalysisSettings() {
    final profile = _selected;
    final exit = profile?.effectiveExit ?? const <String, dynamic>{};
    final models = profile?.gptAnalysisRuntime ?? const <String, dynamic>{};
    final budget = models['monthly_budget_usd'];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const _FormSectionHeading(icon: Icons.analytics_outlined, title: 'GPT 분석 설정'),
        const Text('운영 전략 V1 (Legacy) · V2 Shadow Only'),
        if (models.isNotEmpty) ...[
          Text('V1 ${models['v1_model'] ?? '—'} · ${models['v1_reasoning_effort'] ?? '—'}'),
          Text('V2 ${models['v2_model'] ?? '—'} · ${models['v2_reasoning_effort'] ?? '—'}'),
          if (models['v2_configuration_status'] != 'configured')
            Text('V2 설정 상태 ${models['v2_configuration_status'] ?? '—'}'),
          if (budget is num) Text('V2 월 추정 비용 한도 USD ${budget.toStringAsFixed(2)}'),
        ],
        if (profile != null)
          Text('적용 손절 ${exit['stop_loss_pct'] ?? profile.exit['stop_loss_pct'] ?? 2}%'
              ' · 적용 익절 ${exit['take_profit_pct'] ?? profile.exit['take_profit_pct'] ?? 3}%'),
        SwitchListTile(
          key: const ValueKey('gpt-v2-shadow'),
          contentPadding: EdgeInsets.zero,
          title: const Text('GPT V2 섀도 분석'),
          value: _gptShadowEnabled,
          onChanged: _busy ? null : (enabled) => setState(() => _gptShadowEnabled = enabled),
        ),
        _ProfileFieldRow(fields: [
          _gptNumber('단기 (분)', 'gpt-horizon-short', _gptShortController),
          _gptNumber('장기 (분)', 'gpt-horizon-long', _gptLongController),
          _gptNumber('이벤트 (일)', 'gpt-event-days', _gptEventController),
        ]),
        if (profile != null)
          ExpansionTile(
            key: ValueKey('gpt-shadow-results-${profile.id}'),
            tilePadding: EdgeInsets.zero,
            title: const Text('최근 GPT 섀도 분석'),
            onExpansionChanged: (opened) {
              if (opened) {
                final results = widget.apiClient.fetchAutomationProfileGptShadow(
                  profile.id, userScoped: widget.userScoped,
                );
                setState(() {
                  _gptShadowResults = results;
                });
              }
            },
            children: [
              FutureBuilder<Map<String, dynamic>>(
                future: _gptShadowResults,
                builder: (context, snapshot) {
                  if (snapshot.connectionState == ConnectionState.waiting) {
                    return const LinearProgressIndicator();
                  }
                  if (snapshot.hasError) return const Text('섀도 분석을 불러오지 못했습니다.');
                  final items = snapshot.data?['items'];
                  final usage = snapshot.data?['usage'];
                  final history = snapshot.data?['historical_c_v2'];
                  final slotStatus = CV3ShadowResult.slotStatus(snapshot.data?['shadow_analysis_status']);
                  final spent = usage is Map ? usage['monthly_estimated_v2_usd'] : null;
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (slotStatus != null) Text(slotStatus),
                      if (usage is Map)
                        Text('이 프로필의 월 V2 추정 비용 '
                            '${spent is num ? 'USD ${spent.toStringAsFixed(4)}' : '집계 데이터 없음'}'),
                      if (items is List && items.isNotEmpty)
                        for (final row in items.whereType<Map>())
                          if (row['c_score_version'] == 'c-sl-reversal-v3')
                            CV3ShadowResult(row: row)
                          else
                            _gptResult(row)
                      else if (slotStatus == null)
                        const Text('저장된 섀도 분석이 없습니다.'),
                      if (history is List && history.isNotEmpty)
                        ExpansionTile(
                          tilePadding: EdgeInsets.zero,
                          title: const Text('이전 C V2 분석 기록'),
                          children: [
                            for (final row in history.whereType<Map>())
                              _gptResult(row),
                          ],
                        ),
                    ],
                  );
                },
              ),
            ],
          ),
      ],
    );
  }

  Widget _gptResult(Map<dynamic, dynamic> row) {
    String value(String key) => row[key]?.toString() ?? '—';
    String pct(String key) {
      final amount = row[key];
      return amount is num ? '${(amount * 100).toStringAsFixed(2)}%' : '—';
    }
    final historical = row['c_score_version'] == 'c-10m30m-v2' || row['c_v2_score'] != null;
    final recorded = historical ? "C V2 ${value('c_v2_score')} · 최종 ${value('final_score_v2')} · ${value('decision_timestamp')}\n" : '';
    final events = row['corporate_events'];
    final eventText = events is List && events.isNotEmpty
        ? events.whereType<Map>().map((e) => '${e['event_type']} ${e['event_date'] ?? ''}').join(', ')
        : (row['corporate_context'] as Map?)?['catalyst']?.toString() ?? '—';
    return ListTile(
      contentPadding: EdgeInsets.zero,
      title: Text('${value('symbol')} · ${value('gpt_v2_status')}'),
      subtitle: Text(
        '$recorded'
        'V1 ${value('legacy_gpt_buy_score')} · V2 단기 ${value('gpt_buy_score_short')}'
        ' · 장기 ${value('gpt_buy_score_long')} · 종합 ${value('gpt_buy_score_v2')}\n'
        '손절 안전 ${value('stop_loss_safety_score')} · 손절 ${pct('effective_stop_loss_pct')}'
        ' · 익절 ${pct('effective_take_profit_pct')}\n'
        '$eventText · 데이터 ${value('data_quality')} · ${value('duration_ms')} ms',
      ),
    );
  }

  Widget _gptNumber(String label, String key, TextEditingController controller) {
    return _LabeledField(
      label: label,
      field: TextField(
        key: ValueKey(key), controller: controller, enabled: !_busy,
        keyboardType: TextInputType.number, decoration: const InputDecoration(),
      ),
    );
  }
}

class _FormSectionHeading extends StatelessWidget {
  const _FormSectionHeading({
    required this.icon,
    required this.title,
    this.topSpacing = 24,
  });

  final IconData icon;
  final String title;
  final double topSpacing;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.only(top: topSpacing, bottom: 12),
      child: Row(
        children: [
          Icon(icon, size: 18, color: AppTheme.primaryAccent),
          const SizedBox(width: 8),
          Text(title,
              style: Theme.of(context).textTheme.titleMedium?.copyWith(
                    fontSize: 16,
                  )),
        ],
      ),
    );
  }
}

class _LabeledField extends StatelessWidget {
  const _LabeledField({
    required this.label,
    required this.field,
    this.helper,
    this.helperKey,
  });

  final String label;
  final Widget field;
  final String? helper;
  final Key? helperKey;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(
          label,
          style: Theme.of(context).textTheme.labelLarge,
        ),
        const SizedBox(height: 6),
        field,
        if (helper != null)
          Padding(
            padding: const EdgeInsets.only(top: 7),
            child: Text(
              helper!,
              key: helperKey,
              style: const TextStyle(color: Colors.white54, height: 1.4),
            ),
          ),
      ],
    );
  }
}

class _ProfileFieldRow extends StatelessWidget {
  const _ProfileFieldRow({required this.fields});

  final List<Widget> fields;

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) {
        if (constraints.maxWidth < 640 || fields.length < 2) {
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              for (var index = 0; index < fields.length; index++) ...[
                if (index > 0) const SizedBox(height: 16),
                fields[index],
              ],
            ],
          );
        }
        return Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (var index = 0; index < fields.length; index++) ...[
              if (index > 0) const SizedBox(width: 16),
              Expanded(child: fields[index]),
            ],
          ],
        );
      },
    );
  }
}

class _DateField extends StatelessWidget {
  const _DateField({
    required this.fieldKey,
    required this.controller,
    required this.onTap,
  });

  final Key fieldKey;
  final TextEditingController controller;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return TextField(
      key: fieldKey,
      controller: controller,
      readOnly: true,
      onTap: onTap,
      decoration: const InputDecoration(
        hintText: 'yyyy-MM-dd',
        suffixIcon: Icon(Icons.calendar_month_outlined),
        suffixIconConstraints: BoxConstraints(
          minWidth: 48,
          minHeight: 48,
        ),
      ),
    );
  }
}
