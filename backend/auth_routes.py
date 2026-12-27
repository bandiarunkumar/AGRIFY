"""
AGRIFY Authentication Routes - Cookie + JWT with hardening
"""
import os
import re
import jwt
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import Blueprint, request, jsonify, make_response

from models.database import db, User, TokenBlacklist
from csrf_utils import csrf_protect

auth_bp = Blueprint('auth', __name__, url_prefix='/api/auth')

_env_name = (os.getenv('FLASK_ENV') or os.getenv('ENV') or 'production').strip().lower()
_is_local_dev = _env_name in ('development', 'dev', 'test', 'testing')

JWT_SECRET = (os.getenv('JWT_SECRET_KEY') or os.getenv('JWT_SECRET') or '').strip()
if not JWT_SECRET:
    if not _is_local_dev:
        raise RuntimeError('JWT_SECRET_KEY must be set securely outside local development.')
    JWT_SECRET = secrets.token_hex(32)
JWT_EXPIRY_HOURS = 24
JWT_ISSUER = os.getenv('JWT_ISSUER', 'agrify')
JWT_AUDIENCE = os.getenv('JWT_AUDIENCE', 'agrify-users')
COOKIE_NAME = 'agrify_token'

LOGIN_MAX_FAILED_ATTEMPTS = max(1, int(os.getenv('LOGIN_MAX_FAILED_ATTEMPTS', '5')))
LOGIN_COOLDOWN_SECONDS = max(1, int(os.getenv('LOGIN_COOLDOWN_SECONDS', '300')))

_login_lock = threading.Lock()
_failed_login_attempts = {}  # account_key -> list[float]
_account_cooldowns = {}      # account_key -> float (monotonic timestamp)


def _normalize_account_key(email, phone):
    """Build a normalized per-account key for failed-login rate limiting."""
    if email:
        return f"email:{email.strip().lower()}"
    if phone:
        compact_phone = re.sub(r'[\s\-()]', '', phone.strip())
        if compact_phone:
            return f"phone:{compact_phone}"
    return None


def _get_cooldown_remaining(account_key, now=None):
    if not account_key:
        return 0
    now = time.monotonic() if now is None else now
    with _login_lock:
        until = _account_cooldowns.get(account_key)
        if until is None:
            return 0
        if now >= until:
            _account_cooldowns.pop(account_key, None)
            _failed_login_attempts.pop(account_key, None)
            return 0
        return max(1, int(until - now + 0.999))


def _record_failed_login(account_key, now=None):
    if not account_key:
        return 0
    now = time.monotonic() if now is None else now
    window = max(1, int(os.getenv('LOGIN_COOLDOWN_SECONDS', str(LOGIN_COOLDOWN_SECONDS))))
    max_attempts = max(1, int(os.getenv('LOGIN_MAX_FAILED_ATTEMPTS', str(LOGIN_MAX_FAILED_ATTEMPTS))))
    with _login_lock:
        cutoff = now - window
        attempts = [ts for ts in _failed_login_attempts.get(account_key, []) if ts >= cutoff]
        attempts.append(now)
        _failed_login_attempts[account_key] = attempts
        if len(attempts) >= max_attempts:
            _account_cooldowns[account_key] = now + window
            return window
        return 0


def _clear_failed_logins(account_key):
    if not account_key:
        return
    with _login_lock:
        _failed_login_attempts.pop(account_key, None)
        _account_cooldowns.pop(account_key, None)


def _reset_login_rate_limits():
    """Clear per-account failed-login state (intended for tests)."""
    with _login_lock:
        _failed_login_attempts.clear()
        _account_cooldowns.clear()


def get_token_from_request():
    # Prefer cookie, fallback to Authorization header for compatibility
    token = request.cookies.get(COOKIE_NAME)
    if token:
        return token
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        return auth_header.replace('Bearer ', '')
    return ''


def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = get_token_from_request()
        if not token:
            return jsonify({'error': 'Token required'}), 401
        try:
            data = jwt.decode(token, JWT_SECRET, algorithms=['HS256'], issuer=JWT_ISSUER, audience=JWT_AUDIENCE)
            jti = data.get('jti')
            if jti and TokenBlacklist.query.filter_by(jti=jti).first():
                return jsonify({'error': 'Token revoked'}), 401
            user_id = data.get('user_id')
            if not user_id:
                return jsonify({'error': 'Invalid token'}), 401
            current_user = db.session.get(User, user_id)
            if not current_user or not current_user.is_active:
                return jsonify({'error': 'Invalid token'}), 401
        except jwt.ExpiredSignatureError:
            return jsonify({'error': 'Token expired'}), 401
        except Exception:
            return jsonify({'error': 'Invalid token'}), 401
        return f(current_user, *args, **kwargs)
    return decorated


