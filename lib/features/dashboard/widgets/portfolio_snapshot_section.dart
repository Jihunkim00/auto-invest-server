import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../../core/utils/kr_symbol.dart';
import '../../../core/widgets/section_card.dart';
import '../../../models/automation_runtime_monitor.dart';
import '../../../models/portfolio_summary.dart';
import '../../../models/managed_position.dart';
import '../../dashboard/dashboard_controller.dart';

class PortfolioSnapshotSection extends StatelessWidget {
  const PortfolioSnapshotSection({
    super.key,
    required this.controller,
    this.managementMode = false,
    this.onOpenManualOrder,
    this.onReviewPosition,
    this.summaryOverride,
    this.providerOverride,
    this.koreanLabels = false,
  });

  final DashboardController controller;
  final bool managementMode;
  final VoidCallback? onOpenManualOrder;
  final VoidCallback? onReviewPosition;
  final PortfolioSummary? summaryOverride;
  final SelectedProvider? providerOverride;
  final bool koreanLabels;

  @override
  Widget build(BuildContext context) {
    final strings = controller.strings;
    final summary = summaryOverride ?? controller.selectedPortfolioSummary;
    final isKr = providerOverride == null
        ? controller.isKisSelected
        : providerOverride == SelectedProvider.kis;
    final managementItems = summaryOverride == null
        ? controller.selectedPortfolioManagementItems
        : summary.positions
            .map(
              (position) => PortfolioPositionManagementItem.fromPosition(
                position: position,
                isKr: isKr,
              ),
            )
            .toList();
    final marketTitle = koreanLabels
        ? (isKr
            ? 'KIS / \uAD6D\uB0B4 \uACC4\uC88C'
            : 'Alpaca / \uBBF8\uAD6D \uACC4\uC88C')
        : isKr
            ? 'KR Portfolio / KIS Read-only'
            : 'US Portfolio / Alpaca Paper';
    final noPositionsText = koreanLabels
        ? (summary.positionsUnavailable
            ? '\uBCF4\uC720 \uC885\uBAA9\uC744 \uC870\uD68C\uD560 \uC218 \uC5C6\uC2B5\uB2C8\uB2E4.'
            : '\uBCF4\uC720 \uC885\uBAA9\uC774 \uC5C6\uC2B5\uB2C8\uB2E4.')
        : isKr && summary.positionsUnavailable
            ? 'KIS positions unavailable'
            : isKr
                ? 'No open KR positions'
                : 'No open US positions';
    final noOrdersText = koreanLabels
        ? (summary.openOrdersUnavailable
            ? '\uBBF8\uCCB4\uACB0 \uC8FC\uBB38\uC744 \uC870\uD68C\uD560 \uC218 \uC5C6\uC2B5\uB2C8\uB2E4.'
            : '\uBBF8\uCCB4\uACB0 \uC8FC\uBB38\uC774 \uC5C6\uC2B5\uB2C8\uB2E4.')
        : isKr && summary.openOrdersUnavailable
            ? 'KIS open orders unavailable'
            : isKr
                ? 'No pending KR orders'
                : 'No pending US orders';
    final heldCount =
        summary.positionsUnavailable ? '--' : summary.positionsCount.toString();
    final pendingCount = summary.openOrdersUnavailable
        ? '--'
        : summary.pendingOrdersCount.toString();
    final countText = isKr && summary.hasUnavailableKisData
        ? koreanLabels
            ? '$heldCount\uAC1C \uBCF4\uC720 / $pendingCount\uAC74 \uB300\uAE30'
            : '$heldCount held / $pendingCount pending'
        : koreanLabels
            ? '${summary.positionsCount}\uAC1C \uBCF4\uC720 / ${summary.pendingOrdersCount}\uAC74 \uB300\uAE30'
            : '${summary.positionsCount} held / ${summary.pendingOrdersCount} pending';
    final plColor = _valueColor(summary.totalUnrealizedPl);
    final globalBrokerBadge = isKr
        ? strings.isKorean
            ? '전역: ${strings.brokerCompactDisplayName('kis')} / 국내'
            : 'GLOBAL: ${strings.brokerCompactDisplayName('kis')} / KR'
        : strings.isKorean
            ? '전역: ${strings.brokerCompactDisplayName('alpaca')} / 미국'
            : 'GLOBAL: ${strings.brokerCompactDisplayName('alpaca').toUpperCase()} / US';

    return SectionCard(
      key: const Key('portfolio_snapshot_section'),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          const Icon(Icons.account_balance_wallet_outlined, size: 20),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
                koreanLabels
                    ? '\uC790\uC0B0 \uD604\uD669'
                    : 'Portfolio Snapshot',
                style: Theme.of(context).textTheme.titleMedium),
          ),
          if (managementMode) ...[
            IconButton(
              key: const ValueKey('portfolio-management-refresh'),
              tooltip: 'Refresh positions',
              onPressed: controller.portfolioManagementLoading
                  ? null
                  : () async {
                      final result =
                          await controller.refreshPortfolioManagement();
                      if (!context.mounted) return;
                      ScaffoldMessenger.of(context).showSnackBar(SnackBar(
                        content: Text(result.message),
                        backgroundColor:
                            result.success ? Colors.green : Colors.orange,
                      ));
                    },
              icon: controller.portfolioManagementLoading
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.refresh, size: 20),
            ),
          ],
          _CountPill(text: countText),
        ]),
        const SizedBox(height: 12),
        Wrap(
            spacing: 8,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(marketTitle,
                  style: const TextStyle(
                      color: Colors.white70, fontWeight: FontWeight.w800)),
              _SoftBadge(
                text: globalBrokerBadge,
                color: isKr ? Colors.redAccent : Colors.lightBlueAccent,
              ),
              if (isKr) ...[
                _SoftBadge(
                    text: koreanLabels
                        ? '\uC870\uD68C \uC804\uC6A9'
                        : 'READ-ONLY',
                    color: Colors.lightBlueAccent),
                _SoftBadge(
                    text: koreanLabels
                        ? '\uAC70\uB798 \uBE44\uD65C\uC131'
                        : 'TRADING DISABLED',
                    color: Colors.amberAccent),
              ],
            ]),
        if (isKr && summary.tokenExpired) ...[
          const SizedBox(height: 10),
          _WarningNote(
            text: summary.kisAuthErrorMessage ??
                'KIS token expired. Portfolio data is unavailable until token refresh succeeds.',
            detail: summary.nextRefreshAllowedAt == null
                ? null
                : 'Token refresh is temporarily blocked until ${summary.nextRefreshAllowedAt}.',
          ),
        ] else if (summaryOverride == null &&
            controller.selectedPortfolioUnavailable) ...[
          const SizedBox(height: 10),
          _EmptyLine(
              text: controller.krPortfolioError ??
                  'KIS account data unavailable'),
        ],
        if (isKr &&
            summaryOverride == null &&
            summary.staleAccountSnapshotAt != null) ...[
          const SizedBox(height: 10),
          _WarningNote(
            text: strings.isKorean ? '이전 계좌 정보' : 'Stale account data',
            detail: summary.staleAccountSnapshotAt!
                .toLocal()
                .toString()
                .split('.')
                .first,
          ),
        ],
        const SizedBox(height: 14),
        LayoutBuilder(builder: (context, constraints) {
          final tileWidth = _metricTileWidth(constraints.maxWidth);
          if (isKr) {
            final detailTileWidth =
                _detailMetricTileWidth(constraints.maxWidth);
            final stockEvaluationAmount = summary.marketValueKnown
                ? _krStockEvaluationAmount(summary)
                : null;
            final cashBalance = _krCashBalance(summary);
            return Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Wrap(spacing: 8, runSpacing: 8, children: [
                    _MetricTile(
                        width: tileWidth,
                        label: strings.isKorean ? '총자산' : 'Total Asset Value',
                        value: _nullableMoney(summary.totalAssetValue,
                            currency: summary.currency, nullDisplay: '--'),
                        color: Colors.white),
                    _MetricTile(
                        width: tileWidth,
                        label:
                            strings.isKorean ? '보유주식 평가액' : 'Stock Evaluation',
                        value: _nullableMoney(stockEvaluationAmount,
                            currency: summary.currency, nullDisplay: '--'),
                        color: Colors.white),
                    _MetricTile(
                        width: tileWidth,
                        label: strings.isKorean ? '예수금' : 'Cash Balance',
                        value: !summary.cashKnown
                            ? 'Unavailable'
                            : _nullableMoney(cashBalance,
                                currency: summary.currency, nullDisplay: '--'),
                        color: Colors.white70),
                    _MetricTile(
                        width: tileWidth,
                        label: koreanLabels
                            ? '\uB9E4\uC218\uAC00\uB2A5\uAE08\uC561'
                            : strings.isKorean
                                ? '\uC8FC\uBB38\uAC00\uB2A5\uAE08\uC561'
                                : 'Orderable Cash',
                        value: _orderableCashDisplay(summary,
                            isKorean: strings.isKorean),
                        color: Colors.white70),
                    _MetricTile(
                        width: tileWidth,
                        label: strings.isKorean ? '평가손익' : 'Unrealized P/L',
                        value: summary.unrealizedPlKnown
                            ? _money(summary.totalUnrealizedPl,
                                currency: summary.currency, signed: true)
                            : '--',
                        color: plColor),
                  ]),
                  const SizedBox(height: 8),
                  Wrap(spacing: 8, runSpacing: 8, children: [
                    _MetricTile(
                        width: detailTileWidth,
                        label:
                            strings.isKorean ? '출금가능금액' : 'Withdrawable Cash',
                        value: _nullableMoney(summary.withdrawableCash,
                            currency: summary.currency, nullDisplay: '--'),
                        color: Colors.white70),
                    _MetricTile(
                        width: detailTileWidth,
                        label: strings.isKorean ? 'D+1 정산금액' : 'D+1 Settlement',
                        value: _nullableMoney(summary.d1Cash,
                            currency: summary.currency, nullDisplay: '--'),
                        color: Colors.white70),
                    _MetricTile(
                        width: detailTileWidth,
                        label: strings.isKorean ? '수익률' : 'Profit %',
                        value: _percentOrDash(
                            summary.unrealizedPlKnown
                                ? _portfolioProfitPercent(summary, isKr: true)
                                : null,
                            signed: true),
                        color: plColor),
                  ]),
                ]);
          }

          return Wrap(spacing: 8, runSpacing: 8, children: [
            _MetricTile(
                width: tileWidth,
                label: koreanLabels
                    ? '\uCD1D \uD3C9\uAC00\uAE08\uC561'
                    : 'Total Market Value',
                value: _money(summary.totalMarketValue,
                    currency: summary.currency),
                color: Colors.white),
            _MetricTile(
                width: tileWidth,
                label: koreanLabels
                    ? '\uCD1D \uB9E4\uC218\uAE08\uC561'
                    : 'Total Cost',
                value:
                    _money(summary.totalCostBasis, currency: summary.currency),
                color: Colors.white70),
            _MetricTile(
                width: tileWidth,
                label: koreanLabels
                    ? '\uD3C9\uAC00\uC190\uC775'
                    : 'Unrealized P/L',
                value: _money(summary.totalUnrealizedPl,
                    currency: summary.currency, signed: true),
                color: plColor),
            _MetricTile(
                width: tileWidth,
                label: koreanLabels
                    ? '\uD3C9\uAC00\uC190\uC775\uB960'
                    : 'Profit %',
                value: _percentOrDash(
                    _portfolioProfitPercent(summary, isKr: isKr),
                    signed: true),
                color: plColor),
            _MetricTile(
                width: tileWidth,
                label: koreanLabels
                    ? '\uC608\uC218\uAE08'
                    : isKr
                        ? 'Available Cash'
                        : 'Cash',
                value: isKr && !summary.cashKnown
                    ? 'Unavailable'
                    : _money(summary.cash, currency: summary.currency),
                color: Colors.white70),
          ]);
        }),
        const SizedBox(height: 16),
        KeyedSubtree(
          key: const Key('portfolio_position_management_section'),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              _SubsectionTitle(koreanLabels
                  ? '\uBCF4\uC720 \uC885\uBAA9'
                  : 'Position Management'),
              const SizedBox(height: 4),
              if (!koreanLabels)
                const _StateNote(
                  text:
                      'Held positions with trigger state. Manual sell actions prefill a ticket only.',
                ),
              if (isKr) ...[
                const SizedBox(height: 8),
                Wrap(spacing: 8, runSpacing: 8, children: [
                  _SoftBadge(
                      text: koreanLabels
                          ? '\uBCF4\uC720 \uC885\uBAA9'
                          : 'HELD POSITIONS',
                      color: Colors.lightBlueAccent),
                  _SoftBadge(
                      text: koreanLabels
                          ? '\uC870\uD68C \uC804\uC6A9'
                          : 'EXIT PREFLIGHT FIRST',
                      color: Colors.lightBlueAccent),
                  if (!koreanLabels)
                    const _SoftBadge(
                        text: 'TICKET PREFILL ONLY', color: Colors.greenAccent),
                  if (!koreanLabels)
                    const _SoftBadge(
                        text: 'CONFIRM_LIVE MANUAL', color: Colors.redAccent),
                ]),
              ],
              const SizedBox(height: 8),
              _SubsectionTitle(koreanLabels
                  ? '\uBCF4\uC720 \uC885\uBAA9'
                  : 'Current Holdings'),
              if (isKr && controller.kisManagedPositionsLoading) ...[
                const SizedBox(height: 6),
                const _StateNote(text: 'Loading KIS position management...'),
              ],
              if (isKr && controller.kisManagedPositionsError != null) ...[
                const SizedBox(height: 6),
                _StateNote(text: controller.kisManagedPositionsError!),
              ],
              if (controller.portfolioManagementError != null) ...[
                const SizedBox(height: 6),
                _StateNote(text: controller.portfolioManagementError!),
              ],
              const SizedBox(height: 8),
              if (summary.positions.isEmpty)
                _EmptyLine(text: noPositionsText)
              else
                Column(children: [
                  for (final item in managementItems) ...[
                    _PositionTile(
                      controller: controller,
                      position: item.position,
                      managementItem: item,
                      managedPosition: item.managedPosition,
                      currency: summary.currency,
                      isKr: isKr,
                      managementMode: managementMode,
                      onOpenManualOrder: onOpenManualOrder,
                      onReviewPosition: onReviewPosition,
                      koreanLabels: koreanLabels,
                    ),
                    if (item != managementItems.last) const SizedBox(height: 8),
                  ],
                ]),
            ],
          ),
        ),
        const SizedBox(height: 16),
        _SubsectionTitle(koreanLabels
            ? '\uBBF8\uCCB4\uACB0 \uC8FC\uBB38'
            : 'Pending Orders'),
        const SizedBox(height: 8),
        if (summary.pendingOrders.isEmpty)
          _EmptyLine(text: noOrdersText)
        else
          Column(children: [
            for (final order in summary.pendingOrders) ...[
              _PendingOrderTile(
                order: order,
                currency: summary.currency,
                koreanLabels: koreanLabels,
              ),
              if (order != summary.pendingOrders.last)
                const SizedBox(height: 8),
            ],
          ]),
      ]),
    );
  }

  double _metricTileWidth(double maxWidth) {
    if (maxWidth < 420) return maxWidth;
    if (maxWidth < 760) return math.max(0, (maxWidth - 8) / 2);
    return math.max(0, (maxWidth - 32) / 5);
  }

  double _detailMetricTileWidth(double maxWidth) {
    if (maxWidth < 420) return maxWidth;
    if (maxWidth < 760) return math.max(0, (maxWidth - 8) / 2);
    return math.max(0, (maxWidth - 16) / 3);
  }
}

