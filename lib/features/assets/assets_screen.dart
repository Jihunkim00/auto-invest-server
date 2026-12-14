import 'package:flutter/material.dart';

import '../../core/theme/app_theme.dart';
import '../../core/utils/timestamp_formatter.dart';
import '../../core/widgets/section_card.dart';
import '../../models/portfolio_summary.dart';
import '../dashboard/dashboard_controller.dart';
import 'asset_metrics.dart';
import 'asset_trade_history.dart';

enum _AssetSection { holdings, transactions, performance }

class AssetsScreen extends StatefulWidget {
  const AssetsScreen({
    super.key,
    required this.controller,
    this.userScoped = false,
    this.active = true,
  });

  final DashboardController controller;
  final bool userScoped;
  final bool active;

  @override
  State<AssetsScreen> createState() => _AssetsScreenState();
}

class _AssetsScreenState extends State<AssetsScreen> {
  _AssetSection _section = _AssetSection.holdings;

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
        animation: widget.controller,
        builder: (context, _) {
          final controller = widget.controller;
          final userScoped =
              widget.userScoped || controller.isRegularUserSession;
          final provider = controller.selectedProvider;
          final snapshot =
              userScoped ? controller.userBrokerAccountFor(provider) : null;
          final summary = userScoped
              ? controller.userPortfolioSummaryFor(provider)
              : controller.portfolioLoaded
                  ? controller.selectedPortfolioSummary
                  : null;
          final loading = userScoped
              ? controller.userBrokerAccountLoadingFor(provider) ||
                  controller.userHomeContextLoading
              : controller.portfolioLoading ||
                  (controller.loading && !controller.portfolioLoaded);
          final isKis = controller.isKisSelected;
          final environment = snapshot?.environment ??
              summary?.environment ??
              (!userScoped && !isKis ? 'paper' : '');
          final currency = isKis ? 'KRW' : 'USD';
          final lastSuccess = summary?.staleAccountSnapshotAt ??
              summary?.accountSnapshotAt ??
              (userScoped ? null : controller.portfolioLoadedAt);
          final failed = userScoped
              ? controller.userBrokerAccountErrorFor(provider) != null
              : controller.portfolioLoadError != null;
          final stale = summary?.isStale == true ||
              summary?.staleAccountSnapshotAt != null ||
              snapshot?.isStale == true ||
              (failed && lastSuccess != null);
          final ko = controller.strings.isKorean;
          final unknown = ko ? '미확인' : 'Unknown';
          String label(String korean, String english) => ko ? korean : english;
          return Material(
            type: MaterialType.transparency,
            child: SafeArea(
              child: Align(
                alignment: Alignment.topCenter,
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 1040),
                  child: ListView(
                    key: ValueKey(
                        'assets-scroll-${controller.tradeFillContextKey}'),
                    padding: const EdgeInsets.all(AppTheme.pagePadding),
                    children: [
                      Row(children: [
                        Expanded(
                            child: Text(controller.strings.assets,
                                style: Theme.of(context)
                                    .textTheme
                                    .headlineMedium)),
                        IconButton(
                          key: const ValueKey('assets-refresh'),
                          tooltip: label('계좌 새로고침', 'Refresh account'),
                          onPressed: loading
                              ? null
                              : controller.refreshSelectedAccount,
                          icon: const Icon(Icons.refresh),
                        ),
                      ]),
                      Text([
                        isKis ? 'KIS / KR' : 'Alpaca / US',
                        switch (environment.trim().toLowerCase()) {
                          'live' => 'LIVE',
                          'paper' => 'PAPER',
                          _ => label('환경 미확인', 'Environment unknown'),
                        },
                        currency,
                      ].join(' · ')),
                      const SizedBox(height: 4),
                      Text(
                          '${label('마지막 성공 조회', 'Last successful refresh')} · ${assetKst(lastSuccess, unknown)}',
                          key: const ValueKey('assets-last-success')),
                      if (loading) const LinearProgressIndicator(),
                      if (stale ||
                          failed ||
                          (!loading && summary == null) ||
                          (summary?.hasUnavailableKisData ?? false)) ...[
                        const SizedBox(height: 6),
                        Text(
                          stale
                              ? label(
                                  '이전 계좌 정보', 'Showing previous account data')
                              : label('일부 또는 전체 계좌 정보를 조회할 수 없습니다.',
                                  'Some or all account data is unavailable.'),
                          key: const ValueKey('assets-snapshot-warning'),
                          style: const TextStyle(color: AppTheme.warning),
                        ),
                      ],
                      if (summary?.kisAuthErrorMessage case final message?)
                        Text(message,
                            style: const TextStyle(color: AppTheme.warning)),
                      const SizedBox(height: 14),
                      _AssetSummary(
                          summary: summary,
                          currency: currency,
                          ko: ko,
                          unknown: unknown),
                      const SizedBox(height: 8),
                      _AccountDetails(
                          summary: summary,
                          currency: currency,
                          ko: ko,
                          unknown: unknown),
                      const SizedBox(height: 12),
                      Wrap(
                        spacing: 8,
                        runSpacing: 4,
                        children: [
                          for (final section in _AssetSection.values)
                            ChoiceChip(
                              key: ValueKey('assets-${section.name}-tab'),
                              label: Text(switch (section) {
                                _AssetSection.holdings =>
                                  label('보유 종목', 'Holdings'),
                                _AssetSection.transactions =>
                                  label('거래 내역', 'Transactions'),
                                _AssetSection.performance =>
                                  label('투자 성과', 'Performance'),
                              }),
                              selected: _section == section,
                              onSelected: (_) =>
                                  setState(() => _section = section),
                            ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      switch (_section) {
                        _AssetSection.holdings => _Holdings(
                            summary: summary,
                            ko: ko,
                            unknown: unknown,
                            currency: currency,
                            loading: loading,
                            controller: userScoped || stale || !isKis
                                ? null
                                : controller,
                          ),
                        _AssetSection.transactions => widget.active
                            ? Column(
                                crossAxisAlignment: CrossAxisAlignment.stretch,
                                children: [
                                    _OpenOrders(
                                        summary: summary,
                                        currency: currency,
                                        ko: ko,
                                        unknown: unknown),
                                    const SizedBox(height: 8),
                                    AssetTradeHistory(
                                      key: ValueKey(
                                          controller.tradeFillContextKey),
                                      controller: controller,
                                      environment: environment,
                                    ),
                                  ])
                            : const SizedBox.shrink(),
                        _AssetSection.performance => SectionCard(
                            key: const ValueKey('assets-performance-limited'),
                            child: Text(label(
                              '기간별 수익률, 실현 손익과 과거 자산 추이를 계산할 수 있는 계좌 이력이 제공되지 않습니다. 현재 평가손익은 위에서 확인할 수 있습니다.',
                              'Period returns, realized P/L and historical asset values require account history that is unavailable. Current unrealized P/L is shown above.',
                            )),
                          ),
                      },
                    ],
                  ),
                ),
              ),
            ),
          );
        },
      );
}

