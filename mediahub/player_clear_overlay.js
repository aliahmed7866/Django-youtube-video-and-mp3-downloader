// Clear only advertising or empty transparent click-catchers above this control.
// Never hide the player, its ancestors, forms, dialogs or access/consent UI.
const target = arguments[0];
target.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
const r = target.getBoundingClientRect();
const x = Math.floor((Math.max(0, r.left) + Math.min(innerWidth, r.right)) / 2);
const y = Math.floor((Math.max(0, r.top) + Math.min(innerHeight, r.bottom)) / 2);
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
return {cleared, blank, covering};
