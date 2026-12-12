import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from ari_stage3_memory import (
    complete_stage3_forward_outcomes,
    load_stage3_calibration_samples,
    persist_stage3_daily_sample,
)


class Stage3MemoryTests(unittest.TestCase):
    def test_daily_snapshot_uses_ignore_duplicate_upsert(self):
        snapshot_ms = int(datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp() * 1000)
        with patch("ari_stage3_memory._has_credentials", return_value=True), patch(
            "ari_stage3_memory._request"
        ) as request:
            result = persist_stage3_daily_sample(
                symbol="BTCUSDT",
                snapshot_at_ms=snapshot_ms,
                close_price=90000,
                spot_flow=0.2,
                oi_flow=0.1,
                short_liq_above=1000,
                long_liq_below=500,
                liquidation_magnet=1 / 3,
                liquidity_pressure=0.2,
                baseline_log_return_7d=0.01,
            )
        self.assertEqual(result["status"], "stored_or_already_present")
        self.assertEqual(request.call_args.kwargs["prefer"], "resolution=ignore-duplicates,return=minimal")
        self.assertEqual(request.call_args.kwargs["payload"]["snapshot_date"], "2026-12-01")

    def test_complete_forward_outcome_uses_exact_seven_day_candle(self):
        snapshot_ms = int(datetime(2026, 12, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)
        target_ms = snapshot_ms + 7 * 86_400_000
        candles = [{
            "timestamp": target_ms,
            "close_time": target_ms + 86_400_000 - 1,
            "close": 110.0,
        }]
        now_ms = target_ms + 86_400_000
        with patch("ari_stage3_memory._has_credentials", return_value=True), patch(
            "ari_stage3_memory._request",
            side_effect=[
                [{"id": "row-1", "snapshot_date": "2026-12-01", "close_price": 100.0}],
                None,
            ],
        ) as request:
            result = complete_stage3_forward_outcomes(
                symbol="BTCUSDT", candles_1d=candles, now_ms=now_ms
            )
        self.assertEqual(result["completed"], 1)
        self.assertEqual(request.call_count, 2)
        self.assertAlmostEqual(
            request.call_args_list[1].kwargs["payload"]["forward_log_return_7d"],
            __import__("math").log(1.1),
        )

    def test_load_calibration_samples_returns_numeric_rows(self):
        with patch("ari_stage3_memory._has_credentials", return_value=True), patch(
            "ari_stage3_memory._request",
            return_value=[{
                "symbol": "BTCUSDT",
                "liquidity_pressure": "0.2",
                "forward_log_return_7d": "0.03",
                "baseline_log_return_7d": "0.01",
                "snapshot_date": "2026-12-01",
            }],
        ):
            rows = load_stage3_calibration_samples()
        self.assertEqual(rows[0]["symbol"], "BTCUSDT")
        self.assertEqual(rows[0]["liquidity_pressure"], 0.2)
        self.assertEqual(rows[0]["forward_log_return_7d"], 0.03)


if __name__ == "__main__":
    unittest.main()