class _AssetSummary extends StatelessWidget {
  const _AssetSummary(
      {required this.summary,
      required this.currency,
      required this.ko,
      required this.unknown});

  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;

  @override
  Widget build(BuildContext context) {
    final account = summary;
    final balance =
        account != null && !account.balanceUnavailable ? account : null;
    final anyData = account != null &&
            (!account.balanceUnavailable || !account.positionsUnavailable)
        ? account
        : null;
    final pnl =
        anyData?.unrealizedPlKnown == true ? anyData!.totalUnrealizedPl : null;
    final value = anyData?.marketValueKnown == true
        ? anyData!.stockEvaluationAmount ?? anyData.totalMarketValue
        : null;
    final cash = balance?.cashKnown == true
        ? balance!.cashBalance ?? balance.cash
        : null;
    return SectionCard(
      key: const ValueKey('assets-summary-card'),
      child: AssetMetrics(children: [
        AssetMetric(ko ? '총자산' : 'Total assets',
            assetMoney(currency, balance?.totalAssetValue, unknown),
            key: const ValueKey('assets-total-value')),
        AssetMetric(ko ? '평가손익' : 'Unrealized P/L',
            assetMoney(currency, pnl, unknown, signed: true),
            profit: pnl),
        AssetMetric(
            ko ? '평가수익률' : 'Unrealized return',
            assetReturn(
                pnl == null ? null : account?.knownUnrealizedReturn, unknown)),
        AssetMetric(ko ? '주식 평가액' : 'Stock market value',
            assetMoney(currency, value, unknown)),
        AssetMetric(
            ko ? '현금 잔액' : 'Cash balance', assetMoney(currency, cash, unknown)),
      ]),
    );
  }
}

