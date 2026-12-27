"""Input validation and security regression tests aligned with current backend/api.py."""
import os
import sys
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import api


class TestApiValidation(unittest.TestCase):
    def setUp(self):
        self.client = api.app.test_client()
        self.csrf_token = "test-val-csrf"
        self.client.set_cookie("XSRF-TOKEN", self.csrf_token)
        self.headers = {"X-XSRF-TOKEN": self.csrf_token}

    def test_health_endpoint_returns_200(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json().get("status"), "healthy")

    def test_weather_coords_missing_params_returns_400(self):
        res = self.client.get("/api/weather/coords")
        self.assertEqual(res.status_code, 400)

    def test_weather_coords_non_numeric_returns_400(self):
        res = self.client.get("/api/weather/coords?lat=abc&lon=xyz")
        self.assertEqual(res.status_code, 400)

    def test_soil_coords_missing_params_returns_400(self):
        res = self.client.get("/api/soil/coords")
        self.assertEqual(res.status_code, 400)

    def test_farm_analyze_missing_coords_returns_400(self):
        res = self.client.post("/api/farm/analyze", json={}, headers=self.headers)
        self.assertEqual(res.status_code, 400)

    def test_farm_analyze_non_numeric_coords_returns_400(self):
        res = self.client.post(
            "/api/farm/analyze",
            json={"latitude": "bad", "longitude": "coords"},
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 400)

    def test_farm_analyze_requires_csrf(self):
        res = self.client.post("/api/farm/analyze", json={"latitude": 17.38, "longitude": 78.48})
        self.assertEqual(res.status_code, 403)

    def test_chat_rejects_oversized_message_with_413(self):
        res = self.client.post("/api/chat", json={"message": "x" * 4001}, headers=self.headers)
        self.assertEqual(res.status_code, 413)

    def test_weather_by_coords_missing_key_returns_error_not_fake_data(self):
        import etl.weather_etl as weather_etl
        with patch.object(weather_etl, "OWM_KEY", ""):
            result = weather_etl.get_weather_by_coords(17.385, 78.486)
        self.assertIn("error", result)
        self.assertFalse(result.get("ok", False))

    def test_proxy_fix_config_respects_trusted_proxy_count(self):
        self.assertGreaterEqual(api._trusted_proxy_count, 0)


if __name__ == "__main__":
    unittest.main()
