"""
CSRF protection utilities using double-submit cookie pattern.

Stateless CSRF protection that works with JWT cookie authentication:
- Backend sets XSRF-TOKEN cookie (readable by JavaScript)
- Frontend reads cookie and sends it back in X-XSRF-TOKEN header
- Backend compares cookie and header values using constant-time comparison
"""
import secrets
from functools import wraps
from flask import request, jsonify

_CSRF_COOKIE_NAME = 'XSRF-TOKEN'
_CSRF_HEADER_NAME = 'X-XSRF-TOKEN'


def generate_csrf_token() -> str:
    """Generate a new CSRF token."""
    return secrets.token_urlsafe(32)


def csrf_protect(f):
    """Decorator: require valid XSRF-TOKEN double-submit on state-changing routes.

    Exempts safe methods (GET, HEAD, OPTIONS). For POST/PUT/PATCH/DELETE,
    requires the X-XSRF-TOKEN header to match the XSRF-TOKEN cookie value.
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return f(*args, **kwargs)
        token = request.headers.get(_CSRF_HEADER_NAME) or request.headers.get('X-CSRFToken')
        cookie_token = request.cookies.get(_CSRF_COOKIE_NAME)
        if not token or not cookie_token or not secrets.compare_digest(token, cookie_token):
            return jsonify({'error': 'CSRF token missing or invalid'}), 403
        return f(*args, **kwargs)
    return decorated


def set_csrf_cookie(response, token: str, secure: bool = False):
    """Set the XSRF-TOKEN cookie on a response."""
    response.set_cookie(
        _CSRF_COOKIE_NAME,
        token,
        httponly=False,  # Must be readable by JavaScript
        secure=secure,
        samesite='Lax',
        path='/',
    )
    return response