class _AccountDetails extends StatelessWidget {
  const _AccountDetails(
      {required this.summary,
      required this.currency,
      required this.ko,
      required this.unknown});

  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;

  @override
  Widget build(BuildContext context) {
    final account = summary;
    final balance =
        account != null && !account.balanceUnavailable ? account : null;
    return Card(
      margin: EdgeInsets.zero,
      child: ExpansionTile(
        key: const ValueKey('assets-account-details'),
        shape: const Border(),
        title: Text(ko ? '계좌 상세' : 'Account details'),
        childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
        expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          AssetMetrics(children: [
            AssetMetric(
                currency == 'KRW'
                    ? (ko ? '주문 가능 금액' : 'Orderable cash')
                    : (ko ? '매수 가능 금액' : 'Buying power'),
                balance?.orderableCashStatus == 'candidate_required' &&
                        balance?.orderableCash == null
                    ? (ko ? '종목별 주문 시 확인' : 'Calculated per order')
                    : assetMoney(currency, balance?.orderableCash, unknown)),
            if (currency == 'KRW') ...[
              AssetMetric(ko ? '출금 가능 금액' : 'Withdrawable cash',
                  assetMoney(currency, balance?.withdrawableCash, unknown)),
              AssetMetric(
                  'D+1', assetMoney(currency, balance?.d1Cash, unknown)),
              AssetMetric(
                  'D+2', assetMoney(currency, balance?.d2Cash, unknown)),
            ],
            AssetMetric(
                ko ? '총 매입 원가' : 'Total cost basis',
                assetMoney(
                    currency,
                    account != null &&
                            account.costBasisKnown &&
                            (!account.positionsUnavailable || balance != null)
                        ? account.totalCostBasis
                        : null,
                    unknown)),
          ]),
        ],
      ),
    );
  }
}

class _Holdings extends StatelessWidget {
  const _Holdings(
      {required this.summary,
      required this.currency,
      required this.ko,
      required this.unknown,
      required this.loading,
      required this.controller});

  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;
  final bool loading;
  final DashboardController? controller;

  @override
  Widget build(BuildContext context) {
    final account = summary;
    if (account == null ||
        account.positionsUnavailable ||
        account.positions.isEmpty) {
      return SectionCard(
          child: Text(
        account == null || account.positionsUnavailable
            ? (loading
                ? (ko ? '보유 종목 조회 중' : 'Loading holdings')
                : (ko ? '보유 종목을 조회할 수 없습니다.' : 'Holdings unavailable.'))
            : (ko ? '보유 종목 없음' : 'No holdings'),
      ));
    }
    return Card(
      margin: EdgeInsets.zero,
      child: Column(children: [
        for (final position in account.positions)
          _Holding(
            key: ValueKey('asset-holding-${position.symbol}'),
            position: position,
            currency: currency,
            ko: ko,
            unknown: unknown,
            controller: controller,
          ),
      ]),
    );
  }
}

class _Holding extends StatelessWidget {
  const _Holding(
      {super.key,
      required this.position,
      required this.currency,
      required this.ko,
      required this.unknown,
      required this.controller});

