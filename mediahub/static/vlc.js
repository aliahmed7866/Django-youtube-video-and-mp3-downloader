'use strict';
const MediaHubVLC = (() => {
  function addresses(kind, id, origin, audio = false, title = '') {
    const base = new URL(origin);
    if (!['jobs', 'series'].includes(kind) || !/^[a-f0-9]{32}$/.test(id) ||
        !['http:', 'https:'].includes(base.protocol) || !['localhost', '127.0.0.1'].includes(base.hostname) ||
        base.username || base.password) throw new Error('Use a Media Hub playback link on this device.');
    const media = new URL(kind === 'series' ? `/api/series/${id}/playlist.xspf` : `/api/jobs/${id}/file?play=1`, base.origin);
    const fallback = new URL(`/vlc/${kind}/${id}`, base.origin).href;
    const mime = kind === 'series' ? 'application/xspf+xml' : audio ? 'audio/mpeg' : 'video/mp4';
    const intentType = encodeURIComponent(mime).replace('%2F', '/');
    const intent = `intent://${media.host}${media.pathname}${media.search}#Intent;scheme=${media.protocol.slice(0,-1)};` +
      `package=org.videolan.vlc;action=android.intent.action.VIEW;type=${intentType};` +
      `S.title=${encodeURIComponent(title.slice(0,200))};S.browser_fallback_url=${encodeURIComponent(fallback)};end`;
    return {media: media.href, fallback, intent};
  }
  function link(kind, id, label, audio = false, title = '') {
    const urls = addresses(kind, id, location.origin, audio, title);
    const anchor = document.createElement('a');
    anchor.textContent = label;
    anchor.href = /Android/i.test(navigator.userAgent) ? urls.intent : urls.fallback;
    anchor.dataset.focusKey = `${id}:vlc`;
    return anchor;
  }
  return {addresses, link};
})();
if (typeof module !== 'undefined') module.exports = MediaHubVLC;

if (typeof document !== 'undefined') {
  const page = document.querySelector('#vlc-page');
  if (page?.dataset.ready === 'true') {
    const urls = MediaHubVLC.addresses(page.dataset.kind, page.dataset.ident, location.origin,
      page.dataset.audio === 'true', document.querySelector('#vlc-title').textContent);
    const launch = document.querySelector('#vlc-launch');
    launch.href = urls.intent;
    launch.hidden = !/Android/i.test(navigator.userAgent);
    const input = document.querySelector('#vlc-url');
    document.querySelector('#vlc-copy').onclick = async () => {
      input.focus(); input.select();
      try {
        await navigator.clipboard.writeText(input.value);
        document.querySelector('#vlc-status').textContent = 'Copied. Paste into VLC → New stream / Open network stream.';
      } catch {
        document.querySelector('#vlc-status').textContent = 'Copy the selected link, then paste it into VLC → New stream / Open network stream.';
      }
    };
  }
}
