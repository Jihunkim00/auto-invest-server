import 'package:flutter/material.dart';

import '../../../core/i18n/app_language.dart';
import '../../../core/theme/app_theme.dart';

import '../../../core/utils/kr_stock_catalog.dart';
import '../../../core/utils/kr_symbol.dart';
import '../../../core/utils/timestamp_formatter.dart';
import '../../../core/widgets/section_card.dart';
import '../../../models/candidate.dart';
import '../../../models/automation_today_decisions.dart';
import 'kis_order_reconciliation_status.dart';
import 'c_v3_shadow_result.dart';
import '../../../models/log_items.dart';
import '../../../models/watchlist_run_result.dart';
import '../dashboard_controller.dart';

class HomeLatestAiDecisionCard extends StatelessWidget {
  const HomeLatestAiDecisionCard({
    super.key,
    required this.controller,
    this.nowKst,
    this.userScoped = false,
    this.compact = false,
    this.desktop = false,
  });

  final DashboardController controller;
  final DateTime Function()? nowKst;
  final bool userScoped;
  final bool compact;
  final bool desktop;

  @override
  Widget build(BuildContext context) {
    if (userScoped ||
        controller.todayAiDecisionsRequested ||
        controller.todayAiDecisionsLoaded ||
        controller.todayAiDecisionsError != null) {
      return _TodayDecisionSurface(
          controller: controller,
          nowKst: nowKst,
          compact: compact,
          desktop: desktop);
    }
    final ko = controller.strings.isKorean;
    final candidates = _latestCandidates(controller);
    final candidate = candidates.isEmpty ? null : candidates.first;
    final symbol = candidate?.symbol.isNotEmpty == true
        ? candidate!.symbol
        : (controller.runResult.triggeredSymbol ??
            controller.runResult.finalBestCandidate);
    final display = _displaySymbol(controller, symbol, candidate?.name);
    final score = _scoreLine(candidate, controller.runResult);
    final reason = _shortReason(candidate, controller.runResult);
    final time = _latestTime(controller);

    return Semantics(
      button: true,
      label: ko ? '최신 AI 판단 상세 보기' : 'View the latest AI decision',
      child: Align(
        alignment: Alignment.topLeft,
        heightFactor: 1,
        child: Material(
          color: Colors.transparent,
          borderRadius: BorderRadius.circular(12),
          child: InkWell(
            key: const ValueKey('home-latest-ai-decision-card'),
            mouseCursor: SystemMouseCursors.click,
            onTap: () => showDialog<void>(
              context: context,
              builder: (_) => _HomeAiDecisionDialog(
                controller: controller,
                nowKst: nowKst,
              ),
            ),
            borderRadius: BorderRadius.circular(12),
            child: SectionCard(
              key: const ValueKey('home-latest-ai-decision-card-surface'),
              padding: const EdgeInsets.fromLTRB(14, 12, 10, 12),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Icon(Icons.auto_awesome_outlined, size: 20),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                ko ? '최신 AI 판단' : 'Latest AI decision',
                                style: const TextStyle(
                                    fontWeight: FontWeight.w800),
                              ),
                            ),
                            if (time != null)
                              Text(time,
                                  style:
                                      const TextStyle(color: Colors.white60)),
                          ],
                        ),
                        const SizedBox(height: 5),
                        Text(
                          display,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(fontWeight: FontWeight.w800),
                        ),
                        const SizedBox(height: 3),
                        Text(
                          score,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                              color: Colors.white70, fontSize: 12),
                        ),
                        const SizedBox(height: 3),
                        Text(
                          reason,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                              color: Colors.white60, fontSize: 12),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 6),
                  const Padding(
                    padding: EdgeInsets.only(top: 22),
                    child: Icon(Icons.chevron_right, color: Colors.white60),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _TodayDecisionSurface extends StatelessWidget {
  const _TodayDecisionSurface({
    required this.controller,
    required this.compact,
    required this.desktop,
    this.nowKst,
  });

  final DashboardController controller;
  final bool compact;
  final bool desktop;
  final DateTime Function()? nowKst;

  @override
  Widget build(BuildContext context) {
    final ko = controller.strings.isKorean;
    final feed = controller.todayAiDecisions;
    final slots = feed.slots;
    final executed = feed.executedSlots;
    final latest = executed.isNotEmpty ? executed.first : slots.firstOrNull;
    final previous = [
      ...slots.where((slot) => slot != latest && !slot.isPending),
      ...feed.executionHistory,
    ];
    final upcoming = slots.where((slot) => slot != latest && slot.isPending);
    final timeline = executed.isNotEmpty ? executed.take(4) : slots.take(1);
    final message = controller.todayAiDecisionsError != null
        ? (ko
            ? controller.todayAiDecisionsError
            : 'AI decisions are unavailable.')
        : slots.isEmpty
            ? (ko ? '오늘의 프로필 슬롯 결과가 없습니다.' : 'No profile decisions today.')
            : null;
    final extra = <Widget>[
      if (desktop &&
          latest != null &&
          message == null &&
          controller.todayAiDecisionsLoaded)
        _TodayDecisionSlot(
            controller: controller,
            slot: latest,
            showAnalysisAction: true,
            showDiagnosticCodes: true),
      if (CV3ShadowResult.slotStatus(feed.shadowAnalysisStatus)
          case final status?)
        Text(status),
      if (feed.cV3Shadow.isNotEmpty)
        ExpansionTile(
          key: const ValueKey('home-c-v3-shadow'),
          tilePadding: EdgeInsets.zero,
          title: Text(ko ? 'C V3 섀도 분석' : 'Pattern C V3 shadow analysis'),
          children: [
            for (final row in feed.cV3Shadow) CV3ShadowResult(row: row),
          ],
        ),
      if (controller.todayAiDecisionsLoaded &&
          message == null &&
          previous.isNotEmpty) ...[
        const SizedBox(height: 8),
        Text(ko ? '이전 슬롯 실행 이력' : 'Previous slots'),
        for (final slot in previous)
          _TodayDecisionSlot(
              controller: controller, slot: slot, showDiagnosticCodes: desktop),
      ],
      if (controller.todayAiDecisionsLoaded &&
          message == null &&
          upcoming.isNotEmpty) ...[
        const SizedBox(height: 8),
        Text(ko ? '예정된 분석' : 'Upcoming analyses'),
        for (final slot in upcoming)
          _TodayDecisionSlot(
              controller: controller, slot: slot, showDiagnosticCodes: desktop),
      ],
    ];
    return SectionCard(
      key: const ValueKey('home-latest-ai-decision-card-surface'),
      padding: desktop
          ? const EdgeInsets.all(AppTheme.desktopGap)
          : const EdgeInsets.fromLTRB(14, 12, 14, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(Icons.auto_awesome_outlined,
                  size: 20, color: desktop ? AppTheme.desktopAccent : null),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  desktop
                      ? (ko ? '오늘의 분석 타임라인' : 'Daily analysis timeline')
                      : ko
                          ? (compact ? '최신 AI 판단' : '오늘의 AI 판단')
                          : 'Latest AI decision',
                  style: desktop
                      ? Theme.of(context).textTheme.titleLarge
                      : const TextStyle(fontWeight: FontWeight.w800),
                ),
              ),
              if (desktop && feed.tradeDateKst.isNotEmpty)
                Text(feed.tradeDateKst,
                    style: Theme.of(context).textTheme.bodySmall),
              if (!compact && feed.profileName?.trim().isNotEmpty == true)
                Flexible(
                  child: Text(
                    feed.profileName!,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: Colors.white60, fontSize: 12),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 6),
          if (!compact && feed.tradeDateKst.isNotEmpty)
            Text('${feed.tradeDateKst} · KST',
                style: const TextStyle(color: Colors.white60, fontSize: 12)),
          if (feed.orderReconciliation != null)
            KisOrderReconciliationStatus(status: feed.orderReconciliation!),
          if (!controller.todayAiDecisionsLoaded &&
              controller.todayAiDecisionsError == null)
            Text(
              ko ? '오늘의 슬롯 분석 결과를 불러오는 중...' : 'Loading today’s AI decisions…',
              style: const TextStyle(color: Colors.white60),
            )
          else if (message != null)
            Text(
              message,
              key: const ValueKey('home-ai-today-empty'),
              style: const TextStyle(color: Colors.white60),
            )
          else if (desktop)
            _DailyAnalysisTimeline(controller: controller, slots: timeline)
          else if (latest != null)
            _TodayDecisionSlot(
                controller: controller,
                slot: latest,
                showAnalysisAction: compact),
          if (compact && extra.isNotEmpty)
            ExpansionTile(
              key: const ValueKey('home-ai-slot-history'),
              tilePadding: EdgeInsets.zero,
              title: Text(ko ? '분석 이력 및 상세' : 'Analysis history and details'),
              expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
              children: extra,
            )
          else if (!compact)
            ...extra,
        ],
      ),
    );
  }
}

