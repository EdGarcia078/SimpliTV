(() => {
  'use strict';

  let lastReport = 0;
  let pending = false;

  async function reportActivity() {
    const now = Date.now();
    if (pending || now - lastReport < 15000) return;
    lastReport = now;
    pending = true;
    try {
      const response = await fetch('/api/auth/activity', { method: 'POST' });
      if (response.status === 401) {
        window.location.replace('/login?next=' + encodeURIComponent(window.location.pathname));
      }
    } catch {
      // The next interaction or playback update can retry.
    } finally {
      pending = false;
    }
  }

  for (const event of ['click', 'keydown', 'input']) {
    document.addEventListener(event, (interaction) => {
      if (interaction.isTrusted) reportActivity();
    }, true);
  }

  const video = document.getElementById('tv-player');
  if (video) {
    let previousTime = video.currentTime;
    video.addEventListener('timeupdate', () => {
      const time = video.currentTime;
      if (time > previousTime && !video.paused && !video.seeking && video.readyState >= 2) {
        reportActivity();
      }
      previousTime = time;
    });
  }
})();
