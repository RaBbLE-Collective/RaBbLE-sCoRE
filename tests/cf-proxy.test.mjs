// Tests for cf-proxy.js: the badge routes and the transparent proxy.
// Run with: node --test tests/cf-proxy.test.mjs
// fetch is replaced with a stub that plays the sCoRE backend, so nothing touches the network.
import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../cf-proxy.js';
import { PALETTE } from '../badge-colours.generated.js';

const env = { UPSTREAM: 'https://backend.example.test' };
const realFetch = globalThis.fetch;

/** Replace fetch for one test; `handler(url, init)` returns a Response or throws. */
function stubFetch(handler) {
  globalThis.fetch = async (input, init) => handler(String(input.url ?? input), init);
}

test.afterEach(() => {
  globalThis.fetch = realFetch;
});

const healthyBackend = () =>
  new Response(JSON.stringify({ status: 'ok', entity: 'RaBbLE', version: '9.9.9' }));

test('live badge is cyan with magenta text when the backend is healthy', async () => {
  stubFetch(healthyBackend);
  const response = await worker.fetch(new Request('https://score.example.test/badge/live.svg'), env);
  const svg = await response.text();
  assert.equal(response.headers.get('content-type'), 'image/svg+xml');
  assert.match(svg, new RegExp(`fill="${PALETTE.cyan}"/>`));
  assert.match(svg, new RegExp(`fill="${PALETTE.magenta}"`));
  assert.match(svg, />LIVE</);
});

test('live badge is magenta with cyan text when the backend is unreachable', async () => {
  stubFetch(() => {
    throw new Error('connection refused');
  });
  const response = await worker.fetch(new Request('https://score.example.test/badge/live.svg'), env);
  const svg = await response.text();
  assert.match(svg, new RegExp(`<rect[^>]*fill="${PALETTE.magenta}"`));
  assert.match(svg, new RegExp(`fill="${PALETTE.cyan}"`));
  assert.match(svg, />DOWN</);
});

test('live badge is down when the backend answers but not with status ok', async () => {
  stubFetch(() => new Response('{"status":"degraded"}'));
  const response = await worker.fetch(new Request('https://score.example.test/badge/live.svg'), env);
  assert.match(await response.text(), />DOWN</);
});

test('live badge is down when the backend returns an error status', async () => {
  stubFetch(() => new Response('boom', { status: 502 }));
  const response = await worker.fetch(new Request('https://score.example.test/badge/live.svg'), env);
  assert.match(await response.text(), />DOWN</);
});

test('version badge shows the reported version in violet', async () => {
  stubFetch(healthyBackend);
  const response = await worker.fetch(new Request('https://score.example.test/badge/version.svg'), env);
  const svg = await response.text();
  assert.match(svg, new RegExp(`<rect[^>]*fill="${PALETTE.violet}"`));
  assert.match(svg, />v9\.9\.9</);
});

test('version badge says unknown when the backend is down', async () => {
  stubFetch(() => {
    throw new Error('down');
  });
  const response = await worker.fetch(new Request('https://score.example.test/badge/version.svg'), env);
  assert.match(await response.text(), />vunknown</);
});

test('a hostile version string cannot inject markup', async () => {
  stubFetch(() => new Response(JSON.stringify({ status: 'ok', version: '<script>x</script>' })));
  const response = await worker.fetch(new Request('https://score.example.test/badge/version.svg'), env);
  const svg = await response.text();
  assert.doesNotMatch(svg, /<script>/);
  assert.match(svg, /&lt;script&gt;/);
});

test('badges are cacheable for a bounded time', async () => {
  stubFetch(healthyBackend);
  const response = await worker.fetch(new Request('https://score.example.test/badge/live.svg'), env);
  assert.equal(response.headers.get('cache-control'), 'public, max-age=300');
});

test('every other path still proxies to the backend with path and query intact', async () => {
  let seenUrl = '';
  stubFetch((url) => {
    seenUrl = url;
    return new Response('proxied');
  });
  const response = await worker.fetch(new Request('https://score.example.test/api/v1/status?x=1'), env);
  assert.equal(await response.text(), 'proxied');
  assert.equal(seenUrl, 'https://backend.example.test/api/v1/status?x=1');
});

test('without an upstream the worker refuses instead of guessing', async () => {
  const response = await worker.fetch(new Request('https://score.example.test/badge/live.svg'), {});
  assert.equal(response.status, 503);
});
