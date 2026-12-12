import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

// Compile recommendations.ts to a temporary ESM directory using project TypeScript (zero new deps)
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ec-rec-test-'));
const srcFile = path.resolve('src/services/recommendations.ts');
const tscBin = path.resolve('node_modules/.bin/tsc.cmd');

execFileSync(
  'cmd.exe',
  [
    '/c',
    tscBin,
    srcFile,
    '--outDir',
    tmpDir,
    '--module',
    'ES2022',
    '--target',
    'ES2022',
    '--moduleResolution',
    'bundler',
    '--skipLibCheck',
  ],
  { stdio: 'inherit' }
);

const mod = await import(pathToFileURL(path.join(tmpDir, 'services', 'recommendations.js')).href);
const {
  parseRecommendationResponse,
  deduplicateAcrossShelves,
  filterCartRecommendations,
  recommendationsApi,
} = mod;

test('parseRecommendationResponse handles valid, malformed, and empty payloads safely', () => {
  const valid = parseRecommendationResponse(
    {
      success: true,
      strategy: 'trending',
      count: 2,
      personalized: false,
      cold_start: true,
      recommendations: [{ id: 1, name: 'Hub', category: 'Electronics', price: 999, quantity: 5 }, { bad: true }],
    },
    'trending'
  );
  assert.equal(valid.success, true);
  assert.equal(valid.count, 1);
  assert.equal(valid.recommendations[0].id, 1);
  assert.equal(valid.cold_start, true);

  const malformed = parseRecommendationResponse(null, 'popular');
  assert.equal(malformed.success, false);
  assert.deepEqual(malformed.recommendations, []);
});

test('deduplicateAcrossShelves prevents duplicate products across nearby storefront shelves', () => {
  const shown = new Set([1, 2]);
  const shelf = deduplicateAcrossShelves(
    [
      { id: 1, name: 'A', category: 'E', price: 10, quantity: 1 },
      { id: 3, name: 'C', category: 'E', price: 10, quantity: 1 },
      { id: 2, name: 'B', category: 'E', price: 10, quantity: 1 },
      { id: 4, name: 'D', category: 'E', price: 10, quantity: 1 },
    ],
    shown,
    4
  );
  assert.deepEqual(shelf.map((p) => p.id), [3, 4]);
  assert.ok(shown.has(3) && shown.has(4));
});

test('filterCartRecommendations excludes items already in cart and deduplicates', () => {
  const res = filterCartRecommendations(
    [
      { id: 10, name: 'InCart', category: 'E', price: 100, quantity: 2 },
      { id: 11, name: 'New1', category: 'E', price: 200, quantity: 2 },
      { id: 11, name: 'New1Dup', category: 'E', price: 200, quantity: 2 },
      { id: 12, name: 'New2', category: 'E', price: 300, quantity: 2 },
    ],
    new Set([10]),
    3
  );
  assert.deepEqual(res.map((p) => p.id), [11, 12]);
});

test('trackView prevents duplicate StrictMode calls, uses credentials=include, and swallows errors', async () => {
  let fetchCalls = 0;
  let lastInit = null;
  globalThis.fetch = async (_url, init) => {
    fetchCalls += 1;
    lastInit = init;
    return {
      ok: true,
      json: async () => ({ success: true, recorded: true, deduplicated: false }),
    };
  };

  const r1 = await recommendationsApi.trackView(42);
  const r2 = await recommendationsApi.trackView(42); // Immediate StrictMode duplicate
  assert.equal(r1.recorded, true);
  assert.equal(r2.deduplicated, true);
  assert.equal(fetchCalls, 1);
  assert.equal(lastInit.credentials, 'include');

  // Network error fails gracefully without throwing
  globalThis.fetch = async () => {
    throw new Error('Network down');
  };
  const rFail = await recommendationsApi.trackView(99);
  assert.equal(rFail.success, false);
  assert.equal(rFail.recorded, false);
});

test('getRelated handles AbortController stale cancellation safely', async () => {
  const controller = new AbortController();
  controller.abort();
  globalThis.fetch = async (_url, init) => {
    if (init.signal.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }
    return { ok: true, json: async () => ({ success: true, recommendations: [{ id: 5 }] }) };
  };
  const res = await recommendationsApi.getRelated(1, 4, controller.signal);
  assert.deepEqual(res.recommendations, []);
});