class _MetricTile extends StatelessWidget {
  const _MetricTile({
    required this.width,
    required this.label,
    required this.value,
    required this.color,
  });

  final double width;
  final String label;
  final String value;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: width,
      height: 74,
      child: Container(
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
          color: Colors.white.withValues(alpha: 0.05),
          borderRadius: BorderRadius.circular(8),
          border: Border.all(color: Colors.white.withValues(alpha: 0.10)),
        ),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(label.toUpperCase(),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(
                  color: Colors.white60,
                  fontSize: 10,
                  fontWeight: FontWeight.w700)),
          const Spacer(),
          FittedBox(
            alignment: Alignment.centerLeft,
            fit: BoxFit.scaleDown,
            child: Text(value,
                style: TextStyle(
                    color: color, fontSize: 17, fontWeight: FontWeight.w800)),
          ),
        ]),
      ),
    );
  }
}

class _PositionTile extends StatelessWidget {
  const _PositionTile({
    required this.controller,
    required this.position,
    required this.managementItem,
    this.managedPosition,
    required this.currency,
    required this.isKr,
    required this.managementMode,
    this.onOpenManualOrder,
    this.onReviewPosition,
    this.koreanLabels = false,
  });

  final DashboardController controller;
  final PositionSummary position;
  final PortfolioPositionManagementItem managementItem;
  final ManagedPosition? managedPosition;
  final String currency;
  final bool isKr;
  final bool managementMode;
  final VoidCallback? onOpenManualOrder;
  final VoidCallback? onReviewPosition;
  final bool koreanLabels;

