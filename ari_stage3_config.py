"""Configuration for ARI Stage 3 GT probability engine.

GT README defines the model equations but does not specify lambda calibration,
flow normalization, or pump/sideway/dump thresholds. Those values must be
supplied explicitly; this module does not silently invent them.
"""
from __future__ import annotations

from typing import Final

# User-approved primary forecast horizon.
GT_PRIMARY_HORIZON_DAYS: Final[int] = 7

# Computational resolution only; this is not a calibrated model parameter.
GT_DEFAULT_SIMULATIONS: Final[int] = 10_000
GT_MIN_CLOSED_DAILY_CANDLES: Final[int] = 31

# The README does not publish a calibrated lambda or scenario boundary.
# Keep both unset until a documented calibration/decision is approved.
GT_LAMBDA_FLOW: Final[float | None] = None
GT_SCENARIO_BAND_PCT: Final[float | None] = None

GT_FLOW_INPUT_RANGE: Final[tuple[float, float]] = (-1.0, 1.0)
