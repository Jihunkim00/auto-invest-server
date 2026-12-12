# PR144 Stop-Loss Aware GPT V2

## Timeframes, model configuration, and usage

The legacy KIS preview advisor can receive daily-only indicators with empty market context and `disclosure_context.warnings = ["not_requested"]` when called by single-symbol trading, user analysis, or the single-candidate fallback. The archived request shape does not uniquely identify the calling route. V1 keeps its prompt and scoring. Legacy VWAP describes its daily input window, both momentum keys use five daily bars, recent return uses twenty daily bars, and legacy prior high/low describe the historical window.

V2 records `daily_context`, `5m_context`, `10m_context`, `30m_context`, `60m_context`, `session_context`, `execution_pressure_context`, `sector_context`, `corporate_event_context`, and `stop_loss_context`. Each includes source and availability metadata. Candle contexts carry counts, completion times and freshness. Daily ATR and intraday ATR use up to 14 true ranges, normalized by the estimated entry. Session VWAP weights completed one-minute typical prices by volume, with coverage marked partial when a minute is missing. Previous-session fields require the preceding KRX trading date. The latest daily close remains separate from the previous-session close, the session open and any verified live quote.

The compact prompt includes up to three recent candles per intraday timeframe and bounded event/disclosure evidence. Price and corporate references published after the decision are excluded from the evidence supplied for that decision. Daily indicators provide broader trend context. Each horizon is evaluated independently against the effective regular close. At 14:30:06 KST, a 60-minute horizon is marked `session_truncated`. The short horizon may still receive a score and the combined score stays null. V2 validates strict JSON and confidence in the range 0 to 1. The scoring weights and thresholds apply to complete horizons. Prompt version `stop-loss-aware-ko-v2.1` records ex-dividend date availability independently of the dividend calendar. A verified, dated ex-dividend event is required to mark that field retrieved.

| Environment variable | Default |
| --- | --- |
| `OPENAI_MODEL` | `gpt-6-luna` |
| `OPENAI_REASONING_EFFORT` | `xhigh` |
| `OPENAI_V2_MODEL` | `gpt-6.2-sol` |
| `OPENAI_V2_REASONING_EFFORT` | `medium` |
| `OPENAI_ANALYSIS_PRICING_PATH` | `config/openai_analysis_pricing.json` |
| `OPENAI_V2_MONTHLY_BUDGET_USD` | Unset. Set to `15.0` to enable the suggested ceiling |

Use `python -m app.scripts.check_kis_gpt_models` for exact project-model lookup, or add `--probe` for one small billable synthetic structured response per model. The shadow worker records configuration, access, reasoning, schema and timeout errors independently with no model fallback. Schedule displays server-controlled models, efforts, profile-scoped monthly estimates and the application-wide budget.

On November 28, 2026, the configured project returned the exact model IDs and passed the strict JSON probe for both variants. Luna `xhigh` took 1,039.63 ms and used 39 input and 12 output tokens. Sol `medium` took 2,363.69 ms and used 49 input and 12 output tokens. Each figure is from one synthetic request. In a separate fake-broker replay, the V1 preview took 1,274.87 ms with shadow disabled and 1,624.41 ms while the V2 response was held. Both runs selected the same candidate with the same scores, and each obtained one quote, one daily history, and one minute history. Live latency and accuracy require matched production observations.