def _set_auth_cookie(response, token):
    secure = request.is_secure or os.getenv('COOKIE_SECURE', 'false').lower() == 'true'
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        secure=secure,
        samesite='Lax',
        max_age=JWT_EXPIRY_HOURS * 3600,
        path='/'
    )
    return response


def _clear_auth_cookie(response):
    secure = request.is_secure or os.getenv('COOKIE_SECURE', 'false').lower() == 'true'
    response.set_cookie(COOKIE_NAME, '', httponly=True, secure=secure, samesite='Lax', max_age=0, path='/')
    return response


@auth_bp.route('/register', methods=['POST'])
def register():
    data = request.get_json(silent=True) or {}
    full_name = str(data.get('full_name') or '').strip()
    email = str(data.get('email') or '').strip().lower() or None
    phone = str(data.get('phone') or '').strip() or None
    password = str(data.get('password') or '')
    
    if not full_name:
        return jsonify({'error': 'Full name required'}), 400
    if not email and not phone:
        return jsonify({'error': 'Email or phone required'}), 400
    if len(password) < 6:
        return jsonify({'error': 'Password must be at least 6 characters'}), 400
    if email and '@' not in email:
        return jsonify({'error': 'Invalid email'}), 400
    
    if email and User.query.filter_by(email=email).first():
        return jsonify({'error': 'Email already registered'}), 409
    if phone and User.query.filter_by(phone=phone).first():
        return jsonify({'error': 'Phone already registered'}), 409
    
    user = User(full_name=full_name, email=email, phone=phone)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    
    jti = str(uuid.uuid4())
    token = jwt.encode({
        'user_id': user.id,
        'jti': jti,
        'iss': JWT_ISSUER,
        'aud': JWT_AUDIENCE,
        'exp': datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRY_HOURS)
    }, JWT_SECRET, algorithm='HS256')
    
    resp = make_response(jsonify({'message': 'Registration successful', 'user': user.to_dict()}))
    _set_auth_cookie(resp, token)
    return resp, 201


@auth_bp.route('/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get('email') or '').strip().lower() or None
    phone = str(data.get('phone') or '').strip() or None
    password = str(data.get('password') or '')
    account_key = _normalize_account_key(email, phone)

    remaining = _get_cooldown_remaining(account_key)
    if remaining > 0:
        resp = make_response(jsonify({
            'error': f'Too many failed login attempts for this account. Try again in {remaining}s.',
            'retry_after': remaining,
        }))
        resp.headers['Retry-After'] = str(remaining)
        return resp, 429

    if not password:
        cooldown = _record_failed_login(account_key)
        if cooldown > 0:
            resp = make_response(jsonify({
                'error': f'Too many failed login attempts for this account. Try again in {cooldown}s.',
                'retry_after': cooldown,
            }))
            resp.headers['Retry-After'] = str(cooldown)
            return resp, 429
        return jsonify({'error': 'Invalid credentials'}), 401

    user = None
    if email:
        user = User.query.filter_by(email=email).first()
    elif phone:
        user = User.query.filter_by(phone=phone).first()

    if not user or not user.check_password(password) or not user.is_active:
        cooldown = _record_failed_login(account_key)
        if cooldown > 0:
            resp = make_response(jsonify({
                'error': f'Too many failed login attempts for this account. Try again in {cooldown}s.',
                'retry_after': cooldown,
            }))
            resp.headers['Retry-After'] = str(cooldown)
            return resp, 429
        return jsonify({'error': 'Invalid credentials'}), 401

    _clear_failed_logins(account_key)
    
    jti = str(uuid.uuid4())
    token = jwt.encode({
        'user_id': user.id,
        'jti': jti,
        'iss': JWT_ISSUER,
        'aud': JWT_AUDIENCE,
        'exp': datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRY_HOURS)
    }, JWT_SECRET, algorithm='HS256')
    
    resp = make_response(jsonify({'message': 'Login successful', 'user': user.to_dict()}))
    _set_auth_cookie(resp, token)
    return resp, 200


@auth_bp.route('/me', methods=['GET'])
@token_required
def me(current_user):
    return jsonify({'user': current_user.to_dict()}), 200


@auth_bp.route('/logout', methods=['POST'])
@csrf_protect
@token_required
def logout(current_user):
    token = get_token_from_request()
    try:
        data = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=['HS256'],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={'verify_exp': False},
        )
        jti = data.get('jti')
        exp = datetime.fromtimestamp(data.get('exp'), tz=timezone.utc) if data.get('exp') else datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRY_HOURS)
        if jti and not TokenBlacklist.query.filter_by(jti=jti).first():
            db.session.add(TokenBlacklist(jti=jti, exp=exp))
            db.session.commit()
    except Exception:
        pass
    resp = make_response(jsonify({'message': 'Logged out successfully'}))
    _clear_auth_cookie(resp)
    return resp, 200
