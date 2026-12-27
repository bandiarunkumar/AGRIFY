const VITE_API_BASE = (typeof import.meta !== 'undefined' && import.meta.env && import.meta.env.VITE_API_BASE)
  ? import.meta.env.VITE_API_BASE
  : null;

if (!VITE_API_BASE && typeof window !== 'undefined' && window.location.hostname !== 'localhost' && window.location.hostname !== '127.0.0.1') {
  throw new Error('VITE_API_BASE is required for staging deployments');
}

const API_BASE = VITE_API_BASE || 'http://localhost:5001';

// Read XSRF-TOKEN cookie for CSRF double-submit protection.
function getCsrfToken() {
  if (typeof document === 'undefined') return null;
  const match = document.cookie.match('(?:^|; )XSRF-TOKEN=([^;]*)');
  return match ? decodeURIComponent(match[1]) : null;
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

function headersWithCsrf(extra = {}) {
  const h = { 'Content-Type': 'application/json' };
  const token = getCsrfToken();
  if (token) h['X-XSRF-TOKEN'] = token;
  return { ...h, ...extra };
}

export async function register(full_name, email, phone, password) {
  const res = await fetch(`${API_BASE}/api/auth/register`, {
    method: 'POST',
    credentials: 'include',
    headers: headersWithCsrf(),
    body: JSON.stringify({ full_name, email: email || null, phone: phone || null, password })
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Registration failed');
  setUser(data.user);
  return data;
}

export async function login(email, phone, password) {
  const res = await fetch(`${API_BASE}/api/auth/login`, {
    method: 'POST',
    credentials: 'include',
    headers: headersWithCsrf(),
    body: JSON.stringify({ email: email || null, phone: phone || null, password })
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Login failed');
  setUser(data.user);
  return data;
}

export async function logout() {
  try {
    await fetch(`${API_BASE}/api/auth/logout`, {
      method: 'POST',
      credentials: 'include',
      headers: headersWithCsrf(),
    });
  } catch {}
  setUser(null);
}

export async function me() {
  try {
    const res = await fetch(`${API_BASE}/api/auth/me`, {
      credentials: 'include',
      headers: headersWithCsrf(),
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
