"""ARI: Anomaly & Reversal Intelligence for 5-minute crypto candles.

Pure, deterministic analysis module. It does not fetch market data or place orders.
Input candles must be chronological OHLCV dictionaries:
    {"open": ..., "high": ..., "low": ..., "close": ..., "volume": ...,
     "taker_buy_volume": ...}  # optional
"""
from __future__ import annotations

from math import isfinite, log1p, sqrt
from statistics import median
from typing import Any, Iterable

EPS = 1e-12


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if isfinite(out) else default
    except (TypeError, ValueError):
        return default


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _clean_candles(candles: Iterable[dict[str, Any]]) -> list[dict[str, float]]:
    rows: list[dict[str, float]] = []
    for raw in candles:
        row = {key: _num(raw.get(key)) for key in ("open", "high", "low", "close", "volume")}
        row["taker_buy_volume"] = _num(raw.get("taker_buy_volume"), -1.0)
        for time_key in ("timestamp", "open_time", "time", "close_time"):
            if raw.get(time_key) is not None:
                row[time_key] = _num(raw.get(time_key), -1.0)
        if row["close"] <= 0 or row["high"] <= 0 or row["low"] <= 0:
            continue
        if row["high"] < row["low"] or row["volume"] < 0:
            continue
        if row["open"] <= 0:
            row["open"] = row["close"]
        rows.append(row)
    return rows


def _returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))
            if closes[i - 1] > EPS]


def robust_zscore(values: list[float], current: float | None = None) -> float:
    """Median/MAD z-score; robust against isolated spikes in the reference window."""
    if len(values) < 5:
        return 0.0
    center = median(values)
    mad = median([abs(x - center) for x in values])
    scale = 1.4826 * mad
    if scale <= EPS:
        # A zero-MAD window is common for quiet volume; avoid division by zero.
        deviations = [abs(x - center) for x in values if abs(x - center) > EPS]
        scale = median(deviations) * 1.4826 if deviations else EPS
    x = values[-1] if current is None else current
    return (x - center) / max(scale, EPS)


def efficiency_ratio(returns: list[float]) -> float:
    path = sum(abs(x) for x in returns)
    return _clamp(abs(sum(returns)) / path) if path > EPS else 0.0


def variance_ratio(returns: list[float], q: int = 4) -> float:
    """Centered overlapping sample-variance ratio computed from log returns.

    This is an estimator, not the Lo-MacKinlay heteroskedasticity-robust
    significance test. Both one-step and q-step sample variances are demeaned.
    """
    if not isinstance(q, int) or q < 2:
        raise ValueError("q must be an integer of at least 2")
    n = len(returns)
    if n < max(16, q * 4):
        return 1.0
    if any(not isfinite(float(value)) or float(value) <= -1.0 for value in returns):
        raise ValueError("returns must be finite simple returns greater than -100%")
    log_returns = [log1p(float(value)) for value in returns]
    mean_1 = sum(log_returns) / n
    variance_1 = sum((value - mean_1) ** 2 for value in log_returns) / (n - 1)
    if variance_1 <= EPS:
        return 1.0
    aggregated = [sum(log_returns[index:index + q]) for index in range(n - q + 1)]
    count_q = len(aggregated)
    mean_q = sum(aggregated) / count_q
    variance_q = sum((value - mean_q) ** 2 for value in aggregated) / (count_q - 1)
    return variance_q / (q * variance_1)


def _atr(rows: list[dict[str, float]], period: int = 14) -> float:
    if len(rows) < 2:
        return 0.0
    trs = []
    for i in range(1, len(rows)):
        cur, prev = rows[i], rows[i - 1]
        trs.append(max(cur["high"] - cur["low"],
                       abs(cur["high"] - prev["close"]),
                       abs(cur["low"] - prev["close"])))
    sample = trs[-period:]
    return sum(sample) / len(sample) if sample else 0.0


def _vwap(rows: list[dict[str, float]], period: int = 24) -> float:
    sample = rows[-period:]
    vol = sum(r["volume"] for r in sample)
    if vol <= EPS:
        return sample[-1]["close"] if sample else 0.0
    return sum(((r["high"] + r["low"] + r["close"]) / 3.0) * r["volume"]
               for r in sample) / vol


