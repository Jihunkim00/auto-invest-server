import 'package:flutter/material.dart';

import '../../core/theme/app_theme.dart';
import '../../core/utils/timestamp_formatter.dart';
import '../../core/widgets/section_card.dart';
import '../../core/widgets/responsive_layout.dart';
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
              child: LayoutBuilder(builder: (context, constraints) {
                final size = ResponsiveViewport.of(context, constraints);
                final desktop = size.isDesktop;
                final gap = desktop ? AppTheme.desktopGap : 12.0;
                final details = _AccountDetails(
                  summary: summary,
                  currency: currency,
                  ko: ko,
                  unknown: unknown,
                  desktop: desktop,
                );
                final allocation = desktop && !stale
                    ? _AssetAllocation.fromSummary(summary, currency, ko)
                    : null;
                return Align(
                  alignment: Alignment.topCenter,
                  child: ConstrainedBox(
                    constraints: BoxConstraints(
                        maxWidth: desktop ? size.dashboardMaxWidth : 1040),
                    child: ListView(
                      key: ValueKey(
                          'assets-scroll-${controller.tradeFillContextKey}'),
                      padding: EdgeInsets.all(desktop
                          ? AppTheme.desktopInset
                          : AppTheme.pagePadding),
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
                        if (!ResponsiveViewport.hasDesktopShell(context))
                          Text([
                            isKis ? 'KIS / KR' : 'Alpaca / US',
                            switch (environment.trim().toLowerCase()) {
                              'live' => 'LIVE',
                              'paper' => 'PAPER',
                              _ => label('환경 미확인', 'Environment unknown'),
                            },
                            currency,
                          ].join(' · '))
                        else
                          Text(currency,
                              style: Theme.of(context).textTheme.labelMedium),
                        const SizedBox(height: 4),
                        Text(
                            '${label('마지막 성공 조회', 'Last successful refresh')} · ${assetKst(lastSuccess, unknown)}',
                            key: const ValueKey('assets-last-success'),
                            style: desktop
                                ? Theme.of(context).textTheme.bodySmall
                                : null),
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
                            unknown: unknown,
                            desktop: desktop),
                        SizedBox(height: desktop ? gap : 8),
                        ResponsiveColumns(
                          columns: allocation == null ? 1 : 2,
                          spacing: gap,
                          children: [
                            if (allocation != null) allocation,
                            details
                          ],
                        ),
                        SizedBox(height: gap),
                        Wrap(
                          spacing: 8,
                          runSpacing: 4,
                          children: [
                            for (final section in _AssetSection.values)
                              ChoiceChip(
                                key: ValueKey('assets-${section.name}-tab'),
                                labelStyle: Theme.of(context)
                                    .textTheme
                                    .labelLarge
                                    ?.copyWith(
                                        color: Theme.of(context)
                                            .colorScheme
                                            .onSurface),
                                checkmarkColor:
                                    Theme.of(context).colorScheme.onSurface,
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
                              desktop: desktop,
                              controller: userScoped || stale || !isKis
                                  ? null
                                  : controller,
                            ),
                          _AssetSection.transactions => widget.active
                              ? ResponsiveColumns(
                                  columns: desktop ? 2 : 1,
                                  spacing: desktop ? gap : 8,
                                  children: [
                                      _OpenOrders(
                                          summary: summary,
                                          currency: currency,
                                          ko: ko,
                                          unknown: unknown),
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
                );
              }),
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
      required this.unknown,
      required this.desktop});

  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;
  final bool desktop;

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
    final assets = AssetMetric(ko ? '총자산' : 'Total assets',
        assetMoney(currency, balance?.totalAssetValue, unknown),
        prominent: desktop,
        icon: desktop ? Icons.account_balance_wallet_outlined : null,
        key: const ValueKey('assets-total-value'));
    final profit = AssetMetric(ko ? '평가손익' : 'Unrealized P/L',
        assetMoney(currency, pnl, unknown, signed: true),
        profit: pnl,
        prominent: desktop,
        icon: desktop ? Icons.show_chart_outlined : null);
    final stock = AssetMetric(ko ? '주식 평가액' : 'Stock market value',
        assetMoney(currency, value, unknown),
        prominent: desktop, icon: desktop ? Icons.layers_outlined : null);
    final cashBalance = AssetMetric(
        ko ? '현금 잔액' : 'Cash balance', assetMoney(currency, cash, unknown),
        prominent: desktop, icon: desktop ? Icons.payments_outlined : null);
    const key = ValueKey('assets-summary-card');
    if (desktop) {
      return ResponsiveColumns(
        key: key,
        columns: MediaQuery.textScalerOf(context).scale(14) > 20 ? 2 : 4,
        spacing: AppTheme.desktopGap,
        children: [
          for (final metric in [assets, cashBalance, stock, profit])
            SectionCard(
                padding: const EdgeInsets.all(AppTheme.desktopCardPadding),
                child: metric),
        ],
      );
    }
    return SectionCard(
      key: key,
      child: AssetMetrics(children: [
        assets,
        profit,
        AssetMetric(
            ko ? '평가수익률' : 'Unrealized return',
            assetReturn(
                pnl == null ? null : account?.knownUnrealizedReturn, unknown)),
        stock,
        cashBalance,
      ]),
    );
  }
}

class _AccountDetails extends StatelessWidget {
  const _AccountDetails(
      {required this.summary,
      required this.currency,
      required this.ko,
      required this.unknown,
      required this.desktop});

  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;
  final bool desktop;

  @override
  Widget build(BuildContext context) {
    final account = summary;
    final balance =
        account != null && !account.balanceUnavailable ? account : null;
    final title = Text(ko ? '계좌 상세' : 'Account details');
    final metrics = AssetMetrics(children: [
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
        AssetMetric('D+1', assetMoney(currency, balance?.d1Cash, unknown)),
        AssetMetric('D+2', assetMoney(currency, balance?.d2Cash, unknown)),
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
      if (desktop)
        AssetMetric(ko ? '평가수익률' : 'Unrealized return',
            assetReturn(account?.knownUnrealizedReturn, unknown)),
    ]);
    if (desktop) {
      return SectionCard(
        key: const ValueKey('assets-desktop-account-details'),
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          DefaultTextStyle.merge(
              style: Theme.of(context).textTheme.titleMedium, child: title),
          const SizedBox(height: 8),
          metrics,
        ]),
      );
    }
    return Card(
      margin: EdgeInsets.zero,
      child: ExpansionTile(
        key: const ValueKey('assets-account-details'),
        shape: const Border(),
        title: title,
        childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
        expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
        children: [metrics],
      ),
    );
  }
}

