import unittest
from datetime import date, timedelta

from ari_stage3_calibration import (
    Stage3CalibrationError,
    calibrate_lambda_walk_forward,
    derive_scenario_band_pct,
)


class Stage3CalibrationTests(unittest.TestCase):
    def test_lambda_fit_uses_chronological_holdout(self):
        samples = []
        for index in range(240):
            pressure = ((index % 17) - 8) / 10
            baseline = 0.002
            realized = baseline + 7 * 0.003 * pressure
            samples.append({
                "liquidity_pressure": pressure,
                "baseline_log_return_7d": baseline,
                "forward_log_return_7d": realized,
                "snapshot_date": (date(2026, 1, 1) + timedelta(days=index // 4)).isoformat(),
                "symbol": "BTCUSDT",
            })
        result = calibrate_lambda_walk_forward(samples)
        self.assertAlmostEqual(result["lambda_candidate"], 0.003, places=10)
        self.assertTrue(result["chronological_split"])
        self.assertFalse(result["shuffled"])
        self.assertFalse(result["production_promoted"])
        self.assertEqual(result["calibration_method"], "pooled_ols_with_symbol_fixed_effects")
        self.assertEqual(result["status"], "CANDIDATE_ACCEPTABLE")

    def test_lambda_requires_minimum_samples(self):
        with self.assertRaises(Stage3CalibrationError):
            calibrate_lambda_walk_forward([{
                "liquidity_pressure": 0.1,
                "baseline_log_return_7d": 0.0,
                "forward_log_return_7d": 0.01,
            }] * 20)

    def test_scenario_band_is_derived_from_seven_day_returns(self):
        closes = [100.0]
        for index in range(1, 100):
            closes.append(closes[-1] * (1.001 if index % 2 else 0.999))
        result = derive_scenario_band_pct(closes, horizon_days=7)
        self.assertGreater(result["scenario_band_pct"], 0)
        self.assertEqual(result["method"], "one_standard_deviation_over_7d_simple_returns")
        self.assertFalse(result["production_parameter"])


if __name__ == "__main__":
    unittest.main()
