"""Regression tests for explicit provenance on unavailable market data."""

import os
import sys
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import api
from etl import market_etl


class TestUnavailableMarketData(unittest.TestCase):
    def setUp(self):
        market_etl._market_cache.clear()
        self.client = api.app.test_client()
        self.csrf_token = "test-market-csrf"
        self.client.set_cookie("XSRF-TOKEN", self.csrf_token)
        self.headers = {"X-XSRF-TOKEN": self.csrf_token}

    def tearDown(self):
        market_etl._market_cache.clear()

    def test_live_api_failure_does_not_return_synthetic_mandi_rows(self):
        with patch.object(market_etl, "_try_live_api", return_value=None):
            result = market_etl.fetch_market_prices("tomato", "Telangana")

        self.assertTrue(result["ok"])
        self.assertTrue(result["fallback"])
        self.assertEqual(result["data_quality"], "unavailable")
        self.assertEqual(result["source_name"], "unavailable")
        self.assertEqual(result["records"], [])
        self.assertEqual(result["total_markets_reporting"], 0)
        self.assertIsNone(result["best_market"])
        self.assertIn("No live prices", result["data_quality_note"])

    def test_unknown_commodity_has_no_fabricated_reference_price(self):
        result = market_etl._bare_fallback("unlisted_crop", "Telangana")
        self.assertEqual(result["data_quality"], "unavailable")
        self.assertEqual(result["avg_price_per_kg"], 0)
        self.assertIsNone(result["best_market"])
        self.assertEqual(result["records"], [])

    def test_state_api_failure_does_not_return_generated_market_rows(self):
        with patch.object(market_etl, "_get_api_keys", return_value=[]):
            result = market_etl.fetch_markets_for_state("Telangana")
        self.assertTrue(result["fallback"])
        self.assertEqual(result["data_quality"], "unavailable")
        self.assertEqual(result["records"], [])
        self.assertEqual(result["total"], 0)

    def test_market_prices_endpoint_marks_failed_live_lookup_unavailable(self):
        with patch.object(market_etl, "_try_live_api", return_value=None):
            res = self.client.post(
                "/api/market-prices",
                json={"crop": "tomato", "state": "Telangana"},
                headers=self.headers,
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["is_fallback"])
        self.assertEqual(body["data_quality"], "unavailable")
        self.assertEqual(body["source_name"], "unavailable")
        self.assertEqual(body["markets"], [])
        self.assertEqual(body["best_market"], "")

    def test_state_market_endpoint_marks_failed_live_lookup_unavailable(self):
        with patch.object(market_etl, "_get_api_keys", return_value=[]):
            res = self.client.get("/api/market-prices/state?state=Telangana")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["fallback"])
        self.assertEqual(body["data_quality"], "unavailable")
        self.assertEqual(body["records"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
