"""Historical CYT Screening V2 QDR line, without composite indicators."""
from __future__ import annotations

from typing import Any, Iterable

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