The [versioned pricing table](../config/openai_analysis_pricing.json) uses November 28, 2026 standard short-context rates in USD per million tokens. Luna input/cached input/output rates are $0.10/$0.01/$0.50. Sol rates are $2.00/$0.10/$10.00. Output already includes reasoning tokens. These estimates describe tracked synchronous KIS requests and are separate from provider-billed totals. Unknown model prices and unsupported billing tiers leave estimates null. [Official pricing](https://developers.openai.com/api/docs/pricing) · [GPT-6 Luna model](https://developers.openai.com/api/docs/models/gpt-6-luna) · [GPT-6.2 Sol model](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

At the supplied historical token counts of 1,736 input and 1,556 output, an uncached Sol request estimates $0.019032. At 250–500 monthly V2 requests, Sol estimates $4.76–$9.52. Adding the supplied $0.23 historical V1 reference yields about $4.99–$9.75. Actual usage depends on the prompt, reasoning and schedule. The optional budget guard reserves estimated cost atomically before V2 requests, including manual comparisons. Uncertain provider failures retain the reservation for that KST month. This is a local estimated-cost ceiling.

The additive `kis_gpt_shadow_requests` table links request usage and optional controlled comparisons to the existing observation key. V1 usage is attached to the existing quant observation metadata. Exports append optional `gpt_v1_usage_json`, `gpt_v2_usage_json`, and `gpt_v2_model_comparison_json` on the current schema. `--usage-summary path.json` rolls up the exported cohort by request day/month in KST and records cost/latency sample sizes. The standalone analyzer can read these columns by name and parse the nested JSON. [JSON fixture](../app/tests/fixtures/pr144_gpt_usage_export.json) · [CSV fixture](../app/tests/fixtures/pr144_gpt_usage_export.csv)

By default, the scheduled run requests the V1 baseline and the configured V2 for gate-passing candidates. An operator can select one retained observation with `python -m app.scripts.compare_kis_gpt_models --database <sqlite> --observation-key <key> --run-billable-comparison`. The command replays the stored V2 prompt with the model and reasoning recorded by its legacy V1 counterpart. The export compares legacy versus V2 method at the same model/effort, and compares both models with the same V2 prompt. The second comparison measures the combination of model and reasoning effort. Matched outcomes require compatible point-in-time evidence and leave absent samples unscored.

The KIS `A_TOP5_C_GPT` Schedule uses legacy C 15m/30m and legacy GPT for production. The shadow worker evaluates the same Pattern A Top 5 with C 10m/30m, 60m trend context and two independent GPT horizon judgments. Shadow records carry no execution authority.

## Schedule and runtime settings

The existing profile POST and PUT endpoints accept the optional `gpt_analysis` section. Profile responses return it at the top level, in `settings` and in `effective_settings`. Existing profiles receive these defaults when read.

| Field | Default | Accepted values |
| --- | --- | --- |
| `gpt_scoring_mode` | `legacy` | `legacy` |
| `gpt_v2_shadow_enabled` | `true` | Boolean |
| `gpt_short_horizon_minutes` | 30 | Integer 1–119 |
| `gpt_long_horizon_minutes` | 60 | Integer 2–120, greater than short horizon |
| `gpt_event_lookahead_days` | 7 | Integer 0–30 calendar days |

The run snapshot uses effective profile exit settings. Profile percentages are percentage points. An effective stop of 2% is recorded as a magnitude of 0.02 and an effective target of 3% as 0.03. Existing KIS safety rules require both exits. The analysis includes the user scheduler's next same-session profile check or, for the independent admin lifecycle monitor, the estimated first check 30 minutes after a hypothetical fill. The latter depends on the actual fill timestamp and is labeled an estimate. Analysis horizons are checkpoints for the study.

The worker starts with FastAPI and uses these environment settings.

| Variable | Default | Runtime bound |
| --- | --- | --- |
| `KIS_GPT_SHADOW_WORKERS` | 2 | 1–8 concurrent runs |
| `KIS_GPT_SHADOW_QUEUE_SIZE` | 2 | 0–20 waiting runs |
| `KIS_GPT_SHADOW_DEADLINE_SECONDS` | 60 | 1–120 seconds from snapshot handoff |
| `KIS_GPT_SHADOW_KIS_CONCURRENCY` | 1 | 0–4 additional in-flight reads |
| `KIS_GPT_SHADOW_OPENAI_CONCURRENCY` | 1 | 0–4 additional in-flight calls |
| `KIS_GPT_SHADOW_CALENDAR_TTL_SECONDS` | 21600 | 60–86400 seconds |
| `KIS_GPT_SHADOW_MASTER_DIR` | Unset | Folder containing dated official KIS master files |
| `KIS_GPT_SHADOW_COST_BPS` | 0 | Estimated round-trip cost for outcome labeling |

Both branches reuse the ranked universe and the original quote, daily and one-minute stock reads. The bounded shadow queue receives an immutable serialization when legacy Pattern B has supplied the shared minute data and before legacy Pattern C starts. Legacy C and GPT continue immediately. The V2 worker uses separate SQLAlchemy sessions and separate KIS and OpenAI capacity. The KIS worker uses cached tokens, a minimum spacing of two seconds or twice the configured production read spacing, and zero retries. Additional calls are best effort when capacity is available. At most one shadow OpenAI call is issued per C-qualified candidate, for up to five candidates. Each call contains both horizons. The independent worker commits pending and terminal rows by observation key and uses the analysis deadline to discard late scores. V1 records its decision independently.

The 60-second default is a single budget from the snapshot handoff through the whole V2 run. An explicit `KIS_GPT_SHADOW_DEADLINE_SECONDS` value still takes precedence. Queue wait, context collection, the wait for an available OpenAI lane, and all sequential requests for that run use the same budget. Each request gets the remaining time. A late response may still supply billable token usage, which is recorded with its timeout reason. The associated shadow observation stays timed out with no GPT score or shadow eligibility.

## Scoring and corporate events

For each horizon, Python applies weights of 30% stop-loss safety, 25% continuation, 15% entry and volatility, 15% profit potential, 10% sector and market, and 5% company events. The score is capped at 59 when stock-specific reversal evidence is missing, downside is high, or the core safety and reversal components fail. The combined GPT score is the lower horizon score. The advisory final is 75% experimental C and 25% combined GPT. The C, GPT and final gates remain 65, 60 and 65. The score describes the supplied evidence and carries no calibrated probability.

KIS Domestic Stock API 145 returns KSD dividend record dates, payment dates and reported cash dividend amounts. It supplies neither a publication timestamp nor an ex-dividend date. The cache timestamps first observation and a run uses calendar data observed by its decision. The existing admin watchlist refresh opportunistically prefetches the first five ranked symbols. Positive payment dates are neutral in the prompt. Structured events from `CompanyEvent` carry a verification flag based on source and explicit payload evidence. KIS disclosure titles can supply advisory context for dividend announcements, earnings and calls, shareholder meetings, offerings and bonus issues, splits and reverse splits, reductions, lock-up events, repurchases, cancellations, halts and resumptions. Titles alone have unknown event dates. Automatic structured ingestion for those types, dividend increase/decrease verification and direct OpenDART/KRX/KIND synchronization require additional source coverage.

KIS sector API `FHKUP03500200` uses stock-to-index mapping from the official KIS stock master files. Use `<master dir>/YYYY-MM-DD/kospi_code.mst` and `kosdaq_code.mst` with their original CP949 encoding and a file timestamp at or before the decision. Stock and index returns require exact shared minute timestamps. Additional market data retrieved after the decision carries its retrieval time and is excluded from strict comparison when the source is a live snapshot. Execution-strength and bid/ask evidence uses dated-session, as-of KIS time-of-trade responses. Minute-bar direction volume is a proxy for pressure. Executed buy/sell imbalance, order-book quantity, slippage estimates and time-of-day relative volume require additional data.

KIS supplies adjusted historical daily prices. For unadjusted inputs, an explicitly verified corporate action may provide a historical price multiplier, or a verified ex-date and dividend amount may support an analytical cash adjustment. Missing verification is surfaced in the data-quality fields. Intraday prices, entry references and hypothetical barriers use unadjusted price units.

Official references

- [KIS Domestic Stock API 145 request example](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/ksdinfo_dividend/ksdinfo_dividend.py)
- [KIS Domestic Stock API 145 response mapping](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/ksdinfo_dividend/chk_ksdinfo_dividend.py)
- [KIS sector minute-chart example](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_time_indexchartprice/inquire_time_indexchartprice.py)
- [KIS stock master file formats](https://github.com/koreainvestment/open-trading-api/tree/main/stocks_info)
- [KIS time-of-trade example](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_time_itemconclusion/inquire_time_itemconclusion.py)
- [KIS request limit announcements](https://apiportal.koreainvestment.com/docs)

## Storage and results APIs

The normal database initializer creates `kis_gpt_shadow_observations` on existing installations. It has a unique observation key consisting of the common run key and symbol. The row stores profile owner, decision timestamp, status and two versioned JSON documents for analysis and outcome. Legacy observation records remain available in their original schema.

Latest authorized results are available from `GET /strategy-profiles/{profile_id}/gpt-shadow` and `GET /users/me/automation-profiles/{profile_id}/gpt-shadow`. Both return `{"shadow_only":true,"items":[...]}`. The result includes legacy C/GPT/final and V2 scores when present. Status values are `pending`, `completed`, `partial`, `timeout`, `failed`, `unavailable`, and `skipped_capacity`. A run skipped before entering the worker is recorded in legacy diagnostics and the export.

Profile responses expose read-only model, reasoning, configuration status, and budget fields under `gpt_analysis_runtime`. Shadow result rows can include `gpt_v1_usage` and `gpt_v2_usage`. The result-level `usage` object includes the KST month, profile-scoped estimated V2 spend and request count, and the application-wide budget limit.

## Outcomes and external ABC Analyzer

The existing quant outcome labeler adds one-minute price-path labels at both recorded horizons. It records theoretical first touch, stop survival, MFE and MAE, time to barriers, recovery and estimated net return. An opening print beyond a barrier wins over a later touch in the same candle. When both barriers are reached after the opening print, the label records ambiguity and an SL-first sensitivity. Simulated periodic exits use the latest completed minute close at the scheduled check. Actual broker execution requires explicit order lineage and remains null for these advisory observations. A missing minute or insufficient regular-session time receives an explicit status.

The existing exporter keeps legacy columns and appends five optional columns on a PR144 schema. The incoming JSON remains an array of rows. CSV uses empty cells for nulls. The nested columns are serialized JSON strings in both formats.

| Field | Meaning |
| --- | --- |
| `gpt_v2_export_version` | `pr144-v1` for PR144 observations |
| `gpt_v2_status` | Individual shadow status |
| `gpt_v2_analysis_json` | A rank and score, C versions and V2 score, V2 component scores, effective Schedule, corporate and sector context, missing inputs, timings, eligibility, strict-match flag |
| `gpt_v2_outcome_json` | `stop-loss-path-v1` with `short` and `long` checkpoint labels |
| `gpt_v2_v1_performance_json` | Production path timings and counts |

See the [JSON fixture](../app/tests/fixtures/pr144_abc_export.json) and [CSV fixture](../app/tests/fixtures/pr144_abc_export.csv). The standalone ABC Analyzer can continue reading existing columns. For PR144 analytics, read the five optional columns by name, parse embedded JSON, and join by `observation_key` or by the pair `run_key` and `symbol`. Keep empty and null scores as missing. Filter strictly matched comparisons using `strict_match_eligible` and require the scores needed by each comparison. Report coverage and separate strategy-specific eligibility, incomplete paths and missed analyses.

Use `--v2-summary path.json --evaluation-from YYYY-MM-DD` to designate a chronological holdout for the four score combinations. Keep the fixed gates for that holdout. The summary includes outcome sample sizes, candidate coverage, market regime and event coverage, and p50/p95 latency. Historical quote and corporate-event availability can limit strict coverage. Controlled fake-response latency tests demonstrate scheduling behavior. Production latency, API usage, costs and predictive performance require subsequent observations.

## C V3 history and rejected-candidate research

The history worker maintains the latest completed session for previously ready symbols and prioritizes 60 contiguous completed 30-minute candles for recent and current runtime Pattern A Top 5 candidates. A normal continuous KRX session supplies 12 candles. Once the minimum work is complete, the worker can expand the cache toward 100. Use `historical_readiness` for contiguous coverage, page progress and recent batch results. The daily request budget covers the shared public-symbol cache. Batch diagnostics report how many symbols with saved runtime Top 5 provenance were ready.

`KIS_GPT_SHADOW_REJECTED_RESEARCH_ENABLED` defaults to `false`. The following PowerShell commands set the configuration for a future backend launch from that shell.

```powershell
# Enable c-v3-rejected-research-v1
$env:KIS_GPT_SHADOW_REJECTED_RESEARCH_ENABLED = 'true'

# Disable and roll back research activation
$env:KIS_GPT_SHADOW_REJECTED_RESEARCH_ENABLED = 'false'
```

Use the approved runtime configuration for an eventual activation. For rollback, set the same variable to `false` in that configuration and apply it in an approved maintenance window. Keep the request ledger so existing reservations, usage and observation history remain available. The workspace configuration uses the disabled default.

Sol may analyze one actual scheduled Top 5 candidate per scan after standard analysis. A candidate needs valid C V3 inputs, 30- and 60-minute horizons, a C V3 score of at least 60, and an existing strategy risk rejection. The worker orders candidates by descending score, runtime A rank, then symbol. The server allows up to three research reservations per KST trading day across accounts. That means zero to three extra physical requests per trading day and zero automatic retries. A configured `OPENAI_V2_MONTHLY_BUDGET_USD` applies to the shared V2 ledger, including research. Its default is unset. The ledger retains the estimated reservation when dispatch or billing is uncertain.

Research scores, the diagnostic blended score and selection status appear in `gpt_v2_research`. The ABC export includes `gpt_v2_research_reservation_day` and `gpt_v2_research_usage_json`. The usage summary reports logical reservations, confirmed physical requests, retries and unsettled reservations separately for the exported cohort. An unsettled reservation leaves physical dispatch unknown. The research export excludes these candidates from the passed entry funnel and preserves their legacy calculation in `legacy_entry_funnel_pass`. The diagnostic blended score stays in the research record. A research candidate retains its failed gate, has a null Shadow score and rank, and carries no execution authority. The C V3 entry minimum remains 65.

### December 2026 historical eligibility

The December 8–10 review exports provide 15 scheduled Top 5 observations per day. The table applies the research candidate rules to recorded evidence and selects at most one candidate per scan.

| KST date | C V3 unavailable | Below 60 | Standard gate passed | Research eligible | Selected | Skipped by daily cap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| December 8 | 11 | 3 | 0 | 1 | 1 | 0 |
| December 9 | 9 | 2 | 0 | 4 | 3 | 0 |
| December 10 | 9 | 3 | 0 | 3 | 2 | 0 |

The 29 unavailable scores had 24 historical warm-up failures and five current-session candle failures as their primary reasons. The eight research-eligible candidates had sufficient recorded critical input evidence. Two ranked below another eligible candidate in the same scan. The exports cannot establish whether prospective dispatch would have had live capacity, budget or enough time before the deadline. Six selections therefore represent a maximum of six additional requests in these scans. The broader baseline recorded 16 C V3 scores from 65 observations and zero Sol requests.
