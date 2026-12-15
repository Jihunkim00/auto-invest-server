import 'package:flutter/material.dart';
import 'package:intl/intl.dart';

import '../../core/theme/app_theme.dart';

String assetMoney(String currency, double? value, String unknown,
    {bool signed = false}) {
  if (value == null || !value.isFinite) return unknown;
  final (symbol, decimals) = switch (currency) {
    'KRW' => ('₩', 0),
    'USD' => (r'$', 2),
    _ => ('$currency ', 2),
  };
  final amount = NumberFormat.currency(
    locale: 'en_US',
    symbol: symbol,
    decimalDigits: decimals,
  ).format(value);
  return signed && value > 0 ? '+$amount' : amount;
}

String assetQuantity(double? value, String unknown) => value == null
    ? unknown
    : NumberFormat('0.#########', 'en_US').format(value);

String assetReturn(double? ratio, String unknown) =>
    ratio == null || !ratio.isFinite
        ? unknown
        : '${(ratio * 100).toStringAsFixed(2)}%';

String assetKst(DateTime? instant, String unknown) => instant == null
    ? unknown
    : "${DateFormat('yyyy-MM-dd HH:mm:ss', 'en_US').format(instant.toUtc().add(const Duration(hours: 9)))} KST";

class AssetMetrics extends StatelessWidget {
  const AssetMetrics(
      {super.key, required this.children, this.minColumnWidth = 132});

  final List<Widget> children;
  final double minColumnWidth;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (context, constraints) {
          const gap = 12.0;
          final scale = MediaQuery.textScalerOf(context).scale(14) / 14;
          final columns = (constraints.maxWidth / (minColumnWidth * scale))
              .floor()
              .clamp(1, children.length);
          final width = (constraints.maxWidth - gap * (columns - 1)) / columns;
          return Wrap(
            spacing: gap,
            runSpacing: 12,
            children: [
              for (final child in children)
                SizedBox(width: width, child: child),
            ],
          );
        },
      );
}

class AssetMetric extends StatelessWidget {
  const AssetMetric(this.label, this.value,
      {super.key, this.profit, this.prominent = false, this.icon});

  final String label;
  final String value;
  final double? profit;
  final bool prominent;
  final IconData? icon;

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (icon case final glyph?)
            Row(children: [
              Expanded(
                  child: Text(label,
                      style: Theme.of(context).textTheme.bodySmall)),
              const SizedBox(width: 6),
              Icon(glyph,
                  size: 19, color: Theme.of(context).colorScheme.primary),
            ])
          else
            Text(label, style: Theme.of(context).textTheme.bodySmall),
          SizedBox(height: prominent ? 8 : 3),
          Text(
            value,
            style: (prominent
                    ? Theme.of(context).textTheme.headlineSmall
                    : Theme.of(context).textTheme.titleMedium)
                ?.copyWith(
              fontFeatures:
                  prominent ? const [FontFeature.tabularFigures()] : null,
              color: switch (profit) {
                final double amount when amount > 0 => AppTheme.positive,
                final double amount when amount < 0 => AppTheme.danger,
                _ => null,
              },
            ),
          ),
        ],
      );
}