  @override
  Widget build(BuildContext context) {
    final unrealizedPl = managedPosition?.unrealizedPl ?? position.unrealizedPl;
    final plColor = _valueColor(unrealizedPl);
    final status = managementItem.triggerStatus.label;
    final reason = managedPosition?.humanReason ??
        _positionStatusReason(position, isKr: isKr);
    final company = _companyLabel(position, managedPosition);
    final title = _positionTitle(
      symbol: position.symbol,
      company: company,
      market: managementItem.market.isNotEmpty
          ? managementItem.market
          : position.market,
      broker: managementItem.provider.isNotEmpty
          ? managementItem.provider
          : position.broker,
      isKr: isKr,
    );
    final canPrepareManualSell = isKr &&
        managementMode &&
        managementItem.manualSellAvailable &&
        managementItem.triggerStatus != TriggerStatus.hold &&
        managementItem.triggerStatus != TriggerStatus.noData;

    return SizedBox(
      width: double.infinity,
      child: Material(
        color: Colors.black.withValues(alpha: 0.18),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8),
          side: BorderSide(color: Colors.white.withValues(alpha: 0.10)),
        ),
        clipBehavior: Clip.antiAlias,
        child: Theme(
          data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
          child: Material(
              type: MaterialType.transparency,
              child: ExpansionTile(
                key: ValueKey('portfolio-position-card-${position.symbol}'),
                tilePadding:
                    const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
                childrenPadding: const EdgeInsets.fromLTRB(12, 0, 12, 12),
                title: Row(children: [
                  Expanded(
                    child: Text(title,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                            fontSize: 16, fontWeight: FontWeight.w800)),
                  ),
                  const SizedBox(width: 8),
                  _SoftBadge(
                    text: koreanLabels ? '\uBCF4\uC720 \uC911' : status,
                    color: _positionStatusColor(status),
                  ),
                  if (managedPosition != null &&
                      managedPosition!.statusLabel != status) ...[
                    const SizedBox(width: 6),
                    _SoftBadge(
                      text: managedPosition!.statusLabel,
                      color: _positionStatusColor(managedPosition!.statusLabel),
                    ),
                  ],
                ]),
                subtitle: Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Wrap(spacing: 8, runSpacing: 6, children: [
                    _SoftBadge(
                        text: koreanLabels
                            ? '\uBCF4\uC720'
                            : position.side.toUpperCase(),
                        color: Colors.white70),
                    _SoftBadge(
                        text: koreanLabels
                            ? '\uBCF4\uC720\uC218\uB7C9 ${_quantity(position.qty)}'
                            : 'Qty ${_quantity(position.qty)}',
                        color: Colors.white70),
                    _DataPair(
                        label: koreanLabels
                            ? '\uD604\uC7AC\uAC00\uCE58'
                            : 'Current Value',
                        value: _money(
                            managedPosition?.currentValue ??
                                position.marketValue,
                            currency: currency)),
                    _DataPair(
                        label:
                            koreanLabels ? '\uD3C9\uAC00\uC190\uC775' : 'P/L',
                        value: _money(unrealizedPl,
                            currency: currency, signed: true),
                        color: plColor),
                    _DataPair(
                        label: koreanLabels
                            ? '\uD3C9\uC190\uC775\uB960'
                            : 'Profit',
                        value: _percentOrDash(
                            managedPosition?.unrealizedPlPct ??
                                _positionProfitPercent(position, isKr: isKr),
                            signed: true),
                        color: plColor),
                    _DataPair(
                        label: koreanLabels
                            ? '\uC0C1\uD0DC \uC124\uBA85'
                            : 'Main reason',
                        value: reason),
                  ]),
                ),
                children: [
                  _PositionDetail(
                    controller: controller,
                    position: position,
                    managementItem: managementItem,
                    managedPosition: managedPosition,
                    currency: currency,
                    isKr: isKr,
                  ),
                  if (managementMode) ...[
                    const SizedBox(height: 12),
                    Wrap(spacing: 8, runSpacing: 8, children: [
                      OutlinedButton.icon(
                        key: ValueKey('refresh-position-${position.symbol}'),
                        onPressed: controller.portfolioManagementLoading
                            ? null
                            : () async {
                                final result = await controller
                                    .refreshPortfolioManagement();
                                if (!context.mounted) return;
                                ScaffoldMessenger.of(context)
                                    .showSnackBar(SnackBar(
                                  content: Text(result.message),
                                  backgroundColor: result.success
                                      ? Colors.green
                                      : Colors.orange,
                                ));
                              },
                        icon: const Icon(Icons.refresh, size: 18),
                        label: const Text('Refresh Positions'),
                      ),
                      OutlinedButton.icon(
                        onPressed: onReviewPosition,
                        icon: const Icon(Icons.rate_review_outlined, size: 18),
                        label: const Text('Review'),
                      ),
                      if (canPrepareManualSell && managedPosition != null)
                        OutlinedButton.icon(
                          key: ValueKey(
                              'prepare-manual-sell-${position.symbol}'),
                          onPressed: () async {
                            final result = await controller
                                .prepareKisManualSellFromManagedPosition(
                                    managedPosition!);
                            if (result.success) onOpenManualOrder?.call();
                            if (!context.mounted) return;
                            ScaffoldMessenger.of(context).showSnackBar(SnackBar(
                              content: Text(result.message),
                              backgroundColor: result.success
                                  ? Colors.green
                                  : Colors.redAccent,
                            ));
                          },
                          icon: const Icon(Icons.request_quote_outlined,
                              size: 18),
                          label: const Text('Prepare Manual Sell Ticket'),
                        )
                      else if (isKr &&
                          managementMode &&
                          managementItem.manualSellAvailable &&
                          managedPosition == null)
                        OutlinedButton.icon(
                          onPressed: () {
                            final result = controller
                                .prepareKisManualSellFromPosition(position);
                            if (result.success) onOpenManualOrder?.call();
                            ScaffoldMessenger.of(context).showSnackBar(SnackBar(
                              content: Text(result.message),
                              backgroundColor: result.success
                                  ? Colors.green
                                  : Colors.redAccent,
                            ));
                          },
                          icon: const Icon(Icons.request_quote_outlined,
                              size: 18),
                          label: const Text('Prepare Manual Sell Ticket'),
                        ),
                    ]),
                    const SizedBox(height: 8),
                    const _StateNote(
                      text:
                          'Ticket prefill does not validate, check confirm_live, or submit.',
                    ),
                  ],
                ],
              )),
        ),
      ),
    );
  }
}

