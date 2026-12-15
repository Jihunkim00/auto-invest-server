from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from app.strategies.schema import StrictModel


Price = Annotated[float, Field(gt=0, le=1e12)]
Volume = Annotated[float, Field(ge=0, le=1e12)]
GateState = Literal["passed", "failed", "unavailable", "not_evaluated"]


class FrozenBar(StrictModel):
    timestamp: AwareDatetime
    completed_at: AwareDatetime
    available_at: AwareDatetime
    open: Price
    high: Price
    low: Price
    close: Price
    volume: Volume


class FrozenCandidate(StrictModel):
    symbol: str
    board: str
    exclusion_reason: str | None = None
    bars: dict[str, list[FrozenBar]]


class Gate(StrictModel):
    id: str
    state: GateState
    reason: str | None = None


class FrozenInput(StrictModel):
    input_schema_version: Literal[1] = 1
    profile_id: int
    account_scope: str
    account_binding_hash: str
    provider: str
    market: str
    environment: str
    source: str
    source_snapshot_id: int
    source_run_id: int
    scheduler_slot: str
    decision_at: AwareDatetime
    price_adjustment: str
    effective_entry_policy_ref: str
    effective_exit_policy_ref: str
    effective_entry_minimum: float
    mandatory_gates: list[Gate]
    source_candidate_count: int
    candidates: list[FrozenCandidate]


class BlockResult(StrictModel):
    block_id: str
    block_version: int
    timeframe: str
    period: int | None
    indicator_value: float | None
    score: float | None = None
    weight: float | None = None
    weighted_contribution: float | None = None
    data_quality: Literal["available", "unavailable"]
    available_bars: int
    required_bars: int
    missing_input: bool
    reason: str


class Observation(StrictModel):
    observation_schema_version: Literal[1] = 1
    observation_key: str
    strategy_id: str
    strategy_version: int
    profile_id: int
    account_scope: str
    provider: str
    market: str
    environment: str
    symbol: str
    scheduler_slot: str
    input_snapshot_hash: str
    decision_at: AwareDatetime
    reference_price: float | None
    reference_price_provenance: dict | None
    block_versions: dict[str, int | str]
    model_and_prompt: dict | None
    pattern_a_rank: int | None = None
    pattern_a_selected: bool = False
    filters: list[list[BlockResult]] = Field(default_factory=list)
    ranking: BlockResult | None = None
    scoring_blocks: list[BlockResult] = Field(default_factory=list)
    quant_score: float | None = None
    gpt_score: float | None = None
    gpt_status: str = "not_run"
    gpt_reason: str | None = None
    final_score: float | None = None
    final_rank: int | None = None
    strategy_gates: list[Gate] = Field(default_factory=list)
    mandatory_gates: list[Gate]
    research_eligible: bool = False
    execution_authority: Literal["none"] = "none"
    effective_entry_policy_ref: str
    effective_exit_policy_ref: str
    data_quality: Literal["complete", "insufficient", "not_required"] = "not_required"
    decision: Literal["hold", "research_candidate", "unavailable"] = "hold"
    result_type: Literal["hypothetical", "actual"] = "hypothetical"
