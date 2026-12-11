import unittest

from ari_engine import analyze_ari, candidate_from_24h_low, efficiency_ratio, robust_zscore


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

    def test_insufficient_data(self):
        result = analyze_ari([{"open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}] * 10)
        self.assertEqual(result["state"], "INSUFFICIENT_DATA")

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


if __name__ == "__main__":
    unittest.main()
