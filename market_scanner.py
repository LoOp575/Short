"""Automatic Binance USD-M perpetual futures scanner for ARI-SAI.

Discovers every eligible USDT perpetual contract, then analyzes all pairs
whose live 24h ticker shows at least a 3% rebound from its 24h low.
Stage 1 uses closed native 15m candles; post-confirmation analysis may use 5m/15m data; Stage 2 verdict uses 90 closed native 1d candles; the standalone QDR line builds 90 rolling points when 179 closed daily candles are available.
"""
from __future__ import annotations

import json
import os
import time
from math import log
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ari_anomaly import analyze_anomalies
from ari_engine import analyze_rebound_sideways, candles_after_event
from ari_gateflow import detect_gateflow
from ari_lifecycle import build_event_lifecycle
from ari_classifier import classify_behavior
from ari_monitor import monitor_post_sideways
from ari_memory import persist_scan_event
from ari_stage2_engine import analyze_stage2, Stage2DataError
from ari_qdr_history import build_qdr_history, build_qdr_timeframe_history
from ari_stage3_engine import analyze_gt_probability, Stage3DataError, liquidation_magnet, liquidity_pressure
from ari_stage3_data import (
    Stage3AdapterError,
    fetch_spot_flow,
    fetch_oi_flow,
    fetch_liquidation_notionals,
)
from ari_stage3_calibration import derive_scenario_band_pct, Stage3CalibrationError
from ari_stage3_memory import persist_stage3_daily_sample, complete_stage3_forward_outcomes

BASE_URL = "https://fapi.binance.com"
FUTURES_BASE_URLS = (BASE_URL, "https://fapi1.binance.com")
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


def _get_futures_json(path: str, params: dict[str, Any] | None = None) -> Any:
    """Fetch Futures data with bounded retry and official-host failover."""
    query = "?" + urlencode(params) if params else ""
    last_error: Exception | None = None
    for host_index, base_url in enumerate(FUTURES_BASE_URLS):
        url = base_url + path + query
        for attempt in range(3):
            request = Request(
                url,
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            )
            try:
                with urlopen(request, timeout=12) as response:
                    return json.loads(response.read().decode("utf-8"))
            except HTTPError as exc:
                last_error = exc
                # Binance 418/429 can be host-specific. Move to the documented
                # alternate Futures hostname before declaring the whole scan down.
                if exc.code in (418, 429) and host_index + 1 < len(FUTURES_BASE_URLS):
                    if exc.code == 429:
                        retry_after = exc.headers.get("Retry-After") if exc.headers else None
                        try:
                            delay = min(max(float(retry_after), 0.25), 8.0) if retry_after else 0.5
                        except (TypeError, ValueError):
                            delay = 0.5
                        time.sleep(delay)
                    break
                retryable = exc.code == 429 or exc.code in (500, 502, 503, 504)
                if not retryable or attempt == 2:
                    raise MarketDataError(
                        f"Binance USD-M Futures request failed: HTTP {exc.code}"
                    ) from exc
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = min(max(float(retry_after), 0.25), 8.0) if retry_after else (0.5 * (2 ** attempt))
                except (TypeError, ValueError):
                    delay = 0.5 * (2 ** attempt)
                time.sleep(delay)
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt == 2:
                    break
                time.sleep(0.5 * (2 ** attempt))
    if isinstance(last_error, HTTPError):
        raise MarketDataError(
            f"Binance USD-M Futures request failed after official-host failover: HTTP {last_error.code}"
        ) from last_error
    raise MarketDataError(
        f"Binance USD-M Futures request failed after official-host failover: {last_error}"
    ) from last_error

