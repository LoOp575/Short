"""ARI: Anomaly & Reversal Intelligence for 5-minute crypto candles.

Pure, deterministic analysis module. It does not fetch market data or place orders.
Input candles must be chronological OHLCV dictionaries:
    {"open": ..., "high": ..., "low": ..., "close": ..., "volume": ...,
     "taker_buy_volume": ...}  # optional
"""
from __future__ import annotations

from math import isfinite, sqrt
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
    """Uncentered overlapping Lo-MacKinlay-style variance ratio."""
    n = len(returns)
    if n < max(16, q * 4):
        return 1.0
    v1 = sum(x * x for x in returns) / n
    if v1 <= EPS:
        return 1.0
    aggregated = [sum(returns[i:i + q]) for i in range(n - q + 1)]
    vq = sum(x * x for x in aggregated) / len(aggregated)
    return max(0.25, min(2.5, vq / (q * v1)))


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
    vol_z = robust_zscore(volumes[-min(len(volumes), 60):])
    ret_abs = [abs(x) for x in returns]
    ret_z = robust_zscore(ret_abs[-min(len(ret_abs), 60):])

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
    downside_impulse = returns[-1] < 0 and ret_z < -1.5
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
    if ret_z >= 3.0:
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
            "absolute_return_robust_z": round(ret_z, 4),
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