class _DailyAnalysisTimeline extends StatelessWidget {
  const _DailyAnalysisTimeline({required this.controller, required this.slots});

  final DashboardController controller;
  final Iterable<AutomationTodayDecisionSlot> slots;

  @override
  Widget build(BuildContext context) {
    final ko = controller.strings.isKorean;
    final text = Theme.of(context).textTheme;
    Widget cell(Widget child) => Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
          child: child,
        );
    return Table(
      key: const ValueKey('home-daily-analysis-timeline'),
      defaultVerticalAlignment: TableCellVerticalAlignment.middle,
      columnWidths: const {
        0: FlexColumnWidth(1),
        1: FlexColumnWidth(2.55),
        2: FlexColumnWidth(1.45),
        3: FlexColumnWidth(5),
      },
      border: const TableBorder(
        horizontalInside: BorderSide(color: AppTheme.desktopBorder),
        bottom: BorderSide(color: AppTheme.desktopBorder),
      ),
      children: [
        TableRow(
          decoration: BoxDecoration(
              color: AppTheme.desktopRaised,
              borderRadius: BorderRadius.circular(7)),
          children: [
            for (final title in ko
                ? ['시간 (KST)', '종목', '결과', '판단 사유']
                : ['Slot (KST)', 'Symbol', 'Result', 'Decision reason'])
              cell(Text(title, style: text.labelMedium)),
          ],
        ),
        for (final slot in slots)
          TableRow(
              key: ValueKey('home-timeline-slot-${slot.schedulerSlot}'),
              children: [
                cell(Text(slot.schedulerSlot, style: text.labelLarge)),
                cell(Text(slot.symbol?.trim().isNotEmpty == true
                    ? _displaySymbol(controller, slot.symbol!, slot.symbolName)
                    : (ko ? '종목 없음' : 'No symbol'))),
                cell(_TimelineStatus(
                    key: ValueKey('home-timeline-result-${slot.schedulerSlot}'),
                    slot: slot,
                    ko: ko)),
                cell(
                    Text(_timelineReason(slot, ko: ko), style: text.bodySmall)),
              ]),
      ],
    );
  }
}

bool _analysisFailed(AutomationTodayDecisionSlot slot) =>
    slot.status.trim().toLowerCase() == 'failed' ||
    slot.analysisStatus?.trim().toLowerCase() == 'failed' ||
    slot.analysisExecutionStatus?.trim().toLowerCase() == 'failed';

String _timelineReason(AutomationTodayDecisionSlot slot, {required bool ko}) {
  if (slot.executionReasonCode == 'scheduler_task_expired_before_buy') {
    return ko
        ? '제한 시간 안에 매수 단계까지 진행하지 못했습니다.'
        : 'The task expired before it reached the buy step.';
  }
  final label = slot.executionReasonLabel(english: !ko);
  if (label != null) return label;
  for (final reason in [
    slot.orderBlockReason,
    slot.finalFailureReason,
    slot.reason,
    slot.aiReason
  ]) {
    if (reason != null && reason.trim().contains(' ')) return reason.trim();
  }
  if (_analysisFailed(slot)) {
    return ko
        ? '분석을 완료하지 못했습니다. 자세한 사유는 상세에서 확인할 수 있습니다.'
        : 'Analysis did not complete. See details for the recorded reason.';
  }
  if (slot.isPending) return ko ? '분석 대기 중입니다.' : 'Waiting for analysis.';
  return ko
      ? '상세에서 판단 근거를 확인할 수 있습니다.'
      : 'See the analysis details for the recorded reason.';
}