class _PositionDetail extends StatelessWidget {
  const _PositionDetail({
    required this.controller,
    required this.position,
    required this.managementItem,
    required this.managedPosition,
    required this.currency,
    required this.isKr,
  });

  final DashboardController controller;
  final PositionSummary position;
  final PortfolioPositionManagementItem managementItem;
  final ManagedPosition? managedPosition;
  final String currency;
  final bool isKr;

  @override
  Widget build(BuildContext context) {
    final managed = managedPosition;
    final technical = managed?.technicalSnapshot ?? const <String, dynamic>{};
    final risk = controller.schedulerStatus.kr.riskSummary;
    final flags = managed == null
        ? const <String>[]
        : [
            if (managed.stopLossTriggered) 'Stop loss',
            if (managed.takeProfitTriggered) 'Take profit',
            if (managed.weakTrendTriggered) 'Weak trend',
            if (managed.sellPressureTriggered) 'Sell pressure',
            if (managed.manualReviewRequired) 'Manual review',
          ];
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Wrap(spacing: 14, runSpacing: 8, children: [
        _DataPair(label: 'Provider', value: managementItem.provider),
        _DataPair(label: 'Market', value: managementItem.market),
        if (isKr)
          _DataPair(
            label: 'Live Sell Armed',
            value: risk.liveSellArmed ? 'true' : 'false',
          ),
        if (isKr)
          _DataPair(
            label: 'Daily Limit Remaining',
            value: risk.dailyLiveOrderRemaining?.toString() ?? '--',
          ),
        _DataPair(
            label: 'Trigger Status', value: managementItem.triggerStatus.label),
        _DataPair(label: 'Trigger Source', value: managementItem.triggerSource),
        _DataPair(
            label: 'Avg Buy / Share',
            value: _money(managed?.averagePrice ?? position.avgEntryPrice,
                currency: currency)),
        _DataPair(
            label: 'Current / Share',
            value: _nullableMoney(
                managed?.currentPrice ?? position.currentPrice,
                currency: currency)),
        _DataPair(
            label: 'Cost',
            value: _nullableMoney(managed?.costBasis ?? position.costBasis,
                currency: currency)),
        _DataPair(
            label: 'Current Value',
            value: _nullableMoney(managed?.currentValue ?? position.marketValue,
                currency: currency)),
        _DataPair(
            label: 'P/L',
            value: _nullableMoney(
                managed?.unrealizedPl ?? position.unrealizedPl,
                currency: currency,
                signed: true),
            color: _valueColor(managed?.unrealizedPl ?? position.unrealizedPl)),
        _DataPair(
            label: 'Profit',
            value: _percentOrDash(
                managed?.unrealizedPlPct ??
                    _positionProfitPercent(position, isKr: isKr),
                signed: true),
            color: _valueColor(managed?.unrealizedPl ?? position.unrealizedPl)),
        _DataPair(
            label: 'Sell Score', value: _numberOrDash(managed?.finalSellScore)),
        _DataPair(
            label: 'Buy Score', value: _numberOrDash(managed?.finalBuyScore)),
        _DataPair(
            label: 'Quant Sell', value: _numberOrDash(managed?.quantSellScore)),
        _DataPair(
            label: 'Quant Buy', value: _numberOrDash(managed?.quantBuyScore)),
        _DataPair(label: 'AI Sell', value: _numberOrDash(managed?.aiSellScore)),
        _DataPair(label: 'AI Buy', value: _numberOrDash(managed?.aiBuyScore)),
        _DataPair(
            label: 'Confidence',
            value: managed?.confidence == null
                ? 'n/a'
                : _percent(managed!.confidence!)),
        _DataPair(
            label: 'Indicator',
            value: _technicalText(technical, 'indicator_status')),
        _DataPair(
            label: 'Bars',
            value: _technicalText(technical, 'indicator_bar_count')),
        _DataPair(
            label: 'Stop-loss Threshold',
            value: _threshold(managementItem.stopLossThreshold)),
        _DataPair(
            label: 'Take-profit Threshold',
            value: _threshold(managementItem.takeProfitThreshold)),
        _DataPair(
            label: 'Open Sell Order',
            value: _yesNoUnknown(managementItem.duplicateOpenSellOrder)),
        _DataPair(
            label: 'Latest Order',
            value: managementItem.latestRelatedOrder ?? 'none'),
        _DataPair(
            label: 'Latest Scheduler Event',
            value: _eventSummary(managementItem.latestSchedulerEvent)),
        _DataPair(
            label: 'Latest Order Event',
            value: _eventSummary(managementItem.latestRelatedOrderEvent)),
        _DataPair(
            label: 'Trigger Today',
            value: managementItem.triggerDetectedToday ? 'true' : 'false'),
        _DataPair(
            label: 'Latest Block Reason',
            value: managementItem.latestBlockReason ??
                managementItem.latestTriggerBlockReason ??
                'none'),
        _DataPair(
          label: 'Holding After Filled Sell',
          value: managementItem.latestFilledSellExists
              ? (managementItem.holdingExistsAfterLatestFilledSell
                  ? 'true'
                  : 'false')
              : 'no filled sell',
        ),
        _DataPair(
            label: 'Current Holding',
            value: '${_quantity(managementItem.quantity)} share'),
        _DataPair(
            label: 'Scheduler Eligible',
            value: managementItem.schedulerEligible ? 'yes' : 'no'),
        _DataPair(
            label: 'Manual Sell',
            value: managementItem.manualSellAvailable ? 'available' : 'no'),
      ]),
      if (managementItem.latestRelatedEvent != null) ...[
        const SizedBox(height: 12),
        _LatestEventSection(managementItem: managementItem),
      ],
      if (isKr && risk.liveSellArmed) ...[
        const SizedBox(height: 12),
        const _WarningNote(
          text: 'KIS live sell automation is armed',
          detail:
              'Stop-loss sell may submit real KIS orders through the guarded scheduler path.',
        ),
      ],
      if (managementItem.duplicateOpenSellOrder == true) ...[
        const SizedBox(height: 12),
        const _WarningNote(
          text: 'Duplicate sell order warning',
          detail:
              'An open or recent sell order is already known for this symbol.',
        ),
      ],
      const SizedBox(height: 12),
      const _SubsectionTitle('Technical Snapshot'),
      const SizedBox(height: 8),
      Wrap(spacing: 14, runSpacing: 8, children: [
        _DataPair(
            label: 'EMA20',
            value:
                '${_technicalNumber(technical, 'ema20')} (${_technicalText(technical, 'price_vs_ema20')})'),
        _DataPair(
            label: 'EMA50',
            value:
                '${_technicalNumber(technical, 'ema50')} (${_technicalText(technical, 'price_vs_ema50')})'),
        _DataPair(
            label: 'VWAP',
            value:
                '${_technicalNumber(technical, 'vwap')} (${_technicalText(technical, 'price_vs_vwap')})'),
        _DataPair(label: 'RSI', value: _technicalNumber(technical, 'rsi')),
        _DataPair(label: 'ATR', value: _technicalNumber(technical, 'atr')),
        _DataPair(
            label: 'Volume ratio',
            value: _technicalNumber(technical, 'volume_ratio')),
        _DataPair(
            label: 'Momentum', value: _technicalPercent(technical, 'momentum')),
        _DataPair(
            label: 'Recent return',
            value: _technicalPercent(technical, 'recent_return')),
      ]),
      const SizedBox(height: 12),
      Wrap(spacing: 8, runSpacing: 8, children: [
        if (flags.isEmpty)
          const _SoftBadge(
              text: 'No exit trigger', color: Colors.lightBlueAccent)
        else
          for (final flag in flags)
            _SoftBadge(text: flag, color: Colors.amberAccent),
        for (final reason in managed?.blockReasons ?? const <String>[])
          _SoftBadge(text: _cleanStatus(reason), color: Colors.redAccent),
      ]),
      if (managed?.latestManualSellOrder != null) ...[
        const SizedBox(height: 12),
        const _StateNote(
            text: 'Latest manual sell order is available in KIS Orders.'),
      ],
      if (managementItem.positionOrderSyncWarning) ...[
        const SizedBox(height: 12),
        const _WarningNote(
          text: 'Position/order state may need sync',
          detail:
              'Latest sell order appears filled, but the position still shows holdings.',
        ),
        const SizedBox(height: 8),
        OutlinedButton.icon(
          key: ValueKey('refresh-position-sync-${position.symbol}'),
          onPressed: controller.portfolioManagementLoading
              ? null
              : () async {
                  await controller.refreshPortfolioManagement();
                },
          icon: const Icon(Icons.refresh, size: 18),
          label: const Text('Refresh Positions'),
        ),
      ],
      if (managed != null) ...[
        const SizedBox(height: 12),
        _DeveloperPayload(payload: managed.rawPayload),
      ],
    ]);
  }
}

