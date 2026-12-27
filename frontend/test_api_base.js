// Smoke tests for frontend API base URL configuration and Vercel rewrite contract.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const apiSrc = readFileSync(new URL('./js/api.js', import.meta.url), 'utf8');
const authSrc = readFileSync(new URL('./js/auth.js', import.meta.url), 'utf8');
const vercel = JSON.parse(readFileSync(new URL('./vercel.json', import.meta.url), 'utf8'));

// 1. Unified env var precedence in both api.js and auth.js
assert.ok(apiSrc.includes('VITE_API_BASE_URL || env.VITE_API_BASE'), 'api.js must support VITE_API_BASE_URL and legacy VITE_API_BASE');
assert.ok(authSrc.includes('VITE_API_BASE_URL || env.VITE_API_BASE'), 'auth.js must support VITE_API_BASE_URL and legacy VITE_API_BASE');

// 2. Deployed fallback is same-origin ('') so Vercel rewrite keeps cookies first-party
assert.ok(apiSrc.includes("IS_LOCALHOST ? 'http://localhost:5001' : ''"), 'api.js must use same-origin in production');
assert.ok(authSrc.includes("IS_LOCALHOST ? 'http://localhost:5001' : ''"), 'auth.js must use same-origin in production');

// 3. No hardcoded Render URL for the core backend in runtime JS
assert.ok(!apiSrc.includes('agri-connect-main-app.onrender.com'), 'api.js must not hardcode production core backend URL');
assert.ok(!authSrc.includes('agri-connect-main-app.onrender.com'), 'auth.js must not hardcode production core backend URL');

// 4. Vercel /api/:path* rewrite must precede the SPA catch-all rewrite
assert.ok(Array.isArray(vercel.rewrites) && vercel.rewrites.length >= 2, 'vercel.json must define API and SPA rewrites');
assert.equal(vercel.rewrites[0].source, '/api/:path*', 'API rewrite must be listed before catch-all');
assert.equal(vercel.rewrites[1].source, '/(.*)', 'SPA catch-all must follow API rewrite');

// 5. Runtime behavior check on deployed hostname
globalThis.window = { location: { hostname: 'agrify-staging.vercel.app' } };
globalThis.document = { cookie: '' };
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
const seenUrls = [];
globalThis.fetch = async (url) => {
  seenUrls.push(url);
  if (url === '/api/csrf-token') {
    globalThis.document.cookie = 'XSRF-TOKEN=t1';
    return new Response(JSON.stringify({ csrfToken: 't1' }), { status: 200 });
  }
  return new Response(JSON.stringify({ user: { full_name: 'A' } }), { status: 200 });
};
const auth = await import('./js/auth.js');
await auth.login('a@example.com', null, 'secret123');
assert.equal(seenUrls[0], '/api/csrf-token', 'login must fetch CSRF token via same-origin path');
assert.equal(seenUrls[1], '/api/auth/login', 'login must post to same-origin path');

console.log('test_api_base.js: ALL CHECKS PASSED');
