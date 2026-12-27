"""
Agri-Connect — Production Flask API
Coordinate-first, source-aware, no fake data in main flow.
"""

import os
import json
import hashlib
import secrets
import time
from datetime import datetime, timezone

import requests
from flask import Flask, request, jsonify, make_response
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
import config_loader  # Centralized env loading
from csrf_utils import generate_csrf_token, csrf_protect, set_csrf_cookie, _CSRF_COOKIE_NAME

app = Flask(__name__)
_env_name = (os.getenv('FLASK_ENV') or os.getenv('ENV') or 'production').strip().lower()
_is_local_dev = _env_name in ('development', 'dev', 'test', 'testing')

_configured_secret = (os.getenv('SECRET_KEY') or os.getenv('JWT_SECRET_KEY') or os.getenv('JWT_SECRET') or '').strip()
if not _configured_secret:
    if not _is_local_dev:
        raise RuntimeError('SECRET_KEY or JWT_SECRET_KEY must be set outside local development.')
    _configured_secret = secrets.token_hex(32)
    app.logger.warning('SECRET_KEY not set; using ephemeral random key for local development only.')
app.config['SECRET_KEY'] = _configured_secret

# Trusted proxy configuration (Cloudflare Quick Tunnel, Render, Vercel rewrites, etc.)
# Set TRUSTED_PROXY_COUNT=0 when exposed directly, 1 for a single proxy (e.g. Render),
# or 2 when behind Vercel /api/* rewrite + Render proxy so rate limiting sees the real client IP.
_trusted_proxy_count = max(0, int(os.getenv('TRUSTED_PROXY_COUNT', '1')))
if _trusted_proxy_count > 0:
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=_trusted_proxy_count,
        x_proto=1,
        x_host=1,
        x_port=1,
        x_prefix=1,
    )

# CORS allowlist: union of CORS_ORIGINS, ALLOWED_ORIGINS, and FRONTEND_URL.
# Wildcards ('*') are stripped and never permitted with credentials.
def _load_cors_origins():
    raw_sources = [
        os.getenv('CORS_ORIGINS', ''),
        os.getenv('ALLOWED_ORIGINS', ''),
        os.getenv('FRONTEND_URL', ''),
    ]
    origins = []
    for raw in raw_sources:
        for item in raw.split(','):
            cleaned = item.strip().rstrip('/')
            if cleaned and cleaned != '*' and cleaned not in origins:
                origins.append(cleaned)
    if not origins:
        if _is_local_dev:
            return ['http://localhost:5173', 'http://127.0.0.1:5173', 'http://localhost:5001']
        app.logger.warning(
            'CORS: No CORS_ORIGINS, ALLOWED_ORIGINS, or FRONTEND_URL configured in non-dev mode; '
            'cross-origin requests will be blocked.'
        )
    return origins

_cors_origin_list = _load_cors_origins()
CORS(app, origins=_cors_origin_list, supports_credentials=True)

# Rate limiting (initialized before auth blueprint registration so auth routes can be limited)
try:
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
    limiter = Limiter(
        get_remote_address,
        app=app,
        storage_uri=os.getenv('LIMITER_STORAGE_URI', 'memory://'),
        default_limits=['200 per day', '50 per hour'],
    )
except Exception:
    limiter = None

# Secure cookie behavior: honor COOKIE_SECURE env var (true for HTTPS tunnel staging).
_app_cookie_secure = os.getenv('COOKIE_SECURE', 'false').lower() == 'true'
app.config.update(
    SESSION_COOKIE_SECURE=_app_cookie_secure,
    REMEMBER_COOKIE_SECURE=_app_cookie_secure,
    SESSION_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    REMEMBER_COOKIE_SAMESITE='Lax',
)

# CSRF protection via double-submit cookie pattern (see csrf_utils.py).
# CORS allowlist + SameSite=Lax HttpOnly cookies + JWT auth + CSRF tokens
# together protect state-changing routes from cross-site request forgery.

@app.after_request
def _set_csrf_cookie(response):
    """Set XSRF-TOKEN cookie on API responses if not already present."""
    if request.path.startswith('/api/') and _CSRF_COOKIE_NAME not in request.cookies:
        # Avoid duplicate Set-Cookie if the endpoint already set it
        existing = response.headers.getlist('Set-Cookie')
        if not any(_CSRF_COOKIE_NAME + '=' in c for c in existing):
            response = set_csrf_cookie(response, generate_csrf_token(), secure=_app_cookie_secure)
    return response


@app.route('/api/csrf-token', methods=['GET'])
def csrf_token():
    """Return CSRF token for clients to use with state-changing requests."""
    token = request.cookies.get(_CSRF_COOKIE_NAME)
    if not token:
        token = generate_csrf_token()
    resp = make_response(jsonify({'csrfToken': token}))
    resp = set_csrf_cookie(resp, token, secure=_app_cookie_secure)
    return resp


# Google Generative AI (deprecated) - migrated to google-genai via gemini_client
genai = None

# ---- Conditional DB import (works without DB too) ----
DATABASE_URL = os.getenv('DATABASE_URL', '').strip()
USE_DB = bool(DATABASE_URL)
if USE_DB:
    from models.database import db, FarmProfile, WeatherSnapshot, SoilSummary, CropRecommendation, AgricultureNews, FarmAlert
    from sqlalchemy.exc import IntegrityError
    # Prefer psycopg v3 driver when psycopg2 is unavailable (matches requirements.txt).
    if DATABASE_URL.startswith('postgresql://'):
        try:
            import psycopg2  # noqa: F401
        except ImportError:
            try:
                import psycopg  # noqa: F401
                DATABASE_URL = DATABASE_URL.replace('postgresql://', 'postgresql+psycopg://', 1)
            except ImportError:
                pass
    app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    db.init_app(app)

    from auth_routes import auth_bp
    app.register_blueprint(auth_bp)
    if limiter is not None:
        _login_limit = os.getenv('RATELIMIT_LOGIN', '10 per minute')
        _register_limit = os.getenv('RATELIMIT_REGISTER', '5 per minute')
        if 'auth.login' in app.view_functions:
            app.view_functions['auth.login'] = limiter.limit(_login_limit)(app.view_functions['auth.login'])
        if 'auth.register' in app.view_functions:
            app.view_functions['auth.register'] = limiter.limit(_register_limit)(app.view_functions['auth.register'])
