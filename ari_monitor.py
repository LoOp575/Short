"""Post-sideways event monitor for ARI-SAI.

Finds the first confirmed post-rebound consolidation window, freezes its range,
then evaluates only later closed native 5m candles. Rules are provisional and
produce research states, never trade instructions.
"""
from __future__ import annotations

from statistics import median
from typing import Any

from ari_engine import (
    _clean_candles,
    _returns,
    candles_after_event,
    efficiency_ratio,
    variance_ratio,
)

INTERVAL_MS = 300_000
MONITOR_VERSION = "ari_post_sideways_rules_v1"


def _open_time(row: dict[str, Any]) -> int:
    return int(row.get("timestamp", row.get("open_time", row.get("time", 0))))


def _close_time(row: dict[str, Any]) -> int:
    opened = _open_time(row)
    return int(row.get("close_time", opened + INTERVAL_MS - 1))


def _contiguous(rows: list[dict[str, Any]]) -> bool:
    if len(rows) < 2:
        return True
    try:
        stamps = [_open_time(row) for row in rows]
    except (TypeError, ValueError):
        return False
    return all(b - a == INTERVAL_MS for a, b in zip(stamps, stamps[1:]))


def _range_pct(rows: list[dict[str, float]]) -> float:
    if not rows or rows[-1]["close"] <= 0:
        return 0.0
    return (max(row["high"] for row in rows) - min(row["low"] for row in rows)) / rows[-1]["close"] * 100.0


def _volume_robust_zscore(baseline: list[float], current: float) -> float | None:
    if len(baseline) < 30:
        return None
    center = median(baseline)
    mad = median([abs(value - center) for value in baseline])
    scale = 1.4826 * mad
    if scale <= 1e-12:
        # A small percentage floor prevents a few prior spikes from defining
        # the scale when the dominant historical regime is perfectly flat.
        scale = max(abs(center) * 0.05, 1e-12)
    return (current - center) / scale


def _activity_confirmation(
    rows: list[dict[str, float]],
    breakout_indices: tuple[int, int],
    direction: str,
) -> dict[str, Any]:
    first, second = breakout_indices
    shares = [rows[index]["taker_buy_volume"] for index in (first, second)]
    volumes = [rows[index]["volume"] for index in (first, second)]
    known_flow = all(value >= 0 for value in shares)
    total_volume = sum(volumes)
    buy_share = (
        sum(min(volumes[i], shares[i]) for i in range(2)) / total_volume
        if known_flow and total_volume > 0 else None
    )
    baseline = [row["volume"] for row in rows[max(0, first - 96):first]]
    z_scores = [
        _volume_robust_zscore(baseline, rows[index]["volume"])
        for index in (first, second)
    ]
    flow_pass = (
        buy_share is not None
        and ((direction == "UP" and buy_share >= 0.55)
             or (direction == "DOWN" and buy_share <= 0.45))
    )
    volume_pass = all(value is not None and value >= 1.5 for value in z_scores)
    return {
        "confirmed": bool(flow_pass and volume_pass),
        "taker_buy_share": round(buy_share, 6) if buy_share is not None else None,
        "volume_robust_z": [round(value, 4) if value is not None else None for value in z_scores],
        "volume_baseline_samples": len(baseline),
        "volume_baseline_required": 30,
        "flow_available": known_flow,
        "flow_pass": flow_pass,
        "volume_pass": volume_pass,
        "threshold_status": "PROVISIONAL_NEEDS_EVENT_CONDITIONED_CALIBRATION",
    }


