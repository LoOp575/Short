import unittest

from ari_stage2_config import (
    DAILY_CANDLE_COUNT,
    P_ACC_PROVISIONAL_INTERCEPT,
    P_ACC_PROVISIONAL_WEIGHTS,
    WEIGHT_LAB_GATES,
    has_complete_daily_history,
    split_daily_history,
)


class TestAriStage2Config(unittest.TestCase):
    def test_provisional_weights_match_cyt_starting_values(self):
        self.assertEqual(
            P_ACC_PROVISIONAL_WEIGHTS,
            {
                "organic_growth": 0.90,
                "acceleration": 0.60,
                "demand_lead": 0.70,
                "taker_buy_share": 0.60,
                "flow_stability": 0.50,
                "relative_volume": 0.40,
                "vwap_distance": 0.40,
                "market_regime": 0.30,
            },
        )
        self.assertEqual(P_ACC_PROVISIONAL_INTERCEPT, -0.55)

    def test_daily_history_requires_90_closed_candles(self):
        self.assertFalse(has_complete_daily_history(89))
        self.assertTrue(has_complete_daily_history(DAILY_CANDLE_COUNT))
        self.assertTrue(has_complete_daily_history(100))

    def test_daily_history_is_split_into_three_chronological_windows(self):
        candles = list(range(100))
        windows = split_daily_history(candles)
        self.assertEqual(windows["baseline"], list(range(10, 40)))
        self.assertEqual(windows["development"], list(range(40, 70)))
        self.assertEqual(windows["recent"], list(range(70, 100)))

    def test_insufficient_history_is_rejected(self):
        with self.assertRaises(ValueError):
            split_daily_history(list(range(89)))

    def test_weight_lab_gates_remain_chronological(self):
        self.assertEqual(WEIGHT_LAB_GATES["minimum_samples"], 200)
        self.assertEqual(WEIGHT_LAB_GATES["minimum_auc"], 0.60)
        self.assertEqual(WEIGHT_LAB_GATES["minimum_precision"], 0.55)
        self.assertFalse(WEIGHT_LAB_GATES["shuffle_time_series"])


if __name__ == "__main__":
    unittest.main()
