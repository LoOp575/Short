import unittest
from unittest.mock import patch

from market_scanner import market_universe, parse_binance_klines
from index import app
from fastapi.testclient import TestClient


class MarketScannerTests(unittest.TestCase):
    def test_parse_binance_klines_discards_open_candle(self):
        now = 1_800_000_000_000
        raw = [
            [now - 600_000, "10", "11", "9", "10.5", "100", now - 300_001,
             "1050", 20, "55", "577.5", "0"],
            [now - 300_000, "10.5", "11", "10", "10.8", "120", now - 1,
             "1296", 25, "70", "756", "0"],
            [now, "10.8", "11", "10.7", "10.9", "10", now + 299_999,
             "109", 2, "6", "65.4", "0"],
        ]
        candles = parse_binance_klines(raw, 300_000, now_ms=now)
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[-1]["timestamp"], now - 300_000)
        self.assertEqual(candles[-1]["close_time"], now - 1)
        self.assertEqual(candles[-1]["taker_buy_volume"], 70.0)
        self.assertEqual(candles[-1]["quote_volume"], 1296.0)

    @patch("market_scanner._get_json")
    def test_market_universe_filters_non_usdt_and_stable_bases(self, get_json):
        get_json.return_value = [
            {"symbol": "BTCUSDT", "quoteVolume": "900", "lastPrice": "10", "priceChangePercent": "2"},
            {"symbol": "ETHUSDT", "quoteVolume": "1200", "lastPrice": "20", "priceChangePercent": "-1"},
            {"symbol": "USDCUSDT", "quoteVolume": "5000", "lastPrice": "1", "priceChangePercent": "0"},
            {"symbol": "BTCFDUSD", "quoteVolume": "8000", "lastPrice": "10", "priceChangePercent": "1"},
            {"symbol": "BTCUPUSDT", "quoteVolume": "700", "lastPrice": "1", "priceChangePercent": "3"},
        ]
        result = market_universe(10)
        self.assertEqual([row["symbol"] for row in result], ["ETHUSDT", "BTCUSDT"])

    @patch("market_scanner._get_json")
    def test_market_universe_prioritizes_rebound_candidates_not_only_volume(self, get_json):
        get_json.return_value = [
            {"symbol": "BTCUSDT", "quoteVolume": "90000000", "lastPrice": "110", "lowPrice": "100", "priceChangePercent": "10"},
            {"symbol": "ALTUSDT", "quoteVolume": "1000000", "lastPrice": "103.1", "lowPrice": "100", "priceChangePercent": "2"},
            {"symbol": "ETHUSDT", "quoteVolume": "50000000", "lastPrice": "102", "lowPrice": "100", "priceChangePercent": "1"},
        ]
        result = market_universe(2)
        self.assertEqual([row["symbol"] for row in result], ["ALTUSDT", "ETHUSDT"])
        self.assertAlmostEqual(result[0]["ticker_rebound_from_24h_low_pct"], 3.1)

    def test_market_scan_endpoint_rejects_invalid_limit(self):
        client = TestClient(app)
        response = client.get("/api/market/scan?limit=99")
        self.assertEqual(response.status_code, 422)

    @patch("index.scan_market")
    def test_market_scan_endpoint_returns_automatic_scan(self, scan_market_mock):
        scan_market_mock.return_value = {
            "ok": True, "exchange": "BINANCE_SPOT",
            "summary": {"analyzed": 2}, "results": [],
        }
        client = TestClient(app)
        response = client.get("/api/market/scan?limit=2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["exchange"], "BINANCE_SPOT")
        scan_market_mock.assert_called_once_with(limit=2)


if __name__ == "__main__":
    unittest.main()
