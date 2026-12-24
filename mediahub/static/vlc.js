'use strict';
const MediaHubVLC = (() => {
  function addresses(kind, id, origin, audio = false, title = '', start = '') {
    const base = new URL(origin);
    if (!['jobs', 'series', 'continuous'].includes(kind) || !/^[a-f0-9]{32}$/.test(id) ||
        !['http:', 'https:'].includes(base.protocol) || !['localhost', '127.0.0.1'].includes(base.hostname) ||
        base.username || base.password) throw new Error('Use a Media Hub playback link on this device.');
    if (start && (kind !== 'series' || !/^[a-f0-9]{32}$/.test(start))) throw new Error('Invalid playlist start.');
    const suffix = start ? '?start=' + start : '';
    const media = new URL(kind === 'continuous' ? `/api/continuous/${id}.mp4` : kind === 'series' ? `/api/series/${id}/playlist.xspf${suffix}` : `/api/jobs/${id}/file?play=1`, base.origin);
    const fallback = new URL(`/vlc/${kind}/${id}${suffix}`, base.origin).href;
    const mime = kind === 'series' ? 'application/xspf+xml' : audio ? 'audio/mpeg' : 'video/mp4';
    const intentType = encodeURIComponent(mime).replace('%2F', '/');
    const intent = `intent://${media.host}${media.pathname}${media.search}#Intent;scheme=${media.protocol.slice(0,-1)};` +
      `package=org.videolan.vlc;action=android.intent.action.VIEW;type=${intentType};` +
      `S.title=${encodeURIComponent(title.slice(0,200))};S.browser_fallback_url=${encodeURIComponent(fallback)};end`;
    return {media: media.href, fallback, intent};
  }
  function link(kind, id, label, audio = false, title = '', start = '') {
    const urls = addresses(kind, id, location.origin, audio, title, start);
    const anchor = document.createElement('a');
    anchor.textContent = label;
    anchor.href = /Android/i.test(navigator.userAgent) ? urls.intent : urls.fallback;
    anchor.dataset.focusKey = `${start || id}:vlc:${kind}`;
    return anchor;
  }
  return {addresses, link};
})();
if (typeof module !== 'undefined') module.exports = MediaHubVLC;

if (typeof document !== 'undefined') {
  const page = document.querySelector('#vlc-page');
  if (page?.dataset.ready === 'true') {
    const urls = MediaHubVLC.addresses(page.dataset.kind, page.dataset.ident, location.origin,
      page.dataset.audio === 'true', document.querySelector('#vlc-title').textContent, page.dataset.start);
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