class _TimelineStatus extends StatelessWidget {
  const _TimelineStatus({super.key, required this.slot, required this.ko});

  final AutomationTodayDecisionSlot slot;
  final bool ko;

  @override
  Widget build(BuildContext context) {
    final (label, color) = switch (slot) {
      _ when _analysisFailed(slot) => (ko ? '실패' : 'Failed', AppTheme.danger),
      _ when slot.isPending => (ko ? '대기' : 'Pending', AppTheme.desktopMuted),
      _ when slot.isPositionRefreshPending => (
          ko ? '재시도 대기' : 'Retry pending',
          AppTheme.warning
        ),
      _ when slot.isAnalysisHold => (ko ? '보류' : 'Hold', AppTheme.desktopMuted),
      _ when slot.isScheduleComplete => (
          ko ? '완료' : 'Complete',
          AppTheme.desktopMuted
        ),
      _ when slot.executionBlocked || slot.isEntryRecoveryBlocked => (
          ko ? '차단' : 'Blocked',
          AppTheme.warning
        ),
      _ => switch ((slot.action ?? slot.signalStatus)?.toUpperCase()) {
          'BUY' => (ko ? '매수' : 'Buy', AppTheme.positive),
          'SELL' => (ko ? '매도' : 'Sell', AppTheme.desktopAccent),
          'HOLD' => (ko ? '보류' : 'Hold', AppTheme.desktopMuted),
          _ => (ko ? '미확인' : 'Unknown', AppTheme.desktopMuted),
        },
    };
    return Align(
      alignment: Alignment.centerLeft,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
        decoration: BoxDecoration(
            color: color.withValues(alpha: .12),
            borderRadius: BorderRadius.circular(6)),
        child: Text(label,
            style: Theme.of(context)
                .textTheme
                .labelMedium
                ?.copyWith(color: color, fontWeight: FontWeight.w700)),
      ),
    );
  }
}

class _TodayDecisionSlot extends StatelessWidget {
  const _TodayDecisionSlot({
    required this.controller,
    required this.slot,
    this.showAnalysisAction = false,
    this.showDiagnosticCodes = false,
  });

  final DashboardController controller;
  final AutomationTodayDecisionSlot slot;
  final bool showAnalysisAction;
  final bool showDiagnosticCodes;