class _PendingOrderTile extends StatelessWidget {
  const _PendingOrderTile({
    required this.order,
    required this.currency,
    this.koreanLabels = false,
  });

  final PendingOrderSummary order;
  final String currency;
  final bool koreanLabels;

  @override
  Widget build(BuildContext context) {
    final side = order.side.toUpperCase();
    final sideLabel = koreanLabels
        ? (side == 'BUY'
            ? '\uB9E4\uC218'
            : side == 'SELL'
                ? '\uB9E4\uB3C4'
                : '\uC8FC\uBB38')
        : (side.isEmpty ? 'ORDER' : side);
    final sideColor =
        side == 'BUY' ? Colors.greenAccent : Colors.deepOrangeAccent;

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.black.withValues(alpha: 0.18),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.white.withValues(alpha: 0.10)),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          _SoftBadge(text: sideLabel, color: sideColor),
          const SizedBox(width: 8),
          Expanded(
            child:
                Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(order.symbol,
                  style: const TextStyle(
                      fontSize: 16, fontWeight: FontWeight.w800)),
              if (order.name.isNotEmpty) ...[
                const SizedBox(height: 2),
                Text(order.name,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                        color: Colors.white60,
                        fontSize: 12,
                        fontWeight: FontWeight.w600)),
              ],
            ]),
          ),
          Text(koreanLabels ? '\uBBF8\uCCB4\uACB0' : _cleanStatus(order.status),
              style: const TextStyle(
                  color: Colors.white70, fontWeight: FontWeight.w700)),
        ]),
        const SizedBox(height: 10),
        Wrap(spacing: 14, runSpacing: 8, children: [
          _DataPair(
            label: koreanLabels ? '\uC8FC\uBB38 \uC218\uB7C9' : 'Quantity',
            value: _orderQuantity(order),
          ),
          if (order.unfilledQty != null)
            _DataPair(
              label: koreanLabels ? '\uC794\uB7C9 \uC218\uB7C9' : 'Unfilled',
              value: _quantity(order.unfilledQty!),
            ),
          if (order.price != null)
            _DataPair(
                label: koreanLabels ? '\uC8FC\uBB38\uAC00\uACA9' : 'Price',
                value: _money(order.price!, currency: currency)),
          _DataPair(
              label: koreanLabels
                  ? '\uC608\uC0C1 \uAE08\uC561'
                  : 'Estimated Amount',
              value: order.estimatedAmount == null
                  ? 'n/a'
                  : _money(order.estimatedAmount!, currency: currency)),
          if (order.type.isNotEmpty)
            _DataPair(
                label: koreanLabels ? '\uC8FC\uBB38 \uC720\uD615' : 'Type',
                value: _cleanStatus(order.type)),
          if (order.submittedAt != null)
            _DataPair(
                label: koreanLabels ? '\uC8FC\uBB38 \uC2DC\uAC04' : 'Submitted',
                value: order.submittedAt!),
        ]),
      ]),
    );
  }

  String _orderQuantity(PendingOrderSummary order) {
    if (order.qty != null) return _quantity(order.qty!);
    if (order.notional != null) {
      return _money(order.notional!, currency: currency);
    }
    return 'n/a';
  }
}

