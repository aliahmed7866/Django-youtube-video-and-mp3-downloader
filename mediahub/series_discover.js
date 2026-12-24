const language = arguments[0] || 'all';
const chia = location.hostname.replace(/^www\./,'') === 'chia-anime.su';
const show = chia && new URL(location.href).pathname.match(/^\/watch\/([^/]+)/)?.[1];
const roots = [document];
for (let i=0; i<roots.length; i++) {
  for (const el of roots[i].querySelectorAll('*')) if (el.shadowRoot && roots.length<32) roots.push(el.shadowRoot);
}
const entries = [], seen = new Map();
for (const root of roots) {
  for (const el of [...root.querySelectorAll('a[href]')].slice(0,10000)) {
    if (el.closest('form')) continue;
    let url;
    try { url = new URL(el.getAttribute('href'), location.href); } catch { continue; }
    if (!['https:','http:'].includes(url.protocol) || url.hostname!==location.hostname || url.username || url.password) continue;
    // Related shows and player controls can also contain episode numbers.
    const episode = show && url.pathname.match(/^\/watch\/([^/]+)\/ep-(\d+(?:\.\d+)?)\/?$/);
    if (show && (!episode || episode[1] !== show || !el.matches('.ep-item,.ss-list a'))) continue;
    const text = (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim().replace(/\s+/g,' ');
    const container = el.closest('[data-episode],.episode-list,.episodes,.ep-list,.ss-list,#episodes,#eps,[aria-label="Episodes"]');
    const match = text.match(/\b(?:episode|ep\.?|eps)\s*[-:#]?\s*(\d+(?:\.\d+)?)/i) ||
      (container && text.match(/^(\d+(?:\.\d+)?)$/));
    const pathNumber = el.getAttribute('href')?.match(/\/p-(\d+(?:\.\d+)?)-(?:sub|dub)(?:[/?#]|$)/i)?.[1];
    const number = episode?.[2] || el.getAttribute('data-episode-number') || el.getAttribute('data-episode') || match?.[1] || pathNumber;
    if (!number || !/^\d+(?:\.\d+)?$/.test(number)) continue;
    const track = el.closest('[data-type],[data-language]')?.getAttribute('data-type') ||
      el.closest('[data-language]')?.getAttribute('data-language') || '';
    const evidence = track+' '+text+' '+(url.pathname.match(/\/p-\d+(?:\.\d+)?-(sub|dub)(?:\/|$)/i)?.[1] || '')+
      ' '+(url.pathname.match(/\/episodes?\/(sub|dub)\//i)?.[1] || '');
    const sub = /\bsub(?:bed|titled)?\b/i.test(evidence), dub = /\bdub(?:bed)?\b/i.test(evidence);
    const audio = sub && !dub ? 'sub' : dub && !sub ? 'dub' : 'unknown';
    const label = ((track ? track+' · ' : '') + (text || 'Episode '+number)).slice(0,100);
    const prior = seen.get(url.href);
    if (prior) {
      if (audio !== 'unknown') {
        if (!prior.tracks.size) prior.entry.label = label;
        prior.tracks.add(audio);
        prior.entry.language = prior.tracks.size === 1 ? audio : 'unknown';
      }
      continue;
    }
    const entry = {url:url.href, label, number:Number(number), language:audio};
    seen.set(url.href, {entry, tracks:new Set(audio==='unknown'?[]:[audio])});
    entries.push(entry);
  }
}
entries.sort((a,b)=>a.number-b.number);
const counts = {sub:0,dub:0,unknown:0};
for (const entry of entries) counts[entry.language]++;
const selected = language === 'all' ? entries : entries.filter(entry=>entry.language === language);
return {title:document.title.slice(0,160), entries:selected.slice(0,500), truncated:selected.length>500, languages:counts};
