"""Persistent daily Stage 3 samples for future walk-forward lambda calibration."""
from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

from ari_memory import MemoryStoreError, _request


def _utc_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).isoformat()


def _has_credentials() -> bool:
    return bool(
        os.getenv("SUPABASE_URL")
        and (os.getenv("SUPABASE_SECRET_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY"))
    )


def persist_stage3_daily_sample(
    *,
    symbol: str,
    snapshot_at_ms: int,
    close_price: float,
    spot_flow: float,
    oi_flow: float,
    short_liq_above: float,
    long_liq_below: float,
    liquidation_magnet: float,
    liquidity_pressure: float,
    baseline_log_return_7d: float,
    source_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Store at most one immutable input snapshot per symbol and UTC date."""
    if not _has_credentials():
        return {"status": "disabled", "reason": "server_side_supabase_credentials_missing"}
    if close_price <= 0:
        return {"status": "skipped", "reason": "snapshot_price_must_be_positive"}
    snapshot_date = datetime.fromtimestamp(snapshot_at_ms / 1000, tz=timezone.utc).date().isoformat()
    row = {
        "symbol": symbol,
        "snapshot_date": snapshot_date,
        "snapshot_at": _utc_iso(snapshot_at_ms),
        "close_price": close_price,
        "spot_flow": spot_flow,
        "oi_flow": oi_flow,
        "short_liq_above": short_liq_above,
        "long_liq_below": long_liq_below,
        "liquidation_magnet": liquidation_magnet,
        "liquidity_pressure": liquidity_pressure,
        "baseline_log_return_7d": baseline_log_return_7d,
        "source_meta": source_meta or {},
    }
    try:
        _request(
            "POST",
            "ari_stage3_daily_inputs",
            params={"on_conflict": "symbol,snapshot_date"},
            payload=row,
            prefer="resolution=ignore-duplicates,return=minimal",
        )
        return {"status": "stored_or_already_present", "symbol": symbol, "snapshot_date": snapshot_date}
    except (MemoryStoreError, TypeError, ValueError) as exc:
        return {"status": "error", "reason": str(exc)[:300]}


def complete_stage3_forward_outcomes(
    *, symbol: str, candles_1d: list[dict[str, Any]], now_ms: int
) -> dict[str, Any]:
    """Complete matured seven-day labels using exact UTC daily target candles."""
    if not _has_credentials():
        return {"status": "disabled", "completed": 0}
    cutoff = (datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date() - timedelta(days=7)).isoformat()
    try:
        rows = _request(
            "GET",
            "ari_stage3_daily_inputs",
            params={
                "select": "id,snapshot_date,close_price",
                "symbol": f"eq.{symbol}",
                "snapshot_date": f"lte.{cutoff}",
                "forward_log_return_7d": "is.null",
                "order": "snapshot_date.asc",
                "limit": "500",
            },
        ) or []
        candle_by_open = {
            int(row["timestamp"]): row
            for row in candles_1d
            if isinstance(row, dict) and row.get("timestamp") is not None
        }
        completed = 0
        for row in rows:
            snapshot_date = date.fromisoformat(str(row["snapshot_date"]))
            target_date = snapshot_date + timedelta(days=7)
            target_open_ms = int(datetime.combine(target_date, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
            candle = candle_by_open.get(target_open_ms)
            if not candle:
                continue
            close_time = int(candle.get("close_time", target_open_ms + 86_400_000 - 1))
            if close_time >= now_ms:
                continue
            reference = float(row["close_price"])
            target_close = float(candle["close"])
            if reference <= 0 or target_close <= 0:
                continue
            realized = math.log(target_close / reference)
            _request(
                "PATCH",
                "ari_stage3_daily_inputs",
                params={"id": f"eq.{row['id']}"},
                payload={
                    "forward_log_return_7d": realized,
                    "outcome_close_price": target_close,
                    "outcome_observed_at": _utc_iso(now_ms),
                },
                prefer="return=minimal",
            )
            completed += 1
        return {"status": "completed", "completed": completed}
    except (MemoryStoreError, KeyError, TypeError, ValueError) as exc:
        return {"status": "error", "completed": 0, "reason": str(exc)[:300]}


def load_stage3_calibration_samples(*, limit: int = 5000) -> list[dict[str, Any]]:
    """Load only matured samples; caller retains chronological ordering."""
    if not _has_credentials():
        return []
    rows = _request(
        "GET",
        "ari_stage3_daily_inputs",
        params={
            "select": "symbol,liquidity_pressure,forward_log_return_7d,baseline_log_return_7d,snapshot_date",
            "forward_log_return_7d": "not.is.null",
            "order": "snapshot_date.asc",
            "limit": str(min(max(int(limit), 1), 5000)),
        },
    )
    return [
        {
            "symbol": str(row["symbol"]),
            "liquidity_pressure": float(row["liquidity_pressure"]),
            "forward_log_return_7d": float(row["forward_log_return_7d"]),
            "baseline_log_return_7d": float(row["baseline_log_return_7d"]),
            "snapshot_date": row["snapshot_date"],
        }
        for row in (rows or [])
    ]