class _DataPair extends StatelessWidget {
  const _DataPair({required this.label, required this.value, this.color});

  final String label;
  final String value;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    return ConstrainedBox(
      constraints: const BoxConstraints(minWidth: 108, maxWidth: 180),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(label.toUpperCase(),
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
                color: Colors.white54,
                fontSize: 10,
                fontWeight: FontWeight.w700)),
        const SizedBox(height: 3),
        Text(value,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(
                color: color ?? Colors.white,
                fontSize: 13,
                fontWeight: FontWeight.w700)),
      ]),
    );
  }
}

class _SubsectionTitle extends StatelessWidget {
  const _SubsectionTitle(this.text);

  final String text;

  @override
  Widget build(BuildContext context) {
    return Text(text,
        style: const TextStyle(
            color: Colors.white70, fontWeight: FontWeight.w800));
  }
}

class _EmptyLine extends StatelessWidget {
  const _EmptyLine({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.04),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.white.withValues(alpha: 0.08)),
      ),
      child: Text(text, style: const TextStyle(color: Colors.white60)),
    );
  }
}

class _WarningNote extends StatelessWidget {
  const _WarningNote({required this.text, this.detail});

  final String text;
  final String? detail;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
      decoration: BoxDecoration(
        color: Colors.amberAccent.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.amberAccent.withValues(alpha: 0.28)),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(text,
            style: const TextStyle(
                color: Colors.amberAccent, fontWeight: FontWeight.w800)),
        if (detail != null) ...[
          const SizedBox(height: 4),
          Text(detail!, style: const TextStyle(color: Colors.white70)),
        ],
      ]),
    );
  }
}

