"""Automatic Binance Spot market scanner for ARI-SAI.

Fetches public market data server-side. No API key, account access, or trading.
Only closed native 5m/15m candles are passed into the research engines.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ari_anomaly import analyze_anomalies
from ari_engine import analyze_rebound_sideways
from ari_gateflow import detect_gateflow

BASE_URL = "https://api.binance.com"
STABLE_BASES = {
    "USDC", "BUSD", "FDUSD", "TUSD", "USDP", "DAI", "USDE",
    "USDS", "UST", "USTC", "EUR", "TRY", "BRL", "GBP", "AUD",
}
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")
USER_AGENT = "ARI-SAI-Market-Scanner/1.0"


class MarketDataError(RuntimeError):
    pass


def _get_json(path: str, params: dict[str, Any] | None = None) -> Any:
    query = "?" + urlencode(params) if params else ""
    request = Request(
        BASE_URL + path + query,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise MarketDataError(f"Binance market-data request failed: {exc}") from exc


def market_universe(limit: int = 20) -> list[dict[str, Any]]:
    """Return the most liquid eligible USDT spot pairs from Binance 24h ticker."""
    tickers = _get_json("/api/v3/ticker/24hr")
    if not isinstance(tickers, list):
        raise MarketDataError("Unexpected Binance ticker response")
    eligible: list[dict[str, Any]] = []
    for item in tickers:
        symbol = str(item.get("symbol", ""))
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        if base in STABLE_BASES or base.endswith(LEVERAGED_SUFFIXES):
            continue
        try:
            quote_volume = float(item.get("quoteVolume", 0))
            last_price = float(item.get("lastPrice", 0))
            low_price = float(item.get("lowPrice", last_price))
            change_pct = float(item.get("priceChangePercent", 0))
        except (TypeError, ValueError):
            continue
        if quote_volume <= 0 or last_price <= 0 or low_price <= 0:
            continue
        ticker_rebound = (last_price / low_price - 1.0) * 100.0
        eligible.append({
            "symbol": symbol,
            "last_price": last_price,
            "low_price_24h_ticker": low_price,
            "ticker_rebound_from_24h_low_pct": round(ticker_rebound, 4),
            "change_24h_pct": change_pct,
            "quote_volume_24h": quote_volume,
        })
    # Discover across the eligible USDT universe, not only the largest coins.
    # Prioritize pairs at/above the 3% rebound trigger, then pairs approaching it.
    # Exact qualification is recalculated from native 5m candles by the engine.
    eligible.sort(
        key=lambda row: (
            0 if row["ticker_rebound_from_24h_low_pct"] >= 3.0 else 1,
            abs(row["ticker_rebound_from_24h_low_pct"] - 3.0),
            -row["quote_volume_24h"],
        )
    )
    return eligible[:max(1, min(int(limit), 100))]


def parse_binance_klines(raw: Any, interval_ms: int, *, now_ms: int | None = None) -> list[dict[str, Any]]:
    """Convert Binance kline arrays and discard the still-open candle."""
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if not isinstance(raw, list):
        raise MarketDataError("Unexpected Binance kline response")
    candles: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, list) or len(item) < 11:
            continue
        try:
            open_time = int(item[0])
            close_time = int(item[6])
            row = {
                "timestamp": open_time,
                "close_time": close_time,
                "open": float(item[1]),
                "high": float(item[2]),
                "low": float(item[3]),
                "close": float(item[4]),
                "volume": float(item[5]),
                "quote_volume": float(item[7]),
                "taker_buy_volume": float(item[9]),
                "taker_buy_quote_volume": float(item[10]),
            }
        except (TypeError, ValueError):
            continue
        if close_time >= now:
            continue
        candles.append(row)
    candles.sort(key=lambda row: row["timestamp"])
    return candles


def _fetch_candles(symbol: str, interval: str, limit: int, interval_ms: int) -> list[dict[str, Any]]:
    raw = _get_json("/api/v3/klines", {
        "symbol": symbol, "interval": interval, "limit": limit,
    })
    return parse_binance_klines(raw, interval_ms)


def _scan_one(ticker: dict[str, Any]) -> dict[str, Any]:
    symbol = ticker["symbol"]
    try:
        # 576 x 5m candles provide 48h: 24h for the rolling-low
        # calculation plus the prior 24h in which the rebound event may have begun.
        candles_5m = _fetch_candles(symbol, "5m", 576, 300_000)
        if len(candles_5m) < 576:
            return {
                **ticker, "state": "INSUFFICIENT_DATA",
                "reason": "Not enough closed 5m candles for 48h event history and a complete rolling 24h low.",
                "rebound_sideways": None, "anomaly": None, "gateflow": None,
            }

        stage = analyze_rebound_sideways(
            candles_5m,
            price=ticker["last_price"],
            as_of_ms=int(time.time() * 1000),
            min_rebound_pct=3.0,
        )
        result: dict[str, Any] = {
            **ticker,
            "state": stage.get("state", "UNRESOLVED"),
            "rebound_sideways": stage,
            "anomaly": None,
            "gateflow": {"status": "SKIPPED", "detected": False, "reason": "Waiting for sideways confirmation."},
            "candles_5m": len(candles_5m),
            "candles_15m": 0,
        }
        if stage.get("state") != "SIDEWAYS_CONFIRMED":
            return result

        result["anomaly"] = analyze_anomalies(candles_5m)
        candles_15m = _fetch_candles(symbol, "15m", 110, 900_000)
        result["candles_15m"] = len(candles_15m)
        if len(candles_15m) >= 101:
            result["gateflow"] = detect_gateflow(
                candles_15m,
                vol24_usd=ticker["quote_volume_24h"],
            )
        else:
            result["gateflow"] = {
                "status": "INSUFFICIENT_DATA",
                "detected": False,
                "reason": "Not enough closed native 15m candles for GateFlow.",
            }
        return result
    except (MarketDataError, TypeError, ValueError, KeyError) as exc:
        return {
            **ticker, "state": "SCAN_ERROR", "reason": str(exc),
            "rebound_sideways": None, "anomaly": None, "gateflow": None,
        }


def scan_market(limit: int = 20) -> dict[str, Any]:
    """Scan a liquid USDT spot universe and return ranked ARI-SAI research results."""
    started = time.time()
    universe = market_universe(limit)
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(_scan_one, ticker) for ticker in universe]
        for future in as_completed(futures):
            results.append(future.result())

    def rank(row: dict[str, Any]) -> tuple[int, float, float]:
        gate = row.get("gateflow") or {}
        stage = row.get("rebound_sideways") or {}
        rebound = (stage.get("rebound") or {}).get("rebound_from_24h_low_pct", -999)
        priority = 4 if gate.get("detected") else 3 if stage.get("state") == "SIDEWAYS_CONFIRMED" else 2 if rebound >= 3 else 1
        return (priority, float(rebound or -999), float(row.get("quote_volume_24h", 0)))

    results.sort(key=rank, reverse=True)
    return {
        "ok": True,
        "exchange": "BINANCE_SPOT",
        "quote_asset": "USDT",
        "strategy": "rebound_3pct -> sideways_5m -> CYT_WhaleGlass_anomaly -> GateFlow_15m",
        "scanned_at_ms": int(time.time() * 1000),
        "duration_ms": int((time.time() - started) * 1000),
        "summary": {
            "universe": len(universe),
            "analyzed": len(results),
            "rebound_candidates": sum(
                1 for row in results
                if ((row.get("rebound_sideways") or {}).get("rebound") or {}).get("passed")
            ),
            "sideways_confirmed": sum(1 for row in results if row.get("state") == "SIDEWAYS_CONFIRMED"),
            "gateflow_detected": sum(1 for row in results if (row.get("gateflow") or {}).get("detected")),
            "errors": sum(1 for row in results if row.get("state") == "SCAN_ERROR"),
        },
        "results": results,
        "data_note": "Public Binance Spot data; closed native candles only. No orders are placed.",
    }
