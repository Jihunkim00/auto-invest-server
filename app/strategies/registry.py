from dataclasses import asdict, dataclass
from typing import Literal


Stage = Literal["pattern_a_filter", "pattern_a_ranking", "pattern_c"]
Operator = Literal["gte", "lte", "gt", "lt"]
Timeframe = Literal["30m", "60m"]
OPERATORS = ("gte", "lte", "gt", "lt")
TIMEFRAMES = ("30m", "60m")
STAGES = ("pattern_a_filter", "pattern_a_ranking", "pattern_c")
ENGINE_VERSION = "strategy-research-v1"
LEGACY_ENGINE_VERSION = "legacy-preset-v1"


@dataclass(frozen=True)
class AnalysisBlock:
    id: str
    name_ko: str
    name_en: str
    description: str
    warm_up_bars: int
    unit: str
    period: int | None = None
    normalization: str | None = None
    comparison_minimum: float = 0
    comparison_maximum: float = 1e12
    version: int = 1

    def catalog_entry(self):
        period_schema = {} if self.period is None else {
            "period": {"type": "integer", "const": self.period, "default": self.period},
        }
        return {
            **asdict(self),
            "stages": STAGES,
            "parameter_schema": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "timeframe": {"type": "string", "enum": TIMEFRAMES, "default": "30m"},
                    **period_schema,
                },
            },
            "default_parameters": {
                "timeframe": "30m", **({} if self.period is None else {"period": self.period}),
            },
            "operators": OPERATORS,
            "timeframes": TIMEFRAMES,
            "required_inputs": ["completed_ohlcv"],
            "output_type": "number",
            "comparison_value_schema": {
                "type": "number", "minimum": self.comparison_minimum, "maximum": self.comparison_maximum,
            },
            "threshold_scoring": "100 if the comparison passes, otherwise 0",
            "missing_data": "unavailable",
            "provider_markets": [{"provider": "kis", "market": "KR"}],
            "execution_eligible": False,
            "limitations": "Verified prior-session continuous KRX bars only. Periods are fixed in version 1.",
        }


BLOCKS = {
    block.id: block for block in (
        AnalysisBlock("close", "종가", "Close", "Most recent completed bar close.", 1, "KRW"),
        AnalysisBlock("volume_ratio", "거래량 비율", "Volume ratio",
                      "Last volume divided by the mean of 20 bars including the last.", 20, "ratio", 20,
                      comparison_maximum=20),
        AnalysisBlock("momentum", "모멘텀", "Momentum",
                      "Close divided by the close five bars earlier, minus one.", 6, "fraction", 5,
                      comparison_minimum=-1),
        AnalysisBlock("rsi", "상대강도지수", "RSI",
                      "Simple rolling gain/loss RSI over 14 price changes.", 15, "points", 14, "100 - RSI",
                      comparison_maximum=100),
    )
}
