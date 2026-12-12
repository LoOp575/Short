"""ARI Stage 3: GT liquidity-pressure and Monte Carlo probability engine.

Source formulas are transcribed from LoOp575/GT README:
  L = 0.4 * SpotFlow + 0.3 * OIFlow + 0.3 * LiquidationMagnet
  LiquidationMagnet = (ShortLiqAbove - LongLiqBelow) /
                      (ShortLiqAbove + LongLiqBelow)
  muAdjusted = mu + lambda * L
  S_T = S_0 * exp((muAdjusted - 0.5*sigma**2)*T
                  + sigma*sqrt(T)*Z)
  EV = P(TP)*Gain - P(SL)*Loss

GT README does not define feature normalization, lambda calibration, or
pump/sideway/dump thresholds. They are explicit required inputs here.
No liquidation levels or flow values are fabricated by this engine.
"""
from __future__ import annotations

from math import exp, isfinite, log
from random import Random
from statistics import mean, stdev
from typing import Any, Iterable

from ari_stage3_config import (
    GT_DEFAULT_SIMULATIONS,
    GT_MIN_CLOSED_DAILY_CANDLES,
    GT_PRIMARY_HORIZON_DAYS,
)


class Stage3DataError(ValueError):
    """Raised when Stage 3 input data or model parameters are incomplete."""