def _flow_imbalance(rows: list[dict[str, float]], period: int = 12) -> float:
    sample = rows[-period:]
    known = [r for r in sample if r["taker_buy_volume"] >= 0]
    if known:
        buy = sum(min(r["volume"], r["taker_buy_volume"]) for r in known)
        total = sum(r["volume"] for r in known)
        return (2.0 * buy / total - 1.0) if total > EPS else 0.0
    # Fallback is candle-body pressure, explicitly less reliable than trade-side data.
    weighted = sum((2 * r["close"] - r["high"] - r["low"]) /
                   max(r["high"] - r["low"], EPS) * r["volume"] for r in sample)
    total = sum(r["volume"] for r in sample)
    return _clamp(weighted / total, -1.0, 1.0) if total > EPS else 0.0


def candidate_from_24h_low(price: float, low_24h: float, min_rebound_pct: float = 3.0,
                           max_rebound_pct: float | None = None) -> dict[str, Any]:
    """Candidate gate: price rebound measured from the rolling 24h low."""
    price, low_24h = _num(price), _num(low_24h)
    if price <= 0 or low_24h <= 0:
        raise ValueError("price and low_24h must be positive")
    rebound = (price / low_24h - 1.0) * 100.0
    passed = rebound >= min_rebound_pct and (
        max_rebound_pct is None or rebound <= max_rebound_pct)
    return {"passed": passed, "rebound_from_24h_low_pct": round(rebound, 4),
            "min_rebound_pct": min_rebound_pct, "max_rebound_pct": max_rebound_pct}


def candidate_from_rolling_24h(candles: Iterable[dict[str, Any]], *,
                               price: float | None = None,
                               as_of_ms: int | None = None,
                               min_rebound_pct: float = 3.0,
                               interval_ms: int = 300_000) -> dict[str, Any]:
    """Calculate rebound from the low of timestamped candles in the prior 24h.

    Timestamps must be Unix milliseconds and candle rows must be chronological.
    Candles after as_of_ms are excluded to prevent look-ahead.
    """
    raw_rows = list(candles)
    if not raw_rows:
        raise ValueError("candles must not be empty")

    parsed: list[tuple[int, float]] = []
    for index, raw in enumerate(raw_rows):
        if not isinstance(raw, dict):
            raise ValueError(f"candle {index} must be an object")
        ts = raw.get("close_time", raw.get("timestamp", raw.get("open_time", raw.get("time"))))
        try:
            ts = int(ts)
            low = float(raw["low"])
        except (TypeError, ValueError, KeyError):
            raise ValueError(f"candle {index} requires timestamp (Unix ms) and low")
        if ts <= 0 or not isfinite(low) or low <= 0:
            raise ValueError(f"candle {index} has invalid timestamp or low")
        if parsed and ts <= parsed[-1][0]:
            raise ValueError("candles must have strictly increasing timestamps")
        parsed.append((ts, low))

    end_ms = int(as_of_ms) if as_of_ms is not None else parsed[-1][0]
    if end_ms <= 0:
        raise ValueError("as_of_ms must be a positive Unix-millisecond timestamp")
    start_ms = end_ms - 86_400_000
    window = [(ts, low) for ts, low in parsed if start_ms < ts <= end_ms]
    if not window:
        raise ValueError("no candles found in the requested 24h window")
    if interval_ms <= 0:
        raise ValueError("interval_ms must be positive")
    if parsed[0][0] > start_ms:
        raise ValueError("insufficient history: candles must cover the full 24h window")
    if end_ms - parsed[-1][0] > interval_ms + 1_000:
        raise ValueError("latest candle is too old for the requested as_of_ms")
    window_timestamps = [ts for ts, _ in window]
    if window_timestamps[0] - start_ms > interval_ms + 1_000:
        raise ValueError("missing candle near the start of the 24h window")
    for previous_ts, current_ts in zip(window_timestamps, window_timestamps[1:]):
        if current_ts - previous_ts > interval_ms + 1_000:
            raise ValueError("missing candle gap inside the 24h window")

    latest_price = _num(price, 0.0) if price is not None else None
    if latest_price is None:
        latest_price = _num(raw_rows[-1].get("close"), 0.0)
    if latest_price <= 0:
        raise ValueError("price must be positive")

    low_24h = min(low for _, low in window)
    result = candidate_from_24h_low(latest_price, low_24h, min_rebound_pct)
    result.update({
        "low_24h": low_24h,
        "window_start_ms": start_ms,
        "as_of_ms": end_ms,
        "candles_in_window": len(window),
        "expected_interval_ms": interval_ms,
        "lookahead_excluded": True,
    })
    return result



