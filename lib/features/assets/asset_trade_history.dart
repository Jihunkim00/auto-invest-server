import 'dart:async';

import 'package:flutter/material.dart';

import '../../core/theme/app_theme.dart';
import '../../core/widgets/section_card.dart';
import '../../models/trade_fill_history.dart';
import '../dashboard/dashboard_controller.dart';
import 'asset_metrics.dart';

class AssetTradeHistory extends StatefulWidget {
  const AssetTradeHistory(
      {super.key, required this.controller, required this.environment});
  final DashboardController controller;
  final String environment;

  @override
  State<AssetTradeHistory> createState() => _AssetTradeHistoryState();
}

class _AssetTradeHistoryState extends State<AssetTradeHistory> {
  @override
  void initState() {
    super.initState();
    scheduleMicrotask(() {
      if (mounted) unawaited(widget.controller.loadTradeFills());
    });
  }

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    final ko = controller.strings.isKorean;
    final unknown = controller.strings.unknownValue;
    final page = controller.tradeFillPage;
    final environment = widget.environment.toLowerCase();
    final differentEnvironment = page?.environment != null &&
        (environment == 'live' || environment == 'paper') &&
        page!.environment!.toLowerCase() != environment;
    final currency = controller.isKisSelected ? 'KRW' : 'USD';
    final periods = {
      'today': ko ? '오늘' : 'Today',
      'week': ko ? '1주' : 'Week',
      'month': ko ? '1개월' : 'Month',
      'year': ko ? '1년' : 'Year',
    };
    return SectionCard(
      key: const ValueKey('assets-completed-fills'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(ko ? '완료된 체결' : 'Completed executions',
              style: Theme.of(context).textTheme.titleMedium),
          Wrap(spacing: 8, runSpacing: 4, children: [
            for (final entry in periods.entries)
              ChoiceChip(
                key: ValueKey('trade-period-${entry.key}'),
                label: Text(entry.value),
                selected: controller.tradeFillPeriod == entry.key,
                onSelected: (_) => controller.loadTradeFills(period: entry.key),
              ),
          ]),
          if (controller.tradeFillLoading)
            const LinearProgressIndicator(
                key: ValueKey('trade-history-loading'))
          else if (controller.tradeFillError != null ||
              differentEnvironment) ...[
            Text(
              ko
                  ? controller.tradeFillError ?? '현재 계좌의 체결 내역을 조회할 수 없습니다.'
                  : 'Execution history is unavailable for the current account.',
              style: const TextStyle(color: AppTheme.warning),
            ),
            if (controller.tradeFillErrorCode == 'historical_query_after_close')
              Text(ko
                  ? '과거 체결 내역은 15:30 이후 다시 조회해 주세요.'
                  : 'Historical executions are available after 15:30 KST.'),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                key: const ValueKey('trade-history-retry'),
                onPressed: () => controller.loadTradeFills(force: true),
                child: Text(ko ? '다시 시도' : 'Retry'),
              ),
            ),
          ] else if (page != null) ...[
            if (page.count == 0)
              Text(ko
                  ? '선택한 기간에 실제 체결 내역이 없습니다.'
                  : 'No executions in this period.')
            else ...[
              Wrap(spacing: 14, runSpacing: 4, children: [
                Text(ko ? '체결 ${page.count}건' : '${page.count} executions',
                    key: const ValueKey('trade-history-count')),
                Text(
                    '${ko ? '매수' : 'Buy'} ${assetMoney(currency, page.buyAmount, unknown)}',
                    key: const ValueKey('trade-history-buy-total')),
                Text(
                    '${ko ? '매도' : 'Sell'} ${assetMoney(currency, page.sellAmount, unknown)}'),
                if (page.unknownAmountCount > 0)
                  Text(ko
                      ? '금액 미확인 ${page.unknownAmountCount}건'
                      : '${page.unknownAmountCount} amounts unknown'),
              ]),
              for (final fill in controller.tradeFills)
                _FillRow(fill: fill, ko: ko, unknown: unknown),
              if (page.nextOffset != null)
                TextButton(
                  key: const ValueKey('trade-history-more'),
                  onPressed: controller.tradeFillLoadingMore
                      ? null
                      : () => controller.loadTradeFills(more: true),
                  child: Text(ko ? '더 보기' : 'Load more'),
                ),
            ],
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                key: const ValueKey('trade-history-refresh'),
                onPressed: () => controller.loadTradeFills(force: true),
                icon: const Icon(Icons.refresh, size: 16),
                label: Text(ko ? '체결 새로고침' : 'Refresh executions'),
              ),
            ),
          ],
        ],
      ),
    );
  }
}

class _FillRow extends StatelessWidget {
  const _FillRow({required this.fill, required this.ko, required this.unknown});
  final TradeFill fill;
  final bool ko;
  final String unknown;

  @override
  Widget build(BuildContext context) {
    final side =
        fill.side == 'buy' ? (ko ? '매수' : 'BUY') : (ko ? '매도' : 'SELL');
    final status =
        fill.partial ? (ko ? '부분 체결' : 'Partial fill') : (ko ? '체결' : 'Filled');
    final title =
        fill.name.isEmpty ? fill.symbol : '${fill.name} (${fill.symbol})';
    final timestamp = fill.filledAt == null
        ? '${fill.tradeDate} · ${ko ? '체결 시각 미확인' : 'Execution time unknown'}'
        : assetKst(fill.filledAt, unknown);
    return Padding(
      key: ValueKey('trade-fill-${fill.id}'),
      padding: const EdgeInsets.only(top: 10),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('$side · $title · $status',
            style: Theme.of(context).textTheme.titleSmall),
        Text(
            '${assetQuantity(fill.quantity, unknown)} ${ko ? '주' : 'shares'} · '
            '${assetMoney(fill.currency, fill.averagePrice, unknown)}'),
        Text(
            '${ko ? '체결 금액' : 'Executed amount'} ${assetMoney(fill.currency, fill.amount, unknown)} · $timestamp'),
      ]),
    );
  }
}