def _finite(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise Stage3DataError(f"{name} must be a finite number") from None
    if not isfinite(number):
        raise Stage3DataError(f"{name} must be a finite number")
    return number


def liquidation_magnet(short_liq_above: float, long_liq_below: float) -> float:
    """GT liquidation magnet; both inputs must be non-negative same-unit notionals."""
    short_value = _finite(short_liq_above, "short_liq_above")
    long_value = _finite(long_liq_below, "long_liq_below")
    if short_value < 0 or long_value < 0:
        raise Stage3DataError("liquidation notionals cannot be negative")
    denominator = short_value + long_value
    if denominator <= 0:
        raise Stage3DataError("liquidation map has zero total notional")
    return (short_value - long_value) / denominator


def liquidity_pressure(
    spot_flow: float, oi_flow: float, liquidation_magnet_value: float
) -> float:
    """GT weighted liquidity pressure; inputs must already be normalized to [-1, 1]."""
    values = {
        "spot_flow": _finite(spot_flow, "spot_flow"),
        "oi_flow": _finite(oi_flow, "oi_flow"),
        "liquidation_magnet": _finite(liquidation_magnet_value, "liquidation_magnet"),
    }
    for name, value in values.items():
        if value < -1.0 or value > 1.0:
            raise Stage3DataError(f"{name} must be normalized to [-1, 1]")
    return (
        0.4 * values["spot_flow"]
        + 0.3 * values["oi_flow"]
        + 0.3 * values["liquidation_magnet"]
    )


def expected_value(
    probability_tp: float, gain: float, probability_sl: float, loss: float
) -> float:
    """GT EV formula. Gain/loss are positive magnitudes in the same unit."""
    p_tp = _finite(probability_tp, "probability_tp")
    p_sl = _finite(probability_sl, "probability_sl")
    gain_value = _finite(gain, "gain")
    loss_value = _finite(loss, "loss")
    if not 0 <= p_tp <= 1 or not 0 <= p_sl <= 1:
        raise Stage3DataError("TP/SL probabilities must be in [0, 1]")
    if gain_value < 0 or loss_value < 0:
        raise Stage3DataError("gain and loss must be non-negative magnitudes")
    return p_tp * gain_value - p_sl * loss_value


def _closed_closes(
    candles: Iterable[dict[str, Any]], now_ms: int | None
) -> list[float]:
    rows = list(candles)
    if now_ms is None:
        raise Stage3DataError("now_ms is required to verify fully closed daily candles")
    if len(rows) < GT_MIN_CLOSED_DAILY_CANDLES:
        raise Stage3DataError(
            f"Stage 3 requires at least {GT_MIN_CLOSED_DAILY_CANDLES} closed 1D candles"
        )
    closes: list[float] = []
    timestamps: list[int] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or "close" not in row:
            raise Stage3DataError(f"daily candle {index} is missing close")
        close = _finite(row["close"], f"daily candle {index} close")
        if close <= 0:
            raise Stage3DataError(f"daily candle {index} close must be positive")
        closes.append(close)
        stamp = row.get("timestamp", row.get("open_time", row.get("openTime")))
        close_time = row.get("close_time", row.get("closeTime"))
        if stamp is None:
            raise Stage3DataError(f"daily candle {index} is missing its open timestamp")
        stamp_value = int(_finite(stamp, f"daily candle {index} timestamp"))
        timestamps.append(stamp_value)
        if close_time is not None:
            if _finite(close_time, f"daily candle {index} close_time") >= now_ms:
                raise Stage3DataError("still-open daily candle supplied to Stage 3")
        elif stamp_value + 86_400_000 > now_ms:
            raise Stage3DataError("daily candle cannot be verified as closed")
    if len(timestamps) != len(rows):
        raise Stage3DataError("daily candle timestamps must be present on every row")
        if any(b <= a for a, b in zip(timestamps, timestamps[1:])):
            raise Stage3DataError("daily candle timestamps must be strictly increasing")
        if any(b - a != 86_400_000 for a, b in zip(timestamps, timestamps[1:])):
            raise Stage3DataError("daily candle history contains gaps or irregular intervals")
    return closes


def _quantile(values: list[float], q: float) -> float:
    if not values:
        raise Stage3DataError("cannot calculate a quantile from an empty sample")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _scenario_path(paths: list[list[float]], indexes: list[int]) -> list[dict[str, float]]:
    if not indexes:
        return []
    result = []
    horizon = len(paths[0]) - 1
    for day in range(horizon + 1):
        prices = [paths[index][day] for index in indexes]
        result.append({
            "day": day,
            "p10": _quantile(prices, 0.10),
            "median": _quantile(prices, 0.50),
            "p90": _quantile(prices, 0.90),
        })
    return result


def analyze_gt_probability(
    candles_1d: Iterable[dict[str, Any]],
    *,
    spot_flow: float,
    oi_flow: float,
    short_liq_above: float,
    long_liq_below: float,
    lambda_flow: float,
    scenario_band_pct: float,
    horizon_days: int = GT_PRIMARY_HORIZON_DAYS,
    simulations: int = GT_DEFAULT_SIMULATIONS,
    seed: int = 0,
    symbol: str | None = None,
    now_ms: int | None = None,
    tp_probability: float | None = None,
    tp_gain: float | None = None,
    sl_probability: float | None = None,
    sl_loss: float | None = None,
) -> dict[str, Any]:
    """Run GT GBM Monte Carlo and classify terminal outcomes into 3 scenarios.

    Flow inputs are normalized values in [-1, 1], not raw USDT quantities.
    lambda_flow is in daily-return units per unit liquidity pressure.
    scenario_band_pct is the absolute terminal-return boundary separating
    pump/dump from sideway. These are required because GT README does not
    publish calibrated values for them.
    """
    closes = _closed_closes(candles_1d, now_ms)
    if horizon_days < 1 or horizon_days > 30:
        raise Stage3DataError("horizon_days must be between 1 and 30")
    if simulations < 100:
        raise Stage3DataError("simulations must be at least 100")

    lambda_value = _finite(lambda_flow, "lambda_flow")
    band = _finite(scenario_band_pct, "scenario_band_pct") / 100.0
    if band <= 0:
        raise Stage3DataError("scenario_band_pct must be positive")

    returns = [
        log(closes[index] / closes[index - 1])
        for index in range(1, len(closes))
    ]
    sigma = stdev(returns) if len(returns) > 1 else 0.0
    # Convert the sample mean log-return into the GBM arithmetic drift mu.
    mu = mean(returns) + 0.5 * sigma * sigma
    magnet = liquidation_magnet(short_liq_above, long_liq_below)
    pressure = liquidity_pressure(spot_flow, oi_flow, magnet)
    mu_adjusted = mu + lambda_value * pressure
    s0 = closes[-1]

    rng = Random(seed)
    paths: list[list[float]] = []
    terminal_returns: list[float] = []
    for _ in range(simulations):
        path = [s0]
        price = s0
        for _day in range(horizon_days):
            z = rng.gauss(0.0, 1.0)
            price *= exp(
                (mu_adjusted - 0.5 * sigma * sigma)
                + sigma * z
            )
            path.append(price)
        paths.append(path)
        terminal_returns.append(price / s0 - 1.0)

    pump_indexes = [i for i, value in enumerate(terminal_returns) if value >= band]
    dump_indexes = [i for i, value in enumerate(terminal_returns) if value <= -band]
    sideway_indexes = [
        i for i, value in enumerate(terminal_returns) if -band < value < band
    ]
    pump_probability = len(pump_indexes) / simulations
    sideway_probability = len(sideway_indexes) / simulations
    dump_probability = len(dump_indexes) / simulations

    terminal_prices = [path[-1] for path in paths]
    result: dict[str, Any] = {
        "ok": True,
        "stage": 3,
        "model": "ARI-Stage3-GT-Liquidity-GBM",
        "mode": "PROVISIONAL_PARAMETERS",
        "symbol": symbol,
        "horizon_days": horizon_days,
        "simulations": simulations,
        "starting_price": s0,
        "probabilities": {
            "pump": pump_probability,
            "sideway": sideway_probability,
            "dump": dump_probability,
            "sum": pump_probability + sideway_probability + dump_probability,
        },
        "scenarios": {
            "pump": {
                "count": len(pump_indexes),
                "mean_return_pct": mean([terminal_returns[i] for i in pump_indexes]) * 100 if pump_indexes else None,
                "median_terminal_price": _quantile([terminal_prices[i] for i in pump_indexes], 0.5) if pump_indexes else None,
                "path": _scenario_path(paths, pump_indexes),
            },
            "sideway": {
                "count": len(sideway_indexes),
                "mean_return_pct": mean([terminal_returns[i] for i in sideway_indexes]) * 100 if sideway_indexes else None,
                "median_terminal_price": _quantile([terminal_prices[i] for i in sideway_indexes], 0.5) if sideway_indexes else None,
                "path": _scenario_path(paths, sideway_indexes),
            },
            "dump": {
                "count": len(dump_indexes),
                "mean_return_pct": mean([terminal_returns[i] for i in dump_indexes]) * 100 if dump_indexes else None,
                "median_terminal_price": _quantile([terminal_prices[i] for i in dump_indexes], 0.5) if dump_indexes else None,
                "path": _scenario_path(paths, dump_indexes),
            },
        },
        "distribution": {
            "terminal_price_p10": _quantile(terminal_prices, 0.10),
            "terminal_price_p50": _quantile(terminal_prices, 0.50),
            "terminal_price_p90": _quantile(terminal_prices, 0.90),
            "terminal_return_p10_pct": _quantile(terminal_returns, 0.10) * 100,
            "terminal_return_p50_pct": _quantile(terminal_returns, 0.50) * 100,
            "terminal_return_p90_pct": _quantile(terminal_returns, 0.90) * 100,
        },
        "gt_inputs": {
            "spot_flow_normalized": spot_flow,
            "oi_flow_normalized": oi_flow,
            "liquidation_magnet": magnet,
            "short_liq_above": short_liq_above,
            "long_liq_below": long_liq_below,
            "liquidity_pressure": pressure,
            "mu_daily": mu,
            "lambda_flow": lambda_value,
            "mu_adjusted_daily": mu_adjusted,
            "sigma_daily": sigma,
            "scenario_band_pct": scenario_band_pct,
        },
        "limitations": [
            "GT README does not publish calibrated lambda_flow or scenario_band_pct; supplied values remain provisional.",
            "Flow inputs must be normalized to [-1, 1] by a documented data adapter.",
            "Liquidation Magnet requires an actual liquidation-level map; historical force orders are not a substitute.",
            "GBM assumes constant drift and volatility over the forecast horizon.",
        ],
    }

    ev_values = (tp_probability, tp_gain, sl_probability, sl_loss)
    if any(value is not None for value in ev_values):
        if any(value is None for value in ev_values):
            raise Stage3DataError("EV requires all four TP/SL probability and gain/loss inputs")
        result["expected_value"] = expected_value(
            tp_probability, tp_gain, sl_probability, sl_loss
        )
        result["expected_value_status"] = "CALCULATED_FROM_SUPPLIED_TP_SL_INPUTS"
    else:
        result["expected_value"] = None
        result["expected_value_status"] = "OUT_OF_SCOPE_FOR_STAGE3_PRICE_PROBABILITY"

    return result
