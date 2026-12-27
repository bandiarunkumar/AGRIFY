// Smoke tests ensuring Disease API targets the separate image microservice.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const apiSrc = readFileSync(new URL('./js/api.js', import.meta.url), 'utf8');

// 1. Supports VITE_IMAGE_API_BASE_URL (staging) and legacy VITE_DISEASE_API_BASE
assert.ok(
  apiSrc.includes('VITE_IMAGE_API_BASE_URL || env.VITE_DISEASE_API_BASE'),
  'api.js must support VITE_IMAGE_API_BASE_URL and VITE_DISEASE_API_BASE'
);

// 2. Predict calls use DISEASE_API_BASE (absolute URL), bypassing Vercel's /api/* core backend rewrite
assert.ok(
  apiSrc.includes('fetch(`${DISEASE_API_BASE}/api/predict`'),
  'predictDisease must call DISEASE_API_BASE/api/predict directly'
);

// 3. Offline fallback must not contain prescriptive chemical names
for (const banned of ['Mancozeb', 'Chlorothalonil', 'Copper Fungicide', 'Cymoxanil']) {
  assert.ok(!apiSrc.includes(banned), `Offline fallback must not prescribe ${banned}`);
}

console.log('test_api_disease.js: ALL CHECKS PASSED');