def candles_after_event(
    candles: Iterable[dict[str, Any]],
    event_timestamp_ms: int,
    interval_ms: int,
    *,
    fully_after: bool = False,
) -> list[dict[str, Any]]:
    """Select bars that do not contain pre-event data.

    Default mode keeps bars closing strictly after the event close (5m anomaly).
    fully_after=True keeps only bars opening at/after the event (native 15m GateFlow).
    """
    event_ts = int(event_timestamp_ms)
    if event_ts <= 0 or interval_ms <= 0:
        raise ValueError("event_timestamp_ms and interval_ms must be positive")
    selected: list[dict[str, Any]] = []
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise ValueError(f"candle {index} must be an object")
        raw_open = candle.get("timestamp", candle.get("open_time", candle.get("time")))
        try:
            open_ts = int(raw_open)
            close_ts = int(candle.get("close_time", open_ts + interval_ms - 1))
        except (TypeError, ValueError):
            raise ValueError(f"candle {index} requires valid Unix-millisecond timestamps")
        if open_ts <= 0 or close_ts < open_ts:
            raise ValueError(f"candle {index} has invalid candle timestamps")
        include = open_ts >= event_ts if fully_after else close_ts > event_ts
        if include:
            selected.append(candle)
    return selected


def analyze_rebound_sideways(candles: Iterable[dict[str, Any]], *,
                             as_of_ms: int | None = None,
                             price: float | None = None,
                             min_rebound_pct: float = 3.0,
                             er_threshold: float = 0.20,
                             vr_threshold: float = 0.86,
                             compression_threshold: float = 0.80,
                             interval_ms: int = 300_000) -> dict[str, Any]:
    """Event-conditioned rolling-24h rebound and sideways analysis.

    The candle interval is explicit rather than hard-coded to 5m. Stage 1
    currently uses native 15m candles to reduce request pressure while keeping
    the same rebound and sideways metrics. All rolling windows are time-based.
    """
    raw_rows = list(candles)
    if interval_ms <= 0 or 86_400_000 % interval_ms:
        raise ValueError("interval_ms must divide a 24-hour day exactly")
    bars_per_day = 86_400_000 // interval_ms
    required_candles = bars_per_day + 1
    if len(raw_rows) < required_candles:
        return {
            "state": "INSUFFICIENT_DATA",
            "required_candles": required_candles,
            "usable_candles": len(raw_rows),
            "timeframe_interval_ms": interval_ms,
        }

    rows = _clean_candles(raw_rows)
    if len(rows) < required_candles:
        return {
            "state": "INSUFFICIENT_DATA",
            "required_candles": required_candles,
            "usable_candles": len(rows),
            "timeframe_interval_ms": interval_ms,
            "reason": "too few valid OHLCV candles",
        }

    latest_price = price if price is not None else rows[-1]["close"]
    timed_rows = []
    for row in rows:
        ts = row.get("close_time")
        if ts is None:
            ts = row.get("timestamp", row.get("open_time", row.get("time")))
            if ts is not None:
                ts = int(ts) + interval_ms - 1
        try:
            timed_rows.append((int(ts), row))
        except (TypeError, ValueError):
            timed_rows.append((0, row))

    # Anchor all rolling windows to the latest fully closed candle. The live
    # ticker price is still used for the current rebound percentage.
    latest_closed_ms = timed_rows[-1][0]
    try:
        rebound = candidate_from_rolling_24h(
            raw_rows,
            price=latest_price,
            as_of_ms=as_of_ms if as_of_ms is not None else latest_closed_ms,
            min_rebound_pct=min_rebound_pct,
            interval_ms=interval_ms,
        )
    except ValueError as exc:
        reason = str(exc)
        if any(marker in reason for marker in (
            "insufficient history", "missing candle", "no candles found",
        )):
            return {
                "state": "INSUFFICIENT_DATA",
                "reason": reason,
                "usable_candles": len(rows),
                "required_candles": required_candles,
                "timeframe_interval_ms": interval_ms,
            }
        raise

    event_indices = []
    for i in range(bars_per_day, len(timed_rows)):
        ts, row = timed_rows[i]
        prior_ts, prior_row = timed_rows[i - 1]
        if ts <= 0 or prior_ts <= 0:
            continue
        window_start = ts - 86_400_000
        window = [item for stamp, item in timed_rows[:i + 1] if window_start < stamp <= ts]
        prior_start = prior_ts - 86_400_000
        prior_window = [item for stamp, item in timed_rows[:i] if prior_start < stamp <= prior_ts]
        if not window or not prior_window:
            continue
        window_stamps = [stamp for stamp, _ in timed_rows[:i + 1] if window_start < stamp <= ts]
        prior_stamps = [stamp for stamp, _ in timed_rows[:i] if prior_start < stamp <= prior_ts]
        if len(window_stamps) != bars_per_day or len(prior_stamps) != bars_per_day:
            continue
        if any(b - a != interval_ms for a, b in zip(window_stamps, window_stamps[1:])):
            continue
        if any(b - a != interval_ms for a, b in zip(prior_stamps, prior_stamps[1:])):
            continue
        rolling_low = min(float(item["low"]) for item in window)
        prior_low = min(float(item["low"]) for item in prior_window)
        crossed = float(row["close"]) >= rolling_low * (1.0 + min_rebound_pct / 100.0)
        was_below = float(prior_row["close"]) < prior_low * (1.0 + min_rebound_pct / 100.0)
        if crossed and was_below:
            event_indices.append(i)

    if not event_indices:
        return {
            "state": "REBOUND_ACTIVE" if rebound["passed"] else "WAITING_FOR_REBOUND",
            "rebound": rebound,
            "sideways": None,
            "event": {"status": "WAITING_FOR_CLOSED_REBOUND_CROSS"},
            "reason": (
                "Live price meets the 24h-low rebound threshold; waiting for a closed candle to confirm the event."
                if rebound["passed"] else "No closed rebound-cross event was found in the available history."
            ),
        }

    event_index = event_indices[-1]
    post_rebound = rows[event_index:]
    event_timestamp = timed_rows[event_index][0]
    if len(post_rebound) < 17:
        return {
            "state": "REBOUND_ACTIVE",
            "rebound": rebound,
            "sideways": None,
            "event": {
                "status": "POST_REBOUND_OBSERVATION",
                "timestamp_ms": event_timestamp,
                "closed_candles_after_trigger": max(0, len(post_rebound) - 1),
                "required_closed_candles_after_trigger": 16,
            },
            "reason": "Rebound is confirmed; waiting for 16 closed candles after the rebound trigger before testing consolidation.",
        }

    closes = [row["close"] for row in post_rebound]
    recent_returns = _returns(closes[-13:])
    vr_returns = _returns(closes[-25:])
    if len(recent_returns) < 8 or len(vr_returns) < 16:
        return {
            "state": "REBOUND_ACTIVE",
            "rebound": rebound,
            "sideways": None,
            "event": {
                "status": "POST_REBOUND_OBSERVATION",
                "timestamp_ms": event_timestamp,
                "closed_candles_after_trigger": len(post_rebound) - 1,
            },
            "reason": "Not enough post-rebound returns for the configured sideways metrics.",
        }
    er = efficiency_ratio(recent_returns)
    vr_value = variance_ratio(vr_returns, q=4)

    recent = post_rebound[-12:]
    recent_range_pct = (
        (max(row["high"] for row in recent) -
         min(row["low"] for row in recent)) /
        max(recent[-1]["close"], EPS) * 100.0
    )

    history = rows[max(0, event_index - 72):event_index]
    baseline_ranges = []
    for offset in range(max(0, len(history) - 11)):
        sample = history[offset:offset + 12]
        if len(sample) == 12 and sample[-1]["close"] > EPS:
            baseline_ranges.append(
                (max(row["high"] for row in sample) -
                 min(row["low"] for row in sample)) /
                sample[-1]["close"] * 100.0
            )

    if len(baseline_ranges) < 12:
        return {
            "state": "INSUFFICIENT_BASELINE",
            "rebound": rebound,
            "required_baseline_windows": 12,
            "available_baseline_windows": len(baseline_ranges),
            "timeframe_interval_ms": interval_ms,
        }

    baseline_range_median = median(baseline_ranges)
    compression_ratio = (
        recent_range_pct / baseline_range_median
        if baseline_range_median > EPS else 1.0
    )
    er_pass = er <= er_threshold
    vr_pass = vr_value <= vr_threshold
    compression_pass = compression_ratio <= compression_threshold
    confirmed = er_pass and vr_pass and compression_pass

    return {
        "state": "SIDEWAYS_CONFIRMED" if confirmed else "REBOUND_ACTIVE",
        "rebound": rebound,
        "event": {
            "status": "REBOUND_CONFIRMED",
            "timestamp_ms": event_timestamp,
            "closed_candles_after_trigger": len(post_rebound) - 1,
            "analysis_window": "post_rebound_only",
        },
        "sideways": {
            "confirmed": confirmed,
            "checks": {
                "efficiency_ratio_pass": er_pass,
                "variance_ratio_pass": vr_pass,
                "range_compression_pass": compression_pass,
            },
            "metrics": {
                "efficiency_ratio_12": round(er, 6),
                "variance_ratio_q4": round(vr_value, 6),
                "recent_range_pct_12bars": round(recent_range_pct, 6),
                "baseline_range_median_pct": round(baseline_range_median, 6),
                "range_compression_ratio": round(compression_ratio, 6),
            },
            "thresholds": {
                "efficiency_ratio_max": er_threshold,
                "variance_ratio_max": vr_threshold,
                "range_compression_ratio_max": compression_threshold,
            },
            "timeframe": f"{interval_ms // 60_000}m" if interval_ms < 3_600_000 else f"{interval_ms // 3_600_000}h",
            "timeframe_interval_ms": interval_ms,
            "bars_per_day": bars_per_day,
            "multi_scale_1m_used": False,
            "vr_threshold_status": "provisional_centered_log_return_vr_requires_recalibration_for_selected_timeframe",
        },
        "risk_note": (
            "Sideways confirmation is a research classification, not an entry signal. "
            "Thresholds require event-conditioned backtesting for the selected timeframe."
        ),
    }

