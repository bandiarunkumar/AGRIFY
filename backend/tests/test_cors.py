"""CORS configuration tests aligned with current backend/api.py."""
import os
import sys
import unittest
from unittest.mock import patch

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import api


class TestCORSConfiguration(unittest.TestCase):
    def setUp(self):
        self.client = api.app.test_client()

    def test_allowed_origin_receives_cors_header(self):
        origin = api._cors_origin_list[0] if api._cors_origin_list else "http://localhost:5173"
        res = self.client.get("/api/health", headers={"Origin": origin})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), origin)

    def test_rejected_origin_does_not_receive_allow_header(self):
        res = self.client.get("/api/health", headers={"Origin": "https://untrusted-malicious-site.example"})
        self.assertIsNone(res.headers.get("Access-Control-Allow-Origin"))

    def test_preflight_options_request_allowed(self):
        origin = api._cors_origin_list[0] if api._cors_origin_list else "http://localhost:5173"
        res = self.client.options(
            "/api/farm/analyze",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, X-XSRF-TOKEN",
            },
        )
        self.assertIn(res.status_code, (200, 204))
        self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), origin)

    def test_preflight_options_request_rejected(self):
        res = self.client.options(
            "/api/farm/analyze",
            headers={
                "Origin": "https://untrusted-malicious-site.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        self.assertIsNone(res.headers.get("Access-Control-Allow-Origin"))

    def test_cors_loader_strips_wildcards_and_deduplicates(self):
        with patch.dict(
            os.environ,
            {
                "CORS_ORIGINS": "*, https://app.example.com/, http://localhost:5173",
                "ALLOWED_ORIGINS": "https://app.example.com, *",
                "FRONTEND_URL": "https://staging.example.com/",
            },
            clear=False,
        ):
            origins = api._load_cors_origins()
        self.assertNotIn("*", origins)
        self.assertEqual(
            origins,
            ["https://app.example.com", "http://localhost:5173", "https://staging.example.com"],
        )


if __name__ == "__main__":
    unittest.main()
