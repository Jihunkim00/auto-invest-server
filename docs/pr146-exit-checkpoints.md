# PR146 계정별 청산 체크와 재생 계약

기준 커밋은 `7c7e27b5ea056489118e4514827a7efbbfbf050d`다. 구현 근거는 2026년 12월 9일 로컬 운영 감사의 슬롯·주문·라이프사이클·Shadow·ABC·가격 준비도 기록이다. 시각 표기는 KST다.

## 운영 증거와 요청 안전성

- 12월 9일 예약 슬롯 6개가 종료됐고 신규 주문은 0건이었다. admin 독립 감시의 `EGW00215` 45건은 모두 `resolved_hold`로 끝났다. test01의 11:30 슬롯은 같은 코드 두 건 뒤 11:35:05에 복구됐다. 세 번의 test01 포지션 평가 결과 저장 간격은 약 70분과 60분이었다.
- admin 45건과 test01 2건은 모두 HTTP 500이었다. 당시 로그가 기록한 동시 잔고 요청 수는 47건 모두 해당 프로세스의 확인 가능한 credential scope에서 1이었다. admin 실패는 09:01:16~15:22:29에 반복됐다. 코드가 이 응답을 제한 계열로 처리한다는 점과 admin의 20초 독립 발견 poll, test01의 슬롯당 잔고 조회·지연 재시도 경로를 확인했다. 제공된 기록으로는 provider quota, credential 간 provider 제한 공유, 다른 프로세스 요청, endpoint 제한, dashboard 원인 또는 monitor/retry의 인과적 중복을 확정할 수 없다.
- 이번 계측은 안전한 provider 코드, scope digest, endpoint, environment, 출처, slot, 논리 작업과 개별 요청 ID, 시작·종료, 대기·동시성·pagination·token retry를 기록한다. 원문 브로커 메시지는 HTTP 요청 로그에서 제외했다. scope를 확정하지 못한 동시성은 null이다. 계정 번호, 헤더, 토큰은 체크포인트에 들어가지 않는다.
- 표시용 동일 범위 in-flight 공유, admin 발견 스냅샷의 기존 5초 제한, revision invalidation, 재시도 claim과 대사 lease, fresh submit-time 검증은 각자의 기존 범위를 사용한다. 12월 9일 증거로 polling 간격이나 provider 한도를 변경할 근거는 확보되지 않았다. 실패 응답은 계정 범위 `unavailable`로 남는다. 별도 계정의 결과나 과거 빈 포트폴리오를 현재 실패의 대체값으로 사용하지 않는다.
- 에스원은 12월 7일 일곱 번의 regular HOLD 뒤 다음 30분 due보다 약 14분 40초 앞선 retry에서 매도됐다. 주문 #102의 111,600원과 #103의 109,200원에서 총 −2,400원이 확인된다. 양쪽 정확한 체결 시각은 없다. ABC 자동 라벨링이 비활성이라 12월 8일 성숙 30건의 완료 레이블은 0이었다. Shadow 6/15 채점, 적격 0, GPT V2 요청 0, strict 0은 이 변경의 청산 권한이나 정책 입력에 들어가지 않는다.

## 현재 정책과 활성화 전 설계

| 경로 | 관찰된 현재 동작 | 정규 due를 다시 잡는 시점 |
|---|---|---|
| admin 독립 감시 | 약 20초 감시 틱에서 보유 발견. 당일 진입 기준+30분으로 첫 정규 평가. 야간 보유는 기존 09:00 기준. | 기존 `position_exit_monitor` 완료 preflight 시각+30분 |
| admin 계정 슬롯 | positions-first 청산 후보 평가와 필요시 guarded SELL | 정규 due는 이전 regular preflight를 사용 |
| admin 청산 재시도 | claim된 작업에서 유효 프로필·권한·이전 주문 진행을 검증 후 guarded 평가 | 정규 cadence를 갱신하지 않음 |
| regular user | 계정·환경을 검증한 자체 프로필 슬롯의 positions-first. 기존 자동 SELL은 현 계정의 승인과 가드를 따름. | 해당 계정의 현재 스케줄 시간표 |

`position_exit_check_policy.regular_exit_check_due_at()`은 외부 호출이나 실행 객체 없이 시간 계산을 공유한다. 기존 admin 호출에서는 기존 세션 기준과 완료 로그를 사용한다. regular-user 정책은 이 함수를 격리 검증에서 적용할 수 있다. 계정별 독립 dispatch를 활성화하려면 별도 승인과 아래 검증이 필요하다.