class _StateNote extends StatelessWidget {
  const _StateNote({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Text(text,
        style: const TextStyle(color: Colors.white60, fontSize: 12));
  }
}

class _LatestEventSection extends StatelessWidget {
  const _LatestEventSection({required this.managementItem});

  final PortfolioPositionManagementItem managementItem;

  @override
  Widget build(BuildContext context) {
    final event = managementItem.latestRelatedEvent;
    if (event == null) {
      return const SizedBox.shrink();
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text(
          'Latest Event',
          style: TextStyle(
            color: Colors.white70,
            fontWeight: FontWeight.w800,
          ),
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 14,
          runSpacing: 8,
          children: [
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Event',
                  style: TextStyle(
                    color: Colors.white54,
                    fontSize: 10,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  _eventSummary(event),
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ],
            ),
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Trigger Today',
                  style: TextStyle(
                    color: Colors.white54,
                    fontSize: 10,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  managementItem.triggerDetectedToday ? 'yes' : 'no',
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ],
            ),
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Latest Blocked',
                  style: TextStyle(
                    color: Colors.white54,
                    fontSize: 10,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  managementItem.latestTriggerBlocked ? 'yes' : 'no',
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ],
            ),
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Block Reason',
                  style: TextStyle(
                    color: Colors.white54,
                    fontSize: 10,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  managementItem.latestTriggerBlockReason ?? 'none',
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ],
            ),
          ],
        ),
      ],
    );
  }
}

class _DeveloperPayload extends StatelessWidget {
  const _DeveloperPayload({required this.payload});

  final Map<String, dynamic> payload;

  @override
  Widget build(BuildContext context) {
    return Material(
        type: MaterialType.transparency,
        child: ExpansionTile(
          tilePadding: EdgeInsets.zero,
          childrenPadding: EdgeInsets.zero,
          title: const Text('Developer Raw Payload',
              style: TextStyle(
                  color: Colors.white70,
                  fontSize: 12,
                  fontWeight: FontWeight.w800)),
          children: [
            Container(
              width: double.infinity,
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: Colors.black.withValues(alpha: 0.22),
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: Colors.white.withValues(alpha: 0.08)),
              ),
              child: SelectableText(
                const JsonEncoder.withIndent('  ').convert(payload),
                style: const TextStyle(
                    color: Colors.white70,
                    fontSize: 11,
                    fontFamily: 'monospace'),
              ),
            ),
          ],
        ));
  }
}

class _SoftBadge extends StatelessWidget {
  const _SoftBadge({required this.text, required this.color});

  final String text;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: color.withValues(alpha: 0.34)),
      ),
      child: Text(text,
          style: TextStyle(
              color: color, fontSize: 11, fontWeight: FontWeight.w800)),
    );
  }
}

class _CountPill extends StatelessWidget {
  const _CountPill({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 6),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.07),
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: Colors.white.withValues(alpha: 0.12)),
      ),
      child: Text(text,
          style: const TextStyle(
              color: Colors.white70,
              fontSize: 11,
              fontWeight: FontWeight.w700)),
    );
  }
}

String _companyLabel(PositionSummary position, ManagedPosition? managed) {
  final value = managed?.companyName ?? position.name;
  final text = value.trim();
  if (text.isEmpty || text.toLowerCase() == 'unknown company') {
    return position.symbol.trim().isEmpty
        ? 'Unknown Company'
        : position.symbol.trim();
  }
  return text;
}

String _positionTitle({
  required String symbol,
  required String company,
  required String market,
  required String broker,
  required bool isKr,
}) {
  final cleanSymbol = symbol.trim();
  final cleanCompany = company.trim();
  final hasDistinctCompany = cleanCompany.isNotEmpty &&
      cleanCompany.toUpperCase() != cleanSymbol.toUpperCase() &&
      cleanCompany.toLowerCase() != 'unknown company';
  if (!hasDistinctCompany) {
    return isKr
        ? formatKrStockDisplay(cleanSymbol, name: cleanCompany)
        : (cleanSymbol.isNotEmpty ? cleanSymbol : 'Unknown Company');
  }

  final normalizedMarket = market.trim().toUpperCase();
  final normalizedBroker = broker.trim().toLowerCase();
  final isUsAlpaca =
      !isKr && (normalizedMarket == 'US' || normalizedBroker == 'alpaca');
  if (!isUsAlpaca) return '$cleanCompany ($cleanSymbol)';
  final separator = isUsAlpaca ? ' - ' : ' · ';
  return '$cleanSymbol$separator$cleanCompany';
}

Color _valueColor(double value) {
  if (value > 0) return Colors.greenAccent;
  if (value < 0) return Colors.redAccent;
  return Colors.white70;
}

String _nullableMoney(double? value,
    {required String currency,
    bool signed = false,
    String nullDisplay = 'n/a'}) {
  if (value == null) return nullDisplay;
  return _money(value, currency: currency, signed: signed);
}

double _krStockEvaluationAmount(PortfolioSummary summary) {
  final explicitValue = summary.stockEvaluationAmount;
  if (explicitValue != null) return explicitValue;
  if (summary.positionsUnavailable) return summary.totalMarketValue;
  return summary.positions
      .fold<double>(0, (total, position) => total + position.marketValue);
}

double? _krCashBalance(PortfolioSummary summary) {
  final explicitValue = summary.cashBalance;
  if (explicitValue != null) return explicitValue;

  // Keep older in-memory summaries readable without turning a missing API
  // cash value (represented by the default zero) into a known balance.
  return summary.cash == 0 ? null : summary.cash;
}