  @override
  Widget build(BuildContext context) {
    final english = controller.appLanguage.languageCode == 'en';
    final failed = _analysisFailed(slot);
    final executionStatus = slot.executionBlocked
        ? 'BLOCKED'
        : slot.orderSubmitted
            ? (slot.fillConfirmed ? 'FILLED' : 'SUBMITTED')
            : slot.analysisPassed
                ? 'ANALYZED'
                : null;
    final status = failed
        ? 'FAILED'
        : slot.isAnalysisHold
            ? 'HOLD'
            : slot.isScheduleComplete
                ? 'DONE'
                : slot.isPositionRefreshPending
                    ? 'RETRY_PENDING'
                    : slot.isEntryRecoveryBlocked
                        ? (slot.hasPositionOrEntryBlock ||
                                slot.hasExecutionSummary
                            ? 'BLOCKED'
                            : 'UNKNOWN')
                        : slot.hasResult
                            ? (executionStatus ??
                                    slot.signalStatus ??
                                    slot.action ??
                                    'HOLD')
                                .toUpperCase()
                            : slot.isPending
                                ? '\uBD84\uC11D \uC804'
                                : slot.hasAnalysisResult
                                    ? 'HOLD'
                                    : '\uBD84\uC11D \uACB0\uACFC \uC5C6\uC74C';
    final action = slot.action?.toUpperCase();
    final showAction = !failed &&
        showAnalysisAction &&
        action != status &&
        const {'BUY', 'SELL', 'HOLD'}.contains(action);
    final symbol = slot.symbol?.trim() ?? '';
    final display = failed
        ? (english ? 'Analysis failed' : '분석 실행 실패')
        : slot.isScheduleComplete
            ? (english ? 'Today\'s analyses finished' : '오늘 분석 종료')
            : slot.executionReasonCode == 'no_gpt_completed_execution_candidate'
                ? (english
                    ? 'No eligible completed AI candidate'
                    : 'AI 분석 완료 후보 없음')
                : slot.isAiScoreHold
                    ? '${slot.hasResult ? '${_displaySymbol(controller, symbol, slot.symbolName)} · ' : ''}'
                        '${english ? 'AI score below threshold' : 'AI 점수 미달 · 매수 보류'}'
                    : slot.executionReasonCode == 'unresolved_entry_limit_hit'
                        ? (english
                            ? 'Unresolved entry limit'
                            : '미완료 매수 주문 한도 차단')
                        : slot.executionReasonCode ==
                                'account_snapshot_unavailable'
                            ? (english
                                ? 'Account snapshot unavailable'
                                : '계좌 조회 확인 미완료')
                            : slot.isPositionRefreshPending
                                ? (english ? 'Checking positions' : '포지션 확인 중')
                                : slot.isEntryRecoveryBlocked &&
                                        !slot.hasResult &&
                                        slot.symbol == null
                                    ? (slot.hasPositionOrEntryBlock
                                        ? (english
                                            ? 'Entry blocked'
                                            : '매수 진입 차단')
                                        : (english
                                            ? 'Review execution result'
                                            : '실행 결과 확인'))
                                    : slot.hasResult || slot.symbol != null
                                        ? _displaySymbol(
                                            controller, symbol, slot.symbolName)
                                        : slot.isPending
                                            ? '\uBD84\uC11D \uB300\uAE30'
                                            : slot.hasAnalysisResult
                                                ? '\uC815\uC0C1 \uBD84\uC11D \uC644\uB8CC'
                                                : '\uBD84\uC11D \uACB0\uACFC \uC5C6\uC74C';
    final analysisScore = [
      if (slot.gptAnalysisStatus != null) 'GPT ${slot.gptAnalysisStatus}',
      if (slot.gptBuyScore != null) 'GPT ${_number(slot.gptBuyScore!)}',
      if (slot.finalBuyScore != null) 'Final Buy ${slot.finalBuyScore!}',
      if (slot.finalSellScore != null) 'Sell ${slot.finalSellScore!}',
      if (slot.confidence != null) 'Confidence ${_number(slot.confidence!)}',
    ].join(' · ');
    final executionExplanation = slot.executionReasonLabel(english: english) ??
        (slot.hasExecutionSummary ? slot.executionReasonCode : null);
    final score = executionExplanation ??
        (failed
            ? [
                slot.failureStage == 'account_snapshot'
                    ? (english ? 'Account snapshot failed' : '계좌 조회 실패')
                    : (slot.failureStage ??
                        (english ? 'Analysis failed' : '분석 실행 실패')),
                if (slot.httpStatus != null) 'HTTP ${slot.httpStatus}',
              ].join(' · ')
            : slot.isPositionRefreshPending
                ? (english
                    ? 'This slot resumes after positions are confirmed.'
                    : '포지션 확인 후 이 슬롯의 분석을 재개합니다.')
                : slot.isEntryRecoveryBlocked
                    ? (english
                        ? 'Review the recorded execution reason.'
                        : '기록된 실행 사유를 확인해 주세요.')
                    : slot.hasResult
                        ? analysisScore
                        : slot.isPending
                            ? '\uC774 \uC2AC\uB86F\uC740 \uBD84\uC11D \uB300\uAE30 \uC911\uC785\uB2C8\uB2E4.'
                            : slot.isQuantHold
                                ? 'C \uAE30\uC900 \uC815\uB7C9 \uD1B5\uACFC \uD6C4\uBCF4 \uC5C6\uC74C \u00B7 GPT \uBD84\uC11D \uBBF8\uC2E4\uD589'
                                : '\uBD84\uC11D \uACB0\uACFC\uAC00 \uC5C6\uC2B5\uB2C8\uB2E4.');
    final reason = [
      slot.reason,
      if (!slot.isAnalysisHold || slot.isAiScoreHold) slot.aiReason,
      if (!slot.isAnalysisHold && !slot.isScheduleComplete)
        slot.finalFailureReason,
    ]
        .whereType<String>()
        .where((value) => value.trim().isNotEmpty)
        .toSet()
        .join(' · ');
    final diagnosticCodes = {
      if (slot.executionReasonCode case final code?
          when RegExp(r'^[a-zA-Z0-9]+_[a-zA-Z0-9_]+$').hasMatch(code))
        code,
      if (failed && slot.failureStage != null) slot.failureStage!,
      if (failed && slot.httpStatus != null) 'HTTP ${slot.httpStatus}',
    };
    final timestamp = parseTimestampToKst(slot.createdAtKst ??
        slot.createdAt ??
        slot.schedulerFinishedAt ??
        slot.scheduledAt);
    final timeText = timestamp == null
        ? ''
        : ' · ${timestamp.year}-${timestamp.month.toString().padLeft(2, '0')}-${timestamp.day.toString().padLeft(2, '0')} '
            '${timestamp.hour.toString().padLeft(2, '0')}:${timestamp.minute.toString().padLeft(2, '0')} KST';

    return Container(
      key: ValueKey('home-ai-slot-card-${slot.schedulerSlot}'),
      width: double.infinity,
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.045),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: Colors.white12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '${slot.schedulerSlot} · ${showAction ? '$action · ' : ''}$status$timeText',
            style: TextStyle(
              color: failed ? AppTheme.danger : Colors.white70,
              fontSize: 12,
              fontWeight: FontWeight.w800,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            display,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 3),
          Text(
            score,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(color: Colors.white70, fontSize: 12),
          ),
          if (executionExplanation != null && analysisScore.isNotEmpty)
            Text(
              analysisScore,
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
          if (slot.hasExecutionSummary && !failed)
            _ExecutionSummary(slot: slot, english: english)
          else if ((!failed && slot.hasAnalysisResult) ||
              slot.orderBlockReason != null ||
              slot.orderStatus != 'NOT SUBMITTED') ...[
            const SizedBox(height: 3),
            if (!failed)
              Text(
                '${english ? 'AI decision' : 'AI 판단'}: ${slot.aiDecision ?? (slot.action ?? 'HOLD').toUpperCase()}',
                style: const TextStyle(color: Colors.white70, fontSize: 12),
              ),
            Text(
              '${english ? 'Order' : '주문 상태'}: ${slot.orderStatus}'
              '${slot.fillStatus == null || slot.fillStatus == slot.orderStatus ? '' : ' · ${english ? 'Fill' : '체결 상태'}: ${slot.fillStatus}'}',
              key: ValueKey('home-ai-order-status-${slot.schedulerSlot}'),
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
            if (slot.orderBlockReason != null)
              Text(
                '${english ? 'Order reason' : '주문 원인'}: ${slot.orderBlockReason}',
                style: const TextStyle(color: Colors.white60, fontSize: 12),
              ),
          ],
          if (reason.isNotEmpty &&
              !slot.hasExecutionSummary &&
              (!showDiagnosticCodes || !diagnosticCodes.contains(reason))) ...[
            const SizedBox(height: 3),
            Text(
              reason,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(color: Colors.white60, fontSize: 12),
            ),
          ],
          if (showDiagnosticCodes && diagnosticCodes.isNotEmpty)
            Text(
              '${english ? 'Diagnostics' : '진단 코드'} · ${diagnosticCodes.join(' · ')}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          if (slot.finalRankedTop5.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              'Runtime Quant ${slot.runtimeQuantCandidateCount} · GPT ${slot.gptCompletedSymbols.length}/${slot.gptTargetSymbols.length} · Final #1 ${slot.finalSelectedSymbol ?? '-'}',
              style: const TextStyle(color: Colors.white54, fontSize: 11),
            ),
            Material(
              type: MaterialType.transparency,
              child: ExpansionTile(
                key: ValueKey('home-ai-final-top5-${slot.schedulerSlot}'),
                tilePadding: EdgeInsets.zero,
                childrenPadding: EdgeInsets.zero,
                title: const Text(
                  '최종 Top5',
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700),
                ),
                children: [
                  for (var i = 0; i < slot.finalRankedTop5.length; i++)
                    _CandidateDetailRow(
                      rank: i + 1,
                      candidate: slot.finalRankedTop5[i],
                      controller: controller,
                    ),
                ],
              ),
            ),
          ],
          if (slot.auditCandidates.isNotEmpty)
            Material(
              type: MaterialType.transparency,
              child: ExpansionTile(
                key: ValueKey('home-ai-score-gates-${slot.schedulerSlot}'),
                tilePadding: EdgeInsets.zero,
                childrenPadding: EdgeInsets.zero,
                title: Text(
                  slot.scoreGateCandidates.isNotEmpty
                      ? 'A Top5 C/GPT score gate audit'
                      : slot.isQuantHold
                          ? '후보 분석 결과'
                          : 'GPT 분석 결과',
                  style: const TextStyle(
                      fontSize: 12, fontWeight: FontWeight.w700),
                ),
                children: [
                  for (var i = 0; i < slot.auditCandidates.length; i++)
                    _CandidateDetailRow(
                      rank: i + 1,
                      candidate: slot.auditCandidates[i],
                      controller: controller,
                    ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

class _ExecutionSummary extends StatelessWidget {
  const _ExecutionSummary({required this.slot, required this.english});

  final AutomationTodayDecisionSlot slot;
  final bool english;

  @override
  Widget build(BuildContext context) {
    final unknown = english ? 'Unavailable' : '확인 불가';
    final analysis = slot.analysisPassed
        ? (english ? 'Passed' : '통과')
        : slot.isAnalysisHold
            ? 'HOLD'
            : slot.gptAnalysisStatus == 'completed' || slot.hasAnalysisResult
                ? (english ? 'Completed' : '완료')
                : unknown;
    final execution = slot.executionHold
        ? 'HOLD'
        : slot.executionBlocked
            ? (english ? 'Blocked' : '차단')
            : slot.orderSubmitted
                ? (slot.fillConfirmed
                    ? (english ? 'Fill confirmed' : '체결 확인')
                    : (english ? 'Order submitted' : '매수 제출'))
                : slot.buyExecutionAllowed == false
                    ? (english ? 'Not allowed' : '실행 불가')
                    : (english ? 'Unconfirmed' : '미확인');
    final submitted = slot.orderSubmitted
        ? (english ? 'Submitted' : '제출')
        : slot.realOrderSubmitted == false || slot.brokerSubmitCalled == false
            ? (english ? 'Not submitted' : '미제출')
            : unknown;
    final fill = slot.fillConfirmed
        ? (english ? 'Confirmed' : '확인')
        : slot.orderStatus == 'PARTIALLY FILLED'
            ? (english ? 'Partial fill' : '부분 체결')
            : (english ? 'Unconfirmed' : '미확인');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const SizedBox(height: 4),
        Wrap(spacing: 12, runSpacing: 3, children: [
          Text('${english ? 'AI analysis' : 'AI 분석'}: $analysis',
              key: ValueKey('home-ai-analysis-status-${slot.schedulerSlot}'),
              style: TextStyle(
                  color:
                      slot.analysisPassed ? Colors.tealAccent : Colors.white70,
                  fontSize: 12)),
          Text('${english ? 'Actual BUY' : '실제 매수'}: $execution',
              key: ValueKey('home-ai-execution-status-${slot.schedulerSlot}'),
              style: TextStyle(
                  color: slot.executionBlocked && !slot.isAnalysisHold
                      ? Colors.amberAccent
                      : Colors.white70,
                  fontSize: 12)),
        ]),
        Text(
            '${english ? 'Order' : '주문'}: $submitted · ${english ? 'Fill' : '체결'}: $fill',
            key: ValueKey('home-ai-order-status-${slot.schedulerSlot}'),
            style: const TextStyle(color: Colors.white60, fontSize: 12)),
        if (slot.hasCalendarGapScores)
          Material(
            type: MaterialType.transparency,
            child: ExpansionTile(
              key: ValueKey('home-ai-execution-details-${slot.schedulerSlot}'),
              tilePadding: EdgeInsets.zero,
              childrenPadding: EdgeInsets.zero,
              dense: true,
              title: Text(english ? 'Applied score thresholds' : '적용 점수 상세',
                  style: const TextStyle(fontSize: 12)),
              children: [
                _scoreRow(english ? 'C quant score' : 'C 퀀트 점수',
                    slot.quantCScore, unknown),
                _scoreRow(english ? 'Required C score' : '필요한 C 점수',
                    slot.requiredCScore, unknown),
                if (slot.quantCScore != null && slot.requiredCScore != null)
                  _scoreRow(
                      english ? 'Shortfall' : '부족 점수',
                      (slot.requiredCScore! - slot.quantCScore!)
                          .clamp(0, double.infinity)
                          .toDouble(),
                      unknown),
                _scoreRow(
                    english ? 'Final buy score' : '최종 매수 점수',
                    slot.calendarGapFinalBuyScore ?? slot.finalBuyScore,
                    unknown),
                _scoreRow(english ? 'Required final score' : '필요한 최종 점수',
                    slot.requiredFinalScore, unknown),
                if ((slot.calendarGapFinalBuyScore ?? slot.finalBuyScore) !=
                        null &&
                    slot.requiredFinalScore != null)
                  Text(
                      '${english ? 'Final score result' : '최종 점수 결과'}: '
                      '${(slot.calendarGapFinalBuyScore ?? slot.finalBuyScore)! >= slot.requiredFinalScore! ? (english ? 'Passed' : '통과') : (english ? 'Below threshold' : '미달')}',
                      style:
                          const TextStyle(color: Colors.white70, fontSize: 12)),
              ],
            ),
          ),
      ],
    );
  }

  Widget _scoreRow(String label, double? score, String unknown) => Align(
        alignment: Alignment.centerLeft,
        child: Text('$label: ${score?.toStringAsFixed(2) ?? unknown}',
            style: const TextStyle(color: Colors.white70, fontSize: 12)),
      );
}

class _HomeAiDecisionDialog extends StatefulWidget {
  const _HomeAiDecisionDialog({required this.controller, this.nowKst});

  final DashboardController controller;
  final DateTime Function()? nowKst;

  @override
  State<_HomeAiDecisionDialog> createState() => _HomeAiDecisionDialogState();
}

class _HomeAiDecisionDialogState extends State<_HomeAiDecisionDialog> {
  int _selectedSlot = 0;

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    final slots = _slots(controller);
    final selectedSlotIndex = slots.isEmpty
        ? 0
        : (_selectedSlot >= slots.length ? slots.length - 1 : _selectedSlot);
    final selectedSlot = slots.isEmpty ? null : slots[selectedSlotIndex];
    final todayFeedActive = controller.todayAiDecisionsRequested ||
        controller.todayAiDecisionsLoaded ||
        controller.todayAiDecisionsError != null;
    AutomationTodayDecisionSlot? selectedTodaySlot;
    if (todayFeedActive && selectedSlot != null) {
      for (final slot in controller.todayAiDecisions.slots) {
        if (slot.schedulerSlot == selectedSlot) {
          selectedTodaySlot = slot;
          break;
        }
      }
    }
    final candidates = todayFeedActive
        ? (selectedTodaySlot?.finalRankedTop5.isNotEmpty == true
            ? selectedTodaySlot!.finalRankedTop5
            : selectedTodaySlot?.auditCandidates ?? const <Candidate>[])
        : (selectedSlot == null
                ? _latestCandidates(controller)
                : _candidatesForSlot(
                    controller,
                    selectedSlot,
                    nowKst: widget.nowKst,
                  ))
            .take(5)
            .toList();
    final blockReason = _blockReasonForSlot(
      controller,
      selectedSlot,
      nowKst: widget.nowKst,
    );
    return AlertDialog(
      key: const ValueKey('home-ai-decision-detail-dialog'),
      title: const Text('오늘의 AI 판단'),
      content: SizedBox(
        width: 680,
        child: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (slots.length > 1) ...[
                const Text('분석 슬롯',
                    style: TextStyle(fontWeight: FontWeight.w800)),
                const SizedBox(height: 8),
                Wrap(
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    for (var i = 0; i < slots.length; i++)
                      ChoiceChip(
                        key: ValueKey('home-ai-slot-${slots[i]}'),
                        label: Text(slots[i]),
                        selected: selectedSlotIndex == i,
                        onSelected: (_) => setState(() => _selectedSlot = i),
                      ),
                  ],
                ),
                const SizedBox(height: 14),
                const Text(
                  '\uD604\uC7AC API\uAC00 \uC81C\uACF5\uD558\uB294 \uCD5C\uC2E0 \uC2E4\uC81C \uD6C4\uBCF4\uB9CC \uD45C\uC2DC\uD569\uB2C8\uB2E4. \uC2AC\uB86F\uBCC4 \uACB0\uACFC\uAC00 \uC81C\uACF5\uB418\uBA74 \uC120\uD0DD\uD55C \uC2AC\uB86F\uC5D0 \uB9DE\uAC8C \uD45C\uC2DC\uD569\uB2C8\uB2E4.',
                  style: TextStyle(color: Colors.white60, height: 1.35),
                ),
                const SizedBox(height: 8),
                Text('${slots[selectedSlotIndex]} 슬롯의 최신 응답',
                    style: const TextStyle(color: Colors.white70)),
                const SizedBox(height: 10),
              ],
              if (candidates.isEmpty)
                Text(
                  _emptyStateMessage(controller, nowKst: widget.nowKst),
                  key: const ValueKey('home-ai-no-candidates'),
                )
              else
                for (var i = 0; i < candidates.length; i++)
                  _CandidateDetailRow(
                    rank: i + 1,
                    candidate: candidates[i],
                    controller: controller,
                  ),
              if (blockReason.isNotEmpty) ...[
                const SizedBox(height: 12),
                _BlockedReason(
                  reason: blockReason,
                ),
              ],
            ],
          ),
        ),
      ),
      actions: [
        TextButton(
          key: const ValueKey('home-ai-detail-close'),
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('닫기'),
        ),
      ],
    );
  }
}

