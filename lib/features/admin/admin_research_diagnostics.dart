import 'package:flutter/material.dart';

import '../../core/widgets/section_card.dart';
import '../dashboard/dashboard_controller.dart';
import '../dashboard/widgets/c_v3_shadow_result.dart';

class AdminResearchDiagnostics extends StatelessWidget {
  const AdminResearchDiagnostics({super.key, required this.controller});
  final DashboardController controller;

  @override
  Widget build(BuildContext context) {
    final ko = controller.strings.isKorean;
    if (controller.isRegularUserSession) {
      return Center(
          child:
              Text(ko ? '관리자 권한이 필요합니다.' : 'Administrator access required.'));
    }
    final profile = controller.schedulerStatus.activeProfile;
    return ListView(padding: const EdgeInsets.all(16), children: [
      _DiagnosticCard(
        title: ko ? 'KIS 요청 현황' : 'KIS request activity',
        ko: ko,
        load: controller.apiClient.fetchKisExitObservationDiagnostics,
        describe: (payload) {
          final requests = payload['kis_requests'];
          final groups = requests is Map ? requests['groups'] : null;
          return [
            if (groups is List && groups.isEmpty)
              ko
                  ? '최근 60초 동안 기록된 요청 없음'
                  : 'No requests recorded in the last 60 seconds',
            if (groups is List)
              for (final group in groups.whereType<Map>())
                if (group['windows_seconds'] case final Map windows)
                  if (windows['60'] case final Map counts)
                    '${group['account_scope']} · ${group['endpoint']} · ${group['source']} · '
                        '${counts['started']} ${ko ? '요청' : 'requests'} / ${counts['failed']} ${ko ? '실패' : 'failed'}',
          ];
        },
      ),
      const SizedBox(height: 12),
      _DiagnosticCard(
        title: ko ? 'GPT V2 연구 및 사용량' : 'GPT V2 research and usage',
        ko: ko,
        load: profile != null && profile.provider == 'kis'
            ? () => controller.apiClient
                .fetchAutomationProfileGptShadow(profile.id, userScoped: false)
            : null,
        describe: (payload) {
          final usage = payload['usage'];
          final cost = usage is Map ? usage['monthly_estimated_v2_usd'] : null;
          final summary =
              CV3ShadowResult.slotStatus(payload['shadow_analysis_status']);
          return [
            '${ko ? '월간 추정 비용' : 'Estimated monthly cost'} · '
                '${cost is num ? 'USD ${cost.toStringAsFixed(4)}' : controller.strings.unknownValue}',
            if (summary != null) summary,
          ];
        },
      ),
    ]);
  }
}

class _DiagnosticCard extends StatefulWidget {
  const _DiagnosticCard(
      {required this.title,
      required this.ko,
      required this.load,
      required this.describe});
  final String title;
  final bool ko;
  final Future<Map<String, dynamic>> Function()? load;
  final List<String> Function(Map<String, dynamic>) describe;

  @override
  State<_DiagnosticCard> createState() => _DiagnosticCardState();
}

class _DiagnosticCardState extends State<_DiagnosticCard> {
  Future<Map<String, dynamic>>? _request;

  @override
  Widget build(BuildContext context) => SectionCard(
        child: FutureBuilder<Map<String, dynamic>>(
          future: _request,
          builder: (context, result) => Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(widget.title,
                  style: Theme.of(context).textTheme.titleMedium),
              OutlinedButton.icon(
                onPressed: widget.load == null ||
                        result.connectionState == ConnectionState.waiting
                    ? null
                    : () => setState(() => _request = widget.load!()),
                icon: const Icon(Icons.refresh),
                label: Text(widget.ko ? '조회' : 'Load report'),
              ),
              if (widget.load == null)
                Text(widget.ko
                    ? '활성 KIS 프로필 미확인'
                    : 'Active KIS profile unavailable')
              else if (result.connectionState == ConnectionState.waiting)
                const LinearProgressIndicator()
              else if (result.hasError)
                Text(widget.ko ? '보고서를 조회할 수 없습니다.' : 'Report unavailable.')
              else if (result.data case final payload?)
                for (final line in widget.describe(payload)) Text(line),
            ],
          ),
        ),
      );
}
