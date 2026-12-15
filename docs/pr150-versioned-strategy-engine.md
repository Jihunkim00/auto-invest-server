# PR150 버전 관리 전략 엔진

PR150은 KIS 국내주식 연구용 전략을 저장하고, 이미 보관된 시장 데이터에서 미리보기를 실행하는 백엔드다. 사용자 전략과 내장 프리셋의 복제본에는 실행 권한이 없다.

## 기존 경로

| 단계 | 기준 구현과 재사용 범위 |
| --- | --- |
| 프로필 선택과 소유권 | [AutomationProfileService](../app/services/automation_profile_service.py)가 `StrategyProfile`의 소유자, 운영 기간, 활성 상태와 계정별 스케줄을 해석한다. [기존 사용자 API](../app/routes/user_automation_profiles.py)와 [관리자 API](../app/routes/automation_profiles.py)의 권한 경계가 적용된다. |
| 설정과 투자금 | [automation_profile_safety](../app/services/automation_profile_safety.py)의 KIS 최소 점수, cutoff, 현금 전용, 포지션 상한 및 필수 TP/SL과 [StrategyProfileSizingService](../app/services/strategy_profile_sizing_service.py)가 운영을 통제한다. [StrategyProfileService](../app/services/strategy_profile_service.py)의 safe/balanced/aggressive는 기존 운영·위험 프리셋이다. |
| 유니버스 | [AutomationProfileWatchlistService](../app/services/automation_profile_watchlist_service.py)가 공통 KRX 스냅샷을 시장·종목·가격·매수 예산으로 걸러 소유자 및 프로필별 순위를 저장한다. [profile_universe_service](../app/services/profile_universe_service.py)가 기존 분석 경로의 가격 경계를 제공한다. 새 미리보기는 저장된 프로필 후보에서 시작한다. |
| 운영 분석 | [KisWatchlistPreviewService](../app/services/kis_watchlist_preview_service.py)는 Pattern A를 내림차순 매수 점수와 오름차순 매도 점수 등 기존 키로 정렬하고 Top 5에 [C V1](../app/services/reversal_quant_service.py) 및 GPT V1을 적용한다. C 65, GPT 60, 최종 65 이상을 각각 확인한다. C와 GPT 가중치는 75와 25다. 프로필과 거래일에 따른 추가 진입 제약은 스케줄러가 평가한다. |
| 기존 연구 | [C V3](../app/services/reversal_quant_v3_service.py), [GPT V2](../app/services/kis_gpt_shadow_service.py), [과거 봉 캐시](../app/services/kis_reversal_history_cache.py), [KIS 연구 읽기 경로](../app/services/kis_gpt_shadow_market_data.py)가 각각 기존 구조·리스크 수식, Sol 분석, PR147 데이터 검증, PR148 요청 우선순위를 담당한다. PR150 미리보기는 검증된 공개 봉의 캐시 읽기만 재사용한다. |
| 후보 선택과 주문 | [사용자 스케줄러](../app/services/user_auto_trading_scheduler_service.py), [운영 스케줄러](../app/services/automation_scheduler_service.py), [실행 코어](../app/services/kis_automation_execution_core.py), [포지션 수명주기](../app/services/kis_position_lifecycle_service.py)가 후보 확정, 잔고와 주문가능 조회, 예약·중복 검증, 제출 및 보호 매도를 담당한다. 연구 핀을 읽는 스케줄러 경로는 없다. |
| 기존 관측과 내보내기 | [ABC 내보내기](../app/scripts/export_quant_abc_logs.py)는 기존 `QuantABObservation`, GPT shadow 및 결과를 연결한다. PR150 관측은 독립된 버전 중립 형식을 사용한다. PR146 관측과 체크포인트, PR147 연구 제외 기준, PR148 요청 조정 및 PR149 권한과 기존 화면의 기준 구현은 각 문서에서 확인할 수 있다. [PR146](pr146-exit-observation.md) · [PR148](pr148-kis-request-reliability.md) · [PR149](pr149-ui-consolidation.md) · [관리자 설정 감사](pr149-admin-settings-audit.md) · [GPT V2](pr144-gpt-shadow.md) |

## 저장과 버전 수명주기

