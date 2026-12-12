from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from openai import NotFoundError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db.models import KisGptShadowObservation, KisGptShadowRequest, QuantABObservation
from app.scripts.check_kis_gpt_models import check_models
from app.scripts.compare_kis_gpt_models import compare_stored_prompt
from app.scripts.export_quant_abc_logs import read_rows, usage_comparisons, v2_comparisons
from app.services import kis_gpt_shadow_service
from app.services.kis_gpt_shadow_service import PROMPT_VERSION, SCORE_VERSION, WEIGHTS, StopLossGptAdvisor, schedule_snapshot
from app.services.kis_gpt_usage import (
    ShadowRequestError, read_pricing, reserve_request, token_cost, validate_v2_model,
)
from app.services.kis_stop_loss_aware_feature_service import (
    KST, MINUTE, build_features, completed_frames, minute_bars, timeframe_contexts,
)
from app.services.kis_watchlist_preview_service import KisPreviewGptAdvisor


DECISION = datetime(2026, 10, 29, 14, 30, 6, tzinfo=KST)


def _settings(**values):
    return get_settings().model_copy(update={"openai_api_key": "synthetic-key",
                                              "openai_v2_monthly_budget_usd": None, **values})


def _schedule(decision=DECISION):
    return schedule_snapshot({
        "id": 1, "effective_settings": {"exit": {
            "stop_loss_pct": -2, "take_profit_pct": 3,
            "stop_loss_enabled": True, "take_profit_enabled": True,
        }},
    }, decision, "14:30", {"effective_close": "15:30"}, user_scheduled=False)


def _bar(at, *, high=104, low=98, close=101, volume=10):
    return {"timestamp": at.isoformat(), "open": close, "high": high,
            "low": low, "close": close, "volume": volume}


def _provider_usage():
    return {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 200},
            "output_tokens": 500, "output_tokens_details": {"reasoning_tokens": 400}, "total_tokens": 1500}


def _judgment():
    return {"component_scores": dict.fromkeys(WEIGHTS, 72), "price_action_supported": True,
            "stop_loss_risk_level": "low", "corporate_event_risk_level": "unavailable"}


