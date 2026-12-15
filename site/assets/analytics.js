// Public ingestion configuration shared with sati.sh and Running Digitally.
// This is a browser ingestion token, never a personal API credential.
const TOKEN = 'phc_BkdUdNEyEGwC5U9w7Zu3mtoMcEgzvur9iXYvvxv3cjf2';
const HOST = 'https://posthog.sati.sh';
const SITE = 'slides.sati.sh';
const PREFERENCE_KEY = 'sati-analytics-disabled';
const campaigns = new Set(['utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term']);
function privacyRequested(nav, dnt) {
  return nav.globalPrivacyControl === true || nav.doNotTrack === '1' || dnt === '1';
}
function safeUrl(value, base = `https://${SITE}`) {
  if (!value || value === '$direct') return value || '';
  try {
    const url = new URL(value, base);
    if (!['http:', 'https:'].includes(url.protocol)) return '';
    url.username = ''; url.password = ''; url.hash = '';
    for (const key of Array.from(url.searchParams.keys())) if (!campaigns.has(key)) url.searchParams.delete(key);
    return url.toString();
  } catch { return ''; }
}
function redact(value, key = '') {
  if (Array.isArray(value)) return value.map(item => redact(item));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value)
    .filter(([name]) => !/^(?:email|password|token|authorization|cookie|access_token|refresh_token|code|state)$/i.test(name))
    .map(([name, item]) => [/^https?:\/\//.test(name) ? safeUrl(name) : name, redact(item, name)]));
  if (typeof value === 'string' && /(?:url|href|src|referrer)$/i.test(key)) return safeUrl(value);
  return value;
}

// Collect only on the public gallery. The deck viewer doubles as an editor.
function allowed() {
  if (location.origin !== 'https://' + SITE || location.pathname !== '/') return false;
  if (privacyRequested(navigator, window.doNotTrack)) return false;
  try { return localStorage.getItem(PREFERENCE_KEY) !== 'true'; } catch { return false; }
}

async function start() {
  if (!allowed()) return;
  const { PostHog } = await import('./posthog-1.436.1.js');
  if (!allowed()) return;
  const context = { site: SITE, environment: 'production', page_path: '/' };
  const client = new PostHog();
  client.init(TOKEN, {
    api_host: HOST, ui_host: HOST, defaults: '2026-05-30',
    persistence: 'localStorage', persistence_name: 'slides_public_analytics',
    cross_subdomain_cookie: false, person_profiles: 'never', respect_dnt: true,
    capture_pageview: false, capture_pageleave: false, disable_capture_url_hashes: true,
    autocapture: false, capture_dead_clicks: false, rageclick: false,
    capture_heatmaps: true, capture_exceptions: false, enable_recording_console_log: false,
    capture_performance: { web_vitals: true, network_timing: false, web_vitals_attribution: false },
    disable_surveys: true, disable_product_tours: true, disable_web_experiments: true,
    session_recording: {
      maskAllInputs: true, blockSelector: '.search, [data-private], iframe, [contenteditable]',
      maskAttributeFn: (key, value) => /^(href|src)$/i.test(key) ? safeUrl(value) : value,
      recordCrossOriginIframes: false, recordHeaders: false, recordBody: false,
      captureCanvas: { recordCanvas: false }, captureJsonLd: false,
    },
    before_send(event) {
      if (!event || !allowed()) return null;
      return { ...event, properties: { ...redact(event.properties), ...context, token: TOKEN } };
    },
  });
  client.register(context);
  client.capture('$pageview', { $current_url: safeUrl(location.href) });
  document.addEventListener('click', event => {
    const action = event.target.closest('a, [data-copy]');
    if (!action) return;
    const deck = action.closest('[data-slug]');
    if (deck) {
      client.capture(action.hasAttribute('data-copy') ? 'deck_share_clicked' : 'deck_opened', {
        deck_id: deck.dataset.slug, placement: deck.classList.contains('feature') ? 'featured' : 'gallery',
      });
    } else {
      client.capture('navigation_clicked', { destination: safeUrl(action.href) });
    }
  });
  window.addEventListener('pagehide', () => client.capture('$pageleave'));
}

start().catch(() => { /* The gallery works independently of analytics. */ });
