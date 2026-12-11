"""WhaleGlass GateFlow port for native 15m candles.

Source: WhaleGlass src/lib/market/gateflow.ts at commit
0a247bbceb27921bc81423185e3c056edcc78b84.
This module is a deterministic research detector. It does not fetch data,
persist alerts, or execute trades.
"""
from __future__ import annotations

from math import isfinite, sqrt
from statistics import median
from typing import Any, Iterable

SOURCE = {
    "repository": "LoOp575/whaleglass",
    "path": "src/lib/market/gateflow.ts",
    "commit": "0a247bbceb27921bc81423185e3c056edcc78b84",
}
INTERVAL_MS = 15 * 60 * 1000
STATS_WIN = 96
MIN_SAMPLES = 40
SELL_MULT = 3.0
MFI_MAX = 30.0
RECLAIM_RATIO = 0.6
MAX_CHASE = 0.01
WAIT_CANDLES = 3
SCAN_DEPTH = 8
MAX_LATE_MS = 60 * 60 * 1000
Z_TIER_UP = 2.0
MIN_VOL24_USD = 1_000_000.0
MIN_AGE_MS = 10 * 24 * 60 * 60 * 1000


def _number(value: Any, field: str, index: int) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"candle {index} requires numeric {field}") from None
    if not isfinite(result):
        raise ValueError(f"candle {index} requires finite {field}")
    return result


def _validate(candles: Iterable[dict[str, Any]]) -> list[dict[str, float]]:
    rows: list[dict[str, float]] = []
    previous = 0
    for i, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise ValueError(f"candle {i} must be an object")
        ts = _number(candle.get("timestamp", candle.get("open_time", candle.get("time"))), "timestamp", i)
        if ts <= previous:
            raise ValueError(f"candle {i} timestamp must be positive and strictly increasing (Unix ms)")
        if rows and int(ts) - int(previous) != INTERVAL_MS:
            raise ValueError("GateFlow requires contiguous native 15m candles")
        row = {"timestamp": ts}
        for key in ("open", "high", "low", "close", "volume"):
            row[key] = _number(candle.get(key), key, i)
        tb = candle.get("taker_buy_volume", candle.get("takerBuyBase"))
        if tb is None:
            raise ValueError(f"candle {i} requires genuine taker_buy_volume / takerBuyBase")
        row["taker_buy_volume"] = _number(tb, "taker_buy_volume", i)
        quote = candle.get("quote_volume", candle.get("quoteVolume"))
        row["quote_volume"] = _number(quote, "quote_volume", i) if quote is not None else row["volume"] * row["close"]
        if min(row["open"], row["high"], row["low"], row["close"]) <= 0 or row["volume"] < 0:
            raise ValueError(f"candle {i} has invalid OHLCV values")
        if row["high"] < max(row["open"], row["close"], row["low"]) or row["low"] > min(row["open"], row["close"]):
            raise ValueError(f"candle {i} has invalid OHLCV geometry")
        if not 0 <= row["taker_buy_volume"] <= row["volume"] + 1e-9:
            raise ValueError(f"candle {i} taker buy volume must be between 0 and total volume")
        if row["quote_volume"] < 0:
            raise ValueError(f"candle {i} quote_volume cannot be negative")
        rows.append(row)
        previous = int(ts)
    return rows


def _gross_flow(candle: dict[str, float]) -> tuple[float, float]:
    volume = candle["volume"]
    share = max(0.0, min(1.0, candle["taker_buy_volume"] / volume)) if volume > 0 else 0.0
    buy = candle["quote_volume"] * share
    return buy, max(0.0, candle["quote_volume"] - buy)


def _mfi14(candles: list[dict[str, float]], index: int) -> float | None:
    window = candles[max(0, index - 14): index + 1]
    if len(window) < 15:
        return None
    positive = negative = 0.0
    for previous, current in zip(window, window[1:]):
        tp0 = (previous["high"] + previous["low"] + previous["close"]) / 3.0
        tp1 = (current["high"] + current["low"] + current["close"]) / 3.0
        money_flow = tp1 * current["volume"]
        if tp1 > tp0:
            positive += money_flow
        elif tp1 < tp0:
            negative += money_flow
    if positive + negative <= 0:
        return None
    if negative <= 0:
        return 100.0
    if positive <= 0:
        return 0.0
    return round((100.0 - 100.0 / (1.0 + positive / negative)) * 10.0) / 10.0


def _z_at(values: list[float], index: int) -> float | None:
    window = values[max(0, index - STATS_WIN):index]
    if len(window) < MIN_SAMPLES:
        return None
    mean = sum(window) / len(window)
    sd = sqrt(sum((x - mean) ** 2 for x in window) / len(window))
    return (values[index] - mean) / sd if sd > 0 else None


