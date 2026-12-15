from datetime import timedelta
from operator import ge, gt, le, lt

from app.services.technical_indicator_service import TechnicalIndicatorService
from app.strategies.gpt import research_judgment
from app.strategies.observation import BlockResult, Gate, Observation
from app.strategies.registry import BLOCKS, TIMEFRAMES
from app.strategies.schema import ThresholdScore
from app.strategies.serialization import content_hash, utc


COMPARISONS = {"gte": ge, "gt": gt, "lte": le, "lt": lt}
MAX_HISTORY_BARS = max(block.warm_up_bars for block in BLOCKS.values())


def causal_bars(bars, timeframe, decision):
    span = timedelta(minutes=int(timeframe[:-1]))
    by_time = {}
    for bar in bars:
        start, end, available = bar.timestamp, bar.completed_at, bar.available_at
        if end != start + span or not end <= available <= decision:
            continue
        if bar.low > min(bar.open, bar.close) or bar.high < max(bar.open, bar.close):
            return []
        if start in by_time and bar != by_time[start]:
            return []
        by_time[start] = bar
    ordered = sorted(by_time.values(), key=lambda bar: bar.timestamp)
    if any(left.completed_at > right.timestamp for left, right in zip(ordered, ordered[1:])):
        return []
    return ordered[-MAX_HISTORY_BARS:]


def _gate(gate_id, passed, reason=None):
    state = "unavailable" if passed is None else "passed" if passed else "failed"
    return Gate(id=gate_id, state=state, reason=reason)


def _block(selector, values, bars):
    block = BLOCKS[selector.indicator]
    timeframe = selector.parameters.timeframe
    count = len(bars[timeframe])
    value = values[timeframe].get(block.id) if count >= block.warm_up_bars else None
    return BlockResult(
        block_id=block.id, block_version=block.version, timeframe=timeframe, period=selector.parameters.period,
        indicator_value=value, data_quality="available" if value is not None else "unavailable",
        available_bars=count, required_bars=block.warm_up_bars, missing_input=value is None,
        reason=("insufficient_history" if count < block.warm_up_bars else
                "indicator_unavailable" if value is None else "available"),
    )


def _screen(config, result, values, bars):
    group_passes = []
    missing = False
    for group in config.groups:
        outcomes = []
        blocks = []
        for condition in group.filters:
            block = _block(condition, values, bars)
            if block.missing_input:
                missing = True
            else:
                passes = COMPARISONS[condition.operator](block.indicator_value, condition.value)
                outcomes.append(passes)
                block.reason = "filter_passed" if passes else "filter_failed"
            blocks.append(block)
        result.filters.append(blocks)
        group_passes.append(all(outcomes) if group.logic == "all" else any(outcomes))
    result.ranking = _block(config.ranking, values, bars)
    passes = not group_passes or (all(group_passes) if config.group_logic == "all" else any(group_passes))
    result.strategy_gates.append(_gate("pattern_a_filters", None if missing else passes))
    result.strategy_gates.append(_gate(
        "pattern_a_ranking_data", None if result.ranking.missing_input else True, result.ranking.reason,
    ))
    unavailable = missing or result.ranking.missing_input
    if unavailable:
        result.decision, result.data_quality = "unavailable", "insufficient"
    return passes and not unavailable


def _score(config, result, values, bars):
    for selector in config.scoring_blocks:
        block = _block(selector, values, bars)
        block.weight = selector.weight
        if not block.missing_input:
            if isinstance(selector, ThresholdScore):
                passed = COMPARISONS[selector.operator](block.indicator_value, selector.threshold)
                block.score = 100.0 if passed else 0.0
                block.reason = "threshold_met" if passed else "threshold_not_met"
            else:
                block.score = 100.0 - block.indicator_value
                block.reason = "inverse_rsi"
            block.weighted_contribution = round(block.score * selector.weight / 100.0, 8)
        result.scoring_blocks.append(block)
    if any(block.missing_input for block in result.scoring_blocks):
        return None
    return round(sum(block.weighted_contribution for block in result.scoring_blocks), 2)