  final PositionSummary position;
  final String currency;
  final bool ko;
  final String unknown;
  final DashboardController? controller;

  @override
  Widget build(BuildContext context) {
    final pnl = position.unrealizedPlKnown ? position.unrealizedPl : null;
    final name = position.name.trim();
    final symbol = position.symbol;
    final managed = controller?.kisManagedPositions
        .where((item) => item.symbol == symbol)
        .firstOrNull;
    final ratio = position.reportedUnrealizedReturn ??
        (position.unrealizedReturnKnown ? position.unrealizedPlpc : null);
    final stop = managed?.rawPayload['profile_stop_loss_pct'];
    final take = managed?.rawPayload['profile_take_profit_pct'];
    return ExpansionTile(
      shape: const Border(),
      title: Text(name.isEmpty || name == symbol ? symbol : '$name ($symbol)'),
      subtitle: Text([
        '${assetQuantity(position.quantityKnown ? position.qty : null, unknown)} ${ko ? '주' : position.qty == 1 ? 'share' : 'shares'}',
        assetMoney(currency,
            position.marketValueKnown ? position.marketValue : null, unknown),
        assetMoney(currency, pnl, unknown, signed: true),
      ].join(' · ')),
      expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
      childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
      children: [
        AssetMetrics(children: [
          AssetMetric(
              ko ? '평균 매입가' : 'Average acquisition price',
              assetMoney(
                  currency,
                  position.avgEntryPriceKnown ? position.avgEntryPrice : null,
                  unknown)),
          AssetMetric(ko ? '현재가' : 'Current price',
              assetMoney(currency, position.currentPrice, unknown)),
          AssetMetric(
              ko ? '매입 원가' : 'Cost basis',
              assetMoney(
                  currency,
                  position.costBasisKnown ? position.costBasis : null,
                  unknown)),
          AssetMetric(
              ko ? '평가수익률' : 'Unrealized return', assetReturn(ratio, unknown)),
        ]),
        if (managed != null)
          Text(
              '${ko ? '보호 관리 상태' : 'Protection status'} · ${managed.holdingStatus}'),
        if (stop is num)
          Text('${ko ? '프로필 손절' : 'Profile stop-loss'} · $stop%'),
        if (take is num)
          Text('${ko ? '프로필 익절' : 'Profile take-profit'} · $take%'),
      ],
    );
  }
}

class _OpenOrders extends StatelessWidget {
  const _OpenOrders(
      {required this.summary,
      required this.currency,
      required this.ko,
      required this.unknown});
  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;

  @override
  Widget build(BuildContext context) {
    final account = summary;
    return SectionCard(
      key: const ValueKey('assets-open-orders'),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(ko ? '미체결 주문' : 'Open orders',
              style: Theme.of(context).textTheme.titleMedium),
          if (account == null || account.openOrdersUnavailable)
            Text(ko ? '미체결 주문을 조회할 수 없습니다.' : 'Open orders unavailable.')
          else if (account.pendingOrders.isEmpty)
            Text(ko ? '미체결 주문 없음' : 'No open orders')
          else
            for (final order in account.pendingOrders)
              Padding(
                key: ValueKey('assets-open-order-${order.id}'),
                padding: const EdgeInsets.only(top: 8),
                child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text([
                        order.name.isEmpty
                            ? order.symbol
                            : '${order.name} (${order.symbol})',
                        if (order.side.isNotEmpty) order.side.toUpperCase(),
                        assetQuantity(order.qty, unknown),
                        assetMoney(
                            currency, order.price ?? order.limitPrice, unknown),
                        if (order.status.isNotEmpty) order.status.toUpperCase(),
                      ].join(' · ')),
                      if (parseTimestampToKst(order.submittedAt)
                          case final submitted?)
                        Text(
                            '${ko ? '주문 접수' : 'Submitted'} · ${assetKst(submitted.subtract(const Duration(hours: 9)), unknown)}'),
                    ]),
              ),
        ],
      ),
    );
  }
}
