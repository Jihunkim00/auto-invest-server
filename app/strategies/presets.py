from dataclasses import dataclass

from app.core.constants import A_TOP5_C_MIN_SCORE, A_TOP5_GPT_MIN_BUY_SCORE, AI_WEIGHT, QUANT_WEIGHT
from app.services.kis_gpt_shadow_service import (
    PROMPT_VERSION, SCORE_VERSION, WEIGHTS as GPT_V2_WEIGHTS, StopLossGptAdvisor,
)
from app.services.kis_gpt_usage import V1_PROMPT_VERSION, V1_SCORE_VERSION
from app.services.kis_watchlist_preview_service import FINAL_ENTRY_MIN_SCORE, KisWatchlistPreviewService
from app.services.reversal_quant_service import WEIGHTS as C_V1_WEIGHTS, ReversalQuantService
from app.services.reversal_quant_v3_service import FORMULA_VERSION, WEIGHTS as C_V3_WEIGHTS, ReversalQuantV3Service
from app.strategies.gpt import configured_models


@dataclass(frozen=True)
class LegacyPreset:
    id: str
    name: str
    pattern_c: type
    gpt_adapter: type
    c_version: str
    c_weights: dict
    gpt_version: str
    gpt_prompt_version: str
    model_key: str
    authority: str

    def describe(self, settings):
        return {
            "preset_id": self.id, "name": self.name, "schema_version": 1, "strategy_version": 1,
            "read_only": True, "execution_authority": self.authority,
            "pattern_a": {"formula_version": "legacy-pattern-a-v1", "top_n": 5,
                          "implementation": "KisWatchlistPreviewService._rank_quant_candidates"},
            "pattern_c": {"formula_version": self.c_version, "weights": dict(self.c_weights),
                          "implementation": self.pattern_c.__name__, "minimum": A_TOP5_C_MIN_SCORE},
            "gpt_analysis": {"score_version": self.gpt_version, "prompt_version": self.gpt_prompt_version,
                             "implementation": self.gpt_adapter.__name__, "model_key": self.model_key,
                             **configured_models(settings)[self.model_key], "minimum": A_TOP5_GPT_MIN_BUY_SCORE,
                             **({"weights": dict(GPT_V2_WEIGHTS)} if self.model_key == "sol" else {})},
            "final_score": {"quant_weight": QUANT_WEIGHT * 100, "gpt_weight": AI_WEIGHT * 100,
                            "minimum": FINAL_ENTRY_MIN_SCORE},
            "gate_source": "existing_production_pipeline" if self.model_key == "luna" else "existing_shadow_pipeline",
            "preview_availability": "legacy_pipeline_inputs_unavailable",
        }


PRESETS = {
    preset.id: preset for preset in (
        LegacyPreset("production-a-c-v1-gpt-v1", "Pattern A / C V1 / GPT V1",
                     ReversalQuantService, KisWatchlistPreviewService, "c-15m30m-v1", C_V1_WEIGHTS,
                     V1_SCORE_VERSION, V1_PROMPT_VERSION, "luna", "existing_production_gates"),
        LegacyPreset("research-a-c-v3-gpt-v2", "Pattern A / C V3 / GPT V2",
                     ReversalQuantV3Service, StopLossGptAdvisor, FORMULA_VERSION, C_V3_WEIGHTS,
                     SCORE_VERSION, PROMPT_VERSION, "sol", "none"),
    )
}