class _CandidateDetailRow extends StatelessWidget {
  const _CandidateDetailRow({
    required this.rank,
    required this.candidate,
    required this.controller,
  });

  final int rank;
  final Candidate candidate;
  final DashboardController controller;

  @override
  Widget build(BuildContext context) {
    final score = _candidateScoreLine(candidate);
    final reason = _shortCandidateReason(candidate);
    return Container(
      key: ValueKey('home-ai-candidate-$rank'),
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.05),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: Colors.white12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '$rank. ${_displaySymbol(controller, candidate.symbol, candidate.name)}',
            style: const TextStyle(fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 4),
          Text(score, style: const TextStyle(color: Colors.white70)),
          if (reason.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(reason, style: const TextStyle(color: Colors.white60)),
          ],
          if (candidate.blockReason?.trim().isNotEmpty == true ||
              candidate.blockReasons.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 5),
              child: Text(
                _translateBlockReason(
                  candidate.blockReason ?? candidate.blockReasons.first,
                ),
                style: const TextStyle(color: Colors.orangeAccent),
              ),
            ),
        ],
      ),
    );
  }
}

class _BlockedReason extends StatelessWidget {
  const _BlockedReason({required this.reason});

  final String reason;

  @override
  Widget build(BuildContext context) {
    return Container(
      key: const ValueKey('home-ai-blocked-reason'),
      width: double.infinity,
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: Colors.orangeAccent.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(8),
      ),
      child: Text('차단 사유: ${_translateBlockReason(reason)}'),
    );
  }
}

