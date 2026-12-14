import unittest
from unittest.mock import patch

from ari_qdr_history import build_qdr_history, build_qdr_timeframe_history
from ari_stage2_engine import Stage2DataError, analyze_stage2
from market_scanner import fetch_qdr_indicator_history

DAY_MS = 86_400_000


def make_daily_candles(count=179):
    rows = []
    start = 1_700_000_000_000
    for index in range(count):
        close = 100.0 + index * 0.08
        volume = 1000.0 + (index // 30) * 180.0
        open_price = close - (0.15 if index % 2 else -0.08)
        rows.append({
            "timestamp": start + index * DAY_MS,
            "close_time": start + index * DAY_MS + DAY_MS - 1,
            "open": open_price,
            "high": max(open_price, close) * 1.01,
            "low": min(open_price, close) * 0.99,
            "close": close,
            "volume": volume,
            "quote_volume": volume * close,
            "trades": 500 + index * 2,
            "taker_buy_volume": volume * (0.51 + (index % 5) * 0.005),
        })
    return rows


class QDRHistoryTests(unittest.TestCase):
    def test_builds_90_rolling_qdr_points_from_179_closed_daily_candles(self):
        candles = make_daily_candles()
        now_ms = candles[-1]["close_time"] + 1

        result = build_qdr_history(candles, now_ms=now_ms)

        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["formula"], "CYT_SCREENING_V2_QDR")
        self.assertEqual(result["required_closed_daily_candles"], 179)
        self.assertEqual(result["points_count"], 90)
        self.assertEqual(result["points"][0]["time_ms"], candles[89]["close_time"])
        self.assertEqual(result["points"][-1]["time_ms"], candles[-1]["close_time"])
        self.assertTrue(all(0.0 <= point["value"] <= 100.0 for point in result["points"]))

    def test_latest_qdr_matches_existing_stage2_qdr_score(self):
        candles = make_daily_candles()
        now_ms = candles[-1]["close_time"] + 1

        history = build_qdr_history(candles, now_ms=now_ms)
        current = analyze_stage2(candles[-90:], now_ms=now_ms)

        self.assertEqual(history["latest"], current["scores"]["demand_quality_qdr"])

    def test_rejects_insufficient_history_without_fabricating_points(self):
        candles = make_daily_candles(178)
        with self.assertRaisesRegex(Stage2DataError, "requires 179"):
            build_qdr_history(candles, now_ms=candles[-1]["close_time"] + 1)

    def test_standalone_indicator_requests_180_raw_klines_for_179_closed_candles(self):
        candles = make_daily_candles()
        with patch("market_scanner._fetch_candles", return_value=candles) as fetch:
            result = fetch_qdr_indicator_history(
                "BTCUSDT",
                now_ms=candles[-1]["close_time"] + 1,
            )

        fetch.assert_called_once_with("BTCUSDT", "1d", 180, DAY_MS)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["points_count"], 90)
        self.assertEqual(result["symbol"], "BTCUSDT")

    def test_intraday_qdr_uses_selected_interval_and_returns_varying_points(self):
        interval_ms = 15 * 60 * 1000
        candles = make_daily_candles(179)
        for index, candle in enumerate(candles):
            candle["timestamp"] = 1_700_000_000_000 + index * interval_ms
            candle["close_time"] = candle["timestamp"] + interval_ms - 1
        result = build_qdr_timeframe_history(candles, interval_ms=interval_ms)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["mode"], "TIMEFRAME_ADAPTIVE_DISPLAY_ONLY")
        self.assertEqual(result["points_count"], 90)
        self.assertEqual(result["required_closed_candles"], 179)
        self.assertEqual(result["interval_ms"], interval_ms)
        self.assertGreater(len({point["value"] for point in result["points"]}), 1)
        self.assertTrue(all(0.0 <= point["value"] <= 100.0 for point in result["points"]))

    def test_intraday_qdr_rejects_irregular_interval(self):
        interval_ms = 60 * 60 * 1000
        candles = make_daily_candles(179)
        for index, candle in enumerate(candles):
            candle["timestamp"] = 1_700_000_000_000 + index * interval_ms
            candle["close_time"] = candle["timestamp"] + interval_ms - 1
        candles[-1]["close_time"] += 1
        with self.assertRaisesRegex(Stage2DataError, "irregular candle interval"):
            build_qdr_timeframe_history(candles, interval_ms=interval_ms)

    def test_standalone_indicator_requests_selected_intraday_interval(self):
        interval_ms = 15 * 60 * 1000
        candles = make_daily_candles(389)
        for index, candle in enumerate(candles):
            candle["timestamp"] = 1_700_000_000_000 + index * interval_ms
            candle["close_time"] = candle["timestamp"] + interval_ms - 1
        with patch("market_scanner._fetch_candles", return_value=candles) as fetch:
            result = fetch_qdr_indicator_history("BTCUSDT", interval="15m")
        fetch.assert_called_once_with("BTCUSDT", "15m", 400, interval_ms)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["interval"], "15m")
        self.assertEqual(result["mode"], "TIMEFRAME_ADAPTIVE_DISPLAY_ONLY")
        self.assertEqual(result["points_count"], 300)
    def test_standalone_indicator_rejects_invalid_symbol(self):
        with self.assertRaisesRegex(Exception, "USDT perpetual"):
            fetch_qdr_indicator_history("../BTC")

    def test_rejects_irregular_daily_spacing(self):
        candles = make_daily_candles()
        candles[-1]["close_time"] += 1
        with self.assertRaisesRegex(Stage2DataError, "irregular daily close"):
            build_qdr_history(candles, now_ms=candles[-1]["close_time"] + 1)


if __name__ == "__main__":
    unittest.main()
