// Read public search cards only. Use the rendered page's links, never its scripts.
const [profile, query, languageHint] = arguments;
const normal = value => String(value || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,' ').trim();
const words = normal(query).split(' ').filter(Boolean);
const page = document.querySelector('main,[role="main"],#main-content,.main-content') || document.body;
// With nonblocking navigation the URL can be committed before the first body
// byte arrives. A missing body is a pending read, never an empty catalogue.
if (!page) return {ready:'loading', results:[], empty:false, failure:false, truncated:false};
const chia = profile === 'chia' || location.hostname.replace(/^www\./,'') === 'chia-anime.su';
const resultsBlock = chia && [...page.querySelectorAll('.block_area')].find(section =>
  /search results/i.test(section.querySelector('h1,h2,.block_area-header')?.textContent || ''));
const root = profile === 'wordpress' ? document.querySelector('.postbody .listupd') : resultsBlock || page;
const results = [], seen = new Set();
function localLink(anchor) {
  if (!anchor || anchor.closest('nav,header,footer,aside,#sidebar,form,[data-ad],.advertisement')) return;
  let url;
  try { url = new URL(anchor.getAttribute('href'), location.href); } catch { return; }
  if (url.href.length>2000 || !['http:','https:'].includes(url.protocol) || url.username || url.password ||
      url.hostname.replace(/^www\./,'') !== location.hostname.replace(/^www\./,'')) return;
  url.hash = '';
  return url;
}
function count(card, type) {
  const text = card.querySelector('.tick-' + type)?.textContent.trim();
  return /^\d{1,5}$/.test(text || '') ? Number(text) : 0;
}
for (const anchor of [...(root?.querySelectorAll('a[href]') || [])].slice(0,6000)) {
  const url = localLink(anchor);
  if (!url || seen.has(url.href) || /\/(?:episodes?[/-]|p-\d)/i.test(url.pathname)) continue;
  if (chia ? !/^\/detail\/[^/]+\/?$/i.test(url.pathname) :
      !/^\/(?:series|anime|info|bangumi|detail)\/[^/]+/i.test(url.pathname)) continue;
  const card = anchor.closest('article,.bs,.flw-item,.anime-card,.card,[data-anime-title]') || anchor;
  const heading = card.querySelector('h2,h3,[itemprop="headline"],.title,.name');
  const title = (anchor.getAttribute('title') || anchor.getAttribute('aria-label') ||
    heading?.textContent || anchor.querySelector('img')?.alt || anchor.textContent || '').trim().replace(/\s+/g,' ').slice(0,200);
  const normalized = normal(title);
  // A scoped search grid can include alternate spellings and Japanese titles.
  if (!normalized || /\b(?:episode|ep)\s*\d/i.test(title) ||
      (!(resultsBlock && card.matches('.flw-item')) && !words.every(word=>normalized.includes(word)))) continue;
  const text = card.textContent.slice(0,1500);
  const languages = [], item = {title, url:url.href, languages};
  if (chia) {
    const sub = count(card,'sub'), dub = count(card,'dub');
    if (sub) languages.push('sub');
    if (dub) languages.push('dub');
    item.counts = {sub, dub};
    // The poster links to the episode list. The title links to the synopsis.
    const watch = localLink(card.querySelector('a.film-poster-ahref[href],.film-poster a[href]'));
    if (watch && watch.origin === url.origin &&
        watch.pathname.replace(/\/$/,'') === url.pathname.replace(/^\/detail\//,'/watch/').replace(/\/$/,'')) {
      item.episodes_url = watch.href;
    }
  } else {
    if (/\bsub(?:bed|titled)?\b/i.test(text) || languageHint === 'sub') languages.push('sub');
    if (/\bdub(?:bed)?\b/i.test(text) || languageHint === 'dub') languages.push('dub');
  }
  seen.add(url.href);
  results.push(item);
}
results.sort((a,b) => Number(normal(b.title) === normal(query)) - Number(normal(a.title) === normal(query)));
const text = root?.innerText?.slice(0,12000) || '';
return {results: results.slice(0,40), truncated:results.length>40,
  empty:/\b(?:no (?:results|animes?|matches)(?: found)?|nothing found|not found)\b/i.test(text),
  failure:/failed to load (?:search|results)|something went wrong|network error/i.test(text),
  ready:document.readyState};
