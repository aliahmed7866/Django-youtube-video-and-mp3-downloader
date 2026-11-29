// Installed before page scripts, in each frame of this temporary browser.
(() => {
  window.__mediaHubBlocked = 0;
  document.addEventListener('encrypted', () => { window.__mediaHubEncrypted = true; }, true);
  Object.defineProperty(window, 'open', {value: () => { window.__mediaHubBlocked++; return null; }, writable: false, configurable: false});
  window.navigation?.addEventListener('navigate', event => {
    if ((window === window.top || window.__mediaHubPlayerActive) &&
        !event.destination.sameDocument && event.cancelable) { window.__mediaHubBlocked++; event.preventDefault(); }
  });
  document.addEventListener('click', event => {
    const link = event.composedPath().find(el => el instanceof HTMLAnchorElement);
    if (link && (link.target === '_blank' || link.hasAttribute('download') ||
        (window.__mediaHubPlayerActive && link.target === '_top'))) { window.__mediaHubBlocked++; event.preventDefault(); }
  }, true);
})();