List<Candidate> _candidates(WatchlistRunResult result) {
  final primary = result.finalRankedCandidates.isNotEmpty
      ? result.finalRankedCandidates
      : result.topQuantCandidates;
  final seen = <String>{};
  return [
    for (final candidate in primary)
      if (candidate.symbol.isNotEmpty && seen.add(candidate.symbol)) candidate,
  ];
}

class _HomeDecisionSnapshot {
  const _HomeDecisionSnapshot({
    required this.atKst,
    required this.candidate,
    required this.reason,
  });

  final DateTime atKst;
  final Candidate candidate;
  final String reason;
}

List<Candidate> _latestCandidates(DashboardController controller) {
  if (controller.showingOfflineFallback) return const [];
  final snapshots = _recentSnapshots(controller)
    ..sort((a, b) => b.atKst.compareTo(a.atKst));
  final recent = _dedupeCandidates(
    snapshots.map((snapshot) => snapshot.candidate),
  );
  if (recent.isNotEmpty) return recent;
  // Once the owner-scoped activity request completed, an empty feed is an
  // explicit no-result state; do not resurrect an unrelated/stale run result.
  if (controller.homeRecentActivityLoaded) return const [];
  return _candidates(controller.runResult);
}

List<Candidate> _candidatesForSlot(
  DashboardController controller,
  String slot, {
  DateTime Function()? nowKst,
}) {
  if (controller.showingOfflineFallback) return const [];
  final targetMinutes = _slotMinutes(slot);
  if (targetMinutes == null) return _latestCandidates(controller);

  final matches = _matchingSnapshots(
    controller,
    targetMinutes,
    nowKst: nowKst,
  );
  final recent = _dedupeCandidates(
    matches.map((snapshot) => snapshot.candidate),
  );
  if (recent.isNotEmpty) return recent;

  final latestAt = parseTimestampToKst(controller.runResult.createdAt);
  final today = nowKst?.call() ?? currentKst();
  if (latestAt != null &&
      _sameKstDate(latestAt, today) &&
      _withinSlotTolerance(latestAt, targetMinutes)) {
    return _candidates(controller.runResult);
  }

  // Isolated previews and direct run-result views may not have loaded the
  // recent activity list yet. Preserve that already-supported local view.
  if (!controller.homeRecentActivityLoaded) {
    return _candidates(controller.runResult);
  }
  return const [];
}

