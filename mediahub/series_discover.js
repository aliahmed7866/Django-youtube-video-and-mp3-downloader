const roots = [document];
for (let i=0; i<roots.length; i++) {
  for (const el of roots[i].querySelectorAll('*')) if (el.shadowRoot && roots.length<32) roots.push(el.shadowRoot);
}
const entries = [], seen = new Set();
for (const root of roots) {
  for (const el of [...root.querySelectorAll('a[href]')].slice(0,10000)) {
    if (el.closest('form')) continue;
    const text = (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim().replace(/\s+/g,' ');
    const container = el.closest('[data-episode],.episode-list,.episodes,.ep-list,.ss-list,#episodes,#eps,[aria-label="Episodes"]');
    const match = text.match(/\b(?:episode|ep\.?|eps)\s*[-:#]?\s*(\d+(?:\.\d+)?)/i) ||
      (container && text.match(/^(\d+(?:\.\d+)?)$/));
    const number = el.getAttribute('data-episode-number') || el.getAttribute('data-episode') || match?.[1];
    if (!number || !/^\d+(?:\.\d+)?$/.test(number)) continue;
    let url;
    try { url = new URL(el.href, location.href); } catch { continue; }
    if (!['https:','http:'].includes(url.protocol) || url.hostname!==location.hostname || seen.has(url.href)) continue;
    seen.add(url.href);
    const track = el.closest('[data-type]')?.getAttribute('data-type') || '';
    entries.push({url:url.href, label:((track ? track+' · ' : '') + (text || 'Episode '+number)).slice(0,100), number:Number(number)});
  }
}
entries.sort((a,b)=>a.number-b.number);
return {title:document.title.slice(0,160), entries:entries.slice(0,500), truncated:entries.length>500};