- `analysis_strategies`는 전략 ID, 소유자, 현재 버전, 생성·보관 시각을 보관한다. `analysis_strategy_versions`는 전략별 버전, schema 버전, 정규 JSON, 블록·모델·프롬프트 버전과 생성 시각을 보관한다. 정렬된 키와 UTF-8을 사용하고 비유한 수치를 거부한다. `configuration_hash`는 정규 설정과 버전 메타데이터를 함께 SHA-256으로 해시한다.
- 첫 저장은 버전 1이다. 저장 요청은 `expected_version`을 보내며, 이전 버전을 복구하면 해당 정의와 메타데이터를 새 버전으로 복사한다. 현재 버전 비교와 새 레코드 삽입은 하나의 트랜잭션이다. 동시 편집에서 한 요청만 저장되고 나머지는 409로 응답한다. 보관 후에도 버전, 기존 핀 및 미리보기 기록은 조회할 수 있다.
- `profile_research_strategies`는 소유 프로필과 특정 버전의 연구용 핀이다. `expected_revision: 0`은 첫 연결이고 이후 수정은 현재 revision을 보낸다. 새 버전을 저장해도 핀은 계속 같은 버전을 가리킨다. 일반 프로필 저장과 활성화는 기존 운영 설정을 사용한다. `settings_json`은 기존 운영 필드를 계속 관리하며 전용 테이블이 분석 참조를 담당한다. 프로필 create/update/watchlist 경로는 새 전략 관련 예약 필드를 거부한다.
- `analysis_strategy_previews`는 소유 프로필, 전략 버전, 동결 입력 JSON과 해시, 불변 결과를 보관한다. 애플리케이션 수준의 소유권 확인에 더해 SQLite FK, UNIQUE 및 트리거가 신규 참조 범위와 버전·미리보기의 변경 금지를 적용한다. 기존 SQLite 연결은 새로운 테이블의 검사만 추가 적용한다.
- 기존 `init_db()`의 `create_all()`에서 테이블과 트리거를 추가한다. 두 번 초기화해도 기존 프로필이 자동 변환되거나 새 전략이 연결되지 않는다. 이전 애플리케이션 버전으로 롤백해도 운영 테이블과 `settings_json`을 사용할 수 있으며 새 테이블은 연구 이력을 보존한다. 운영 DB 대상 개발 검증은 하지 않았다.

## 블록과 계산

블록 버전은 모두 1이다. 각 블록은 Pattern A 필터·정렬, Pattern C 점수에 사용할 수 있다. 시간대는 `30m`, `60m`이며 기본값은 `30m`다. 현재 기간은 검증된 기존 수식의 값으로 제한된다. [등록부](../app/strategies/registry.py) · [기존 지표 수식](../app/services/technical_indicator_service.py)

| 블록 ID | period | 최소 완료 봉 | 값과 단위 |
| --- | ---: | ---: | --- |
| `close` | 생략 | 1 | 마지막 완료 봉 종가, KRW |
| `volume_ratio` | 20 | 20 | 마지막 거래량 ÷ 해당 봉을 포함한 최근 20개 평균, 배율. 평균이 0이면 unavailable |
| `momentum` | 5 | 6 | 마지막 종가 ÷ 5봉 전 종가 − 1, 소수 수익률 |
| `rsi` | 14 | 15 | 최근 14개 가격 변화의 단순 평균 상승·하락 RSI, 0–100점. 정규화 점수는 `100 − RSI`로 낮은 RSI에 높은 점수를 준다. |

- Pattern A는 최대 3개 그룹과 그룹당 최대 4개 비교를 지원한다. 각 그룹과 그룹 간에 `all` 또는 `any`를 선택한다. 비교 연산자는 `gte`, `lte`, `gt`, `lt`다. 필요한 입력이 없는 비교가 있으면 결과가 unavailable이다. 필터 결과, 순위 값, Top N 포함 여부를 각각 기록한다. 값이 같은 종목은 심볼 오름차순이며 Top N 범위는 1–5다.
- Pattern C의 임계값 블록은 비교가 참이면 100, 거짓이면 0이다. `normalized_score`는 현재 `rsi`에만 적용한다. 최대 8개 블록의 유한·음이 아닌 가중치 합은 정확히 100이어야 한다. 기여도를 소수점 8자리, 합산 점수를 소수점 2자리로 기록한다. 가중치가 0인 블록도 설정에서 요구한 입력이 부족하면 점수를 보류한다.
- GPT를 끄면 Quant 100, GPT 0을 명시한다. 켤 때 양수인 두 가중치의 합은 100이다. 최종 점수를 소수점 2자리로 계산한 뒤 전략 기준과 서버 하한을 각각 평가한다. 전략 기준은 65–100으로 제한된다. 소유 계정, 허용 종목, 시장 세션과 프로필 cutoff도 평가한다. 잔고 최신성, 포지션 한도, 거래 횟수, 중복·예약, 손절·익절, 주문 권한은 운영 권한 검증에서만 판단할 수 있으며 미리보기에는 그 상태를 `not_evaluated`로 기록한다.

## GPT와 내장 프리셋

