# PR149 관리자 설정 감사

기본값은 PR148 소스에 정의된 값이다. 운영 값과 자격 증명은 조회하지 않았다. 아래의 **운영 DB**는 SQLite의 `runtime_settings` 테이블을 가리킨다. **Ops**는 `GET/PUT /ops/settings`와 `GET /ops/settings/catalog`를 가리킨다. **설정**은 기존 관리자 운영 설정 화면이고 **고급 도구**는 기존 TestLab 및 그 작업 패널을 가리킨다.

근거는 [Flutter 운영 설정](../lib/features/settings/settings_screen.dart), [기존 API 매핑](../lib/core/network/api_client.dart), [Ops 입력 계약](../app/routes/ops.py), [기본값·별칭·카탈로그](../app/services/runtime_setting_service.py), [저장 모델](../app/db/models.py)에 있다.

## 전역 안전, 일정 및 위험

| 화면 및 기존 위치 | 백엔드 키 / API / 저장소 | 기본값과 쓰기 범위 | 소비자, 안전 영향과 처리 |
| --- | --- | --- | --- |
| Global Safety의 Operation Mode | `operation_mode_requested`, 변경 시각·주체·사유 / `GET/PUT /app/operation-mode` / 운영 DB | paper, 관리자 쓰기. effective는 서버 파생 | App facade의 모드/드리프트 및 주문 가드. Live 확인과 롤백을 보존. **KEEP** |
| 홈 운영 모드 프리셋 | `safe_mode`, `dry_run_simulation`, `full_live_test_mode` / `POST /ops/settings/apply-preset` / 운영 DB | 현재 서버 설정에서 파생. 기존 관리자 ACK 쓰기 | 여러 설정을 바꾸는 프리셋. Settings facade 모드와 별도의 호출 계약. **KEEP** |
| Dry-run | `dry_run` / Ops / 운영 DB | `Settings.dry_run` 기본 true, 관리자 쓰기 | 기존 수동·스케줄러 시뮬레이션 및 가드. canonical mode의 독립 권한을 대체할 수 없다. **KEEP** |
| Kill switch | `kill_switch` / `POST /ops/kill-switch/on`, `/off` / 운영 DB | false, 관리자 쓰기 | 전역 킬 스위치를 소비하는 주문 경로를 차단. 프로필 엔진은 별도 모드 Off 권한을 사용. 홈에서 레거시 스위치를 켤 수 있다. **KEEP** |
| Global scheduler | `scheduler_enabled` / Ops / 운영 DB | false, 관리자 쓰기 | 전역 레거시 스케줄러와 브로커별 제어. canonical profile 스케줄러의 별도 권한을 보존. **KEEP** |
| LIVE MODE, LIVE BUY ARMED, LIVE SELL ARMED, 주문 허용 경고 | `live_buy_armed`, `live_sell_armed`, `warning_level`, readiness/authority / `GET /scheduler/status`, `GET /kis/scheduler/status` / 런타임 파생 | 안전 초기값, 관리자 읽기 | 별개의 매수·매도·실주문 결과와 차단 원인. **KEEP** |
| KIS scheduler enabled | `kr_scheduler_enabled` → `kis_scheduler_enabled` / Ops / 운영 DB | false, 관리자 쓰기 | KIS/KR 레거시 스케줄러. 전역 스케줄러나 계정 자동화 요청으로 대체하지 않는다. **KEEP** |
| KR scheduler mode | `kr_scheduler_mode` / Ops, `GET /scheduler/status` / 운영 키에서 파생 | 기본 disabled, 기존 화면 읽기 | dry run 및 실제 주문 플래그 요약. 값과 쓰기 API는 유지. **CONSOLIDATE** |
| KR next run·timezone | `next_slot_time_local`, `display_next_run`, `next_profile_run_at`, `timezone` / `GET /scheduler/status` / 런타임 | 확인된 시간 또는 미확인, 읽기. Asia/Seoul | KIS 스케줄러와 프로필 일정. 기존 Schedule Control의 중복 제거. **CONSOLIDATE** |
| KR no new entry after | `kr_no_new_entry_after` → `kis_limited_auto_buy_no_new_entry_after` / Ops / 운영 DB | 14:50 KST 레거시 기본, 관리자 쓰기 | KIS 레거시 신규 진입 제한. 프로필과 canonical 일정의 독립 조건 유지. **KEEP** |
| Deprecated KR cutoff | `no_new_entry_after` → `kr_no_new_entry_after` / Ops / 파생 별칭 | 동일, UI 읽기, 과거 API 쓰기 호환 | 알림과 대체 키를 유지. **LEGACY_COMPATIBILITY** |
| US enabled, next run, timezone | `us_scheduler_enabled`, 일정·`display_next_run` / `GET /scheduler/status` / 시장 기본 및 런타임 | 전역 기본 false, UI 읽기. America/New_York | Alpaca US 진입 일정. 브로커 카드에서 한 번 표시. **CONSOLIDATE** |
| US no new entry after | `us_no_new_entry_after` / Ops, `GET /market-profiles/US` 및 시장 세션 / YAML | 15:45 ET 파생·읽기 | `MarketSessionService`가 DST, 시장 컷오프를 적용. **KEEP** |
| Alpaca status | `broker_mode` UI 호환 값 및 Alpaca paper 클라이언트 / Ops·계좌 API | Paper, UI 읽기 | 선택한 실거래 KIS 환경과 독립. **KEEP** |
| Max trades per day | `max_trades_per_day` / Ops / 운영 DB | 3, 전역 쓰기 | 전역 레거시 거래 상한. 계정별 체결 쿼터와 구분. **KEEP** |
| Max live orders per day | `max_live_orders_per_day` → `kis_scheduler_max_live_orders_per_day`, 단계별 live/limited buy/sell 한도 / Ops / 운영 DB | 1, KIS/KR 쓰기 | KIS 실주문 수 상한. 매수 진입 쿼터와 구분. **KEEP** |
| Max positions | `max_positions` → `max_open_positions`, `kis_limited_auto_buy_max_positions` / Ops / 운영 DB | 3, 전역 및 레거시 KIS 쓰기 | 포지션 수 상한, 프로필과 계좌 위험 설정은 별도. **KEEP** |
| Max order notional % | `max_order_notional_pct` → `kis_live_auto_max_notional_pct`, `kis_limited_auto_buy_max_notional_pct`, `kis_limited_auto_sell_max_notional_pct` / Ops / 운영 DB | 3%, KIS 레거시 쓰기 | 기존 서버 우선순위를 그대로 쓰는 주문 명목금액 한도. **KEEP** |
| Max position % | `max_position_pct`, 위와 동일한 저장 키로 매핑되는 호환 폴백 / Ops | 3% 기본, 예전 화면에 별도 입력, API 별칭 유지 | 두 값이 같이 오면 서버가 주문 한도를 선택한다. 중복 UI 입력 제거. **CONSOLIDATE** |
| Daily max loss % | `daily_max_loss_pct` / Ops / 고정 진단 값 | 0%, 서버 카탈로그 read-only, 예전 UI만 입력처럼 표시 | 이 키의 소비자는 진단이며 계정과 전략의 실제 손실 상한은 별도로 존재한다. 편집기 제거. **REMOVE_CONFIRMED_UNUSED** |
| Stop-loss / Take-profit switches | `stop_loss_enabled`, `take_profit_enabled` → `kis_limited_auto_*_enabled`, `kis_limited_auto_sell_allow_take_profit_trigger` / Ops / 운영 DB | false, KIS 쓰기 | 각 청산 게이트가 독립적이다. 실제 프로필·라이프사이클 규칙 보존. **KEEP** |
| Stop-loss % / Take-profit % | `stop_loss_pct`, `take_profit_pct` / Ops / 고정 레거시 위험 메타데이터 | 1.5%, 3%, UI 읽기. 백엔드 입력 계약 보존 | `RuntimeSettingService._simplified_settings`의 참조값. 전략 프로필의 실효 청산률과 구분. **LEGACY_COMPATIBILITY** |