def market_universe() -> list[dict[str, Any]]:
    """Return every trading USDT-margined perpetual with >=3% 24h-low rebound.

    There is deliberately no volume, ranking, or candidate-count cutoff.
    Exchange metadata defines the eligible contract universe; the 24h ticker
    is only a cheap discovery prefilter. The exact rebound is rechecked from
    closed native 15m candles by the research engine.
    """
    exchange = _get_futures_json("/fapi/v1/exchangeInfo")
    tickers = _get_futures_json("/fapi/v1/ticker/24hr")
    if not isinstance(exchange, dict) or not isinstance(exchange.get("symbols"), list):
        raise MarketDataError("Unexpected Binance Futures exchangeInfo response")
    if not isinstance(tickers, list):
        raise MarketDataError("Unexpected Binance Futures 24h ticker response")

    eligible_contracts = {
        str(item.get("symbol", ""))
        for item in exchange["symbols"]
        if item.get("status") == "TRADING"
        and item.get("contractType") == "PERPETUAL"
        and item.get("quoteAsset") == "USDT"
        and str(item.get("symbol", "")).endswith("USDT")
        and str(item.get("symbol", ""))[:-4] not in STABLE_BASES
        and not str(item.get("symbol", ""))[:-4].endswith(LEVERAGED_SUFFIXES)
    }

    candidates: list[dict[str, Any]] = []
    for item in tickers:
        symbol = str(item.get("symbol", ""))
        if symbol not in eligible_contracts:
            continue
        try:
            quote_volume = float(item.get("quoteVolume", 0))
            last_price = float(item.get("lastPrice", 0))
            low_price = float(item.get("lowPrice", 0))
            change_pct = float(item.get("priceChangePercent", 0))
        except (TypeError, ValueError):
            continue
        if last_price <= 0 or low_price <= 0:
            continue
        ticker_rebound = (last_price / low_price - 1.0) * 100.0
        if ticker_rebound < 3.0:
            continue
        candidates.append({
            "symbol": symbol,
            "last_price": last_price,
            "low_price_24h_ticker": low_price,
            "ticker_rebound_from_24h_low_pct": round(ticker_rebound, 4),
            "change_24h_pct": change_pct,
            "quote_volume_24h": quote_volume,
        })

    # Sort only for presentation. Sorting never removes a qualifying contract.
    candidates.sort(
        key=lambda row: (
            -row["ticker_rebound_from_24h_low_pct"],
            -row["quote_volume_24h"],
        )
    )
    return candidates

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
                "trades": int(item[8]),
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
    raw = _get_futures_json("/fapi/v1/klines", {
        "symbol": symbol, "interval": interval, "limit": limit,
    })
    return parse_binance_klines(raw, interval_ms)