def _finalize(config, result, source, transport):
    if result.quant_score is None or result.reference_price is None:
        result.decision, result.data_quality = "unavailable", "insufficient"
        return
    if config.gpt_analysis.enabled:
        gpt, result.gpt_status = research_judgment(
            transport, result.model_and_prompt, config.gpt_analysis.custom_prompt,
            {
                "symbol": result.symbol, "market": source.market, "decision_at": result.decision_at.isoformat(),
                "reference_price": result.reference_price, "reference": result.reference_price_provenance,
                "quant_score": result.quant_score,
                "blocks": [block.model_dump() for block in result.scoring_blocks],
            },
        )
        if gpt is None:
            result.strategy_gates.append(_gate("gpt_evidence", None, result.gpt_status))
            result.decision, result.data_quality = "unavailable", "insufficient"
            return
        result.gpt_score, result.gpt_reason = gpt.score, gpt.reason
        result.strategy_gates.append(_gate("gpt_evidence", True))
    else:
        result.gpt_status = "disabled"
    score = config.final_score
    result.final_score = round(
        (result.quant_score * score.quant_weight + (result.gpt_score or 0) * score.gpt_weight) / 100, 2,
    )
    result.data_quality = "complete"
    meets_strategy = result.final_score >= score.minimum
    meets_server_floor = result.final_score >= source.effective_entry_minimum
    result.strategy_gates.append(_gate("strategy_final_minimum", meets_strategy))
    result.mandatory_gates.append(_gate("server_final_minimum", meets_server_floor))
    result.research_eligible = meets_strategy and all(
        gate.state == "passed" for gate in result.mandatory_gates
        if gate.id not in {"execution_authority", "live_risk_and_order_checks"}
    )
    if result.research_eligible:
        result.decision = "research_candidate"


def evaluate(version, config, source, input_hash, *, preview_id, transport=None):
    metadata = version["version_metadata"]
    results = []
    ranked = []
    measurements = {}
    timeframes = {selector.parameters.timeframe for selector in config.block_selections()} if config else set()

    for candidate in source.candidates:
        bars = {frame: causal_bars(candidate.bars.get(frame, []), frame, source.decision_at) for frame in TIMEFRAMES}
        reference = bars["30m"][-1] if bars["30m"] else None
        result = Observation(
            observation_key=content_hash({"preview_id": preview_id, "symbol": candidate.symbol}),
            strategy_id=version["strategy_id"], strategy_version=version["strategy_version"],
            profile_id=source.profile_id, account_scope=source.account_scope, provider=source.provider,
            market=source.market, environment=source.environment, symbol=candidate.symbol,
            scheduler_slot=source.scheduler_slot, input_snapshot_hash=input_hash, decision_at=source.decision_at,
            reference_price=reference.close if reference else None,
            reference_price_provenance={
                "source": source.source, "timeframe": "30m", "price_adjustment": source.price_adjustment,
                "completed_at": utc(reference.completed_at).isoformat(),
                "verified_by": utc(reference.available_at).isoformat(),
            } if reference else None,
            block_versions=metadata["block_versions"], model_and_prompt=metadata["gpt"],
            mandatory_gates=[
                *source.mandatory_gates,
                _gate("authorized_universe", candidate.exclusion_reason is None, candidate.exclusion_reason),
                _gate("reference_price", True if reference else None, None if reference else "missing_completed_30m_bar"),
                Gate(id="live_risk_and_order_checks", state="not_evaluated", reason="research_only"),
                _gate("execution_authority", False, "research_only"),
            ],
            effective_entry_policy_ref=source.effective_entry_policy_ref, effective_exit_policy_ref=source.effective_exit_policy_ref,
        )
        results.append(result)
        if config is None:
            result.strategy_gates.append(_gate("legacy_adapter_inputs", None, "legacy_pipeline_inputs_unavailable"))
            result.decision, result.data_quality = "unavailable", "insufficient"
        elif candidate.exclusion_reason is None:
            values = {frame: TechnicalIndicatorService().calculate(
                [bar.model_dump(mode="json") for bar in bars[frame]]
            )["indicator_payload"] for frame in timeframes}
            if _screen(config.pattern_a, result, values, bars):
                measurements[result.symbol] = (values, bars)
                ranked.append(result)

    if config is not None:
        direction = -1 if config.pattern_a.ranking.direction == "desc" else 1
        ranked.sort(key=lambda item: (direction * item.ranking.indicator_value, item.symbol))
        for rank, result in enumerate(ranked, 1):
            result.pattern_a_rank = rank
            result.pattern_a_selected = rank <= config.pattern_a.top_n
            result.strategy_gates.append(_gate("pattern_a_top_n", result.pattern_a_selected))
            if result.pattern_a_selected:
                result.quant_score = _score(config.pattern_c, result, *measurements[result.symbol])
                result.strategy_gates.append(_gate("pattern_c_evidence", True if result.quant_score is not None else None))
                _finalize(config, result, source, transport)

    finalists = sorted(
        (item for item in results if item.research_eligible), key=lambda item: (-item.final_score, item.pattern_a_rank),
    )
    for rank, result in enumerate(finalists, 1):
        result.final_rank = rank
    return results
