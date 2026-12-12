import unittest

from ari_classifier import classify_behavior


def sideways_stage():
    return {"state": "SIDEWAYS_CONFIRMED", "event": {"timestamp_ms": 1_800_000_000_000}}


def evidence(cvd="MIXED", absorption="NONE", flags=None, outlier=False, flow_side="NEUTRAL"):
    return {
        "state": "UNRESOLVED",
        "timeframe": "5m",
        "flags": flags or [],
        "volume": {"base_volume_robust_z": 0.2, "quote_volume_robust_z": 0.1},
        "taker_flow": {
            "side": flow_side,
            "is_outlier": outlier,
            "baseline_ready": True,
            "baseline_samples": 96,
        },
        "cvd": {
            "aligned_direction": cvd,
            "imbalance": {"5m": 0.1, "15m": 0.1, "30m": 0.1, "2h": 0.1},
        },
        "absorption": {"side": absorption, "index": 0.6},
        "market_context": {"vwap_distance_pct": 0.1},
    }


class BehaviorClassifierTests(unittest.TestCase):
    def test_accumulation_requires_sell_flow_and_buy_absorption(self):
        result = classify_behavior(sideways_stage(), evidence(cvd="SELL", absorption="BUY"))
        self.assertEqual(result["state"], "POSSIBLE_ACCUMULATION")
        self.assertIn("SELL_FLOW_WITH_BUY_ABSORPTION_RESPONSE", result["reason_codes"])
        self.assertFalse(result["is_trade_signal"])
        self.assertIsNone(result["probability"])

    def test_distribution_requires_buy_flow_and_sell_absorption(self):
        result = classify_behavior(sideways_stage(), evidence(cvd="BUY", absorption="SELL"))
        self.assertEqual(result["state"], "POSSIBLE_DISTRIBUTION")

    def test_single_abnormal_volume_flag_is_not_accumulation(self):
        result = classify_behavior(
            sideways_stage(),
            evidence(flags=["ABNORMAL_QUOTE_VOLUME"]),
        )
        self.assertEqual(result["state"], "ABNORMAL_VOLUME_OR_FLOW")

    def test_absorption_flag_without_flow_corroboration_is_not_abnormal_volume(self):
        result = classify_behavior(
            sideways_stage(),
            evidence(cvd="MIXED", absorption="BUY", flags=["POSSIBLE_BUY_ABSORPTION"]),
        )
        self.assertEqual(result["state"], "MIXED_UNCERTAIN")

    def test_healthy_sideways_requires_mixed_flow_and_no_detected_anomaly(self):
        result = classify_behavior(sideways_stage(), evidence())
        self.assertEqual(result["state"], "HEALTHY_SIDEWAYS")

    def test_conflicting_flow_and_absorption_stays_uncertain(self):
        result = classify_behavior(sideways_stage(), evidence(cvd="BUY", absorption="BUY"))
        self.assertEqual(result["state"], "MIXED_UNCERTAIN")
        self.assertIn("FLOW_AND_PRICE_RESPONSE_CONFLICT", result["reason_codes"])

    def test_missing_prior_flow_baseline_stays_unresolved(self):
        item = evidence()
        item["taker_flow"]["baseline_ready"] = False
        result = classify_behavior(sideways_stage(), item)
        self.assertEqual(result["state"], "UNRESOLVED")
        self.assertIn("TAKER_FLOW_PRIOR_96_BASELINE", result["data_quality"]["missing"])

    def test_gateflow_alone_does_not_claim_accumulation(self):
        result = classify_behavior(
            sideways_stage(),
            evidence(cvd="MIXED"),
            {"status": "DETECTED", "detected": True, "pattern": "SELL_SPIKE_RECLAIM"},
        )
        self.assertEqual(result["state"], "MIXED_UNCERTAIN")

    def test_non_sideways_stage_does_not_force_a_behavior_label(self):
        result = classify_behavior({"state": "REBOUND_ACTIVE"})
        self.assertEqual(result["state"], "UNRESOLVED")
        self.assertIn("SIDEWAYS_NOT_CONFIRMED", result["reason_codes"])

    def test_breakout_and_reversal_monitor_is_declared_separate(self):
        result = classify_behavior(sideways_stage(), evidence())
        self.assertTrue(result["post_sideways_monitoring"]["implemented"])
        self.assertEqual(
            result["post_sideways_monitoring"]["reserved_states"],
            ["BREAKOUT_CONFIRMED", "BEARISH_BREAKDOWN_CONFIRMED", "FAILED_UPSIDE_BREAKOUT", "FAILED_DOWNSIDE_BREAKOUT", "REVERSAL_CONFIRMED"],
        )


if __name__ == "__main__":
    unittest.main()
