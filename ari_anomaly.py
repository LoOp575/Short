"""ARI-SAI anomaly features ported/adapted from CYT FP Live and WhaleGlass.

All windows consume closed, chronological 5m candles supplied by the caller.
This module never fabricates 1m bars or infers real taker flow from candle bodies.
"""
from __future__ import annotations

from math import exp, isfinite, log, sqrt
from statistics import median
from typing import Any, Iterable

EPS = 1e-12


def _finite(value: Any) -> float | None:
    try:
        out = float(value)
        return out if isfinite(out) else None
    except (TypeError, ValueError):
        return None


def _validate(candles: Iterable[dict[str, Any]]) -> list[dict[str, float]]:
    rows: list[dict[str, float]] = []
    previous_ts = 0
    for index, item in enumerate(candles):
        if not isinstance(item, dict):
            raise ValueError(f"candle {index} must be an object")
        ts = _finite(item.get("timestamp", item.get("open_time", item.get("time"))))
        o, h, low, close, volume = (_finite(item.get(k)) for k in ("open", "high", "low", "close", "volume"))
        if ts is None or ts <= 0 or int(ts) <= previous_ts:
            raise ValueError(f"candle {index} timestamp must be positive and strictly increasing (Unix ms)")
        if None in (o, h, low, close, volume):
            raise ValueError(f"candle {index} requires finite OHLCV values")
        if min(o, h, low, close) <= 0 or volume < 0 or h < max(o, close, low) or low > min(o, close):
            raise ValueError(f"candle {index} has invalid OHLCV geometry")
        tb = _finite(item.get("taker_buy_volume", item.get("takerBuyBase")))
        quote = _finite(item.get("quote_volume", item.get("quoteVolume")))
        if tb is None:
            raise ValueError(f"candle {index} requires genuine taker_buy_volume / takerBuyBase")
        if tb < 0 or tb > volume + 1e-9:
            raise ValueError(f"candle {index} taker buy volume must be between 0 and total volume")
        if quote is not None and quote < 0:
            raise ValueError(f"candle {index} quote volume cannot be negative")
        rows.append({
            "timestamp": int(ts), "open": o, "high": h, "low": low,
            "close": close, "volume": volume, "taker_buy": tb,
            "quote_volume": quote if quote is not None else volume * close,
        })
        previous_ts = int(ts)
    if len(rows) < 30:
        raise ValueError("at least 30 closed 5m candles are required for anomaly analysis")
    return rows


