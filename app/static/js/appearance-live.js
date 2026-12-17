(() => {
  'use strict';

  const title = document.querySelector('title[data-appearance-title]');
  if (!title) return;

  const names = document.querySelectorAll('[data-app-name]');
  const logos = document.querySelectorAll('[data-appearance-logo]');
  const favicon = document.querySelector('link[rel="icon"]');
  const appleIcon = document.querySelector('link[rel="apple-touch-icon"]');
  const themeColor = document.querySelector('meta[name="theme-color"]');
  const appleTitle = document.querySelector('meta[name="apple-mobile-web-app-title"]');
  let current;
  let source;
  let lastEvent = 0;
  let reading = false;
  let etag = null;

  function apply(payload) {
    const { appearance, css, logo_url: logo, apple_icon: touchIcon, logo_type: logoType } = payload;
    const brandingChanged = favicon.getAttribute('href') !== logo ||
      appleTitle.content !== appearance.name;
    const snapshot = JSON.stringify([appearance, css, logo, touchIcon, logoType]);
    if (snapshot === current) return;
    current = snapshot;

    for (const [property, value] of Object.entries(css)) {
      document.documentElement.style.setProperty(property, value);
    }
    for (const name of names) {
      const priorName = name.getAttribute('data-app-name');
      // The empty state can display a playback status in place of the app name.
      if (!priorName || name.textContent === priorName) name.textContent = appearance.name;
      name.setAttribute('data-app-name', appearance.name);
    }
    for (const image of logos) {
      if (image.getAttribute('src') !== logo) image.src = logo;
    }
    favicon.type = logoType;
    if (favicon.getAttribute('href') !== logo) favicon.href = logo;
    if (appleIcon.getAttribute('href') !== touchIcon) appleIcon.href = touchIcon;
    themeColor.content = appearance.background;
    appleTitle.content = appearance.name;
    document.title = title.dataset.appearanceTitle.replace(/\{name\}/g, () => appearance.name);
    if (brandingChanged) window.dispatchEvent(new Event('simplitv:appearance-changed'));
  }

  async function refresh() {
    if (reading || document.hidden || source?.readyState === 1) return;
    reading = true;
    const startedAfter = lastEvent;
    try {
      const headers = etag ? { 'If-None-Match': etag } : {};
      const response = await fetch('/api/appearance', { cache: 'no-store', headers });
      if (response.status === 304 || !response.ok) return;
      const payload = await response.json();
      if (startedAfter === lastEvent) {
        apply(payload);
        etag = response.headers.get('ETag');
      }
    } catch {
      // The next event, poll or return to the page can recover the update.
    } finally {
      reading = false;
    }
  }

  window.SimpliTVAppearance = Object.freeze({
    apply(payload) {
      lastEvent += 1;
      etag = null;
      apply(payload);
    },
  });

  window.addEventListener('simplitv:catalog-source', ({ detail }) => {
    source = detail;
    detail.addEventListener('appearance-update', ({ data }) => {
      if (source === detail) window.SimpliTVAppearance.apply(JSON.parse(data));
    });
    detail.addEventListener('error', refresh);
  });
  document.addEventListener('visibilitychange', refresh);
  window.addEventListener('online', refresh);
  window.setInterval(refresh, 2000);
})();
