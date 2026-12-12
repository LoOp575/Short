import unittest

from ari_stage3_engine import (
    Stage3DataError,
    analyze_gt_probability,
    expected_value,
    liquidity_pressure,
    liquidation_magnet,
)


def daily_candles(count=90):
    rows = []
    price = 100.0
    for index in range(count):
        next_price = price * (1.001 if index % 3 else 0.999)
        rows.append({
            "timestamp": index * 86_400_000,
            "close_time": (index + 1) * 86_400_000 - 1,
            "open": price,
            "high": max(price, next_price) * 1.01,
            "low": min(price, next_price) * 0.99,
            "close": next_price,
        })
        price = next_price
    return rows


class GTFormulaTests(unittest.TestCase):
    def test_liquidation_magnet(self):
        self.assertAlmostEqual(liquidation_magnet(80, 20), 0.6)

    def test_liquidity_pressure(self):
        self.assertAlmostEqual(liquidity_pressure(1, 0, -1), 0.1)

    def test_expected_value(self):
        self.assertAlmostEqual(expected_value(0.6, 10, 0.2, 5), 5.0)

    def test_probability_scenarios_sum_to_one(self):
        result = analyze_gt_probability(
            daily_candles(),
            spot_flow=0.25,
            oi_flow=0.10,
            short_liq_above=80_000,
            long_liq_below=20_000,
            lambda_flow=0.001,
            scenario_band_pct=2.0,
            horizon_days=7,
            simulations=500,
            seed=7,
            now_ms=100 * 86_400_000,
        )
        probabilities = result["probabilities"]
        self.assertAlmostEqual(probabilities["pump"] + probabilities["sideway"] + probabilities["dump"], 1.0)
        for scenario in result["scenarios"].values():
            if scenario["count"] > 0:
                self.assertEqual(len(scenario["path"]), 8)
            else:
                self.assertEqual(scenario["path"], [])
        self.assertEqual(result["horizon_days"], 7)

    def test_signed_lambda_is_allowed_when_calibration_is_negative(self):
        result = analyze_gt_probability(
            daily_candles(),
            spot_flow=0.25,
            oi_flow=0.10,
            short_liq_above=80_000,
            long_liq_below=20_000,
            lambda_flow=-0.001,
            scenario_band_pct=2.0,
            horizon_days=7,
            simulations=500,
            seed=7,
            now_ms=100 * 86_400_000,
        )
        self.assertLess(result["gt_inputs"]["lambda_flow"], 0)

    def test_daily_candle_timestamps_must_be_strictly_increasing(self):
        candles = daily_candles()
        candles[20], candles[21] = candles[21], candles[20]
        with self.assertRaisesRegex(Stage3DataError, "strictly increasing"):
            analyze_gt_probability(
                candles, spot_flow=0.1, oi_flow=0.1,
                short_liq_above=100, long_liq_below=50,
                lambda_flow=0.001, scenario_band_pct=2.0,
                simulations=100, now_ms=100 * 86_400_000,
            )

    def test_daily_candle_gaps_are_rejected(self):
        candles = daily_candles()
        for candle in candles[30:]:
            candle["timestamp"] += 86_400_000
        with self.assertRaisesRegex(Stage3DataError, "gaps or irregular"):
            analyze_gt_probability(
                candles, spot_flow=0.1, oi_flow=0.1,
                short_liq_above=100, long_liq_below=50,
                lambda_flow=0.001, scenario_band_pct=2.0,
                simulations=100, now_ms=100 * 86_400_000,
            )

    def test_flow_must_be_normalized(self):
        with self.assertRaises(Stage3DataError):
            liquidity_pressure(1.5, 0, 0)

    def test_zero_liquidation_map_is_rejected(self):
        with self.assertRaises(Stage3DataError):
            liquidation_magnet(0, 0)


if __name__ == "__main__":
    unittest.main()