class FakeOpenAI:
    def __init__(self, *, output=None, available=True, **kwargs):
        self.config = kwargs
        self.models = SimpleNamespace(retrieve=self.retrieve)
        self.responses = SimpleNamespace(create=self.create)
        self.available = available
        self.calls = []
        self.output = output or {"short": _judgment(), "long": None, "confidence": .7,
                                 "gpt_reason_v2": "단기 반등 관찰. 장기 관측은 장 마감으로 제한됩니다."}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def retrieve(self, model):
        return SimpleNamespace(id=model if self.available else "another-model")

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.available:
            raise NotFoundError("private provider error",
                response=httpx.Response(404, request=httpx.Request("POST", "https://api.openai.com/v1/responses")),
                body={"code": "model_not_found"})
        return SimpleNamespace(output_text=json.dumps(self.output), model=kwargs["model"],
                               usage=_provider_usage(), service_tier="default")


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'usage.db').as_posix()}")
    for table in (KisGptShadowRequest, KisGptShadowObservation, QuantABObservation):
        table.__table__.create(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


def test_shadow_deadline_defaults_to_sixty_and_preserves_override(monkeypatch):
    monkeypatch.delenv("KIS_GPT_SHADOW_DEADLINE_SECONDS", raising=False)
    assert Settings(_env_file=None).kis_gpt_shadow_deadline_seconds == 60.0

    monkeypatch.setenv("KIS_GPT_SHADOW_DEADLINE_SECONDS", "25")
    assert Settings(_env_file=None).kis_gpt_shadow_deadline_seconds == 25.0


def test_model_defaults_reasoning_and_exact_project_probe():
    settings = _settings(openai_model="gpt-6-luna", openai_reasoning_effort="xhigh")
    assert settings.openai_v2_model == "gpt-6.2-sol"
    assert settings.openai_v2_reasoning_effort == "medium"
    fake = FakeOpenAI(output={"ok": True})
    report = check_models(settings, probe=True, client_factory=lambda **_: fake)
    assert report["status"] == "verified"
    assert [(row["model"], row["reasoning"]["effort"]) for row in fake.calls] == [
        ("gpt-6.2-sol", "medium"), ("gpt-6-luna", "xhigh"),
    ]
    assert check_models(settings, client_factory=lambda **_: FakeOpenAI(available=False))["models"]["v2"][
        "status"] == "openai_v2_exact_model_mismatch"
    with pytest.raises(ShadowRequestError, match="unsupported_reasoning_effort"):
        validate_v2_model("gpt-6.2-sol", "none")


def test_vwap_daily_atr_exact_prior_session_and_completed_bar_clock():
    opened = DECISION.replace(hour=9, minute=0, second=0)
    now = opened + 31 * MINUTE + timedelta(seconds=5)
    rows = [_bar(opened + i * MINUTE, volume=10) for i in range(31)]
    rows += [_bar(now.replace(second=0), high=999, close=999)]
    minute = minute_bars(rows, opened, now)
    frames = completed_frames(minute, opened)
    daily = [_bar(opened - 2 * timedelta(days=1), high=160, low=70, close=102),
             _bar(opened - timedelta(days=1), high=107, low=94, close=102)]
    features = build_features(minute=minute, frames=frames, daily=daily, entry=100,
                              entry_source="completed_minute", schedule=_schedule(now),
                              session_open=opened, decision=now)
    contexts = timeframe_contexts(minute=minute, frames=frames, daily=daily, features=features,
                                  item={}, entry=100, decision=now, opened=opened)
    assert contexts["session_context"]["session_vwap"] == pytest.approx(101)
    assert contexts["session_context"]["current_session_open"] == 101
    assert contexts["session_context"]["session_high"] == 104
    assert contexts["daily_context"]["previous_session_high"] == 107
    assert contexts["daily_context"]["historical_window_high"] == 160
    assert contexts["daily_context"]["atr_pct_of_entry"] == .13
    assert contexts["5m_context"]["atr_pct_of_entry"] == .06
    assert contexts["10m_context"]["latest_completed_candle_at"] == (opened + 30 * MINUTE).isoformat()
    assert contexts["30m_context"]["atr_pct_of_entry"] is None
    assert contexts["60m_context"]["status"] == "unavailable"
    stale_context = timeframe_contexts(minute=minute, frames=frames, daily=daily[:1], features=features,
                                       item={}, entry=100, decision=now, opened=opened)
    assert stale_context["daily_context"]["status"] == "stale"
    assert stale_context["daily_context"]["previous_session_close"] is None
    assert stale_context["daily_context"]["latest_completed_daily_close"] == 102


def test_structured_sol_usage_and_session_truncation(sessions):
    schedule = _schedule()
    assert schedule["remaining_regular_session_minutes"] == 59
    assert schedule["analysis_horizons"]["short"]["status"] == "available"
    assert schedule["analysis_horizons"]["long"]["status"] == "session_truncated"
    assert schedule["effective_stop_loss_pct"] == .02 and schedule["effective_take_profit_pct"] == .03
    fake = FakeOpenAI()
    advisor = StopLossGptAdvisor(_settings(), client_factory=lambda **_: fake)
    scores = advisor.analyze({"effective_schedule_snapshot": schedule, "features": {"price_action_support": True}},
                             10, sessions=sessions, request_key="test:005930:v2",
                             observation_key="test:005930", profile_id=1)
    assert scores["gpt_buy_score_short"] == 72
    assert scores["gpt_buy_score_long"] is None and scores["gpt_buy_score_v2"] is None
    assert scores["gpt_v2_confidence"] == .7
    usage = scores["gpt_v2_usage"]
    assert usage["estimated_cost_usd"] == pytest.approx(.00662)
    assert usage["reasoning_tokens"] == 400
    assert usage["prompt_version"] == PROMPT_VERSION and usage["scoring_version"] == SCORE_VERSION
    assert fake.calls[0]["text"]["format"]["strict"] is True
    assert fake.calls[0]["model"] == "gpt-6.2-sol"
    with sessions() as db:
        assert json.loads(db.get(KisGptShadowRequest, "test:005930:v2").usage_json) == usage


def test_model_failure_is_explicit_and_budget_admission_is_atomic(sessions):
    fake = FakeOpenAI(available=False)
    settings = _settings()
    advisor = StopLossGptAdvisor(settings, client_factory=lambda **_: fake)
    args = {"sessions": sessions, "request_key": "test:005930:v2",
            "observation_key": "test:005930", "profile_id": 1}
    with pytest.raises(ShadowRequestError, match="model_unavailable"):
        advisor.analyze({"effective_schedule_snapshot": _schedule(), "features": {}}, 2, **args)
    with sessions() as db:
        row = db.get(KisGptShadowRequest, args["request_key"])
        assert row.estimated_usd == 0
        assert "private provider error" not in row.usage_json

    def reserve(key):
        try:
            reserve_request(sessions, key=key, observation_key=key, profile_id=1,
                            month="2026-10", estimate=.02, limit=.03)
            return "admitted"
        except ShadowRequestError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, ("a", "b"))) == ["admitted", "shadow_budget_exceeded"]