def detect_gateflow(
    candles: Iterable[dict[str, Any]],
    *,
    now_ms: int | None = None,
    onboard_ts_ms: int | None = None,
    vol24_usd: float | None = None,
) -> dict[str, Any]:
    """Detect the latest actionable sell-spike -> reclaim pattern on 15m data."""
    from time import time

    rows = _validate(candles)
    now = int(now_ms if now_ms is not None else time() * 1000)
    closed = [c for c in rows if c["timestamp"] + INTERVAL_MS <= now]
    n = len(closed)
    if n < STATS_WIN + WAIT_CANDLES + 2:
        return {"status": "INSUFFICIENT_DATA", "detected": False, "required_closed_candles": STATS_WIN + WAIT_CANDLES + 2, "available_closed_candles": n}

    flows = [_gross_flow(c) for c in closed]
    buys = [x[0] for x in flows]
    sells = [x[1] for x in flows]
    newest = n - 1
    oldest = max(STATS_WIN + WAIT_CANDLES, newest - SCAN_DEPTH + 1)

    for k in range(newest, oldest - 1, -1):
        close_ts = int(closed[k]["timestamp"] + INTERVAL_MS)
        if now - close_ts > MAX_LATE_MS:
            break
        for j in range(k - 1, max(k - WAIT_CANDLES, STATS_WIN) - 1, -1):
            baseline = sells[j - STATS_WIN:j]
            if len(baseline) < MIN_SAMPLES:
                continue
            med = median(baseline)
            if med <= 0 or sells[j] < SELL_MULT * med:
                continue
            mfi = _mfi14(closed, j)
            if mfi is None or not mfi < MFI_MAX:
                continue
            measured_vol24 = vol24_usd
            if measured_vol24 is None:
                measured_vol24 = sum(c["quote_volume"] for c in closed[max(0, j - 95):j + 1])
            measured_vol24 = float(measured_vol24)
            if not isfinite(measured_vol24) or measured_vol24 < MIN_VOL24_USD:
                continue
            if onboard_ts_ms is not None and closed[j]["timestamp"] - float(onboard_ts_ms) < MIN_AGE_MS:
                continue
            if buys[k] < RECLAIM_RATIO * sells[j]:
                continue
            if closed[k]["close"] <= closed[j]["close"]:
                continue
            if closed[k]["close"] > closed[j]["close"] * (1.0 + MAX_CHASE):
                continue

            z_buy = _z_at(buys, k)
            z_sell = _z_at(sells, j)
            tier = "HOT" if mfi < 10 else "ALERT" if mfi < 20 else "WATCH"
            tier_up = bool(z_buy is not None and z_buy >= Z_TIER_UP and tier != "HOT")
            if tier_up:
                tier = {"WATCH": "ALERT", "ALERT": "HOT"}[tier]
            window = closed[max(0, k - 95):k + 1]
            low24 = min(c["low"] for c in window)
            high24 = max(c["high"] for c in window)
            spike_close = closed[j]["close"]
            entry_close = closed[k]["close"]
            return {
                "status": "DETECTED",
                "detected": True,
                "timeframe": "15m",
                "source": SOURCE,
                "pattern": "SELL_SPIKE_RECLAIM",
                "spike_index": j,
                "reclaim_index": k,
                "spike_timestamp": int(closed[j]["timestamp"]),
                "reclaim_timestamp": int(closed[k]["timestamp"]),
                "reclaim_close_timestamp": close_ts,
                "price": entry_close,
                "spike_close": spike_close,
                "mfi14": mfi,
                "gross_sell_usd": sells[j],
                "gross_buy_usd": buys[k],
                "sell_multiple": round(sells[j] / med, 2),
                "buy_sell_ratio": round(buys[k] / sells[j], 3) if sells[j] else None,
                "buy_zscore": round(z_buy, 2) if z_buy is not None else None,
                "sell_zscore": round(z_sell, 2) if z_sell is not None else None,
                "tier": tier,
                "tier_up_by_buy_zscore": tier_up,
                "volume_24h_usd": measured_vol24,
                "rise_from_spike_pct": round((entry_close / spike_close - 1.0) * 100.0, 4),
                "lag_candles": k - j,
                "low_24h": low24,
                "high_24h": high24,
                "checks": {
                    "sell_spike_3x_median": True,
                    "mfi14_below_30": True,
                    "volume_24h_at_least_1m_usd": True,
                    "coin_age_at_least_10d": None if onboard_ts_ms is None else True,
                    "reclaim_buy_at_least_60pct": True,
                    "close_above_spike_close": True,
                    "chase_at_most_1pct": True,
                },
                "notes": [
                    "MFI(14) dihitung dari 15 candle 15m tertutup; memakai base volume.",
                    "Z-score pembelian hanya menaikkan tier, bukan syarat deteksi.",
                    "Jika onboard_ts_ms tidak diberikan, pemeriksaan umur koin dilewati.",
                    "Deteksi ini adalah pola historis, bukan instruksi entry atau bukti hidden orders.",
                ],
            }
    return {
        "status": "NO_PATTERN",
        "detected": False,
        "timeframe": "15m",
        "source": SOURCE,
        "scanned_closed_candles": n,
        "scan_depth": SCAN_DEPTH,
    }
