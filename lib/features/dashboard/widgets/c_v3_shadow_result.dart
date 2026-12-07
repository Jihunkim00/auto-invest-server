import 'package:flutter/material.dart';

class CV3ShadowResult extends StatelessWidget {
  const CV3ShadowResult({super.key, required this.row});

  final Map<dynamic, dynamic> row;

  static const componentLabels = {
    'daily_oversold': '일봉 과매도',
    'momentum_recovery': '모멘텀 회복',
    'price_stabilization': '가격 안정',
    'intraday_structure': '장중 반전',
    'buying_pressure': '매수 압력',
    'session_vwap': '장중 VWAP',
    'stop_loss_fit': '손절 적합성',
    'sector_strength': '업종 상대강도',
  };

  static const stages = {
    'downtrend_continuation': '하락 지속',
    'oversold_only': '과매도',
    'stabilizing': '가격 안정 중',
    'reversal_forming': '반전 형성',
    'reversal_confirmed': '반전 확인',
    'overextended': '상승 과열',
    'failed_reversal': '반전 실패',
    'insufficient_data': '데이터 부족',
  };

  static const reasons = {
    'fresh_lower_lows': '저점 갱신',
    'accelerating_downside': '하락 가속',
    'downtrend_risk_at_or_above_65': '하락 위험 65 이상',
    'failed_reversal': '돌파 유지 실패',
    'failed_vwap_reclaim': 'VWAP 회복 실패',
    'chase_risk_at_or_above_65': '추격 위험 65 이상',
    'excessive_support_distance': '지지선과 거리 과다',
    'excessive_atr_extension': 'ATR 대비 상승 과다',
    'stop_inside_price_noise': '손절폭이 평소 변동폭보다 좁음',
    'stop_above_structural_invalidation': '손절가가 구조적 무효화 가격보다 높음',
    'limited_reward_to_risk': '손익비 부족',
    'reversal_stage_ineligible': '반전 단계 미충족',
    'c_v3_score_below_65': 'C V3 점수 65 미만',
    'insufficient_historical_macd_warmup': '30분봉 이력 부족',
    'insufficient_completed_daily_history': '완료 일봉 부족',
    'missing_conflicting_or_stale_session_minutes': '당일 분봉 누락·충돌·지연',
    'insufficient_current_session_structure': '장중 반전 확인 자료 부족',
    'historical_price_basis_mismatch': '과거 가격 기준 불일치',
    'unverified_closing_auction_gap': '종가 단일가 체결가 확인 필요',
    'effective_sl_tp_unavailable': '유효 손절·익절 설정 없음',
    'stale_or_future_quote': '시세 시각 검증 실패',
    'unverified_quote_timestamp': '거래소 시세 시각 미확인',
    'historical_cache_unavailable': '과거 분봉 캐시 확인 불가',
    'entry_reference_unavailable': '진입 기준가 없음',
    'inconsistent_entry_reference': '기준가와 분봉 가격 불일치',
    'outside_regular_session': '정규장 외',
    'session_vwap_unavailable': '장중 VWAP 산출 불가',
    'atr_unavailable': 'ATR 산출 불가',
    'analysis_pending': '분석 대기',
    'gpt_v2_below_60': 'GPT V2 점수 60 미만',
    'shadow_final_below_65': '섀도 최종 점수 65 미만',
    'session_truncated': '장 마감으로 분석 구간 단축',
    'shadow_deadline_exceeded': '분석 시간 초과',
    'shadow_persistence_deadline_exceeded': '결과 저장 시간 초과',
    'skipped_capacity': '분석 대기열이 가득 참',
    'shadow_worker_interrupted': '분석 작업 중단',
  };

  static const statuses = {
    'pending': 'GPT 분석 대기',
    'completed': '분석 완료',
    'partial': '부분 완료',
    'unavailable': '분석 불가',
    'skipped_c_gate': 'C V3 분석 완료 — 전략 기준 미달',
    'skipped_capacity': '분석 용량 초과',
    'timeout': '제한 시간 초과',
    'failed': '실패',
  };

  static String? slotStatus(Object? code) => switch (code) {
        'position_management_only' => '보유 종목 관리 중 — 신규 진입 분석 미실행',
        'skipped_capacity' => statuses['skipped_capacity'],
        'failed' => '섀도 분석을 시작하지 못했습니다.',
        _ => null,
      };

  String _number(Object? value) =>
      value is num ? value.toStringAsFixed(2) : '—';

  static const historyStatuses = {
    'verified': '검증 완료',
    'incomplete_pagination': '추가 페이지 대기',
    'gap_repair_available': '누락 구간 확인 대기',
    'missing_continuous_intervals': '연속매매 분봉 누락',
    'invalid_session_rows': '분봉 오류',
    'pagination_stalled': '페이지 진행 중단',
    'provider_unavailable': '시세 조회 실패',
  };

  String _minute(Object? value) {
    if (value is! String || value.length < 16) return '–';
    return value.substring(11, 16);
  }

