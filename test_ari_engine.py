from ari_anomaly import analyze_anomalies
from ari_gateflow import detect_gateflow
import unittest

from ari_engine import analyze_ari, candidate_from_24h_low, candidate_from_rolling_24h, analyze_rebound_sideways, efficiency_ratio, robust_zscore, variance_ratio, candles_after_event
from ari_lifecycle import build_event_lifecycle


class EventLifecycleTests(unittest.TestCase):
    def test_event_id_is_stable_for_same_symbol_and_trigger_candle(self):
        stage = {"state": "REBOUND_ACTIVE", "event": {"timestamp_ms": 1_800_000_000_299}}
        first = build_event_lifecycle("btcusdt", stage, observed_at_ms=1_800_000_600_000)
        second = build_event_lifecycle("BTCUSDT", stage, observed_at_ms=1_800_000_900_000)
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["phase"], "REBOUND")
        self.assertEqual(first["persistence"], "STATELESS_NOT_PERSISTED")

    def test_event_id_changes_when_rebound_trigger_candle_changes(self):
        first = build_event_lifecycle("ETHUSDT", {"event": {"timestamp_ms": 1000}})
        second = build_event_lifecycle("ETHUSDT", {"event": {"timestamp_ms": 2000}})
        self.assertNotEqual(first["event_id"], second["event_id"])

    def test_lifecycle_advances_only_with_observed_evidence(self):
        stage = {"state": "SIDEWAYS_CONFIRMED", "event": {"timestamp_ms": 1000}}
        sideways = build_event_lifecycle("SOLUSDT", stage)
        anomaly = build_event_lifecycle(
            "SOLUSDT", stage, anomaly={"flags": ["ABNORMAL_QUOTE_VOLUME"]}
        )
        self.assertEqual(sideways["phase"], "SIDEWAYS")
        self.assertEqual(anomaly["phase"], "ANOMALY")

    def test_unconfirmed_rebound_has_no_stable_event_id(self):
        result = build_event_lifecycle("XRPUSDT", {"state": "REBOUND_ACTIVE", "event": {}})
        self.assertIsNone(result["event_id"])
        self.assertEqual(result["phase"], "NEW")


