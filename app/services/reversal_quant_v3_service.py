"""Deterministic Pattern C V3 shadow scoring. See docs/pr145-c-v3.md."""
from statistics import fmean

from app.services.kis_stop_loss_aware_feature_service import MINUTE, minute_bars, number, timestamp

C_SCORE_VERSION = "c-sl-reversal-v3"
FORMULA_VERSION = "c-v3.0"
INPUT_VERSION = "c-v3-inputs.2"
HISTORY_SEMANTICS = "krx-continuous-minute-open-v2"
MIN_HISTORY = 60
TARGET_HISTORY = 100
HISTORY_SESSIONS = 9
MIN_SCORE = 65
HIGH_RISK = 65
ELIGIBLE_STAGES = frozenset({"reversal_forming", "reversal_confirmed"})
WEIGHTS = {
    "daily_oversold": 5, "momentum_recovery": 10, "price_stabilization": 20,
    "intraday_structure": 20, "buying_pressure": 15, "session_vwap": 10,
    "stop_loss_fit": 15, "sector_strength": 5,
}


def _clamp(value, low=0.0, high=100.0):
    return max(low, min(high, value))


def _ema(values, period):
    result = [values[0]]
    alpha = 2 / (period + 1)
    for value in values[1:]:
        result.append(result[-1] + alpha * (value - result[-1]))
    return result


def macd_histogram(closes):
    fast, slow = _ema(closes, 12), _ema(closes, 26)
    line = [f - s for f, s in zip(fast, slow)]
    return [value - signal for value, signal in zip(line, _ema(line, 9))]


def _rsi(closes):
    changes = [b - a for a, b in zip(closes[-15:-1], closes[-14:])]
    up = sum(max(value, 0) for value in changes)
    down = sum(max(-value, 0) for value in changes)
    return 100 * up / (up + down) if up + down else 50.0


def _atr(bars):
    sample = bars[-15:]
    return fmean(max(b["high"] - b["low"], abs(b["high"] - a["close"]), abs(b["low"] - a["close"]))
                 for a, b in zip(sample, sample[1:]))


def c_v3_fields(*reasons):
    return {
        "c_score_version": C_SCORE_VERSION, "c_formula_version": FORMULA_VERSION,
        "c_input_version": INPUT_VERSION, "historical_data_semantics": HISTORY_SEMANTICS,
        **dict.fromkeys(("reversal_score_c_v3", "downtrend_continuation_risk_c_v3", "chase_risk_c_v3",
                         "stop_loss_fit_score_c_v3", "confidence_c_v3", "c_v3_components")),
        "reversal_stage_c_v3": "insufficient_data", "data_quality_c_v3": "unavailable",
        "c_v3_gate_passed": False, "c_v3_block_reasons": list(reasons), "c_v3_risk_gate_failures": [],
    }


def session_minute_coverage(raw, opened, cutoff):
    """Count exact valid minute intervals and retain conflicting duplicate evidence."""
    bars = {}
    conflicts = set()
    for row in raw:
        volume = number(row.get("volume"))
        if volume is None or volume < 0:
            continue
        for at, bar in minute_bars((row,), opened, cutoff).items():
            if at in bars and bars[at] != bar:
                conflicts.add(at)
            bars[at] = bar
    accepted = {at: bars[at] for at in sorted(bars) if at not in conflicts}
    expected = max(0, int((cutoff - opened) / MINUTE))
    return accepted, {
        "current_session_expected_minutes": expected,
        "current_session_received_minutes": len(bars),
        "current_session_missing_minutes": expected - len(bars),
        "current_session_conflicting_duplicates": len(conflicts),
    }


def _session_minutes(raw, opened, cutoff):
    bars, coverage = session_minute_coverage(raw, opened, cutoff)
    return list(bars.values()) if bars and len(bars) == coverage["current_session_expected_minutes"] else None


