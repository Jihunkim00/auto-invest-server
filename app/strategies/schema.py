from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, ValidationError, field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.strategies.registry import BLOCKS, Operator, Timeframe


def valid_unicode(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("text must be valid Unicode") from exc
    return value


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120), AfterValidator(valid_unicode)]
Score = Annotated[float, Field(ge=0, le=100)]
ComparisonValue = Annotated[float, Field(ge=-1e12, le=1e12)]
TopN = Annotated[int, Field(ge=1, le=5)]
Prompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600), AfterValidator(valid_unicode)]
BoundedID = Annotated[int, Field(ge=1, le=2_147_483_647)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def invalid_field(model, path, value, message):
    raise ValidationError.from_exception_data(model.__class__.__name__, [{
        "type": PydanticCustomError("strategy_parameter", message), "loc": path, "input": value,
    }])


class BlockParameters(StrictModel):
    timeframe: Timeframe = "30m"
    period: PositiveInt | None = None


class BlockSelection(StrictModel):
    indicator: str
    parameters: BlockParameters = Field(default_factory=BlockParameters)

    @field_validator("indicator")
    @classmethod
    def registered_indicator(cls, value):
        if value not in BLOCKS:
            raise ValueError("unknown indicator")
        return value

    @model_validator(mode="after")
    def registered_parameters(self):
        period = BLOCKS[self.indicator].period
        if "period" in self.parameters.model_fields_set and self.parameters.period != period:
            message = "period is unsupported for this block" if period is None else f"period must be {period}"
            invalid_field(self, ("parameters", "period"), self.parameters.period, message)
        self.parameters.period = period
        return self

    def validate_comparison(self, field):
        block = BLOCKS[self.indicator]
        value = getattr(self, field)
        if not block.comparison_minimum <= value <= block.comparison_maximum:
            invalid_field(self, (field,), value, "comparison is outside the registered indicator range")
        return self


class IndicatorFilter(BlockSelection):
    operator: Operator
    value: ComparisonValue

    @model_validator(mode="after")
    def comparison_range(self):
        return self.validate_comparison("value")


class FilterGroup(StrictModel):
    logic: Literal["all", "any"] = "all"
    filters: list[IndicatorFilter] = Field(min_length=1, max_length=4)


class Ranking(BlockSelection):
    direction: Literal["asc", "desc"] = "desc"


class PatternA(StrictModel):
    groups: list[FilterGroup] = Field(default_factory=list, max_length=3)
    group_logic: Literal["all", "any"] = "all"
    ranking: Ranking
    top_n: TopN = 5


class ThresholdScore(BlockSelection):
    scoring_rule: Literal["threshold"]
    operator: Operator
    threshold: ComparisonValue
    weight: Score

    @model_validator(mode="after")
    def comparison_range(self):
        return self.validate_comparison("threshold")


class NormalizedScore(BlockSelection):
    scoring_rule: Literal["normalized_score"]
    weight: Score

    @model_validator(mode="after")
    def normalization_supported(self):
        if BLOCKS[self.indicator].normalization is None:
            invalid_field(self, ("indicator",), self.indicator, "normalized scoring is unsupported for this block")
        return self


def weight_total(weights):
    return sum(Decimal(str(weight)) for weight in weights)


class PatternC(StrictModel):
    scoring_blocks: list[Annotated[ThresholdScore | NormalizedScore, Field(discriminator="scoring_rule")]] = Field(
        min_length=1, max_length=8,
    )

    @model_validator(mode="after")
    def total_weight(self):
        if weight_total(block.weight for block in self.scoring_blocks) != 100:
            invalid_field(self, ("scoring_blocks",), None, "weights must sum to 100")
        return self


class GptDisabled(StrictModel):
    enabled: Literal[False] = False


class GptEnabled(StrictModel):
    enabled: Literal[True]
    model_key: Literal["luna", "sol"]
    analysis_config: Literal["research_score_v1"] = "research_score_v1"
    custom_prompt: Prompt | None = None


class FinalScore(StrictModel):
    quant_weight: Annotated[float, Field(gt=0, le=100)]
    gpt_weight: Score
    minimum: Annotated[float, Field(ge=65, le=100)]

    @model_validator(mode="after")
    def total_weight(self):
        if weight_total((self.quant_weight, self.gpt_weight)) != 100:
            invalid_field(self, ("gpt_weight",), self.gpt_weight, "quant and GPT weights must sum to 100")
        return self


class StrategyConfiguration(StrictModel):
    schema_version: Literal[1] = 1
    name: Name
    pattern_a: PatternA
    pattern_c: PatternC
    gpt_analysis: Annotated[GptDisabled | GptEnabled, Field(discriminator="enabled")]
    final_score: FinalScore

    def block_selections(self) -> list[BlockSelection]:
        return [
            self.pattern_a.ranking, *self.pattern_c.scoring_blocks,
            *(condition for group in self.pattern_a.groups for condition in group.filters),
        ]

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer_schema_version(cls, value):
        if type(value) is not int:
            raise ValueError("schema version must be an integer")
        return value

    @field_validator("gpt_analysis", mode="before")
    @classmethod
    def boolean_gpt_enabled(cls, value):
        if isinstance(value, dict) and "enabled" in value and type(value["enabled"]) is not bool:
            raise ValidationError.from_exception_data(cls.__name__, [{
                "type": PydanticCustomError("strategy_parameter", "enabled must be a boolean"),
                "loc": ("enabled",), "input": value["enabled"],
            }])
        return value

    @model_validator(mode="after")
    def gpt_weight_matches_mode(self):
        if self.gpt_analysis.enabled != (self.final_score.gpt_weight > 0):
            invalid_field(
                self, ("final_score", "gpt_weight"), self.final_score.gpt_weight,
                "GPT requires positive weight. Disabled GPT requires quant weight 100 and GPT weight 0.",
            )
        return self


class VersionWrite(StrictModel):
    expected_version: BoundedID
    configuration: StrategyConfiguration


class ArchiveWrite(StrictModel):
    expected_version: BoundedID


class RestoreWrite(ArchiveWrite):
    source_version: BoundedID


class CloneWrite(StrictModel):
    name: Name


class PinWrite(StrictModel):
    strategy_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
    strategy_version: BoundedID
    expected_revision: Annotated[int, Field(ge=0, le=2_147_483_647)]


class PreviewWrite(StrictModel):
    strategy_version: BoundedID
    profile_id: BoundedID
    snapshot_id: BoundedID | None = None
    reuse_preview_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")] | None = None

    @model_validator(mode="after")
    def single_source(self):
        if self.snapshot_id is not None and self.reuse_preview_id is not None:
            invalid_field(self, ("reuse_preview_id",), self.reuse_preview_id, "choose one input source")
        return self