class _AssetAllocation extends StatelessWidget {
  const _AssetAllocation(this.cash, this.stock, this.total, this.ko);

  final double cash;
  final double stock;
  final double total;
  final bool ko;

  static _AssetAllocation? fromSummary(
      PortfolioSummary? account, String currency, bool ko) {
    if (account == null ||
        account.balanceUnavailable ||
        !account.cashKnown ||
        !account.marketValueKnown) {
      return null;
    }
    final total = account.totalAssetValue;
    final cash = account.cashBalance ?? account.cash;
    final stock = account.stockEvaluationAmount ?? account.totalMarketValue;
    final precision = currency == 'KRW' ? 1 : 0.01;
    if (total == null ||
        !total.isFinite ||
        total <= 0 ||
        !stock.isFinite ||
        stock < 0 ||
        !cash.isFinite ||
        cash < 0 ||
        stock + cash <= 0 ||
        (stock + cash - total).abs() > precision) {
      return null;
    }
    return _AssetAllocation(cash, stock, stock + cash, ko);
  }

  @override
  Widget build(BuildContext context) => SectionCard(
        key: const ValueKey('assets-desktop-allocation'),
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(ko ? '자산 배분' : 'Asset allocation',
              style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 12),
          ClipRRect(
            borderRadius: BorderRadius.circular(8),
            child: LinearProgressIndicator(
              value: stock / total,
              minHeight: 8,
              color: AppTheme.primaryAccent,
              backgroundColor: AppTheme.hairline,
              semanticsLabel: ko ? '주식 비중' : 'Share invested in stocks',
            ),
          ),
          const SizedBox(height: 8),
          Wrap(spacing: 16, runSpacing: 4, children: [
            Text('${ko ? '주식' : 'Stocks'} ${assetReturn(stock / total, '')}'),
            Text('${ko ? '현금' : 'Cash'} ${assetReturn(cash / total, '')}'),
          ]),
        ]),
      );
}

class _Holdings extends StatelessWidget {
  const _Holdings(
      {required this.summary,
      required this.currency,
      required this.ko,
      required this.unknown,
      required this.loading,
      required this.desktop,
      required this.controller});

