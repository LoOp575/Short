"""Explainable, conservative behavior classifier for ARI-SAI.

This layer interprets already-computed evidence. It does not create signals,
probabilities, orders, or calibrated predictions. Missing evidence stays unknown.
"""
from __future__ import annotations

from typing import Any

CLASSIFIER_VERSION = "ari_behavior_rules_v1"


def classify_behavior(
    stage: dict[str, Any] | None,
    anomaly: dict[str, Any] | None = None,
    gateflow: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify a rebound event using independent flow and price-response evidence.

    Accumulation/distribution are hypotheses and require aligned directional flow
    plus a matching absorption response. GateFlow is corroboration, not a
    standalone accumulation label. Breakout/reversal require post-sideways
    monitoring and are deliberately left unresolved in this stage.
    """
    stage = stage or {}
    anomaly = anomaly or {}
    gateflow = gateflow or {}
    stage_state = stage.get("state")

    base = {
        "classifier": CLASSIFIER_VERSION,
        "state": "UNRESOLVED",
        "interpretation": "Belum cukup bukti independen untuk menyimpulkan perilaku pasar.",
        "bullish_evidence": [],
        "bearish_evidence": [],
        "neutral_or_context_evidence": [],
        "reason_codes": [],
        "data_quality": {},
        "threshold_status": "RULES_PROVISIONAL_REQUIRE_EVENT_CONDITIONED_BACKTEST",
        "probability": None,
        "is_trade_signal": False,
    }

    if stage_state != "SIDEWAYS_CONFIRMED":
        base["reason_codes"].append("SIDEWAYS_NOT_CONFIRMED")
        base["neutral_or_context_evidence"].append({
            "source": "rebound_sideways",
            "value": stage_state or "MISSING",
            "meaning": "Classifier menunggu konsolidasi terkonfirmasi; rebound saja bukan bukti akumulasi/distribusi.",
        })
        if stage_state in {"REBOUND_ACTIVE"}:
            base["reason_codes"].append("POST_REBOUND_MONITORING_REQUIRED")
        return base

    if anomaly.get("state") == "WAITING_FOR_POST_REBOUND_HISTORY":
        base["reason_codes"].append("POST_REBOUND_ANOMALY_HISTORY_INCOMPLETE")
        base["data_quality"] = {
            "anomaly_ready": False,
            "reason": anomaly.get("reason", "Insufficient post-rebound history"),
        }
        return base

    cvd = anomaly.get("cvd") or {}
    imbalance = cvd.get("imbalance") or {}
    volume = anomaly.get("volume") or {}
    flow = anomaly.get("taker_flow") or {}
    absorption = anomaly.get("absorption") or {}
    context = anomaly.get("market_context") or {}

    cvd_direction = cvd.get("aligned_direction")
    cvd_available = all(key in imbalance for key in ("5m", "15m", "30m", "2h"))
    volume_ready = volume.get("base_volume_robust_z") is not None or volume.get("quote_volume_robust_z") is not None
    flow_baseline_ready = flow.get("baseline_ready") is True
    absorption_side = absorption.get("side", "NONE")
    gate_detected = gateflow.get("detected") is True

    base["data_quality"] = {
        "sideways_confirmed": True,
        "cvd_multi_horizon_available": cvd_available,
        "volume_baseline_available": volume_ready,
        "taker_flow_96_bar_baseline_ready": flow_baseline_ready,
        "absorption_available": absorption_side in {"BUY", "SELL", "NONE"},
        "gateflow_available": gateflow.get("status") not in (None, "NOT_PROVIDED", "WAITING_FOR_POST_REBOUND_HISTORY", "SKIPPED"),
        "gateflow_detected": gate_detected,
    }

    missing = []
    if not cvd_available:
        missing.append("CVD_MULTI_HORIZON")
    if not volume_ready:
        missing.append("VOLUME_BASELINE")
    if not flow_baseline_ready:
        missing.append("TAKER_FLOW_PRIOR_96_BASELINE")
    if absorption_side not in {"BUY", "SELL", "NONE"}:
        missing.append("ABSORPTION_FEATURE")
    if missing:
        base["reason_codes"].append("REQUIRED_EVIDENCE_MISSING")
        base["data_quality"]["missing"] = missing
        return base

    flags = set(anomaly.get("flags") or [])
    activity_flags = flags.intersection({
        "ABNORMAL_BASE_VOLUME", "ABNORMAL_QUOTE_VOLUME",
        "AGGRESSIVE_TAKER_FLOW_OUTLIER",
    })
    if cvd_direction == "BUY":
        base["bullish_evidence"].append({
            "source": "CYT_FP_LIVE_MULTI_HORIZON_CVD",
            "value": cvd_direction,
            "meaning": "Taker-buy imbalance searah pada sedikitnya tiga horizon.",
        })
    elif cvd_direction == "SELL":
        base["bearish_evidence"].append({
            "source": "CYT_FP_LIVE_MULTI_HORIZON_CVD",
            "value": cvd_direction,
            "meaning": "Taker-sell imbalance searah pada sedikitnya tiga horizon.",
        })
    else:
        base["neutral_or_context_evidence"].append({
            "source": "CYT_FP_LIVE_MULTI_HORIZON_CVD",
            "value": cvd_direction or "MISSING",
            "meaning": "Belum ada dominasi CVD yang konsisten lintas horizon.",
        })

    if absorption_side == "BUY":
        base["bullish_evidence"].append({
            "source": "CYT_FP_LIVE_ABSORPTION_HYPOTHESIS",
            "value": round(float(absorption.get("index", 0.0)), 6),
            "meaning": "Tekanan jual tidak menghasilkan progres turun yang sebanding; hipotesis absorpsi beli.",
        })
    elif absorption_side == "SELL":
        base["bearish_evidence"].append({
            "source": "CYT_FP_LIVE_ABSORPTION_HYPOTHESIS",
            "value": round(float(absorption.get("index", 0.0)), 6),
            "meaning": "Tekanan beli tidak menghasilkan progres naik yang sebanding; hipotesis absorpsi jual.",
        })

    if gate_detected:
        base["bullish_evidence"].append({
            "source": "WHALEGLASS_GATEFLOW_15M",
            "value": gateflow.get("pattern", "DETECTED"),
            "meaning": "Pola sell-spike lalu reclaim terdeteksi pada candle native 15m.",
        })

    if flow.get("is_outlier"):
        side = flow.get("side")
        target = base["bullish_evidence"] if side == "BUY" else base["bearish_evidence"] if side == "SELL" else base["neutral_or_context_evidence"]
        target.append({
            "source": "WHALEGLASS_TAKER_FLOW_OUTLIER",
            "value": side,
            "meaning": "Agresif taker flow melewati baseline prior 96 bar.",
        })

    if flags:
        base["neutral_or_context_evidence"].append({
            "source": "ANOMALY_FLAGS",
            "value": sorted(flags),
            "meaning": "Anomali aktivitas; bukan otomatis akumulasi, distribusi, atau pembalikan.",
        })

    vwap_distance = context.get("vwap_distance_pct")
    if vwap_distance is not None:
        base["neutral_or_context_evidence"].append({
            "source": "VWAP_20",
            "value": vwap_distance,
            "unit": "percent",
            "meaning": "Konteks posisi harga terhadap VWAP, bukan konfirmasi tunggal arah.",
        })

    # A directional absorption hypothesis must be corroborated by the
    # corresponding multi-horizon taker-flow direction.
    buy_absorption_confirmed = absorption_side == "BUY" and cvd_direction == "SELL"
    sell_absorption_confirmed = absorption_side == "SELL" and cvd_direction == "BUY"

    contradictory = (
        (absorption_side == "BUY" and cvd_direction == "BUY")
        or (absorption_side == "SELL" and cvd_direction == "SELL")
        or (buy_absorption_confirmed and sell_absorption_confirmed)
    )
    if contradictory:
        base["state"] = "MIXED_UNCERTAIN"
        base["reason_codes"].append("FLOW_AND_PRICE_RESPONSE_CONFLICT")
        base["interpretation"] = "Bukti tekanan dan respons harga saling bertentangan; klasifikasi ditahan."
    elif buy_absorption_confirmed:
        base["state"] = "POSSIBLE_ACCUMULATION"
        base["reason_codes"].append("SELL_FLOW_WITH_BUY_ABSORPTION_RESPONSE")
        if gate_detected:
            base["reason_codes"].append("GATEFLOW_RECLAIM_CORROBORATION")
        base["interpretation"] = "Ada tekanan jual lintas horizon tetapi progres turun terbatas. Ini hipotesis akumulasi, bukan bukti pelaku tertentu."
    elif sell_absorption_confirmed:
        base["state"] = "POSSIBLE_DISTRIBUTION"
        base["reason_codes"].append("BUY_FLOW_WITH_SELL_ABSORPTION_RESPONSE")
        base["interpretation"] = "Ada tekanan beli lintas horizon tetapi progres naik terbatas. Ini hipotesis distribusi, bukan bukti pelaku tertentu."
    elif activity_flags or flow.get("is_outlier"):
        base["state"] = "ABNORMAL_VOLUME_OR_FLOW"
        base["reason_codes"].append("ACTIVITY_ANOMALY_WITHOUT_ABSORPTION_CONFIRMATION")
        base["interpretation"] = "Aktivitas volume atau taker flow tidak biasa, tetapi bukti belum cukup untuk menyebut akumulasi/distribusi."
    elif cvd_direction == "MIXED" and absorption_side == "NONE" and not gate_detected and not activity_flags and not flow.get("is_outlier"):
        base["state"] = "HEALTHY_SIDEWAYS"
        base["reason_codes"].append("SIDEWAYS_WITHOUT_DETECTED_DIRECTIONAL_ANOMALY")
        base["interpretation"] = "Konsolidasi terkonfirmasi, flow lintas horizon campuran, dan tidak ada anomali/absorpsi terdeteksi pada sampel ini."
    else:
        base["state"] = "MIXED_UNCERTAIN"
        base["reason_codes"].append("NO_CONSENSUS_BETWEEN_EVIDENCE_FAMILIES")
        base["interpretation"] = "Ada indikasi arah atau konteks, tetapi belum ada konfirmasi independen yang cukup."

    # This stage only classifies the consolidation/anomaly snapshot. It does
    # not monitor post-sideways range breaks, so breakout/reversal remain open.
    base["post_sideways_monitoring"] = {
        "implemented": True,
        "reserved_states": ["BREAKOUT_CONFIRMED", "BEARISH_BREAKDOWN_CONFIRMED", "FAILED_UPSIDE_BREAKOUT", "FAILED_DOWNSIDE_BREAKOUT", "REVERSAL_CONFIRMED"],
        "reason": "Implemented separately in ari_monitor.py; see the top-level post_sideways result.",
    }
    return base
