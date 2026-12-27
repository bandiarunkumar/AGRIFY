"""
Automated tests for AGRIFY authentication flow and CSRF protection.

Covers:
  * Register creates a user (201), sets HttpOnly cookie, hides password_hash
  * Duplicate email registration is rejected (409)
  * Login rejects wrong password (401) and accepts valid credentials (200)
  * /api/auth/me requires a valid cookie (401 without, 200 with)
  * /api/auth/logout rejects missing or mismatched CSRF tokens (403)
  * /api/auth/logout succeeds with matching double-submit CSRF token (200)
  * Revoked JWT cannot access /api/auth/me after logout (401)

Uses an isolated Flask test app with an in-memory SQLite database so it runs
reliably without PostgreSQL and never interferes with other test modules.
"""

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("FLASK_ENV", "testing")
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-for-production")
os.environ.setdefault("JWT_SECRET_KEY", "test-only-jwt-secret-not-for-production")

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from flask import Flask
from models.database import db
from auth_routes import auth_bp, COOKIE_NAME, _reset_login_rate_limits
from csrf_utils import _CSRF_COOKIE_NAME


class TestAuthFlow(unittest.TestCase):
    def setUp(self):
        _reset_login_rate_limits()
        self.app = Flask(__name__)
        self.app.config["TESTING"] = True
        self.app.config["SECRET_KEY"] = "test-only-secret-key-not-for-production"
        self.app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///:memory:"
        self.app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
        db.init_app(self.app)
        self.app.register_blueprint(auth_bp)
        with self.app.app_context():
            db.create_all()
        self.client = self.app.test_client()

    def tearDown(self):
        _reset_login_rate_limits()
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def test_register_login_me_logout_with_csrf(self):
        # 1. Register new user (with explicit phone=None like the frontend sends)
        reg = self.client.post(
            "/api/auth/register",
            json={
                "full_name": "Test Farmer",
                "email": "farmer@example.com",
                "phone": None,
                "password": "password123",
            },
        )
        self.assertEqual(reg.status_code, 201)
        reg_json = reg.get_json()
        self.assertEqual(reg_json["user"]["email"], "farmer@example.com")
        self.assertIsNone(reg_json["user"]["phone"])
        self.assertNotIn("password_hash", reg_json["user"])

        # Registering a second user with phone=None must also succeed (not collide on "None")
        reg2 = self.client.post(
            "/api/auth/register",
            json={
                "full_name": "Second Farmer",
                "email": "farmer2@example.com",
                "phone": None,
                "password": "password123",
            },
        )
        self.assertEqual(reg2.status_code, 201)
        self.assertIsNone(reg2.get_json()["user"]["phone"])

        # Log back in as farmer@example.com so it is the active session for step 3+
        active_resp = self.client.post(
            "/api/auth/login",
            json={"email": "farmer@example.com", "phone": None, "password": "password123"},
        )
        set_cookie_headers = active_resp.headers.getlist("Set-Cookie")
        self.assertTrue(
            any(COOKIE_NAME in c and "HttpOnly" in c for c in set_cookie_headers),
            f"Expected HttpOnly auth cookie, got: {set_cookie_headers}",
        )

        # 2. Duplicate registration rejected
        dup = self.client.post(
            "/api/auth/register",
            json={
                "full_name": "Test Farmer",
                "email": "farmer@example.com",
                "password": "password123",
            },
        )
        self.assertEqual(dup.status_code, 409)

        # 3. /api/auth/me succeeds with registered cookie
        me_ok = self.client.get("/api/auth/me")
        self.assertEqual(me_ok.status_code, 200)
        self.assertEqual(me_ok.get_json()["user"]["full_name"], "Test Farmer")

        # 4. Logout rejected without CSRF token
        logout_no_csrf = self.client.post("/api/auth/logout")
        self.assertEqual(logout_no_csrf.status_code, 403)

        # 5. Logout rejected with mismatched CSRF token
        self.client.set_cookie(_CSRF_COOKIE_NAME, "cookie-token-a")
        logout_bad_csrf = self.client.post(
            "/api/auth/logout",
            headers={"X-XSRF-TOKEN": "wrong-token-b"},
        )
        self.assertEqual(logout_bad_csrf.status_code, 403)

        # Save the active auth cookie value so we can verify blacklist revocation
        auth_cookie_val = None
        for header in active_resp.headers.getlist("Set-Cookie"):
            if header.startswith(f"{COOKIE_NAME}="):
                auth_cookie_val = header.split(";", 1)[0].split("=", 1)[1]
                break
        self.assertIsNotNone(auth_cookie_val)

        # 6. Logout succeeds with matching CSRF double-submit token
        logout_ok = self.client.post(
            "/api/auth/logout",
            headers={"X-XSRF-TOKEN": "cookie-token-a"},
        )
        self.assertEqual(logout_ok.status_code, 200)

        # 7. /api/auth/me fails after logout (no cookie)
        me_after = self.client.get("/api/auth/me")
        self.assertEqual(me_after.status_code, 401)

        # 8. Replaying revoked token is rejected via TokenBlacklist
        self.client.set_cookie(COOKIE_NAME, auth_cookie_val)
        me_revoked = self.client.get("/api/auth/me")
        self.assertEqual(me_revoked.status_code, 401)

        # 9. Wrong password rejected on login
        bad_login = self.client.post(
            "/api/auth/login",
            json={"email": "farmer@example.com", "password": "wrongpassword"},
        )
        self.assertEqual(bad_login.status_code, 401)

        # 10. Valid login succeeds and grants /api/auth/me again
        good_login = self.client.post(
            "/api/auth/login",
            json={"email": "farmer@example.com", "password": "password123"},
        )
        self.assertEqual(good_login.status_code, 200)
        me_again = self.client.get("/api/auth/me")
        self.assertEqual(me_again.status_code, 200)
        self.assertEqual(me_again.get_json()["user"]["email"], "farmer@example.com")

    def test_me_requires_auth(self):
        res = self.client.get("/api/auth/me")
        self.assertEqual(res.status_code, 401)

    def test_failed_login_per_account_email_cooldown_and_recovery(self):
        # Register two distinct accounts
        self.client.post(
            "/api/auth/register",
            json={"full_name": "Farmer One", "email": "one@example.com", "password": "password123"},
        )
        self.client.post(
            "/api/auth/register",
            json={"full_name": "Farmer Two", "email": "two@example.com", "password": "password123"},
        )

        clock = {"t": 1000.0}
        with patch.dict(os.environ, {"LOGIN_MAX_FAILED_ATTEMPTS": "3", "LOGIN_COOLDOWN_SECONDS": "60"}), \
             patch("auth_routes.time.monotonic", side_effect=lambda: clock["t"]):
            # 2 failed attempts with varying case/whitespace return 401
            for variant in ("ONE@example.com", " one@EXAMPLE.com "):
                res = self.client.post("/api/auth/login", json={"email": variant, "password": "wrong"})
                self.assertEqual(res.status_code, 401)

            # 3rd failed attempt triggers short cooldown (429 + Retry-After)
            res3 = self.client.post("/api/auth/login", json={"email": "one@example.com", "password": "wrong"})
            self.assertEqual(res3.status_code, 429)
            self.assertIn("Retry-After", res3.headers)

            # Even correct password for one@example.com is blocked during cooldown
            blocked = self.client.post("/api/auth/login", json={"email": "one@example.com", "password": "password123"})
            self.assertEqual(blocked.status_code, 429)

            # Other account (two@example.com) is unaffected
            other_ok = self.client.post("/api/auth/login", json={"email": "two@example.com", "password": "password123"})
            self.assertEqual(other_ok.status_code, 200)

            # After cooldown expires, one@example.com can log in again (not permanently locked)
            clock["t"] += 61.0
            recovered = self.client.post("/api/auth/login", json={"email": "one@example.com", "password": "password123"})
            self.assertEqual(recovered.status_code, 200)

    def test_failed_login_per_account_phone_normalization(self):
        self.client.post(
            "/api/auth/register",
            json={"full_name": "Phone Farmer", "phone": "+919876543210", "password": "password123"},
        )
        with patch.dict(os.environ, {"LOGIN_MAX_FAILED_ATTEMPTS": "2", "LOGIN_COOLDOWN_SECONDS": "60"}):
            res1 = self.client.post("/api/auth/login", json={"phone": "+91 98765 43210", "password": "wrong"})
            self.assertEqual(res1.status_code, 401)
            res2 = self.client.post("/api/auth/login", json={"phone": "+91-98765-43210", "password": "wrong"})
            self.assertEqual(res2.status_code, 429)


if __name__ == "__main__":
    unittest.main()
