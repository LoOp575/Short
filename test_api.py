import unittest
from fastapi.testclient import TestClient

from index import app


class AriApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_health_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertFalse(response.json()["trading_enabled"])

    def test_rebound_endpoint(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 300_000,
            "low": 102.0 if i == 288 else 100.0,
            "close": 103.0,
        } for i in range(289)]
        response = self.client.post("/api/rebound", json={
            "candles": candles,
            "price": 103.0,
            "as_of_ms": start + 86_400_000,
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["passed"])
        self.assertAlmostEqual(response.json()["low_24h"], 100.0)


    def test_sideways_endpoint_requires_rebound(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(289):
            close = 100.5 + (0.15 if i % 2 else -0.15)
            candles.append({
                "timestamp": start + i * 300_000,
                "open": close,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
                "volume": 1000.0,
            })
        response = self.client.post("/api/sideways", json={
            "candles": candles,
            "as_of_ms": start + 86_400_000,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "WAITING_FOR_REBOUND")

    def test_rebound_rejects_unsorted_candles(self):
        response = self.client.post("/api/rebound", json={
            "candles": [
                {"timestamp": 2000, "low": 100.0},
                {"timestamp": 1000, "low": 99.0},
            ]
        })
        self.assertEqual(response.status_code, 422)


    def test_anomaly_endpoint_returns_flow_and_cvd(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 300_000,
            "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
            "volume": 100.0, "taker_buy_volume": 52.0,
            "quote_volume": 10_000.0,
        } for i in range(97)]
        candles[-1]["volume"] = 1000.0
        candles[-1]["taker_buy_volume"] = 900.0
        candles[-1]["quote_volume"] = 100_000.0
        response = self.client.post("/api/anomaly", json={"candles": candles})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("15m", body["cvd"]["imbalance"])
        self.assertTrue(body["taker_flow"]["is_outlier"])


    def test_ordered_scan_skips_anomaly_before_rebound_gate(self):
        start = 1_800_000_000_000
        candles = []
        for i in range(289):
            close = 100.5 + (0.15 if i % 2 else -0.15)
            candles.append({
                "timestamp": start + i * 300_000,
                "open": close, "high": close + 0.2, "low": close - 0.2,
                "close": close, "volume": 100.0, "taker_buy_volume": 52.0,
                "quote_volume": 10_000.0,
            })
        response = self.client.post("/api/scan", json={
            "candles": candles,
            "as_of_ms": start + 86_400_000,
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["state"], "WAITING_FOR_REBOUND")
        self.assertTrue(body["anomaly_skipped"])
        self.assertIsNone(body["anomaly"])
        self.assertEqual(body["behavior"]["state"], "UNRESOLVED")
        self.assertIn("SIDEWAYS_NOT_CONFIRMED", body["behavior"]["reason_codes"])
        self.assertEqual(body["post_sideways"]["state"], "WAITING_FOR_EVENT")

    def test_analyze_rejects_missing_candles(self):
        response = self.client.post("/api/analyze", json={})
        self.assertEqual(response.status_code, 422)


    def test_gateflow_endpoint_accepts_native_15m_fixture(self):
        start = 1_800_000_000_000
        candles = []
        price = 130.0
        for i in range(101):
            if i < 98:
                price *= 0.998
            elif i == 98:
                price *= 0.998
            elif i == 99:
                price *= 0.999
            else:
                price *= 1.005
            candles.append({
                "timestamp": start + i * 900_000,
                "open": price, "high": price * 1.001,
                "low": price * 0.999, "close": price,
                "volume": 1000.0,
                "taker_buy_volume": 400.0 if i == 98 else 900.0 if i == 100 else 800.0,
                "quote_volume": 100_000.0,
            })
        response = self.client.post("/api/gateflow", json={
            "candles": candles,
            "now_ms": start + 101 * 900_000,
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["detected"])
        self.assertEqual(response.json()["timeframe"], "15m")

    def test_gateflow_endpoint_rejects_missing_taker_data(self):
        start = 1_800_000_000_000
        candles = [{
            "timestamp": start + i * 900_000,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 1000.0,
        } for i in range(101)]
        response = self.client.post("/api/gateflow", json={
            "candles": candles, "now_ms": start + 101 * 900_000,
        })
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