else:
    @app.route('/api/auth/<path:_subpath>', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
    def _auth_db_unavailable(_subpath):
        return jsonify({'error': 'Authentication service unavailable (database not configured)'}), 503

# ---- ETL Modules ----
from etl.weather_etl import get_weather_by_coords, get_forecast_by_coords, get_weather_by_city, get_forecast_by_city
from etl.geocoding_etl import reverse_geocode
from etl.soil_etl import get_soil_by_coords
from etl.news_etl import fetch_all_news, get_recent_alerts_from_news
from etl.market_etl import fetch_market_prices, fetch_markets_for_state
from etl.market_engine import MarketPriceEngine
from crop_calendar import is_season_compatible, get_location_info, CROP_SEASON_CALENDAR
from crop_suitability import SuitabilityEngine
from alerts.alert_engine import generate_farm_alerts

# ---- Legacy ML models ----
from predictions import predict_crop, predict_fertilizer, REGION_SOIL_PROFILES
from config import (
    MARKET_LOCATIONS, VEGETABLE_PRICES, CROP_PRICES,
    PESTICIDE_EFFECTS, FERTILIZER_EFFECTS, SOIL_REMEDIATION
)

import random

# ============================================================
# CROP KNOWLEDGE BASE (hybrid feasibility + AI ranking)
# ============================================================
CROP_PROFILES = {
    # === CEREALS ===
    "rice":       {"season": ["Kharif"], "min_rain": 100, "max_rain": 500, "min_temp": 20, "max_temp": 38,
                   "min_ph": 5.0, "max_ph": 8.0, "min_n": 40, "water_need": "high",
                   "sow_months": "June–July", "harvest_months": "November–December", "duration_days": 120,
                   "regions": ["South", "East", "North"]},
    "wheat":      {"season": ["Rabi"], "min_rain": 50, "max_rain": 300, "min_temp": 10, "max_temp": 25,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 30, "water_need": "medium",
                   "sow_months": "November–December", "harvest_months": "March–April", "duration_days": 130,
                   "regions": ["North", "West"]},
    "maize":      {"season": ["Kharif", "Rabi"], "min_rain": 60, "max_rain": 350, "min_temp": 18, "max_temp": 35,
                   "min_ph": 5.5, "max_ph": 7.5, "min_n": 30, "water_need": "medium",
                   "sow_months": "June–July (K) / October–November (R)", "harvest_months": "September–October (K) / February–March (R)", "duration_days": 100,
                   "regions": ["South", "North", "East", "West"]},

    # === CASH CROPS ===
    "cotton":     {"season": ["Kharif"], "min_rain": 60, "max_rain": 250, "min_temp": 20, "max_temp": 40,
                   "min_ph": 5.8, "max_ph": 8.0, "min_n": 30, "water_need": "medium",
                   "sow_months": "April–May", "harvest_months": "November–January", "duration_days": 180,
                   "regions": ["South", "West", "North"]},
    "sugarcane":  {"season": ["Kharif", "Rabi"], "min_rain": 100, "max_rain": 400, "min_temp": 20, "max_temp": 40,
                   "min_ph": 6.0, "max_ph": 8.0, "min_n": 60, "water_need": "very high",
                   "sow_months": "February–March (spring) / October (autumn)", "harvest_months": "January–March", "duration_days": 360,
                   "regions": ["South", "West", "North"]},

    # === OILSEEDS ===
    "soybean":    {"season": ["Kharif"], "min_rain": 60, "max_rain": 300, "min_temp": 20, "max_temp": 35,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 10, "water_need": "medium",
                   "sow_months": "June–July", "harvest_months": "October–November", "duration_days": 100,
                   "regions": ["West", "South"]},
    "groundnut":  {"season": ["Kharif", "Rabi"], "min_rain": 50, "max_rain": 250, "min_temp": 22, "max_temp": 38,
                   "min_ph": 5.5, "max_ph": 7.5, "min_n": 10, "water_need": "low-medium",
                   "sow_months": "June–July (K) / November–December (R)", "harvest_months": "October–November (K) / March–April (R)", "duration_days": 110,
                   "regions": ["South", "West"]},

    # === PULSES ===
    "blackgram":  {"season": ["Kharif", "Rabi"], "min_rain": 40, "max_rain": 200, "min_temp": 20, "max_temp": 38,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 10, "water_need": "low",
                   "sow_months": "June–July (K) / October–November (R)", "harvest_months": "September–October (K) / January–February (R)", "duration_days": 80,
                   "regions": ["South", "West", "North"]},
    "chickpea":   {"season": ["Rabi"], "min_rain": 30, "max_rain": 150, "min_temp": 10, "max_temp": 28,
                   "min_ph": 5.5, "max_ph": 8.5, "min_n": 10, "water_need": "low",
                   "sow_months": "October–November", "harvest_months": "February–March", "duration_days": 100,
                   "regions": ["West", "North", "South"]},
    "pigeonpeas": {"season": ["Kharif"], "min_rain": 40, "max_rain": 200, "min_temp": 18, "max_temp": 38,
                   "min_ph": 5.0, "max_ph": 8.5, "min_n": 10, "water_need": "low",
                   "sow_months": "June–July", "harvest_months": "December–January", "duration_days": 170,
                   "regions": ["South", "West", "East"]},
    "lentil":     {"season": ["Rabi"], "min_rain": 25, "max_rain": 120, "min_temp": 8, "max_temp": 25,
                   "min_ph": 6.0, "max_ph": 8.0, "min_n": 10, "water_need": "very low",
                   "sow_months": "October–November", "harvest_months": "February–March", "duration_days": 110,
                   "regions": ["North", "East"]},
    "mungbean":   {"season": ["Kharif", "Zaid"], "min_rain": 40, "max_rain": 200, "min_temp": 22, "max_temp": 38,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 10, "water_need": "low",
                   "sow_months": "June–July (K) / March–April (Zaid)", "harvest_months": "September (K) / May–June (Zaid)", "duration_days": 65,
                   "regions": ["South", "North", "West"]},
    "mothbeans":  {"season": ["Kharif"], "min_rain": 25, "max_rain": 150, "min_temp": 25, "max_temp": 42,
                   "min_ph": 6.0, "max_ph": 8.5, "min_n": 10, "water_need": "very low",
                   "sow_months": "July–August", "harvest_months": "October–November", "duration_days": 80,
                   "regions": ["West"]},

    # === VEGETABLES ===
    "tomato":     {"season": ["Rabi", "Zaid", "Kharif"], "min_rain": 40, "max_rain": 150, "min_temp": 15, "max_temp": 35,
                   "min_ph": 5.5, "max_ph": 7.0, "min_n": 40, "water_need": "medium",
                   "sow_months": "September–October (R) / January–February (Zaid)", "harvest_months": "December–February (R) / April–May (Zaid)", "duration_days": 75,
                   "regions": ["South", "West", "North"]},
    "potato":     {"season": ["Rabi"], "min_rain": 50, "max_rain": 200, "min_temp": 10, "max_temp": 25,
                   "min_ph": 5.0, "max_ph": 6.5, "min_n": 40, "water_need": "medium",
                   "sow_months": "October–November", "harvest_months": "January–February", "duration_days": 90,
                   "regions": ["North", "West", "East"]},
    "onion":      {"season": ["Rabi", "Kharif"], "min_rain": 30, "max_rain": 150, "min_temp": 13, "max_temp": 30,
                   "min_ph": 6.0, "max_ph": 7.0, "min_n": 30, "water_need": "medium",
                   "sow_months": "October–November (R) / June–July (K)", "harvest_months": "February–March (R) / September–October (K)", "duration_days": 120,
                   "regions": ["South", "West", "North"]},

    # === FRUITS ===
    "banana":     {"season": ["Kharif", "Rabi"], "min_rain": 100, "max_rain": 500, "min_temp": 20, "max_temp": 38,
                   "min_ph": 5.5, "max_ph": 7.0, "min_n": 60, "water_need": "high",
                   "sow_months": "June–August (K) / October–November (R)", "harvest_months": "12–14 months after planting (Year-round)", "duration_days": 420,
                   "regions": ["South", "East", "West"]},
    "mango":      {"season": ["Zaid"], "min_rain": 50, "max_rain": 300, "min_temp": 25, "max_temp": 40,
                   "min_ph": 5.5, "max_ph": 7.5, "min_n": 30, "water_need": "low-medium",
                   "sow_months": "July–August (planting saplings)", "harvest_months": "April–July (fruiting from 5th year)", "duration_days": 90,
                   "regions": ["South", "West", "North"]},

    # === FIBRE CROPS ===
    "jute":       {"season": ["Kharif"], "min_rain": 150, "max_rain": 600, "min_temp": 25, "max_temp": 38,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 40, "water_need": "very high",
                   "sow_months": "March–May", "harvest_months": "July–September", "duration_days": 120,
                   "regions": ["East"]},
    "coconut":    {"season": ["Kharif"], "min_rain": 150, "max_rain": 600, "min_temp": 22, "max_temp": 38,
                   "min_ph": 5.0, "max_ph": 8.0, "min_n": 30, "water_need": "high",
                   "sow_months": "June–September (planting seedlings)", "harvest_months": "Year-round (from 5th year)", "duration_days": 1825,
                   "regions": ["South"]},

    # === SPICES & CONDIMENTS (Guntur-famous crops) ===
    "chilli":     {"season": ["Kharif", "Rabi"], "min_rain": 50, "max_rain": 250, "min_temp": 20, "max_temp": 38,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 40, "water_need": "medium",
                   "sow_months": "June–July (K) / September–October (R)", "harvest_months": "November–February (K) / February–April (R)", "duration_days": 150,
                   "regions": ["South", "West", "North"]},
    "mirchi":     {"season": ["Kharif", "Rabi"], "min_rain": 50, "max_rain": 250, "min_temp": 20, "max_temp": 38,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 40, "water_need": "medium",
                   "sow_months": "June–July (K) / September–October (R)", "harvest_months": "November–February (K) / February–April (R)", "duration_days": 150,
                   "regions": ["South", "West", "North"]},
    "turmeric":   {"season": ["Kharif"], "min_rain": 100, "max_rain": 400, "min_temp": 20, "max_temp": 35,
                   "min_ph": 5.5, "max_ph": 7.5, "min_n": 30, "water_need": "medium-high",
                   "sow_months": "May–June", "harvest_months": "January–March (8–9 months)", "duration_days": 260,
                   "regions": ["South", "East"]},
    "coriander":  {"season": ["Rabi"], "min_rain": 20, "max_rain": 100, "min_temp": 15, "max_temp": 30,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 20, "water_need": "low",
                   "sow_months": "October–November", "harvest_months": "January–February", "duration_days": 80,
                   "regions": ["South", "West", "North"]},
    "curry_leaf":  {"season": ["Kharif"], "min_rain": 50, "max_rain": 300, "min_temp": 20, "max_temp": 40,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 20, "water_need": "low-medium",
                   "sow_months": "June–July (planting)", "harvest_months": "Year-round (from 2nd year)", "duration_days": 365,
                   "regions": ["South"]},

    # === MORE VEGETABLES ===
    "brinjal":    {"season": ["Kharif", "Rabi"], "min_rain": 40, "max_rain": 200, "min_temp": 18, "max_temp": 35,
                   "min_ph": 5.5, "max_ph": 7.0, "min_n": 40, "water_need": "medium",
                   "sow_months": "June–July (K) / October–November (R)", "harvest_months": "September–December (K) / February–April (R)", "duration_days": 100,
                   "regions": ["South", "West", "East", "North"]},
    "cabbage":    {"season": ["Rabi"], "min_rain": 40, "max_rain": 150, "min_temp": 10, "max_temp": 25,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 50, "water_need": "medium",
                   "sow_months": "September–October", "harvest_months": "December–February", "duration_days": 90,
                   "regions": ["North", "South", "East"]},
    "cauliflower": {"season": ["Rabi"], "min_rain": 40, "max_rain": 150, "min_temp": 10, "max_temp": 25,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 50, "water_need": "medium",
                   "sow_months": "September–October", "harvest_months": "December–February", "duration_days": 90,
                   "regions": ["North", "South", "East"]},
    "capsicum":   {"season": ["Kharif", "Rabi"], "min_rain": 40, "max_rain": 180, "min_temp": 18, "max_temp": 32,
                   "min_ph": 5.5, "max_ph": 7.0, "min_n": 40, "water_need": "medium",
                   "sow_months": "June–July (K) / September–October (R)", "harvest_months": "September–December (K) / January–March (R)", "duration_days": 95,
                   "regions": ["South", "West", "North"]},
    "ladies_finger": {"season": ["Kharif", "Zaid"], "min_rain": 40, "max_rain": 250, "min_temp": 22, "max_temp": 40,
                   "min_ph": 6.0, "max_ph": 7.5, "min_n": 30, "water_need": "medium",
                   "sow_months": "June–July (K) / February–March (Zaid)", "harvest_months": "August–October (K) / April–June (Zaid)", "duration_days": 60,
                   "regions": ["South", "West", "East", "North"]},
    "bitter_gourd": {"season": ["Kharif", "Zaid"], "min_rain": 40, "max_rain": 200, "min_temp": 22, "max_temp": 38,
                   "min_ph": 5.5, "max_ph": 7.5, "min_n": 30, "water_need": "medium",
                   "sow_months": "June–July (K) / February–March (Zaid)", "harvest_months": "August–October (K) / April–May (Zaid)", "duration_days": 70,
                   "regions": ["South", "West", "East", "North"]},
    "drumstick":  {"season": ["Kharif"], "min_rain": 30, "max_rain": 250, "min_temp": 22, "max_temp": 40,
                   "min_ph": 6.0, "max_ph": 8.0, "min_n": 20, "water_need": "low",
                   "sow_months": "June–July (planting)", "harvest_months": "Year-round (from 8th month)", "duration_days": 240,
                   "regions": ["South", "West"]},
}

FERTILIZER_STAGE_GUIDE = {
    "rice":    [{"stage": "Basal (before transplanting)", "n_pct": 30, "p_pct": 100, "k_pct": 50},
                {"stage": "Tillering (21-25 days)", "n_pct": 40, "p_pct": 0, "k_pct": 30},
                {"stage": "Panicle initiation (50-55 days)", "n_pct": 30, "p_pct": 0, "k_pct": 20}],
    "wheat":   [{"stage": "Basal (sowing time)", "n_pct": 50, "p_pct": 100, "k_pct": 100},
                {"stage": "First irrigation (21 days)", "n_pct": 25, "p_pct": 0, "k_pct": 0},
                {"stage": "Second irrigation (42 days)", "n_pct": 25, "p_pct": 0, "k_pct": 0}],
    "maize":   [{"stage": "Basal", "n_pct": 30, "p_pct": 100, "k_pct": 100},
                {"stage": "Knee-high (V6)", "n_pct": 40, "p_pct": 0, "k_pct": 0},
                {"stage": "Tasseling", "n_pct": 30, "p_pct": 0, "k_pct": 0}],
    "cotton":  [{"stage": "Basal", "n_pct": 25, "p_pct": 100, "k_pct": 50},
                {"stage": "First square (30-40 days)", "n_pct": 25, "p_pct": 0, "k_pct": 25},
                {"stage": "Peak bloom (60-75 days)", "n_pct": 50, "p_pct": 0, "k_pct": 25}],
    "chilli":  [{"stage": "Basal (transplanting)", "n_pct": 25, "p_pct": 100, "k_pct": 50},
                {"stage": "Vegetative (30-45 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25},
                {"stage": "Flowering (60-75 days)", "n_pct": 40, "p_pct": 0, "k_pct": 25}],
    "mirchi":  [{"stage": "Basal (transplanting)", "n_pct": 25, "p_pct": 100, "k_pct": 50},
                {"stage": "Vegetative (30-45 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25},
                {"stage": "Flowering (60-75 days)", "n_pct": 40, "p_pct": 0, "k_pct": 25}],
    "turmeric":[{"stage": "Basal (planting)", "n_pct": 30, "p_pct": 100, "k_pct": 50},
                {"stage": "Active growth (60 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25},
                {"stage": "Rhizome formation (120 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25}],
    "tomato":  [{"stage": "Basal (transplanting)", "n_pct": 25, "p_pct": 100, "k_pct": 50},
                {"stage": "Flowering (30-40 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25},
                {"stage": "Fruit setting (50-60 days)", "n_pct": 40, "p_pct": 0, "k_pct": 25}],
    "sugarcane":[{"stage": "Basal (planting)", "n_pct": 20, "p_pct": 100, "k_pct": 50},
                {"stage": "Grand growth (60-90 days)", "n_pct": 40, "p_pct": 0, "k_pct": 25},
                {"stage": "Ripening (5-6 months)", "n_pct": 40, "p_pct": 0, "k_pct": 25}],
    "onion":   [{"stage": "Basal (transplanting)", "n_pct": 30, "p_pct": 100, "k_pct": 50},
                {"stage": "Bulb initiation (40-50 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25},
                {"stage": "Bulb development (70-80 days)", "n_pct": 35, "p_pct": 0, "k_pct": 25}],
    "banana":  [{"stage": "Basal (planting)", "n_pct": 20, "p_pct": 100, "k_pct": 30},
                {"stage": "Vegetative (3-4 months)", "n_pct": 40, "p_pct": 0, "k_pct": 35},
                {"stage": "Flowering (6-8 months)", "n_pct": 40, "p_pct": 0, "k_pct": 35}],
}

ORGANIC_ALTERNATIVES = {
    "Urea":    ["Vermicompost (5-8 tonnes/ha)", "Green manure (Dhaincha)", "Azotobacter biofertilizer"],
    "DAP":     ["Bone meal (250 kg/ha)", "Rock phosphate + PSB culture", "Compost (4-5 tonnes/ha)"],
    "MOP":     ["Wood ash (500 kg/ha)", "Banana peel compost", "Langbeinite mineral"],
    "NPK":     ["Vermicompost + Neem cake", "FYM 10 tonnes/ha", "Jeevamrit (liquid biofertilizer)"],
    "Compost": ["FYM (farmyard manure)", "Green manure crops", "Bio-compost"],
}

DISEASE_WARNINGS = {
    "Urea":    "Excess urea causes lodging, increases disease susceptibility. Split doses — never apply all at once.",
    "DAP":     "High phosphorus blocks zinc uptake. Monitor for zinc deficiency (interveinal chlorosis).",
    "MOP":     "Chloride-sensitive crops (onion, potato) should use SOP (sulfate of potash) instead.",
    "NPK":     "Check NPK grade matches crop need. Not all NPK formulations are the same.",
    "Compost": "Ensure compost is fully mature. Raw compost can burn roots and introduce pathogens.",
}


# ============================================================
# FEASIBILITY ENGINE
# ============================================================
def get_feasible_crops(temperature, humidity, ph, rainfall, N, P, K, region, season, irrigation='Rainfed', district=None, state=None):
    """
    Filter crops by real agronomic constraints (NOT AI — rule-based).
    Season-aware with calendar support.
    """
    feasible = []
    loc_info = get_location_info(0, 0, district, state)
    for crop, profile in CROP_PROFILES.items():
        # Season filter - use calendar first
        compat, conf = is_season_compatible(crop, season, irrigation)
        cal = CROP_SEASON_CALENDAR.get(crop.lower(), {})
        if cal and cal.get("perennial"):
            continue  # perennials handled separately
        if season and season != "All":
            if not compat:
                continue
        elif season and profile.get("season") and season not in profile["season"]:
            continue
        # Climate filter
        if temperature < profile["min_temp"] or temperature > profile["max_temp"]:
            continue
        if rainfall < profile["min_rain"]:
            continue
        # pH filter
        if ph < profile["min_ph"] or ph > profile["max_ph"]:
            continue
        # Nitrogen minimum check
        if N < profile.get("min_n", 0):
            continue
        # Region filter
        allowed_regions = profile.get("regions", ["South", "North", "East", "West"])
        if region and region not in allowed_regions:
            continue
            
        region_match = True

        feasible.append({
            "crop": crop,
            "profile": profile,
            "region_match": region_match,
            "season_confidence": conf,
        })
    return feasible


# ============================================================
# HEALTH CHECK
# ============================================================
@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({
        "status": "healthy",
        "app": "Agri-Connect API",
        "version": "3.0-production",
        "database": "connected" if USE_DB else "disabled (no DATABASE_URL)",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


# ============================================================
# TRANSLATION (server-side credential handling)
# ============================================================
@app.route("/api/translate", methods=["POST"])
@csrf_protect
def translate_text():
    """Translate text with server-side Google API key or Gemini fallback."""
    data = request.get_json(silent=True) or {}
    text = data.get("q", "")
    target = data.get("target", "")

    if not isinstance(text, str) or not text.strip():
        return jsonify({"error": "Text is required"}), 400
    if len(text) > 5000:
        return jsonify({"error": "Text must be 5000 characters or fewer"}), 400
    if not isinstance(target, str) or not target.isalpha() or not 2 <= len(target) <= 3:
        return jsonify({"error": "A valid target language is required"}), 400

    target = target.lower()
    # Map common target codes to Gemini-supported languages
    gemini_lang_map = {
        "te": "te",
        "en": "en",
        "hi": "hi",
        "ta": "ta",
    }
    gemini_target = gemini_lang_map.get(target, target)

    api_key = os.getenv("GOOGLE_TRANSLATE_API_KEY")
    if api_key:
        try:
            response = requests.post(
                "https://translation.googleapis.com/language/translate/v2",
                params={"key": api_key},
                json={"q": text, "target": target},
                timeout=10,
            )
            response.raise_for_status()
            translated = response.json()["data"]["translations"][0]["translatedText"]
            return jsonify({"translatedText": translated, "source": "google_translate"})
        except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
            app.logger.warning("Google Translate failed; trying Gemini fallback.")

    # Gemini fallback for translation
    from gemini_client import gemini_service
    if gemini_service.is_available():
        translate_prompt = (
            f"Translate the following text to {gemini_lang_map.get(target, 'the target language')}. "
            "Preserve agricultural terminology, numbers, and proper nouns. "
            "Return ONLY the translated text, no explanations or quotes.\n\n"
            f"Text to translate: {text}"
        )
        try:
            translated, source = gemini_service.generate_response(
                message=translate_prompt,
                lang=gemini_target if gemini_target in {"en", "te"} else "en",
                domain="translate",
            )
            if isinstance(translated, str) and translated.strip():
                return jsonify({"translatedText": translated.strip(), "source": source})
        except Exception:
            app.logger.warning("Gemini translation fallback failed.")

    return jsonify({"error": "Translation service is temporarily unavailable"}), 502


# ============================================================
# WEATHER BY COORDINATES (Primary — GPS-first)
# ============================================================
@app.route("/api/weather/coords", methods=["GET"])
def weather_by_coords():
    """Fetch current weather by GPS coordinates."""
    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "lat and lon required as numbers"}), 400

    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return jsonify({"error": "Invalid coordinates"}), 400

    result = get_weather_by_coords(lat, lon)
    if "error" in result:
        return jsonify(result), 400
    return jsonify(result)


@app.route("/api/forecast/coords", methods=["GET"])
def forecast_by_coords():
    """Fetch 5-day forecast by GPS coordinates."""
    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "lat and lon required as numbers"}), 400

    result = get_forecast_by_coords(lat, lon)
    if "error" in result:
        return jsonify(result), 400
    return jsonify(result)


# ============================================================
# WEATHER BY CITY (Legacy — converts internally to coords)
# ============================================================
@app.route("/api/weather", methods=["GET"])
def weather_by_city():
    city = request.args.get("city", "").strip()
    if not city:
        return jsonify({"error": "city parameter required"}), 400

    result = get_weather_by_city(city)
    if "error" in result:
        return jsonify(result), 400
    return jsonify(result)


@app.route("/api/forecast", methods=["GET"])
def forecast_by_city():
    city = request.args.get("city", "").strip()
    if not city:
        return jsonify({"error": "city parameter required"}), 400

    result = get_forecast_by_city(city)
    if "error" in result:
        return jsonify(result), 400
    return jsonify(result)


# ============================================================
# REVERSE GEOCODING
# ============================================================
@app.route("/api/geocode/reverse", methods=["GET"])
def geocode_reverse():
    """Convert GPS coordinates to location name."""
    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "lat and lon required"}), 400

    result = reverse_geocode(lat, lon)
    return jsonify(result)


# ============================================================
# SOIL DATA BY COORDINATES (SoilGrids / ISRIC)
# ============================================================
@app.route("/api/soil/coords", methods=["GET"])
def soil_by_coords():
    """Fetch real soil data by GPS coordinates from SoilGrids."""
    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "lat and lon required"}), 400

    result = get_soil_by_coords(lat, lon)
    return jsonify(result)


# ============================================================
# FULL FARM ANALYSIS (Coordinates-first)
# ============================================================
@app.route("/api/farm/analyze", methods=["POST"])
@csrf_protect
def farm_analyze():
    """
    Complete farm analysis using GPS coordinates.
    1. Geocode → location metadata
    2. Live weather by coords
    3. Real soil data from SoilGrids
    4. Feasibility filter + AI crop ranking
    5. Fertilizer recommendation
    6. Irrigation guidance
    7. Alert generation
    """
    data = request.get_json()
    if not data:
        return jsonify({"error": "JSON body required"}), 400

    lat = data.get("latitude")
    lon = data.get("longitude")

    if lat is None or lon is None:
        return jsonify({"error": "latitude and longitude required"}), 400

    try:
        lat = float(lat)
        lon = float(lon)
    except ValueError:
        return jsonify({"error": "latitude and longitude must be numbers"}), 400

    acres = float(data.get("area_acres", 1.0))
    season = data.get("season", "Kharif")
    # Auto-detect region from coordinates if not provided
    region = data.get("region")
    if not region:
        # Simple lat/lon based region detection for India
        if lat > 28:  # North India (UP, Punjab, Haryana, etc.)
            region = "North"
        elif lat < 15:  # Deep South (TN, Kerala, Karnataka)
            region = "South"
        elif lon < 80 and lat < 25:  # West India (Gujarat, Maharashtra, Rajasthan)
            region = "West"
        elif lon > 85:  # East India (WB, Odisha, Bihar, Jharkhand)
            region = "East"
        else:
            region = "South"  # Default for Telangana, AP, Karnataka
    previous_crop = data.get("previous_crop", "Unknown")
    previous_fertilizer = data.get("previous_fertilizer", "Urea")
    previous_pesticide = data.get("previous_pesticide", "Neem oil")
    irrigation = data.get("irrigation", "Drip")
    yield_last = float(data.get("yield_last", 3000))
    farmer_name = data.get("farmer_name", "")

    response = {
        "request": {
            "latitude": lat, "longitude": lon,
            "area_acres": acres, "season": season,
            "region": region,
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    # 1. GEOCODING
    geo = reverse_geocode(lat, lon)
    response["location"] = geo

    # 2. LIVE WEATHER
    weather = get_weather_by_coords(lat, lon)
    response["weather"] = weather

    # 3. SOIL DATA (real - SoilGrids)
    # Check if farmer provided manual soil values (override)
    has_manual_soil = all(k in data for k in ["N", "P", "K", "ph"])
    if has_manual_soil:
        soil = {
            "ok": True,
            "N": float(data["N"]),
            "P": float(data["P"]),
            "K": float(data["K"]),
            "ph": float(data.get("ph", 6.5)),
            "soil_type": data.get("soil_type", "Loamy"),
            "moisture_pct": float(data.get("soil_moisture", 40)),
            "organic_carbon": float(data.get("organic_carbon", 50)),
            "source_name": "user_entered",
            "data_quality": "user_entered",
            "data_quality_note": "Values entered by farmer.",
        }
    else:
        soil = get_soil_by_coords(lat, lon)

    response["soil"] = soil

    # 4. CROP RECOMMENDATION (hybrid feasibility + ML)
    temperature = weather.get("temperature", 28) if weather.get("ok") else 28
    humidity = weather.get("humidity", 65) if weather.get("ok") else 65
    annual_rain_input = data.get("annual_rainfall_mm")
    if not annual_rain_input or float(annual_rain_input) == 0:
        rainfall = float(soil.get("moisture_pct", 40) * 5)
    else:
        rainfall = float(annual_rain_input)

    N = soil.get("N", 50)
    P = soil.get("P", 40)
    K = soil.get("K", 30)
    ph = soil.get("ph", 6.8)
    soil_moisture = soil.get("moisture_pct", 40)
    organic_carbon = soil.get("organic_carbon", 50)

    # Get location info
    loc_info = get_location_info(lat, lon, geo.get("district"), geo.get("state"))
    
    # Step A: Feasibility filter (rule-based) - season-aware
    feasible = get_feasible_crops(temperature, humidity, ph, rainfall, N, P, K, region, season, irrigation, geo.get("district"), geo.get("state"))

    if not feasible and season != "All":
        # Don't loosen to None blindly - try with different approach
        feasible = []

    # Add perennial/long-term crops separately (not in seasonal ranking)
    long_term_crops = []
    for crop_name, cal in CROP_SEASON_CALENDAR.items():
        if cal.get("perennial"):
            profile = CROP_PROFILES.get(crop_name)
            if profile:
                # Check basic climate
                if temperature >= profile.get("min_temp", 0) and temperature <= profile.get("max_temp", 50) and rainfall >= profile.get("min_rain", 0):
                    allowed_regions = profile.get("regions", ["South", "North", "East", "West"])
                    if not region or region in allowed_regions:
                        long_term_crops.append({
                            "crop": crop_name,
                            "profile": profile,
                            "perennial": True,
                            "time_to_first_yield_years": cal.get("time_to_first_yield_years"),
                            "productive_lifespan_years": cal.get("productive_lifespan_years"),
                            "harvest_frequency": cal.get("harvest_frequency"),
                            "suitability_score": 75.0,
                            "reason": "Suitable for long-term cultivation in this agro-climatic zone",
                            "data_source": "AGRIFY crop calendar (verified)",
                            "confidence": 0.8
                        })

    # Step B & C: Score all crops using SuitabilityEngine (region + season + soil + preference aware)
    pref_header = request.headers.get("X-User-Preferences")
    current_month = datetime.now(timezone.utc).month

    engine = SuitabilityEngine(CROP_PROFILES)
    scored_result = engine.score_all(
        temperature=temperature, humidity=humidity, ph=ph, rainfall=rainfall,
        N=N, P=P, K=K,
        season=season, region=region,
        zone=loc_info.get("agro_climatic_zone"), state=geo.get("state"), district=geo.get("district"),
        soil_moisture=soil_moisture, organic_carbon=organic_carbon,
        irrigation=irrigation,
        pref_header=pref_header,
        current_month=current_month,
    )

    # Transform engine results into response format (preserving price/profit fields)
    from config import CROP_BASE_YIELD
    scored = []
    for r in scored_result["all_scored"]:
        crop = r["crop"]
        profile = r["profile"]
        price_per_kg = CROP_PRICES.get(crop, 25)
        base_yield = CROP_BASE_YIELD.get(crop, 2000)
        hectares = acres * 0.4047
        net_profit = round((base_yield * price_per_kg - 15000) * hectares)

        scored.append({
            "crop": crop,
            "suitability_score": r["suitability_score"],
            "season": ", ".join(profile["season"]),
            "sowing_months": profile["sow_months"],
            "harvest_months": profile["harvest_months"],
            "duration_days": profile["duration_days"],
            "water_need": profile["water_need"],
            "reason": "; ".join(r["why_this_crop"][:3]) if r["why_this_crop"] else f"Passes basic agronomic filters for {season} season",
            "why_this_crop": r["why_this_crop"],
            "why_not_crop": r["why_not_crop"],
            "price_per_kg": price_per_kg,
            "net_profit_estimated": net_profit,
            "region_match": profile.get("regions", []) and region in profile.get("regions", []),
            "ml_confidence": 0.0,
            "in_dataset": crop.lower() in ['papaya', 'kidneybeans', 'coffee', 'mango', 'jute', 'maize', 'cotton', 'grapes', 'watermelon', 'rice', 'muskmelon', 'pigeonpeas', 'chickpea', 'blackgram', 'mungbean', 'banana', 'apple', 'coconut', 'mothbeans', 'pomegranate', 'orange', 'lentil']
        })

    top_3 = scored[:3]
    all_feasible = scored

    response["crop_recommendation"] = {
        "top_3": top_3,
        "all_feasible": all_feasible,
        "total_feasible_count": len(all_feasible),
        "long_term_crop_opportunities": long_term_crops,
        "method": "hybrid_feasibility_season_soil_region_aware",
        "preference_context": scored_result["preference_context"],
        "inputs": {
            "temperature": temperature, "humidity": humidity,
            "ph": ph, "rainfall": rainfall, "N": N, "P": P, "K": K,
            "season": season, "region": region,
            "district": geo.get("district"),
            "state": geo.get("state"),
            "agro_climatic_zone": loc_info.get("agro_climatic_zone"),
        }
    }

    # 5. FERTILIZER RECOMMENDATION
    best_crop_name = top_3[0]["crop"] if top_3 else "rice"
    try:
        fert_result = predict_fertilizer(
            soil_type=soil.get("soil_type", "Loamy"),
            soil_ph=ph,
            soil_moisture=soil_moisture,
            organic_carbon=organic_carbon / 100 if organic_carbon > 5 else organic_carbon,
            electrical_conductivity=0.5,
            N=N, P=P, K=K,
            temperature=temperature, humidity=humidity, rainfall=rainfall,
            crop_type=previous_crop or best_crop_name,
            growth_stage="Vegetative",
            season=season, irrigation=irrigation,
            previous_crop=previous_crop,
            region=region,
            fertilizer_usage=previous_fertilizer,
            yield_last=yield_last,
        )
        if "error" in fert_result:
            raise Exception(fert_result["error"])
        best_fert = fert_result.get("best_fertilizer", {})
        fert_name = best_fert.get("fertilizer", "NPK")
    except Exception:
        # Rule-based fallback using soil data explicitly
        n_def = N < 35
        p_def = P < 25
        k_def = K < 25
        if n_def and not p_def and not k_def:
            fert_name = "Urea"
        elif p_def and not n_def and not k_def:
            fert_name = "SSP"
        elif k_def and not n_def and not p_def:
            fert_name = "MOP"
        elif n_def and p_def and not k_def:
            fert_name = "DAP"
        elif n_def and p_def and k_def:
            fert_name = "NPK"
        else:
            fert_name = "Compost"
            
        from config import FERTILIZER_INFO
        best_fert = {
            "fertilizer": fert_name, 
            "confidence": 75.0,
            "details": FERTILIZER_INFO.get(fert_name, {
                "npk": "N/A", "qty_per_ha": 50, "cost_per_kg": 20
            })
        }
        fert_name = best_fert.get("fertilizer", "NPK")

    # Stage-wise guide
    stage_guide = FERTILIZER_STAGE_GUIDE.get(best_crop_name, FERTILIZER_STAGE_GUIDE.get("rice", []))
    organic_alts = ORGANIC_ALTERNATIVES.get(fert_name, ["Compost 5 tonnes/ha", "Vermicompost 3 tonnes/ha"])
    warning = DISEASE_WARNINGS.get(fert_name, "")

    # Nutrient deficiency summary — with specific dosages (not generic)
    deficiency = []
    if N < 30:
        deficiency.append({
            "nutrient": "Nitrogen (N)", "level": "low",
            "remedy": f"Apply Urea 100 kg/ha (46-0-0) in 2 split doses at 25 & 50 days after planting for {best_crop_name}. Or DAP 50 kg/ha at basal."
        })
    elif N > 100:
        deficiency.append({
            "nutrient": "Nitrogen (N)", "level": "excess",
            "remedy": "Reduce N application by 30%. Excess N causes lodging in cereals and delays maturity. Skip next scheduled Urea dose."
        })
    if P < 20:
        deficiency.append({
            "nutrient": "Phosphorus (P)", "level": "low",
            "remedy": f"Apply DAP 50 kg/ha (18-46-0) or SSP 125 kg/ha (0-16-0) as basal dose before sowing {best_crop_name}. Add PSB biofertilizer for better uptake."
        })
    if K < 15:
        deficiency.append({
            "nutrient": "Potassium (K)", "level": "low",
            "remedy": f"Apply MOP 40 kg/ha (0-0-60) — 50% as basal + 50% at flowering stage of {best_crop_name}. Use SOP for chloride-sensitive crops."
        })
    if ph < 5.5:
        deficiency.append({
            "nutrient": "Soil pH", "level": "acidic",
            "remedy": f"Apply agricultural lime (CaCO₃) 2-4 tonnes/ha based on pH {ph:.1f}. Incorporate 2 weeks before planting. Retest pH after 3 months."
        })
    if ph > 8.0:
        deficiency.append({
            "nutrient": "Soil pH", "level": "alkaline",
            "remedy": f"Apply gypsum (CaSO₄) 2 tonnes/ha or eleite sulfur 400 kg/ha to reduce pH from {ph:.1f}. Add organic matter (FYM 10 tonnes/ha) to buffer."
        })

    response["fertilizer_recommendation"] = {
        "recommended_fertilizer": best_fert,
        "alternatives": fert_result.get("alternatives", []) if isinstance(fert_result, dict) else [],
        "nutrient_deficiency_summary": deficiency,
        "stage_wise_application": stage_guide,
        "organic_alternatives": organic_alts,
        "warning": warning,
        "crop_context": best_crop_name,
        "in_dataset": fert_name in ['Compost', 'SSP', 'Urea', 'MOP', 'DAP', 'NPK', 'Zinc Sulphate']
    }

    # 6. IRRIGATION GUIDANCE
    et0_approx = 0.6 * temperature  # rough ETo mm/day
    crop_kc = {"rice": 1.2, "wheat": 0.7, "maize": 0.85, "cotton": 0.9}.get(best_crop_name, 0.8)
    etc_mm_day = et0_approx * crop_kc
    rain_contribution = min(rainfall / 30, etc_mm_day) if rainfall > 0 else 0
    net_irrigation = max(0, etc_mm_day - rain_contribution - (soil_moisture - 30) * 0.5)

    response["irrigation_guidance"] = {
        "crop_water_need_mm_day": round(etc_mm_day, 1),
        "soil_moisture_pct": soil_moisture,
        "rain_forecast_contribution_mm": round(rain_contribution, 1),
        "net_irrigation_needed_mm_day": round(net_irrigation, 1),
        "recommendation": (
            "No irrigation needed — rain forecast covers crop water needs." if net_irrigation < 1 else
            f"Irrigate {net_irrigation:.1f}mm/day. Early morning (6-8 AM) for best absorption." if net_irrigation < 5 else
            f"URGENT: Irrigate {net_irrigation:.1f}mm/day. High water stress risk."
        ),
        "irrigation_method": irrigation,
        "method": "ET0_based_estimate",
    }

    # 7. ALERTS
    forecast_data = get_forecast_by_coords(lat, lon)
    alerts = generate_farm_alerts(
        lat=lat, lon=lon,
        current_weather=weather,
        forecast=forecast_data,
        soil=soil,
        active_crop=best_crop_name,
        season=season,
    )
    response["alerts"] = alerts

    # 8. AI CROP EXPLANATION (Gemini-powered reasoning)
    try:
        top_crops = [c["crop"] for c in top_3[:3]]
        farm_context = (
            f"Location: {geo.get('district', 'unknown')}, {geo.get('state', 'unknown')}; "
            f"Season: {season}; Region: {region}; "
            f"Temperature: {temperature}°C; Humidity: {humidity}%; "
            f"Soil pH: {ph:.1f}; N: {N}, P: {P}, K: {K}; "
            f"Rainfall: {rainfall}mm; Area: {acres} acres; Irrigation: {irrigation}."
        )
        explain_prompt = (
            f"Farm context: {farm_context}\n"
            f"Recommended crops: {', '.join(top_crops)}. "
            f"Explain why these crops are suitable, with one-line reasoning per crop. "
            "Include uncertainty language. Do not invent prices or market data."
        )
        from gemini_client import gemini_service
        explain_text, explain_source = gemini_service.generate_response(
            message=explain_prompt,
            lang=lang,
            domain="farm_analyze",
        )
        if isinstance(explain_text, str) and explain_text.strip():
            response["crop_recommendation"]["ai_explanation"] = {
                "explanation": explain_text.strip(),
                "source": explain_source,
            }
    except Exception:
        app.logger.warning("Gemini farm explanation failed; omitting AI explanation.")

    return jsonify(response)


# ============================================================
# CROP PREDICTION (ML-only — legacy endpoint)
# ============================================================
@app.route("/api/predict/crop", methods=["POST"])
@csrf_protect
def crop_prediction():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No data provided"}), 400

        required = ["N", "P", "K", "temperature", "humidity", "ph", "rainfall"]
        missing = [f for f in required if f not in data]
        if missing:
            return jsonify({"error": f"Missing fields: {missing}"}), 400

        result = predict_crop(
            N=float(data["N"]), P=float(data["P"]), K=float(data["K"]),
            temperature=float(data["temperature"]), humidity=float(data["humidity"]),
            ph=float(data["ph"]), rainfall=float(data["rainfall"])
        )

        if "error" in result:
            status_code = 503 if "not trained" in result["error"].lower() else 500
            return jsonify(result), status_code
        return jsonify(result)

    except ValueError as e:
        return jsonify({"error": f"Invalid number: {str(e)}"}), 400
    except Exception as e:
        return jsonify({"error": f"Server error: {str(e)}"}), 500


# ============================================================
# FERTILIZER PREDICTION (ML-only — legacy endpoint)
# ============================================================
@app.route("/api/predict/fertilizer", methods=["POST"])
@csrf_protect
def fertilizer_prediction():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No data provided"}), 400

        required = [
            "soil_type", "soil_ph", "soil_moisture", "organic_carbon",
            "electrical_conductivity", "N", "P", "K",
            "temperature", "humidity", "rainfall",
            "crop_type", "growth_stage", "season",
            "irrigation", "previous_crop", "region",
            "fertilizer_usage", "yield_last"
        ]
        missing = [f for f in required if f not in data]
        if missing:
            return jsonify({"error": f"Missing fields: {missing}"}), 400

        result = predict_fertilizer(
            soil_type=str(data["soil_type"]),
            soil_ph=float(data["soil_ph"]),
            soil_moisture=float(data["soil_moisture"]),
            organic_carbon=float(data["organic_carbon"]),
            electrical_conductivity=float(data["electrical_conductivity"]),
            N=float(data["N"]), P=float(data["P"]), K=float(data["K"]),
            temperature=float(data["temperature"]), humidity=float(data["humidity"]),
            rainfall=float(data["rainfall"]),
            crop_type=str(data["crop_type"]),
            growth_stage=str(data["growth_stage"]),
            season=str(data["season"]),
            irrigation=str(data["irrigation"]),
            previous_crop=str(data["previous_crop"]),
            region=str(data["region"]),
            fertilizer_usage=str(data["fertilizer_usage"]),
            yield_last=float(data["yield_last"])
        )

        if "error" in result:
            status_code = 503 if "not trained" in result["error"].lower() else 500
            return jsonify(result), status_code
        return jsonify(result)

    except ValueError as e:
        return jsonify({"error": f"Invalid number: {str(e)}"}), 400
    except Exception as e:
        return jsonify({"error": f"Server error: {str(e)}"}), 500


# ============================================================
# SOIL ANALYSIS (chemical effects)
# ============================================================
@app.route("/api/soil-analysis", methods=["POST"])
@csrf_protect
def soil_analysis():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No data provided"}), 400

        previous_pesticides = data.get("previous_pesticides", [])
        previous_fertilizers = data.get("previous_fertilizers", [])
        if isinstance(previous_pesticides, str):
            previous_pesticides = [p.strip() for p in previous_pesticides.split(",") if p.strip()]
        if isinstance(previous_fertilizers, str):
            previous_fertilizers = [f.strip() for f in previous_fertilizers.split(",") if f.strip()]

        pesticide_analysis = []
        max_severity = "low"
        for pest in previous_pesticides:
            info = PESTICIDE_EFFECTS.get(pest)
            if info:
                pesticide_analysis.append({
                    "name": pest, "type": info["type"],
                    "persistence": info["persistence"], "effects": info["effects"],
                    "severity": info["severity"],
                })
                if info["severity"] == "high": max_severity = "high"
                elif info["severity"] == "medium" and max_severity != "high": max_severity = "medium"
            else:
                pesticide_analysis.append({
                    "name": pest, "type": "Unknown", "persistence": "Unknown",
                    "effects": ["No data for this pesticide. Consult local agriculture officer."],
                    "severity": "unknown",
                })

        fertilizer_analysis = []
        for fert in previous_fertilizers:
            info = FERTILIZER_EFFECTS.get(fert)
            if info:
                fertilizer_analysis.append({
                    "name": fert, "effects": info["effects"], "severity": info["severity"],
                })
                if info["severity"] == "high": max_severity = "high"
                elif info["severity"] == "medium" and max_severity != "high": max_severity = "medium"
            else:
                fertilizer_analysis.append({
                    "name": fert, "effects": ["No specific data available."], "severity": "unknown",
                })

        score_map = {"low": 85, "medium": 60, "high": 35, "unknown": 50}
        soil_health_score = score_map.get(max_severity, 50)

        if max_severity == "high":
            solutions = SOIL_REMEDIATION["high_chemical_load"] + SOIL_REMEDIATION["general"]
        elif max_severity == "medium":
            solutions = SOIL_REMEDIATION["moderate_chemical_load"] + SOIL_REMEDIATION["general"]
        else:
            solutions = SOIL_REMEDIATION["general"]

        return jsonify({
            "soil_health_score": soil_health_score,
            "overall_severity": max_severity,
            "pesticide_analysis": pesticide_analysis,
            "fertilizer_analysis": fertilizer_analysis,
            "remediation_solutions": solutions,
            "recommendation": (
                "Immediate organic remediation required. Stop chemical use." if max_severity == "high"
                else "Maintain rich organic matter and avoid monocropping."
            )
        })

    except Exception as e:
        return jsonify({"error": f"Server error: {str(e)}"}), 500


# ============================================================
# SOIL DATA (legacy — returns regional heuristic, clearly labeled)
# ============================================================
@app.route("/api/soil-data", methods=["GET"])
def get_soil_data_legacy():
    """Legacy endpoint — returns region-heuristic soil profile (clearly marked estimated)."""
    location = request.args.get("location", "").strip().lower()
    if not location:
        return jsonify({"error": "location required"}), 400

    matched_profile = REGION_SOIL_PROFILES.get("default")
    for region in REGION_SOIL_PROFILES:
        if region != "default" and (region in location or location in region):
            matched_profile = REGION_SOIL_PROFILES[region]
            break

    profile = dict(matched_profile)
    # Apply small random fuzz for realism
    import random
    profile["N"] = max(0, profile["N"] + random.randint(-3, 3))
    profile["P"] = max(0, profile["P"] + random.randint(-3, 3))
    profile["K"] = max(0, profile["K"] + random.randint(-3, 3))
    profile["ph"] = round(profile["ph"] + random.uniform(-0.2, 0.2), 1)
    profile["moisture"] = max(0, profile["moisture"] + random.randint(-3, 3))

    return jsonify({
        "location": location.title(),
        "soil_profile": profile,
        "data_quality": "estimated",
        "data_quality_note": "Regional heuristic estimate. Use /api/soil/coords with lat/lon for SoilGrids real data.",
    })


# ============================================================
# MARKET PRICES (Real-time from Agmarknet via data.gov.in)
# ============================================================
@app.route("/api/market-prices", methods=["GET", "POST"])
@csrf_protect
def market_prices():
    """Fetch real-time mandi prices from Agmarknet (data.gov.in).

    Supports both GET (query params) and POST (JSON body).
    Query params: ?commodity=tomato&state=Telangana&district=Yadadri+Bhuvanagiri&category=All
    Body JSON: {"crop": "tomato", "state": "Telangana", "district": "...", "location": "...", "category": "All"}

    Returns structured JSON containing both wholesale mandi modal rates
    and estimated retail market ranges for all requested species.
    """
    try:
        # Support both GET query params and POST JSON body
        if request.method == "GET":
            crop = request.args.get("commodity", "").strip()
            state = request.args.get("state", "").strip() or None
            district = request.args.get("district", "").strip() or None
            category = request.args.get("category", "All").strip()
        else:
            data = request.get_json(silent=True) or {}
            crop = data.get("crop", "").strip().lower()
            state = data.get("state", "").strip() or data.get("location", "").strip() or None
            district = data.get("district", "").strip() or None
            category = data.get("category", "All").strip()

        if not crop:
            return jsonify({"error": "commodity/crop name required"}), 400

        # Fetch from Agmarknet real API
        result = fetch_market_prices(
            commodity=crop,
            state=state,
            district=district,
            limit=30,
        )

        if not result.get("ok"):
            return jsonify({"error": "Failed to fetch market prices", "details": result}), 500

        # Enrich records with retail estimation fields via MarketPriceEngine
        enriched_records = MarketPriceEngine.enrich_records(result.get("records", []))

        # Filter by category if requested
        if category and category != "All":
            enriched_records = [
                r for r in enriched_records
                if r.get("category", "").lower() == category.lower()
            ]

        # Re-structure for frontend compatibility with dual pricing
        markets = []
        for rec in enriched_records:
            markets.append({
                "name": rec["market"],
                "state": rec["state"],
                "district": rec["district"],
                "commodity": rec["commodity"],
                "variety": rec.get("variety", ""),
                "grade": rec.get("grade", ""),
                "arrival_date": rec.get("arrival_date", ""),
                # Wholesale (mandi) pricing
                "wholesale_modal_kg": rec.get("wholesale_modal_kg", 0),
                "price_per_kg": rec.get("wholesale_modal_kg", 0),
                "price_per_quintal": rec.get("modal_price_per_quintal", 0),
                "min_price_per_quintal": rec.get("min_price_per_quintal", 0),
                "max_price_per_quintal": rec.get("max_price_per_quintal", 0),
                "price_per_bag_50kg": round(rec.get("wholesale_modal_kg", 0) * 50, 2),
                # Estimated retail pricing
                "est_retail_min_kg": rec.get("est_retail_min_kg", 0),
                "est_retail_max_kg": rec.get("est_retail_max_kg", 0),
                "est_retail_display": rec.get("est_retail_display", "₹0 – ₹0 / kg"),
                # Metadata
                "last_updated": rec.get("arrival_date", "Today"),
                "category": rec.get("category", ""),
                "category_display": rec.get("category_display", ""),
                "data_source": rec.get("data_source", "Govt Agmarknet (APMC)"),
                "retail_note": rec.get("retail_note", ""),
            })

        # Sort by wholesale price descending (best price first)
        markets.sort(key=lambda x: x["price_per_kg"], reverse=True)

        # Compute category stats
        category_stats = MarketPriceEngine.get_category_stats(enriched_records)

        return jsonify({
            "crop": result.get("commodity", crop.replace('_', ' ').title()),
            "location": state or "All India",
            "category": category,
            "markets": markets,
            "total_markets_reporting": result.get("total_markets_reporting", len(markets)),
            "avg_price_per_kg": result.get("avg_price_per_kg", 0),
            "min_price_per_kg": result.get("min_price_per_kg", 0),
            "max_price_per_kg": result.get("max_price_per_kg", 0),
            "avg_price_per_quintal": result.get("avg_price_per_quintal", 0),
            "best_market": (result.get("best_market") or {}).get("name", ""),
            "data_quality": result.get("data_quality", "unavailable"),
            "data_quality_note": result.get("data_quality_note", ""),
            "source_name": result.get("source_name", "unavailable"),
            "is_fallback": bool(result.get("fallback", False)),
            "fetch_timestamp": result.get("fetch_timestamp", ""),
            # Retail estimation metadata
            "retail_multiplier_info": {
                "wholesale_to_retail_note": (
                    "Retail range = wholesale modal price × category markup "
                    "(Vegetables 1.5×–2.0×, Fruits 1.4×–1.8×, Pulses 1.2×–1.4×, "
                    "Cereals 1.1×–1.3×, Oilseeds 1.2×–1.5×, Spices 1.3×–1.7×, "
                    "Cash Crops 1.3×–1.6×)."
                ),
                "data_source": "Govt Agmarknet (APMC)",
                "category_stats": category_stats,
            },
        })

    except Exception as e:
        return jsonify({"error": f"Server error: {str(e)}"}), 500


@app.route("/api/market-prices/state", methods=["GET"])
def market_prices_by_state():
    """Fetch all today's commodity prices for a given state."""
    state = request.args.get("state", "").strip()
    if not state:
        return jsonify({"error": "state parameter required"}), 400

    limit = min(int(request.args.get("limit", 50)), 100)
    result = fetch_markets_for_state(state=state, limit=limit)

    if not result.get("ok"):
        return jsonify({"error": "Failed to fetch state market data", "details": result}), 500

    return jsonify(result)


# ============================================================
# NEWS
# ============================================================
@app.route("/api/news", methods=["GET"])
def get_news():
    """Fetch real agriculture news articles."""
    articles = fetch_all_news(page_size=5)
    if not articles:
        return jsonify({
            "articles": [],
            "note": "NewsAPI key not configured or rate limit reached. Add NEWSAPI_KEY to .env for live news.",
            "data_quality": "unavailable",
        })
    return jsonify({
        "articles": articles,
        "count": len(articles),
        "data_quality": "live",
    })


# ============================================================
# ALERTS
# ============================================================
@app.route("/api/alerts", methods=["GET"])
def get_alerts():
    """Get farm alerts by coordinates."""
    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "lat and lon required"}), 400

    weather = get_weather_by_coords(lat, lon)
    forecast = get_forecast_by_coords(lat, lon)
    soil = get_soil_by_coords(lat, lon)

    active_crop = request.args.get("crop", "rice")
    season = request.args.get("season", "Kharif")

    alerts = generate_farm_alerts(
        lat=lat, lon=lon,
        current_weather=weather,
        forecast=forecast,
        soil=soil,
        active_crop=active_crop,
        season=season,
    )

    return jsonify({
        "alerts": alerts,
        "count": len(alerts),
        "data_quality": "live",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


# ============================================================
# CHATBOT (AGRIFY Copilot — safety-aware, multilingual)
# ============================================================
@app.route("/api/chat", methods=["POST"])
@csrf_protect
def chatbot():
    """Answer general and agricultural questions with explicit uncertainty and safe fallbacks."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    message = data.get("message", "")
    lang = data.get("language", "en")
    if not isinstance(message, str) or not message.strip():
        return jsonify({"error": "Please enter a question.", "language": "en"}), 400
    message = message.strip()
    if len(message) > 4000:
        return jsonify({"error": "Question must be 4000 characters or fewer."}), 413
    if not isinstance(lang, str) or lang.lower() not in {"en", "te"}:
        lang = "en"
    lang = lang.lower()

    system_prompt = (
        "You are AGRIFY Copilot, a careful AI assistant for farmers and rural communities in India. "
        "Answer general agricultural questions helpfully and safely. "
        "Never claim to have live weather, soil, market, scheme, or farm data unless supplied in this conversation. "
        "Do not invent diagnoses, dosages, prices, or scheme eligibility. "
        "Ask for missing context (crop, growth stage, location, symptoms, soil-test results) before advising. "
        "Be practical, concise, and transparent about uncertainty."
    )

    try:
        chat_start = time.monotonic()
        from gemini_client import gemini_service
        reply_text, source = gemini_service.generate_response(
            message=message,
            lang=lang,
            domain="chat",
            system_prompt=system_prompt,
        )
        provider_duration = time.monotonic() - chat_start
        if isinstance(reply_text, str) and reply_text.strip() and source == "gemini_ai":
            app.logger.info(
                "/api/chat completed in %.2fs (source=gemini_ai, lang=%s).",
                provider_duration, lang,
            )
            return jsonify({
                "reply": reply_text.strip(), "language": lang,
                "source": "gemini_ai", "timestamp": datetime.now(timezone.utc).isoformat(),
                "disclaimer": "AI-generated guidance can be wrong. Verify high-impact farm decisions with a local agricultural expert."
            })
        app.logger.info(
            "/api/chat provider returned (%s) in %.2fs; using safe fallback (lang=%s).",
            source, provider_duration, lang,
        )
    except Exception:
        app.logger.warning("AGRIFY Copilot provider failed; using safe fallback.")

    fallback_start = time.monotonic()
    msg_lower = message.lower()
    if any(w in msg_lower for w in ["fertilizer", "pesticide", "urea", "dap", "ఎరువు", "పురుగుమందు", "మోతాదు"]):
        reply = (
            "For safe fertilizer or pesticide advice, please share the crop, growth stage, location, and soil-test or product-label details. "
            "I won't guess a chemical dose from incomplete information. Please confirm the recommendation and approved label with your local KVK/agriculture officer."
            if lang == "en" else
            "సురక్షితమైన ఎరువు లేదా పురుగుమందు సలహా కోసం పంట, పెరుగుదల దశ, ప్రాంతం, నేల పరీక్ష లేదా ఉత్పత్తి లేబుల్ వివరాలు పంపండి. "
            "అసంపూర్ణ సమాచారంతో రసాయన మోతాదును ఊహించి చెప్పను. స్థానిక కృషి విజ్ఞాన కేంద్రం (KVK) లేదా వ్యవసాయ అధికారితో నిర్ధారించండి."
        )
    elif any(w in msg_lower for w in ["disease", "blight", "pest", "fungus", "వ్యాధి", "తెగులు", "పురుగు"]):
        reply = (
            "A text description alone cannot confirm a crop disease. Share clear photos of the affected leaf (top and underside), crop and growth stage, location, and when symptoms began. Avoid applying chemicals until the diagnosis and product label are checked by a local agricultural expert."
            if lang == "en" else
            "వివరణ ఆధారంగా మాత్రమే పంట వ్యాధిని ఖచ్చితంగా నిర్ధారించలేం. ప్రభావిత ఆకుల పై/కింది భాగాల స్పష్టమైన ఫోటోలు, పంట, పెరుగుదల దశ, ప్రాంతం, లక్షణాలు మొదలైన వివరాలు పంపండి. స్థానిక వ్యవసాయ నిపుణుడితో నిర్ధారించే వరకు రసాయనాలు వాడకండి."
        )
    elif any(w in msg_lower for w in ["weather", "forecast", "rain", "వాతావరణం", "వర్షం"]):
        reply = (
            "I don't have verified live weather data in this chat. Please open AGRIFY Weather for a location-based forecast; share the forecast and your crop stage if you'd like help interpreting it."
            if lang == "en" else
            "ఈ చాట్‌లో ధృవీకరించిన ప్రత్యక్ష వాతావరణ సమాచారం లేదు. ప్రాంతం ఆధారిత సూచన కోసం AGRIFY Weather తెరవండి. సూచన వివరాలు, పంట దశ పంపితే వాటిని అర్థం చేసుకోవడంలో సహాయం చేస్తాను."
        )
    elif any(w in msg_lower for w in ["price", "mandi", "market", "ధర", "మార్కెట్"]):
        reply = (
            "I can't verify a current mandi price from this chat alone. Check AGRIFY Market Prices for the latest available source and date, and compare nearby mandis before deciding where to sell."
            if lang == "en" else
            "ఈ చాట్‌లో ప్రస్తుత మండీ ధరను ధృవీకరించలేను. తాజా ధర, దాని మూలం మరియు తేదీ కోసం AGRIFY Market Prices చూడండి; అమ్మకానికి ముందు సమీప మండీల ధరలను పోల్చండి."
        )
    else:
        reply = (
            "I'm AGRIFY Copilot. I can help interpret farm information, plan questions for an agricultural expert, explain crop and soil concepts, and guide you through AGRIFY tools. Tell me your crop, location, growth stage, and what you want to solve."
            if lang == "en" else
            "నేను AGRIFY Copilot. వ్యవసాయ సమాచారాన్ని అర్థం చేసుకోవడం, పంట/నేల విషయాలను వివరించడం, నిపుణుడిని అడగాల్సిన ప్రశ్నలను సిద్ధం చేయడం, AGRIFY సాధనాలను ఉపయోగించడంలో సహాయం చేస్తాను. మీ పంట, ప్రాంతం, పెరుగుదల దశ, సమస్య వివరించండి."
        )
    fallback_duration = time.monotonic() - fallback_start
    app.logger.info(
        "/api/chat safe fallback completed in %.2fs (lang=%s).",
        fallback_duration, lang,
    )
    return jsonify({
        "reply": reply, "language": lang, "source": "safe_fallback",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "disclaimer": "AI guidance is not a substitute for local agricultural advice."
    })


# DISEASE EXPLANATION (Gemini-enhanced, non-prescriptive)
# ============================================================
@app.route("/api/disease/explain", methods=["POST"])
@csrf_protect
def disease_explain():
    """Gemini-powered disease explanation with organic tips, prevention, and safety disclaimers."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    disease_name = data.get("disease_name", "")
    confidence_level = data.get("confidence_level", "normal")
    lang = data.get("language", "en")
    crop_context = data.get("crop_context", "")

    if not isinstance(disease_name, str) or not disease_name.strip():
        return jsonify({"error": "disease_name is required"}), 400
    if not isinstance(lang, str) or lang.lower() not in {"en", "te"}:
        lang = "en"
    lang = lang.lower()
    disease_name = disease_name.strip()

    # Build a disease-specific system prompt with anti-fabrication guards
    system_prompt = (
        f"You are AGRIFY Crop Doctor Copilot, an agricultural AI assistant for Indian farmers. "
        f"Respond in {'Telugu (తెలుగు) script' if lang == 'te' else 'English'}. "
        "CRITICAL RULES - Never violate these:\n"
        "1. NEVER provide exact chemical dosages, brand names, mixing ratios, or waiting periods.\n"
        "2. NEVER claim a definite cure or guarantee recovery. Always express uncertainty.\n"
        "3. NEVER invent treatment names, concentrations, or application schedules.\n"
        "4. Focus on organic/cultural management tips, preventive measures, and crop health background.\n"
        "5. Always direct the user to a local KVK/agriculture officer and the legally approved product label.\n"
        "6. Keep responses under 150 words. Use bullet points for key actions.\n"
        "7. Distinguish verified user-provided data from estimates.\n"
        f"Disease context: {disease_name}. Confidence level: {confidence_level}. "
        f"Crop context (if provided): {crop_context or 'not specified'}."
    )

    try:
        explain_start = time.monotonic()
        from gemini_client import gemini_service
        reply_text, source = gemini_service.generate_response(
            message=(
                f"Explain {disease_name} in simple terms for an Indian farmer. "
                f"Confidence: {confidence_level}. "
                "Provide: (1) what this disease typically looks like, "
                "(2) organic/cultural management tips (no chemical dosages), "
                "(3) preventive measures for next season, "
                "(4) when to consult a local expert. "
                f"Crop context: {crop_context or 'general potato crop'}. "
                "Be practical, concise, and transparent about uncertainty."
            ),
            lang=lang,
            domain="disease_explain",
            system_prompt=system_prompt,
        )
        provider_duration = time.monotonic() - explain_start
        if isinstance(reply_text, str) and reply_text.strip() and source == "gemini_ai":
            # Anti-fabrication: strip any improper chemical dosage claims
            cleaned = _sanitize_disease_response(reply_text.strip())
            app.logger.info(
                "/api/disease/explain completed in %.2fs (source=gemini_ai, lang=%s, disease=%s).",
                provider_duration, lang, disease_name,
            )
            return jsonify({
                "explanation": cleaned, "language": lang,
                "source": "gemini_ai", "timestamp": datetime.now(timezone.utc).isoformat(),
                "confidence_level": confidence_level,
                "disclaimer": "AI-generated guidance can be wrong. Consult a local agricultural expert or KVK before applying any treatment.",
            })
        app.logger.info(
            "/api/disease/explain provider returned (%s) in %.2fs; using safe fallback (lang=%s).",
            source, provider_duration, lang,
        )
    except Exception:
        app.logger.warning("AGRIFY Crop Doctor provider failed; using safe fallback.")

    # Safe offline fallback
    fallback_duration = time.monotonic() - explain_start if 'explain_start' in dir() else 0
    reply = (
        f"{disease_name} is a potato crop disease. "
        "Organic management tips: remove affected leaves, improve airflow, avoid overhead watering, "
        "rotate crops annually, and use certified disease-free seed tubers. "
        "Prevention: monitor weekly, ensure proper drainage, and consult your local KVK/agriculture officer "
        "for region-specific guidance before applying any treatment."
        if lang == "en" else
        f"{disease_name} అనేది అలు పంట వ్యాధి. "
        "Organic management tips: remove affected leaves, improve airflow, avoid overhead watering, rotate crops annually, and use certified disease-free seed tubers. Prevention: monitor weekly, ensure proper drainage, and consult your local KVK/agriculture officer for region-specific guidance before applying any treatment."
    )
    app.logger.info(
        "/api/disease/explain safe fallback completed (lang=%s).",
        lang,
    )
    return jsonify({
        "explanation": reply, "language": lang,
        "source": "safe_fallback", "timestamp": datetime.now(timezone.utc).isoformat(),
        "confidence_level": confidence_level,
        "disclaimer": "AI guidance is not a substitute for local agricultural advice.",
    })


# ROOT
# ============================================================
@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "app": "Agri-Connect API",
        "version": "3.0-production",
        "endpoints": {
            "GET  /api/health": "Health check",
            "GET  /api/weather/coords?lat=&lon=": "Live weather by GPS coords [PRIMARY]",
            "GET  /api/forecast/coords?lat=&lon=": "5-day forecast by GPS coords [PRIMARY]",
            "GET  /api/weather?city=": "Weather by city name [legacy]",
            "GET  /api/forecast?city=": "Forecast by city name [legacy]",
            "GET  /api/geocode/reverse?lat=&lon=": "Reverse geocode coordinates → location",
            "GET  /api/soil/coords?lat=&lon=": "Real soil data from SoilGrids",
            "POST /api/farm/analyze": "FULL farm analysis (GPS + all modules)",
            "POST /api/predict/crop": "ML crop prediction [legacy]",
            "POST /api/predict/fertilizer": "ML fertilizer prediction [legacy]",
            "POST /api/soil-analysis": "Soil chemical effects analysis",
            "POST /api/market-prices": "Market/mandi price lookup",
            "GET  /api/news": "Live agriculture news",
            "GET  /api/alerts?lat=&lon=": "Farm alert engine",
            "POST /api/chat": "Farmer chatbot (English + Telugu)",
        },
        "data_sources": {
            "weather": "OpenWeatherMap API (by coordinates)",
            "geocoding": "Nominatim OpenStreetMap + BigDataCloud fallback",
            "soil": "SoilGrids ISRIC v2.0 (free, no key)",
            "news": "NewsAPI (requires NEWSAPI_KEY)",
            "crop_ml": "Trained RandomForest on Crop_recommendation dataset",
            "fertilizer_ml": "Trained RandomForest on fertilizer_recommendation dataset",
        }
    })


def _sanitize_disease_response(text: str) -> str:
    """Remove or neutralize any improper chemical dosage claims from AI disease output.

    Prevents hallucinated cures, exact chemical dosages, brand names, mixing ratios,
    or waiting periods that were not validated by a local agronomic expert.
    """
    import re

    result = text

    # Remove explicit dosage patterns (e.g., "2.5 g/litre", "3 g/litre", "50 kg/ha")
    result = re.sub(
        r"\d+(?:\.\d+)?\s*(?:g|kg|ml|l|litre|liter|ha|per|/)\w*",
        "[dosage withheld - consult KVK]",
        result,
    )

    # Neutralize brand names commonly associated with specific chemicals
    for brand in [
        "Mancozeb", "Chlorothalonil", "Cymoxanil", "Metalaxyl", "Curzate", "Ridomil",
        "Imidacloprid", "Chlorpyrifos", "Glyphosate", "Spinosad", "Emamectin",
        "Bordeaux", "Copper hydroxide",
    ]:
        result = re.sub(brand, "[consult KVK for product]", result, flags=re.IGNORECASE)

    # Soften imperative spray instructions
    result = re.sub(r"\b(?:spray|apply)\s+(?:immediately|urgently|now)\b", "consult KVK before applying", result, flags=re.IGNORECASE)

    return result


if __name__ == "__main__":
    print("\n" + "=" * 70)
    print("  AGRI-CONNECT — PRODUCTION API v3.0")
    print("=" * 70)
    print(f"  Database: {'PostgreSQL connected' if USE_DB else 'Disabled (no DATABASE_URL)'}")
    print(f"  Weather API: {'Configured' if os.getenv('OPENWEATHERMAP_API_KEY') else 'MISSING'}")
    print(f"  News API: {'Configured' if os.getenv('NEWSAPI_KEY') else 'Not configured (optional)'}")
    print("=" * 70)
    print("  Primary endpoints (GPS-first):")
    print("  GET  http://127.0.0.1:5000/api/weather/coords?lat=17.38&lon=78.46")
    print("  GET  http://127.0.0.1:5000/api/soil/coords?lat=17.38&lon=78.46")
    print("  POST http://127.0.0.1:5000/api/farm/analyze")
    print("=" * 70 + "\n")
    _debug_flag = _is_local_dev and os.getenv('FLASK_DEBUG', 'false').strip().lower() in ('true', '1', 'yes')
    app.run(debug=_debug_flag, port=int(os.getenv('PORT', '5000')))
