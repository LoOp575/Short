"""Historical CYT Screening V2 QDR line, without composite indicators."""
from __future__ import annotations

from typing import Any, Iterable
from math import exp, isfinite

from ari_stage2_config import DAILY_CANDLE_COUNT
from ari_stage2_engine import Stage2DataError, analyze_stage2

DAY_MS = 86_400_000


def build_qdr_history(
    candles: Iterable[dict[str, Any]],
    *,
    points: int = 90,
    symbol: str | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build a rolling QDR series using the unchanged CYT Stage 2 calculation.

    Each point is the QDR score from one 90-closed-daily-candle window.
    Ninety output points therefore require 179 closed daily candles.
    """
    if not isinstance(points, int) or points < 1 or points > 90:
        raise Stage2DataError("QDR history points must be an integer from 1 to 90.")

    rows = list(candles)
    required = DAILY_CANDLE_COUNT + points - 1
    if len(rows) < required:
        raise Stage2DataError(
            f"QDR history requires {required} closed daily candles for "
            f"{points} points; received {len(rows)}."
        )

    rows = rows[-required:]
    series: list[dict[str, float | int]] = []
    previous_time: int | None = None
    for end in range(DAILY_CANDLE_COUNT - 1, len(rows)):
        window = rows[end - DAILY_CANDLE_COUNT + 1 : end + 1]
        candle = rows[end]
        close_time = candle.get("close_time", candle.get("closeTime"))
        if close_time is None:
            raise Stage2DataError(
                f"QDR history candle {end}: close_time is required to timestamp the line."
            )
        try:
            timestamp_ms = int(close_time)
        except (TypeError, ValueError):
            raise Stage2DataError(
                f"QDR history candle {end}: invalid close_time."
            ) from None
        if previous_time is not None and timestamp_ms - previous_time != DAY_MS:
            raise Stage2DataError("QDR history contains a missing or irregular daily close.")
        result = analyze_stage2(
            window,
            symbol=symbol,
            now_ms=now_ms,
        )
        if not result.get("ok"):
            raise Stage2DataError(result.get("reason", "QDR calculation failed."))
        score = float(result["scores"]["demand_quality_qdr"])
        series.append({"time_ms": timestamp_ms, "value": score})
        previous_time = timestamp_ms

    if len(series) != points:
        raise Stage2DataError(
            f"QDR history expected {points} points but calculated {len(series)}."
        )

    return {
        "status": "READY",
        "formula": "CYT_SCREENING_V2_QDR",
        "required_closed_daily_candles": required,
        "used_closed_daily_candles": len(rows),
        "points_count": len(series),
        "latest": series[-1]["value"],
        "points": series,
    }



def build_qdr_timeframe_history(
    candles: Iterable[dict[str, Any]],
    *,
    interval_ms: int,
    points: int = 90,
) -> dict[str, Any]:
    """Build a timeframe-matched display QDR series from closed candles.

    The QDR equation and CYT feature weights are unchanged. For intraday
    display, each point evaluates a rolling 90-bar window with the same
    30/30/30 comparison structure. This display-only series never feeds the
    daily Stage 2 verdict.
    """
    if not isinstance(interval_ms, int) or interval_ms <= 0:
        raise Stage2DataError("QDR interval_ms must be a positive integer.")
    if not isinstance(points, int) or points < 1 or points > 300:
        raise Stage2DataError("Timeframe QDR history points must be an integer from 1 to 300.")

    rows = list(candles)
    required = DAILY_CANDLE_COUNT + points - 1
    if len(rows) < required:
        raise Stage2DataError(
            f"QDR history requires {required} closed candles for {points} points; "
            f"received {len(rows)}."
        )
    rows = rows[-required:]
    normalized: list[dict[str, float | int]] = []
    previous_time: int | None = None
    required_fields = ("open", "high", "low", "close", "volume", "trades", "taker_buy_volume")
    for index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            raise Stage2DataError(f"QDR candle {index}: expected an object.")
        item: dict[str, float | int] = {}
        for field in required_fields:
            try:
                value = float(raw[field])
            except (KeyError, TypeError, ValueError):
                raise Stage2DataError(f"QDR candle {index}: invalid or missing {field}.") from None
            if not isfinite(value):
                raise Stage2DataError(f"QDR candle {index}: non-finite {field}.")
            item[field] = value
        if min(float(item[k]) for k in ("open", "high", "low", "close")) <= 0:
            raise Stage2DataError(f"QDR candle {index}: OHLC prices must be positive.")
        if float(item["volume"]) <= 0 or float(item["taker_buy_volume"]) < 0:
            raise Stage2DataError(f"QDR candle {index}: invalid volume.")
        if float(item["taker_buy_volume"]) > float(item["volume"]) * 1.000001:
            raise Stage2DataError(f"QDR candle {index}: taker-buy volume exceeds total volume.")
        try:
            close_time = int(raw.get("close_time", raw.get("closeTime")))
            open_time = int(raw.get("timestamp", raw.get("open_time", raw.get("openTime"))))
        except (TypeError, ValueError):
            raise Stage2DataError(f"QDR candle {index}: open_time and close_time are required.") from None
        if previous_time is not None and close_time - previous_time != interval_ms:
            raise Stage2DataError("QDR history contains a missing or irregular candle interval.")
        if normalized and open_time - int(normalized[-1]["timestamp"]) != interval_ms:
            raise Stage2DataError("QDR history contains a missing or irregular candle open-time interval.")
        item["timestamp"] = open_time
        item["close_time"] = close_time
        normalized.append(item)
        previous_time = close_time

    series: list[dict[str, float | int]] = []
    for end in range(DAILY_CANDLE_COUNT - 1, len(normalized)):
        window = normalized[end - DAILY_CANDLE_COUNT + 1 : end + 1]
        baseline, previous, current = window[:30], window[30:60], window[60:90]
        sum_field = lambda sample, field: sum(float(row[field]) for row in sample)
        growth = lambda now, before: 0.0 if before <= 1e-9 else (now - before) / before
        organic_growth = growth(sum_field(current, "volume"), sum_field(previous, "volume"))
        organic_growth_previous = growth(sum_field(previous, "volume"), sum_field(baseline, "volume"))
        participation_growth = growth(sum_field(current, "trades"), sum_field(previous, "trades"))
        participation_growth_previous = growth(sum_field(previous, "trades"), sum_field(baseline, "trades"))
        flow_stability = exp(-3.0 * max(0.0, participation_growth_previous - participation_growth))
        churn = max(0.0, -participation_growth)
        taker_share = sum_field(current, "taker_buy_volume") / max(sum_field(current, "volume"), 1e-9)
        nrr = max(0.0, min(2.0, 1.0 + organic_growth))
        grr = sum(
            1 for row in current
            if float(row["taker_buy_volume"]) / max(float(row["volume"]), 1e-9) >= 0.50
        ) / 30.0
        retention_quality = 0.5 * (nrr - 1.0) + 0.8 * grr - 1.1 * churn
        growth_positive = max(0.0, organic_growth / (1.0 + abs(organic_growth)))
        qdr_raw = (
            growth_positive
            * flow_stability
            * max(1.0 + retention_quality, 0.0)
            * (1.0 + taker_share)
        )
        score = 100.0 * max(0.0, qdr_raw) / (max(0.0, qdr_raw) + 0.45)
        series.append({"time_ms": int(window[-1]["timestamp"]), "value": round(score, 2)})

    return {
        "status": "READY",
        "formula": "CYT_SCREENING_V2_QDR",
        "mode": "TIMEFRAME_ADAPTIVE_DISPLAY_ONLY",
        "interval_ms": interval_ms,
        "required_closed_candles": required,
        "used_closed_candles": len(normalized),
        "points_count": len(series),
        "latest": series[-1]["value"],
        "points": series,
        "stage2_daily_verdict_unchanged": True,
    }
