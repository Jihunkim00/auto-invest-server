import 'dart:convert';

import 'package:auto_invest_dashboard/core/network/api_client.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

class ResponsiveDashboardFixture {
  ResponsiveDashboardFixture(
      {this.role = 'admin', this.stale = false, this.failedAnalysis = false});

  final String role;
  final bool stale;
  final bool failedAnalysis;
  final requests = <String>[];
  String get username => role == 'admin' ? 'fixture-admin' : 'fixture-user';

  late final api = ApiClient(client: MockClient((request) async {
    final path = request.url.path;
    requests.add('${request.method} $path');
    if (request.method != 'GET') {
      throw StateError('Fixture accepts read-only requests: $path');
    }
    final body = switch (path) {
      '/auth/me' => {
          'authenticated': true,
          'user': {
            'username': username,
            'id': role == 'admin' ? 100 : 101,
            'role': role,
            'enabled': true,
            'setup_completed': true
          },
        },
      '/kis/account/balance' => _balance,
      '/kis/account/positions' => {'positions': _holdings},
      '/kis/account/open-orders' => {'orders': []},
      '/portfolio/summary' => {
          'positions': _usHoldings,
          'pending_orders': [],
          'total_market_value': 520,
          'total_cost_basis': 480,
          'total_unrealized_pl': 40
        },
      '/account' => {'cash': '280', 'equity': '800', 'buying_power': '280'},
      '/scheduler/status' => _scheduler,
      '/users/me/brokers' => {
          'brokers': [
            {'provider': 'kis', 'configured': true, 'environment': 'paper'},
            {'provider': 'alpaca', 'configured': true, 'environment': 'paper'},
          ]
        },
      '/users/me/brokers/kis/account' => _ownerSnapshot('kis'),
      '/users/me/brokers/alpaca/account' => _ownerSnapshot('alpaca'),
      '/users/me/trading/settings' => {
          'trading_mode': 'paper',
          'paper_trading_enabled': true,
          'kill_switch': true,
          'auto_trading_provider': 'kis',
          'auto_trading_enabled': true
        },
      '/users/me/trading/risk-status' => {
          'daily_trade_count': 1,
          'max_daily_trades': 3
        },
      '/runs/automation/ai-decisions/today' ||
      '/users/me/trading/ai-decisions/today' =>
        failedAnalysis ? _failedDecisions : _decisions,
      '/trading/fills' ||
      '/kis/account/executions' ||
      '/users/me/trading/executions' =>
        {
          'status': 'success',
          'environment': role == 'admin' ? 'live' : 'paper',
          'period': 'day',
          'count': 0,
          'limit': 20,
          'offset': 0,
          'has_more': false,
          'total_buy_amount': 0,
          'total_sell_amount': 0,
          'items': [],
        },
      _ => <String, dynamic>{},
    };
    return http.Response(jsonEncode(body), 200,
        headers: {'content-type': 'application/json; charset=utf-8'});
  }));

  Map<String, Object?> get _balance => {
        'environment': 'live',
        'cash_balance': stale ? null : 923000,
        'withdrawable_cash': 900000,
        'orderable_cash_status': 'candidate_required',
        'd1_cash': 12000,
        'd2_cash': 12000,
        'total_asset_value': stale ? null : 2458000,
        'stock_evaluation_amount': 1535000,
        'unrealized_pl': 52400,
        if (stale) 'data_status': 'stale',
        if (stale) 'last_success_at': '2026-12-14T04:10:00Z',
      };

  static const _holdings = [
    {
      'symbol': '005930',
      'name': 'Samsung Electronics',
      'qty': 8,
      'avg_entry_price': 74525,
      'current_price': 77500,
      'cost_basis': 596200,
      'market_value': 620000,
      'unrealized_pl': 23800
    },
    {
      'symbol': '000660',
      'name': 'SK hynix',
      'qty': 3,
      'avg_entry_price': 205700,
      'current_price': 217000,
      'cost_basis': 617100,
      'market_value': 651000,
      'unrealized_pl': 33900
    },
    {
      'symbol': '035420',
      'name': 'NAVER',
      'qty': 1,
      'avg_entry_price': 269300,
      'current_price': 264000,
      'cost_basis': 269300,
      'market_value': 264000,
      'unrealized_pl': -5300
    },
  ];

  static const _usHoldings = [
    {
      'symbol': 'AAPL',
      'name': 'Apple',
      'qty': 2,
      'avg_entry_price': 240,
      'current_price': 260,
      'cost_basis': 480,
      'market_value': 520,
      'unrealized_pl': 40
    },
  ];

  Map<String, Object?> _ownerSnapshot(String broker) => {
        'provider': broker,
        'connected': true,
        'environment': 'paper',
        'fetched_at': '2026-12-14T04:10:00Z',
        'account': broker == 'kis'
            ? {
                'currency': 'KRW',
                'cash': 750000,
                'portfolio_value': 1370000,
                'stock_evaluation_amount': 620000,
                'unrealized_pl': 23800
              }
            : {
                'currency': 'USD',
                'cash': 310,
                'portfolio_value': 830,
                'stock_evaluation_amount': 520,
                'unrealized_pl': 40
              },
        'positions': [
          for (final position
              in broker == 'kis' ? [_holdings.first] : _usHoldings)
            {
              ...position,
              'quantity': position['qty'],
              'avg_price': position['avg_entry_price'],
              'unrealized_pl_pct': broker == 'kis' ? 3.99 : 8.33,
            },
        ],
        'open_orders': [],
      };

  static const _scheduler = {
    'canonical_scheduler_active': true,
    'current_operation_mode': 'live',
    'next_profile_run_at': '2026-12-14T04:30:00Z',
    'daily_order_count': 1,
    'daily_order_limit': 3,
    'daily_live_order_remaining': 2,
    'active_profile': {
      'id': 4,
      'name': 'KIS Core Profile',
      'provider': 'kis',
      'market': 'KR',
      'gpt_analysis_runtime': {'v1_model': 'fixture-model'},
    },
  };

  static const _decisions = {
    'trade_date_kst': '2026-12-14',
    'slots': [
      {
        'scheduler_slot': '12:00',
        'status': 'analysis_complete',
        'action': 'hold',
        'symbol': '005930',
        'symbol_name': 'Samsung Electronics',
        'reason': 'Entry score below the profile threshold.',
        'final_buy_score': 62.4,
        'created_at': '2026-12-14T03:01:00Z'
      },
      {
        'scheduler_slot': '11:20',
        'status': 'analysis_complete',
        'action': 'hold',
        'symbol': '000660',
        'symbol_name': 'SK hynix',
        'reason': 'No eligible candidate passed the entry gate.',
        'final_buy_score': 59.2,
        'created_at': '2026-12-14T02:21:00Z'
      },
      {
        'scheduler_slot': '10:45',
        'status': 'analysis_complete',
        'action': 'hold',
        'symbol': '035420',
        'symbol_name': 'NAVER',
        'reason': 'Candidate reviewed. Entry conditions were not met.',
        'final_buy_score': 58.5,
        'created_at': '2026-12-14T01:46:00Z'
      },
    ],
  };

  static final _failedDecisions = {
    ..._decisions,
    'slots': [
      {
        'scheduler_slot': '13:30',
        'status': 'failed',
        'action': 'hold',
        'reason': 'scheduler_task_timeout',
        'failure_stage': 'candidate_analysis',
        'created_at': '2026-12-14T04:31:00Z',
      },
      ..._decisions['slots'] as List,
    ],
  };
}