def test_research_reservations_serialize_accounts_and_keep_uncertain_requests(sessions):
    from app.core.constants import REJECTED_RESEARCH_POLICY
    from app.services.kis_gpt_usage import settle_request

    day = "2026-12-09"

    def reserve(account, observation=None, *, slot="1110", limit=None, trade_day=day):
        key = f"{REJECTED_RESEARCH_POLICY}:{trade_day}:{account}:{slot}"
        try:
            reserve_request(sessions, key=key, observation_key=observation or f"run:{account}",
                            profile_id=account, month=trade_day[:7], estimate=.02, limit=limit,
                            research_day=trade_day)
        except ShadowRequestError as exc:
            return str(exc)
        return "admitted"

    assert reserve(1) == "admitted"
    key = f"{REJECTED_RESEARCH_POLICY}:{day}:1:1110"
    settle_request(sessions, key, {"status": "openai_v2_connection_unavailable", "request_count": 1,
                                  "retry_count": 0, "estimated_cost_usd": None})
    with sessions() as restarted:
        row = restarted.get(KisGptShadowRequest, key)
        assert row.reserved_usd == .02 and row.estimated_usd is None
        assert json.loads(row.usage_json)["request_count"] == 1
    assert reserve(1, "fresh-run:1") == "shadow_request_already_recorded"
    assert reserve(2, "run:1", slot="1120") == "shadow_request_already_recorded"
    assert reserve(2, limit=.03) == "shadow_budget_exceeded"
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(reserve, range(2, 7)))
    assert results.count("admitted") == 2
    assert results.count("rejected_research_daily_limit") == 3
    assert reserve(7, trade_day="2026-12-10") == "admitted"


def test_late_provider_response_keeps_usage_and_cannot_complete_analysis(sessions, monkeypatch):
    elapsed = 10.0
    monkeypatch.setattr(kis_gpt_shadow_service, "time", SimpleNamespace(perf_counter=lambda: elapsed))

    class LateOpenAI(FakeOpenAI):
        def create(self, **kwargs):
            nonlocal elapsed
            elapsed += 2.0
            return super().create(**kwargs)

    fake = LateOpenAI()
    advisor = StopLossGptAdvisor(_settings(), client_factory=lambda **_: fake)
    key = "test:005930:late"
    with pytest.raises(TimeoutError):
        advisor.analyze({"effective_schedule_snapshot": _schedule(), "features": {"price_action_support": True}}, 1,
                        sessions=sessions, request_key=key, observation_key="test:005930", profile_id=1)
    with sessions() as db:
        usage = json.loads(db.get(KisGptShadowRequest, key).usage_json)
        assert usage["status"] == "openai_v2_request_timeout"
        assert usage["output_tokens"] == 500
        assert usage["estimated_cost_usd"] > 0