class AriEngineTests(unittest.TestCase):
    def test_candidate_gate_from_24h_low(self):
        result = candidate_from_24h_low(103.0, 100.0)
        self.assertTrue(result["passed"])
        self.assertAlmostEqual(result["rebound_from_24h_low_pct"], 3.0)

    def test_candidate_below_threshold(self):
        self.assertFalse(candidate_from_24h_low(102.9, 100.0)["passed"])

    def test_efficiency_ratio_is_bounded(self):
        self.assertAlmostEqual(efficiency_ratio([0.01, 0.01, 0.01]), 1.0)
        self.assertGreaterEqual(efficiency_ratio([0.01, -0.01]), 0.0)

    def test_robust_zscore_handles_flat_window(self):
        self.assertTrue(abs(robust_zscore([1, 1, 1, 1, 1], 1)) < 1e-6)

    def test_variance_ratio_demeans_overlapping_log_returns(self):
        result = variance_ratio([0.01, -0.01] * 50, q=2)
        self.assertLess(result, 1e-8)

    def test_variance_ratio_rejects_invalid_returns_and_q(self):
        with self.assertRaises(ValueError):
            variance_ratio([0.01] * 20, q=1)
        with self.assertRaises(ValueError):
            variance_ratio([-1.0] * 20, q=2)

    def test_candles_after_event_excludes_trigger_and_pre_event_bars(self):
        event_close = 1_800_000_000_299
        candles = [
            {"timestamp": 1_800_000_000_000, "close_time": event_close},
            {"timestamp": 1_800_000_300_000, "close_time": 1_800_000_599_999},
            {"timestamp": 1_800_000_600_000, "close_time": 1_800_000_899_999},
        ]
        selected = candles_after_event(candles, event_close, 300_000)
        self.assertEqual([row["timestamp"] for row in selected], [1_800_000_300_000, 1_800_000_600_000])

    def test_fully_after_event_excludes_overlapping_15m_bar(self):
        event_close = 1_800_000_600_000
        candles = [
            {"timestamp": 1_800_000_000_000, "close_time": 1_800_000_899_999},
            {"timestamp": 1_800_000_900_000, "close_time": 1_800_001_799_999},
        ]
        selected = candles_after_event(candles, event_close, 900_000, fully_after=True)
        self.assertEqual([row["timestamp"] for row in selected], [1_800_000_900_000])
    def test_insufficient_data(self):
        result = analyze_ari([{"open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}] * 10)
        self.assertEqual(result["state"], "INSUFFICIENT_DATA")


    def test_rolling_24h_rebound_uses_timestamp_window(self):
        start = 1_800_000_000_000
        candles = [{"timestamp": start - 300_000, "low": 90.0, "close": 91.0}]
        candles.extend({
            "timestamp": start + i * 300_000,
            "low": 99.0 if i == 288 else 100.0,
            "close": 103.0,
        } for i in range(289))
        result = candidate_from_rolling_24h(candles, price=103.0, as_of_ms=start + 86_400_000)
        self.assertTrue(result["passed"])
        self.assertAlmostEqual(result["low_24h"], 99.0)
        self.assertTrue(result["lookahead_excluded"])

    def test_rolling_24h_rejects_unsorted_timestamps(self):
        candles = [{"timestamp": 2000, "low": 100.0}, {"timestamp": 1000, "low": 99.0}]
        with self.assertRaises(ValueError):
            candidate_from_rolling_24h(candles)

    def test_rolling_24h_excludes_future_candles(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start - 86_400_000 + i * 300_000,
            "low": 100.0,
            "close": 101.0,
        } for i in range(289)]
        candles.append({"timestamp": start + 300_000, "low": 1.0, "close": 101.0})
        result = candidate_from_rolling_24h(candles, price=103.0, as_of_ms=start)
        self.assertAlmostEqual(result["low_24h"], 100.0)


    def test_rebound_sideways_pipeline_waits_for_three_percent_event(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(289):
            close = 100.5 + (0.15 if i % 2 else -0.15)
            candles.append({
                "timestamp": start + i * 300_000,
                "open": close,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
                "volume": 1000.0,
            })
        result = analyze_rebound_sideways(candles, as_of_ms=start + 86_400_000)
        self.assertEqual(result["state"], "WAITING_FOR_REBOUND")
        self.assertFalse(result["rebound"]["passed"])

    def test_historical_rebound_event_survives_current_retracement_below_three_percent(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(576):
            if i < 288:
                close = 101.0
                low = 100.0
                high = 101.2
            elif i == 288:
                close = 104.0
                low = 103.8
                high = 104.2
            else:
                close = 104.01 if i % 2 else 103.99
                low = 103.98
                high = 104.02
            candles.append({
                "timestamp": start + i * 300_000,
                "open": close,
                "high": high,
                "low": low,
                "close": close,
                "volume": 1000.0,
            })
        # The current 24h low is now post-event; the latest price is less than
        # 3% above it, but the closed historical rebound event must remain visible.
        result = analyze_rebound_sideways(
            candles, as_of_ms=start + 575 * 300_000 + 299_999
        )
        self.assertFalse(result["rebound"]["passed"])
        self.assertEqual(result["event"]["status"], "REBOUND_CONFIRMED")
        self.assertEqual(result["event"]["timestamp_ms"], start + 288 * 300_000 + 299_999)

    def test_rebound_sideways_pipeline_confirms_compressed_range(self):
        import math
        start = 1_800_000_000_000
        candles = []
        previous = 101.0
        for i in range(576):
            if i < 520:
                close = 101.0 + 0.55 * math.sin(i * 0.55)
                wick = 0.35
            elif i < 525:
                close = 101.0 + (i - 520) * 0.8
                wick = 0.25
            else:
                close = 104.0 + (0.02 if i % 2 else -0.02)
                wick = 0.03
            op = previous
            candles.append({
                "timestamp": start + i * 300_000,
                "open": op,
                "high": max(op, close) + wick,
                "low": min(op, close) - wick,
                "close": close,
                "volume": 1000.0,
            })
            previous = close
        result = analyze_rebound_sideways(candles, as_of_ms=start + 575 * 300_000 + 299_999)
        self.assertTrue(result["rebound"]["passed"])
        self.assertEqual(result["state"], "SIDEWAYS_CONFIRMED", msg=str(result))
        self.assertFalse(result["sideways"]["multi_scale_1m_used"])


    def test_rebound_sideways_pipeline_supports_native_15m_candles(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(110):
            if i < 96:
                close = 101.0
                low, high = 100.0, 101.2
            elif i == 96:
                close = 104.0
                low, high = 103.8, 104.2
            else:
                close = 104.01 if i % 2 else 103.99
                low, high = 103.98, 104.02
            candles.append({
                "timestamp": start + i * 900_000,
                "close_time": start + i * 900_000 + 899_999,
                "open": close, "high": high, "low": low,
                "close": close, "volume": 1000.0,
            })
        result = analyze_rebound_sideways(
            candles,
            price=104.0,
            as_of_ms=candles[-1]["close_time"],
            interval_ms=900_000,
        )
        self.assertEqual(result["event"]["status"], "REBOUND_CONFIRMED", msg=str(result))
        self.assertEqual(result["sideways"]["timeframe"], "15m")
        self.assertEqual(result["state"], "SIDEWAYS_CONFIRMED", msg=str(result))

    def test_anomaly_detects_whaleglass_taker_flow_outlier(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(97):
            candles.append({
                "timestamp": start + i * 300_000,
                "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
                "volume": 100.0, "taker_buy_volume": 52.0,
                "quote_volume": 10_000.0,
            })
        candles[-1]["volume"] = 1000.0
        candles[-1]["taker_buy_volume"] = 900.0
        candles[-1]["quote_volume"] = 100_000.0
        result = analyze_anomalies(candles)
        self.assertTrue(result["taker_flow"]["is_outlier"])
        self.assertEqual(result["taker_flow"]["side"], "BUY")
        self.assertEqual(result["taker_flow"]["thresholds"]["dominance_min"], 0.25)

    def test_whaleglass_flow_outlier_waits_for_full_96_bar_baseline(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 300_000,
            "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
            "volume": 100.0, "taker_buy_volume": 52.0, "quote_volume": 10_000.0,
        } for i in range(40)]
        candles[-1]["volume"] = 1000.0
        candles[-1]["taker_buy_volume"] = 900.0
        candles[-1]["quote_volume"] = 100_000.0
        result = analyze_anomalies(candles)
        self.assertFalse(result["taker_flow"]["baseline_ready"])
        self.assertEqual(result["taker_flow"]["baseline_samples"], 39)
        self.assertFalse(result["taker_flow"]["is_outlier"])
    def test_anomaly_flags_possible_sell_absorption(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(40):
            buy_share = 0.90 if i >= 37 else 0.52
            candles.append({
                "timestamp": start + i * 300_000,
                "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
                "volume": 100.0, "taker_buy_volume": 100.0 * buy_share,
                "quote_volume": 10_000.0,
            })
        result = analyze_anomalies(candles)
        self.assertEqual(result["absorption"]["side"], "SELL")
        self.assertTrue(result["absorption"]["is_hypothesis_not_proof"])
        self.assertIn("POSSIBLE_SELL_ABSORPTION", result["flags"])

    def test_anomaly_requires_real_taker_side_data(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 300_000,
            "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
            "volume": 100.0,
        } for i in range(40)]
        with self.assertRaises(ValueError):
            analyze_anomalies(candles)

    def test_anomaly_rejects_invalid_ohlcv_geometry(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 300_000,
            "open": 100.0, "high": 99.0, "low": 99.8, "close": 100.0,
            "volume": 100.0, "taker_buy_volume": 50.0,
        } for i in range(40)]
        with self.assertRaises(ValueError):
            analyze_anomalies(candles)

    def test_robust_baseline_can_score_current_separately(self):
        baseline = [1.0, 1.1, 0.9, 1.05, 0.95, 1.02, 0.98]
        self.assertGreater(robust_zscore(baseline, 3.0), 1.0)

    def test_valid_result_shape(self):
        candles = []
        price = 100.0
        for i in range(80):
            op = price
            price *= 1.0005 if i % 7 else 0.999
            candles.append({
                "open": op, "high": max(op, price) * 1.001,
                "low": min(op, price) * 0.999, "close": price,
                "volume": 1000 + (i % 9) * 30,
                "taker_buy_volume": 530,
            })
        result = analyze_ari(candles)
        self.assertIn(result["state"], {"CONTINUE", "SIDEWAYS", "REVERSAL", "MIXED"})
        self.assertIn("scores", result)
        self.assertIn("metrics", result)


class GateFlowTests(unittest.TestCase):
    @staticmethod
    def fixture():
        start = 1_800_000_000_000
        candles = []
        price = 130.0
        for i in range(101):
            if i < 98:
                price *= 0.998
            elif i == 98:
                price *= 0.998
            elif i == 99:
                price *= 0.999
            else:
                price *= 1.005
            candles.append({
                "timestamp": start + i * 900_000,
                "open": price,
                "high": price * 1.001,
                "low": price * 0.999,
                "close": price,
                "volume": 1000.0,
                "taker_buy_volume": 400.0 if i == 98 else 900.0 if i == 100 else 800.0,
                "quote_volume": 100_000.0,
            })
        return candles, start + 101 * 900_000

    def test_gateflow_detects_native_15m_sell_spike_and_reclaim(self):
        candles, now = self.fixture()
        result = detect_gateflow(candles, now_ms=now)
        self.assertTrue(result["detected"])
        self.assertEqual(result["timeframe"], "15m")
        self.assertEqual(result["pattern"], "SELL_SPIKE_RECLAIM")
        self.assertEqual(result["lag_candles"], 2)
        self.assertGreaterEqual(result["sell_multiple"], 3.0)
        self.assertLess(result["mfi14"], 30.0)
        self.assertLessEqual(result["rise_from_spike_pct"], 1.0)
        self.assertEqual(result["source"]["commit"], "0a247bbceb27921bc81423185e3c056edcc78b84")

    def test_gateflow_rejects_too_young_listing_when_listing_time_supplied(self):
        candles, now = self.fixture()
        onboard = candles[98]["timestamp"] - 9 * 24 * 60 * 60 * 1000
        result = detect_gateflow(candles, now_ms=now, onboard_ts_ms=onboard)
        self.assertFalse(result["detected"])

    def test_gateflow_requires_real_taker_buy_data(self):
        candles, now = self.fixture()
        del candles[20]["taker_buy_volume"]
        with self.assertRaises(ValueError):
            detect_gateflow(candles, now_ms=now)

    def test_gateflow_rejects_non_15m_candle_spacing(self):
        candles, now = self.fixture()
        candles[50]["timestamp"] += 60_000
        with self.assertRaises(ValueError):
            detect_gateflow(candles, now_ms=now)

    def test_gateflow_does_not_use_unclosed_candles(self):
        candles, now = self.fixture()
        result = detect_gateflow(candles, now_ms=now - 1)
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")
        self.assertFalse(result["detected"])


if __name__ == "__main__":
    unittest.main()
