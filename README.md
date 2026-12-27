# AGRIFY — GPS-First Precision Agriculture Platform

Smart farming assistant built with a Flask backend, a Vite + vanilla JavaScript frontend, scikit-learn crop/fertilizer models, and an optional TensorFlow/Keras potato leaf disease screening service.

> **Staging demo:** [https://agrify-staging.vercel.app](https://agrify-staging.vercel.app)

## Screenshots

<!-- Add screenshots under docs/screenshots/ and update the links below. -->
| View | Screenshot |
| :--- | :--- |
| Home & Navigation | _Placeholder: `docs/screenshots/home.png`_ |
| Farm Analyzer | _Placeholder: `docs/screenshots/analyzer.png`_ |
| Weather & Alerts | _Placeholder: `docs/screenshots/weather.png`_ |
| Market Prices | _Placeholder: `docs/screenshots/market.png`_ |
| Crop Doctor | _Placeholder: `docs/screenshots/crop-doctor.png`_ |
| Copilot Chat | _Placeholder: `docs/screenshots/chatbot.png`_ |

## What's Included

- **GPS-first farm analysis** (`POST /api/farm/analyze`): reverse geocoding, OpenWeatherMap telemetry, ISRIC SoilGrids v2 lookup (with manual soil override), crop suitability scoring, fertilizer guidance, and irrigation estimates.
- **ML crop & fertilizer predictions** (`POST /api/predict/crop`, `POST /api/predict/fertilizer`) using the trained models in `backend/models/`.
- **Weather & alerts** (`GET /api/weather/coords`, `GET /api/forecast/coords`, `GET /api/alerts`, `GET /api/news`).
- **Market prices** (`POST /api/market-prices`, `GET /api/market-prices/state`) with Agmarknet/fallback support.
- **Crop Doctor** (`image_detection/app.py`): potato leaf disease screening (Early Blight, Late Blight, Healthy) with a non-prescriptive offline color-analysis fallback in the browser.
- **Bilingual Copilot chat** (`POST /api/chat`, English & Telugu) using `google-genai` when `GEMINI_API_KEY` is set, with safe rule-based fallbacks.
- **Authentication** (`POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`) using HttpOnly JWT cookies, double-submit CSRF tokens (`XSRF-TOKEN` / `X-XSRF-TOKEN`), and rate limiting on login and register (requires PostgreSQL via `DATABASE_URL`).
- **Institutional support directory** (`frontend/js/pages/experts.js`) with public helpline numbers and neutral icons.

## Architecture

- `backend/` — Flask 3.0.3 API, SQLAlchemy 2.0 + Alembic migrations (`backend/migrations/`), scikit-learn models, ETL modules, and authentication.
- `frontend/` — Vite 7 SPA (vanilla JS + CSS). On Vercel, `frontend/vercel.json` rewrites `/api/*` to the backend so HttpOnly `SameSite=Lax` auth and CSRF cookies stay same-origin.
- `image_detection/` — Separate Flask + TensorFlow/Keras microservice for potato leaf image screening.

## Local Setup (Fresh Clone)

### Prerequisites
- Python **3.11** or **3.12** (recommended for pinned ML dependencies)
- Node.js **18+** and npm
- PostgreSQL **15+** (required for authentication & database persistence; optional for stateless endpoints)

### 1. Backend

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit backend/.env:
#   FLASK_ENV=development
#   COOKIE_SECURE=false
#   SECRET_KEY=<random-string>
#   JWT_SECRET_KEY=<different-random-string>
#   DATABASE_URL=postgresql://user:password@localhost:5432/agrify_dev
#   CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
#   Optional: OPENWEATHERMAP_API_KEY, GEMINI_API_KEY, GEMINI_MODEL, NEWSAPI_KEY, DATA_GOV_API_KEY

# Generate ML models from backend/data/*.csv (required on a fresh clone)
python retrain_models.py

# Initialize database schema (safe no-op if tables already exist)
python init_db.py

# Start the backend on port 5001 (matches frontend/.env.example)
gunicorn --bind 127.0.0.1:5001 --pythonpath . api:app
```

Verify the backend:
```bash
curl http://127.0.0.1:5001/api/health
```

### 2. Frontend

```bash
cd frontend
npm install
cp .env.example .env
# Local dev default in .env:
#   VITE_API_BASE_URL=http://localhost:5001
#   VITE_IMAGE_API_BASE_URL=https://agri-connect-image.onrender.com
npm run dev
```

Open `http://localhost:5173`.

To build for production:
```bash
cd frontend
npm run build
```

> **Production on Vercel & Render:** Leave `VITE_API_BASE_URL` unset on Vercel so API requests use relative `/api/*` paths, which `frontend/vercel.json` rewrites to the Render backend (keeping `SameSite=Lax` auth and CSRF cookies first-party). On Render (`render.yaml`), `DATABASE_URL` uses `sync: false` for an external Neon PostgreSQL database entered in the Render dashboard; `SECRET_KEY` and `JWT_SECRET_KEY` are auto-generated, `COOKIE_SECURE` is `"true"`, and `alembic upgrade head` runs automatically before Gunicorn starts.

### 3. Docker (Backend + PostgreSQL)

```bash
cp backend/.env.example backend/.env
# Fill in SECRET_KEY, JWT_SECRET_KEY, and any optional API keys in backend/.env

docker compose up --build
```

The backend listens on container port **`5000`**, mapped to host port **`5001`** (`5001:5000` in `docker-compose.yml` to avoid macOS AirPlay Receiver on host port `5000`):
- **From your host machine / frontend:** `http://localhost:5001/api/health`
- **Inside the container (Docker healthcheck):** `http://127.0.0.1:5000/api/health`

The entrypoint waits for PostgreSQL (`backend/wait_for_db.py`), runs `backend/init_db.py` once, and starts Gunicorn with `--pythonpath /app/backend api:app`. Both `db` and `web` include Docker healthchecks (`pg_isready` and `http://127.0.0.1:5000/api/health`).

### 4. Crop Doctor Service (Optional, Local)

```bash
cd image_detection
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

## Security Notes

- Debug mode is **disabled** outside `FLASK_ENV=development` (and requires `FLASK_DEBUG=true`).
- `SECRET_KEY` and `JWT_SECRET_KEY` are **required** outside local development (no hardcoded public fallback).
- CORS only allows origins listed in `CORS_ORIGINS`, `ALLOWED_ORIGINS`, or `FRONTEND_URL` (wildcards are rejected).
- State-changing endpoints use double-submit CSRF protection (`XSRF-TOKEN` cookie + `X-XSRF-TOKEN` header).
- Login and registration are rate-limited via `flask-limiter` (`RATELIMIT_LOGIN`, `RATELIMIT_REGISTER`; configure `LIMITER_STORAGE_URI=redis://...` for multi-worker deployments). Failed logins also enforce a short per-account cooldown by normalized email or phone (`LOGIN_MAX_FAILED_ATTEMPTS`, `LOGIN_COOLDOWN_SECONDS`).
- `TRUSTED_PROXY_COUNT=1` is set for single-proxy deployments (such as Render) so direct callers cannot spoof `X-Forwarded-For` to bypass IP rate limits.
- Do not commit `.env`, `.env.local`, databases (`*.db`), uploaded images, or training datasets.

## Running Tests

```bash
# Backend unit tests
cd backend
.venv/bin/python -m unittest discover tests
.venv/bin/python -m unittest test_chat_safety.py

# Image detection regression tests
cd image_detection
.venv/bin/python test_screening_regression.py

# Frontend build check
cd frontend
npm run build
```

## License

MIT
