const env = (typeof import.meta !== 'undefined' && import.meta.env) ? import.meta.env : {};
const CONFIGURED_API_BASE = (env.VITE_API_BASE_URL || env.VITE_API_BASE || '').trim().replace(/\/+$/, '');
const IS_LOCALHOST = typeof window !== 'undefined' && (
  window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1'
);

// Same-origin ('') in production lets Vercel's /api/* rewrite preserve
// HttpOnly SameSite=Lax auth and CSRF cookies without requiring SameSite=None.
const API_BASE = CONFIGURED_API_BASE || (IS_LOCALHOST ? 'http://localhost:5001' : '');

// Read XSRF-TOKEN cookie for CSRF double-submit protection.
function getCsrfToken() {
  if (typeof document === 'undefined') return null;
  const match = document.cookie.match('(?:^|; )XSRF-TOKEN=([^;]*)');
  return match ? decodeURIComponent(match[1]) : null;
}

async function ensureCsrfToken() {
  let token = getCsrfToken();
  if (token) return token;
  try {
    const res = await fetch(`${API_BASE}/api/csrf-token`, { credentials: 'include' });
    if (res.ok) {
      const data = await res.json().catch(() => ({}));
      token = getCsrfToken() || data.csrfToken || null;
    }
  } catch {
    // Fall through; server will respond with 403 if CSRF is required
  }
  return token;
}

function getUser() {
  try {
    return JSON.parse(localStorage.getItem('agrify_user') || 'null');
  } catch {
    return null;
  }
}

function setUser(user) {
  if (user) localStorage.setItem('agrify_user', JSON.stringify(user));
  else localStorage.removeItem('agrify_user');
}

function headersWithCsrf(token, extra = {}) {
  const h = { 'Content-Type': 'application/json' };
  if (token) h['X-XSRF-TOKEN'] = token;
  return { ...h, ...extra };
}

export async function register(full_name, email, phone, password) {
  const token = await ensureCsrfToken();
  const res = await fetch(`${API_BASE}/api/auth/register`, {
    method: 'POST',
    credentials: 'include',
    headers: headersWithCsrf(token),
    body: JSON.stringify({ full_name, email: email || null, phone: phone || null, password })
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Registration failed');
  setUser(data.user);
  return data;
}

export async function login(email, phone, password) {
  const token = await ensureCsrfToken();
  const res = await fetch(`${API_BASE}/api/auth/login`, {
    method: 'POST',
    credentials: 'include',
    headers: headersWithCsrf(token),
    body: JSON.stringify({ email: email || null, phone: phone || null, password })
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Login failed');
  setUser(data.user);
  return data;
}

export async function logout() {
  try {
    const token = await ensureCsrfToken();
    await fetch(`${API_BASE}/api/auth/logout`, {
      method: 'POST',
      credentials: 'include',
      headers: headersWithCsrf(token),
    });
  } catch {}
  setUser(null);
}

export async function me() {
  try {
    const res = await fetch(`${API_BASE}/api/auth/me`, {
      credentials: 'include',
      headers: headersWithCsrf(getCsrfToken()),
    });
    if (!res.ok) { setUser(null); return null; }
    const data = await res.json();
    setUser(data.user);
    return data.user;
  } catch {
    setUser(null);
    return null;
  }
}

export { getUser, setUser };