def _cvd_imbalance(rows: list[dict[str, float]], decay: float) -> float:
    """CYT fp_live._exp_cvd: exponentially weighted taker delta / base volume."""
    numerator = denominator = 0.0
    for age, row in enumerate(reversed(rows)):
        vol = row["volume"]
        if vol <= EPS:
            continue
        weight = exp(-decay * age)
        numerator += weight * (2.0 * row["taker_buy"] - vol)
        denominator += weight * vol
    return max(-1.0, min(1.0, numerator / denominator)) if denominator > EPS else 0.0


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _population_sd(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    avg = _mean(values)
    return sqrt(sum((x - avg) ** 2 for x in values) / len(values))


def _zscore_prior(prior: list[float], current: float) -> float | None:
    if len(prior) < 20:
        return None
    center = median(prior)
    mad = median([abs(x - center) for x in prior])
    scale = 1.4826 * mad
    if scale <= EPS:
        sd = _population_sd(prior)
        scale = sd if sd > EPS else EPS
    return (current - center) / scale


def analyze_anomalies(candles: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = _validate(candles)
    # Latest closed candle is the observation; every baseline excludes it.
    latest = rows[-1]
    prior = rows[:-1]

    volume_z = _zscore_prior([r["volume"] for r in prior[-60:]], latest["volume"])
    quote_z = _zscore_prior([r["quote_volume"] for r in prior[-60:]], latest["quote_volume"])

    # CYT FP Live 5m-only fallback: 5m=last bar, 15m=last 3 bars,
    # 30m=last 6 bars, 2h=last 24 bars. No synthetic 1m series.
    cvd = {
        "5m": _cvd_imbalance(rows[-1:], 0.0),
        "15m": _cvd_imbalance(rows[-3:], 0.20),
        "30m": _cvd_imbalance(rows[-6:], 0.14),
        "2h": _cvd_imbalance(rows[-24:], 0.045),
    }
    aligned_buy = sum(1 for value in cvd.values() if value > 0.03)
    aligned_sell = sum(1 for value in cvd.values() if value < -0.03)
    cvd_direction = "BUY" if aligned_buy >= 3 else "SELL" if aligned_sell >= 3 else "MIXED"

    # WhaleGlass flow.ts: delta = 2*takerBuy - totalVolume,
    # dominance = |delta|/volume; USD magnitude compared with prior median.
    delta_base = 2.0 * latest["taker_buy"] - latest["volume"]
    dominance = abs(delta_base) / max(latest["volume"], EPS)
    delta_usd = abs(delta_base) * latest["close"]
    prior_delta_usd = [
        abs(2.0 * r["taker_buy"] - r["volume"]) * r["close"]
        for r in prior[-96:]
    ]
    flow_baseline_ready = len(prior_delta_usd) >= 96
    baseline_delta_usd = median(prior_delta_usd) if flow_baseline_ready else None
    flow_outlier = (
        flow_baseline_ready
        and baseline_delta_usd is not None
        and baseline_delta_usd > EPS
        and dominance >= 0.25
        and delta_usd >= 2.5 * baseline_delta_usd
    )

    # CYT fp_live 15m passive absorption guard adapted to 5m bars:
    # 15m flow = last 3 x 5m bars; sigma_15m = stdev(5m log returns)*sqrt(3).
    recent3 = rows[-3:]
    ret_15m = log(max(recent3[-1]["close"], EPS) / max(recent3[0]["open"], EPS))
    returns = [
        log(rows[i]["close"] / rows[i - 1]["close"])
        for i in range(max(1, len(rows) - 25), len(rows))
        if rows[i - 1]["close"] > EPS
    ]
    sigma_5m = _population_sd(returns)
    sigma_15m = max(sigma_5m * sqrt(3.0), EPS)
    rel_volume_15m = _mean([r["volume"] for r in recent3]) / max(
        _mean([r["volume"] for r in rows[-24:]]), EPS
    )
    cvd_15m = cvd["15m"]
    absorption_index = 0.0
    absorption_side = "NONE"
    progress = 1.0
    expected_move = 0.0
    strength = 0.0
    if abs(cvd_15m) >= 0.14 and rel_volume_15m >= 0.95:
        flow_direction = 1.0 if cvd_15m > 0 else -1.0
        expected_move = abs(cvd_15m) * 1.15 * sigma_15m
        progress = max(0.0, min(1.0, (flow_direction * ret_15m) / max(expected_move, EPS)))
        strength = max(0.0, min(1.0, (abs(cvd_15m) - 0.14) / 0.32)) * max(
            0.70, min(1.25, rel_volume_15m / 1.25)
        )
        absorption_index = max(0.0, min(1.0, strength * (1.0 - progress)))
        if absorption_index >= 0.38:
            absorption_side = "BUY" if cvd_15m < 0 else "SELL"

    # Screening V2's VWAP/RVOL context only. Daily QDR/SDR/P_ACC weights are
    # intentionally not applied to 5m data because their original windows/stats differ.
    sample20 = rows[-20:]
    vwap_den = sum(r["volume"] for r in sample20)
    vwap = (
        sum(((r["high"] + r["low"] + r["close"]) / 3.0) * r["volume"] for r in sample20)
        / vwap_den if vwap_den > EPS else latest["close"]
    )
    vwap_distance_pct = (latest["close"] / max(vwap, EPS) - 1.0) * 100.0
    rvol = latest["quote_volume"] / max(_mean([r["quote_volume"] for r in prior[-20:]]), EPS)

    flags = []
    if volume_z is not None and volume_z >= 3.0:
        flags.append("ABNORMAL_BASE_VOLUME")
    if quote_z is not None and quote_z >= 3.0:
        flags.append("ABNORMAL_QUOTE_VOLUME")
    if flow_outlier:
        flags.append("AGGRESSIVE_TAKER_FLOW_OUTLIER")
    if absorption_side == "BUY":
        flags.append("POSSIBLE_BUY_ABSORPTION")
    elif absorption_side == "SELL":
        flags.append("POSSIBLE_SELL_ABSORPTION")

    if absorption_side != "NONE":
        classification = "POSSIBLE_ACCUMULATION" if absorption_side == "BUY" else "POSSIBLE_DISTRIBUTION"
    elif flow_outlier and delta_base > 0:
        classification = "ABNORMAL_BUY_PRESSURE"
    elif flow_outlier and delta_base < 0:
        classification = "ABNORMAL_SELL_PRESSURE"
    elif flags:
        classification = "ABNORMAL_VOLUME_OR_FLOW"
    elif cvd_direction == "BUY":
        classification = "BUY_FLOW_ALIGNED"
    elif cvd_direction == "SELL":
        classification = "SELL_FLOW_ALIGNED"
    else:
        classification = "UNRESOLVED"

    return {
        "state": classification,
        "timeframe": "5m",
        "observation_timestamp_ms": latest["timestamp"],
        "flags": flags,
        "volume": {
            "base_volume_robust_z": round(volume_z, 4) if volume_z is not None else None,
            "quote_volume_robust_z": round(quote_z, 4) if quote_z is not None else None,
            "relative_quote_volume_20": round(rvol, 4),
        },
        "taker_flow": {
            "delta_base": round(delta_base, 10),
            "delta_usd": round(delta_usd, 4),
            "dominance": round(dominance, 6),
            "side": "BUY" if delta_base > 0 else "SELL" if delta_base < 0 else "NEUTRAL",
            "baseline_median_delta_usd_prior_96": round(baseline_delta_usd, 4) if baseline_delta_usd is not None else None,
            "baseline_samples": len(prior_delta_usd),
            "baseline_required": 96,
            "baseline_ready": flow_baseline_ready,
            "is_outlier": flow_outlier,
            "thresholds": {"dominance_min": 0.25, "median_multiple": 2.5},
        },
        "cvd": {
            "imbalance": {key: round(value, 6) for key, value in cvd.items()},
            "aligned_direction": cvd_direction,
            "buy_windows": aligned_buy,
            "sell_windows": aligned_sell,
            "source_timeframe": "5m_only",
            "synthetic_1m_used": False,
        },
        "absorption": {
            "side": absorption_side,
            "index": round(absorption_index, 6),
            "progress": round(progress, 6),
            "expected_move_log_return": round(expected_move, 10),
            "strength": round(strength, 6),
            "relative_volume_15m": round(rel_volume_15m, 6),
            "is_hypothesis_not_proof": True,
        },
        "market_context": {
            "vwap_20": round(vwap, 10),
            "vwap_distance_pct": round(vwap_distance_pct, 6),
            "rvol_quote_20": round(rvol, 6),
        },
        "formula_provenance": {
            "cyt_fp_live_sha": "96280f87cb5e684fd119547ecb23ace0560405a8",
            "cyt_screening_v2_sha": "c2d94f49db50a390ad8303b74631c65f112fa3bf",
            "whaleglass_flow_sha": "baa3c237a94962e1c03872a75990d711966b0381",
            "cyt_absorption_adaptation": "5m-only fallback; sigma_15m from trailing 5m log-return population std * sqrt(3)",
            "screening_v2_usage": "VWAP/RVOL context only; daily QDR/SDR/P_ACC not applied to 5m",
        },
        "risk_note": "Absorption is a statistical hypothesis, not proof of hidden orders or an entry signal.",
    }
