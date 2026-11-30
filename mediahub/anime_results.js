// Read public search cards only; never execute source markup or follow adverts.
const [profile, query, languageHint] = arguments;
const normal = value => String(value || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,' ').trim();
const words = normal(query).split(' ').filter(Boolean);
const root = profile === 'wordpress' ? document.querySelector('.postbody .listupd') :
  document.querySelector('main,[role="main"],#main-content,.main-content') || document.body;
const results = [], seen = new Set();
for (const anchor of [...(root?.querySelectorAll('a[href]') || [])].slice(0,6000)) {
  if (anchor.closest('nav,header,footer,aside,#sidebar,form')) continue;
  let url;
  try { url = new URL(anchor.href, location.href); } catch { continue; }
  if (url.href.length>2000 || !['http:','https:'].includes(url.protocol) || url.username || url.password ||
      url.hostname.replace(/^www\./,'') !== location.hostname.replace(/^www\./,'')) continue;
  if (!/^\/(?:series|anime|info|bangumi)\/[^/]+/i.test(url.pathname) ||
      /\/(?:episodes?[/-]|p-\d)/i.test(url.pathname) || seen.has(url.href)) continue;
  const card = anchor.closest('article,.bs,.flw-item,.anime-card,.card,[data-anime-title]') || anchor;
  const heading = card.querySelector('h2,h3,[itemprop="headline"],.title,.name');
  const title = (anchor.getAttribute('title') || anchor.getAttribute('aria-label') ||
    heading?.textContent || anchor.querySelector('img')?.alt || anchor.textContent || '').trim().replace(/\s+/g,' ').slice(0,200);
  const normalized = normal(title);
  if (title.length < 2 || /\b(?:episode|ep)\s*\d/i.test(title) || !words.every(word=>normalized.includes(word))) continue;
  const text = card.textContent.slice(0,1500);
  const languages = [];
  if (/\bsub(?:bed|titled)?\b/i.test(text) || languageHint === 'sub') languages.push('sub');
  if (/\bdub(?:bed)?\b/i.test(text) || languageHint === 'dub') languages.push('dub');
  seen.add(url.href);
  results.push({title, url:url.href, languages});
}
const text = root?.innerText?.slice(0,12000) || '';
return {results: results.slice(0,40), truncated:results.length>40,
  empty:/\b(?:no (?:results|anime|matches)(?: found)?|nothing found|not found)\b/i.test(text),
  failure:/failed to load (?:search|results)|something went wrong|network error/i.test(text),
  ready:document.readyState};