String _orderableCashDisplay(
  PortfolioSummary summary, {
  required bool isKorean,
}) {
  final value = summary.orderableCash;
  if (value != null) {
    return _money(value, currency: summary.currency);
  }
  if (summary.orderableCashStatus?.trim().toLowerCase() ==
      'candidate_required') {
    return isKorean ? '종목 선택 후 계산' : 'Calculated per order';
  }
  return '--';
}

String _money(double value, {required String currency, bool signed = false}) {
  final normalizedCurrency = currency.toUpperCase();
  final decimals = normalizedCurrency == 'KRW' ? 0 : 2;
  final formatted = _groupedNumber(value.abs(), decimals: decimals);
  final symbol = normalizedCurrency == 'KRW' ? '₩' : r'$';
  final prefix = signed
      ? value > 0
          ? '+'
          : value < 0
              ? '-'
              : ''
      : value < 0
          ? '-'
          : '';
  if (normalizedCurrency == 'KRW') {
    return '$prefix$symbol$formatted';
  }
  return '$prefix$symbol$formatted';
}

String _groupedNumber(double value, {required int decimals}) {
  final fixed = value.toStringAsFixed(decimals);
  final parts = fixed.split('.');
  final whole = parts.first;
  final buffer = StringBuffer();
  for (var i = 0; i < whole.length; i += 1) {
    final remaining = whole.length - i;
    buffer.write(whole[i]);
    if (remaining > 1 && remaining % 3 == 1) {
      buffer.write(',');
    }
  }
  if (decimals == 0) return buffer.toString();
  return '${buffer.toString()}.${parts.last}';
}

String _percent(double value, {bool signed = false}) {
  final prefix = signed
      ? value > 0
          ? '+'
          : value < 0
              ? '-'
              : ''
      : value < 0
          ? '-'
          : '';
  return '$prefix${(value.abs() * 100).toStringAsFixed(2)}%';
}

String _percentOrDash(double? value, {bool signed = false}) {
  if (value == null) return '--';
  return _percent(value, signed: signed);
}

String _numberOrDash(double? value) {
  if (value == null) return 'n/a';
  if (value == value.roundToDouble()) return value.toStringAsFixed(0);
  return value.toStringAsFixed(2);
}

String _technicalText(Map<String, dynamic> payload, String key) {
  final value = payload[key];
  if (value == null || value.toString().trim().isEmpty) return 'n/a';
  return value.toString();
}

String _technicalNumber(Map<String, dynamic> payload, String key) {
  final value = _asNullableDouble(payload[key]);
  return _numberOrDash(value);
}

String _technicalPercent(Map<String, dynamic> payload, String key) {
  final value = _asNullableDouble(payload[key]);
  return value == null ? 'n/a' : _percent(value, signed: true);
}

double? _asNullableDouble(Object? value) {
  if (value == null) return null;
  if (value is num) return value.toDouble();
  final text = value.toString().trim().replaceAll(',', '');
  if (text.isEmpty) return null;
  return double.tryParse(text);
}

double? _portfolioProfitPercent(
  PortfolioSummary summary, {
  required bool isKr,
}) {
  if (!isKr) return summary.totalUnrealizedPlpc;
  if (summary.totalCostBasis <= 0) return null;
  final unrealizedPl = summary.totalUnrealizedPl != 0
      ? summary.totalUnrealizedPl
      : summary.totalMarketValue - summary.totalCostBasis;
  return unrealizedPl / summary.totalCostBasis;
}

double? _positionProfitPercent(
  PositionSummary position, {
  required bool isKr,
}) {
  if (!isKr) return position.unrealizedPlpc;
  if (position.costBasis <= 0) return null;
  final unrealizedPl = position.unrealizedPl != 0
      ? position.unrealizedPl
      : position.marketValue - position.costBasis;
  return unrealizedPl / position.costBasis;
}

String _positionStatusReason(PositionSummary position, {required bool isKr}) {
  final profit = _positionProfitPercent(position, isKr: isKr);
  if (profit == null) return 'No reliable P/L percentage available.';
  if (profit <= -0.07) return 'Loss is near the stop-loss review band.';
  if (profit <= -0.03) return 'Position is down enough to review.';
  if (profit >= 0.10) return 'Profit is high enough to review taking gains.';
  return 'No sell review trigger from the portfolio view.';
}

Color _positionStatusColor(String status) {
  switch (status) {
    case 'STOP_LOSS_READY':
      return Colors.redAccent;
    case 'TAKE_PROFIT_READY':
      return Colors.greenAccent;
    case 'SELL_READY':
      return Colors.redAccent;
    case 'MANUAL_REVIEW':
      return Colors.amberAccent;
    case 'NO_DATA':
      return Colors.white70;
    case 'SELL READY':
      return Colors.redAccent;
    case 'REVIEW SELL':
      return Colors.amberAccent;
    default:
      return Colors.lightBlueAccent;
  }
}

String _threshold(double? value) {
  if (value == null) return '--';
  if (value.abs() <= 1) return _percent(value, signed: true);
  return '${value.toStringAsFixed(value == value.roundToDouble() ? 0 : 2)}%';
}

String _yesNoUnknown(bool? value) {
  if (value == null) return 'unknown';
  return value ? 'yes' : 'no';
}

String _eventSummary(AutomationEvent? event) {
  if (event == null) return 'none';
  if (event.category == 'trigger_detected') {
    return '${event.trigger.toUpperCase()} detected';
  }
  if (event.isOrderEvent) {
    final id = event.kisOdno ?? event.brokerOrderId ?? event.orderId;
    return id == null ? event.result : '${event.result} $id';
  }
  return event.result.isEmpty ? event.category : event.result;
}

String _quantity(double value) {
  if (value == value.roundToDouble()) return value.toStringAsFixed(0);
  return value
      .toStringAsFixed(6)
      .replaceFirst(RegExp(r'0+$'), '')
      .replaceFirst(RegExp(r'\.$'), '');
}

String _cleanStatus(String value) {
  if (value.isEmpty) return 'n/a';
  return value.replaceAll('_', ' ').toUpperCase();
}
