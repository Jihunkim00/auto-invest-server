# PR146 Phase 2 청산 관찰과 재생 데이터

Phase 1 기준 커밋은 `6b538ff930cbd8a46d1bd70773730b7053f6d325`다. 이전 검증 요약은 3,199건 통과와 선택 테스트 3건 건너뜀을 기록했다. 12월 9일 KIS 로그의 `EGW00215` 잔고 실패 47건은 admin 보유 감시 45건과 test01 슬롯 2건이었다. 모두 HTTP 500이었고 로그에 잡힌 동일 계정 범위의 동시 잔고 요청 수는 각각 1이었다. 엔드포인트 간 한도 공유, 다른 프로세스의 요청량, 제공자 쿼터 및 실패의 단일 원인은 확인할 수 없다.

## 관찰 흐름

- 기존 canonical scheduler 유지보수 루프가 승인 목록에 대한 single-flight 관찰 작업을 실행한다. 관찰기는 계정 설정, 활성 소유 프로필, KIS/KR 진입 주문과 lifecycle 소유자를 확인한다. 실제 진입 체결 증거가 있으면 그 시각을 사용하고, 기존 주문·lifecycle 시각을 사용하는 경우 출처를 표시한다. 진입 시각과 제출 시각 사이의 관계를 입증할 수 없으면 `entry_anchor_unavailable`로 기록한다.
- 첫 due는 당일 진입 기준 +30분이다. 완료된 관찰 이후에는 완료 시각 +30분이다. 밤을 넘기면 다음 거래일의 개장으로 이동한다. 달력의 휴장일, 조기 종료와 날짜별 KRX 개장·종료 예외를 적용한다. 기존 운영 슬롯과 실제 재시도 결과는 분석용 due를 이동시키지 않는다.
- 동일 owner와 자격 증명 버전의 기존 운영 스케줄 잔고 조회만 재사용한다. 정상 결과의 잔고 수신 시각은 due 이후여야 하고 최대 60초까지 허용한다. 잔고 응답의 종목 현재가에 거래소 이벤트 시각이 없으므로 `event_at`은 null이며, 60초 기준은 **수신 경과 시간**이다. 스냅샷 누락, 가격 누락 또는 일치하지 않는 보유 기록은 `unavailable`로 남는다. 계정 소유 보유 anchor가 없는 경우 독립적으로 보유를 발견하지 않는다.
- 공통 regular-user 평가 함수로 활성 프로필 SL/TP를 평가한다. 체크포인트에 원본 lifecycle 값, 프로필 값, 적용 백분율과 가격, 출처를 보존한다. 확인되지 않은 가격·보유 상태와 보류 중인 SELL은 cadence를 전진시키지 않는다. 완료 이벤트는 계정·프로필·보유·정책·due의 키로 중복 제거한다. 자료 공백과 완료 이벤트가 동일 due에 공존할 수 있다.
- 검사와 기록만 수행하며 broker client나 주문 실행 서비스를 만들지 않는다. 독립 요청 예산은 0이다. 예약과 주문 원장, 운영 lifecycle, 거래 한도와 운영 스케줄 상태는 생산 경로가 계속 관리한다.

## 쓰기와 지연

Phase 1은 admin 감시, 슬롯, retry와 사용자 슬롯이 결정 및 각 경로의 제출·조정 작업을 마친 뒤 호출 스레드에서 별도 SQLite 연결로 저장했다. 앞선 300건 실험에서 쓰기 P95는 유휴 상태 13.6ms, 병렬 pytest 상태 297.4ms였고 평균 파일 증가량은 약 2.31KB/건이었다.

Phase 2는 민감정보를 제외한 결정 자료를 버퍼에 넘긴다. 하나의 저장 작업자가 별도 연결에서 쓰며, 생산 이벤트가 대기 중인 관찰 이벤트보다 먼저 시작된다. 큐 최대치는 128개이며 관찰 배치는 32건씩 대기열 16개 미만일 때만 수락한다. SQLite busy timeout은 연결당 25ms이며 busy/locked에 한해 작업자에서 25ms, 75ms 간격으로 최대 두 번 다시 시도한다. 실패한 작업은 운영 진단의 실패·재시도 카운터에 남는다. 포화 시 드롭 카운터가 증가하고 관찰은 다음 관찰 작업에서 유효한 자료를 다시 확인한다. 정상 종료는 최대 250ms를 기다린 후 미완료 배치 수를 기록한다. 강제 종료 시 미확정 큐가 유실될 수 있으며 이미 저장된 체크포인트로 cadence를 재개한다.

