"""Configuration for ARI Short Stage 2 (CYT Screening V2).

The values below are copied as provisional starting weights from CYT Screening V2.
They are NOT production-calibrated weights. Stage 2 must keep the model in
provisional mode until ARI Futures historical data passes the Weight Lab gates.

The calculation engine lives in ari_stage2_engine.py. These constants preserve
the source CYT Screening V2 provisional weights and feature standardization.
"""

from __future__ import annotations

from typing import Final


# Stage 2 uses 90 fully closed daily candles, split into three chronological
# windows. The currently forming daily candle must never count toward 90.
DAILY_CANDLE_COUNT: Final[int] = 90
DAILY_WINDOW_SIZE: Final[int] = 30
DAILY_WINDOWS: Final[tuple[tuple[int, int], ...]] = (
    (0, 30),   # baseline
    (30, 60),  # change / development
    (60, 90),  # most recent period
)

# CYT Screening V2 P_ACC provisional feature weights.
# These weights are starting points for ARI's chronological walk-forward
# calibration, not approved production weights.
P_ACC_PROVISIONAL_WEIGHTS: Final[dict[str, float]] = {
    "organic_growth": 0.90,
    "acceleration": 0.60,
    "demand_lead": 0.70,
    "taker_buy_share": 0.60,
    "flow_stability": 0.50,
    "relative_volume": 0.40,
    "vwap_distance": 0.40,
    "market_regime": 0.30,
}
P_ACC_PROVISIONAL_INTERCEPT: Final[float] = -0.55

# CYT Screening V2 provisional standardization statistics (mean, population std).
# Feature names map to the normalized features used by the P_ACC sigmoid.
P_ACC_PROVISIONAL_STATS: Final[dict[str, tuple[float, float]]] = {
    "organic_growth": (0.25, 0.25),
    "acceleration": (0.25, 0.25),
    "demand_lead": (0.15, 0.20),
    "taker_buy_share": (0.50, 0.10),
    "flow_stability": (0.80, 0.20),
    "relative_volume": (0.0, 0.50),
    "vwap_distance": (0.0, 0.50),
    "market_regime": (0.0, 0.50),
}

# Weight Lab acceptance gates. A failed gate means retain neutral weights and
# do not promote the provisional candidate to production.
WEIGHT_LAB_GATES: Final[dict[str, float | int]] = {
    "minimum_samples": 200,
    "minimum_auc": 0.60,
    "minimum_precision": 0.55,
    "minimum_brier_improvement_vs_neutral": 0.01,
    "validation_method": "chronological_walk_forward",
    "shuffle_time_series": False,
}

# Stage 2 evidence groups. These are routing labels, not additional weights.
STAGE2_EVIDENCE_GROUPS: Final[dict[str, tuple[str, ...]]] = {
    "buy_pressure": ("taker_buy_share", "demand_lead"),
    "organic_demand": ("organic_growth", "acceleration", "flow_stability"),
    "volume_support": ("relative_volume",),
    "price_confirmation": ("vwap_distance", "market_regime"),
}


def has_complete_daily_history(candle_count: int) -> bool:
    """Return True only when at least 90 closed daily candles are available."""
    return candle_count >= DAILY_CANDLE_COUNT


def split_daily_history(candles: list[object]) -> dict[str, list[object]]:
    """Split chronological candles (oldest first) into three 30-candle windows.

    Extra candles are trimmed to the most recent 90. Callers must pass CLOSED
    candles only and ensure they are sorted oldest-to-newest.
    """
    if len(candles) < DAILY_CANDLE_COUNT:
        raise ValueError(
            f"Stage 2 requires {DAILY_CANDLE_COUNT} closed daily candles; "
            f"received {len(candles)}."
        )

    recent = candles[-DAILY_CANDLE_COUNT:]
    return {
        "baseline": recent[0:30],
        "development": recent[30:60],
        "recent": recent[60:90],
    }
