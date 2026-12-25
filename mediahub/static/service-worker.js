'use strict';

// The recovery page is part of the worker. Never cache pages, tokens, jobs or files.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || request.mode !== 'navigate') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin ||
      !(url.pathname === '/' || url.pathname === '/editor' || url.pathname.startsWith('/vlc/'))) return;
  event.respondWith(fetch(request).catch(offlinePage));
});

// Runs in the fallback document. Only a verified, healthy local app may trigger a reload.
function reconnect() {
  const status = document.querySelector('#status');
  const retry = document.querySelector('#retry');
  const copy = document.querySelector('#copy');
  const command = document.querySelector('code');
  const delays = [2, 4, 8, 15, 30];
  let attempt = 0, timer, busy = false;
  document.querySelector('#address').textContent = location.host;

  function schedule(message) {
    const seconds = delays[Math.min(attempt++, delays.length - 1)];
    status.textContent = message + ' Checking again in ' + seconds + 's.';
    timer = setTimeout(check, seconds * 1000);
  }

  async function check() {
    clearTimeout(timer);
    if (document.hidden || busy) return;
    busy = retry.disabled = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 3500);
    let ready = false, message = 'No response from Termux.';
    try {
      const response = await fetch('/health', {
        credentials: 'omit', cache: 'no-store', redirect: 'error', signal: controller.signal
      });
      message = 'Could not verify Media Hub on this port.';
      const data = await response.json();
      if (data?.service === 'mediahub') {
        ready = response.ok && data.ok === true;
        message = 'Media Hub is responding but is not ready yet.';
      }
    } catch (_) {
      // A timeout or a non-JSON response is not proof that this is our service.
    } finally {
      clearTimeout(timeout);
      busy = retry.disabled = false;
    }
    if (document.hidden) return;
    if (!ready) return schedule(message);
    // Bound reloads if Termux disappears between the probe and navigation.
    try {
      const key = 'mediahub-last-reconnect';
      const elapsed = Date.now() - Number(sessionStorage.getItem(key));
      if (elapsed >= 0 && elapsed < 10000) return schedule('Waiting for a stable connection.');
      sessionStorage.setItem(key, String(Date.now()));
    } catch (_) { /* Storage can be disabled. */ }
    status.textContent = 'Connected. Reopening Media Hub…';
    location.reload();
  }

  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(command.textContent);
      copy.textContent = 'Copied';
    } catch (_) {
      window.getSelection().selectAllChildren(command);
      copy.textContent = 'Press and hold to copy';
    }
  };
  retry.onclick = () => { attempt = 0; check(); };
  document.addEventListener('visibilitychange', check);
  window.addEventListener('online', check);
  window.addEventListener('pageshow', event => { if (event.persisted) check(); });
  check();
}

function offlinePage() {
  const nonce = crypto.randomUUID();
  const page = `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0b111d">
<meta name="referrer" content="no-referrer">
<title>Reconnecting · Media Hub</title>
<style nonce="${nonce}">
  * { box-sizing:border-box }
  body { margin:0; min-height:100vh; min-height:100svh; display:grid; place-items:center;
    background:radial-gradient(ellipse at top,#172d3f,transparent 68%),#0b111d;
    font:16px/1.5 system-ui,sans-serif; color:#f1f5ff }
  main { width:min(100%,26rem); min-width:0; padding:28px 20px; text-align:center }
  h1 { font-size:clamp(26px,7vw,32px); letter-spacing:-.04em; line-height:1.16; margin:16px 0 }
  p { font-size:15px; color:#c3d0e2 }
  #address { display:block; font-size:13px; color:#a6b5cb; margin-top:8px }
  #status { color:#83ebcf; font-size:14px; margin-block:20px }
  button { font:inherit; font-weight:650; min-height:48px; width:100%; border:0; border-radius:12px;
    background:#83ebcf; color:#092421; padding:10px; cursor:pointer }
  button:disabled { opacity:.65 }
  details { margin-top:18px; background:#141e2e; border:1px solid #2a394f; padding:0 16px;
    border-radius:14px; text-align:left }
  summary { padding:14px 0; font-size:15px; font-weight:600; cursor:pointer }
  details p { font-size:14px; margin:0 0 12px }
  code { display:block; font-size:13px; padding:12px; overflow-wrap:anywhere; background:#0e1726; border-radius:10px }
  #copy { background:transparent; color:#83ebcf; font-size:14px }
</style>
<main>
  <svg width="68" height="68" viewBox="0 0 44 44" aria-hidden="true">
    <rect width="44" height="44" rx="13" fill="#153136"/>
    <path fill="#83ebcf" d="M6 30V13a3 3 0 0 1 5-2l10 8 10-8a3 3 0 0 1 5 2v3l-15 12-9-8v10a3 3 0 1 1-6 0Z"/>
    <path d="M28 24.4a1.4 1.4 0 0 1 2.2-1.2l7.1 4.4a1.4 1.4 0 0 1 0 2.4l-7.1 4.3a1.4 1.4 0 0 1-2.2-1.2Z" fill="#ffbe8b"/>
  </svg>
  <span id="address"></span>
  <h1>Reconnecting to<br>Media Hub</h1>
  <p>Leave this page open. It will reopen automatically when Media Hub is ready.</p>
  <p id="status" role="status">Checking the connection…</p>
  <button id="retry">Try again now</button>
  <details>
    <summary>Still waiting?</summary>
    <p>Open Termux and run this command. It checks the saved port and can start Media Hub if it has stopped.</p>
    <code>cd ~/Django-youtube-video-and-mp3-downloader &amp;&amp; python termux/recover.py</code>
    <button id="copy">Copy command</button>
  </details>
</main>
<script nonce="${nonce}">(${reconnect.toString()})();</script>
</html>`;
  return new Response(page, {status: 503, headers: {
    'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store',
    'Content-Security-Policy': `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'nonce-${nonce}'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'`
  }});
}
