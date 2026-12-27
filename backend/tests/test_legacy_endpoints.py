"""Tests for legacy ML endpoints (/api/predict/crop, /api/predict/fertilizer) with CSRF."""
import os
import sys
import unittest

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import api


class TestLegacyEndpoints(unittest.TestCase):
    def setUp(self):
        self.client = api.app.test_client()
        self.csrf_token = "test-legacy-csrf"
        self.client.set_cookie("XSRF-TOKEN", self.csrf_token)
        self.headers = {"X-XSRF-TOKEN": self.csrf_token}

    def test_valid_crop_prediction(self):
        res = self.client.post(
            "/api/predict/crop",
            json={
                "N": 90,
                "P": 42,
                "K": 43,
                "temperature": 25,
                "humidity": 80,
                "ph": 6.5,
                "rainfall": 200,
            },
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertIn("best_crop", body)
        self.assertIn("alternatives", body)

    def test_crop_prediction_missing_csrf_rejected(self):
        res = self.client.post("/api/predict/crop", json={"N": 90})
        self.assertEqual(res.status_code, 403)

    def test_crop_prediction_empty_payload_rejected(self):
        res = self.client.post("/api/predict/crop", json={}, headers=self.headers)
        self.assertIn(res.status_code, (400, 422, 500))

    def test_valid_fertilizer_prediction(self):
        res = self.client.post(
            "/api/predict/fertilizer",
            json={
                "soil_type": "Loamy",
                "soil_ph": 6.5,
                "soil_moisture": 40,
                "organic_carbon": 0.6,
                "electrical_conductivity": 0.4,
                "N": 40,
                "P": 25,
                "K": 30,
                "temperature": 26,
                "humidity": 65,
                "rainfall": 120,
                "crop_type": "rice",
                "growth_stage": "Vegetative",
                "season": "Kharif",
                "irrigation": "Drip",
                "previous_crop": "cotton",
                "region": "South",
                "fertilizer_usage": "Moderate",
                "yield_last": 3000,
            },
            headers=self.headers,
        )
        self.assertIn(res.status_code, (200, 503))

    def test_fertilizer_prediction_missing_fields_returns_400(self):
        res = self.client.post("/api/predict/fertilizer", json={"N": 40}, headers=self.headers)
        self.assertEqual(res.status_code, 400)

    def test_missing_crop_model_returns_503(self):
        from unittest.mock import patch
        import predictions
        with patch.object(predictions, "crop_model", None):
            res = self.client.post(
                "/api/predict/crop",
                json={"N": 90, "P": 42, "K": 43, "temperature": 25, "humidity": 80, "ph": 6.5, "rainfall": 200},
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 503)
        self.assertIn("not trained", res.get_json().get("error", "").lower())

    def test_missing_fertilizer_model_returns_503(self):
        from unittest.mock import patch
        import predictions
        with patch.object(predictions, "fertilizer_model", None):
            res = self.client.post(
                "/api/predict/fertilizer",
                json={
                    "soil_type": "Loamy", "soil_ph": 6.5, "soil_moisture": 40,
                    "organic_carbon": 0.6, "electrical_conductivity": 0.4,
                    "N": 40, "P": 25, "K": 30, "temperature": 26,
                    "humidity": 65, "rainfall": 120, "crop_type": "rice",
                    "growth_stage": "Vegetative", "season": "Kharif",
                    "irrigation": "Drip", "previous_crop": "cotton",
                    "region": "South", "fertilizer_usage": "Moderate",
                    "yield_last": 3000,
                },
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 503)
        self.assertIn("not trained", res.get_json().get("error", "").lower())

    def test_fertilizer_prediction_missing_csrf_rejected(self):
        res = self.client.post("/api/predict/fertilizer", json={"N": 37})
        self.assertEqual(res.status_code, 403)


if __name__ == "__main__":
    unittest.main()
