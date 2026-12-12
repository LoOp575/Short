import unittest

from ari_monitor import monitor_post_sideways


INTERVAL = 300_000
START = 1_800_000_000_000


def candle(index, close, *, spread=0.01, volume=100.0, buy_share=0.52):
    opened = START + index * INTERVAL
    previous = close
    return {
        "timestamp": opened,
        "close_time": opened + INTERVAL - 1,
        "open": previous,
        "high": close + spread,
        "low": close - spread,
        "close": close,
        "volume": volume,
        "taker_buy_volume": volume * buy_share,
    }


def fixture(post):
    rows = []
    # Pre-event high-range regime forms the compression reference.
    for i in range(72):
        close = 100.8 if i % 2 else 99.2
        rows.append(candle(i, close, spread=0.2, volume=100.0))
    event_index = 72
    rows.append(candle(event_index, 104.0, spread=0.1, volume=150.0, buy_share=0.7))
    rows.extend(post)
    event_close = START + event_index * INTERVAL + INTERVAL - 1
    stage = {"state": "REBOUND_ACTIVE", "event": {"timestamp_ms": event_close}}
    return rows, stage


def flat_post(count=36):
    return [
        candle(73 + i, 104.01 if i % 2 else 103.99, spread=0.01, volume=100.0)
        for i in range(count)
    ]


class PostSidewaysMonitorTests(unittest.TestCase):
    def test_waits_when_event_is_missing(self):
        result = monitor_post_sideways([], {"state": "WAITING_FOR_REBOUND"})
        self.assertEqual(result["state"], "WAITING_FOR_EVENT")
        self.assertFalse(result["is_trade_signal"])

    def test_waits_for_minimum_post_event_history(self):
        rows, stage = fixture(flat_post(20))
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "WAITING_FOR_POST_REBOUND_HISTORY")

    def test_detects_anchor_and_keeps_monitoring_without_break(self):
        rows, stage = fixture(flat_post())
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "SIDEWAYS_MONITORING")
        self.assertIsNotNone(result["anchor"])
        self.assertEqual(result["anchor"]["bars"], 12)
        self.assertGreater(result["bars_after_anchor"], 0)

    def test_confirms_upside_breakout_only_with_price_flow_and_volume(self):
        post = flat_post()
        post.extend([
            candle(109, 104.25, spread=0.03, volume=250.0, buy_share=0.78),
            candle(110, 104.35, spread=0.03, volume=260.0, buy_share=0.80),
        ])
        rows, stage = fixture(post)
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "BREAKOUT_CONFIRMED")
        self.assertEqual(result["direction"], "UP")
        self.assertTrue(result["activity_confirmation"]["confirmed"])

    def test_one_candle_excursion_that_returns_inside_is_failed_breakout(self):
        post = flat_post()
        post.extend([
            candle(109, 104.25, spread=0.03, volume=120.0, buy_share=0.7),
            candle(110, 104.00, spread=0.02, volume=110.0, buy_share=0.5),
        ])
        rows, stage = fixture(post)
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "FAILED_UPSIDE_BREAKOUT")

    def test_breakout_without_directional_activity_stays_pending(self):
        post = flat_post()
        post.extend([
            candle(109, 104.25, spread=0.03, volume=250.0, buy_share=0.50),
            candle(110, 104.35, spread=0.03, volume=260.0, buy_share=0.50),
        ])
        rows, stage = fixture(post)
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "BREAKOUT_PENDING_ACTIVITY")
        self.assertFalse(result["activity_confirmation"]["confirmed"])

    def test_confirms_downside_breakdown_with_sell_flow_and_volume(self):
        post = flat_post()
        post.extend([
            candle(109, 103.70, spread=0.03, volume=250.0, buy_share=0.20),
            candle(110, 103.60, spread=0.03, volume=260.0, buy_share=0.18),
        ])
        rows, stage = fixture(post)
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "BEARISH_BREAKDOWN_CONFIRMED")
        self.assertEqual(result["direction"], "DOWN")
        self.assertTrue(result["activity_confirmation"]["confirmed"])

    def test_one_candle_downside_excursion_that_returns_inside_is_failed(self):
        post = flat_post()
        post.extend([
            candle(109, 103.70, spread=0.03, volume=120.0, buy_share=0.2),
            candle(110, 104.00, spread=0.02, volume=110.0, buy_share=0.5),
        ])
        rows, stage = fixture(post)
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "FAILED_DOWNSIDE_BREAKOUT")

    def test_opposite_confirmed_range_break_is_reversal(self):
        post = flat_post()
        post.extend([
            candle(109, 104.25, spread=0.03, volume=250.0, buy_share=0.78),
            candle(110, 104.35, spread=0.03, volume=260.0, buy_share=0.80),
            candle(111, 103.70, spread=0.03, volume=250.0, buy_share=0.20),
            candle(112, 103.60, spread=0.03, volume=260.0, buy_share=0.18),
        ])
        rows, stage = fixture(post)
        result = monitor_post_sideways(rows, stage)
        self.assertEqual(result["state"], "REVERSAL_CONFIRMED")
        self.assertEqual(result["direction"], "DOWN")


if __name__ == "__main__":
    unittest.main()