def test_legacy_prompt_stays_daily_and_usage_rolls_up_without_reasoning_double_count():
    fake = FakeOpenAI(output={"ai_buy_score": 60, "ai_sell_score": 20, "confidence": .8, "action": "hold"})
    settings = _settings(openai_model="gpt-6-luna", openai_reasoning_effort="xhigh")
    advisor = KisPreviewGptAdvisor(settings=settings, client=fake)
    usage = {}
    advisor._call_openai(symbol="005930", name="", current_price=100, indicator_status="ok",
                         indicator_payload={"ema20": 99, "atr": 3}, market_session={}, reference_sources=[], usage=usage)
    sent = json.loads(fake.calls[0]["input"])
    assert sent["market_context"] == {} and sent["disclosure_context"]["warnings"] == ["not_requested"]
    assert sent["indicator_payload"] == {"ema20": 99, "atr": 3}
    assert fake.calls[0]["reasoning"] == {"effort": "xhigh"} and fake.calls[0]["model"] == "gpt-6-luna"
    assert usage["estimated_cost_usd"] == pytest.approx(.000332)
    assert token_cost(read_pricing(settings), "unknown", 1000, 0, 500) is None
    usage["status"] = "completed"
    totals = usage_comparisons([{"gpt_v1_usage_json": json.dumps(usage)}])
    monthly = next(iter(totals["monthly_kst"].values()))
    assert monthly["combined"]["requests"] == 1 and monthly["v1"]["request_latency"]["n"] == 1
    assert monthly["v2"]["estimated_cost_usd"] is None


def test_manual_compare_reuses_exact_prompt_and_exports_both_model_outcomes(sessions):
    observed = DECISION.replace(hour=11, minute=30, second=0)
    key = "paired:005930"
    evidence = {"effective_schedule_snapshot": _schedule(observed), "features": {"price_action_support": True}}
    analysis = {
        "gpt_v2_prompt_input": evidence, "gpt_v2_model": "gpt-6.2-sol", "gpt_v2_reasoning_effort": "medium",
        "prompt_version": "stop-loss-aware-ko-v2.1", "gpt_score_version": SCORE_VERSION,
        "gpt_buy_score_v2": 70, "c_v2_score": 77, "strict_match_eligible": True,
    }
    legacy_usage = {"model": "gpt-6-luna", "reasoning_effort": "xhigh", "request_count": 1}
    with sessions() as db:
        db.add(KisGptShadowObservation(observation_key=key, run_key="paired", profile_id=1,
                                       symbol="005930", decision_at=observed, status="completed",
                                       analysis_json=json.dumps(analysis)))
        db.add(QuantABObservation(observation_key=key, run_key="paired", trigger_source="test", symbol="005930",
                                  observed_at=observed, a_rank=1, a_gpt_buy_score=69, c_reversal_score=75,
                                  a_final_score=73.5,
                                  intraday_snapshot_metadata_json=json.dumps({"gpt_v1_usage": legacy_usage})))
        db.add(KisGptShadowRequest(request_key=f"{key}:v2", observation_key=key, profile_id=1,
                                   month_kst="2026-10", reserved_usd=.02, estimated_usd=.02,
                                   usage_json=json.dumps({
                                       "model": "gpt-6.2-sol", "reasoning_effort": "medium",
                                       "prompt_version": "stop-loss-aware-ko-v2.1", "scoring_version": SCORE_VERSION,
                                   })))
        db.commit()
    fake = FakeOpenAI(output={"short": _judgment(), "long": _judgment(), "confidence": .8,
                              "gpt_reason_v2": "같은 입력으로 비교함"})
    def advisor(settings, **kwargs):
        return StopLossGptAdvisor(settings, client_factory=lambda **_: fake, **kwargs)

    result = compare_stored_prompt(sessions, _settings(), key, advisor_factory=advisor)
    assert result["gpt_buy_score_v2"] == 72
    assert fake.calls[0]["model"] == "gpt-6-luna" and fake.calls[0]["reasoning"]["effort"] == "xhigh"
    sent = json.loads(fake.calls[0]["input"])
    assert {k: v for k, v in sent.items() if k != "component_weights"} == evidence
    with pytest.raises(ShadowRequestError, match="already_recorded"):
        compare_stored_prompt(sessions, _settings(), key, advisor_factory=advisor)
    assert len(fake.calls) == 1
    with sessions() as db:
        _, rows = read_rows(db.connection(), SimpleNamespace(
            trigger_source=None, from_date=None, to_date=None, a_rank_max=5, c_min_score=65, gpt_min_score=60,
            final_min_score=65, official_only=False, passed_only=False,
        ))
    assert rows[0]["gpt_v2_export_version"] == "pr144-v2"
    comparisons = v2_comparisons(rows, observed.date())["controlled_prompt_comparisons"]
    assert comparisons["scoring_method_same_model"]["mean_score_change"] == 3
    assert comparisons["model_and_effort_same_v2_prompt"]["mean_score_change"] == -2