def analyze_ari(candles: Iterable[dict[str, Any]], *,
                min_candles: int = 30,
                squeeze_range_pct: float = 0.65) -> dict[str, Any]:
    """Classify the latest 5m state as CONTINUE, SIDEWAYS, REVERSAL or INSUFFICIENT_DATA."""
    rows = _clean_candles(candles)
    if len(rows) < min_candles:
        return {"state": "INSUFFICIENT_DATA", "usable_candles": len(rows),
                "required_candles": min_candles}

    closes = [r["close"] for r in rows]
    returns = _returns(closes)
    recent = rows[-12:]
    baseline = rows[-60:-12] if len(rows) >= 60 else rows[:-12]
    if len(baseline) < 5:
        baseline = rows[-min(len(rows), 30):-1]

    volumes = [r["volume"] for r in rows]
    # Baselines are strictly prior-only: the candle being scored is never
    # included in its own reference distribution.
    vol_z = robust_zscore(volumes[:-1][-60:], volumes[-1])
    abs_returns = [abs(value) for value in returns]
    ret_abs_z = robust_zscore(abs_returns[:-1][-60:], abs_returns[-1])
    signed_ret_z = robust_zscore(returns[:-1][-60:], returns[-1])

    er = efficiency_ratio(returns[-12:])
    vr = variance_ratio(returns[-24:], q=4)
    atr = _atr(rows)
    last = rows[-1]
    vwap = _vwap(rows)
    vwap_gap_pct = (last["close"] / vwap - 1.0) * 100.0 if vwap > EPS else 0.0
    flow = _flow_imbalance(rows)

    recent_high = max(r["high"] for r in recent[:-1])
    recent_low = min(r["low"] for r in recent[:-1])
    prior_high = max(r["high"] for r in rows[-24:-12])
    prior_low = min(r["low"] for r in rows[-24:-12])
    range_pct = ((max(r["high"] for r in recent) -
                  min(r["low"] for r in recent)) / last["close"] * 100.0)
    candle_range_pct = ((last["high"] - last["low"]) / last["close"] * 100.0)
    upper_wick = last["high"] - max(last["open"], last["close"])
    lower_wick = min(last["open"], last["close"]) - last["low"]
    body = abs(last["close"] - last["open"])
    upper_wick_ratio = upper_wick / max(last["high"] - last["low"], EPS)
    lower_wick_ratio = lower_wick / max(last["high"] - last["low"], EPS)

    # Reversal evidence: loss of VWAP, negative flow, lower-high/lower-low,
    # and a statistically unusual downward return/volume impulse.
    below_vwap = last["close"] < vwap
    structure_break = last["close"] < recent_low
    lower_high = recent_high < prior_high
    lower_low = recent_low < prior_low
    bearish_structure = structure_break or (lower_high and lower_low)
    downside_impulse = returns[-1] < 0 and signed_ret_z <= -1.5
    bearish_flow = flow < -0.15
    rejection = upper_wick_ratio > 0.48 and last["close"] < last["open"]

    reversal_score = (
        0.24 * float(below_vwap) +
        0.25 * float(bearish_structure) +
        0.20 * _clamp((-flow - 0.05) / 0.65) +
        0.16 * float(downside_impulse) +
        0.10 * float(rejection) +
        0.05 * float(vol_z > 2.0 and last["close"] < last["open"])
    )

    # Sideways is a low directional-efficiency, compressed recent range regime.
    sideways_score = (
        0.40 * (1.0 - er) +
        0.30 * _clamp((0.95 - vr) / 0.55) +
        0.30 * _clamp((squeeze_range_pct * 1.8 - range_pct) /
                      max(squeeze_range_pct * 1.8, EPS))
    )

    # Continuation requires price above VWAP, positive flow and directional path.
    continuation_score = (
        0.30 * float(last["close"] > vwap) +
        0.25 * _clamp((flow + 0.05) / 0.70) +
        0.25 * er +
        0.20 * _clamp((vr - 0.90) / 0.55)
    )

    anomaly_flags = []
    if vol_z >= 3.0:
        anomaly_flags.append("VOLUME_SPIKE")
    if ret_abs_z >= 3.0:
        anomaly_flags.append("RETURN_SPIKE")
    if candle_range_pct >= max(1.5, 2.5 * (atr / last["close"] * 100.0)):
        anomaly_flags.append("EXTREME_CANDLE_RANGE")
    if vol_z >= 2.0 and abs(flow) < 0.08:
        anomaly_flags.append("HIGH_VOLUME_LOW_DIRECTIONAL_FLOW")

    # Priority: confirmed reversal, then compression/sideways, then continuation.
    if reversal_score >= 0.62 and bearish_structure:
        state = "REVERSAL"
    elif sideways_score >= 0.58:
        state = "SIDEWAYS"
    elif continuation_score >= 0.58:
        state = "CONTINUE"
    else:
        state = "MIXED"

    atr_pct = atr / last["close"] * 100.0 if last["close"] > EPS else 0.0
    return {
        "state": state,
        "timeframe": "5m",
        "usable_candles": len(rows),
        "scores": {
            "continuation": round(_clamp(continuation_score), 4),
            "sideways": round(_clamp(sideways_score), 4),
            "reversal": round(_clamp(reversal_score), 4),
        },
        "metrics": {
            "efficiency_ratio": round(er, 4),
            "variance_ratio_q4": round(vr, 4),
            "relative_volume_robust_z": round(vol_z, 4),
            "signed_return_robust_z": round(signed_ret_z, 4),
            "taker_flow_imbalance": round(flow, 4),
            "vwap": round(vwap, 10),
            "vwap_gap_pct": round(vwap_gap_pct, 4),
            "atr": round(atr, 10),
            "atr_pct": round(atr_pct, 4),
            "recent_range_pct_12bars": round(range_pct, 4),
            "upper_wick_ratio": round(upper_wick_ratio, 4),
            "lower_wick_ratio": round(lower_wick_ratio, 4),
        },
        "flags": anomaly_flags,
        "evidence": {
            "below_vwap": below_vwap,
            "bearish_structure_break": bearish_structure,
            "lower_high": lower_high,
            "lower_low": lower_low,
            "bearish_flow": bearish_flow,
            "downside_impulse": downside_impulse,
            "upper_wick_rejection": rejection,
        },
        "risk_note": "Scores are heuristic research signals, not calibrated probabilities or trade instructions.",
    }