1. canonical `AutomationSchedulerService`에 동일 트레이딩 권한 스냅샷을 적용하는 account planner를 둔다. 사용자별 credential·환경·프로필의 소유관계와 스케줄 활성 여부를 확인한다. kill switch, dry-run 또는 사용자 자동 SELL 권한 부재 시 브로커 제출 경로를 호출할 수 없어야 한다.
2. 먼저 fake와 관찰 전용 검증에서 기존 슬롯·재시도와의 중첩을 측정한다. 20초 poll을 사용자마다 복제하면 정규장 6.5시간에 계정당 최대 약 1,170회 발견 poll에 이를 수 있다. 30분 due만 계산하면 종일 보유 시 정규 평가 기회는 약 13회다. 실제 요청은 보유 발견, 기존 슬롯, 초기·재시도 조회, pagination에 따라 달라진다. 계정별 예산과 지연 수용 기준을 공급자 코드만으로 산정하지 않는다.
3. 재시작 시 계정 범위의 durable slot·retry claim과 기존 주문·대사 상태를 우선 확인한다. 이미 제출했거나 동기화 중인 주문은 기존 idempotency·소유권·보류 SELL 가드를 통과해야 한다. 체크포인트 테이블은 주문 실행 원장이 아니다.
4. 별도 승인 후 계정 allowlist의 관찰 단계, 격리된 실행 검증, 제한적 활성화 순으로 진행한다. 보호 주문의 지연, 중복, 공급자 오류 분포를 기준 상태와 대조한다. 롤백은 새 계정 planner와 승인 설정을 끄고 기존 슬롯·retry·대사 경로로 돌아가는 절차로 설계한다. 이미 제출한 주문·보유 포지션은 기존 대사에서 유지한다.

## 평단과 프로필 위험 정책

test01 감사를 통해 lifecycle의 저장 SL/TP 원본 값 `0.02`/`0.04`와 활성 프로필에 따른 실제 슬롯 평가 `−2%`/`+5%`가 차이 나는 것을 확인했다. admin lifecycle 경로는 기존 구현이 활성 exit 설정을 적용할 수 있으므로 각 평가 직전의 lifecycle 값과 그 평가의 적용값을 함께 본다. 평가하기 전에 이미 변경된 값의 최초 진입 시점 이력은 기존 행만으로 복원할 수 없다. 기록에는 단위가 모호한 lifecycle raw 값, percent point인 실제 적용값, profile hash와 관련 설정, threshold source가 구분된다.

고정 예산 경로는 설정 금액·누적 실현 손익 기반 예산·주문 가능 현금·적용 노출 상한 중 유효 상한으로 정수 수량을 계산한다. 퍼센트 sizing 경로에서 계좌 기준 자산과 설정 비율로 계산한 상한도 적용되는 경우 별도로 고려한다. 고정 예산에서 저장된 목표 퍼센트가 항상 별도 강제 상한이 되는 것은 아니다. 에스원은 기록된 초기 자산 199,080원 대비 체결 명목금액 111,600원으로 56.06%다. 고정 예산의 compounding basis는 당시 프로필의 `realized_pnl`이며 scope별 노출 한도·현금·잠정 예약·보유 한도와 함께 해석해야 한다. 체결 검증과 sizing 자체는 기존 코드 경로에서 수행된다.

## 저장 범위와 장애 처리

`PositionExitCheckEvent` 모델의 `position_exit_check_events` 테이블과 두 개의 account scope 인덱스를 기존 `Base.metadata.create_all` 경로가 추가한다. 기존 테이블의 변경이나 과거 행 생성은 필요하지 않다. 로컬 재생 스키마에는 계정·owner·profile hash·환경·trigger·정책·slot·trade run·retry·lifecycle·주문 참조 및 주요 시각 열이 있다. `evidence_json`은 보유량과 가격, 유효 및 기존 SL/TP, 신뢰도, 결정과 차단 이유, 처리 결과를 포함한다. 시세 또는 fill의 정확한 원천 시각은 기록에서 검증 가능한 근거가 있을 때만 채워진다. 거래소 체결 시각, 로컬 `orders.filled_at` 기록과 나중의 대사 상태는 분리된다.

이벤트 ID는 account, profile, trigger, due 또는 원 작업, 포지션, retry attempt를 기반으로 한다. 관측된 정규 due는 재호출의 같은 앵커를 쓰고, 슬롯과 retry는 독립된 평가 상태로 남는다. 동일 사유의 반복 무보유·미도래 poll은 근접한 범위에서 중복을 줄여 모든 poll의 가격 데이터셋을 저장하지 않는다. 평가 결과를 바탕으로 별도 SQLite 연결에서 배치 insert를 시도하고, UNIQUE 충돌은 첫 행을 보존한다. SQLite lock wait는 25ms이며 실패 건수/예외 형식 로그는 첫 실패 후 최대 분당 한 건이다. 대기 한도는 SQLite의 개별 lock wait로 전체 작업 지연 상한과 의미가 다르다. 이벤트는 독립 트랜잭션이고, 제출을 완료하는 기존 경로가 이 연구 쓰기에 의존하지 않는다. crash 또는 락으로 연구 기록이 빠진 구간은 완전한 관측으로 해석할 수 없다. 브로커 주문과 동기화의 원장 참조는 우선 보존된다.

