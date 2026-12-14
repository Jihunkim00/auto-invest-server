import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:auto_invest_dashboard/core/network/api_client.dart';

void main() {
  test('missing KIS position and order arrays stay unavailable', () async {
    final client = ApiClient(client: MockClient((request) async {
      final balance = request.url.path == '/kis/account/balance';
      return http.Response(
        jsonEncode(
            balance ? {'cash': 0, 'total_asset_value': 0} : {'count': 0}),
        200,
      );
    }));

    final summary = await client.fetchKrPortfolioSummary();
    expect(summary.positionsUnavailable, isTrue);
    expect(summary.openOrdersUnavailable, isTrue);
    expect(summary.marketValueKnown, isFalse);
    expect(summary.cashBalance, 0);
    expect(summary.totalAssetValue, 0);
  });

  test('fetchKrPortfolioSummary maps normalized KIS asset fields semantically',
      () async {
    final client = ApiClient(
      client: MockClient((request) async {
        if (request.url.path == '/kis/account/balance') {
          return http.Response(
              jsonEncode({
                'cash': 103455,
                'cash_balance': 103455,
                'withdrawable_cash': null,
                'd1_cash': 306130,
                'd2_cash': null,
                'orderable_cash': null,
                'orderable_cash_source': null,
                'orderable_cash_status': 'candidate_required',
                'total_asset_value': 306130,
                'stock_evaluation_amount': 0,
                'purchase_amount': 0,
                'unrealized_pl': 0,
              }),
              200);
        }
        if (request.url.path == '/kis/account/positions') {
          return http.Response(
              jsonEncode({'count': 0, 'positions': const []}), 200);
        }
        if (request.url.path == '/kis/account/open-orders') {
          return http.Response(
              jsonEncode({'count': 0, 'orders': const []}), 200);
        }
        return http.Response('not found', 404);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.currency, 'KRW');
    expect(summary.totalAssetValue, 306130.0);
    expect(summary.stockEvaluationAmount, 0.0);
    expect(summary.totalMarketValue, 0.0);
    expect(summary.cash, 103455.0);
    expect(summary.cashBalance, 103455.0);
    expect(summary.withdrawableCash, isNull);
    expect(summary.orderableCash, isNull);
    expect(summary.orderableCashStatus, 'candidate_required');
    expect(summary.orderableCashSource, isNull);
    expect(summary.d1Cash, 306130.0);
    expect(summary.d2Cash, isNull);
  });

  test('fetchKrPortfolioSummary falls back to dnca_tot_amt for cash', () async {
    final client = ApiClient(
      client: MockClient((request) async {
        if (request.url.path == '/kis/account/balance') {
          return http.Response(
              jsonEncode(
                  {'dnca_tot_amt': '45000', 'stock_evaluation_amount': 0.0}),
              200);
        }
        if (request.url.path == '/kis/account/positions') {
          return http.Response(
              jsonEncode({'count': 0, 'positions': const []}), 200);
        }
        if (request.url.path == '/kis/account/open-orders') {
          return http.Response(
              jsonEncode({'count': 0, 'orders': const []}), 200);
        }
        return http.Response('not found', 404);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.cash, 45000.0);
  });

  test('fetchKrPortfolioSummary computes KR profit percent from cost basis',
      () async {
    final client = ApiClient(
      client: MockClient((request) async {
        if (request.url.path == '/kis/account/balance') {
          return http.Response(
              jsonEncode({
                'purchase_amount': 9830,
                'stock_evaluation_amount': 9867,
                'unrealized_pl': 37,
                'unrealized_plpc': 0,
                'cash': 30000,
              }),
              200);
        }
        if (request.url.path == '/kis/account/positions') {
          return http.Response(
              jsonEncode({
                'count': 1,
                'positions': [
                  {
                    'symbol': '091810',
                    'qty': 11,
                    'avg_entry_price': 893.64,
                    'cost_basis': 9830,
                    'current_price': 897,
                    'market_value': 9867,
                    'unrealized_pl': 37,
                    'unrealized_plpc': 37,
                  }
                ],
              }),
              200);
        }
        if (request.url.path == '/kis/account/open-orders') {
          return http.Response(
              jsonEncode({'count': 0, 'orders': const []}), 200);
        }
        return http.Response('not found', 404);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.totalUnrealizedPlpc, closeTo(37 / 9830, 0.0000001));
    expect(summary.totalUnrealizedPlpc, isNot(37));
    expect(
        summary.positions.single.unrealizedPlpc, closeTo(37 / 9830, 0.0000001));
    expect(summary.positions.single.unrealizedPlpc, isNot(37));
  });

  test('fetchKrPortfolioSummary derives P/L percent from value minus cost',
      () async {
    final client = ApiClient(
      client: MockClient((request) async {
        if (request.url.path == '/kis/account/balance') {
          return http.Response(
              jsonEncode({
                'purchase_amount': 10000,
                'stock_evaluation_amount': 9800,
                'cash': 30000,
              }),
              200);
        }
        if (request.url.path == '/kis/account/positions') {
          return http.Response(
              jsonEncode({
                'count': 1,
                'positions': [
                  {
                    'symbol': '091810',
                    'qty': 10,
                    'avg_entry_price': 1000,
                    'cost_basis': 10000,
                    'current_price': 980,
                    'market_value': 9800,
                    'unrealized_plpc': -200,
                  }
                ],
              }),
              200);
        }
        if (request.url.path == '/kis/account/open-orders') {
          return http.Response(
              jsonEncode({'count': 0, 'orders': const []}), 200);
        }
        return http.Response('not found', 404);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.totalUnrealizedPlpc, closeTo(-200 / 10000, 0.0000001));
    expect(summary.positions.single.unrealizedPl, -200);
    expect(summary.positions.single.unrealizedPlpc, closeTo(-0.02, 0.0000001));
  });

  test('fetchKrPortfolioSummary preserves token expired auth details',
      () async {
    final client = ApiClient(
      client: MockClient((request) async {
        return http.Response(jsonEncode(_tokenExpiredError), 502);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.tokenExpired, isTrue);
    expect(summary.cashKnown, isFalse);
    expect(summary.balanceUnavailable, isTrue);
    expect(summary.positionsUnavailable, isTrue);
    expect(summary.openOrdersUnavailable, isTrue);
    expect(
      summary.kisAuthErrorMessage,
      'KIS token expired. Portfolio data is unavailable until token refresh succeeds.',
    );
    expect(summary.nextRefreshAllowedAt, '2026-05-27T01:00:00+00:00');
  });

  test('fetchKrPortfolioSummary keeps cash when positions fail', () async {
    final client = ApiClient(
      client: MockClient((request) async {
        if (request.url.path == '/kis/account/balance') {
          return http.Response(jsonEncode({'cash': 30000}), 200);
        }
        if (request.url.path == '/kis/account/positions') {
          return http.Response(jsonEncode(_genericKisError), 502);
        }
        if (request.url.path == '/kis/account/open-orders') {
          return http.Response(
              jsonEncode({'count': 0, 'orders': const []}), 200);
        }
        return http.Response('not found', 404);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.cash, 30000);
    expect(summary.cashKnown, isTrue);
    expect(summary.positionsUnavailable, isTrue);
    expect(summary.balanceUnavailable, isFalse);
  });

  test('fetchKrPortfolioSummary keeps positions when balance fails', () async {
    final client = ApiClient(
      client: MockClient((request) async {
        if (request.url.path == '/kis/account/balance') {
          return http.Response(jsonEncode(_genericKisError), 502);
        }
        if (request.url.path == '/kis/account/positions') {
          return http.Response(
              jsonEncode({
                'count': 1,
                'positions': [
                  {
                    'symbol': '005930',
                    'qty': 2,
                    'avg_entry_price': 50000,
                    'cost_basis': 100000,
                    'current_price': 60000,
                    'market_value': 120000,
                    'unrealized_pl': 20000,
                  }
                ],
              }),
              200);
        }
        if (request.url.path == '/kis/account/open-orders') {
          return http.Response(
              jsonEncode({'count': 0, 'orders': const []}), 200);
        }
        return http.Response('not found', 404);
      }),
    );

    final summary = await client.fetchKrPortfolioSummary();

    expect(summary.cashKnown, isFalse);
    expect(summary.balanceUnavailable, isTrue);
    expect(summary.positionsUnavailable, isFalse);
    expect(summary.positions.single.symbol, '005930');
    expect(summary.totalMarketValue, 120000);
  });
}

const _tokenExpiredError = {
  'detail': {
    'message': 'KIS token refresh retry failed.',
    'details': {
      'msg_cd': 'EGW00123',
      'msg1': 'token expired',
      'token_expired': true,
      'refresh_guard_reason': 'too_recent',
      'next_refresh_allowed_at': '2026-05-27T01:00:00+00:00',
    },
  },
};

const _genericKisError = {
  'detail': {
    'message': 'KIS read-only API failed.',
    'details': {
      'msg_cd': 'EGW00001',
      'msg1': 'temporary failure',
    },
  },
};