이 버퍼는 보호 경로에서 디스크 완료를 기다리는 호출을 제거한다. 같은 SQLite 파일과 OS 디스크는 공유하므로 동시 기록의 저장 지연은 별도로 측정한다. 격리 실험에서 300회 체크포인트 전달 P95 0.238ms, 작업자 저장 P95 15.473ms였다. 작업자를 250ms씩 멈춘 24회 실험에서 전달 P95는 0.133ms였다. FakeBroker 회귀의 보호 SELL 슬롯은 작업자가 계속 멈춘 상태에서 839ms에 반환됐다. 같은 슬롯을 다시 실행해도 제출은 한 번이었다. 839ms는 가짜 브로커의 슬롯 전체 단일 측정값이다.

## 내보내기와 분석

```powershell
python -m app.scripts.export_position_exit_checkpoints --database auto_invest.db --account-scope user:2 --from-date 2026-12-09 --to-date 2026-12-09 --output .tmp/user-2-exit-checkpoints.json
```

위 명령은 기존 `position-exit-checkpoints-v1` 형식으로 로컬 DB를 읽는다. 해당 로컬 복사본의 test01 해당일 결과는 `no_observations`였다. 격리 fixture는 아래 출처와 주문 미제출 표기를 검증한다.

| 구분 | 표현 |
| --- | --- |
| 운영 평가 | `persisted_observed_checkpoint`, 기존 슬롯·retry·주문 필드 |
| 독립 관찰 | `persisted_observer_checkpoint`, `user_independent_observer`, `evidence.observation.mode=observe_only` |
| 레거시 재구성 | admin에서 명시적으로 요청한 `legacy_admin_monitor_partial` |
| 표준 30분 시뮬레이션 | `replay_policies.hypothetical_standard_30m`, 검증된 별도 가격 경로 필요 |
| 누락·불확실 구간 | `unresolved_intervals`, 미확인 관찰·시도·주문 상태와 사유 |

`would_hold`, `would_sell_stop_loss`, `would_sell_take_profit`, `would_skip`, `unavailable`은 관찰 결과다. 실제 평가 참조가 있으면 ID, 슬롯, 시도 번호를 별도로 담는다. 관찰 이벤트의 `exit_order_id=null`, `execution.authority=none`, `execution.order_submitted=false`, `execution.fill=null`은 동일종목의 실제 결과와 구별된다. 예를 들어 격리 fixture에서 평균 단가 100, 관찰 현재가 95였을 때 같은 due에 먼저 `would_skip/pending_production_sell`이 남고 운영 주문이 취소된 뒤 다음 유효 스냅샷에서 `would_sell_stop_loss`가 남았다.

분석에서는 버전별 새 top-level 필드를 요구하지 않고 계정·프로필·정책·이벤트 ID로 연결한다. ABC JSON/CSV는 기존 exporter를 사용한다. SL 1/1.5/2/2.5/3/4%, TP 2/3/4/5/6/8% 민감도는 오프라인 작업에서만 계산한다. 임계 가격 터치와 수신된 현재가 표본으로 거래소 체결을 채워 넣으면 안 된다.

11월 10일 선택적 홈 화면 재생은 기존 이슈다. 보관 DB에는 `kis_order_reconciliation_states`가 빠져 있다. 현재 스키마의 읽기 전용 사본에서도 기대 run ID `[340, 344, 347]`와 결과 `[340, 344, null]`가 달랐고 PR145 기준에서도 재현됐다. 그 테스트의 기대값을 유지했다.

## 검증 결과

전체 백엔드 pytest는 격리 DB 8개에서 수집한 3,224건을 모두 실행해 3,221건 통과, 선택 테스트 3건 건너뜀으로 끝났다. 필수 scheduler replay 39건, full lifecycle replay 19건, 신규 관찰·저장 장애 테스트 22건을 포함한 대상 검증은 116건 통과했다. 12월 7일 S-1의 정규 HOLD 7회와 다음 정규 due 전에 발생한 SELL 재시도, 12월 9일 test01의 잔고 실패 2회 뒤 세 슬롯 HOLD를 재생했다. 별도로 보관본 사본의 주문 조정과 admin 레거시 재생 2건이 통과했다. `python -m compileall app`과 `git diff --check`도 통과했다.

승인 절차와 중단 방법은 [계정별 청산 관찰 모드 운영 가이드](pr146-exit-observation-activation.md)에 있다.