  final PortfolioSummary? summary;
  final String currency;
  final bool ko;
  final String unknown;
  final bool loading;
  final bool desktop;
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
    if (desktop) {
      return _HoldingsTable(
        positions: account.positions,
        currency: currency,
        ko: ko,
        unknown: unknown,
        controller: controller,
      );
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

class _HoldingsTable extends StatefulWidget {
  const _HoldingsTable(
      {required this.positions,
      required this.currency,
      required this.ko,
      required this.unknown,
      required this.controller});

  final List<PositionSummary> positions;
  final String currency;
  final bool ko;
  final String unknown;
  final DashboardController? controller;

  @override
  State<_HoldingsTable> createState() => _HoldingsTableState();
}

class _HoldingsTableState extends State<_HoldingsTable> {
  int? _sortColumn;
  bool _ascending = true;

  double? _amount(PositionSummary p, int column) => switch (column) {
        1 => p.quantityKnown ? p.qty : null,
        2 => p.avgEntryPriceKnown ? p.avgEntryPrice : null,
        3 => p.currentPrice,
        4 => p.marketValueKnown ? p.marketValue : null,
        5 => p.unrealizedPlKnown ? p.unrealizedPl : null,
        6 => p.reportedUnrealizedReturn ??
            (p.unrealizedReturnKnown ? p.unrealizedPlpc : null),
        _ => null,
      };

  @override
  Widget build(BuildContext context) {
    final ko = widget.ko;
    final columns = ko
        ? ['종목', '수량', '평균 매입가', '현재가', '평가액', '평가손익', '수익률']
        : [
            'Holding',
            'Quantity',
            'Avg. cost',
            'Price',
            'Market value',
            'Unrealized P/L',
            'Return'
          ];
    final positions = [...widget.positions];
    if (_sortColumn case final column?) {
      positions.sort((a, b) {
        if (column == 0) {
          return _ascending
              ? a.symbol.compareTo(b.symbol)
              : b.symbol.compareTo(a.symbol);
        }
        final left = _amount(a, column);
        final right = _amount(b, column);
        if (left == null) return right == null ? 0 : 1;
        if (right == null) return -1;
        return _ascending ? left.compareTo(right) : right.compareTo(left);
      });
    }
    String value(PositionSummary p, int column) {
      final amount = _amount(p, column);
      return switch (column) {
        1 => assetQuantity(amount, widget.unknown),
        6 => assetReturn(amount, widget.unknown),
        _ => assetMoney(widget.currency, amount, widget.unknown,
            signed: column == 5),
      };
    }

    return Card(
      key: const ValueKey('assets-desktop-holdings'),
      margin: EdgeInsets.zero,
      clipBehavior: Clip.antiAlias,
      child: LayoutBuilder(builder: (context, constraints) {
        return SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: ConstrainedBox(
            constraints: BoxConstraints(minWidth: constraints.maxWidth),
            child: DataTable(
              sortAscending: _ascending,
              sortColumnIndex: _sortColumn,
              columns: [
                for (var i = 0; i < columns.length; i++)
                  DataColumn(
                    label: Text(columns[i]),
                    columnWidth: IntrinsicColumnWidth(flex: i == 0 ? 2.5 : 1),
                    numeric: i != 0,
                    onSort: (column, ascending) => setState(() {
                      _sortColumn = column;
                      _ascending = ascending;
                    }),
                  ),
              ],
              rows: [
                for (final p in positions)
                  DataRow(key: ValueKey(p.symbol), cells: [
                    DataCell(TextButton(
                      key: ValueKey('asset-holding-${p.symbol}'),
                      onPressed: () => showDialog<void>(
                        context: context,
                        builder: (context) => AlertDialog(
                          title: Text(
                              p.name.trim().isEmpty || p.name == p.symbol
                                  ? p.symbol
                                  : '${p.name} (${p.symbol})'),
                          content: SizedBox(
                              width: 480,
                              child: SingleChildScrollView(
                                  child: _Holding(
                                position: p,
                                currency: widget.currency,
                                ko: ko,
                                unknown: widget.unknown,
                                controller: widget.controller,
                                detailsOnly: true,
                              ))),
                          actions: [
                            TextButton(
                                onPressed: () => Navigator.of(context).pop(),
                                child: Text(ko ? '닫기' : 'Close'))
                          ],
                        ),
                      ),
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(maxWidth: 220),
                        child: Text(
                            p.name.trim().isEmpty || p.name == p.symbol
                                ? p.symbol
                                : '${p.name} · ${p.symbol}',
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis),
                      ),
                    )),
                    for (var i = 1; i < columns.length; i++)
                      DataCell(Text(value(p, i))),
                  ]),
              ],
            ),
          ),
        );
      }),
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
      required this.controller,
      this.detailsOnly = false});

  final PositionSummary position;
  final String currency;
  final bool ko;
  final String unknown;
  final DashboardController? controller;
  final bool detailsOnly;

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
    final details = <Widget>[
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
            assetMoney(currency,
                position.costBasisKnown ? position.costBasis : null, unknown)),
        AssetMetric(
            ko ? '평가수익률' : 'Unrealized return', assetReturn(ratio, unknown)),
      ]),
      if (managed != null)
        Text(
            '${ko ? '보호 관리 상태' : 'Protection status'} · ${managed.holdingStatus}'),
      if (stop is num) Text('${ko ? '프로필 손절' : 'Profile stop-loss'} · $stop%'),
      if (take is num)
        Text('${ko ? '프로필 익절' : 'Profile take-profit'} · $take%'),
    ];
    if (detailsOnly) {
      return Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: details,
      );
    }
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
      children: details,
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
