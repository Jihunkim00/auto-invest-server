"""Check the configured OpenAI model IDs, with an optional synthetic Responses probe."""
from __future__ import annotations

import argparse
import json
from time import perf_counter

from openai import APIError, OpenAI

from app.config import get_settings
from app.services.kis_gpt_usage import (
    ShadowRequestError, provider_error, public_model_configuration, read_pricing, usage_record, validate_v2_model,
)


def check_models(settings, *, probe=False, client_factory=OpenAI):
    config = public_model_configuration(settings)
    if not settings.openai_api_key:
        return {"status": "openai_not_configured", "configuration": config, "models": {}}
    result = {}
    with client_factory(api_key=settings.openai_api_key, base_url="https://api.openai.com/v1",
                        timeout=15, max_retries=0) as client:
        for variant in ("v2", "v1"):
            model, effort = config[f"{variant}_model"], config[f"{variant}_reasoning_effort"]
            try:
                validate_v2_model(model, effort)
                if client.models.retrieve(model).id != model:
                    raise ShadowRequestError("openai_v2_exact_model_mismatch")
                result[variant] = {"status": "exact_model_access_verified", "model": model, "reasoning_effort": effort}
                if probe:
                    begin = perf_counter()
                    response = client.responses.create(
                        model=model, reasoning={"effort": effort},
                        input='Return a JSON object with "ok" set to true.',
                        text={"format": {"type": "json_schema", "name": "validation", "strict": True,
                            "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                       "required": ["ok"], "additionalProperties": False}}},
                        max_output_tokens=1024, store=False, service_tier="default",
                    )
                    if json.loads(response.output_text) != {"ok": True}:
                        raise ShadowRequestError("openai_v2_invalid_structured_output")
                    result[variant] = usage_record(
                        model=model, effort=effort, pricing=read_pricing(settings),
                        prompt_version="synthetic-structured-probe-v1", scoring_version=None,
                        started=begin, response=response, status="synthetic_probe_verified",
                        experiment="model_capability_probe",
                    )
            except ShadowRequestError as exc:
                result[variant] = {"status": str(exc), "model": model, "reasoning_effort": effort}
            except APIError as exc:
                result[variant] = {"status": provider_error(exc), "model": model, "reasoning_effort": effort}
            except (TypeError, ValueError):
                result[variant] = {"status": "openai_v2_invalid_structured_output", "model": model, "reasoning_effort": effort}
    expected = "synthetic_probe_verified" if probe else "exact_model_access_verified"
    return {"status": "verified" if all(item["status"] == expected for item in result.values())
            else "verification_failed", "configuration": config, "models": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="Send one small billable synthetic request per configured model")
    result = check_models(get_settings(), probe=parser.parse_args().probe)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
