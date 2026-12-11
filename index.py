"""ARI-SAI v2 HTTP API entrypoint for Vercel.

The API is intentionally stateless: callers provide exchange candles.
No exchange credentials, order execution, or persistent user data are used.
"""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

from ari_anomaly import analyze_anomalies
from ari_engine import (
    analyze_ari,
    analyze_rebound_sideways,
    candidate_from_rolling_24h,
)

app = FastAPI(
    title="ARI-SAI API",
    version="0.1.0",
    description="Rebound-to-sideways anomaly research engine.",
)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "ari-sai",
        "version": "0.1.0",
        "engine": "available",
        "market_data": "caller_supplied",
        "trading_enabled": False,
    }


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


@app.post("/api/scan")
def scan(payload: dict[str, Any]) -> dict[str, Any]:
    """Run the strategy in order: rebound -> sideways -> anomaly."""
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
        if stage.get("state") != "SIDEWAYS_CONFIRMED":
            return {
                "state": stage.get("state", "UNRESOLVED"),
                "rebound_sideways": stage,
                "anomaly": None,
                "anomaly_skipped": True,
                "reason": "Anomaly scan only runs after rebound and sideways confirmation.",
            }
        return {
            "state": "SIDEWAYS_WITH_ANOMALY_ANALYSIS",
            "rebound_sideways": stage,
            "anomaly": analyze_anomalies(candles),
            "anomaly_skipped": False,
        }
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