`luna`와 `sol`은 기존 서버 V1/V2 모델·reasoning 설정에서 해석하며 저장된 버전에 고정한다. 연구용 `research_score_v1` 설정은 구조화된 `score` 0–100과 400자 이내의 `reason`을 요구한다. 600자까지의 분석 선호는 시스템 지시 및 검증된 양적 증거와 별도 필드로 전달한다. 프롬프트 버전과 해시는 버전 메타데이터에 보관한다. 불완전 응답, 모델 불일치, 결과 형식 오류, timeout은 점수를 생성하지 않는다. PR150 HTTP 경로에서는 공급자 요청을 비활성화했다. 격리 테스트에서만 주입된 응답으로 성공을 검증했다.

내장 프리셋 `production-a-c-v1-gpt-v1`과 `research-a-c-v3-gpt-v2`는 읽기 전용이다. 각 C 구현은 해당 기존 클래스를 가리키고 GPT 모델, reasoning, 수식 및 프롬프트 버전은 기존 코드에서 읽는다. 고정된 봉 테스트에서 C V1은 68.13, C V3는 82.92를 기록했다. 기존 운영 경로는 정상적인 후보 정렬, 강제 게이트 및 주문 조건을 계속 적용한다. 기존 C/GPT를 정확히 재실행할 주문 시점의 intraday·quote·시장 맥락 전체가 프로필 스냅샷에 남아 있지 않다. 해당 프리셋을 미리보기하면 `legacy_pipeline_inputs_unavailable`을 기록한다. 복제본은 정의를 보존하며 이후 새 사용자 설정을 버전으로 저장할 수 있다.

## API

모든 경로는 기존 세션 쿠키로 인증한다. 카탈로그와 프리셋은 관리자도 조회할 수 있다. 개인 전략, 핀, 미리보기는 기존 일반 사용자 소유 범위를 사용한다. 타인 또는 시스템 리소스의 ID는 404로 응답한다. 스키마 오류는 422와 정확한 `detail[].loc`를 반환하고, 저장 경쟁과 보관된 전략의 수정은 409를 반환한다.

| 메서드 및 경로 | 계약 |
| --- | --- |
| `GET /strategies/blocks` | 블록, 제약, 파라미터·GPT 응답 스키마, 서버 모델 키 |
| `GET /strategies/presets` | 읽기 전용 기존 정의 |
| `POST /strategies/validate` | 사용자 구성을 정규화하고 서버가 적용할 버전 메타데이터 반환 |
| `GET /strategies`, `POST /strategies` | 소유 전략 목록 또는 구성으로 v1 생성. 목록은 `limit`, `offset` 지원 |
| `GET /strategies/{id}` | 현재 정의 및 `archived_at` |
| `POST /strategies/presets/{preset_id}/clone` | `{"name":"내 연구용 복제본"}`으로 소유 연구 버전 생성 |
| `GET /strategies/{id}/versions`, `GET /strategies/{id}/versions/{version}` | 이력 또는 고정 버전. 목록은 `limit`, `before_version` 지원 |
| `POST /strategies/{id}/versions` | `{"expected_version":1,"configuration":{…}}`으로 다음 버전 생성 |
| `POST /strategies/{id}/restore` | `{"expected_version":3,"source_version":1}`로 과거 설정을 v4에 복사 |
| `POST /strategies/{id}/archive` | `{"expected_version":4}`로 이력을 보존하며 보관 |
| `GET /strategies/profiles/{profile_id}/research-pin`, `PUT /strategies/profiles/{profile_id}/research-pin` | `strategy_id`, `strategy_version`, `expected_revision`으로 연구 핀 조회·교체 |
| `POST /strategies/{id}/preview`, `GET /strategies/{id}/previews/{preview_id}` | 특정 버전과 승인된 동결 입력으로 평가하고 결과 저장·조회 |

### 검증된 설정 예시

1. 운영 프리셋의 `GET /strategies/presets` 응답에서 주요 필드만 발췌했다. 공급자 모델 ID는 실행 환경 값이며 점수와 권한은 기존 기준을 사용한다.

```json
{
  "preset_id": "production-a-c-v1-gpt-v1",
  "read_only": true,
  "execution_authority": "existing_production_gates",
  "pattern_a": {"formula_version": "legacy-pattern-a-v1", "top_n": 5},
  "pattern_c": {"formula_version": "c-15m30m-v1", "minimum": 65},
  "gpt_analysis": {"model_key": "luna", "minimum": 60},
  "final_score": {"quant_weight": 75, "gpt_weight": 25, "minimum": 65}
}
```

2. 아래는 격리 테스트에서 실행한 Quant 전용 연구 설정이다.

