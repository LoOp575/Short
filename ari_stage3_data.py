"""Live market-data adapters for ARI Stage 3.

SpotFlow is derived from Binance Spot daily taker-buy quote volume.
OIFlow is derived from Binance USD-M daily open-interest-value changes.
Liquidation notionals default to CoinBoss's model-estimated price-level map.
They are explicitly marked MODEL_ESTIMATED and never represented as actual
exchange positions or exchange-reported liquidation orders.
"""
from __future__ import annotations

import json
import os
import statistics
import time
from math import isfinite
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


SPOT_BASE_URL = "https://api.binance.com"
FUTURES_BASE_URL = "https://fapi.binance.com"
USER_AGENT = "ARI-SAI-Stage3/1.0"
DAY_MS = 86_400_000


class Stage3AdapterError(RuntimeError):
    """Raised when a live Stage 3 market-data adapter is unavailable or invalid."""


def _get_json(base_url: str, path: str, params: dict, headers: dict | None = None):
    url = base_url + path + "?" + urlencode(params)
    request_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if headers:
        request_headers.update(headers)
    request = Request(url, headers=request_headers)
    try:
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise Stage3AdapterError(f"Stage 3 market-data request failed: {exc}") from exc


def _finite(value, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise Stage3AdapterError(f"{name} must be numeric") from None
    if not isfinite(number):
        raise Stage3AdapterError(f"{name} must be finite")
    return number


def fetch_spot_flow(symbol: str, *, now_ms: int | None = None, window_days: int = 7) -> dict:
    """Quote-volume-weighted taker imbalance over the last closed Spot daily candles.

    SpotFlow = (2 * taker_buy_quote_volume - quote_volume) / quote_volume.
    This is naturally bounded to [-1, 1].
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if window_days < 1 or window_days > 30:
        raise Stage3AdapterError("spot flow window_days must be between 1 and 30")
    raw = _get_json(SPOT_BASE_URL, "/api/v3/klines", {
        "symbol": symbol, "interval": "1d", "limit": window_days + 2,
    })
    if not isinstance(raw, list):
        raise Stage3AdapterError("Unexpected Binance Spot kline response")
    rows = []
    for item in raw:
        if not isinstance(item, list) or len(item) < 11:
            continue
        try:
            close_time = int(item[6])
            quote_volume = _finite(item[7], "spot quote volume")
            taker_buy_quote = _finite(item[10], "spot taker buy quote volume")
        except (TypeError, ValueError):
            continue
        if close_time >= now:
            continue
        if quote_volume <= 0 or taker_buy_quote < 0 or taker_buy_quote > quote_volume * 1.000001:
            continue
        rows.append((quote_volume, taker_buy_quote, close_time))
    rows = rows[-window_days:]
    if len(rows) < min(3, window_days):
        raise Stage3AdapterError("Insufficient closed Spot daily candles for SpotFlow")
    total_quote = sum(row[0] for row in rows)
    total_buy_quote = sum(row[1] for row in rows)
    if total_quote <= 0:
        raise Stage3AdapterError("SpotFlow quote volume is zero")
    value = (2.0 * total_buy_quote - total_quote) / total_quote
    return {
        "value": max(-1.0, min(1.0, value)),
        "method": "7d_quote_volume_weighted_taker_imbalance",
        "window_days": len(rows),
        "last_closed_timestamp_ms": rows[-1][2],
        "quote_volume": total_quote,
        "taker_buy_quote_volume": total_buy_quote,
        "source": "BINANCE_SPOT_1D_KLINES",
    }


def fetch_oi_flow(symbol: str, *, now_ms: int | None = None, history_days: int = 30) -> dict:
    """Normalize daily USD-M open-interest-value change using robust historical z-score.

    For each day, calculate percentage change in sumOpenInterestValue. The
    latest change is centered by the historical median and scaled by 1.4826*MAD.
    The final robust z-score is bounded by z/(1+abs(z)), requiring no arbitrary
    clipping threshold and producing a value in [-1, 1].
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if history_days < 8 or history_days > 30:
        raise Stage3AdapterError("OI history_days must be between 8 and 30")
    raw = _get_json(FUTURES_BASE_URL, "/futures/data/openInterestHist", {
        "symbol": symbol, "period": "1d", "limit": history_days + 1,
    })
    if not isinstance(raw, list):
        raise Stage3AdapterError("Unexpected Binance Futures openInterestHist response")
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            stamp = int(item["timestamp"])
            value = _finite(item["sumOpenInterestValue"], "sumOpenInterestValue")
        except (KeyError, TypeError, ValueError):
            continue
        if stamp + DAY_MS > now or value <= 0:
            continue
        rows.append((stamp, value))
    rows.sort(key=lambda row: row[0])
    if len(rows) < 8:
        raise Stage3AdapterError("Insufficient closed daily open-interest history")
    changes = [
        (rows[index][1] / rows[index - 1][1]) - 1.0
        for index in range(1, len(rows))
        if rows[index - 1][1] > 0
    ]
    if len(changes) < 7:
        raise Stage3AdapterError("Insufficient daily OI changes to normalize OIFlow")
    reference = changes[:-1]
    center = statistics.median(reference)
    mad = statistics.median(abs(value - center) for value in reference)
    scale = 1.4826 * mad
    if scale <= 1e-12:
        scale = statistics.pstdev(reference) if len(reference) > 1 else 0.0
    latest = changes[-1]
    if scale <= 1e-12:
        normalized = 0.0 if abs(latest - center) <= 1e-12 else (1.0 if latest > center else -1.0)
        robust_z = None
    else:
        robust_z = (latest - center) / scale
        normalized = robust_z / (1.0 + abs(robust_z))
    return {
        "value": max(-1.0, min(1.0, normalized)),
        "method": "daily_oi_value_change_robust_mad_z_bounded",
        "latest_change_pct": latest * 100.0,
        "reference_median_change_pct": center * 100.0,
        "robust_z": robust_z,
        "history_days": len(rows),
        "last_closed_timestamp_ms": rows[-1][0],
        "source": "BINANCE_USDM_OPEN_INTEREST_HIST",
    }


def fetch_coinboss_liquidation_notionals(symbol: str, *, now_ms: int | None = None) -> dict:
    """Aggregate CoinBoss model-estimated USD liquidation notional by side.

    CoinBoss exposes 200 price bins. Bins below current price are long
    liquidation estimates; bins at/above current price are short estimates.
    This is explicitly MODEL_ESTIMATED data, not exchange-reported positions.
    """
    normalized = str(symbol).upper().strip()
    if not normalized.endswith("USDT") or len(normalized) <= 4:
        raise Stage3AdapterError("CoinBoss adapter requires a USDT perpetual symbol")
    base_symbol = normalized[:-4]
    payload = _get_json("https://www.coinboss.com/api", "/liq-map", {
        "symbol": base_symbol, "range": "1d",
    })
    if not isinstance(payload, dict):
        raise Stage3AdapterError("CoinBoss liquidation map response must be a JSON object")
    if payload.get("success") is False:
        raise Stage3AdapterError("CoinBoss reports liquidation map unavailable")
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        raise Stage3AdapterError("CoinBoss liquidation map data must be an object")
    returned_symbol = str(data.get("symbol", "")).upper().strip()
    if returned_symbol != normalized:
        raise Stage3AdapterError(
            f"CoinBoss symbol mismatch: expected {normalized}, received {returned_symbol or 'missing'}"
        )
    updated_at = int(_finite(data.get("updatedAt"), "CoinBoss updatedAt"))
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    try:
        max_age = int(os.getenv("ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS", "1800000"))
    except ValueError:
        raise Stage3AdapterError("ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS must be an integer") from None
    if max_age <= 0:
        raise Stage3AdapterError("ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS must be positive")
    age = now - updated_at
    if age < 0 or age > max_age:
        raise Stage3AdapterError("CoinBoss liquidation map is stale or timestamp is in the future")
    current_price = _finite(data.get("currentPrice"), "CoinBoss currentPrice")
    if current_price <= 0:
        raise Stage3AdapterError("CoinBoss currentPrice must be positive")
    bins = data.get("bins")
    if not isinstance(bins, list) or len(bins) < 2:
        raise Stage3AdapterError("CoinBoss liquidation map has insufficient price bins")
    short_total = 0.0
    long_total = 0.0
    valid_bins = 0
    for item in bins:
        if not isinstance(item, dict):
            continue
        price = _finite(item.get("price"), "CoinBoss bin price")
        side = str(item.get("side", "")).lower()
        if side in ("buy",):
            side = "long"
        elif side in ("sell",):
            side = "short"
        if side not in ("long", "short"):
            raise Stage3AdapterError("CoinBoss bin side must be long/short or buy/sell")
        if side == "long" and price >= current_price:
            raise Stage3AdapterError("CoinBoss long liquidation bin is not below current price")
        if side == "short" and price < current_price:
            raise Stage3AdapterError("CoinBoss short liquidation bin is below current price")
        amount = item.get("total")
        if amount is None:
            tiers = item.get("tiers")
            if not isinstance(tiers, dict):
                raise Stage3AdapterError("CoinBoss bin is missing total liquidation notional")
            amount = sum(_finite(value, "CoinBoss tier notional") for value in tiers.values())
        amount = _finite(amount, "CoinBoss bin total")
        if amount < 0:
            raise Stage3AdapterError("CoinBoss bin total cannot be negative")
        if side == "short":
            short_total += amount
        else:
            long_total += amount
        valid_bins += 1
    if valid_bins < 2 or short_total + long_total <= 0:
        raise Stage3AdapterError("CoinBoss liquidation map has no usable long/short notionals")
    return {
        "short_liq_above": short_total,
        "long_liq_below": long_total,
        "quote_asset": "USD",
        "as_of_ms": updated_at,
        "age_ms": age,
        "last_price": current_price,
        "source": "COINBOSS_LIQ_MAP_1D",
        "provider": "CoinBoss",
        "estimate_type": "MODEL_ESTIMATED",
        "unit": "USD_MODEL_ESTIMATED_NOTIONAL",
        "bin_count": valid_bins,
        "range": "1d",
    }


def fetch_liquidation_notionals(symbol: str, *, now_ms: int | None = None) -> dict:
    """Read CoinBoss model estimates, or an explicitly configured custom provider.

    By default, CoinBoss /api/liq-map is aggregated by price side. To override
    CoinBoss, configure ARI_STAGE3_LIQUIDATION_MAP_URL with a URL template containing
    {symbol}. The endpoint must return:
      {
        "short_liq_above": <same-quote-currency notional>,
        "long_liq_below": <same-quote-currency notional>,
        "quote_asset": quote_asset,
        "as_of_ms": <unix milliseconds>,
        "last_price": <optional number>
      }
    Configure ARI_STAGE3_LIQUIDATION_MAP_API_KEY and
    ARI_STAGE3_LIQUIDATION_MAP_KEY_HEADER if the provider requires authentication.
    The custom adapter rejects heatmap intensity, realized liquidation history,
    stale snapshots, and values without an explicit USD or USDT quote unit.
    """
    template = os.getenv("ARI_STAGE3_LIQUIDATION_MAP_URL", "").strip()
    if not template:
        return fetch_coinboss_liquidation_notionals(symbol, now_ms=now_ms)
    try:
        url = template.format(symbol=quote(symbol, safe=""))
    except (KeyError, ValueError):
        raise Stage3AdapterError("Liquidation map URL must contain a valid {symbol} placeholder") from None
    headers = {}
    api_key = os.getenv("ARI_STAGE3_LIQUIDATION_MAP_API_KEY", "").strip()
    if api_key:
        key_header = os.getenv("ARI_STAGE3_LIQUIDATION_MAP_KEY_HEADER", "X-API-KEY").strip()
        headers[key_header] = api_key
    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT, **headers})
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise Stage3AdapterError(f"Liquidation map provider request failed: {exc}") from exc
    if not isinstance(payload, dict):
        raise Stage3AdapterError("Liquidation map provider must return a JSON object")
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        raise Stage3AdapterError("Liquidation map response data must be an object")
    quote_asset = str(data.get("quote_asset", "")).upper()
    if quote_asset not in ("USD", "USDT"):
        raise Stage3AdapterError("Liquidation map must explicitly declare quote_asset=USD or USDT")
    short_value = _finite(data.get("short_liq_above"), "short_liq_above")
    long_value = _finite(data.get("long_liq_below"), "long_liq_below")
    if short_value < 0 or long_value < 0 or short_value + long_value <= 0:
        raise Stage3AdapterError("Liquidation notionals must be non-negative and have a positive total")
    as_of_ms = int(_finite(data.get("as_of_ms"), "as_of_ms"))
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    try:
        max_age = int(os.getenv("ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS", "300000"))
    except ValueError:
        raise Stage3AdapterError("ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS must be an integer") from None
    if max_age <= 0:
        raise Stage3AdapterError("ARI_STAGE3_LIQUIDATION_MAP_MAX_AGE_MS must be positive")
    age = now - as_of_ms
    if age < 0 or age > max_age:
        raise Stage3AdapterError("Liquidation map snapshot is stale or timestamp is in the future")
    return {
        "short_liq_above": short_value,
        "long_liq_below": long_value,
        "quote_asset": "USDT",
        "as_of_ms": as_of_ms,
        "age_ms": age,
        "last_price": data.get("last_price"),
        "source": data.get("source", "CONFIGURED_LIQUIDATION_MAP_PROVIDER"),
        "unit": f"{quote_asset}_NOTIONAL",
        "estimate_type": str(data.get("estimate_type", "PROVIDER_REPORTED")),
    }


def fetch_stage3_flow_inputs(symbol: str, *, now_ms: int | None = None) -> dict:
    """Fetch the Binance SpotFlow and USD-M OIFlow inputs for one Stage 2 PASS coin."""
    return {
        "spot_flow": fetch_spot_flow(symbol, now_ms=now_ms),
        "oi_flow": fetch_oi_flow(symbol, now_ms=now_ms),
    }