String _blockReasonForSlot(
  DashboardController controller,
  String? slot, {
  DateTime Function()? nowKst,
}) {
  if (slot != null) {
    final targetMinutes = _slotMinutes(slot);
    if (targetMinutes != null) {
      final matches = _matchingSnapshots(
        controller,
        targetMinutes,
        nowKst: nowKst,
      );
      for (final match in matches) {
        if (match.reason.trim().isNotEmpty) return match.reason.trim();
      }
    }
  }
  return controller.runResult.triggerBlockReason.trim();
}

String _emptyStateMessage(
  DashboardController controller, {
  DateTime Function()? nowKst,
}) {
  if (controller.showingOfflineFallback ||
      controller.homeRecentActivityError != null) {
    return '최근 스케줄러 실행 정보를 불러오지 못했습니다.';
  }
  final today = nowKst?.call() ?? currentKst();
  final hasTodayRun = _recentSnapshots(controller)
          .any((snapshot) => _sameKstDate(snapshot.atKst, today)) ||
      _sameKstDate(
        parseTimestampToKst(controller.runResult.createdAt),
        today,
      );
  if (!hasTodayRun) return '오늘 실행된 스케줄러 분석이 없습니다.';
  return '오늘 실행은 있었지만 이 슬롯에 표시할 후보 데이터가 없습니다.';
}

List<_HomeDecisionSnapshot> _recentSnapshots(
  DashboardController controller,
) {
  final snapshots = <_HomeDecisionSnapshot>[];
  for (final run in controller.automationRecentRuns) {
    if (!_isHomeKisRecord(controller, run.provider, run.market)) continue;
    final atKst = parseTimestampToKst(run.createdAt);
    final candidate = _candidateFromRun(run);
    if (atKst == null || candidate == null) continue;
    snapshots.add(
      _HomeDecisionSnapshot(
        atKst: atKst,
        candidate: candidate,
        reason: run.reason,
      ),
    );
  }
  for (final signal in controller.automationRecentSignals) {
    if (!_isHomeKisRecord(controller, signal.provider, signal.market)) {
      continue;
    }
    final atKst = parseTimestampToKst(signal.createdAt);
    final candidate = _candidateFromSignal(signal);
    if (atKst == null || candidate == null) continue;
    snapshots.add(
      _HomeDecisionSnapshot(
        atKst: atKst,
        candidate: candidate,
        reason: signal.reason,
      ),
    );
  }
  return snapshots;
}

List<_HomeDecisionSnapshot> _matchingSnapshots(
  DashboardController controller,
  int targetMinutes, {
  DateTime Function()? nowKst,
}) {
  final today = nowKst?.call() ?? currentKst();
  final matches = _recentSnapshots(controller)
      .where(
        (snapshot) =>
            _sameKstDate(snapshot.atKst, today) &&
            _withinSlotTolerance(snapshot.atKst, targetMinutes),
      )
      .toList();
  matches.sort((a, b) {
    final distance = _slotDistance(a.atKst, targetMinutes)
        .compareTo(_slotDistance(b.atKst, targetMinutes));
    if (distance != 0) return distance;
    return b.atKst.compareTo(a.atKst);
  });
  return matches;
}

Candidate? _candidateFromRun(TradingLogItem run) {
  final symbol = run.symbol.trim();
  if (symbol.isEmpty ||
      symbol.toUpperCase() == 'UNKNOWN' ||
      symbol.toUpperCase() == 'NONE') {
    return null;
  }
  final action = run.action.trim().isEmpty ? 'hold' : run.action.trim();
  return Candidate(
    symbol: symbol,
    score: run.finalBuyScore?.round(),
    note: run.reason,
    entryReady: action.toLowerCase() == 'buy',
    actionHint: action,
    blockReason: null,
    finalBuyScore: run.finalBuyScore,
    finalScore: run.finalBuyScore,
    buyScore: run.finalBuyScore,
    action: action,
    result: run.result,
    status: run.result,
    reason: run.reason,
  );
}

Candidate? _candidateFromSignal(SignalLogItem signal) {
  final symbol = signal.symbol.trim();
  if (symbol.isEmpty ||
      symbol.toUpperCase() == 'UNKNOWN' ||
      symbol.toUpperCase() == 'NONE') {
    return null;
  }
  final action = signal.action.trim().isEmpty ? 'hold' : signal.action.trim();
  return Candidate(
    symbol: symbol,
    score: signal.buyScore?.round(),
    note: signal.reason,
    entryReady: action.toLowerCase() == 'buy',
    actionHint: action,
    blockReason: null,
    buyScore: signal.buyScore,
    action: action,
    result: signal.result,
    status: signal.signalStatus,
    reason: signal.reason,
  );
}

List<Candidate> _dedupeCandidates(Iterable<Candidate> values) {
  final seen = <String>{};
  return [
    for (final candidate in values)
      if (candidate.symbol.trim().isNotEmpty &&
          seen.add(candidate.symbol.trim()))
        candidate,
  ];
}