```json
{
  "schema_version": 1,
  "name": "Frozen reversal",
  "pattern_a": {
    "groups": [
      {"logic": "any", "filters": [
        {"indicator": "volume_ratio", "operator": "gte", "value": 1.5},
        {"indicator": "momentum", "operator": "lt", "value": 0}
      ]},
      {"filters": [{"indicator": "close", "operator": "gt", "value": 5000}]}
    ],
    "ranking": {"indicator": "volume_ratio", "direction": "desc"},
    "top_n": 2
  },
  "pattern_c": {"scoring_blocks": [
    {"indicator": "rsi", "scoring_rule": "threshold", "operator": "lte", "threshold": 35, "weight": 60},
    {"indicator": "rsi", "scoring_rule": "normalized_score", "weight": 40}
  ]},
  "gpt_analysis": {"enabled": false},
  "final_score": {"quant_weight": 100, "gpt_weight": 0, "minimum": 65}
}
```

3. 위 설정에서 `gpt_analysis`와 `final_score`를 아래 두 필드로 교체하면 Quant+GPT 연구 설정이 된다. 주입된 GPT 점수 80과 Quant 점수 100의 혼합 결과는 95다.

```json
{
  "gpt_analysis": {
    "enabled": true,
    "model_key": "sol",
    "analysis_config": "research_score_v1",
    "custom_prompt": "Assess reversal quality."
  },
  "final_score": {"quant_weight": 75, "gpt_weight": 25, "minimum": 65}
}
```

### 동결 미리보기

`POST /strategies/{id}/preview`에 `{"strategy_version":1,"profile_id":42,"snapshot_id":310}`을 보내면 소유 프로필의 완료 스냅샷을 사용한다. `snapshot_id`를 생략하면 프로필에서 생성 시각이 가장 최근인 스냅샷을 선택한다. 다른 버전을 같은 데이터로 비교할 때는 `{"strategy_version":2,"profile_id":42,"reuse_preview_id":"<첫 preview_id>"}` 형태로 보낸다. 입력 해시와 의사결정 시각이 같아야 같은 입력으로 해석할 수 있다. 계정 연결 갱신, 프로필 범위 불일치 또는 입력 해시 불일치가 관측되면 재사용을 거부한다.

미리보기는 기존 순위 앞 50종목까지, 각 시간대 최대 20개의 검증된 직전 세션 비조정 완료 봉을 사용한다. 캡처 시각은 소유 스냅샷의 생성 시각이다. 봉의 종료 및 입수 시각을 제한하며 캐시 검증이 해당 시각까지 완료되어 있어야 한다. 참조 가격은 마지막 30분 완료 봉의 종가다. `verified_by`는 진짜 입수 시각 대신 원천에서 검증된 상한 시각을 제공한다. 네트워크 호출과 새 과거 데이터 수집은 발생하지 않는다. 과거 캐시가 부족하면 다시 수집하는 대신 각 블록에 필요 봉 수, 가용 봉 수, 누락 상태를 남긴다.

고정 테스트에서 `000660`과 `005930`의 거래량 비율은 1로 같았고, 두 종목 모두 음의 모멘텀으로 OR 그룹을 통과했다. `000660`이 심볼 비교로 1위였고, 참조 가격 10,010원, RSI 블록 기여 60+40점과 최종 100점을 기록했다. 동일 해시의 입력에서 OR를 AND로 바꾼 다음 버전은 후보를 선정하지 않았다. 미리보기 응답은 `preview_id`, `input_snapshot_hash`, `decision_at`, `selected_symbol`, 샘플 수, 블록과 게이트 진단을 담는다. 관측의 `result_type`은 `hypothetical`, `execution_authority`는 `none`이다.

## 후속 연동

PR151은 `observation_schema_version`을 기준으로 버전 중립 관측을 읽고, 관측 키에 결과를 연결할 수 있다. 전략 버전, 소유 프로필 및 계정, 환경, 심볼, 슬롯, 입력 해시, 의사결정 시각, 가격 출처, 블록 수식, 모델·프롬프트 정보, 유효 정책 참조를 보존한다. 입력 해시와 시각이 일치하는 표본부터 비교한다. 현행 미리보기의 정책 참조는 입력 동결 시점에 읽은 규칙의 해시이며 당시 운영 주문 정책 전체를 복원한 증거는 아니다.

PR152는 카탈로그의 블록 ID, 파라미터 타입·기본값, stage, 허용 timeframe와 validation 위치를 편집기 구성에 사용할 수 있다. 저장 시 현재 버전과 연구 핀 revision을 보내고 충돌 시 최신 정의를 조회한다. 타임프레임 추가, 히스토리 수집, 운영 계정 활성화, 유료 GPT, 결과 라벨링, 리플레이, Flutter 화면 및 배포는 이 PR의 범위 밖이다.
