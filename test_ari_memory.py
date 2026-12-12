import unittest

from ari_memory import calculate_outcome, persist_scan_event


class AriMemoryTests(unittest.TestCase):
    def test_outcome_calculates_return_mfe_and_mae(self):
        trigger_open = 1_800_000_000_000
        event_close = trigger_open + 300_000
        target = event_close + 5 * 60_000
        candles = [
            {"timestamp": trigger_open, "close_time": event_close - 1,
             "high": 150.0, "low": 50.0, "close": 100.0},
            {"timestamp": event_close, "close_time": event_close + 299_999,
             "high": 104.0, "low": 98.0, "close": 102.0},
        ]
        result = calculate_outcome(
            candles,
            event_close_ms=event_close,
            target_ms=event_close + 299_999,
            reference_price=100.0,
            now_ms=event_close + 299_999,
        )
        self.assertIsNotNone(result)
        self.assertAlmostEqual(result["return_pct"], 2.0)
        self.assertAlmostEqual(result["mfe_pct"], 4.0)
        self.assertAlmostEqual(result["mae_pct"], -2.0)
        self.assertEqual(result["status"], "COMPLETE")

    def test_outcome_waits_until_horizon(self):
        self.assertIsNone(calculate_outcome(
            [], event_close_ms=1_800_000_000_000,
            target_ms=1_800_000_300_000, reference_price=100.0,
            now_ms=1_800_000_200_000,
        ))

    def test_missing_credentials_never_blocks_scanner(self):
        import os
        old_url = os.environ.pop("SUPABASE_URL", None)
        old_secret = os.environ.pop("SUPABASE_SECRET_KEY", None)
        old_legacy = os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        try:
            result = persist_scan_event(
                symbol="BTCUSDT",
                stage={"event": {"timestamp_ms": 1}},
                lifecycle={"event_id": "ARI-BTCUSDT-1"},
                candles=[],
            )
            self.assertEqual(result["status"], "disabled")
        finally:
            if old_url is not None:
                os.environ["SUPABASE_URL"] = old_url
            if old_secret is not None:
                os.environ["SUPABASE_SECRET_KEY"] = old_secret
            if old_legacy is not None:
                os.environ["SUPABASE_SERVICE_ROLE_KEY"] = old_legacy


if __name__ == "__main__":
    unittest.main()
