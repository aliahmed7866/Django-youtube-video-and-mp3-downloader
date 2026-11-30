// Installed before page scripts, in each frame of this temporary browser.
(() => {
  window.__mediaHubBlocked = 0;
  // Retain a bounded resource history for frames whose manifest requests may
  // not reach ChromeDriver's page performance log. No fetch/XHR patching.
  performance.setResourceTimingBufferSize(1000);
  document.addEventListener('encrypted', () => { window.__mediaHubEncrypted = true; }, true);
  const blockedOpen = () => { window.__mediaHubBlocked++; return null; };
  // Player libraries sometimes wrap/redefine window.open during startup. A
  // non-configurable property aborts that script before it builds the player.
  // Refresh the guard before our gestures; keep the property compatible.
  window.__mediaHubBlockPopups = () => {
    const descriptor = Object.getOwnPropertyDescriptor(window, 'open');
    if (!descriptor || descriptor.configurable) {
      Object.defineProperty(window, 'open', {value: blockedOpen, writable: true, configurable: true});
    } else if (descriptor.writable) {
      window.open = blockedOpen;
    }
  };
  window.__mediaHubBlockPopups();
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
