"""ARI-SAI v2 HTTP API entrypoint for Vercel.

The API is intentionally stateless: callers provide exchange candles.
No exchange credentials, order execution, or persistent user data are used.
"""
from __future__ import annotations

from pathlib import Path
import os
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from ari_anomaly import analyze_anomalies
from ari_gateflow import detect_gateflow
from market_scanner import MarketDataError, scan_market, fetch_qdr_indicator_history, _fetch_candles
from ari_lifecycle import build_event_lifecycle
from ari_classifier import classify_behavior
from ari_monitor import monitor_post_sideways
from ari_stage3_memory import load_stage3_calibration_samples
from ari_stage3_calibration import calibrate_lambda_walk_forward, Stage3CalibrationError
from ari_memory import MemoryStoreError

from ari_engine import (
    analyze_ari,
    analyze_rebound_sideways,
    candidate_from_rolling_24h,
    candles_after_event,
)

app = FastAPI(
    title="ARI-SAI API",
    version="0.1.0",
    description="Rebound-to-sideways anomaly research engine with native 15m GateFlow confirmation.",
)

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def dashboard() -> HTMLResponse:
    """Serve the ARI-SAI browser dashboard."""
    page = Path(__file__).with_name("dashboard.html")
    return HTMLResponse(page.read_text(encoding="utf-8"))



@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "ari-sai",
        "version": "0.1.0",
        "engine": "available",
        "market_data": "binance_usdm_futures_public_rest",
        "trading_enabled": False,
    }





