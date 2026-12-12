"""Deterministic, stateless event identity and lifecycle projection.

Persistence is intentionally not implied here. The event ID is stable across
repeated scans when the same symbol and confirmed rebound candle are observed.
"""
from __future__ import annotations

from typing import Any


def build_event_lifecycle(
    symbol: str,
    stage: dict[str, Any],
    *,
    anomaly: dict[str, Any] | None = None,
    gateflow: dict[str, Any] | None = None,
    observed_at_ms: int | None = None,
) -> dict[str, Any]:
    """Build a deterministic event identity and its currently evidenced phase."""
    normalized_symbol = str(symbol or "UNKNOWN").strip().upper() or "UNKNOWN"
    event = stage.get("event") or {}
    raw_timestamp = event.get("timestamp_ms")
    try:
        event_timestamp = int(raw_timestamp) if raw_timestamp is not None else 0
    except (TypeError, ValueError):
        event_timestamp = 0

    if event_timestamp <= 0:
        return {
            "event_id": None,
            "symbol": normalized_symbol,
            "phase": "NEW" if stage.get("state") == "REBOUND_ACTIVE" else "NO_EVENT",
            "event_timestamp_ms": None,
            "observed_at_ms": int(observed_at_ms) if observed_at_ms is not None else None,
            "identity": "not_assigned_until_closed_rebound_confirmation",
            "persistence": "STATELESS_NOT_PERSISTED",
        }

    # The symbol and confirmed trigger-candle timestamp remain constant across scans.
    event_id = f"ARI-{normalized_symbol}-{event_timestamp}"
    gate = gateflow or {}
    anomaly_result = anomaly or {}
    absorption = anomaly_result.get("absorption") or {}
    taker_flow = anomaly_result.get("taker_flow") or {}
    has_anomaly = bool(
        anomaly_result.get("flags")
        or taker_flow.get("is_outlier")
        or absorption.get("side") not in (None, "", "NONE")
        or gate.get("detected")
    )

    if has_anomaly:
        phase = "ANOMALY"
    elif stage.get("state") == "SIDEWAYS_CONFIRMED":
        phase = "SIDEWAYS"
    else:
        phase = "REBOUND"

    return {
        "event_id": event_id,
        "symbol": normalized_symbol,
        "phase": phase,
        "event_timestamp_ms": event_timestamp,
        "observed_at_ms": int(observed_at_ms) if observed_at_ms is not None else None,
        "identity": "deterministic_symbol_plus_rebound_candle_timestamp",
        "persistence": "STATELESS_NOT_PERSISTED",
        "terminal_state": None,
        "terminal_state_note": "RESOLVED/EXPIRED need outcome and expiry rules; not inferred in this stage.",
    }