def monitor_post_sideways(
    candles: list[dict[str, Any]],
    stage: dict[str, Any] | None,
    *,
    er_threshold: float = 0.20,
    vr_threshold: float = 0.86,
    compression_threshold: float = 0.80,
) -> dict[str, Any]:
    """Monitor the first confirmed post-rebound sideways range and its later bars."""
    stage = stage or {}
    event = stage.get("event") or {}
    try:
        event_ts = int(event.get("timestamp_ms") or 0)
    except (TypeError, ValueError):
        event_ts = 0

    base = {
        "version": MONITOR_VERSION,
        "state": "WAITING_FOR_EVENT",
        "direction": None,
        "event_timestamp_ms": event_ts or None,
        "anchor": None,
        "latest_closed_candle_ms": None,
        "bars_after_anchor": 0,
        "activity_confirmation": None,
        "reason_codes": [],
        "threshold_status": "PROVISIONAL_NEEDS_EVENT_CONDITIONED_BACKTEST",
        "is_trade_signal": False,
    }
    if event_ts <= 0:
        base["reason_codes"].append("CONFIRMED_REBOUND_EVENT_REQUIRED")
        return base

    try:
        pre_event = [
            row for row in candles
            if _close_time(row) < event_ts
        ][-72:]
        post_event_raw = candles_after_event(candles, event_ts, INTERVAL_MS)
    except (TypeError, ValueError):
        base["state"] = "INVALID_CANDLE_TIMESTAMPS"
        base["reason_codes"].append("INVALID_OR_MISSING_CANDLE_TIMESTAMPS")
        return base

    pre_rows = _clean_candles(pre_event)
    rows = _clean_candles(post_event_raw)
    if len(rows) < 30:
        base["state"] = "WAITING_FOR_POST_REBOUND_HISTORY"
        base["reason_codes"].append("AT_LEAST_30_POST_EVENT_CLOSED_5M_CANDLES_REQUIRED")
        base["available_post_event_candles"] = len(rows)
        base["required_post_event_candles"] = 30
        return base

    baseline_ranges = []
    for end in range(11, len(pre_rows)):
        sample = pre_rows[end - 11:end + 1]
        if _contiguous(sample):
            baseline_ranges.append(_range_pct(sample))
    if len(baseline_ranges) < 12:
        base["state"] = "WAITING_FOR_SIDEWAYS_BASELINE"
        base["reason_codes"].append("INSUFFICIENT_PRE_EVENT_RANGE_BASELINE")
        base["baseline_windows"] = len(baseline_ranges)
        base["required_baseline_windows"] = 12
        return base

    baseline_median = median(baseline_ranges)
    anchor = None
    for end in range(24, len(rows)):
        sample_25 = rows[end - 24:end + 1]
        recent_12 = rows[end - 11:end + 1]
        if not _contiguous(sample_25):
            continue
        closes_13 = [row["close"] for row in rows[end - 12:end + 1]]
        closes_25 = [row["close"] for row in sample_25]
        er = efficiency_ratio(_returns(closes_13))
        vr = variance_ratio(_returns(closes_25), q=4)
        range_pct = _range_pct(recent_12)
        compression = range_pct / baseline_median if baseline_median > 1e-12 else 1.0
        if er <= er_threshold and vr <= vr_threshold and compression <= compression_threshold:
            anchor = {
                "start_ms": _open_time(recent_12[0]),
                "end_ms": _close_time(recent_12[-1]),
                "range_high": max(row["high"] for row in recent_12),
                "range_low": min(row["low"] for row in recent_12),
                "bars": 12,
                "metrics": {
                    "efficiency_ratio_12": round(er, 6),
                    "variance_ratio_5m_q4": round(vr, 6),
                    "range_pct_12bars": round(range_pct, 6),
                    "baseline_range_median_pct": round(baseline_median, 6),
                    "range_compression_ratio": round(compression, 6),
                },
                "thresholds": {
                    "efficiency_ratio_max": er_threshold,
                    "variance_ratio_5m_max": vr_threshold,
                    "range_compression_ratio_max": compression_threshold,
                },
                "selection": "first_confirmed_post_rebound_sideways_window",
            }
            anchor_end_index = end
            break

    if anchor is None:
        base["state"] = "WAITING_FOR_SIDEWAYS_ANCHOR"
        base["reason_codes"].append("NO_QUALIFYING_POST_REBOUND_SIDEWAYS_WINDOW")
        return base

    after = rows[anchor_end_index + 1:]
    base["anchor"] = anchor
    base["bars_after_anchor"] = len(after)
    base["latest_closed_candle_ms"] = _close_time(rows[-1])
    base["range_position"] = (
        "ABOVE" if rows[-1]["close"] > anchor["range_high"]
        else "BELOW" if rows[-1]["close"] < anchor["range_low"]
        else "INSIDE"
    )
    if not after:
        base["state"] = "SIDEWAYS_MONITORING"
        base["reason_codes"].append("ANCHOR_CONFIRMED_AWAITING_SUBSEQUENT_CANDLES")
        return base

    high = float(anchor["range_high"])
    low = float(anchor["range_low"])
    close_values = [row["close"] for row in after]
    confirmed_breaks: list[dict[str, Any]] = []
    failed_breaks: list[dict[str, Any]] = []

    # Walk forward chronologically. A structural break needs two consecutive
    # closed closes outside the frozen range plus directional flow and volume.
    for j in range(1, len(after)):
        previous_close, current_close = close_values[j - 1], close_values[j]
        direction = (
            "UP" if previous_close > high and current_close > high
            else "DOWN" if previous_close < low and current_close < low
            else None
        )
        if direction:
            global_indices = (anchor_end_index + 1 + j - 1, anchor_end_index + 1 + j)
            activity = _activity_confirmation(rows, global_indices, direction)
            if activity["confirmed"]:
                confirmed_breaks.append({
                    "direction": direction,
                    "timestamp_ms": _close_time(after[j]),
                    "first_close_ms": _close_time(after[j - 1]),
                    "price": current_close,
                    "activity": activity,
                })

    # A breakout attempt that closes back inside the frozen range within
    # three closed bars is recorded as failed, not silently relabelled sideways.
    for j, close in enumerate(close_values):
        if close > high:
            direction = "UP"
        elif close < low:
            direction = "DOWN"
        else:
            continue
        for k in range(j + 1, min(len(after), j + 4)):
            if low <= close_values[k] <= high:
                failed_breaks.append({
                    "direction": direction,
                    "timestamp_ms": _close_time(after[k]),
                    "attempt_timestamp_ms": _close_time(after[j]),
                    "returned_close": close_values[k],
                })
                break

    latest_confirmed = confirmed_breaks[-1] if confirmed_breaks else None
    latest_failure = failed_breaks[-1] if failed_breaks else None

    # A confirmed break in the opposite direction after an earlier confirmed
    # break is a structural reversal of the initial breakout.
    if len(confirmed_breaks) >= 2:
        first_direction = confirmed_breaks[0]["direction"]
        opposite = next((item for item in confirmed_breaks[1:] if item["direction"] != first_direction), None)
        if opposite:
            base["state"] = "REVERSAL_CONFIRMED"
            base["direction"] = opposite["direction"]
            base["breakout_history"] = confirmed_breaks
            base["activity_confirmation"] = opposite["activity"]
            base["reason_codes"].append("OPPOSITE_RANGE_BREAK_AFTER_CONFIRMED_BREAKOUT")
            return base

    last_close = close_values[-1]
    latest_close_ms = _close_time(rows[-1])

    # The current candle's state takes precedence over older failed attempts.
    if last_close > high or last_close < low:
        direction = "UP" if last_close > high else "DOWN"
        if latest_confirmed and latest_confirmed["timestamp_ms"] == latest_close_ms:
            base["direction"] = direction
            base["breakout"] = latest_confirmed
            base["activity_confirmation"] = latest_confirmed["activity"]
            base["state"] = "BREAKOUT_CONFIRMED" if direction == "UP" else "BEARISH_BREAKDOWN_CONFIRMED"
            base["reason_codes"].append("TWO_CLOSED_RANGE_BREAKS_WITH_FLOW_AND_VOLUME_CONFIRMATION")
            return base
        base["direction"] = direction
        base["state"] = "BREAKOUT_PENDING_ACTIVITY"
        base["reason_codes"].append("PRICE_OUTSIDE_RANGE_WITHOUT_FULL_TWO_BAR_ACTIVITY_CONFIRMATION")
        if len(after) >= 2 and (
            (direction == "UP" and close_values[-2] > high)
            or (direction == "DOWN" and close_values[-2] < low)
        ):
            base["reason_codes"].append("TWO_CLOSES_PRESENT_ACTIVITY_CONFIRMATION_INCOMPLETE")
            global_indices = (len(rows) - 2, len(rows) - 1)
            base["activity_confirmation"] = _activity_confirmation(rows, global_indices, direction)
        return base

    if latest_failure and (
        not latest_confirmed or latest_failure["timestamp_ms"] > latest_confirmed["timestamp_ms"]
    ):
        base["direction"] = latest_failure["direction"]
        base["failed_attempt"] = latest_failure
        base["state"] = (
            "FAILED_UPSIDE_BREAKOUT" if latest_failure["direction"] == "UP"
            else "FAILED_DOWNSIDE_BREAKOUT"
        )
        base["reason_codes"].append("RANGE_EXCURSION_RETURNED_INSIDE_WITHIN_THREE_CLOSED_BARS")
        return base

    if latest_confirmed:
        base["direction"] = latest_confirmed["direction"]
        base["breakout"] = latest_confirmed
        base["activity_confirmation"] = latest_confirmed["activity"]
        base["state"] = (
            "BREAKOUT_CONFIRMED" if latest_confirmed["direction"] == "UP"
            else "BEARISH_BREAKDOWN_CONFIRMED"
        )
        base["reason_codes"].append("TWO_CLOSED_RANGE_BREAKS_WITH_FLOW_AND_VOLUME_CONFIRMATION")
        return base

    if latest_failure:
        base["direction"] = latest_failure["direction"]
        base["failed_attempt"] = latest_failure
        base["state"] = (
            "FAILED_UPSIDE_BREAKOUT" if latest_failure["direction"] == "UP"
            else "FAILED_DOWNSIDE_BREAKOUT"
        )
        base["reason_codes"].append("RANGE_EXCURSION_RETURNED_INSIDE_WITHIN_THREE_CLOSED_BARS")
        return base

    base["state"] = "SIDEWAYS_MONITORING"
    base["reason_codes"].append("NO_CONFIRMED_RANGE_BREAK")
    return base
