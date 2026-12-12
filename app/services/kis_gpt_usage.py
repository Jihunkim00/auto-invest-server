from __future__ import annotations

import json
import math
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from time import perf_counter
from zoneinfo import ZoneInfo

from openai import APIConnectionError, APIStatusError, APITimeoutError
from sqlalchemy import func, select, text

from app.config import get_settings
from app.core.constants import REJECTED_RESEARCH_POLICY
from app.db.models import KisGptShadowRequest

KST = ZoneInfo("Asia/Seoul")
V1_PROMPT_VERSION = "kis-preview-daily-v1"
V1_SCORE_VERSION = "kis-legacy-gpt-v1"
REJECTED_RESEARCH_DAILY_LIMIT = 3
EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})
CATALOG_EFFORTS = {
    "gpt-6.2-sol": frozenset({"low", "medium", "high", "xhigh", "max"}),
    "gpt-6-luna": frozenset({"none", "low", "medium", "high", "xhigh", "max"}),
}


class ShadowRequestError(ValueError):
    """A safe reason code suitable for observations and operator display."""


def safe_model(value):
    return value if isinstance(value, str) and re.fullmatch(r"(?:gpt|o[1-9]|ft:gpt)[a-zA-Z0-9_.:-]{0,120}", value) else None


def validate_v2_model(model, effort):
    if not safe_model(model):
        raise ShadowRequestError("openai_v2_invalid_model_identifier")
    if effort not in CATALOG_EFFORTS.get(model, EFFORTS):
        raise ShadowRequestError("openai_v2_unsupported_reasoning_effort")


def provider_error(exc):
    if isinstance(exc, APITimeoutError):
        return "openai_v2_request_timeout"
    if isinstance(exc, APIConnectionError):
        return "openai_v2_connection_unavailable"
    if isinstance(exc, APIStatusError):
        code = getattr(exc, "code", None)
        if code in {"model_not_found", "model_not_available"} or exc.status_code == 404:
            return "openai_v2_model_unavailable"
        if exc.status_code in (401, 403):
            return "openai_v2_access_denied"
        if code in {"invalid_value", "unsupported_value", "unsupported_parameter"}:
            param = str(getattr(exc, "param", ""))
            if param.startswith("reasoning"):
                return "openai_v2_unsupported_reasoning_effort"
            if param.startswith("text.format") or param.startswith("response_format"):
                return "openai_v2_structured_output_unsupported"
        if exc.status_code == 400:
            return "openai_v2_request_configuration_rejected"
        if exc.status_code == 429:
            return "openai_v2_capacity_or_quota"
    return "openai_v2_request_failed"


def read_pricing(settings):
    path = getattr(settings, "openai_analysis_pricing_path", "config/openai_analysis_pricing.json")
    return _pricing_from_file(path)


@lru_cache(maxsize=8)
def _pricing_from_file(path):
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8"))
        maximum = table["maximum_input_tokens"]
        rates = table["usd_per_million_tokens"]
        if not isinstance(table["version"], str) or type(maximum) is not int or maximum <= 0:
            return {}
        for rate in rates.values():
            if any(type(rate[key]) not in (int, float) or not math.isfinite(rate[key]) or rate[key] < 0
                   for key in ("input", "cached_input", "output")):
                return {}
            if rate["cached_input"] > rate["input"]:
                return {}
        return table
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def token_cost(pricing, model, input_tokens, cached_tokens, output_tokens):
    rates = pricing.get("usd_per_million_tokens", {}).get(model)
    if not rates or input_tokens is None or output_tokens is None or input_tokens > pricing["maximum_input_tokens"]:
        return None
    cached = min(input_tokens, cached_tokens or 0)
    return round(((input_tokens - cached) * rates["input"] + cached * rates["cached_input"]
                  + output_tokens * rates["output"]) / 1_000_000, 9)


def _field(value, key):
    return value.get(key) if isinstance(value, dict) else getattr(value, key, None)


def _token(value, key):
    v = _field(value, key)
    return v if type(v) is int and v >= 0 else None


def usage_record(*, model, effort, prompt_version, scoring_version, pricing, response=None,
                 started=None, requested_at=None, status, experiment):
    usage = _field(response, "usage")
    provider_model = safe_model(_field(response, "model"))
    input_tokens = _token(usage, "input_tokens")
    cached = _token(_field(usage, "input_tokens_details"), "cached_tokens")
    output_tokens = _token(usage, "output_tokens")
    tier = _field(response, "service_tier")
    # The table prices standard synchronous text requests.
    cost = token_cost(pricing, provider_model or safe_model(model), input_tokens, cached, output_tokens) if (
        tier in (None, "default", "standard")
    ) else None
    return {
        "model": safe_model(model), "provider_model": provider_model,
        "reasoning_effort": effort if effort in EFFORTS else None,
        "prompt_version": prompt_version, "scoring_version": scoring_version, "experiment": experiment,
        "status": status, "input_tokens": input_tokens, "cached_input_tokens": cached,
        "output_tokens": output_tokens,
        "reasoning_tokens": _token(_field(usage, "output_tokens_details"), "reasoning_tokens"),
        "total_tokens": _token(usage, "total_tokens"),
        "estimated_cost_usd": cost, "pricing_version": pricing.get("version") if cost is not None else None,
        "billing_basis": "estimated_standard_text" if cost is not None else None,
        "request_latency_ms": round((perf_counter() - started) * 1000, 2) if started is not None else None,
        "retry_count": 0, "request_count": int(started is not None),
        "requested_at": requested_at.isoformat() if requested_at else None,
    }


