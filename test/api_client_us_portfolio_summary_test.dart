import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:auto_invest_dashboard/models/portfolio_summary.dart';

void main() {
  testWidgets(
      'slow Alpaca account enrichment leaves holdings available and balances unknown',
      (tester) async {
    final account = Completer<http.Response>();
    final paths = <String>[];
    final client = ApiClient(client: MockClient((request) async {
      final path = request.url.path;
      paths.add(path);
      if (path == '/account') return account.future;
      return http.Response(
          jsonEncode({
            'currency': 'USD',
            'positions': [
              {'symbol': 'AAPL', 'qty': 1, 'unrealized_pl': null}
            ],
            'pending_orders': [],
            'total_unrealized_pl': null,
          }),
          200);
    }));
    PortfolioSummary? summary;
    final load =
        client.fetchUsPortfolioSummary().then((result) => summary = result);
    await tester.pump();
    await tester.pump(const Duration(seconds: 9));
    expect(summary, isNull);
    await tester.pump(const Duration(seconds: 1));
    expect(summary?.positions.single.symbol, 'AAPL');
    expect(summary?.balanceUnavailable, isTrue);
    expect(summary?.unrealizedPlKnown, isFalse);
    expect(paths, unorderedEquals(['/account', '/portfolio/summary']));
    account.complete(http.Response('{}', 200));
    await load;
  });
}
