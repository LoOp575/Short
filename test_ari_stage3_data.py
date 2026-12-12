import unittest
from unittest.mock import patch

from ari_stage3_data import (
    fetch_coinboss_liquidation_notionals,
    fetch_oi_flow,
    fetch_spot_flow,
    Stage3AdapterError,
)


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

    def test_coinboss_map_sums_modelled_usd_notionals_by_side(self):
        now = 2_000_000_000_000
        payload = {
            "symbol": "BTCUSDT",
            "range": "1d",
            "updatedAt": now - 60_000,
            "currentPrice": 100.0,
            "bins": [
                {"price": 90.0, "side": "long", "total": 120.0},
                {"price": 95.0, "side": "buy", "tiers": {"10": 30.0, "25": 20.0}},
                {"price": 105.0, "side": "short", "total": 200.0},
                {"price": 110.0, "side": "sell", "total": 80.0},
            ],
        }
        with patch("ari_stage3_data._get_json", return_value=payload):
            result = fetch_coinboss_liquidation_notionals("BTCUSDT", now_ms=now)
        self.assertEqual(result["short_liq_above"], 280.0)
        self.assertEqual(result["long_liq_below"], 170.0)
        self.assertEqual(result["quote_asset"], "USD")
        self.assertEqual(result["estimate_type"], "MODEL_ESTIMATED")
        self.assertEqual(result["source"], "COINBOSS_LIQ_MAP_1D")

    def test_coinboss_map_rejects_stale_snapshot(self):
        now = 2_000_000_000_000
        payload = {
            "symbol": "BTCUSDT", "updatedAt": now - 1_900_000,
            "currentPrice": 100.0,
            "bins": [
                {"price": 90.0, "side": "long", "total": 100.0},
                {"price": 110.0, "side": "short", "total": 100.0},
            ],
        }
        with patch("ari_stage3_data._get_json", return_value=payload):
            with self.assertRaisesRegex(Stage3AdapterError, "stale"):
                fetch_coinboss_liquidation_notionals("BTCUSDT", now_ms=now)

    def test_coinboss_map_rejects_symbol_mismatch(self):
        now = 2_000_000_000_000
        payload = {
            "symbol": "ETHUSDT", "updatedAt": now - 1_000,
            "currentPrice": 100.0,
            "bins": [
                {"price": 90.0, "side": "long", "total": 100.0},
                {"price": 110.0, "side": "short", "total": 100.0},
            ],
        }
        with patch("ari_stage3_data._get_json", return_value=payload):
            with self.assertRaisesRegex(Stage3AdapterError, "symbol mismatch"):
                fetch_coinboss_liquidation_notionals("BTCUSDT", now_ms=now)

    def test_coinboss_map_rejects_wrong_side_of_current_price(self):
        now = 2_000_000_000_000
        payload = {
            "symbol": "BTCUSDT", "updatedAt": now - 1_000,
            "currentPrice": 100.0,
            "bins": [
                {"price": 105.0, "side": "long", "total": 100.0},
                {"price": 110.0, "side": "short", "total": 100.0},
            ],
        }
        with patch("ari_stage3_data._get_json", return_value=payload):
            with self.assertRaisesRegex(Stage3AdapterError, "not below"):
                fetch_coinboss_liquidation_notionals("BTCUSDT", now_ms=now)

    def test_oi_flow_rejects_insufficient_history(self):
        with patch("ari_stage3_data._get_json", return_value=[]):
            with self.assertRaises(Stage3AdapterError):
                fetch_oi_flow("TESTUSDT", now_ms=50 * 86_400_000)


if __name__ == "__main__":
    unittest.main()
