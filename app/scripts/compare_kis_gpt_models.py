"""Run one opt-in comparison using an already stored V2 prompt."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db.models import KisGptShadowObservation, QuantABObservation
from app.services.kis_gpt_shadow_service import METHOD_EXPERIMENT, SCORE_VERSION, SYSTEM_PROMPTS, StopLossGptAdvisor
from app.services.kis_gpt_usage import ShadowRequestError


def compare_stored_prompt(sessions, settings, observation_key, *, advisor_factory=StopLossGptAdvisor):
    with sessions() as db:
        shadow = db.get(KisGptShadowObservation, observation_key)
        legacy = db.query(QuantABObservation).filter_by(observation_key=observation_key).one_or_none()
        if shadow is None or legacy is None:
            raise ShadowRequestError("matched_observation_unavailable")
        analysis = json.loads(shadow.analysis_json)
        usage = json.loads(legacy.intraday_snapshot_metadata_json or "{}").get("gpt_v1_usage") or {}
        evidence = analysis.get("gpt_v2_prompt_input")
        prompt_version = analysis.get("prompt_version")
        if not evidence or prompt_version not in SYSTEM_PROMPTS or analysis.get("gpt_score_version") != SCORE_VERSION:
            raise ShadowRequestError("matching_v2_prompt_version_unavailable")
        if not usage.get("model") or not usage.get("reasoning_effort") or legacy.a_gpt_buy_score is None:
            raise ShadowRequestError("legacy_model_evidence_unavailable")
        if analysis.get("gpt_buy_score_v2") is None:
            raise ShadowRequestError("original_v2_score_unavailable")
        if (usage["model"], usage["reasoning_effort"]) == (
            analysis.get("gpt_v2_model"), analysis.get("gpt_v2_reasoning_effort"),
        ):
            raise ShadowRequestError("comparison_model_configuration_identical")
        profile_id = shadow.profile_id
    advisor = advisor_factory(settings, model=usage["model"], effort=usage["reasoning_effort"],
                              experiment=METHOD_EXPERIMENT, prompt_version=prompt_version)
    return advisor.analyze(evidence, min(120.0, max(1.0, settings.kis_gpt_shadow_deadline_seconds)),
                           sessions=sessions, request_key=f"{observation_key}:method-v1", observation_key=observation_key,
                           profile_id=profile_id, comparison=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--observation-key", required=True)
    parser.add_argument("--run-billable-comparison", action="store_true", required=True)
    args = parser.parse_args()
    path = args.database.resolve()
    if not path.is_file():
        parser.error("Select an existing SQLite observation database.")
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    try:
        result = compare_stored_prompt(sessionmaker(bind=engine), get_settings(), args.observation_key)
        print(json.dumps({"observation_key": args.observation_key, "usage": result["gpt_v2_usage"]}, ensure_ascii=True))
        return 0
    except ShadowRequestError as exc:
        print(json.dumps({"status": str(exc)}))
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
