// Cloudflare Worker — transparent reverse proxy for score.joinrabble.world → the sCoRE host
//
// All requests to score.joinrabble.world are forwarded verbatim to the sCoRE
// backend. Path, method, headers, and body are preserved. CORS headers come
// from the sCoRE server (FRONTEND_URL env var) and flow through unchanged.
// The backend origin is the Worker secret UPSTREAM (not in the repo):
//   npx wrangler secret put UPSTREAM      # e.g. https://<service>.example.com
// The scheduled handler is the keep-warm ping (cron in wrangler.jsonc).
//
// Two paths are answered here and never reach the backend, because a badge that
// reports "down" has to be served by something that is still up when the backend is not:
//   /badge/live.svg      cyan "LIVE" when the backend answers /health, magenta "DOWN" when not
//   /badge/version.svg   the version the backend reports, in violet
// The README embeds both, so GitHub shows what is running now.

import { PALETTE } from './badge-colours.generated.js';

// Badge colours, by palette name. The values are not typed here: badge-colours.generated.js is
// written by RaBbLE-Grimoire/spells/palette.py from the palette registry, so a new colour arrives with it.
const BADGE_COLOURS = {
  cyan: PALETTE.cyan,        // healthy
  magenta: PALETTE.magenta,  // down
  violet: PALETTE.violet,    // version
  ink: PALETTE.bg,           // dark text on violet
};

// How long to wait for the backend's /health before calling it down, in milliseconds.
// The free host takes about 30 s to wake from sleep; a badge is not worth waiting that long.
const HEALTH_TIMEOUT_MS = 8000;

// How long GitHub's image cache may keep a badge, in seconds. Bounds how stale "LIVE" can be.
const BADGE_CACHE_SECONDS = 300;

// Badge geometry in pixels: 20 high, text at 11 px, an average glyph about 6.6 px wide
// in bold Verdana, and 8 px of padding either side.
const BADGE_HEIGHT = 20;
const BADGE_GLYPH_WIDTH = 6.6;
const BADGE_PADDING = 8;

/** Ask the backend for /health. Returns its parsed JSON, or null when it is down or slow. */
async function readHealth(env) {
  try {
    const response = await fetch(env.UPSTREAM + '/health', {
      signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS),
    });
    if (!response.ok) return null;
    return await response.json();
  } catch (error) {
    return null;
  }
}

/** Escape text for inclusion in SVG, since the version string comes from another service. */
function escapeXml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** One flat badge: a rounded rectangle of background colour with bold text in text colour. */
function renderBadge(text, backgroundColour, textColour) {
  const width = Math.round(text.length * BADGE_GLYPH_WIDTH + BADGE_PADDING * 2);
  const safeText = escapeXml(text);
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${BADGE_HEIGHT}" role="img" aria-label="${safeText}">` +
    `<rect width="${width}" height="${BADGE_HEIGHT}" rx="3" fill="${backgroundColour}"/>` +
    `<text x="${width / 2}" y="14" text-anchor="middle" fill="${textColour}" ` +
    `font-family="Verdana,DejaVu Sans,sans-serif" font-size="11" font-weight="bold">${safeText}</text>` +
    `</svg>`
  );
}

/** Build the badge response for /badge/live.svg or /badge/version.svg. */
async function badgeResponse(pathname, env) {
  const health = await readHealth(env);
  const isUp = health !== null && health.status === 'ok';
  let svg;
  if (pathname === '/badge/version.svg') {
    const version = isUp && health.version ? health.version : 'unknown';
    svg = renderBadge('v' + version, BADGE_COLOURS.violet, BADGE_COLOURS.ink);
  } else if (isUp) {
    svg = renderBadge('LIVE', BADGE_COLOURS.cyan, BADGE_COLOURS.magenta);
  } else {
    svg = renderBadge('DOWN', BADGE_COLOURS.magenta, BADGE_COLOURS.cyan);
  }
  return new Response(svg, {
    headers: {
      'content-type': 'image/svg+xml',
      'cache-control': `public, max-age=${BADGE_CACHE_SECONDS}`,
    },
  });
}

export default {
  async fetch(request, env) {
    if (!env.UPSTREAM) return new Response('sCoRE upstream not configured', { status: 503 });
    const url = new URL(request.url);
    if (url.pathname === '/badge/live.svg' || url.pathname === '/badge/version.svg') {
      return badgeResponse(url.pathname, env);
    }
    const upstream = new URL(env.UPSTREAM);
    url.hostname = upstream.hostname;
    url.protocol = upstream.protocol;
    url.port = upstream.port;
    return fetch(new Request(url.toString(), request));
  },

  async scheduled(event, env, ctx) {
    if (env.UPSTREAM) ctx.waitUntil(fetch(env.UPSTREAM + '/health').catch(() => {}));
  },
};
