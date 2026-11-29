// Executed in the current frame of a fresh, anonymous browser session.
const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
const videos = Array.from(document.querySelectorAll('video')).filter(visible);
const locked = Array.from(document.querySelectorAll('input[type=password]')).some(visible) ||
  Array.from(document.querySelectorAll('script[type="application/ld+json"]')).some(s =>
    /"isAccessibleForFree"\s*:\s*"?false\b/i.test(s.textContent)) ||
  /(?:sign in|log in|subscribe|purchase) to (?:watch|view|play)\b/i.test((document.body?.innerText || '').slice(0, 5000));
const button = Array.from(document.querySelectorAll('button,[role=button]')).find(el =>
  visible(el) && !el.disabled && !el.closest('form') &&
  /^(?:play|play video|play movie|start playback|watch video)$/i.test(
    (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim()));
const video = videos[0];
const src = video?.currentSrc || video?.src || '';
return {
  locked, encrypted: Boolean(window.__mediaHubEncrypted || video?.mediaKeys),
  loaded: video?.readyState >= 1,
  duration: video?.readyState >= 2 && Number.isFinite(video.duration) && video.duration <= 300 ? video.duration : 0,
  live: video?.duration === Infinity, url: location.href, title: document.title.slice(0, 512),
  video: video || null, src: src.startsWith('data:') ? src.slice(0, 80).split(',', 1)[0] : src.slice(0, 8001),
  button: button || null,
  frames: Array.from(document.querySelectorAll('iframe')).filter(visible).slice(0, 5)
};