def budget_limit(settings):
    limit = settings.openai_v2_monthly_budget_usd
    if limit is not None and (not math.isfinite(limit) or limit < 0):
        raise ShadowRequestError("openai_v2_invalid_monthly_budget")
    return limit


def public_model_configuration(settings):
    try:
        validate_v2_model(settings.openai_v2_model, settings.openai_v2_reasoning_effort)
        budget = budget_limit(settings)
        state = "configured" if settings.openai_api_key else "openai_not_configured"
    except ShadowRequestError as exc:
        budget, state = None, str(exc)
    return {
        "v1_model": safe_model(settings.openai_model), "v2_model": safe_model(settings.openai_v2_model),
        "v1_reasoning_effort": settings.openai_reasoning_effort if settings.openai_reasoning_effort in EFFORTS else None,
        "v2_reasoning_effort": settings.openai_v2_reasoning_effort if settings.openai_v2_reasoning_effort in EFFORTS else None,
        "v2_configuration_status": state, "monthly_budget_usd": budget,
    }


def reserve_request(sessions, *, key, observation_key, profile_id, month, estimate, limit, research_day=None):
    table = KisGptShadowRequest
    daily_prefix = f"{REJECTED_RESEARCH_POLICY}:{research_day}:" if research_day is not None else None
    if daily_prefix and not key.startswith(daily_prefix):
        raise ShadowRequestError("rejected_research_invalid_scan_key")
    with sessions() as db:
        if limit is not None and estimate is None:
            raise ShadowRequestError("shadow_budget_pricing_unavailable")
        if limit is not None or research_day is not None:
            if db.get_bind().dialect.name != "sqlite":
                raise ShadowRequestError("shadow_budget_storage_unsupported")
            # Serialize check + reservation across processes. No API call is
            # made while the transaction is open.
            db.execute(text("BEGIN IMMEDIATE"))
        if db.get(table, key) is not None:
            raise ShadowRequestError("shadow_request_already_recorded")
        if research_day is not None:
            research = table.request_key.startswith(f"{REJECTED_RESEARCH_POLICY}:")
            if db.scalar(select(table.request_key).where(
                    research, table.observation_key == observation_key).limit(1)) is not None:
                raise ShadowRequestError("shadow_request_already_recorded")
            daily = table.request_key.startswith(daily_prefix)
            if db.scalar(select(func.count()).select_from(table).where(daily)) >= REJECTED_RESEARCH_DAILY_LIMIT:
                raise ShadowRequestError("rejected_research_daily_limit")
        if limit is not None:
            spend = db.scalar(select(func.coalesce(func.sum(func.coalesce(
                table.estimated_usd, table.reserved_usd,
            )), 0.0)).where(table.month_kst == month))
            if spend + estimate > limit + 1e-12:
                raise ShadowRequestError("shadow_budget_exceeded")
        db.add(table(request_key=key, observation_key=observation_key, profile_id=profile_id,
                     month_kst=month, reserved_usd=estimate or 0.0))
        db.commit()


def settle_request(sessions, key, usage, *, comparison=None, known_unbilled=False):
    with sessions() as db:
        row = db.get(KisGptShadowRequest, key)
        if row is None:
            return
        row.usage_json = json.dumps(usage, allow_nan=False)
        row.estimated_usd = 0.0 if known_unbilled else usage.get("estimated_cost_usd")
        if comparison is not None:
            row.comparison_json = json.dumps(comparison, ensure_ascii=False, allow_nan=False)
        db.commit()


def monthly_profile_estimate(db, profile_id, now=None):
    month = (now or datetime.now(KST)).strftime("%Y-%m")
    result = db.execute(select(func.sum(KisGptShadowRequest.estimated_usd), func.count(KisGptShadowRequest.request_key))
                        .where(KisGptShadowRequest.profile_id == profile_id,
                               KisGptShadowRequest.month_kst == month)).one()
    try:
        limit = budget_limit(get_settings())
    except ShadowRequestError:
        limit = None
    return {"month_kst": month, "monthly_estimated_v2_usd": result[0],
            "monthly_v2_request_records": result[1], "monthly_budget_usd": limit,
            "estimate_scope": "profile", "budget_scope": "application"}
