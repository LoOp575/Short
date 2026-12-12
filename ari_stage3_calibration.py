"""Chronological calibration helpers for the GT Stage 3 drift adjustment."""
from __future__ import annotations

from math import isfinite
from statistics import mean, stdev
from math import log
from typing import Any


class Stage3CalibrationError(ValueError):
    pass


def _number(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise Stage3CalibrationError(f"{field} must be numeric") from None
    if not isfinite(result):
        raise Stage3CalibrationError(f"{field} must be finite")
    return result


def calibrate_lambda_walk_forward(
    samples: list[dict[str, Any]], *, min_samples: int = 200, train_fraction: float = 0.70
) -> dict[str, Any]:
    """Fit lambda from chronological historical liquidity-pressure samples.

    Each row must contain:
      liquidity_pressure: historical L in [-1, 1]
      forward_log_return_7d: realized next-seven-day log return
      baseline_log_return_7d: baseline expected seven-day log return estimated
        using information available at that row's timestamp only.

    lambda is fitted on the earliest training segment by OLS:
      lambda = sum(L * (realized - baseline)) / (7 * sum(L^2))
    The later holdout segment is evaluated without shuffling. A candidate is
    accepted only if it improves holdout MSE over the neutral-lambda baseline.
    Samples with snapshot_date are split by distinct UTC dates, keeping every
    same-day cross-sectional observation on the same side of the holdout.
    At least 30 distinct dates are required in that mode.
    This helper never writes the candidate into production configuration.
    """
    if not isinstance(samples, list) or len(samples) < min_samples:
        raise Stage3CalibrationError(f"At least {min_samples} chronological samples are required")
    if not 0.5 <= train_fraction <= 0.85:
        raise Stage3CalibrationError("train_fraction must be between 0.50 and 0.85")
    rows = []
    dated_rows = True
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict):
            raise Stage3CalibrationError(f"sample {index} must be an object")
        pressure = _number(sample.get("liquidity_pressure"), "liquidity_pressure")
        realized = _number(sample.get("forward_log_return_7d"), "forward_log_return_7d")
        baseline = _number(sample.get("baseline_log_return_7d"), "baseline_log_return_7d")
        if not -1.0 <= pressure <= 1.0:
            raise Stage3CalibrationError("liquidity_pressure must be in [-1, 1]")
        sample_date = sample.get("snapshot_date")
        if sample_date is None:
            dated_rows = False
        rows.append((pressure, realized, baseline, str(sample_date) if sample_date is not None else None))

    if dated_rows:
        dates = sorted({row[3] for row in rows})
        if len(dates) < 30:
            raise Stage3CalibrationError("At least 30 distinct snapshot dates are required for chronological calibration")
        split_date_index = int(len(dates) * train_fraction)
        train_dates = set(dates[:split_date_index])
        train = [row[:3] for row in rows if row[3] in train_dates]
        validation = [row[:3] for row in rows if row[3] not in train_dates]
    else:
        split = int(len(rows) * train_fraction)
        train = [row[:3] for row in rows[:split]]
        validation = [row[:3] for row in rows[split:]]
    denominator = 7.0 * sum(pressure * pressure for pressure, _, _ in train)
    if denominator <= 1e-12:
        raise Stage3CalibrationError("Training liquidity pressure has no variation")
    candidate = sum(
        pressure * (realized - baseline)
        for pressure, realized, baseline in train
    ) / denominator
    baseline_errors = [(realized - baseline) ** 2 for _, realized, baseline in validation]
    adjusted_errors = [
        (realized - (baseline + 7.0 * candidate * pressure)) ** 2
        for pressure, realized, baseline in validation
    ]
    baseline_mse = mean(baseline_errors)
    adjusted_mse = mean(adjusted_errors)
    improvement = 0.0 if baseline_mse <= 0 else (baseline_mse - adjusted_mse) / baseline_mse
    return {
        "status": "CANDIDATE_ACCEPTABLE" if adjusted_mse < baseline_mse else "RETAIN_NEUTRAL",
        "lambda_candidate": candidate,
        "train_samples": len(train),
        "validation_samples": len(validation),
        "baseline_mse": baseline_mse,
        "adjusted_mse": adjusted_mse,
        "relative_mse_improvement": improvement,
        "chronological_split": True,
        "shuffled": False,
        "production_promoted": False,
    }


def derive_scenario_band_pct(closes: list[float], *, horizon_days: int = 7) -> dict[str, Any]:
    """Derive a transparent one-standard-deviation historical simple-return band.

    Uses all available overlapping horizon simple returns from closed daily closes,
    matching the terminal simple-return classifier in the Monte Carlo engine.
    This is a descriptive volatility band, not a trained or guaranteed boundary.
    """
    if horizon_days < 1:
        raise Stage3CalibrationError("horizon_days must be positive")
    prices = [_number(value, "close") for value in closes]
    if any(value <= 0 for value in prices):
        raise Stage3CalibrationError("daily closes must be positive")
    if len(prices) < horizon_days + 3:
        raise Stage3CalibrationError("Not enough daily closes to derive the scenario band")
    returns = [
        (prices[index] / prices[index - horizon_days]) - 1.0
        for index in range(horizon_days, len(prices))
    ]
    band = stdev(returns) * 100.0 if len(returns) > 1 else abs(returns[0]) * 100.0
    if not isfinite(band) or band <= 0:
        raise Stage3CalibrationError("Historical scenario band is zero or invalid")
    return {
        "scenario_band_pct": band,
        "method": "one_standard_deviation_over_7d_simple_returns",
        "horizon_days": horizon_days,
        "observations": len(returns),
        "production_parameter": False,
    }