def _frames(minutes, size):
    result = []
    for start in range(0, len(minutes) - size + 1, size):
        rows = minutes[start:start + size]
        result.append({"timestamp": rows[0]["timestamp"], "open": rows[0]["open"],
                       "close": rows[-1]["close"], "high": max(b["high"] for b in rows),
                       "low": min(b["low"] for b in rows), "volume": sum(b["volume"] for b in rows)})
    return result


def inspect_historical_session(raw, session, acquired_at):
    """Verify every continuous interval and retain the evidence for exclusions."""
    segments = [[start + index * MINUTE for index in range((end - start) // MINUTE)]
                for start, end in session.continuous_segments]
    expected = {at for segment in segments for at in segment}
    date = session.regular_open.date().isoformat()
    bars, auction = {}, {}
    conflicts, invalid, interrupted, other_phases = set(), set(), set(), set()
    for row in raw:
        at = timestamp(row.get("timestamp"))
        available = timestamp(row.get("available_at")) if "available_at" in row else acquired_at
        reason = row.get("provider_error")
        source_dates = (row.get("session_date", date), row.get("source_session_date", date))
        if not reason and (not at or at.second or at.microsecond or not available):
            reason = "invalid_minute_timestamp"
        if not reason and (at.date().isoformat() != date or
                           any(str(value).replace("-", "") != date.replace("-", "") for value in source_dates)):
            reason = "incorrect_trading_date"
        if not reason and "source_time" in row and str(row["source_time"]).replace(":", "") != at.strftime("%H%M%S"):
            reason = "inconsistent_source_time"
        if not reason and (available > acquired_at or at + MINUTE > available):
            reason = "future_or_incomplete_minute"
        if not reason:
            volume = number(row.get("volume"))
            bar = minute_bars((row,), at, at + MINUTE).get(at) if volume is not None and volume >= 0 else None
            if bar is None:
                reason = "invalid_minute_ohlcv"
        if reason:
            invalid.add((str(row.get("timestamp")), reason))
            continue
        if at in expected:
            if at in bars and bars[at] != bar:
                conflicts.add(at)
            bars[at] = bar
        elif session.auction_start <= at <= session.auction_end:
            verified = (row.get("price_source") == "krx_closing_auction_execution"
                        and at == session.auction_end and volume > 0
                        and bar["open"] == bar["high"] == bar["low"] == bar["close"])
            if at in auction and auction[at][0] != bar:
                conflicts.add(at)
            auction[at] = (bar, verified or (at in auction and auction[at][1]))
        elif any(start <= at < end for start, end in session.interruptions):
            interrupted.add(at)
        elif session.regular_open <= at < session.continuous_start or session.continuous_end <= at <= session.official_close:
            other_phases.add(at)
        else:
            invalid.add((at.isoformat(), "outside_historical_session"))

    missing = sorted(expected - bars.keys())
    ranges = []
    for at in missing:
        if ranges and at == ranges[-1][1] + MINUTE:
            ranges[-1][1] = at
        else:
            ranges.append([at, at])
    coverage = {
        "expected_minutes": len(expected), "received_minutes": len(bars), "missing_minutes": len(missing),
        "missing_intervals": [[a.isoformat(), b.isoformat()] for a, b in ranges],
        "conflicting_duplicates": [at.isoformat() for at in sorted(conflicts)],
        "invalid_rows": [list(item) for item in sorted(invalid)],
        "auction_excluded_minutes": (session.auction_end - session.auction_start) // MINUTE,
        "auction_rows": len(auction), "interruption_rows_excluded": len(interrupted),
        "other_noncontinuous_rows_excluded": len(other_phases),
    }
    if missing or conflicts or invalid:
        return None, coverage
    official_auction = auction.get(session.auction_end)
    auction_close = official_auction[0] if official_auction and official_auction[1] else None
    return {
        "date": date, "close": bars[max(expected)]["close"], "auction_close": auction_close,
        **{size: [frame for segment in segments for frame in _frames([bars[at] for at in segment], size)]
           for size in (5, 10, 30, 60)},
    }, coverage


def _daily_basis(daily, decision, history):
    dated = {}
    for bar in daily:
        day = timestamp(bar.get("timestamp") or bar.get("date"))
        close = number(bar.get("close"))
        if day and day.date() < decision.date() and close and close > 0:
            if day.date().isoformat() in dated and dated[day.date().isoformat()] != close:
                return None, "conflicting_daily_prices", []
            dated[day.date().isoformat()] = close
    if len(dated) < 24:
        return None, "insufficient_completed_daily_history", []
    checks = []
    for row in history:
        daily_close = dated.get(row["date"])
        auction = row.get("auction_close")
        reference = "verified_closing_auction" if auction else "last_continuous_minute"
        price = auction["close"] if auction else row["close"]
        difference = abs(price / daily_close - 1) if daily_close else None
        checks.append({"date": row["date"], "reference": reference, "reference_close": price,
                       "daily_close": daily_close, "relative_difference": difference})
        if difference is None or (auction and difference > .03):
            return None, "historical_price_basis_mismatch", checks
        if difference > .03:
            return None, "unverified_closing_auction_gap", checks
    return [dated[day] for day in sorted(dated)], None, checks


def _pivot_indexes(bars, field, *, lower):
    values = [bar[field] for bar in bars]
    if not lower:
        values = [-value for value in values]
    # When neighboring candles share an extremum, confirm the last candle
    # of the plateau only after two completed candles turn away.
    return [i for i in range(2, len(bars) - 2)
            if values[i] <= min(values[i - 2:i]) and values[i] < min(values[i + 1:i + 3])]


def _structure(f5, f10, f30, f60, a, entry):
    low_pivots = _pivot_indexes(f5, "low", lower=True)
    high_pivots = _pivot_indexes(f5, "high", lower=False)
    last = f5[-1]
    support = f5[low_pivots[-1]]["low"] if low_pivots else min(b["low"] for b in f5[-12:-2])
    higher_low = (len(low_pivots) >= 2 and support > f5[low_pivots[-2]]["low"] + .1 * a)
    prior_low = min(b["low"] for b in f5[-9:-3])
    fresh_low = min(b["low"] for b in f5[-2:]) < prior_low - .15 * a
    first_down = (f5[-4]["close"] - f5[-7]["close"]) / a
    recent_down = (last["close"] - f5[-4]["close"]) / a
    accelerating = recent_down < -1.25 and recent_down < first_down - .65
    retest = any(abs(b["low"] - support) <= .35 * a and b["close"] >= support + .15 * a for b in f5[-3:])
    downside_old = fmean(max(0, b["open"] - b["close"]) for b in f5[-8:-4])
    downside_new = fmean(max(0, b["open"] - b["close"]) for b in f5[-4:])
    wick = (min(last["open"], last["close"]) - last["low"]) / max(last["high"] - last["low"], .01 * a)
    level = max(b["high"] for b in f5[-9:-3])
    breakout = max(b["close"] for b in f5[-3:]) > level + .1 * a
    retained = breakout and all(b["close"] >= level - .15 * a for b in f5[-2:])
    breakout_retest = retained and any(abs(b["low"] - level) <= .25 * a for b in f5[-2:])
    failed_break = breakout and last["close"] < level - .4 * a
    reclaimed_breakdown = (min(b["low"] for b in f5[-3:]) < prior_low - .15 * a
                           and last["close"] > prior_low + .25 * a and not fresh_low)
    higher_high = len(high_pivots) >= 2 and f5[high_pivots[-1]]["high"] > f5[high_pivots[-2]]["high"] + .1 * a
    upper_pivots = [f5[i]["high"] for i in high_pivots]
    prior_context = f60[-12:]
    upper_pivots.extend(prior_context[i]["high"] for i in _pivot_indexes(prior_context, "high", lower=False))
    resistance = min((price for price in upper_pivots if price > entry + .1 * a), default=None)
    m10 = (f10[-1]["close"] - f10[-3]["close"]) / a
    m5 = (last["close"] - f5[-3]["close"]) / a
    context30 = (f30[-1]["close"] - f30[-3]["close"]) / a
    context60 = (f60[-1]["close"] - f60[-3]["close"]) / a
    structure = _clamp(39 + 16 * retained + 11 * higher_high + 14 * reclaimed_breakdown
                       + 8 * breakout_retest + 9 * _clamp(context30, -1, 1)
                       + 7 * _clamp(context60, -1, 1) + 12 * _clamp(m10, -1, 1)
                       + 7 * _clamp(m5, -1, 1) - 25 * failed_break)
    stabilization = _clamp(23 + 18 * bool(low_pivots) + 22 * higher_low + 19 * (not fresh_low)
                           + 17 * retest + 12 * wick + 8 * (downside_new < .65 * downside_old))
    return dict(support=support, support_confirmed=bool(low_pivots), resistance=resistance,
                breakout_level=level, breakout=breakout, retained=retained, breakout_retest=breakout_retest,
                failed_break=failed_break,
                retest=retest, higher_low=higher_low, higher_high=higher_high, fresh_low=fresh_low,
                accelerating=accelerating, reclaimed_breakdown=reclaimed_breakdown, m5=m5, m10=m10,
                context60=context60, stabilization=stabilization, structure=structure)


def _pressure(five, execution, relative_volume):
    sample = five[-6:]
    up = [b["volume"] for b in sample if b["close"] > b["open"]]
    down = [b["volume"] for b in sample if b["close"] < b["open"]]
    directional = sum(up) + sum(down)
    imbalance = (sum(up) - sum(down)) / directional if directional else 0
    buy_expansion = len(up) >= 2 and up[-1] > 1.1 * fmean(up[:-1])
    contraction = bool(up and down and fmean(down) < .7 * fmean(up))
    close_location = fmean((b["close"] - b["low"]) / (b["high"] - b["low"])
                           if b["high"] > b["low"] else .5 for b in sample[-3:])
    strength = number(execution.get("value")) if execution else None
    strength_adjustment = 8 * _clamp((strength - 100) / 40, -1, 1) if strength is not None else 0
    rvol_adjustment = (6 * _clamp(relative_volume - 1, 0, 1) * imbalance
                       if relative_volume is not None else 0)
    return {"score": _clamp(44 + 30 * imbalance + 10 * buy_expansion + 10 * contraction
                            + 18 * (close_location - .5) + 8 * (len(up) >= 4)
                            + strength_adjustment + rvol_adjustment),
            "up_volume": sum(up), "down_volume": sum(down), "buy_fraction": (1 + imbalance) / 2,
            "candle_volume_source": "candle_direction_proxy", "verified_execution_strength": strength,
            "buying_volume_expansion": buy_expansion, "pullback_volume_contraction": contraction,
            "time_of_day_relative_volume": relative_volume}


def _session_vwap(bars, entry, atr):
    cumulative_value = cumulative_volume = 0.0
    values = []
    for bar in bars:
        cumulative_volume += bar["volume"]
        cumulative_value += (bar["high"] + bar["low"] + bar["close"]) / 3 * bar["volume"]
        values.append(cumulative_value / cumulative_volume if cumulative_volume else None)
    if values[-16] is None:
        return None
    above = [bar["close"] >= vwap if vwap is not None else False for bar, vwap in zip(bars, values)]
    consecutive = next((i for i, flag in enumerate(reversed(above)) if not flag), len(above))
    reclaim = any(not a and b and c and d for a, b, c, d in zip(above[-31:], above[-30:], above[-29:], above[-28:]))
    failed = reclaim and (not all(above[-2:]) or entry < values[-1] - .2 * atr)
    normalized_gap = (entry - values[-1]) / atr
    slope = (values[-1] - values[-16]) / atr
    retest = any(abs(bar["low"] - vwap) <= .25 * atr and bar["close"] >= vwap
                 for bar, vwap in zip(bars[-10:], values[-10:]))
    score = _clamp(32 + 22 * (consecutive >= 3) + 12 * reclaim + 15 * retest
                   + 14 * _clamp(slope, -1, 1) + 15 * _clamp(normalized_gap, -.9, .8)
                   - 21 * max(0, normalized_gap - 1.2) - 34 * failed)
    return dict(source="completed_1m_ohlcv_approximation", value=values[-1], distance_atr=normalized_gap,
                slope_atr=slope, consecutive_above=consecutive, reclaimed=reclaim, failed=failed,
                retested=retest, score=score)


def _risk_fit(entry, support, resistance, sl, tp, atrs):
    a5, a10, a30 = atrs
    stop, target = entry * (1 - sl), entry * (1 + tp)
    distance = entry - stop
    noise = max(a5, .8 * a10, .55 * a30)
    ratio = distance / noise
    invalidation = support - .15 * a5
    upside = max(0, min(target, resistance if resistance is not None else target) - entry)
    reward_risk = upside / distance
    score = _clamp(24 + 36 * _clamp((ratio - .6) / .9, 0, 1) + 21 * (stop <= invalidation)
                   + 19 * _clamp(reward_risk / 1.5, 0, 1) - 12 * _clamp((ratio - 5) / 3, 0, 1))
    return dict(score=score, stop_price=stop, target_price=target, stop_distance=distance,
                effective_stop_loss_fraction=sl, effective_take_profit_fraction=tp,
                structural_invalidation=invalidation, volatility_noise=noise, stop_noise_ratio=ratio,
                stop_atr_ratio=distance / a10, available_upside=upside, reward_risk=reward_risk,
                atr5=a5, atr10=a10, atr30=a30)


def _classify(structure, vwap, pressure, downside, chase, rsi):
    if structure["accelerating"] or structure["fresh_low"] or downside >= HIGH_RISK:
        return "downtrend_continuation"
    if structure["failed_break"] or vwap["failed"]:
        return "failed_reversal"
    if chase >= HIGH_RISK:
        return "overextended"
    corroborated = (structure["m10"] > 0 and structure["m5"] >= -.25
                    and vwap["consecutive_above"] >= 3 and pressure["buy_fraction"] >= .5)
    if structure["retained"] and corroborated:
        return "reversal_confirmed"
    if (structure["higher_high"] or structure["reclaimed_breakdown"] or structure["breakout"]
            or (structure["support_confirmed"] and structure["retest"])) and corroborated:
        return "reversal_forming"
    return "oversold_only" if rsi <= 32 and not structure["support_confirmed"] else "stabilizing"


def _gates(stage, structure, vwap, risk, downside, chase, support_distance, extension, score):
    tests = {
        "fresh_lower_lows": structure["fresh_low"],
        "accelerating_downside": structure["accelerating"],
        "downtrend_risk_at_or_above_65": downside >= HIGH_RISK,
        "failed_reversal": structure["failed_break"],
        "failed_vwap_reclaim": vwap["failed"],
        "chase_risk_at_or_above_65": chase >= HIGH_RISK,
        "excessive_support_distance": support_distance >= 4.5,
        "excessive_atr_extension": extension >= 3.0,
        "stop_inside_price_noise": risk["stop_noise_ratio"] < 1,
        "stop_above_structural_invalidation": risk["stop_price"] > risk["structural_invalidation"],
        "limited_reward_to_risk": risk["reward_risk"] < .75,
        "reversal_stage_ineligible": stage not in ELIGIBLE_STAGES,
        "c_v3_score_below_65": score < MIN_SCORE,
    }
    return [key for key, rejected in tests.items() if rejected]


class ReversalQuantV3Service:
    def score(self, *, raw_minute, daily, history, schedule, decision, entry, quote_at=None,
              sector_relative=None, broad_relative=None, execution=None):
        opened, closed = timestamp(schedule.get("session_open")), timestamp(schedule.get("session_close"))
        sl = number(schedule.get("effective_stop_loss_pct"))
        tp = number(schedule.get("effective_take_profit_pct"))
        if not schedule.get("regular_session") or not opened or not closed or not opened <= decision < closed:
            return c_v3_fields("outside_regular_session")
        if not (schedule.get("stop_loss_enabled") is True and schedule.get("take_profit_enabled") is True
                and sl and tp and 0 < sl <= .5 and 0 < tp <= .15):
            return c_v3_fields("effective_sl_tp_unavailable")
        if not entry or not 0 < entry:
            return c_v3_fields("entry_reference_unavailable")
        if quote_at is not None and not 0 <= (decision - quote_at).total_seconds() <= 60:
            return c_v3_fields("stale_or_future_quote")
        minutes = _session_minutes(raw_minute, opened, decision)
        if minutes is None:
            return c_v3_fields("missing_conflicting_or_stale_session_minutes")
        current = {size: _frames(minutes, size) for size in (5, 10, 30, 60)}
        if len(current[5]) < 9 or len(current[10]) < 3 or not current[30]:
            return c_v3_fields("insufficient_current_session_structure")
        history = sorted({row["date"]: row for row in history
                          if row["date"] < decision.date().isoformat()}.values(), key=lambda row: row["date"])
        coverage = {"current_session_minutes": len(minutes), "historical_sessions": len(history),
                    "historical_30m": sum(len(row[30]) for row in history),
                    **{f"current_{m}m": len(rows) for m, rows in current.items()}}
        if coverage["historical_30m"] < MIN_HISTORY:
            return {**c_v3_fields("insufficient_historical_macd_warmup"), "c_v3_coverage": coverage}
        closes, issue, basis = _daily_basis(daily, decision, history)
        coverage["historical_price_basis"] = basis
        if issue:
            return {**c_v3_fields(issue), "c_v3_coverage": coverage}
        history_frames = {size: [b for session in history for b in session[size]] for size in current}
        combined = {size: (history_frames[size] + current[size]) for size in current}
        # Exclude overnight jumps from the ATR where a complete current sample exists.
        atrs = tuple(_atr(current[size] if len(current[size]) >= 15 else combined[size]) for size in (5, 10, 30))
        a = atrs[0]
        if min(atrs) <= 0:
            return {**c_v3_fields("atr_unavailable"), "c_v3_coverage": coverage}
        if abs(entry - minutes[-1]["close"]) / a > 2:
            return {**c_v3_fields("inconsistent_entry_reference"), "c_v3_coverage": coverage}

        structure = _structure(current[5], current[10], combined[30], combined[60], a, entry)
        rsi, slope = _rsi(closes), _rsi(closes) - _rsi(closes[:-3])
        ret5 = closes[-1] / closes[-6] - 1
        dd = closes[-1] / max(closes[-6:]) - 1
        daily_score = _clamp(55 + .8 * _clamp(35 - rsi, -25, 10) + 1.1 * _clamp(slope, -15, 15)
                             - 250 * max(0, -.04 - ret5) + 200 * _clamp(dd, -.08, 0)
                             + 150 * _clamp(closes[-1] / _ema(closes[-24:], 20)[-1] - 1, -.1, .1))
        h = macd_histogram([b["close"] for b in history_frames[30][-TARGET_HISTORY:] + current[30]])
        momentum = _clamp(46 + 20 * _clamp(h[-1] / atrs[2], -1, 1)
                          + 35 * _clamp((h[-1] - h[-3]) / atrs[2], -1, 1)
                          + 13 * _clamp(structure["m10"], -1, 1) + 11 * _clamp(structure["m5"], -1, 1))
        day_slice = len(current[5])
        references = [sum(b["volume"] for b in row[5][day_slice - 6:day_slice])
                      for row in history if len(row[5]) >= day_slice]
        relative = (sum(b["volume"] for b in current[5][-6:]) / fmean(references)
                    if len(references) >= 5 and fmean(references) > 0 else None)
        pressure = _pressure(current[5], execution, relative)
        vwap = _session_vwap(minutes, entry, a)
        if vwap is None:
            return {**c_v3_fields("session_vwap_unavailable"), "c_v3_coverage": coverage}
        risk = _risk_fit(entry, structure["support"], structure["resistance"], sl, tp, atrs)
        sector_matches = [value for key in ("10m", "30m", "60m")
                          if (value := number((sector_relative or {}).get(key))) is not None]
        matches = sector_matches or [value for key in ("10m", "30m", "60m")
                                     if (value := number((broad_relative or {}).get(key))) is not None]
        sector = _clamp(50 + 2000 * fmean(matches)) if matches else 50
        support_distance = (entry - structure["support"]) / a
        extension = (entry - fmean(b["close"] for b in current[5][-6:])) / a
        downside = round(_clamp(12 + 46 * structure["fresh_low"] + 34 * structure["accelerating"]
                                + 14 * (structure["context60"] < -1) + 14 * (structure["m10"] < -.6)
                                + 12 * (pressure["buy_fraction"] < .35)), 2)
        chase = round(_clamp(15 + 22 * max(0, extension - 1)
                             + 23 * max(0, vwap["distance_atr"] - 1.2)), 2)
        # Use score-rounded values consistently at the audited threshold.
        components = {name: round(value, 4) for name, value in zip(WEIGHTS, (
            daily_score, momentum, structure["stabilization"], structure["structure"],
            pressure["score"], vwap["score"], risk["score"], sector,
        ))}
        score = round(sum(WEIGHTS[key] * value for key, value in components.items()) / 100, 2)
        # Independent stage gates also use the observable extension cutoff.
        stage = _classify(structure, vwap, pressure, downside, chase, rsi)
        if stage not in {"downtrend_continuation", "failed_reversal"} and (support_distance >= 4.5 or extension >= 3):
            stage = "overextended"
        reasons = _gates(stage, structure, vwap, risk, downside, chase, support_distance, extension, score)
        missing = [key for key, absent in (
            ("verified_quote", quote_at is None), ("matched_sector", not sector_matches),
            ("verified_execution_strength", pressure["verified_execution_strength"] is None),
            ("time_of_day_relative_volume", relative is None), ("target_macd_warmup", coverage["historical_30m"] < TARGET_HISTORY),
        ) if absent]
        confidence = round(min(1, coverage["historical_30m"] / TARGET_HISTORY) * (1 - .08 * len(missing)), 4)
        return {
            **c_v3_fields(), "reversal_score_c_v3": score, "c_v3_components": components,
            "downtrend_continuation_risk_c_v3": downside, "chase_risk_c_v3": chase,
            "stop_loss_fit_score_c_v3": round(risk["score"], 2), "reversal_stage_c_v3": stage,
            "data_quality_c_v3": "partial" if missing else "complete", "confidence_c_v3": confidence,
            "c_v3_gate_passed": not reasons, "c_v3_block_reasons": reasons, "c_v3_missing_optional": missing,
            "c_v3_risk_gate_failures": [reason for reason in reasons if reason != "c_v3_score_below_65"],
            "c_v3_coverage": coverage, "c_v3_structure": {**structure, "support_distance_atr": support_distance,
                                                        "extension_atr": extension},
            "c_v3_vwap": vwap, "c_v3_risk_fit": risk, "c_v3_buying_pressure": pressure,
            "c_v3_sector_source": "official_sector" if sector_matches else
            "official_broad_index" if matches else "neutral_missing",
        }
