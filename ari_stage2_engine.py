"""ARI Stage 2: daily demand-quality and accumulation confirmation.

Source lineage: CYT Screening V2 (QDR, SDR, standardized P_ACC, instability).
This module adapts the source features to Binance USD-M Futures daily klines.
It is deterministic and performs no network I/O or order execution.

Input contract:
- At least 90 fully closed daily candles, oldest to newest.
- Each candle contains OHLCV, quote volume, trade count and taker-buy base volume.
- Binance snake_case fields and CYT camelCase fields are both accepted.
- The caller is responsible for passing closed candles only; timestamps are
  checked when now_ms is supplied.

Only a CYT-equivalent LONG verdict maps to PASS / forward_to_stage3=True.
Volume-spike diagnostics remain informational, as in CYT volume_robust.py.
"""
from __future__ import annotations

from math import exp, isfinite, log
from statistics import mean, median, pstdev
from typing import Any, Iterable

from ari_stage2_config import (
    DAILY_CANDLE_COUNT,
    DAILY_WINDOW_SIZE,
    P_ACC_PROVISIONAL_INTERCEPT,
    P_ACC_PROVISIONAL_WEIGHTS,
    P_ACC_PROVISIONAL_STATS,
)

EPS = 1e-9
LAMBDA_FLOW = 3.0
ALPHA_NRR = 0.5
BETA_GRR = 0.8
GAMMA_CHURN = 1.1
SAT_K_QDR = 0.45
SAT_K_SDR = 0.12
SAT_K_INSTABILITY = 0.35
ABN_RET_FLOOR = 0.055
G_MAX = 0.90
LONG_SDR = 55.0
LONG_PACC = 0.60
WATCH_SDR = 38.0
WATCH_PACC = 0.50
FILE_AVOID = 55.0
PBAD_AVOID = 0.65
VOLUME_CAP_MULTIPLE = 3.0


class Stage2DataError(ValueError):
    """Raised when the daily history cannot support a reliable Stage 2 score."""


def _number(value: Any, field: str, index: int) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise Stage2DataError(f"daily candle {index}: invalid {field}") from None
    if not isfinite(result):
        raise Stage2DataError(f"daily candle {index}: non-finite {field}")
    return result