별칭과 디폴트, 적용 우선순위는 [RuntimeSettingService](../app/services/runtime_setting_service.py), 모드와 스케줄러 상태는 [App facade](../app/routes/app_facade.py), [서버 스케줄러 상태](../app/routes/scheduler.py), [실행 권한](../app/services/automation_execution_authority_service.py), [시장 세션 설정](../config/market_sessions.yaml)을 확인했다.

## 사용자, 계좌 및 프로필

| 화면 / 기존 위치 | 키·API·저장소 | 기본값 / 범위 / 권한 | 소비자·처리 |
| --- | --- | --- | --- |
| 관리자 사용자 목록, 생성, 활성/비활성, 등록 코드 | `username`, `enabled`, 등록 코드 및 소진 정보 / `GET/POST /admin/users`, `PUT /admin/users/{id}/status` / `users`, 등록코드 레코드 | 사용자별, 기존 인가 관리자만 변경. 생성 시 등록 절차 적용 | 인증 및 스케줄러 자격 확인. 사용자 및 계좌 관리로 이동. **KEEP** |
| 계정 총 투자 한도 / 종목당 최대 금액 | `account_max_total_exposure_krw`, `account_max_position_notional_krw` / 관리자 계좌 상세, `PUT /admin/users/{id}/trading-limits` / `users` | null은 별도 계좌 한도 미설정. 계좌별 관리자 쓰기 | `AccountTradingLimitService`가 KIS 계좌 주문 한도와 함께 검증. 실패 시 서버 확정값 복원. **KEEP** |
| 계좌 한도 사용 현황 | exposure/remaining/largest-position / `GET /admin/users/{id}/trading-limits/usage` / 계좌 스냅샷 파생 | 성공 시 실제 값, 실패 시 조회 불가. 관리자 읽기 | 시가 평가와 상한을 구분. 사용자 관리 상세에서만 읽음. **KEEP** |
| 일반 사용자 거래 모드 및 개인 가드 | `trading_mode`, `enabled`, `live_trading_enabled`, `paper_trading_enabled`, `kill_switch`, `auto_trading_enabled`, `auto_trading_provider`, `auto_live_confirmed_at` / `/users/me/trading/settings`, live enable/disable, auto-live confirm / `user_trading_settings` | paper, live/auto 비활성, kill switch 및 나머지는 모델 기본. 본인 인증과 승인된 필드·확인 경로 | 사용자 인증 및 계정별 실행 권한, 모드, 긴급 차단. 전역 권한을 부여하지 않는다. **MOVE_TO_PERSONAL_SETTINGS** |
| 개인 거래 위험 선호와 감시종목 | `max_daily_trades`, `max_open_positions`, `max_daily_loss_pct`, `max_position_pct`, `same_direction_reentry_limit`, `no_new_entry_after`, 사용자 watchlist / `/users/me/trading/settings`, `/users/me/watchlist` / 사용자 거래 설정 및 watchlist | 사용자별 기본값은 모델/서비스, 인가된 사용자 쓰기 | `UserRiskStateService`, 계정 실행 및 후보 데이터. **KEEP** |
| 브로커 등록·검증·삭제, 계좌 상태 | provider/environment/credentials / `/users/me/brokers`, `/{provider}/validate`, `/{provider}/account` / 암호화된 `user_broker_credentials`, 표시 캐시 | 미연결, 자격 증명별 LIVE/PAPER. 인가된 사용자 본인만 쓰기 | 저장 및 검증 버튼은 사용자가 실행. 홈/자산 조회는 연결 상태만 소비. **KEEP** |
| 운영 프로필 선택, 생성·수정·활성·일시정지·아카이브 | `profile_key`, `enabled`, `status`, `active_automation_profile_key`, `settings_json` / `/strategy-profiles`, `/users/me/automation-profiles` / `strategy_profiles`, 프로필 감사 및 계정 선택 | 기존 서버 기본 프로필과 비활성 폴백. 관리자 및 자기 계정 범위의 API만 허용 | 기존 프로필 검증, 전환, 일시정지, 실제 스케줄러 프로필 조회를 보존. **KEEP** |
| 프로필 스케줄·자본·진입·관리·청산·감시목록 | `operation`, `capital`, `entry`, `monitoring`, `exit`, `universe`, `gpt_analysis` / 프로필 PUT, watchlist, sizing preview, capital state, readiness / 프로필 JSON 및 저장된 자본·감시 목록 | 기존 프로필별 기본값과 강제 상한, 프로필 소유 범위 | 프로필 스케줄러, 사이징 및 보호 청산에서 유효. Pattern A/C, Top-N, 임계·가중치·GPT 설정의 향후 버전화 후보. **FUTURE_STRATEGY_BUILDER** |
| 언어 / 비밀번호 변경 / 로그아웃 | 앱 locale, 해시 및 세션 / 앱 언어 상태, `PUT /auth/password`, `POST /auth/logout` / 앱 세션과 인증 DB | ko, 본인 인증과 현재 비밀번호 확인, 기존 세션 만료 규칙 | 표시 언어, 계정 인증, 세션 폐기. 각 역할의 개인 설정 영역으로 정리. **MOVE_TO_PERSONAL_SETTINGS** |