격리 SQLite에서 같은 HOLD 기록 300건을 실행했을 때 전체 pytest 종료 후 중앙 9.8ms, P95 13.6ms, 최대 23.1ms였다. pytest와 동시에 실행한 측정은 중앙 41.7ms, P95 297.4ms, 최대 2.65초였다. 파일 증가량은 두 측정 모두 약 0.69MB, 이벤트당 약 2.31KB였다. 이 수치는 로컬 호스트의 경쟁 부하와 파일 시스템 지연을 포함한다. 사용자별 독립 감시 활성화 전 목표 배치 지연과 실제 보호 주문 지연을 독립적으로 확인해야 한다.

아래는 격리 fixture의 체크포인트 의미를 보여주는 예다. 식별자는 로컬 DB 키다.

```json
{
  "account_scope": "user:2",
  "profile_id": 8,
  "symbol": "323410",
  "lifecycle_id": 7,
  "entry_order_id": 100,
  "scheduler_slot": "11:30",
  "attempt": 3,
  "trigger": "user_scheduled_slot",
  "decision": "hold",
  "evidence": {
    "position": {"observed_price": 22650, "entry_fill": {"filled_at": null}},
    "thresholds": {"stop_loss_pct": -2, "take_profit_pct": 5,
                   "lifecycle_before_evaluation": {"stop_loss_raw": 0.02, "take_profit_raw": 0.04}},
    "decision_advances_regular_due": false
  }
}
```

## 읽기 전용 export와 재생

기존 ABC JSON/CSV exporter의 인수와 계약은 유지된다. 별도 JSON의 스키마 ID는 `position-exit-checkpoints-v1`이다. KST 날짜 구간과 명시적인 계정 범위를 사용한다.

```powershell
python -m app.scripts.export_position_exit_checkpoints --database auto_invest.db --account-scope user:2 --from-date 2026-12-09 --to-date 2026-12-09 --output .tmp/user-2-exit-checkpoints.json
python -m app.scripts.export_position_exit_checkpoints --database auto_invest.db --account-scope admin --from-date 2026-12-07 --to-date 2026-12-07 --include-legacy-admin-preflights --output .tmp/admin-legacy-checkpoints.json
```

`events`는 native 행과 명시적으로 요청한 레거시 admin preflight만 담는다. 레거시 행은 `legacy_admin_monitor_partial` 출처가 붙고 완전한 과거 체크 타임라인을 의미하지 않는다. 해당 로그에 남은 scheduler tick은 별도 필드이며 실제 평가 시작·완료나 fill로 대체하지 않는다. 테이블이 아직 없는 DB는 `table_unavailable`로 내보낸다. `order_state_at_export`는 이벤트 기록 시점 payload와 별도이며 이후 같은 범위의 주문 대사를 볼 수 있다. `unresolved_intervals`는 불명확한 스냅샷과 확인되지 않은 제출 결과를 표시한다. 가격이 연속 구간을 모두 덮는다는 가정은 없다. 모델·점수 버전에 따른 열이나 필터가 없고 향후 variant는 scope/profile/run/observation 키로 연결할 수 있다.

실제 관측 재생은 기록된 체크·추가 retry·시장·권한 제약과 관측 가격만 사용한다. 표준 가상 30분 재생에는 검증된 별도 가격 경로와 정책 ID가 필요하다. 봉 고가·저가 접촉을 체크 시세나 손절 지정가 체결로 대체하지 않는다. 출구 민감도는 같은 진입 결정을 유지하고, 전체 전략 반사실은 당시 사용 가능했던 입력으로 stop-aware quant/GPT 결정을 다시 만들어야 한다. 완전한 포트폴리오 시뮬레이션과 레이블링 활성화는 별도 작업이다.

## 격리 회귀 결과

기본 전체 backend pytest의 3,202개 수집 항목을 누락 없이 격리된 그룹으로 실행해 3,199개 통과, 선택적 백업 replay 3개 건너뜀을 확인했다. 필수 스케줄러·전체 라이프사이클 replay, 신규 8건 및 추가 잔고·retry 회귀를 합쳐 116개가 통과했고, 라이프사이클 서비스 모듈 35개도 통과했다. `python -m compileall app`은 격리된 bytecode 경로에서, `git diff --check`는 작업 트리에서 통과했다.

기본 실행에서 건너뛴 주문 #19 백업 replay와 admin 레거시 복구 replay는 기존 보관본을 지정해 각각 추가 통과했다. 11월 10일 홈 화면의 선택적 운영 복제 replay는 보관본에 현재 코드가 기대하는 기존 대사 테이블이 없었다. 현재 스키마의 읽기 전용 원본을 메모리로 복제한 경우에도 세 번째 슬롯의 기대 `run_id=347`과 조회 결과가 어긋났으며, 검증된 PR145 HEAD에서 동일한 결과를 재현했다.