def _first(raw: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    return None


def _normalize_candles(
    candles: Iterable[dict[str, Any]], *, now_ms: int | None = None
) -> list[dict[str, float]]:
    raw_rows = list(candles)
    if len(raw_rows) < DAILY_CANDLE_COUNT:
        raise Stage2DataError(
            f"Stage 2 requires {DAILY_CANDLE_COUNT} closed daily candles; "
            f"received {len(raw_rows)}."
        )

    rows: list[dict[str, float]] = []
    for index, raw in enumerate(raw_rows):
        if not isinstance(raw, dict):
            raise Stage2DataError(f"daily candle {index}: expected an object")
        aliases = {
            "open": ("open",),
            "high": ("high",),
            "low": ("low",),
            "close": ("close",),
            "volume": ("volume", "baseVolume"),
            "quote_volume": ("quote_volume", "quoteVolume"),
            "trades": ("trades", "numberOfTrades"),
            "taker_buy_volume": ("taker_buy_volume", "takerBuyBase"),
        }
        row: dict[str, float] = {}
        for field, keys in aliases.items():
            value = _first(raw, *keys)
            if value is None:
                raise Stage2DataError(
                    f"daily candle {index}: missing required {field}"
                )
            row[field] = _number(value, field, index)

        if min(row["open"], row["high"], row["low"], row["close"]) <= 0:
            raise Stage2DataError(f"daily candle {index}: OHLC prices must be positive")
        if row["high"] < max(row["open"], row["close"], row["low"]):
            raise Stage2DataError(f"daily candle {index}: inconsistent high")
        if row["low"] > min(row["open"], row["close"], row["high"]):
            raise Stage2DataError(f"daily candle {index}: inconsistent low")
        if row["volume"] <= 0 or row["quote_volume"] <= 0:
            raise Stage2DataError(f"daily candle {index}: volume must be positive")
        if row["trades"] < 0 or row["taker_buy_volume"] < 0:
            raise Stage2DataError(f"daily candle {index}: invalid trade-side data")
        if row["taker_buy_volume"] > row["volume"] * 1.000001:
            raise Stage2DataError(f"daily candle {index}: taker-buy volume exceeds total volume")

        open_time = _first(raw, "timestamp", "open_time", "openTime")
        close_time = _first(raw, "close_time", "closeTime")
        if open_time is not None:
            row["timestamp"] = _number(open_time, "timestamp", index)
        if close_time is not None:
            row["close_time"] = _number(close_time, "close_time", index)
            if now_ms is not None and row["close_time"] >= now_ms:
                raise Stage2DataError(
                    f"daily candle {index}: still-open daily candle is not allowed"
                )
        rows.append(row)

    # Keep the most recent 90 closed candles, in chronological order.
    rows = rows[-DAILY_CANDLE_COUNT:]
    timestamps = [row.get("timestamp") for row in rows]
    if all(value is not None for value in timestamps):
        stamps = [int(value) for value in timestamps]
        if any(right <= left for left, right in zip(stamps, stamps[1:])):
            raise Stage2DataError("daily candle timestamps must be strictly increasing")
        day_ms = 86_400_000
        if any(right - left != day_ms for left, right in zip(stamps, stamps[1:])):
            raise Stage2DataError("90-day history contains a missing or irregular daily candle")
    return rows


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _sat(value: float) -> float:
    return value / (1.0 + abs(value))


def _pos_sat(value: float) -> float:
    return max(0.0, _sat(value))


def _score100(raw: float, saturation_k: float) -> float:
    raw = max(0.0, raw)
    return 100.0 * raw / (raw + saturation_k)


def _growth(now: float, before: float) -> float:
    return 0.0 if before <= EPS else (now - before) / before


def _sum(rows: list[dict[str, float]], field: str) -> float:
    return sum(row[field] for row in rows)


def _zscore(feature: str, value: float, *, missing: bool = False) -> float:
    if missing:
        return 0.0
    mu, sigma = P_ACC_PROVISIONAL_STATS[feature]
    return _clamp((value - mu) / (sigma if sigma > EPS else 1.0), -4.0, 4.0)


def _sigmoid(value: float) -> float:
    value = _clamp(value, -30.0, 30.0)
    return 1.0 / (1.0 + exp(-value))


def _vwap(rows: list[dict[str, float]], window: int = 20) -> float:
    sample = rows[-window:]
    denominator = _sum(sample, "volume")
    numerator = sum(
        ((row["high"] + row["low"] + row["close"]) / 3.0) * row["volume"]
        for row in sample
    )
    return numerator / denominator if denominator > EPS else sample[-1]["close"]


def _volume_robust_diagnostics(
    current: list[dict[str, float]], previous: list[dict[str, float]]
) -> dict[str, Any]:
    current_volumes = [row["volume"] for row in current]
    previous_volumes = [row["volume"] for row in previous]
    pool = current_volumes + previous_volumes
    cap = VOLUME_CAP_MULTIPLE * median(pool) if pool else 0.0
    raw_growth = _growth(sum(current_volumes), sum(previous_volumes))
    robust_current = sum(min(value, cap) for value in current_volumes)
    robust_previous = sum(min(value, cap) for value in previous_volumes)
    robust_growth = _growth(robust_current, robust_previous)
    total_current = sum(current_volumes)
    return {
        "organic_growth_raw": raw_growth,
        "organic_growth_capped": robust_growth,
        "top_day_share": max(current_volumes) / total_current if total_current > EPS else 0.0,
        "cap_multiple": VOLUME_CAP_MULTIPLE,
        "spike_driven": bool(raw_growth > 0.0 and robust_growth <= 0.0),
        "informational_only": True,
        "note": "Tidak mengubah QDR, SDR, P_ACC, atau verdict; menandai pertumbuhan yang bergantung pada hari ekstrem.",
    }


def _instability(
    rows: list[dict[str, float]], closes: list[float]
) -> dict[str, Any]:
    returns = [
        closes[index] / closes[index - 1] - 1.0
        for index in range(1, len(closes))
        if closes[index - 1] > EPS
    ]
    return_std = pstdev(returns) if len(returns) > 1 else 0.0
    return_threshold = max(2.5 * return_std, ABN_RET_FLOOR)

    log_quote_volume = [log(max(row["quote_volume"], EPS)) for row in rows]
    count = len(log_quote_volume)
    sx = count * (count - 1) / 2.0
    sxx = (count - 1) * count * (2 * count - 1) / 6.0
    sy = sum(log_quote_volume)
    sxy = sum(index * value for index, value in enumerate(log_quote_volume))
    denominator = count * sxx - sx * sx
    if abs(denominator) > EPS:
        slope = (count * sxy - sx * sy) / denominator
        intercept = (sy - slope * sx) / count
        residuals = [
            value - (slope * index + intercept)
            for index, value in enumerate(log_quote_volume)
        ]
    else:
        residuals = [0.0] * count

    residual_std = pstdev(residuals) if len(residuals) > 1 else 0.0
    quote_volume_threshold = 2.5 * residual_std if residual_std > 1e-6 else float("inf")
    event_days = [
        index
        for index in range(max(1, count - DAILY_WINDOW_SIZE), count)
        if (
            abs(closes[index] / closes[index - 1] - 1.0) >= return_threshold
            or abs(residuals[index]) >= quote_volume_threshold
        )
    ]
    event_count = len(event_days)
    if event_count:
        event_magnitude = mean(
            abs(closes[index] / closes[index - 1] - 1.0)
            for index in event_days
            if closes[index - 1] > EPS
        )
        mean_abs_return = mean(abs(value) for value in returns) if returns else 0.0
        correction_magnitude = _sat(
            event_magnitude / (mean_abs_return + EPS)
        )
    else:
        correction_magnitude = 0.0

    clustered = (
        sum(
            1
            for index in event_days
            if any(0 < abs(index - other) <= 2 for other in event_days if other != index)
        ) / event_count
        if event_count >= 2
        else 0.0
    )
    raw_instability = (
        (event_count / 10.0)
        * (0.35 + 0.65 * correction_magnitude)
        * (1.0 + 1.2 * clustered)
    )
    instability_score = _score100(raw_instability, SAT_K_INSTABILITY)
    adverse_probability = _sigmoid(
        (instability_score - 52.0) / 12.0 + 0.5 * clustered
    )
    return {
        "abnormal_events_30d": event_count,
        "correction_magnitude": correction_magnitude,
        "clustered_events": clustered,
        "instability_score": round(instability_score, 2),
        "adverse_probability": round(adverse_probability, 4),
        "return_threshold": return_threshold,
        "quote_volume_residual_threshold": quote_volume_threshold,
        "red_flag": instability_score >= FILE_AVOID or adverse_probability >= PBAD_AVOID,
    }


def analyze_stage2(
    candles: Iterable[dict[str, Any]],
    *,
    symbol: str | None = None,
    market_regime: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Calculate CYT-derived Stage 2 evidence from 90 closed daily Futures candles.

    market_regime is optional and should be a normalized value in [-1, 1]
    supplied by a caller with a documented market-regime calculation. Missing
    regime contributes zero to P_ACC; it is never fabricated.
    """
    rows = _normalize_candles(candles, now_ms=now_ms)
    windows = {
        "baseline": rows[0:30],
        "development": rows[30:60],
        "recent": rows[60:90],
    }
    baseline = windows["baseline"]
    previous = windows["development"]
    current = windows["recent"]

    closes = [row["close"] for row in rows]
    latest_price = closes[-1]
    growth_price = _growth(closes[-1], closes[59])
    growth_quote_volume = _growth(_sum(current, "quote_volume"), _sum(previous, "quote_volume"))
    growth_organic = _growth(_sum(current, "volume"), _sum(previous, "volume"))
    growth_organic_previous = _growth(_sum(previous, "volume"), _sum(baseline, "volume"))
    acceleration = growth_organic - growth_organic_previous
    demand_lead = growth_organic - growth_price
    gap = demand_lead / max(1.0 + growth_price, 0.05)

    current_taker_buy_share = _sum(current, "taker_buy_volume") / max(_sum(current, "volume"), EPS)
    daily_taker_buy_shares = [
        row["taker_buy_volume"] / max(row["volume"], EPS) for row in current
    ]
    participation_growth = _growth(_sum(current, "trades"), _sum(previous, "trades"))
    participation_growth_previous = _growth(_sum(previous, "trades"), _sum(baseline, "trades"))
    flow_stability = exp(
        -LAMBDA_FLOW * max(0.0, participation_growth_previous - participation_growth)
    )
    churn = max(0.0, -participation_growth)

    nrr = _clamp(1.0 + growth_organic, 0.0, 2.0)
    grr = sum(1 for share in daily_taker_buy_shares if share >= 0.50) / DAILY_WINDOW_SIZE
    retention_quality = (
        ALPHA_NRR * (nrr - 1.0)
        + BETA_GRR * grr
        - GAMMA_CHURN * churn
    )

    growth_positive = _pos_sat(growth_organic)
    qdr_raw = (
        growth_positive
        * flow_stability
        * max(1.0 + retention_quality, 0.0)
        * (1.0 + current_taker_buy_share)
    )
    qdr_score = _score100(qdr_raw, SAT_K_QDR)

    acceleration_positive = _pos_sat(acceleration)
    demand_positive = _pos_sat(demand_lead)
    gap_positive = max(0.0, _sat(gap))
    if growth_positive > 0.0 and acceleration_positive > 0.0 and demand_positive > 0.0 and gap_positive > 0.0:
        sdr_raw = (
            growth_positive ** 0.4
            * acceleration_positive ** 0.2
            * demand_positive ** 0.2
            * gap_positive ** 0.2
        )
    else:
        sdr_raw = 0.0
    sdr_score = _score100(sdr_raw, SAT_K_SDR)

    vwap20 = _vwap(rows, 20)
    close_vs_vwap20 = latest_price / vwap20 - 1.0 if vwap20 > EPS else 0.0
    average_quote_volume_30d = mean(row["quote_volume"] for row in current)
    relative_volume = (
        current[-1]["quote_volume"] / average_quote_volume_30d
        if average_quote_volume_30d > EPS
        else 1.0
    )
    regime = _clamp(float(market_regime), -1.0, 1.0) if market_regime is not None else 0.0

    weights = P_ACC_PROVISIONAL_WEIGHTS
    z_value = (
        P_ACC_PROVISIONAL_INTERCEPT
        + weights["organic_growth"] * _zscore("organic_growth", growth_positive)
        + weights["acceleration"] * _zscore("acceleration", acceleration_positive)
        + weights["demand_lead"] * _zscore("demand_lead", gap_positive)
        + weights["taker_buy_share"] * _zscore("taker_buy_share", current_taker_buy_share)
        + weights["flow_stability"] * _zscore("flow_stability", flow_stability)
        + weights["relative_volume"] * _zscore("relative_volume", _sat(relative_volume - 1.0))
        + weights["vwap_distance"] * _zscore("vwap_distance", _sat(close_vs_vwap20))
        + weights["market_regime"] * _zscore("market_regime", regime, missing=market_regime is None)
    )
    p_acc = _sigmoid(z_value)

    instability = _instability(rows, closes)
    billing_distortion = growth_quote_volume > 0.05 and growth_organic <= 0.0
    low_quality_growth = (
        growth_price > 0.05
        and participation_growth < -0.10
        and current_taker_buy_share < 0.47
    )

    # Daily-close confirmation diagnostics. These explain the price/volume
    # structure; the source-faithful CYT decision thresholds remain unchanged.
    green_days = [row for row in current if row["close"] > row["open"]]
    red_days = [row for row in current if row["close"] < row["open"]]
    total_current_volume = _sum(current, "volume")
    green_volume_share = _sum(green_days, "volume") / max(total_current_volume, EPS)
    red_volume_share = _sum(red_days, "volume") / max(total_current_volume, EPS)
    close_positions = [
        (row["close"] - row["low"]) / max(row["high"] - row["low"], EPS)
        for row in current
    ]
    mean_close_position = mean(close_positions)
    closes_above_vwap = sum(
        1 for index, row in enumerate(rows)
        if index >= 60 and row["close"] > _vwap(rows[: index + 1], 20)
    )
    closes_above_vwap_share = closes_above_vwap / DAILY_WINDOW_SIZE
    positive_close_days = sum(
        1 for index in range(1, len(current))
        if current[index]["close"] > current[index - 1]["close"]
    )
    positive_close_share = positive_close_days / (DAILY_WINDOW_SIZE - 1)

    red_flag = bool(instability["red_flag"])
    if low_quality_growth:
        cyt_verdict = "AVOID"
    elif billing_distortion:
        cyt_verdict = "NO_SIGNAL"
    elif red_flag:
        cyt_verdict = "AVOID"
    elif (
        sdr_score >= LONG_SDR
        and p_acc >= LONG_PACC
        and 0.0 < growth_organic <= G_MAX
        and latest_price > vwap20
    ):
        cyt_verdict = "LONG"
    elif sdr_score >= WATCH_SDR and p_acc >= WATCH_PACC:
        cyt_verdict = "WATCH"
    else:
        cyt_verdict = "NEUTRAL"

    if cyt_verdict == "LONG":
        decision = "PASS"
        forward_to_stage3 = True
    elif cyt_verdict == "WATCH":
        decision = "WATCH"
        forward_to_stage3 = False
    else:
        decision = "FAIL"
        forward_to_stage3 = False

    volume_diagnostics = _volume_robust_diagnostics(current, previous)
    reasons: list[str] = [
        f"Organik volume {growth_organic:+.2%}; quote-volume {growth_quote_volume:+.2%}; harga harian {growth_price:+.2%}.",
        f"Taker-buy share {current_taker_buy_share:.2%}; flow stability {flow_stability:.3f}; demand lead {demand_lead:+.2%}.",
        f"QDR {qdr_score:.1f}/100; SDR {sdr_score:.1f}/100; P_ACC {p_acc:.3f}.",
        f"Close vs VWAP-20 {close_vs_vwap20:+.2%}; green-volume share {green_volume_share:.2%}; close-position rata-rata {mean_close_position:.2f}.",
    ]
    if billing_distortion:
        reasons.append("Quote-volume tumbuh tetapi volume dasar tidak tumbuh: billing distortion.")
    if low_quality_growth:
        reasons.append("Harga naik sementara partisipasi turun dan taker-buy lemah: low-quality growth.")
    if red_flag:
        reasons.append("Risiko instability melewati ambang CYT: red-flag.")
    if volume_diagnostics["spike_driven"]:
        reasons.append("Pertumbuhan volume mentah bergantung pada hari ekstrem; diagnostik capped-volume tidak mengonfirmasi pertumbuhan.")
    if decision == "PASS":
        reasons.append("Seluruh syarat CYT LONG terpenuhi; koin ditandai siap diteruskan ke Tahap 3.")
    elif decision == "WATCH":
        reasons.append("Ada sebagian bukti demand, tetapi ambang CYT LONG belum terpenuhi.")
    else:
        reasons.append("Syarat sinyal CYT LONG/WATCH tidak terpenuhi atau terdapat veto kualitas/risiko.")

    return {
        "ok": True,
        "stage": 2,
        "model": "ARI-Stage2-CYT-ScreeningV2",
        "mode": "PROVISIONAL_WEIGHTS",
        "symbol": symbol,
        "decision": decision,
        "cyt_verdict": cyt_verdict,
        "forward_to_stage3": forward_to_stage3,
        "history": {
            "required_closed_daily_candles": DAILY_CANDLE_COUNT,
            "used_closed_daily_candles": len(rows),
            "window_days": DAILY_WINDOW_SIZE,
            "windows": {
                "baseline": {"from_index": 0, "to_index": 29},
                "development": {"from_index": 30, "to_index": 59},
                "recent": {"from_index": 60, "to_index": 89},
            },
        },
        "scores": {
            "demand_quality_qdr": round(qdr_score, 2),
            "demand_quality_raw": round(qdr_raw, 8),
            "signal_demand_sdr": round(sdr_score, 2),
            "signal_demand_raw": round(sdr_raw, 8),
            "probability_accumulation_p_acc": round(p_acc, 4),
            "p_acc_logit": round(z_value, 6),
        },
        "features": {
            "organic_growth_30d": growth_organic,
            "organic_growth_previous_30d": growth_organic_previous,
            "organic_acceleration": acceleration,
            "price_growth_30d": growth_price,
            "quote_volume_growth_30d": growth_quote_volume,
            "demand_lead_vs_price": demand_lead,
            "demand_gap": gap,
            "taker_buy_share_30d": current_taker_buy_share,
            "participation_growth_30d": participation_growth,
            "flow_stability": flow_stability,
            "churn": churn,
            "nrr_analog": nrr,
            "grr_analog": grr,
            "retention_quality": retention_quality,
            "relative_volume_last_day_vs_30d": relative_volume,
            "vwap20": vwap20,
            "close_vs_vwap20": close_vs_vwap20,
            "market_regime": regime,
        },
        "daily_close_confirmation": {
            "latest_close": latest_price,
            "latest_close_above_vwap20": latest_price > vwap20,
            "days_close_above_vwap20": closes_above_vwap,
            "share_close_above_vwap20": closes_above_vwap_share,
            "green_day_volume_share": green_volume_share,
            "red_day_volume_share": red_volume_share,
            "mean_close_position_in_daily_range": mean_close_position,
            "positive_close_day_share": positive_close_share,
        },
        "risk": instability,
        "volume_robustness": volume_diagnostics,
        "filters": {
            "billing_distortion": billing_distortion,
            "low_quality_growth": low_quality_growth,
            "red_flag_excluded": red_flag,
            "above_vwap20": latest_price > vwap20,
            "organic_growth_in_long_range": 0.0 < growth_organic <= G_MAX,
            "provisional_weights": True,
        },
        "weights": {
            "intercept": P_ACC_PROVISIONAL_INTERCEPT,
            **P_ACC_PROVISIONAL_WEIGHTS,
        },
        "weight_lab": {
            "status": "NOT_CALIBRATED",
            "note": "Bobot CYT masih provisional. Hanya boleh diganti setelah data historis ARI Futures lolos seluruh gerbang Weight Lab kronologis.",
        },
        "reasons": reasons,
    }