계정 및 프로필 근거는 [관리자 사용자 API](../app/routes/users.py), [일반 사용자 거래 API](../app/routes/user_trading.py), [브로커 API](../app/routes/user_brokers.py), [관리자 프로필 API](../app/routes/automation_profiles.py), [일반 사용자 프로필 API](../app/routes/user_automation_profiles.py), [프로필 서비스](../app/services/automation_profile_service.py), [계좌 한도 서비스](../app/services/account_trading_limit_service.py)에 있다.

## 진단, 고급 및 호환

| 화면 / 기존 위치 | 키·API·저장소 | 기본·범위·권한 및 안전 | 처리 |
| --- | --- | --- | --- |
| KIS 요청·관측·체크포인트 | `GET /kis/exit-observation/diagnostics`, in-memory coordinator counters / SQLite checkpoint storage | 관리자 읽기, 60초 집계. `kis_exit_observation_mode` 기본 disabled, owner allowlist 비어 있음. 배포 설정과 스케줄러 보호가 권한을 소유 | 진단 조회 버튼만 추가. P0 정책 변경 없음. **MOVE_TO_ADVANCED** |
| GPT V2 비용, Shadow/후보 상태 | `gpt_v2_shadow_enabled`, `gpt_analysis`, 모델/예산 설정, `GET /strategy-profiles/{id}/gpt-shadow`, `/watchlist-diagnostics` / 프로필 JSON, 환경 설정 및 연구 요청 원장 | GPT 모델, 예산은 config. PR147에서 후보 연구는 생산 진입과 분리. 조회는 저장된 결과 | 프로필 화면과 관리자에서 저장된 결과 열람. 연구 실행이나 polling 추가 없음. **MOVE_TO_ADVANCED** |
| 시장 감시목록/단일 종목 분석/후보 리뷰 | 시장 프로필·watchlist, 후보 응답 / `/market-profiles`, `/kis/trading/run-once` (명시적 analyze-only), 기존 watchlist 읽기·재생성 / YAML 및 분석 로그 | 명시적 분석 작업, 기존 확인 및 KIS 시장 범위 | 읽기/분석과 수동 주문은 각 경로의 기존 검증 사용. **KEEP** |
| 운영 로그 및 readiness | `/ops/production-readiness`, `/ops/daily-summary`, `/ops/alerts`, `/kis/scheduler/readiness`, `/kis/auto/readiness`, `/strategy-profiles/{id}/readiness` / 런타임·로그·프로필 | 관리자 조회, 별도 진단 및 읽기 | 기존 조회 패널을 연구/API 진단에 배치, 보고서 데이터와 실제 주문 권한 분리. **MOVE_TO_ADVANCED** |
| 계좌 운영 점검 및 주문 상태·동기화·취소 | `/kis/account/*`, `/kis/positions/manage`, `/kis/orders`, `/kis/orders/{id}/sync`, `/cancel`, `/sync-open` / 브로커, 주문 로그 | 기존 관리자 작업, 명시 요청. 계좌 금융 표시는 자산 탭, 관리·취소는 기존 진단/주문 처리 흐름 | 포지션 운영 조회를 명시적 액션으로 유지. **KEEP** |
| 수동 매수 및 매도 | 주문 초안, 검증, 주문 확인 / 기존 KIS validate·submit 및 시세·가능주문 / 주문 로그 | KIS 실주문 플래그 기본 false, 현재 수량·인증·브로커·신선도 검증 및 최종 확인 | 자산 탭에는 제출 제어를 두지 않는다. 기존 관리자 화면과 확인 유지. **KEEP** |
| Automation Mode Control | `automation_mode`, 변경 메타데이터와 ACK / `GET /automation/mode/status`, `POST /set`, `/off` / 운영 DB | off, 관리자 쓰기. 현재 gate, module 상태 및 차단 사유는 읽기 | facade operation mode 및 legacy flags와 별도 권한. 패널을 고급 영역에서 보존. **MOVE_TO_ADVANCED** |
| Automation Release | `automation_release_enabled`, `automation_release_mode`, `automation_release_scheduler_enabled`, `automation_release_allow_live_phase1`, arm/disarm 기록, 비상 latch/soak/watchdog 정책 / `GET /automation/release/status`, `POST /preflight`, `/arm`, `/disarm`, `/run-cycle-once` / 운영 DB와 실행 로그 | false, controlled_phase1, 스케줄러/live phase1 false. cycle 1, 일일 2, 매수·매도 각 1. ACK와 readiness 유지 | 상태·preflight·arm/disarm·monitor/live cycle 모두 유지. **MOVE_TO_ADVANCED** |
| KIS Advanced Flags | `kis_scheduler_live_enabled`, `kis_scheduler_allow_real_orders`, `kis_scheduler_configured_allow_real_orders`, `kis_scheduler_buy_enabled`, `kis_scheduler_sell_enabled`, `kis_scheduler_allow_limited_auto_buy`, `kis_scheduler_allow_limited_auto_sell`, `kis_live_auto_buy_enabled`, `kis_live_auto_sell_enabled`, `kis_limited_auto_buy_enabled` 및 risky/blocking flags / Ops/scheduler status / 운영 DB 및 파생 상태 | 모두 false 기본. UI 읽기, 기존 권한 있는 설정 경로의 쓰기만 허용 | legacy/fallback 가드, 진단, 독립 청산이나 매수 준비에 사용. **LEGACY_COMPATIBILITY** |
| TestLab KIS 상태·시뮬레이션·오케스트레이션·guarded scheduler | `kis_scheduler_enabled`, dry-run, live/guarded gate, simulation/readiness/review/guarded buy/sell/one-shot endpoints / `/kis/scheduler/*` / 운영 DB·리뷰·실행 로그 | disabled, dry-run true, real orders false, 관리자 및 기존 확인 | 과거 명칭과 실제 권한을 구분하며 상태·preflight·검토·기존 실행 버튼 유지. **MOVE_TO_ADVANCED** |
| Limited Auto Buy / Sell, Buy/Exit Shadow, shadow review queue, live exit preflight | `kis_limited_auto_{buy,sell}_*`, `kis_live_auto_*`, shadow validation status / `/kis/limited-auto-buy/*`, `/kis/limited-auto-sell/*`, `/kis/buy-shadow/*`, `/kis/exit-shadow/*`, `/kis/live-exit/preflight` / 운영 DB, 거래·리뷰 데이터 | 실제 기능 플래그 false, shadow review 및 조건 검증 기본. 읽기, 확인된 실행, 검토/기각은 별도 동작 | 소유 브로커에서 인증·실행 가드·신선도 조건 유지. **MOVE_TO_ADVANCED** |
| Operation Test3 | `operation_test3_enabled`, `*_scheduler_enabled`, `*_allow_real_orders`, `*_position_management_enabled`, `*_stop_loss_enabled`, `*_take_profit_enabled`, `*_max_sell_orders_per_day` / `/app/operation-test3/position-management/*`, Ops / 운영 DB·라이프사이클 | 활성화 플래그 false, SL true, TP false, 매도 1. Test4와 상호배제 및 실제 주문은 전용 확인 | 런타임 소비자가 남아 있어 삭제 대상에서 제외. **LEGACY_COMPATIBILITY** |
| Operation Test4 | `operation_test4_*` 활성, 예약/날짜/주간 창, 진입·보호청산, 한도 및 cash-only / `/app/operation-test4/*`, Ops / 운영 DB·실행/예약 로그 | 모든 실행·예약 플래그 false, disarmed, SL/TP/cash-only true, 매수·매도 한도 각각 3, 최대 보유 1, 컷오프 14:00. Test3와 상호배제 | 실제 소비자 `OperationTest4Service`, 동일한 위험 제한과 호환성 보존. **LEGACY_COMPATIBILITY** |
| Watchdog, soak, 단계별 live buy/exit, portfolio orchestrator, readiness/승격 큐 | `broker_sync_watchdog_*`, `automation_soak_*`, `auto_{buy,sell}_live_phase1_*`, `strategy_live_auto_{buy,exit}_*`, `portfolio_orchestrator_*` / 기존 `/automation/*`, `/strategy/*`, Ops / 운영 DB 및 기록 | 실행 기능 기본 false. 관리자 진단 및 확인된 명시 액션 유지 | 관련 로그/상태 및 레거시 실행의 독립 권한을 보존. **MOVE_TO_ADVANCED** |
| OperationToggleCard, SafetySettingsSection | 자체 저장 키 및 직접 API 없음 / 재사용 또는 이전 진단 표시 위젯 | 현재 활성 SettingsScreen 생성 경로에서 참조 없음 | 소스 파일을 보존. 다른 화면에서 추후 재사용 여부 검토. **UNKNOWN_REQUIRES_REVIEW** |

고급 화면의 과거 및 현재 호출 근거는 [TestLab 진입점](../lib/features/dashboard/test_lab_screen.dart), [KIS 운영 패널](../lib/features/dashboard/widgets/watchlist_section.dart), [설정 API 호출](../lib/core/network/api_client.dart), [KIS 라우트](../app/routes/kis.py), [모드 제어 패널](../lib/features/settings/widgets/automation_mode_control_panel.dart), [릴리스 제어 패널](../lib/features/settings/widgets/automation_release_control_panel.dart), [릴리스 서비스](../app/services/automation_release_service.py), [Test3 서비스](../app/services/operation_test3_position_management_service.py), [Test4 서비스](../app/services/operation_test4_service.py), [실험 모델 설정](../app/config.py), [시장 프로필 API](../app/routes/market_profiles.py)에 있다.

세부 기본값과 대체 키는 위 저장 모델 및 Ops 카탈로그를 기준으로 해석한다. UI에서 권한이 약하게 보이거나 이름이 오래된 항목도 API 및 저장 필드를 제거하지 않았다. 현재 운영 활성 상태, 레거시 실행 경로의 장기 폐기 계획과 정책별 재구성은 운영 기록 및 별도 검토가 필요하다.
