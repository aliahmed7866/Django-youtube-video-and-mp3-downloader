// Only clear an explicitly labelled advertising layer covering this control.
const target = arguments[0], r = target.getBoundingClientRect();
const x = Math.max(0,Math.min(innerWidth-1,r.x+r.width/2));
const y = Math.max(0,Math.min(innerHeight-1,r.y+r.height/2));
const top = document.elementFromPoint(x,y);
if (!top || top === target || target.contains(top)) return false;
const overlay = top.closest('[data-ad],[data-advertisement],.advertisement,.ad-overlay,.ad-container,[aria-label="Advertisement"]');
if (!overlay || overlay.contains(target)) return false;
overlay.style.setProperty('display','none','important');
return true;
