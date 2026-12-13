(() => {
  'use strict';

  let lastReport = 0;
  let pending = false;
  const video = document.getElementById('tv-player');
  let lastPlaybackChannel;
  let lastPlaybackProgress = -Infinity;

  function playbackChannel() {
    if (!video || video.paused || video.seeking || video.readyState < 2) return undefined;
    if (performance.now() - lastPlaybackProgress > 2000) return undefined;
    return video.dataset.playbackChannel === lastPlaybackChannel ? lastPlaybackChannel : undefined;
  }

  async function reportActivity(channelId) {
    const now = Date.now();
    if (pending || now - lastReport < 15000) return;
    lastReport = now;
    pending = true;
    try {
      const headers = channelId ? { 'X-SimpliTV-Playback-Channel': channelId } : {};
      const response = await fetch('/api/auth/activity', { method: 'POST', headers });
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
      if (interaction.isTrusted) reportActivity(playbackChannel());
    }, true);
  }

  if (video) {
    let previousTime = video.currentTime;
    video.addEventListener('timeupdate', () => {
      const time = video.currentTime;
      if (time > previousTime && !video.paused && !video.seeking && video.readyState >= 2) {
        lastPlaybackChannel = video.dataset.playbackChannel;
        lastPlaybackProgress = performance.now();
        reportActivity(lastPlaybackChannel);
      }
      previousTime = time;
    });
  }
})();
