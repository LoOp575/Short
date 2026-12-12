"""Best-effort persistent event memory and outcome tracking for ARI-SAI.

All writes are server-side. Missing credentials or database errors never stop
market scanning. The secret key must never be exposed to browser code.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


HORIZONS_MINUTES = (5, 15, 30, 60)
CANDLE_INTERVAL_MS = 300_000


class MemoryStoreError(RuntimeError):
    pass


def _utc_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).isoformat()


def _json_safe(value: Any) -> Any:
    """Normalize nested scanner data into JSON-serializable values."""
    return json.loads(json.dumps(value, default=str, allow_nan=False))


def _request(
    method: str,
    table: str,
    *,
    params: dict[str, Any] | None = None,
    payload: Any = None,
    prefer: str | None = None,
    timeout: float = 2.5,
) -> Any:
    base_url = os.getenv("SUPABASE_URL", "").rstrip("/")
    api_key = os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not base_url or not api_key:
        raise MemoryStoreError("SUPABASE_URL or server-side Supabase secret key is not configured")

    query = "?" + urlencode(params or {}) if params else ""
    body = None if payload is None else json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "apikey": api_key,
        "Content-Type": "application/json",
    }
    # Legacy service_role keys are JWTs. New sb_secret keys are not JWTs and
    # must be sent as apikey only.
    if api_key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {api_key}"
    if prefer:
        headers["Prefer"] = prefer
    elif method in ("POST", "PATCH"):
        headers["Prefer"] = "return=representation"
    request = Request(
        f"{base_url}/rest/v1/{table}{query}",
        data=body,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
            if not raw:
                return None
            return json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", errors="replace")
        raise MemoryStoreError(f"Supabase {method} {table} returned HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise MemoryStoreError(f"Supabase {method} {table} failed: {exc}") from exc


def calculate_outcome(
    candles: list[dict[str, Any]],
    *,
    event_close_ms: int,
    target_ms: int,
    reference_price: float,
    now_ms: int,
) -> dict[str, Any] | None:
    """Calculate horizon return, MFE and MAE using only closed candles."""
    if reference_price <= 0 or now_ms < target_ms:
        return None
    eligible = []
    for candle in candles:
        try:
            close_ms = int(candle.get("close_time", int(candle["timestamp"]) + CANDLE_INTERVAL_MS - 1))
            if event_close_ms < close_ms <= target_ms and close_ms <= now_ms:
                eligible.append((close_ms, candle))
        except (KeyError, TypeError, ValueError):
            continue
    if not eligible:
        return None

    eligible.sort(key=lambda item: item[0])
    target_close_ms, target_candle = eligible[-1]
    if target_ms - target_close_ms > CANDLE_INTERVAL_MS:
        return None
    highs = [float(row["high"]) for _, row in eligible if float(row.get("high", 0)) > 0]
    lows = [float(row["low"]) for _, row in eligible if float(row.get("low", 0)) > 0]
    price_at_horizon = float(target_candle["close"])
    if not highs or not lows or price_at_horizon <= 0:
        return None
    max_price = max(highs)
    min_price = min(lows)
    return {
        "price_at_horizon": price_at_horizon,
        "max_price": max_price,
        "min_price": min_price,
        "return_pct": (price_at_horizon / reference_price - 1.0) * 100.0,
        "mfe_pct": (max_price / reference_price - 1.0) * 100.0,
        "mae_pct": (min_price / reference_price - 1.0) * 100.0,
        "observed_at": _utc_iso(now_ms),
        "status": "COMPLETE",
        "source": "BINANCE_SPOT_CLOSED_5M_CANDLES",
        "details": {
            "bars_used": len(eligible),
            "target_close_delta_ms": target_ms - target_close_ms,
            "measurement": "MFE=max(high)/reference-1; MAE=min(low)/reference-1",
        },
    }


def _record_event(
    *,
    symbol: str,
    stage: dict[str, Any],
    lifecycle: dict[str, Any],
    anomaly: dict[str, Any] | None,
    behavior: dict[str, Any] | None,
    monitor: dict[str, Any] | None,
    gateflow: dict[str, Any] | None,
    candles: list[dict[str, Any]],
    observed_at_ms: int,
) -> dict[str, Any]:
    event = stage.get("event") or {}
    event_ts = int(event.get("timestamp_ms") or 0)
    event_candle = next(
        (row for row in candles if int(row.get("timestamp", -1)) == event_ts),
        None,
    )
    if event_ts <= 0 or not event_candle:
        return {"status": "skipped", "reason": "confirmed_event_candle_not_available"}
    reference_price = float(event_candle.get("close") or 0)
    if reference_price <= 0:
        return {"status": "skipped", "reason": "event_reference_price_invalid"}

    event_close_ms = int(event_candle.get("close_time", event_ts + CANDLE_INTERVAL_MS - 1)) + 1
    event_key = str(lifecycle.get("event_id") or f"ARI-{symbol.upper()}-{event_ts}")
    phase = str(lifecycle.get("phase") or "REBOUND")
    event_payload = {
        "event_status": event.get("status"),
        "event_close_timestamp_ms": event_close_ms,
        "event_id": event_key,
        "rebound": stage.get("rebound") or {},
        "sideways": stage.get("sideways") or {},
        "last_behavior": behavior or {},
        "last_anomaly": anomaly or {},
        "last_gateflow": gateflow or {},
        "last_post_sideways": monitor or {},
    }
    event_rows = _request(
        "POST",
        "ari_events",
        params={"on_conflict": "event_key"},
        prefer="resolution=merge-duplicates,return=representation",
        payload={
            "event_key": event_key,
            "symbol": symbol.upper(),
            "event_timestamp_ms": event_ts,
            "reference_price": reference_price,
            "phase": phase,
            "event_payload": _json_safe(event_payload),
            "last_seen_at": _utc_iso(observed_at_ms),
            "updated_at": _utc_iso(observed_at_ms),
        },
    )
    if not isinstance(event_rows, list) or not event_rows:
        raise MemoryStoreError("Event upsert did not return its database row")
    event_id = event_rows[0]["id"]

    snapshot = {
        "lifecycle": _json_safe(lifecycle),
        "classifier": _json_safe(behavior or {}),
        "monitor": _json_safe(monitor or {}),
        "raw_metrics": _json_safe({
            "stage_state": stage.get("state"),
            "rebound": stage.get("rebound") or {},
            "sideways": stage.get("sideways") or {},
            "anomaly": anomaly or {},
            "gateflow": gateflow or {},
        }),
    }
    snapshot_bytes = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    snapshot_key = hashlib.sha256(snapshot_bytes).hexdigest()
    _request(
        "POST",
        "ari_event_snapshots",
        params={"on_conflict": "event_id,snapshot_key"},
        prefer="resolution=ignore-duplicates,return=minimal",
        payload={
            "event_id": event_id,
            "snapshot_key": snapshot_key,
            "captured_at": _utc_iso(observed_at_ms),
            "scanner_version": "0.1.0",
            **snapshot,
        },
    )

    outcomes = []
    for horizon in HORIZONS_MINUTES:
        target_ms = event_close_ms + horizon * 60_000
        outcomes.append({
            "event_id": event_id,
            "horizon_minutes": horizon,
            "target_at": _utc_iso(target_ms),
            "reference_price": reference_price,
            "status": "PENDING",
            "source": "BINANCE_SPOT_CLOSED_5M_CANDLES",
        })
    _request(
        "POST",
        "ari_event_outcomes",
        params={"on_conflict": "event_id,horizon_minutes"},
        prefer="resolution=ignore-duplicates,return=minimal",
        payload=outcomes,
    )

    pending = _request(
        "GET",
        "ari_event_outcomes",
        params={
            "event_id": f"eq.{event_id}",
            "status": "eq.PENDING",
            "select": "id,horizon_minutes,target_at,reference_price",
            "order": "horizon_minutes.asc",
        },
    )
    completed = 0
    missing = 0
    for row in pending if isinstance(pending, list) else []:
        target_dt = datetime.fromisoformat(str(row["target_at"]).replace("Z", "+00:00"))
        target_ms = int(target_dt.timestamp() * 1000)
        outcome = calculate_outcome(
            candles,
            event_close_ms=event_close_ms,
            target_ms=target_ms,
            reference_price=float(row["reference_price"]),
            now_ms=observed_at_ms,
        )
        if outcome is None:
            if observed_at_ms > target_ms + 15 * 60_000:
                _request(
                    "PATCH",
                    "ari_event_outcomes",
                    params={"id": f"eq.{row['id']}", "status": "eq.PENDING"},
                    payload={
                        "status": "MISSING",
                        "observed_at": _utc_iso(observed_at_ms),
                        "source": "BINANCE_SPOT_CLOSED_5M_CANDLES",
                        "details": {"reason": "No suitable closed 5m candle was available within the 15-minute grace window."},
                    },
                )
                missing += 1
            continue
        _request(
            "PATCH",
            "ari_event_outcomes",
            params={"id": f"eq.{row['id']}", "status": "eq.PENDING"},
            payload=outcome,
        )
        completed += 1

    return {
        "status": "stored",
        "event_id": event_key,
        "snapshot_key": snapshot_key,
        "outcomes_initialized": len(HORIZONS_MINUTES),
        "outcomes_completed_this_scan": completed,
        "outcomes_marked_missing_this_scan": missing,
    }


def persist_scan_event(
    *,
    symbol: str,
    stage: dict[str, Any] | None,
    lifecycle: dict[str, Any] | None,
    anomaly: dict[str, Any] | None = None,
    behavior: dict[str, Any] | None = None,
    monitor: dict[str, Any] | None = None,
    gateflow: dict[str, Any] | None = None,
    candles: list[dict[str, Any]] | None = None,
    observed_at_ms: int | None = None,
) -> dict[str, Any]:
    """Persist one confirmed rebound event; never fail the market scan."""
    if not os.getenv("SUPABASE_URL") or not (
        os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    ):
        return {"status": "disabled", "reason": "server_side_supabase_credentials_missing"}
    if not lifecycle or not lifecycle.get("event_id") or not stage:
        return {"status": "skipped", "reason": "no_confirmed_event"}
    now_ms = int(observed_at_ms or time.time() * 1000)
    try:
        return _record_event(
            symbol=symbol,
            stage=stage,
            lifecycle=lifecycle,
            anomaly=anomaly,
            behavior=behavior,
            monitor=monitor,
            gateflow=gateflow,
            candles=candles or [],
            observed_at_ms=now_ms,
        )
    except (MemoryStoreError, KeyError, TypeError, ValueError) as exc:
        return {"status": "error", "reason": str(exc)[:300]}