def fetch_qdr_indicator_history(
    symbol: str,
    *,
    interval: str = "1d",
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Fetch closed Futures candles and build a timeframe-matched display QDR line."""
    normalized = str(symbol or "").strip().upper()
    if not normalized.endswith("USDT") or not normalized[:-4].isalnum() or not (3 <= len(normalized) <= 34):
        raise MarketDataError("Symbol must be a Binance USD-M USDT perpetual, for example BTCUSDT.")

    interval_ms_map = {
        "15m": 900_000,
        "1h": 3_600_000,
        "4h": 14_400_000,
        "1d": 86_400_000,
    }
    if interval not in interval_ms_map:
        raise MarketDataError("QDR interval must be one of 15m, 1h, 4h, or 1d.")

    current_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    interval_ms = interval_ms_map[interval]
    points = 90 if interval == "1d" else 300
    raw_limit = 180 if interval == "1d" else 400
    candles = _fetch_candles(normalized, interval, raw_limit, interval_ms)
    try:
        if interval == "1d":
            # Preserve exact parity with the existing daily Stage 2 QDR.
            history = build_qdr_history(
                candles,
                points=90,
                symbol=normalized,
                now_ms=current_ms,
            )
        else:
            history = build_qdr_timeframe_history(
                candles,
                interval_ms=interval_ms,
                points=points,
            )
    except Stage2DataError as exc:
        return {
            "status": "INSUFFICIENT_HISTORY",
            "formula": "CYT_SCREENING_V2_QDR",
            "mode": "TIMEFRAME_ADAPTIVE_DISPLAY_ONLY" if interval != "1d" else "DAILY_STAGE2_PARITY",
            "symbol": normalized,
            "interval": interval,
            "required_closed_candles": 179 if interval == "1d" else 389,
            "available_closed_candles": len(candles),
            "reason": str(exc),
            "points": [],
        }
    return {
        "symbol": normalized,
        "interval": interval,
        "mode": "DAILY_STAGE2_PARITY" if interval == "1d" else "TIMEFRAME_ADAPTIVE_DISPLAY_ONLY",
        **history,
    }

def _scan_one(ticker: dict[str, Any]) -> dict[str, Any]:
    symbol = ticker["symbol"]
    try:
        # Native 15m candles cover the rolling 24h low window plus post-event
        # observation with fewer requests/data points than 5m-only analysis.
        # 115 bars cover 28.75h; 113 closed bars cover the rolling 24h
        # window plus enough bars for post-trigger variance-ratio sampling.
        stage_interval_ms = 900_000
        candles_stage1 = _fetch_candles(symbol, "15m", 115, stage_interval_ms)
        required_stage1_candles = (86_400_000 // stage_interval_ms) + 17
        if len(candles_stage1) < required_stage1_candles:
            return {
                **ticker, "state": "INSUFFICIENT_DATA",
                "reason": (
                    f"Closed 15m history is incomplete: {len(candles_stage1)} available, "
                    f"{required_stage1_candles} required for a full rolling 24h window and post-event observation."
                ),
                "required_candles": required_stage1_candles,
                "usable_candles": len(candles_stage1),
                "timeframe": "15m",
                "rebound_sideways": None, "anomaly": None,
                "behavior": classify_behavior(None), "gateflow": None,
            }

        stage = analyze_rebound_sideways(
            candles_stage1,
            price=ticker["last_price"],
            as_of_ms=int(candles_stage1[-1]["close_time"]),
            min_rebound_pct=3.0,
            interval_ms=stage_interval_ms,
        )
        result: dict[str, Any] = {
            **ticker,
            "state": stage.get("state", "UNRESOLVED"),
            "rebound_sideways": stage,
            "anomaly": None,
            "behavior": classify_behavior(stage),
            "post_sideways": {
                "state": "WAITING_FOR_SIDEWAYS_CONFIRMATION",
                "reason": "The post-sideways monitor starts only after Stage 1 confirms consolidation.",
            },
            "gateflow": {"status": "SKIPPED", "detected": False, "reason": "Waiting for sideways confirmation."},
            "candles_5m": 0,
            "candles_15m": len(candles_stage1),
            "stage1_candles_15m": len(candles_stage1),
            "stage1_timeframe": "15m",
            "stage2": {
                "stage": 2,
                "decision": "NOT_ELIGIBLE_STAGE1",
                "forward_to_stage3": False,
                "reason": "Tahap 2 hanya berjalan setelah Tahap 1 mengonfirmasi rebound dan sideways.",
            },
            "stage3": {
                "stage": 3,
                "model": "ARI-Stage3-GT-Liquidity-GBM",
                "status": "NOT_ELIGIBLE_STAGE2",
                "probability_ready": False,
                "reason": "Tahap 3 hanya menerima koin yang PASS dari Tahap 2.",
            },
        }
        if stage.get("state") == "SIDEWAYS_CONFIRMED":
            try:
                candles_1d = _fetch_candles(symbol, "1d", 180, 86_400_000)
                result["candles_1d"] = len(candles_1d)
                stage2_now_ms = int(time.time() * 1000)
                result["stage2"] = analyze_stage2(
                    candles_1d,
                    symbol=symbol,
                    now_ms=stage2_now_ms,
                )
                try:
                    result["stage2"]["qdr_history"] = build_qdr_history(
                        candles_1d,
                        points=90,
                        symbol=symbol,
                        now_ms=stage2_now_ms,
                    )
                except Stage2DataError as exc:
                    result["stage2"]["qdr_history"] = {
                        "status": "INSUFFICIENT_HISTORY",
                        "formula": "CYT_SCREENING_V2_QDR",
                        "required_closed_daily_candles": 179,
                        "available_closed_daily_candles": len(candles_1d),
                        "reason": str(exc),
                        "points": [],
                    }
                if result["stage2"].get("forward_to_stage3") is True:
                    now_ms = int(time.time() * 1000)
                    stage3_candles = candles_1d[-90:]
                    result["candles_1d_chart"] = [
                        {key: candle[key] for key in ("timestamp", "open", "high", "low", "close")}
                        for candle in stage3_candles
                    ]
                    stage3_inputs: dict[str, Any] = {}
                    missing: list[str] = []

                    try:
                        stage3_inputs["spot_flow"] = fetch_spot_flow(symbol, now_ms=now_ms)
                    except Stage3AdapterError as exc:
                        missing.append("SpotFlow: " + str(exc))
                    try:
                        stage3_inputs["oi_flow"] = fetch_oi_flow(symbol, now_ms=now_ms)
                    except Stage3AdapterError as exc:
                        missing.append("OIFlow: " + str(exc))
                    try:
                        stage3_inputs["liquidation_map"] = fetch_liquidation_notionals(symbol, now_ms=now_ms)
                    except Stage3AdapterError as exc:
                        missing.append("Liquidation Map: " + str(exc))

                    lambda_raw = os.getenv("ARI_STAGE3_LAMBDA_FLOW", "").strip()
                    lambda_flow = None
                    if lambda_raw:
                        try:
                            lambda_flow = float(lambda_raw)
                        except ValueError:
                            missing.append("Lambda: ARI_STAGE3_LAMBDA_FLOW must be numeric")
                    else:
                        missing.append("Lambda: belum ada hasil kalibrasi walk-forward di ARI_STAGE3_LAMBDA_FLOW")

                    band_raw = os.getenv("ARI_STAGE3_SCENARIO_BAND_PCT", "").strip()
                    scenario_band_pct = None
                    band_meta = None
                    if band_raw:
                        try:
                            scenario_band_pct = float(band_raw)
                            if scenario_band_pct <= 0:
                                raise ValueError
                            band_meta = {"method": "explicit_environment_parameter", "production_parameter": True}
                        except ValueError:
                            missing.append("Scenario band: ARI_STAGE3_SCENARIO_BAND_PCT harus angka positif")
                    else:
                        try:
                            band_meta = derive_scenario_band_pct(
                                [float(candle["close"]) for candle in stage3_candles],
                                horizon_days=7,
                            )
                            scenario_band_pct = band_meta["scenario_band_pct"]
                        except Stage3CalibrationError as exc:
                            missing.append("Scenario band: " + str(exc))

                    calibration_memory = {"status": "not_collected"}
                    if all(key in stage3_inputs for key in ("spot_flow", "oi_flow", "liquidation_map")):
                        try:
                            map_data = stage3_inputs["liquidation_map"]
                            magnet_value = liquidation_magnet(
                                map_data["short_liq_above"], map_data["long_liq_below"]
                            )
                            pressure_value = liquidity_pressure(
                                stage3_inputs["spot_flow"]["value"],
                                stage3_inputs["oi_flow"]["value"],
                                magnet_value,
                            )
                            historical_closes = [float(candle["close"]) for candle in stage3_candles]
                            daily_log_returns = [
                                log(historical_closes[index] / historical_closes[index - 1])
                                for index in range(1, len(historical_closes))
                            ]
                            baseline_log_return_7d = (sum(daily_log_returns) / len(daily_log_returns)) * 7.0
                            outcome_memory = complete_stage3_forward_outcomes(
                                symbol=symbol, candles_1d=stage3_candles, now_ms=now_ms
                            )
                            sample_memory = persist_stage3_daily_sample(
                                symbol=symbol,
                                snapshot_at_ms=int(stage3_candles[-1]["close_time"]),
                                close_price=float(stage3_candles[-1]["close"]),
                                spot_flow=stage3_inputs["spot_flow"]["value"],
                                oi_flow=stage3_inputs["oi_flow"]["value"],
                                short_liq_above=map_data["short_liq_above"],
                                long_liq_below=map_data["long_liq_below"],
                                liquidation_magnet=magnet_value,
                                liquidity_pressure=pressure_value,
                                baseline_log_return_7d=baseline_log_return_7d,
                                source_meta={
                                    "spot_flow_source": stage3_inputs["spot_flow"]["source"],
                                    "oi_flow_source": stage3_inputs["oi_flow"]["source"],
                                    "liquidation_map_source": map_data["source"],
                                    "liquidation_map_as_of_ms": map_data["as_of_ms"],
                                    "liquidation_map_quote_asset": map_data["quote_asset"],
                                    "liquidation_map_estimate_type": map_data.get("estimate_type", "PROVIDER_REPORTED"),
                                    "liquidation_map_provider": map_data.get("provider", map_data["source"]),
                                    "liquidation_map_bin_count": map_data.get("bin_count"),
                                    "baseline_anchor": "last_fully_closed_utc_1d_candle",
                                    "baseline_candle_open_ms": int(stage3_candles[-1]["timestamp"]),
                                },
                            )
                            calibration_memory = {
                                "sample": sample_memory,
                                "outcomes": outcome_memory,
                            }
                        except (TypeError, ValueError, KeyError) as exc:
                            calibration_memory = {"status": "error", "reason": str(exc)[:300]}

                    stage3_base = {
                        "stage": 3,
                        "model": "ARI-Stage3-GT-Liquidity-GBM",
                        "horizon_days": 7,
                        "probability_ready": False,
                        "calibration_memory": calibration_memory,
                        "inputs": {
                            "spot_flow": stage3_inputs.get("spot_flow"),
                            "oi_flow": stage3_inputs.get("oi_flow"),
                            "liquidation_map": stage3_inputs.get("liquidation_map"),
                            "lambda_flow": lambda_flow,
                            "scenario_band": band_meta,
                        },
                        "required_inputs": [
                            "SpotFlow dari Binance Spot taker-buy quote flow",
                            "OIFlow dari perubahan open interest value Binance USD-M",
                            "ShortLiqAbove dan LongLiqBelow dari CoinBoss liquidation map, USD model-estimated notional",
                            "Lambda hasil kalibrasi historis walk-forward",
                        ],
                    }
                    if not missing and lambda_flow is not None and scenario_band_pct is not None:
                        try:
                            forecast = analyze_gt_probability(
                                stage3_candles,
                                spot_flow=stage3_inputs["spot_flow"]["value"],
                                oi_flow=stage3_inputs["oi_flow"]["value"],
                                short_liq_above=stage3_inputs["liquidation_map"]["short_liq_above"],
                                long_liq_below=stage3_inputs["liquidation_map"]["long_liq_below"],
                                lambda_flow=lambda_flow,
                                scenario_band_pct=scenario_band_pct,
                                symbol=symbol,
                                now_ms=now_ms,
                            )
                            result["stage3"] = {
                                **stage3_base,
                                **forecast,
                                "status": "FORECAST_READY",
                                "probability_ready": True,
                                "inputs": stage3_base["inputs"],
                                "scenario_band": band_meta,
                            }
                        except (Stage3DataError, TypeError, ValueError, KeyError) as exc:
                            result["stage3"] = {
                                **stage3_base,
                                "status": "FORECAST_INPUT_INVALID",
                                "reason": str(exc),
                            }
                    else:
                        result["stage3"] = {
                            **stage3_base,
                            "status": "WAITING_FOR_REQUIRED_INPUTS",
                            "reason": " | ".join(missing),
                        }
                else:
                    result["stage3"] = {
                        "stage": 3,
                        "model": "ARI-Stage3-GT-Liquidity-GBM",
                        "status": "NOT_ELIGIBLE_STAGE2",
                        "probability_ready": False,
                        "reason": "Tahap 2 belum menghasilkan PASS.",
                    }
            except (MarketDataError, Stage2DataError, TypeError, ValueError, KeyError) as exc:
                result["stage2"] = {
                    "ok": False,
                    "stage": 2,
                    "model": "ARI-Stage2-CYT-ScreeningV2",
                    "decision": "WATCH",
                    "forward_to_stage3": False,
                    "status": "DAILY_HISTORY_UNAVAILABLE",
                    "reason": str(exc),
                    "required_closed_daily_candles": 90,
                }
                result["stage3"] = {
                    "stage": 3,
                    "model": "ARI-Stage3-GT-Liquidity-GBM",
                    "status": "NOT_ELIGIBLE_STAGE2",
                    "probability_ready": False,
                    "reason": "Tahap 2 tidak tersedia atau belum menghasilkan PASS.",
                }
        if stage.get("state") != "SIDEWAYS_CONFIRMED":
            result["event_lifecycle"] = build_event_lifecycle(
                symbol, stage, observed_at_ms=int(time.time() * 1000)
            )
            result["memory"] = persist_scan_event(
                symbol=symbol, stage=stage, lifecycle=result["event_lifecycle"],
                behavior=result.get("behavior"), monitor=result.get("post_sideways"),
                gateflow=result.get("gateflow"), candles=candles_stage1,
                observed_at_ms=int(time.time() * 1000),
            )
            return result

        event = stage.get("event") or {}
        event_ts = event.get("timestamp_ms")
        if not event_ts:
            result["anomaly"] = {"state": "EVENT_TIMESTAMP_MISSING", "reason": "Anomaly analysis is blocked because the rebound event has no timestamp."}
            result["gateflow"] = {"status": "EVENT_TIMESTAMP_MISSING", "detected": False, "reason": "GateFlow requires the same confirmed rebound event timestamp."}
            result["behavior"] = classify_behavior(stage, result["anomaly"], result["gateflow"])
            return result

        candles_5m = _fetch_candles(symbol, "5m", 300, 300_000)
        result["candles_5m"] = len(candles_5m)
        result["post_sideways"] = monitor_post_sideways(candles_5m, stage)
        post_event_5m = candles_after_event(candles_5m, int(event_ts), 300_000)
        result["anomaly_window"] = {"scope": "strictly_after_rebound_close", "event_timestamp_ms": int(event_ts), "available_closed_5m_candles": len(post_event_5m), "required_closed_5m_candles": 30}
        if len(post_event_5m) >= 30:
            result["anomaly"] = analyze_anomalies(post_event_5m)
            result["anomaly"]["analysis_window"] = "post_rebound_only"
            result["anomaly"]["event_timestamp_ms"] = int(event_ts)
        else:
            result["anomaly"] = {"state": "WAITING_FOR_POST_REBOUND_HISTORY", "reason": "At least 30 fully post-rebound closed 5m candles are required; pre-event candles are never substituted.", "available_candles": len(post_event_5m), "required_candles": 30, "analysis_window": "post_rebound_only"}

        # Fetch extended native 15m history, but only use bars fully after this event.
        candles_15m = _fetch_candles(symbol, "15m", 300, 900_000)
        post_event_15m = candles_after_event(candles_15m, int(event_ts), 900_000, fully_after=True)
        result["candles_15m"] = len(candles_15m)
        result["post_event_candles_15m"] = len(post_event_15m)
        if len(post_event_15m) >= 101:
            result["gateflow"] = detect_gateflow(post_event_15m, now_ms=int(time.time() * 1000), vol24_usd=ticker["quote_volume_24h"])
            result["gateflow"]["analysis_window"] = "fully_post_rebound_native_15m"
            result["gateflow"]["event_timestamp_ms"] = int(event_ts)
        else:
            result["gateflow"] = {"status": "WAITING_FOR_POST_REBOUND_HISTORY", "detected": False, "timeframe": "15m", "analysis_window": "fully_post_rebound_native_15m", "event_timestamp_ms": int(event_ts), "available_closed_candles": len(post_event_15m), "required_closed_candles": 101, "reason": "GateFlow needs its full native 15m prior baseline after the rebound event. Earlier candles are not borrowed."}
        result["behavior"] = classify_behavior(stage, result.get("anomaly"), result.get("gateflow"))
        result["event_lifecycle"] = build_event_lifecycle(
            symbol, stage, anomaly=result.get("anomaly"),
            gateflow=result.get("gateflow"), observed_at_ms=int(time.time() * 1000)
        )
        result["memory"] = persist_scan_event(
            symbol=symbol, stage=stage, lifecycle=result["event_lifecycle"],
            anomaly=result.get("anomaly"), behavior=result.get("behavior"),
            monitor=result.get("post_sideways"), gateflow=result.get("gateflow"),
            candles=candles_5m, observed_at_ms=int(time.time() * 1000),
        )
        return result
    except (MarketDataError, TypeError, ValueError, KeyError) as exc:
        return {
            **ticker, "state": "SCAN_ERROR", "reason": str(exc),
            "rebound_sideways": None, "anomaly": None, "behavior": classify_behavior(None), "gateflow": None,
        }


def scan_market() -> dict[str, Any]:
    """Scan all qualifying Binance USD-M USDT perpetual futures pairs."""
    started = time.time()
    universe = market_universe()
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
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
        "exchange": "BINANCE_USDM_FUTURES",
        "market_type": "USDT_PERPETUAL",
        "quote_asset": "USDT",
        "strategy": "all_USDT_perpetuals -> rolling_24h_low_rebound_3pct -> sideways_native_15m -> Stage2_CYT_daily_90candle -> Stage3_GT_7d_probability_for_STAGE2_PASS_only -> anomaly_5m_after_confirmation -> GateFlow_15m -> post_sideways_monitor",
        "scanned_at_ms": int(time.time() * 1000),
        "duration_ms": int((time.time() - started) * 1000),
        "summary": {
            "universe": "ALL_TRADING_USDT_PERPETUALS",
            "rebound_prefilter_candidates": len(universe),
            "analyzed": len(results),
            "rebound_candidates": sum(
                1 for row in results
                if ((row.get("rebound_sideways") or {}).get("rebound") or {}).get("passed")
            ),
            "sideways_confirmed": sum(1 for row in results if row.get("state") == "SIDEWAYS_CONFIRMED"),
            "stage2_pass": sum(1 for row in results if (row.get("stage2") or {}).get("decision") == "PASS"),
            "stage2_watch": sum(1 for row in results if (row.get("stage2") or {}).get("ok") is True and (row.get("stage2") or {}).get("decision") == "WATCH"),
            "stage2_fail": sum(1 for row in results if (row.get("stage2") or {}).get("ok") is True and (row.get("stage2") or {}).get("decision") == "FAIL"),
            "stage2_data_unavailable": sum(1 for row in results if (row.get("stage2") or {}).get("status") == "DAILY_HISTORY_UNAVAILABLE"),
            "stage3_ready": sum(1 for row in results if (row.get("stage3") or {}).get("probability_ready") is True),
            "stage3_waiting": sum(1 for row in results if (row.get("stage3") or {}).get("status") == "WAITING_FOR_REQUIRED_INPUTS"),
            "behavior_classified": sum(1 for row in results if (row.get("behavior") or {}).get("state") not in (None, "UNRESOLVED")),
            "possible_accumulation": sum(1 for row in results if (row.get("behavior") or {}).get("state") == "POSSIBLE_ACCUMULATION"),
            "possible_distribution": sum(1 for row in results if (row.get("behavior") or {}).get("state") == "POSSIBLE_DISTRIBUTION"),
            "gateflow_detected": sum(1 for row in results if (row.get("gateflow") or {}).get("detected")),
            "post_sideways_monitored": sum(1 for row in results if (row.get("post_sideways") or {}).get("anchor")),
            "breakouts_confirmed": sum(1 for row in results if (row.get("post_sideways") or {}).get("state") == "BREAKOUT_CONFIRMED"),
            "breakdowns_confirmed": sum(1 for row in results if (row.get("post_sideways") or {}).get("state") == "BEARISH_BREAKDOWN_CONFIRMED"),
            "failed_breakouts": sum(1 for row in results if (row.get("post_sideways") or {}).get("state") in ("FAILED_UPSIDE_BREAKOUT", "FAILED_DOWNSIDE_BREAKOUT")),
            "reversals_confirmed": sum(1 for row in results if (row.get("post_sideways") or {}).get("state") == "REVERSAL_CONFIRMED"),
            "errors": sum(1 for row in results if row.get("state") == "SCAN_ERROR"),
        },
        "results": results,
        "data_note": "Public Binance USD-M Futures market data; all trading USDT perpetual contracts are checked for the 24h-low +3% rebound discovery condition. Stage 2 uses 90 closed 1d candles only after Stage 1 sideways confirmation. No orders are placed.",
    }