@app.get("/api/stage3/calibration")
def stage3_calibration() -> dict[str, Any]:
    """Return a chronological lambda candidate; never promote it automatically."""
    if not os.getenv("SUPABASE_URL") or not (
        os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    ):
        return {
            "status": "STORAGE_DISABLED",
            "samples": 0,
            "required_samples": 200,
            "production_promoted": False,
            "reason": "Configure server-side Supabase credentials and apply the Stage 3 daily-input migration.",
        }
    try:
        samples = load_stage3_calibration_samples(limit=5000)
        if len(samples) < 200:
            return {
                "status": "COLLECTING",
                "samples": len(samples),
                "required_samples": 200,
                "production_promoted": False,
                "reason": "At least 200 matured chronological seven-day samples are required.",
            }
        candidate = calibrate_lambda_walk_forward(samples, min_samples=200)
        return {
            "status": candidate["status"],
            "samples": len(samples),
            "candidate": candidate,
            "production_promoted": False,
            "reason": "Review the chronological holdout result before setting ARI_STAGE3_LAMBDA_FLOW.",
        }
    except (MemoryStoreError, Stage3CalibrationError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/market/scan")
def market_scan() -> dict[str, Any]:
    """Automatically scan every qualifying Binance USD-M USDT perpetual."""
    try:
        return scan_market()
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

@app.get("/api/indicator/qdr")
def qdr_indicator(symbol: str, interval: str = "1d") -> dict[str, Any]:
    """Return CYT QDR display history matching the selected chart timeframe."""
    try:
        return fetch_qdr_indicator_history(symbol, interval=interval)
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/market/candles")
def market_candles(symbol: str, interval: str = "1d", limit: int = 300) -> dict[str, Any]:
    """Return closed Binance USD-M candles for the integrated price/QDR chart."""
    normalized = str(symbol or "").strip().upper()
    if not normalized.endswith("USDT") or not normalized[:-4].isalnum() or not (3 <= len(normalized) <= 34):
        raise HTTPException(status_code=422, detail="Symbol must be a Binance USD-M USDT perpetual.")
    interval_ms = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
    if interval not in interval_ms:
        raise HTTPException(status_code=422, detail="interval must be one of 15m, 1h, 4h, or 1d.")
    if limit < 50 or limit > 500:
        raise HTTPException(status_code=422, detail="limit must be between 50 and 500.")
    try:
        candles = _fetch_candles(normalized, interval, limit, interval_ms[interval])
        return {"symbol": normalized, "interval": interval, "candles": candles}
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/rebound")
def rebound(payload: dict[str, Any]) -> dict[str, Any]:
    candles = payload.get("candles")
    if not isinstance(candles, list) or not candles:
        raise HTTPException(status_code=422, detail="'candles' must be a non-empty array")
    if len(candles) > 2000:
        raise HTTPException(status_code=413, detail="maximum 2000 candles per request")
    try:
        return candidate_from_rolling_24h(
            candles,
            price=payload.get("price"),
            as_of_ms=payload.get("as_of_ms"),
            min_rebound_pct=float(payload.get("min_rebound_pct", 3.0)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc



@app.post("/api/sideways")
def sideways(payload: dict[str, Any]) -> dict[str, Any]:
    candles = payload.get("candles")
    if not isinstance(candles, list) or not candles:
        raise HTTPException(status_code=422, detail="'candles' must be a non-empty array")
    if len(candles) > 2000:
        raise HTTPException(status_code=413, detail="maximum 2000 candles per request")
    try:
        return analyze_rebound_sideways(
            candles,
            price=payload.get("price"),
            as_of_ms=payload.get("as_of_ms"),
            min_rebound_pct=float(payload.get("min_rebound_pct", 3.0)),
            er_threshold=float(payload.get("er_threshold", 0.20)),
            vr_threshold=float(payload.get("vr_threshold", 0.86)),
            compression_threshold=float(payload.get("compression_threshold", 0.80)),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/anomaly")
def anomaly(payload: dict[str, Any]) -> dict[str, Any]:
    candles = payload.get("candles")
    if not isinstance(candles, list) or not candles:
        raise HTTPException(status_code=422, detail="'candles' must be a non-empty array")
    if len(candles) > 2000:
        raise HTTPException(status_code=413, detail="maximum 2000 candles per request")
    try:
        return analyze_anomalies(candles)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/gateflow")
def gateflow(payload: dict[str, Any]) -> dict[str, Any]:
    """Evaluate source-faithful WhaleGlass GateFlow on native 15m candles."""
    candles = payload.get("candles")
    if not isinstance(candles, list) or not candles:
        raise HTTPException(status_code=422, detail="'candles' must be a non-empty array")
    if len(candles) > 2000:
        raise HTTPException(status_code=413, detail="maximum 2000 15m candles per request")
    try:
        return detect_gateflow(candles, now_ms=payload.get("now_ms"), onboard_ts_ms=payload.get("onboard_ts_ms"), vol24_usd=payload.get("vol24_usd"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/scan")
def scan(payload: dict[str, Any]) -> dict[str, Any]:
    """Run rebound, sideways, anomaly, behavior and post-sideways monitoring."""
    candles = payload.get("candles")
    if not isinstance(candles, list) or not candles:
        raise HTTPException(status_code=422, detail="'candles' must be a non-empty array")
    if len(candles) > 2000:
        raise HTTPException(status_code=413, detail="maximum 2000 candles per request")
    try:
        stage = analyze_rebound_sideways(
            candles,
            price=payload.get("price"),
            as_of_ms=payload.get("as_of_ms"),
            min_rebound_pct=float(payload.get("min_rebound_pct", 3.0)),
            er_threshold=float(payload.get("er_threshold", 0.20)),
            vr_threshold=float(payload.get("vr_threshold", 0.86)),
            compression_threshold=float(payload.get("compression_threshold", 0.80)),
        )
        post_sideways = monitor_post_sideways(candles, stage)
        if stage.get("state") != "SIDEWAYS_CONFIRMED":
            return {
                "state": stage.get("state", "UNRESOLVED"),
                "rebound_sideways": stage,
                "event_lifecycle": build_event_lifecycle(
                    str(payload.get("symbol", "UNKNOWN")), stage,
                    observed_at_ms=payload.get("now_ms", payload.get("as_of_ms"))
                ),
                "anomaly": None,
                "behavior": classify_behavior(stage),
                "post_sideways": post_sideways,
                "anomaly_skipped": True,
                "reason": "Anomaly scan only runs after rebound and sideways confirmation.",
            }
        event = stage.get("event") or {}
        event_ts = event.get("timestamp_ms")
        if not event_ts:
            return {"state": "EVENT_TIMESTAMP_MISSING", "rebound_sideways": stage, "anomaly": None, "behavior": classify_behavior(stage), "post_sideways": post_sideways, "anomaly_skipped": True, "gateflow": {"status": "EVENT_TIMESTAMP_MISSING", "detected": False}}

        post_event_5m = candles_after_event(candles, int(event_ts), 300_000)
        if len(post_event_5m) >= 30:
            anomaly_result = analyze_anomalies(post_event_5m)
            anomaly_result["analysis_window"] = "post_rebound_only"
            anomaly_result["event_timestamp_ms"] = int(event_ts)
        else:
            anomaly_result = {"state": "WAITING_FOR_POST_REBOUND_HISTORY", "available_candles": len(post_event_5m), "required_candles": 30, "analysis_window": "post_rebound_only", "reason": "At least 30 fully post-rebound closed 5m candles are required."}

        result = {
            "state": "SIDEWAYS_WITH_ANOMALY_ANALYSIS",
            "rebound_sideways": stage,
            "anomaly": anomaly_result,
            "anomaly_skipped": False,
            "anomaly_window": {"event_timestamp_ms": int(event_ts), "available_closed_5m_candles": len(post_event_5m), "scope": "strictly_after_rebound_close"},
            "gateflow": {"status": "NOT_PROVIDED", "detected": False, "timeframe": "15m", "reason": "Provide native closed 15m candles in candles_15m to evaluate GateFlow."},
        }
        candles_15m = payload.get("candles_15m")
        if candles_15m is not None:
            if not isinstance(candles_15m, list) or not candles_15m:
                raise ValueError("'candles_15m' must be a non-empty array")
            if len(candles_15m) > 2000:
                raise HTTPException(status_code=413, detail="maximum 2000 15m candles per request")
            post_event_15m = candles_after_event(candles_15m, int(event_ts), 900_000, fully_after=True)
            if len(post_event_15m) >= 101:
                result["gateflow"] = detect_gateflow(post_event_15m, now_ms=payload.get("now_ms"), onboard_ts_ms=payload.get("onboard_ts_ms"), vol24_usd=payload.get("vol24_usd"))
                result["gateflow"]["analysis_window"] = "fully_post_rebound_native_15m"
                result["gateflow"]["event_timestamp_ms"] = int(event_ts)
            else:
                result["gateflow"] = {"status": "WAITING_FOR_POST_REBOUND_HISTORY", "detected": False, "timeframe": "15m", "available_closed_candles": len(post_event_15m), "required_closed_candles": 101, "analysis_window": "fully_post_rebound_native_15m", "event_timestamp_ms": int(event_ts)}
        result["behavior"] = classify_behavior(stage, result.get("anomaly"), result.get("gateflow"))
        result["post_sideways"] = post_sideways
        result["event_lifecycle"] = build_event_lifecycle(
            str(payload.get("symbol", "UNKNOWN")), stage,
            anomaly=result.get("anomaly"), gateflow=result.get("gateflow"),
            observed_at_ms=payload.get("now_ms", payload.get("as_of_ms"))
        )
        return result
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@app.post("/api/analyze")
def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    candles = payload.get("candles")
    if not isinstance(candles, list) or not candles:
        raise HTTPException(status_code=422, detail="'candles' must be a non-empty array")
    if len(candles) > 2000:
        raise HTTPException(status_code=413, detail="maximum 2000 candles per request")
    try:
        min_candles = int(payload.get("min_candles", 30))
        if min_candles < 30 or min_candles > 500:
            raise ValueError("min_candles must be between 30 and 500")
        return analyze_ari(candles, min_candles=min_candles)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
