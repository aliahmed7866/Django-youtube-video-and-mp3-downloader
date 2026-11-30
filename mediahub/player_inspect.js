// Executed in the current frame of a fresh, anonymous browser session.
const roots = [document];
for (let i = 0; i < roots.length; i++) {
  for (const el of roots[i].querySelectorAll('*')) if (el.shadowRoot && roots.length < 32) roots.push(el.shadowRoot);
}
const query = selector => roots.flatMap(root => Array.from(root.querySelectorAll(selector)));
const visible = el => {
  const r = el.getBoundingClientRect(), style = getComputedStyle(el);
  return r.width > 1 && r.height > 1 && style.visibility !== 'hidden' && style.display !== 'none';
};
const adContainer = el => el.closest(
  '[data-ad],[data-ad-slot],[data-advertisement],.advertisement,.ad-banner,.ad-container,' +
  '.adsbygoogle,[aria-label="Advertisement"],[title="Advertisement"]');
const area = el => { const r = el.getBoundingClientRect(); return r.width * r.height; };
const videos = query('video').filter(el => visible(el) && !adContainer(el)).sort((a,b) => Number(b.readyState >= 1)-Number(a.readyState >= 1) || area(b)-area(a));
const locked = query('input[type=password]').some(visible) ||
  query('script[type="application/ld+json"]').some(s => /"isAccessibleForFree"\s*:\s*"?false\b/i.test(s.textContent)) ||
  /(?:sign in|log in|subscribe|purchase) to (?:watch|view|play)\b/i.test((document.body?.innerText || '').slice(0,5000));
const controls = query('button,[role=button],.vjs-big-play-button,.jw-display-icon-container,.plyr__control--overlaid,.ytp-large-play-button')
  .filter(el => visible(el) && !el.disabled && !el.closest('form') && !adContainer(el));
const label = el => (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim();
// Blogger's current public video.g player is a clickable poster, with no
// button role or Play label until it creates the actual video player.
const blogger = ['blogger.com','www.blogger.com'].includes(location.hostname) && location.pathname === '/video.g';
const poster = blogger && query('main[jsaction*="click:"]').find(el => visible(el) &&
  !el.closest('form,dialog,[role="dialog"],[aria-modal="true"],[inert]') && !adContainer(el) && el.querySelector('.fWUOAc') && el.querySelector('.ppVepb'));
const button = controls.find(el => /^(?:play|play video|play movie|play episode|start playback|watch video|resume)(?:\s*\(k\))?$/i.test(label(el))) ||
  controls.find(el => el.matches('.vjs-big-play-button,.jw-display-icon-container,.plyr__control--overlaid,.ytp-large-play-button')) || poster;
const skip = query('button,[role=button]').filter(el => visible(el) && !el.disabled && !el.closest('form')).find(el => /^(?:skip ad|skip ads|skip advertisement)$/i.test(label(el)));
// Some public players use clickable divs or anchors with a named server,
// and mark the child button active rather than the containing server item.
const serverControls = [...new Set([
  ...controls.filter(el => el.hasAttribute('data-server') || /^server\s+\d+$/i.test(label(el))),
  ...query('[data-server-name],.player-servers .server-item,#servers-content .server-item,' +
           '.gov-multipart .gov-the-embed[data-index],ul.mirror a[data-em]')
])];
const activeServer = el => el.matches('[aria-pressed=true],[aria-selected=true],.active,.selected') ||
  el.querySelector('[aria-pressed=true],[aria-selected=true],.btn.active,button.active,a.active');
const type = el => el.closest('[data-type]')?.getAttribute('data-type') || '';
const serverType = type(serverControls.find(activeServer) || document.documentElement);
const usableServer = el => visible(el) && !el.disabled && el.getAttribute('aria-disabled') !== 'true' && !el.closest('form,dialog,[role="dialog"],[aria-modal="true"],[inert]') && !adContainer(el);
const serverItems = serverControls.map((el,index) => ({element:el, kind:'button', active:Boolean(activeServer(el)),
  key:'button:'+index+':'+(el.getAttribute('data-index') || '')+':'+type(el),
  label:(el.getAttribute('data-server-name') || label(el)).slice(0,80)}))
  .filter(item => usableServer(item.element) && (!serverType || !type(item.element) || type(item.element) === serverType));
// The same theme also renders its mirror choices as native select options.
// Operate the site's change handler through WebDriver; never decode/embed URLs ourselves.
query('select.mirror,select[data-server-select]').filter(usableServer).forEach((select,index) => {
  const selectedType = type(select.selectedOptions[0] || select);
  [...select.options].forEach((option,number) => {
    if (!option.value || option.disabled || option.closest('optgroup[disabled]') ||
        (selectedType && type(option) && type(option) !== selectedType)) return;
    serverItems.push({element:option, select, kind:'select', active:option.selected,
      key:'select:'+index+':'+number, label:label(option).slice(0,80)});
  });
});
const servers = serverItems.filter(item => !item.active).slice(0,5);
const activeServers = serverItems.filter(item => item.active).map(item => item.key);
const video = videos[0], src = video?.currentSrc || video?.src || '';
const manifests = performance.getEntriesByType('resource').filter(entry => {
  if (!['fetch','xmlhttprequest','video','audio','other'].includes(entry.initiatorType) || entry.name.length > 8000) return false;
  try {
    const url = new URL(entry.name), mime = entry.contentType || '';
    return ['http:','https:'].includes(url.protocol) &&
      (/\.(m3u8|mpd)$/i.test(url.pathname) || /mpegurl|application\/dash\+xml/i.test(mime));
  } catch { return false; }
}).slice(-32).map(entry => ({url:entry.name, age:Math.max(0,performance.now()-entry.startTime)/1000,
  status:entry.responseStatus || 0}));
const advertising = Boolean(query('.vjs-ad-playing,.jw-flag-ads,[data-ad-playing="true"]').some(visible) || skip);
const frameList = query('iframe').filter(el => visible(el) && !adContainer(el) &&
  !/(?:^|[\W_])(?:advert|advertisement|banner|sponsor)(?:[\W_]|$)/i.test(
    [el.id,el.name,el.title].join(' '))).sort((a,b)=>area(b)-area(a));
return {
  blocked: window.__mediaHubBlocked || 0,
  overlays: window.__mediaHubOverlaysCleared || 0,
  ready: document.readyState,
  browserError: location.protocol === 'chrome-error:',
  playerKind: poster ? 'blogger-poster' : videos.length ? 'video' : button ? 'play-control' : blogger ? 'blogger-empty' : 'none',
  mediaError: videos[0]?.error?.code || 0,
  sourceKind: src.startsWith('blob:') ? 'blob' : src.startsWith('data:') ? 'data' : /^https?:/.test(src) ? 'http' : video?.srcObject ? 'stream' : 'none',
  readyState: video?.readyState || 0,
  mediaDuration: Number.isFinite(video?.duration) ? Math.round(video.duration) : null,
  manifests,
  controlCount: controls.length,
  challenge: /(?:verify (?:you are|you're) human|checking your browser|complete the captcha)/i.test((document.body?.innerText || '').slice(0,1500)),
  locked, encrypted: Boolean(window.__mediaHubEncrypted || video?.mediaKeys),
  advertising, skip: skip || null, loaded: video?.readyState >= 1,
  playing: Boolean(video && video.readyState >= 2 && !video.paused && !video.ended),
  duration: video?.readyState >= 2 && Number.isFinite(video.duration) && video.duration <= 300 ? video.duration : 0,
  live: video?.duration === Infinity, url: location.href, title: document.title.slice(0,512),
  video: video || null, src: src.startsWith('data:') ? src.slice(0,80).split(',',1)[0] : src.slice(0,8001),
  button: button || null, area: video ? area(video) : button ? area(button) : 0,
  servers, activeServers, frames: frameList.slice(0,8)
};