bool _isHomeKisRecord(
  DashboardController controller,
  String provider,
  String market,
) {
  if (!controller.isKisSelected) return true;
  return provider.trim().toLowerCase() == 'kis' ||
      market.trim().toUpperCase() == 'KR';
}

int? _slotMinutes(String value) {
  final match = RegExp(r'(\d{1,2}):(\d{2})').firstMatch(value);
  if (match == null) return null;
  final hour = int.tryParse(match.group(1)!);
  final minute = int.tryParse(match.group(2)!);
  if (hour == null || minute == null || hour > 23 || minute > 59) {
    return null;
  }
  return hour * 60 + minute;
}

bool _withinSlotTolerance(DateTime value, int targetMinutes) =>
    _slotDistance(value, targetMinutes) <= 15 * 60;

int _slotDistance(DateTime value, int targetMinutes) {
  final seconds = value.hour * 60 * 60 + value.minute * 60 + value.second;
  return (seconds - targetMinutes * 60).abs();
}

bool _sameKstDate(DateTime? value, DateTime other) {
  return value != null &&
      value.year == other.year &&
      value.month == other.month &&
      value.day == other.day;
}

String _displaySymbol(
  DashboardController controller,
  String symbol,
  String? name,
) {
  if (symbol.trim().isEmpty) return '종목 데이터 없음';
  if (!controller.isKisSelected) return symbol.trim();
  final catalogName = KrStockCatalog.shared.displayName(symbol);
  final directName = name?.trim() ?? '';
  final displayName = directName.isEmpty ||
          normalizeKrSymbol(directName) == normalizeKrSymbol(symbol)
      ? catalogName
      : directName;
  return formatKrStockDisplay(
    symbol,
    name: displayName,
  );
}

String _scoreLine(Candidate? candidate, WatchlistRunResult result) {
  if (candidate == null) return 'AI 판단 데이터 없음';
  return _candidateScoreLine(candidate);
}

String _candidateScoreLine(Candidate candidate) {
  final values = <String>[];
  final gpt = candidate.gptBuyScore ?? candidate.aiBuyScore;
  final quant = candidate.quantBuyScore ?? candidate.quantScore;
  final finalScore = candidate.finalEntryScore ??
      candidate.finalBuyScore ??
      candidate.finalScore ??
      candidate.score;
  if (gpt != null) values.add('GPT ${_number(gpt)}');
  if (candidate.gptBuyScoreThreshold != null) {
    values.add('GPT min ${_number(candidate.gptBuyScoreThreshold!)}');
  }
  if (candidate.quantCScore != null) {
    final threshold = candidate.quantCThreshold;
    values.add(threshold == null
        ? 'C ${_number(candidate.quantCScore!)}'
        : 'C ${_number(candidate.quantCScore!)} / ${_number(threshold)}');
  }
  if (quant != null) values.add('Quant ${_number(quant)}');
  if (finalScore != null) values.add('Final ${_number(finalScore)}');
  if (candidate.confidence != null) {
    values.add('신뢰도 ${_number(candidate.confidence!)}');
  }
  return values.isEmpty ? '점수 데이터 없음' : values.join(' · ');
}

String _shortReason(Candidate? candidate, WatchlistRunResult result) {
  final value = candidate == null
      ? result.triggerBlockReason.isNotEmpty
          ? result.triggerBlockReason
          : result.reason
      : _shortCandidateReason(candidate);
  return value.trim().isEmpty ? '상세 보기에서 후보 정보를 확인하세요' : value.trim();
}

String _shortCandidateReason(Candidate candidate) {
  for (final value in [
    candidate.reason,
    candidate.note,
    candidate.gptReason,
    candidate.aiReason,
    candidate.whyHold,
    candidate.noOrderReason ?? '',
  ]) {
    if (value.trim().isNotEmpty) return value.trim();
  }
  return '';
}

String _number(num value) {
  final rounded = value % 1 == 0;
  return rounded ? value.toInt().toString() : value.toStringAsFixed(1);
}

List<String> _slots(DashboardController controller) {
  final status = controller.schedulerStatus;
  final values = status.effectiveProfileAnalysisTimes.isNotEmpty
      ? status.effectiveProfileAnalysisTimes
      : status.profileAnalysisTimes;
  return values.where((value) => value.trim().isNotEmpty).toList();
}

String? _latestTime(DashboardController controller) {
  final value = controller.schedulerStatus.lastProfileRunAt ??
      controller.runResult.createdAt ??
      (controller.automationRecentRuns.isEmpty
          ? null
          : controller.automationRecentRuns.first.createdAt);
  final parsed = parseTimestampToKst(value);
  if (parsed == null) return null;
  return '${parsed.hour.toString().padLeft(2, '0')}:${parsed.minute.toString().padLeft(2, '0')}';
}

String _translateBlockReason(String reason) {
  final normalized = reason.trim().toLowerCase();
  if (normalized == 'local_unresolved_sell_order' ||
      normalized == 'duplicate_open_sell_order') {
    return '이전 매도 주문의 최종 상태를 확인 중이어서 신규 매수를 보류했습니다.';
  }
  const labels = <String, String>{
    'c_quant_unavailable': 'C score unavailable',
    'c_score_invalid': 'C score invalid',
    'c_score_below_threshold': 'C score below 65',
    'gpt_analysis_failed': 'GPT analysis failed',
    'gpt_analysis_not_completed': 'GPT analysis incomplete',
    'gpt_analysis_incomplete': 'GPT analysis incomplete',
    'gpt_buy_score_missing': 'GPT buy score missing',
    'gpt_buy_score_invalid': 'GPT buy score invalid',
    'gpt_buy_score_below_threshold': 'GPT buy score below 60',
    'final_score_below_threshold': 'Final score below 65',
    'below_profile_buy_threshold': '프로필 최소 매수 점수 미달',
    'weak_final_score_gap': '최종 점수 차이가 부족함',
    'market_closed': '시장 운영 시간이 아님',
    'scheduler_buy_disabled': '스케줄러 매수가 비활성화됨',
    'daily_entry_limit_reached': '일일 진입 한도에 도달함',
    'cash_only': '현금 매수 조건을 확인할 수 없음',
    'duplicate_order': '중복 주문 방지로 차단됨',
  };
  return labels[normalized] ?? reason;
}
