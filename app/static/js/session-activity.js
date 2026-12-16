(() => {
  'use strict';

  let lastActivity = -Infinity;
  let activityPending = false;
  const video = document.getElementById('tv-player');

  function checkSession(response) {
    if (response.status === 401) {
      window.location.replace('/login?next=' + encodeURIComponent(window.location.pathname));
    }
  }

  async function reportActivity() {
    const now = performance.now();
    if (activityPending || now - lastActivity < 15000) return;
    lastActivity = now;
    activityPending = true;
    try {
      checkSession(await fetch('/api/auth/activity', { method: 'POST' }));
    } catch {
      // The next interaction can retry.
    } finally {
      activityPending = false;
    }
  }

  for (const event of ['click', 'keydown', 'input']) {
    document.addEventListener(event, (interaction) => {
      if (interaction.isTrusted) reportActivity();
    }, true);
  }

  if (!video) return;

  // getRandomValues is also available on ordinary HTTP connections on the LAN.
  const page = Array.from(crypto.getRandomValues(new Uint32Array(4)), (value) =>
    value.toString(16).padStart(8, '0')).join('');
  let sequence = 0;
  let reportedChannel = null;
  let lastPlaybackReport = -Infinity;
  let previousChannel = video.dataset.playbackChannel;
  let previousTime = video.currentTime;
  let stalledTimer;
  let pageInactive = false;

  async function reportPlayback(channel) {
    const requestSequence = ++sequence;
    reportedChannel = channel;
    const stopping = channel === null;
    if (!stopping) lastActivity = lastPlaybackReport = performance.now();
    try {
      const response = await fetch('/api/auth/activity', {
        method: 'POST',
        keepalive: stopping,
        headers: {
          'X-SimpliTV-Playback-Client': page + ':' + requestSequence,
          'X-SimpliTV-Playback-Channel': channel || '0',
        },
      });
      if (!stopping && !pageInactive) checkSession(response);
    } catch {
      if (!stopping && requestSequence === sequence) {
        lastPlaybackReport = performance.now() - 9000;
      }
    }
  }

  function resetProgress() {
    previousTime = video.currentTime;
    previousChannel = video.dataset.playbackChannel;
  }

  function stopPlayback() {
    clearTimeout(stalledTimer);
    stalledTimer = undefined;
    resetProgress();
    if (reportedChannel !== null) reportPlayback(null);
  }

  video.addEventListener('timeupdate', () => {
    const channel = video.dataset.playbackChannel;
    const advancing = previousChannel === channel && video.currentTime > previousTime;
    resetProgress();
    if (pageInactive || !channel || !advancing || video.paused || video.seeking || video.ended ||
        video.readyState < 2) return;

    clearTimeout(stalledTimer);
    stalledTimer = undefined;
    if (reportedChannel !== channel || performance.now() - lastPlaybackReport >= 12000) {
      reportPlayback(channel);
    }
  });

  for (const event of ['pause', 'ended', 'emptied', 'error', 'simplitv:playback-stopped']) {
    video.addEventListener(event, stopPlayback);
  }
  for (const event of ['seeking', 'seeked']) {
    video.addEventListener(event, resetProgress);
  }
  video.addEventListener('waiting', () => {
    if (stalledTimer === undefined && reportedChannel !== null) {
      stalledTimer = setTimeout(stopPlayback, 2500);
    }
  });
  window.addEventListener('pagehide', () => {
    pageInactive = true;
    stopPlayback();
  });
  window.addEventListener('pageshow', () => {
    pageInactive = false;
    resetProgress();
  });
})();
