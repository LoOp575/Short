import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from market_scanner import market_universe, parse_binance_klines, _scan_one, _get_futures_json, MarketDataError
from ari_engine import analyze_rebound_sideways, candidate_from_rolling_24h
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

    def test_futures_request_retries_http_429(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc, tb):
                return False
            def read(self):
                return b'{"ok":true}'

        rate_limit = HTTPError(
            "https://fapi.binance.com/test", 429, "Too Many Requests",
            {"Retry-After": "0.25"}, None,
        )
        with patch("market_scanner.urlopen", side_effect=[rate_limit, Response()]) as request:
            with patch("market_scanner.time.sleep") as sleep:
                result = _get_futures_json("/test")
        self.assertTrue(result["ok"])
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(0.25)

    def test_futures_request_fails_over_to_official_alternate_host_on_418(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc, tb):
                return False
            def read(self):
                return b'{"ok":true}'

        banned = HTTPError(
            "https://fapi.binance.com/test", 418, "I'm a teapot", {}, None,
        )
        with patch("market_scanner.urlopen", side_effect=[banned, Response()]) as request:
            with patch("market_scanner.time.sleep"):
                result = _get_futures_json("/test")
        self.assertTrue(result["ok"])
        self.assertEqual(request.call_count, 2)
        self.assertTrue(request.call_args_list[1][0][0].full_url.startswith("https://fapi1.binance.com/"))

    def test_futures_request_reports_418_after_all_official_hosts_fail(self):
        banned_primary = HTTPError(
            "https://fapi.binance.com/test", 418, "I'm a teapot", {}, None,
        )
        banned_alternate = HTTPError(
            "https://fapi1.binance.com/test", 418, "I'm a teapot", {}, None,
        )
        with patch("market_scanner.urlopen", side_effect=[banned_primary, banned_alternate]) as request:
            with self.assertRaisesRegex(MarketDataError, "HTTP 418"):
                _get_futures_json("/test")
        self.assertEqual(request.call_count, 2)

    @patch("market_scanner._get_futures_json")
    def test_market_universe_uses_all_trading_usdt_perpetuals(self, get_json):
        exchange = {"symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "ETHUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "USDCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
            {"symbol": "BTCUSDT_240628", "status": "TRADING", "contractType": "CURRENT_QUARTER", "quoteAsset": "USDT"},
            {"symbol": "BTCFDUSD", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "FDUSD"},
            {"symbol": "OLDUSDT", "status": "BREAK", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
        ]}
        tickers = [
            {"symbol": "BTCUSDT", "quoteVolume": "90000000", "lastPrice": "103.1", "lowPrice": "100", "priceChangePercent": "2"},
            {"symbol": "ETHUSDT", "quoteVolume": "1200000", "lastPrice": "104", "lowPrice": "100", "priceChangePercent": "-1"},
            {"symbol": "USDCUSDT", "quoteVolume": "5000", "lastPrice": "1", "lowPrice": "1", "priceChangePercent": "0"},
        ]
        get_json.side_effect = [exchange, tickers]
        result = market_universe()
        self.assertEqual([row["symbol"] for row in result], ["ETHUSDT", "BTCUSDT"])
        self.assertEqual(get_json.call_count, 2)
        self.assertAlmostEqual(result[0]["ticker_rebound_from_24h_low_pct"], 4.0)

    @patch("market_scanner._get_futures_json")
    def test_market_universe_has_no_20_or_100_candidate_cap(self, get_json):
        contracts = []
        tickers = []
        for i in range(125):
            symbol = f"COIN{i}USDT"
            contracts.append({
                "symbol": symbol, "status": "TRADING",
                "contractType": "PERPETUAL", "quoteAsset": "USDT",
            })
            tickers.append({
                "symbol": symbol, "quoteVolume": "1000",
                "lastPrice": "103.5", "lowPrice": "100",
                "priceChangePercent": "-2",
            })
        get_json.side_effect = [{"symbols": contracts}, tickers]
        result = market_universe()
        self.assertEqual(len(result), 125)

    @patch("market_scanner.persist_scan_event")
    @patch("market_scanner.monitor_post_sideways")
    @patch("market_scanner.analyze_rebound_sideways")
    @patch("market_scanner._fetch_candles")
    def test_stage1_uses_native_15m_history_and_defers_5m_followups(
        self, fetch_candles, analyze_stage, monitor, persist
    ):
        now = 1_800_000_000_000
        fetch_candles.return_value = [{
            "timestamp": now + i * 900_000,
            "close_time": now + i * 900_000 + 899_999,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 100.0, "taker_buy_volume": 52.0,
        } for i in range(115)]
        analyze_stage.return_value = {
            "state": "REBOUND_ACTIVE",
            "event": {"timestamp_ms": now + 190 * 900_000 + 899_999},
            "rebound": {"passed": False, "rebound_from_24h_low_pct": 2.0},
        }
        result = _scan_one({
            "symbol": "TESTUSDT", "last_price": 100.0,
            "quote_volume_24h": 1_000_000.0, "change_24h_pct": 0.0,
        })
        self.assertEqual(result["state"], "REBOUND_ACTIVE")
        self.assertEqual(result["stage1_timeframe"], "15m")
        self.assertEqual(result["candles_15m"], 115)
        self.assertEqual(result["stage1_candles_15m"], 115)
        self.assertEqual(result["candles_5m"], 0)
        fetch_candles.assert_called_once_with("TESTUSDT", "15m", 115, 900_000)
        self.assertEqual(analyze_stage.call_args.kwargs["interval_ms"], 900_000)
        self.assertEqual(analyze_stage.call_args.kwargs["as_of_ms"], fetch_candles.return_value[-1]["close_time"])
        monitor.assert_not_called()
        persist.assert_called_once()

    def test_stage1_reports_correct_minimum_for_selected_timeframe(self):
        candles = [{
            "timestamp": i * 900_000,
            "close_time": i * 900_000 + 899_999,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 100.0,
        } for i in range(96)]
        result = analyze_rebound_sideways(candles, interval_ms=900_000)
        self.assertEqual(result["state"], "INSUFFICIENT_DATA")
        self.assertEqual(result["required_candles"], 97)

    def test_missing_candle_gap_is_insufficient_data_not_scan_error(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 900_000,
            "close_time": start + i * 900_000 + 899_999,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 100.0,
        } for i in range(98) if i != 50]
        result = analyze_rebound_sideways(candles, interval_ms=900_000)
        self.assertEqual(result["state"], "INSUFFICIENT_DATA")
        self.assertIn("missing candle gap", result["reason"])

    def test_rolling_24h_low_excludes_candle_at_exact_window_start(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 900_000,
            "close_time": start + i * 900_000 + 899_999,
            "open": 10.0, "high": 10.5,
            "low": 1.0 if i == 0 else 10.0,
            "close": 10.0, "volume": 100.0,
        } for i in range(97)]
        result = candidate_from_rolling_24h(
            candles, price=10.3, as_of_ms=candles[-1]["close_time"],
            min_rebound_pct=3.0, interval_ms=900_000,
        )
        self.assertAlmostEqual(result["low_24h"], 10.0)
        self.assertAlmostEqual(result["rebound_from_24h_low_pct"], 3.0, places=6)

    @patch("index.scan_market")
    def test_market_scan_endpoint_returns_unlimited_futures_scan(self, scan_market_mock):
        scan_market_mock.return_value = {
            "ok": True, "exchange": "BINANCE_USDM_FUTURES",
            "summary": {"analyzed": 125}, "results": [],
        }
        client = TestClient(app)
        response = client.get("/api/market/scan")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["exchange"], "BINANCE_USDM_FUTURES")
        scan_market_mock.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
