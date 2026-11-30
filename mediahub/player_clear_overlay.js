// Clear only advertising or empty transparent click-catchers above this control.
// Never hide the player, its ancestors, forms, dialogs or access/consent UI.
const target = arguments[0], requested = arguments[1];
if (!requested) target.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
const r = target.getBoundingClientRect();
const x = requested ? Math.floor(requested.x) : Math.floor((Math.max(0, r.left) + Math.min(innerWidth, r.right)) / 2);
const y = requested ? Math.floor(requested.y) : Math.floor((Math.max(0, r.top) + Math.min(innerHeight, r.bottom)) / 2);
const parent = el => el.parentElement || el.getRootNode()?.host;
const contains = (outer, inner) => {
  for (let el = inner; el; el = parent(el)) if (el === outer) return true;
  return false;
};
const protectedLayer = el => {
  for (let node = el; node; node = parent(node)) {
    if (node.matches('form,dialog,[role="dialog"],[aria-modal="true"]') ||
        /consent|captcha|challenge|paywall|login|sign[-_ ]?in|subscription|purchase|password|verification|age[-_ ]?gate/i.test(
          [node.id, node.getAttribute('class'), node.getAttribute('aria-label')].join(' '))) return true;
  }
  return false;
};
const transparent = color => color === 'transparent' || /^rgba\([^)]*,\s*0(?:\.0+)?\)$/.test(color) ||
  /\/\s*0(?:\.0+)?\s*\)$/.test(color);
let cleared = 0, blank = 0, covering = '';
for (let i = 0; i < 4; i++) {
  let top = document.elementFromPoint(x, y);
  for (let depth = 0; top?.shadowRoot && depth < 16; depth++) {
    const inner = top.shadowRoot.elementFromPoint(x, y);
    if (!inner || inner === top) break;
    top = inner;
  }
  if (!top || contains(target, top)) { covering = ''; break; }
  covering = top.tagName.toLowerCase();
  if (contains(top, target) || protectedLayer(top)) break;
  const ad = top.closest('[data-ad],[data-advertisement],.advertisement,.ad-overlay,.ad-container,[aria-label="Advertisement"]');
  if (ad && !contains(ad, target) && !protectedLayer(ad)) {
    ad.style.setProperty('display', 'none', 'important');
  } else {
    const style = getComputedStyle(top), box = top.getBoundingClientRect();
    // Random ids and ad-network attributes are not evidence of an overlay.
    // Require an empty, invisible, elevated layer covering much of the frame.
    const empty = /^(DIV|SPAN)$/.test(top.tagName) && !top.children.length &&
      !top.textContent.trim() && !top.getAttribute('aria-label') && !top.getAttribute('role');
    const large = box.width >= innerWidth * .5 && box.height >= innerHeight * .5;
    const before = getComputedStyle(top, '::before').content, after = getComputedStyle(top, '::after').content;
    if (!empty || !large || !['absolute', 'fixed'].includes(style.position) || Number(style.zIndex) < 1000 ||
        !Number.isFinite(Number(style.zIndex)) || !transparent(style.backgroundColor) || style.backgroundImage !== 'none' ||
        style.boxShadow !== 'none' || ['Top', 'Right', 'Bottom', 'Left'].some(edge => parseFloat(style['border' + edge + 'Width']) > 0) ||
        !['none', 'normal', '""'].includes(before) || !['none', 'normal', '""'].includes(after)) break;
    top.style.setProperty('pointer-events', 'none', 'important');
    blank++;
  }
  cleared++;
}
window.__mediaHubOverlaysCleared = (window.__mediaHubOverlaysCleared || 0) + cleared;
// A decorative logo may cover the centre of a large Play control. Find a
// genuinely exposed part of that same control, without hiding the artwork.
const hit = (px, py) => {
  let el = document.elementFromPoint(px, py);
  for (let depth = 0; el?.shadowRoot && depth < 16; depth++) {
    const inner = el.shadowRoot.elementFromPoint(px, py);
    if (!inner || inner === el) break;
    el = inner;
  }
  return el;
};
const centre = hit(x, y);
let point = null;
const decorative = centre?.matches('img[alt=""],svg[aria-hidden="true"]') &&
  !centre.closest('a,button,[role="button"],[tabindex],form') && !protectedLayer(centre);
if (centre && contains(target, centre)) point = {x: 0, y: 0};
else if (decorative && !requested) {
  const left = Math.max(0, r.left), right = Math.min(innerWidth, r.right);
  const top = Math.max(0, r.top), bottom = Math.min(innerHeight, r.bottom);
  for (const [fx, fy] of [[.15,.5],[.85,.5],[.5,.15],[.5,.85],[.15,.15],[.85,.85]]) {
    const px = Math.floor(left + (right-left)*fx), py = Math.floor(top + (bottom-top)*fy);
    const el = hit(px, py);
    if (el && contains(target, el)) { point = {x: px-x, y: py-y}; break; }
  }
}
return {cleared, blank, covering, point};
