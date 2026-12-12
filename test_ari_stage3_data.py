import unittest
from unittest.mock import patch

from ari_stage3_data import fetch_oi_flow, fetch_spot_flow, Stage3AdapterError


class Stage3DataAdapterTests(unittest.TestCase):
    def test_spot_flow_uses_quote_weighted_taker_imbalance(self):
        now = 20 * 86_400_000
        raw = []
        for day, quote_volume, buy_quote in [
            (10, 1000, 600),
            (11, 2000, 900),
            (12, 1500, 900),
            (13, 1000, 500),
        ]:
            row = [day * 86_400_000, "1", "1", "1", "1", "100",
                   (day + 1) * 86_400_000 - 1, str(quote_volume), 10,
                   "50", str(buy_quote), "0"]
            raw.append(row)
        with patch("ari_stage3_data._get_json", return_value=raw):
            result = fetch_spot_flow("TESTUSDT", now_ms=now, window_days=4)
        expected = (2 * 2900 - 5500) / 5500
        self.assertAlmostEqual(result["value"], expected)
        self.assertEqual(result["source"], "BINANCE_SPOT_1D_KLINES")

    def test_oi_flow_is_bounded_and_uses_closed_history(self):
        now = 50 * 86_400_000
        raw = []
        values = [1000, 1002, 1001, 1004, 1003, 1005, 1004, 1008, 1010, 1020]
        for day, value in enumerate(values, start=20):
            raw.append({
                "timestamp": day * 86_400_000,
                "sumOpenInterestValue": str(value),
            })
        with patch("ari_stage3_data._get_json", return_value=raw):
            result = fetch_oi_flow("TESTUSDT", now_ms=now, history_days=10)
        self.assertGreaterEqual(result["value"], -1.0)
        self.assertLessEqual(result["value"], 1.0)
        self.assertEqual(result["source"], "BINANCE_USDM_OPEN_INTEREST_HIST")

    def test_oi_flow_rejects_insufficient_history(self):
        with patch("ari_stage3_data._get_json", return_value=[]):
            with self.assertRaises(Stage3AdapterError):
                fetch_oi_flow("TESTUSDT", now_ms=50 * 86_400_000)


if __name__ == "__main__":
    unittest.main()