  Iterable<Widget> _historyDetails() sync* {
    final readiness = row['historical_readiness'];
    final target = row['historical_30m_target'];
    final count = row['historical_30m_count'];
    final sessions = row['historical_session_count'];
    if (sessions is num && target is num && count is num) {
      yield Text('연속 검증 거래일 $sessions일 · 목표 $count / $target개');
    }
    if (readiness is! Map) return;
    final budget = readiness['daily_request_budget'];
    if (budget is Map && budget['limit'] is num) {
      yield Text('일일 조회 ${budget['used'] ?? '–'} / ${budget['limit']}회');
    }
    final failure = readiness['last_prefetch_failure'];
    if (failure is Map) {
      final code = failure['reason'];
      yield Text('최근 과거 분봉 오류 ${failure['date']} · '
          '${historyStatuses[code] ?? code}');
    }
    final historySessions = readiness['sessions'];
    if (historySessions is! List || historySessions.isEmpty) return;
    yield ExpansionTile(
      tilePadding: EdgeInsets.zero,
      title: Text('과거 분봉 검증 내역 (${readiness['verified_sessions']}일 완료)'),
      expandedCrossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final session in historySessions.whereType<Map>())
          _historySession(session),
      ],
    );
  }

  Widget _historySession(Map session) {
    final missing = session['missing_intervals'];
    final cursor = session['next_cursor'];
    return Padding(
      padding: const EdgeInsets.only(bottom: 4),
      child: Text([
        "${session['date']} · ${historyStatuses[session['status']] ?? session['status']}",
        "연속매매 ${session['received_minutes']} / ${session['expected_minutes']}개 · "
            "종가 단일가 ${session['auction_excluded_minutes']}분 제외 "
            "(수신 ${session['auction_rows']}개)",
        "페이지 ${session['pages']} · 30분봉 ${session['completed_30m']}개"
            "${cursor is String && session['status'] == 'incomplete_pagination' ? ' · 커서 ${_minute(cursor)}' : ''}",
        if (missing is List && missing.isNotEmpty)
          '누락 ${missing.whereType<List>().where((range) => range.length == 2).map((range) {
            final from = _minute(range[0]);
            final to = _minute(range[1]);
            return from == to ? from : '$from–$to';
          }).join(', ')}',
      ].join('\n')),
    );
  }

  @override
  Widget build(BuildContext context) {
    String score(String key) => _number(row[key]);
    String pct(String key) {
      final value = row[key];
      return value is num ? '${_number(value * 100)}%' : '—';
    }

    final block = row['c_v3_block_reasons'];
    final issues = row['all_detected_data_issues'];
    final primary = row['primary_failure_reason'] ?? row['failure_reason'];
    final codes = <String>{
      if (primary is String) primary,
      if (block is List) ...block.whereType<String>(),
      if (issues is List) ...issues.whereType<String>(),
    };
    final historical = row['historical_30m_count'];
    final required = row['historical_30m_required'];
    final missing = row['current_session_missing_minutes'];
    final historyLabel = historical is num && required is num
        ? '${historical < required ? '과거 분봉 준비 중' : '과거 분봉'} $historical / $required개'
        : null;
    final status = row['gpt_v2_status'] == 'unavailable'
        ? switch (primary) {
            'insufficient_historical_macd_warmup' =>
              historyLabel ?? '과거 분봉 준비 중',
            'missing_conflicting_or_stale_session_minutes' =>
              missing is num && missing > 0
                  ? '당일 분봉 누락 $missing개'
                  : reasons[primary],
            _ => reasons[primary],
          }
        : statuses[row['gpt_v2_status']];
    final components = row['c_v3_components'];
    final quality = switch (row['data_quality_c_v3']) {
      'complete' => '충분',
      'partial' => '일부 자료 누락',
      _ => '부족',
    };
    final stage = stages[row['reversal_stage_c_v3']] ?? '—';
    final passed = row['c_v3_gate_passed'] == true;
    return ExpansionTile(
      tilePadding: EdgeInsets.zero,
      childrenPadding: const EdgeInsets.only(bottom: 8),
      title: Text('${row['symbol'] ?? '—'} · C V3 섀도 전용'),
      subtitle: Text(
          'C V1 실거래 점수 ${score('legacy_c_score')} · C V3 ${score('reversal_score_c_v3')}\n'
          '$stage · ${status ?? statuses[row['gpt_v2_status']] ?? '—'}'),
      expandedCrossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('하락 위험 ${score('downtrend_continuation_risk_c_v3')} · '
            '추격 위험 ${score('chase_risk_c_v3')} · 손절 적합성 ${score('stop_loss_fit_score_c_v3')}'),
        Text('데이터 $quality · C V3 기준 ${passed ? '통과' : '미통과'}'),
        if (historyLabel != null) Text(historyLabel),
        ..._historyDetails(),
        if (row['current_session_expected_minutes'] is num &&
            row['current_session_received_minutes'] is num)
          Text('당일 분봉 ${row['current_session_received_minutes']} / '
              '${row['current_session_expected_minutes']}개'),
        if (missing is num && missing > 0) Text('당일 분봉 누락 $missing개'),
        Text(
            "유효 손절 ${pct('effective_stop_loss_pct')} · 익절 ${pct('effective_take_profit_pct')}"),
        if (codes.isNotEmpty)
          Text(codes
              .map((code) => reasons[code] ?? '기타 분석 제한 ($code)')
              .join(' · ')),
        const SizedBox(height: 4),
        Text(
            'GPT V2 ${score('gpt_buy_score_v2')} · 섀도 최종 ${score('shadow_final_score')} · '
            '${score('duration_ms')} ms'),
        if (components is Map) ...[
          const SizedBox(height: 4),
          Wrap(
            spacing: 14,
            runSpacing: 4,
            children: [
              for (final component in componentLabels.entries)
                Text(
                    '${component.value} ${_number(components[component.key])}'),
            ],
          ),
        ],
      ],
    );
  }
}
