(function () {
  'use strict';

  const language = window.SimpliTVLanguage;
  const { t } = language;

  // DOM Elements
  const video = document.getElementById('tv-player');
  const osdOverlay = document.getElementById('osd-overlay');
  const mediaTitle = document.getElementById('media-title');
  const seasonMediaItem = document.getElementById('season-episode');
  const episodeTitle = document.getElementById('episode-title');
  const nextBox = document.getElementById('next-box');
  const nextMediaTitle = document.getElementById('next-media-title');
  const nextMediaItemDetail = document.getElementById('next-episode-detail');
  const progressBar = document.getElementById('progress-bar');
  const timeCurrent = document.getElementById('time-current');
  const timeDuration = document.getElementById('time-duration');
  const timeRemaining = document.getElementById('time-remaining');
  const btnFullscreen = document.getElementById('btn-fullscreen');
  const btnSync = document.getElementById('btn-sync');
  const btnMute = document.getElementById('btn-mute');
  const btnMuteIcon = document.getElementById('btn-mute-icon');
  const volumeSlider = document.getElementById('volume-slider');
  const btnChannelPrev = document.getElementById('btn-channel-prev');
  const btnChannelNext = document.getElementById('btn-channel-next');
  const btnAdminLink = document.getElementById('btn-admin-link');
  const channelSelector = document.getElementById('channel-selector');
  const channelSelect = document.getElementById('channel-select');
  const channelSelectButton = document.getElementById('channel-select-button');
  const channelSelectLabel = document.getElementById('channel-select-label');
  const channelSelectMenu = document.getElementById('channel-select-menu');
  const channelNameDisplay = document.getElementById('channel-name-display');
  const btnAccount = document.getElementById('btn-account');
  const viewerSettings = document.getElementById('viewer-settings');
  const btnCloseSettings = document.getElementById('btn-close-settings');
  const formProfileSettings = document.getElementById('form-profile-settings');
  const settingsUsername = document.getElementById('settings-username');
  const settingsCurrentPassword = document.getElementById('settings-current-password');
  const settingsNewPassword = document.getElementById('settings-new-password');
  const settingsConfirmPassword = document.getElementById('settings-confirm-password');
  const profileSettingsMessage = document.getElementById('profile-settings-message');
  const profileSettingsProgress = document.getElementById('profile-settings-progress');
  const formUnlockChannelSettings = document.getElementById('form-unlock-channel-settings');
  const settingsChannelPassword = document.getElementById('settings-channel-password');
  const channelSettingsUnlockMessage = document.getElementById('channel-settings-unlock-message');
  const channelSettingsUnlockProgress = document.getElementById('channel-settings-unlock-progress');
  const channelSettingsContent = document.getElementById('channel-settings-content');
  const blockedChannelsList = document.getElementById('blocked-channels-list');
  const channelSettingsMessage = document.getElementById('channel-settings-message');
  const channelSettingsProgress = document.getElementById('channel-settings-progress');
  const btnSensitiveToggle = document.getElementById('btn-sensitive-toggle');
  const pwaInstallState = document.getElementById('pwa-install-state');
  const btnInstallPwa = document.getElementById('btn-install-pwa');
  const btnPwaInstallInfo = document.getElementById('btn-pwa-install-info');
  const pwaInstallHelp = document.getElementById('pwa-install-help');
  const settingsLogout = document.getElementById('settings-logout');
  const unmuteBanner = document.getElementById('unmute-banner');
  const unmuteBtn = document.getElementById('unmute-btn');
  const emptyState = document.getElementById('empty-state');
  const emptyStateTitle = document.getElementById('empty-state-title');
  const emptyStateMessage = document.getElementById('empty-state-message');
  const emptyStateSubtitle = document.getElementById('empty-state-subtitle');
  const actionFeedback = document.getElementById('action-feedback');
  const actionFeedbackIcon = document.getElementById('action-feedback-icon');
  const actionFeedbackLabel = document.getElementById('action-feedback-label');
  const btnPlaybackToggle = document.getElementById('btn-playback-toggle');
  const { field, clear, pending } = window.SimpliTVFormFeedback;

  // State
  let currentUser = null;
  let currentChannelId = null;
  let currentMediaItemId = null;
  let programDisplay = null;
  let currentBroadcastStartedAt = null;
  let confirmedSourceChannelId = null;
  let serverTotalDuration = 0;
  let clientFetchTimestamp = null;
  let initialServerOffset = 0;
  let nextMediaItemTimer = null;
  let periodicSyncTimer = null;
  let emptyStatePollTimer = null;
  let channelListRetryTimer = null;
  let controlFailureTimer = null;
  let osdTimer = null;
  let isFetchingState = false;
  const stateCache = new ChannelStateCache();
  let stateRequest = null;
  let warmRequest = null;
  let warmTimer = null;
  let cacheEpoch = 0;
  const warmAttempts = new Map();
  let sourceEpoch = 0;
  let metadataHandler = null;
  let switchTiming = null;
  let userPaused = false;
  let liveUpdatePending = false;
  let resumePending = false;
  let pageInactive = false;
  let pageGeneration = 0;
  let lastDriftSeekAt = -Infinity;
  let recoveringLivePosition = false;

  const CONTROL_REQUEST_TIMEOUT_MS = 8000;
  const CONTROL_RETRY_MS = 3500;
  const CONTROL_FAILURE_GRACE_MS = 5000;
  const DRIFT_BUFFER_SECONDS = 3;
  const DRIFT_SEEK_BUFFER_SECONDS = 1.5;
  const DRIFT_SEEK_COOLDOWN_MS = 6000;
  const DRIFT_HARD_LIMIT_SECONDS = 12;

  function renderProgram() {
    if (!programDisplay) return;
    const current = formatMediaForOsd(programDisplay.episode);
    mediaTitle.textContent = current.main;
    seasonMediaItem.textContent = current.detail;
    episodeTitle.textContent = current.subtitle;
    const next = programDisplay.next_episode;
    nextBox.classList.toggle('hidden', !next);
    if (next) {
      const display = formatMediaForOsd(next);
      nextMediaTitle.textContent = display.main;
      nextMediaItemDetail.textContent = display.subtitle ? `${display.detail} ${display.subtitle}` : display.detail;
    }
  }

  function markSwitch(stage) {
    if (!switchTiming) return;
    if (!(stage in switchTiming)) switchTiming[stage] = Math.round(performance.now() - switchTiming.start);
    if (stage === 'playing') {
      // Local diagnostics only: no network traffic or growing history.
      window.simplitvLastChannelSwitch = { ...switchTiming };
    }
  }
  video.addEventListener('canplay', () => markSwitch('canplay'));

  function invalidateStateCache() {
    cacheEpoch++;
    stateCache.clear();
    warmAttempts.clear();
    clearTimeout(warmTimer);
    warmRequest?.abort();
  }

  // Only two JSON requests, sequentially, after playback settles. No periodic
  // all-channel polling, video preloads, extra SSE connections or disk warming.
  function warmNeighbors() {
    clearTimeout(warmTimer);
    warmTimer = setTimeout(async () => {
      if (document.hidden || video.paused || video.readyState < 3 || warmRequest) return;
      const ids = Array.from(channelSelector.options, o => Number(o.value));
      const selected = Number(currentChannelId);
      const index = ids.indexOf(selected);
      if (index < 0 || ids.length < 2) return;
      const epoch = cacheEpoch;
      const controller = new AbortController();
      warmRequest = controller;
      const timeout = setTimeout(() => controller.abort(), 4000);
      try {
        for (const id of new Set([ids[(index + 1) % ids.length], ids[(index + ids.length - 1) % ids.length]])) {
          if (epoch !== cacheEpoch || selected !== Number(currentChannelId) || document.hidden) break;
          if (id === selected || stateCache.get(id)) continue;
          if (performance.now() - (warmAttempts.get(id) ?? -Infinity) < 20000) continue;
          warmAttempts.delete(id);
          warmAttempts.set(id, performance.now());
          while (warmAttempts.size > 8) warmAttempts.delete(warmAttempts.keys().next().value);
          const response = await fetch(`/api/channels/${id}/now-playing?warm=false`, {
            cache: 'no-store', signal: controller.signal,
          });
          if (!response.ok) continue;
          const state = await response.json();
          if (epoch === cacheEpoch && !controller.signal.aborted) stateCache.put(id, state);
        }
      } catch (err) {
        // Speculative requests must never interfere with foreground playback.
      } finally {
        clearTimeout(timeout);
        if (warmRequest === controller) warmRequest = null;
      }
    }, 800);
  }

  function stopVideoSource() {
    clearTimeout(controlFailureTimer);
    controlFailureTimer = null;
    sourceEpoch++;
    if (metadataHandler) video.removeEventListener('loadedmetadata', metadataHandler);
    metadataHandler = null;
    currentMediaItemId = null;
    programDisplay = null;
    currentBroadcastStartedAt = null;
    confirmedSourceChannelId = null;
    channelRevision = null;
    delete video.dataset.playbackChannel;
    video.dispatchEvent(new Event('simplitv:playback-stopped'));
    lastDriftSeekAt = -Infinity;
    recoveringLivePosition = false;
    video.pause();
    video.removeAttribute('src');
    video.load();
    mediaTitle.textContent = '—';
    seasonMediaItem.textContent = '—';
    episodeTitle.textContent = '';
    nextBox.classList.add('hidden');
  }

  function seekToLivePosition(expectedTime) {
    recoveringLivePosition = false;
    const end = Number.isFinite(video.duration) ? Math.max(0, video.duration - 0.05) : Infinity;
    const target = Math.max(0, Math.min(expectedTime, end));
    if (video.currentTime !== target) video.currentTime = target;
    if (video.playbackRate !== 1) video.playbackRate = 1;
  }

  function startVideoSource(ep) {
    const epoch = ++sourceEpoch;
    lastDriftSeekAt = -Infinity;
    if (metadataHandler) video.removeEventListener('loadedmetadata', metadataHandler);
    metadataHandler = async () => {
      if (epoch !== sourceEpoch) return;
      video.removeEventListener('loadedmetadata', metadataHandler);
      metadataHandler = null;
      if (userPaused || pageInactive || resumePending) return;
      markSwitch('loadedmetadata');
      try {
        // Position once using the latest offset after metadata becomes available.
        seekToLivePosition(getExpectedServerOffset());
        await playLiveSource(epoch);
      } catch (err) {
        console.warn('Could not position the live source:', err);
      }
    };
    video.addEventListener('loadedmetadata', metadataHandler);
    video.playbackRate = 1;
    video.src = ep.stream_url;
    video.load();
  }

  async function playLiveSource(epoch) {
    const canPlay = () => epoch === sourceEpoch && !userPaused && !pageInactive && !resumePending;
    if (!canPlay()) return;
    try {
      await video.play();
    } catch (err) {
      if (!canPlay() || err.name !== 'NotAllowedError') return;
      setMuted(true, false, false);
      try {
        await video.play();
        if (canPlay() && video.muted) unmuteBanner.classList.remove('hidden');
      } catch (_) { /* User gesture may still be required. */ }
    }
  }

  let syncRequestedWhileFetching = false;
  let channelEventSource = null;
  let subscribedChannel = null;
  let channelRevision = null;
  let pendingInitialRevision = null;
  let accessRevision = null;
  let catalogRevision = null;
  let channelListRequest = null;
  let accessEventSource = null;
  let catalogEventSource = null;
  let accessRefreshInFlight = false;
  let accessRefreshQueued = false;
  let accessVerificationPending = false;
  let actionFeedbackTimer = null;
  let preferencesPassword = null;
  let viewerPreferences = null;
  let preferencesRevision = 0;
  let settingsRevision = 0;
  let preferencesUpdatePending = false;

  const VOLUME_STEP = 0.05;

  function preferenceKey(name) {
    if (!currentUser || currentUser.id == null) return null;
    return `simpliTV.player.${currentUser.id}.${name}`;
  }

  function readPreference(name) {
    const key = preferenceKey(name);
    if (!key) return null;
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function writePreference(name, value) {
    const key = preferenceKey(name);
    if (!key) return;
    try {
      localStorage.setItem(key, String(value));
    } catch {
      // Playback must keep working even when storage is unavailable.
    }
  }

  function restoreAudioPreferences() {
    const savedVolume = Number.parseFloat(readPreference('volume'));
    if (Number.isFinite(savedVolume)) {
      video.volume = Math.min(1, Math.max(0, savedVolume));
    }

    const savedMuted = readPreference('muted');
    if (savedMuted === 'true' || savedMuted === 'false') {
      video.muted = savedMuted === 'true';
    }

    if (volumeSlider) {
      volumeSlider.value = String(Math.round(video.volume * 100));
    }
    updateMuteButton();
  }

  // Format seconds to mm:ss or hh:mm:ss
  function formatTime(seconds) {
    if (isNaN(seconds) || seconds < 0) return '00:00';
    const totalSecs = Math.floor(seconds);
    const hrs = Math.floor(totalSecs / 3600);
    const mins = Math.floor((totalSecs % 3600) / 60);
    const secs = totalSecs % 60;
    const pad = (n) => String(n).padStart(2, '0');

    if (hrs > 0) {
      return `${hrs}:${pad(mins)}:${pad(secs)}`;
    }
    return `${pad(mins)}:${pad(secs)}`;
  }

  function setEmptyStateMode(mode) {
    if (mode === 'no-channels') {
      if (emptyStateTitle) language.text(emptyStateTitle, "player.no_channels_available");
      if (emptyStateMessage) language.text(emptyStateMessage, "player.there_are_no_visible_channels_for_your");
      if (emptyStateSubtitle) language.text(emptyStateSubtitle, "player.open_account_to_review_your_channel_preferences");
      return;
    }
    if (emptyStateTitle) emptyStateTitle.textContent = emptyStateTitle.dataset.appName;
    if (emptyStateMessage) language.text(emptyStateMessage, "player.no_episodes_are_available_for_this_channel");
    if (emptyStateSubtitle) language.text(emptyStateSubtitle, "player.the_channel_will_update_when_content_becomes");
  }

  function formatMediaForOsd(item) {
    if (item?.media_type === 'movie') {
      return {
        main: item.franchise || item.media_title || t("ui.movie"),
        detail: t("ui.movie"),
        subtitle: item.franchise && item.media_title
          ? `— ${item.media_title}`
          : ''
      };
    }

    return {
      main: item?.media_title || '—',
      detail: item?.season_number == null || Number(item.season_number) <= 0
        ? t("admin.episode_episode", { episode: item?.episode_number ?? 0 })
        : t("player.s_season_e_episode", { season: item.season_number, episode: item?.episode_number ?? 0 }),
      subtitle: item?.episode_title ? `— ${item.episode_title}` : ''
    };
  }

  // Calculate current expected server position using a monotonic clock
  function getExpectedServerOffset() {
    if (clientFetchTimestamp === null) return 0;
    const elapsedSinceFetch = (performance.now() - clientFetchTimestamp) / 1000;
    const expected = initialServerOffset + elapsedSinceFetch;
    return Math.min(serverTotalDuration, Math.max(0, expected));
  }

  // OSD Inactivity auto-hide
  function showOSD() {
    if (osdOverlay.classList.contains('hidden')) {
      osdOverlay.classList.remove('hidden');
      paintProgress();
    }
    document.body.style.cursor = 'default';
    clearTimeout(osdTimer);
    osdTimer = setTimeout(() => {
      if (!video.paused && !isChannelSelectOpen()) {
        osdOverlay.classList.add('hidden');
        document.body.style.cursor = 'none';
      }
    }, 3500);
  }

  function isChannelSelectOpen() {
    return Boolean(channelSelect && channelSelect.classList.contains('open'));
  }

  function syncChannelSelect() {
    if (!channelSelector || !channelSelectMenu || !channelSelectLabel) return;

    const selectedValue = String(channelSelector.value);
    const selectedOption = channelSelector.options[channelSelector.selectedIndex];
    if (selectedOption) language.show(channelSelectLabel, selectedOption.textContent);
    else language.text(channelSelectLabel, "ui.select_channel");

    channelSelectMenu.querySelectorAll('[role="option"]').forEach(option => {
      const selected = option.dataset.value === selectedValue;
      option.classList.toggle('selected', selected);
      option.setAttribute('aria-selected', String(selected));
      option.tabIndex = selected ? 0 : -1;
    });
  }

  function renderChannelSelect() {
    if (!channelSelector || !channelSelectMenu) return;
    channelSelectMenu.replaceChildren();

    Array.from(channelSelector.options).forEach(nativeOption => {
      const option = document.createElement('button');
      option.type = 'button';
      option.className = 'channel-select-option';
      option.setAttribute('role', 'option');
      option.dataset.value = nativeOption.value;
      option.textContent = nativeOption.textContent;
      option.addEventListener('click', () => {
        channelSelector.value = nativeOption.value;
        channelSelector.dispatchEvent(new Event('change', { bubbles: true }));
        closeChannelSelect();
        channelSelectButton.focus();
      });
      channelSelectMenu.appendChild(option);
    });

    syncChannelSelect();
  }

  function openChannelSelect() {
    if (!channelSelect || !channelSelectButton || !channelSelectMenu || channelSelect.classList.contains('hidden')) return;
    clearTimeout(osdTimer);
    if (osdOverlay.classList.contains('hidden')) {
      osdOverlay.classList.remove('hidden');
      paintProgress();
    }
    document.body.style.cursor = 'default';
    channelSelect.classList.add('open');
    channelSelect.closest('.channel-badge')?.classList.add('channel-select-open');
    channelSelectButton.setAttribute('aria-expanded', 'true');
    channelSelectMenu.classList.remove('hidden');
    syncChannelSelect();
    warmNeighbors();
    const selected = channelSelectMenu.querySelector('[aria-selected="true"]');
    (selected || channelSelectMenu.querySelector('[role="option"]'))?.focus();
  }

  function closeChannelSelect({ restoreTimer = true } = {}) {
    if (!channelSelect || !channelSelectButton || !channelSelectMenu) return;
    channelSelect.classList.remove('open');
    channelSelect.closest('.channel-badge')?.classList.remove('channel-select-open');
    channelSelectButton.setAttribute('aria-expanded', 'false');
    channelSelectMenu.classList.add('hidden');
    if (restoreTimer) showOSD();
  }

  function moveChannelOptionFocus(direction) {
    if (!channelSelectMenu) return;
    const options = Array.from(channelSelectMenu.querySelectorAll('[role="option"]'));
    if (!options.length) return;
    const currentIndex = options.indexOf(document.activeElement);
    const nextIndex = currentIndex < 0 ? 0 : (currentIndex + direction + options.length) % options.length;
    options[nextIndex].focus();
  }

  const FEEDBACK_ICONS = {
    muted: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3 9v6h4l5 5V4L7 9H3zm13.59 3L19 14.41 20.41 13 18 10.59 20.41 8.17 19 6.76l-2.41 2.41-2.42-2.41-1.41 1.41L15.17 10.59 12.76 13l1.41 1.41z"/></svg>',
    volume: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3c0-1.77-1.02-3.29-2.5-4.03v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z"/></svg>',
    previous: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M15.41 7.41 14 6l-6 6 6 6 1.41-1.41L10.83 12z"/></svg>',
    next: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8.59 16.59 10 18l6-6-6-6-1.41 1.41L13.17 12z"/></svg>',
    paused: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>'
  };

  let pauseFeedbackActive = false;

  function showPausedFeedback() {
    if (!actionFeedback || !actionFeedbackIcon || !actionFeedbackLabel) return;

    pauseFeedbackActive = true;
    clearTimeout(actionFeedbackTimer);
    actionFeedback.classList.add('pause-feedback');
    actionFeedbackIcon.innerHTML = FEEDBACK_ICONS.paused;
    language.text(actionFeedbackLabel, liveUpdatePending
      ? 'player.broadcast_paused_updates_available' : 'player.broadcast_paused');
    actionFeedback.classList.add('visible');
  }

  function clearPausedFeedback() {
    if (!pauseFeedbackActive) return;

    pauseFeedbackActive = false;
    clearTimeout(actionFeedbackTimer);
    actionFeedback.classList.remove('visible');
    actionFeedback.classList.remove('pause-feedback');
  }

  function clearPause() {
    userPaused = false;
    liveUpdatePending = false;
    resumePending = false;
    clearPausedFeedback();
    updatePlaybackButton();
  }

  function updatePlaybackButton() {
    if (!btnPlaybackToggle) return;
    const label = userPaused ? 'player.resume_live' : 'ui.pause_broadcast';
    btnPlaybackToggle.classList.toggle('is-paused', userPaused);
    language.attribute(btnPlaybackToggle, 'aria-label', label);
    language.attribute(btnPlaybackToggle, 'title', label);
    btnPlaybackToggle.setAttribute('aria-pressed', String(userPaused));
    btnPlaybackToggle.disabled = !currentChannelId || pageInactive;
  }

  function deferLiveUpdate() {
    if (!userPaused) return false;
    if (!liveUpdatePending) {
      liveUpdatePending = true;
      showPausedFeedback();
    }
    return true;
  }

  function resumeLive() {
    if (!currentChannelId || pageInactive) return;
    // A response requested before the pause may describe an older broadcast.
    if (userPaused) cancelStateRequest();
    clearPause();
    resumePending = true;
    syncWithChannel(true);
  }

  function togglePlayback() {
    if (!currentChannelId || pageInactive) return;
    if (userPaused || (video.paused && !resumePending)) {
      resumeLive();
      showOSD();
      return;
    }

    userPaused = true;
    resumePending = false;
    video.pause();
    clearTimeout(warmTimer);
    warmRequest?.abort();
    updatePlaybackButton();
    showPausedFeedback();
    showOSD();
  }

  function showActionFeedback(icon, label) {
    if (!actionFeedback || !actionFeedbackIcon || !actionFeedbackLabel) return;

    clearTimeout(actionFeedbackTimer);
    actionFeedbackIcon.innerHTML = FEEDBACK_ICONS[icon] || '';
    actionFeedbackLabel.textContent = label || '';

    // Restart the transition even if actions happen in quick succession.
    actionFeedback.classList.remove('visible');
    void actionFeedback.offsetWidth;
    actionFeedback.classList.add('visible');

    actionFeedbackTimer = setTimeout(() => {
      if (userPaused) {
        showPausedFeedback();
      } else {
        actionFeedback.classList.remove('visible');
      }
    }, 1000);
  }

  function updateMuteButton() {
    if (!btnMute || !btnMuteIcon) return;

    language.attribute(btnMute, 'aria-label', video.muted ? 'player.unmute' : 'ui.mute_audio');
    language.attribute(btnMute, 'title', video.muted ? 'player.unmute_m' : 'player.mute_m');
    btnMuteIcon.innerHTML = video.muted
      ? '<path d="M3 9v6h4l5 5V4L7 9H3zm13.59 3L19 14.41 20.41 13 18 10.59 20.41 8.17 19 6.76l-2.41 2.41-2.42-2.41-1.41 1.41L15.17 10.59 12.76 13l1.41 1.41z"/>'
      : '<path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3c0-1.77-1.02-3.29-2.5-4.03v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z"/>';
  }

  function setMuted(muted, showFeedback = true, persist = true) {
    video.muted = muted;
    if (persist) {
      writePreference('muted', muted);
    }
    if (!muted) {
      unmuteBanner.classList.add('hidden');
    }
    updateMuteButton();

    if (showFeedback) {
      showActionFeedback(muted ? 'muted' : 'volume', muted ? t("player.muted") : t("player.audio_on"));
    }
  }

  function toggleMute() {
    setMuted(!video.muted, true);
  }

  function setVolume(value, showFeedback = true) {
    const normalized = Math.min(1, Math.max(0, value));
    video.volume = normalized;
    writePreference('volume', normalized.toFixed(2));

    if (volumeSlider) {
      volumeSlider.value = String(Math.round(normalized * 100));
    }

    if (showFeedback) {
      showActionFeedback('volume', t("player.volume_percent", { percent: Math.round(normalized * 100) }));
    }
  }

  function changeVolume(direction) {
    setVolume(video.volume + direction * VOLUME_STEP, true);
  }

  function changeChannel(direction) {
    if (!channelSelector || channelSelector.options.length === 0) return;

    const total = channelSelector.options.length;
    const currentIndex = channelSelector.selectedIndex >= 0 ? channelSelector.selectedIndex : 0;
    const targetIndex = (currentIndex + direction + total) % total;

    channelSelector.selectedIndex = targetIndex;
    const option = channelSelector.options[targetIndex];
    showActionFeedback(direction < 0 ? 'previous' : 'next', option ? option.textContent : t("ui.channel"));
    channelSelector.dispatchEvent(new Event('change'));
  }

  // Check Auth & Profile
  async function checkAuth() {
    try {
      const res = await fetch('/api/auth/me');
      if (res.status === 401 || !res.ok) {
        window.location.href = '/login';
        return false;
      }
      currentUser = await res.json();
      if (currentUser.must_change_password) {
        window.location.href = '/change-password';
        return false;
      }
      if (currentUser.role === 'admin' && btnAdminLink) {
        btnAdminLink.classList.remove('hidden');
      }
      return true;
    } catch {
      window.location.href = '/login';
      return false;
    }
  }

  async function loadChannels() {
    const generation = pageGeneration;
    channelListRequest?.abort();
    const controller = new AbortController();
    channelListRequest = controller;
    const timeout = setTimeout(() => controller.abort(), CONTROL_REQUEST_TIMEOUT_MS);
    try {
      const res = await fetch('/api/channels', { cache: 'no-store', signal: controller.signal });
      if (generation !== pageGeneration || pageInactive || channelListRequest !== controller) return [];
      if (res.status === 401) {
        stopVideoSource();
        window.location.href = '/login';
        return [];
      }
      if (!res.ok) {
        console.warn('Could not refresh channels:', res.status);
        return isTransientControlStatus(res.status) ? null : [];
      }

      const channels = await res.json();
      if (generation !== pageGeneration || pageInactive || channelListRequest !== controller) return [];
      if (!Array.isArray(channels)) return null;
      catalogRevision = res.headers.get('X-Catalog-Revision');
      accessRevision = res.headers.get('X-Access-Revision');
      if (channels.length && currentChannelId && channelSelector.options.length === channels.length &&
          channels.every((ch, i) => Number(channelSelector.options[i].value) === ch.id &&
            channelSelector.options[i].textContent === ch.name)) {
        return channels;
      }
      if (isChannelSelectOpen()) closeChannelSelect();
      channelSelector.innerHTML = '';

      if (!channels.length) {
        currentChannelId = null;
        updatePlaybackButton();
        closeChannelSelect({ restoreTimer: false });
        channelSelect.classList.add('hidden');
        channelNameDisplay.style.display = 'inline';
        language.text(channelNameDisplay, "player.no_channels_available_2");
        setEmptyStateMode('no-channels');
        return [];
      }

      channels.forEach(ch => {
        const opt = document.createElement('option');
        opt.value = ch.id;
        opt.textContent = ch.name;
        channelSelector.appendChild(opt);
      });

      const currentChannel = channels.find(ch => Number(ch.id) === Number(currentChannelId));
      const savedChannelId = readPreference('channelId');
      const savedChannel = channels.find(ch => String(ch.id) === savedChannelId);
      const selectedChannel = currentChannel || savedChannel || channels[0];
      currentChannelId = Number(selectedChannel.id);
      updatePlaybackButton();
      channelSelector.value = String(currentChannelId);
      writePreference('channelId', currentChannelId);

      renderChannelSelect();
      channelSelect.classList.remove('hidden');
      channelNameDisplay.style.display = 'none';
      return channels;
    } catch (err) {
      if (channelListRequest !== controller) return [];
      console.error('Error loading channels', err);
      return null;
    } finally {
      clearTimeout(timeout);
    }
  }

  function isTransientControlStatus(status) {
    return status === 408 || status === 429 || (status >= 500 && status < 600);
  }

  function preserveSourceDuringControlRetry() {
    const remainingMs = (serverTotalDuration - getExpectedServerOffset()) * 1000;
    if (confirmedSourceChannelId !== Number(currentChannelId) || video.ended || video.error || remainingMs <= 0) {
      return false;
    }
    if (controlFailureTimer === null) {
      controlFailureTimer = setTimeout(() => {
        invalidateStateCache();
        stopVideoSource();
      }, Math.min(remainingMs, CONTROL_FAILURE_GRACE_MS));
    }
    return true;
  }

  function retryChannelList(showInterface, accessChanged = false) {
    // A failed request cannot confirm access after an explicit account update.
    if (accessChanged || !preserveSourceDuringControlRetry()) stopVideoSource();
    clearTimeout(channelListRetryTimer);
    channelListRetryTimer = setTimeout(() => refreshPlayerChannels(showInterface, accessChanged), CONTROL_RETRY_MS);
  }

  async function refreshPlayerChannels(showInterface = true, accessChanged = false) {
    const generation = pageGeneration;
    clearTimeout(channelListRetryTimer);
    cancelStateRequest();
    invalidateStateCache();
    const previousChannelId = currentChannelId == null ? null : Number(currentChannelId);
    const loading = loadChannels();
    const request = channelListRequest;
    const channels = await loading;
    if (generation !== pageGeneration || pageInactive || request !== channelListRequest) return;
    if (channels === null) {
      retryChannelList(showInterface, accessChanged || accessVerificationPending);
      return;
    }

    if (!channels.length || currentChannelId == null) {
      clearPause();
      if (channelEventSource) {
        channelEventSource.close();
        channelEventSource = null;
      }
      stopVideoSource();
      emptyState.classList.remove('hidden');
      osdOverlay.classList.remove('hidden');
      return;
    }

    const channelChanged = previousChannelId !== Number(currentChannelId);
    if (channelChanged) {
      clearPause();
      stopVideoSource();
    }
    connectChannelEvents();
    await syncWithChannel(showInterface);
  }

  if (channelSelector) {
      channelSelector.addEventListener('change', (e) => {
        const wasPaused = userPaused || resumePending;
        clearPause();
        cancelStateRequest();
        warmRequest?.abort();
        clearTimeout(nextMediaItemTimer);
        clearTimeout(emptyStatePollTimer);
        currentChannelId = Number(e.target.value);
        updatePlaybackButton();
        syncChannelSelect();
        writePreference('channelId', currentChannelId);
        stopVideoSource();
        switchTiming = { start: performance.now(), cacheHit: false };
        const cached = wasPaused ? null : stateCache.get(currentChannelId);
        if (cached) {
          switchTiming.cacheHit = true;
          currentMediaItemId = cached.episode.id;
          currentBroadcastStartedAt = cached.started_at;
          serverTotalDuration = cached.duration;
          initialServerOffset = cached.current_time;
          clientFetchTimestamp = performance.now();
          programDisplay = cached;
          renderProgram();
          startVideoSource(cached.episode);
        }
        connectChannelEvents();
        syncWithChannel();
      });
  }

  if (channelSelectButton && channelSelectMenu) {
    channelSelectButton.addEventListener('click', (event) => {
      event.stopPropagation();
      if (isChannelSelectOpen()) {
        closeChannelSelect();
      } else {
        openChannelSelect();
      }
    });

    channelSelect.addEventListener('click', event => event.stopPropagation());

    channelSelect.addEventListener('keydown', event => {
      if (event.key === 'Tab' && isChannelSelectOpen()) {
        closeChannelSelect();
        return;
      }

      if (event.key === 'Escape') {
        event.preventDefault();
        closeChannelSelect();
        channelSelectButton.focus();
        return;
      }

      if (!isChannelSelectOpen() && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
        event.preventDefault();
        openChannelSelect();
        return;
      }

      if (isChannelSelectOpen() && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
        event.preventDefault();
        moveChannelOptionFocus(event.key === 'ArrowDown' ? 1 : -1);
        return;
      }

      if (isChannelSelectOpen() && (event.key === 'Home' || event.key === 'End')) {
        event.preventDefault();
        const options = channelSelectMenu.querySelectorAll('[role="option"]');
        options[event.key === 'Home' ? 0 : options.length - 1]?.focus();
      }
    });

    document.addEventListener('click', () => {
      if (isChannelSelectOpen()) closeChannelSelect();
    });

    window.addEventListener('blur', () => {
      if (isChannelSelectOpen()) closeChannelSelect();
    });
  }

  function cancelStateRequest() {
    stateRequest?.abort();
    stateRequest = null;
    isFetchingState = false;
    syncRequestedWhileFetching = false;
    pendingInitialRevision = null;
  }

  // Fetch Channel State and Synchronize
  async function syncWithChannel(showInterface = false) {
    if (pageInactive || !currentChannelId) return;
    if (deferLiveUpdate()) return;
    if (isFetchingState) {
      syncRequestedWhileFetching = true;
      return;
    }
    isFetchingState = true;
    const requestedChannelId = Number(currentChannelId);
    const controller = new AbortController();
    stateRequest = controller;
    const timeout = setTimeout(() => controller.abort(), CONTROL_REQUEST_TIMEOUT_MS);
    let transientFailure = true;

    try {
      const sent = performance.now();
      const warm = confirmedSourceChannelId !== requestedChannelId;
      const response = await fetch(`/api/channels/${requestedChannelId}/now-playing?warm=${warm}`, { cache: 'no-store', signal: controller.signal });

      // The selected channel may have changed while this request was in flight
      // (especially after a realtime access revocation). Never let a stale
      // response restore playback for a channel the account has just lost.
      if (controller.signal.aborted || stateRequest !== controller || requestedChannelId !== Number(currentChannelId)) {
        return;
      }

      if (response.status === 401) {
        invalidateStateCache();
        stopVideoSource();
        window.location.href = '/login';
        return;
      }

      if (response.status === 403) {
        clearPause();
        stopVideoSource();
        // Preferences may have changed in another tab/session. Rebuild the
        // selector from the server-authoritative visible channel list instead
        // of leaving a stale forbidden channel selected.
        isFetchingState = false;
        await refreshPlayerChannels();
        return;
      }

      if (deferLiveUpdate()) return;

      if (response.status === 404) {
        invalidateStateCache();
        stopVideoSource();
        setEmptyStateMode('no-signal');
        emptyState.classList.remove('hidden');
        osdOverlay.classList.remove('hidden');
        isFetchingState = false;

        // Auto poll until watcher detects files
        clearTimeout(emptyStatePollTimer);
        emptyStatePollTimer = setTimeout(syncWithChannel, CONTROL_RETRY_MS);
        return;
      }

      if (!response.ok) {
        transientFailure = isTransientControlStatus(response.status);
        throw new Error(`HTTP ${response.status}`);
      }

      const state = await response.json();
      if (controller.signal.aborted || stateRequest !== controller || requestedChannelId !== Number(currentChannelId)) {
        return;
      }
      if (deferLiveUpdate()) return;
      if (!state?.episode?.stream_url || !Number.isFinite(state.current_time) ||
          !Number.isFinite(state.duration) || !Number.isFinite(state.remaining_time)) {
        throw new Error('Incomplete channel state');
      }
      channelRevision = response.headers.get('X-Channel-Revision');
      if (pendingInitialRevision !== null && pendingInitialRevision !== channelRevision) {
        syncRequestedWhileFetching = true;
      }
      pendingInitialRevision = null;
      // Limit the correction on slow devices where decoding JSON or waiting for
      // the server can account for most of the apparent round trip.
      const elapsed = (performance.now() - sent) / 1000;
      const [before, after] = (response.headers.get('X-State-Timing') || '0,0').split(',').map(Number);
      const compensation = Number.isFinite(before + after) && before >= 0 && after >= 0
        ? Math.min(elapsed, after + Math.min(0.25, Math.max(0, elapsed - before - after) / 2))
        : 0;
      state.current_time = Math.min(state.duration, state.current_time + compensation);
      state.remaining_time = Math.max(0, state.remaining_time - compensation);
      transientFailure = false;
      clearTimeout(emptyStatePollTimer);
      clearTimeout(controlFailureTimer);
      controlFailureTimer = null;
      stateCache.put(requestedChannelId, state);
      markSwitch('stateReceived');
      emptyState.classList.add('hidden');

      const ep = state.episode;
      const episodeChanged = currentMediaItemId !== ep.id;
      const broadcastRestarted = !episodeChanged && currentBroadcastStartedAt !== state.started_at;
      currentMediaItemId = ep.id;
      confirmedSourceChannelId = requestedChannelId;
      video.dataset.playbackChannel = String(requestedChannelId);
      currentBroadcastStartedAt = state.started_at;
      serverTotalDuration = state.duration;
      initialServerOffset = state.current_time;
      clientFetchTimestamp = performance.now();

      programDisplay = state;
      renderProgram();

      // Schedule next episode transition when remaining time expires
      clearTimeout(nextMediaItemTimer);
      const remainingMs = Math.max(1000, state.remaining_time * 1000 + 400);
      nextMediaItemTimer = setTimeout(syncWithChannel, remainingMs);

      // Handle video source loading or seeking
      const shouldResume = resumePending;
      resumePending = false;
      if (episodeChanged || (shouldResume && video.readyState < 1)) {
        startVideoSource(ep);
      } else if ((shouldResume || broadcastRestarted) && video.readyState >= 1) {
        // A channel can start a new airing of the same file, including after a skip.
        seekToLivePosition(getExpectedServerOffset());
        playLiveSource(sourceEpoch);
      } else {
        applyDriftCorrection(getExpectedServerOffset());
      }

      if (showInterface) {
        showOSD();
      }
    } catch (err) {
      if (stateRequest === controller && !deferLiveUpdate()) {
        if (!transientFailure || !preserveSourceDuringControlRetry()) {
          stopVideoSource();
          invalidateStateCache();
        }
        clearTimeout(emptyStatePollTimer);
        emptyStatePollTimer = setTimeout(syncWithChannel, CONTROL_RETRY_MS);
        if (err.name !== 'AbortError') console.error('Channel synchronization error:', err);
      }
    } finally {
      clearTimeout(timeout);
      if (stateRequest !== controller) return;
      stateRequest = null;
      isFetchingState = false;
      if (syncRequestedWhileFetching) {
        syncRequestedWhileFetching = false;
        // Run after the current promise unwinds so an event received during a
        // fetch cannot be lost. Administrative skips therefore always win.
        setTimeout(syncWithChannel, 0);
      }
    }
  }

  // Listen for server-side channel transitions (including administrator skips).
  function connectChannelEvents() {
    if (channelEventSource && subscribedChannel === currentChannelId &&
        channelEventSource.readyState !== EventSource.CLOSED) return;
    if (channelEventSource) {
      channelEventSource.close();
      channelEventSource = null;
    }

    if (typeof EventSource === 'undefined' || !currentChannelId) {
      return;
    }

    const source = new EventSource(`/api/channels/${currentChannelId}/events`);
    channelEventSource = source;

    subscribedChannel = currentChannelId;
    let first = true;
    source.addEventListener('channel-update', ({ data }) => {
      if (channelEventSource !== source || pageInactive) return;
      // Only coalesce the subscription handshake. A reconnect always verifies
      // the broadcast, even after a server restart with a reused revision.
      if (first) {
        first = false;
        if (data === channelRevision) return;
        if (isFetchingState) {
          pendingInitialRevision = data;
          return;
        }
      }
      syncWithChannel();
    });

    source.onerror = () => {
      // EventSource reconnects automatically. The regular health sync below is
      // retained as a fallback in case a proxy/server does not support SSE.
      console.warn('Channel event stream disconnected; waiting for reconnect.');
    };
  }

  async function refreshUnlockedViewerPreferences() {
    if (!preferencesPassword || preferencesUpdatePending) {
      return;
    }
    const revision = preferencesRevision;

    try {
      const response = await fetch('/api/auth/preferences', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: preferencesPassword }),
        cache: 'no-store',
      });
      const data = await readJsonResponse(response);
      if (revision !== preferencesRevision) return;
      if (response.status === 401) {
        lockChannelPreferences();
        setSettingsMessage(channelSettingsUnlockMessage, { key: "player.verify_your_password_again" });
        settingsChannelPassword?.focus();
        return;
      }
      if (response.ok) {
        renderViewerPreferences(data);
      }
    } catch (err) {
      console.warn('Could not refresh unlocked viewer preferences:', err);
    }
  }

  async function handleRealtimeAccessUpdate(accessChanged = false) {
    if (pageInactive) return;
    if (accessChanged) accessVerificationPending = true;
    invalidateStateCache();
    // Coalesce bursts (for example an admin changing membership and grants in the
    // same save) so the player never runs overlapping selector/state rebuilds.
    if (accessRefreshInFlight) {
      accessRefreshQueued = true;
      return;
    }

    accessRefreshInFlight = true;
    try {
      do {
        accessRefreshQueued = false;
        const verifyAccess = accessVerificationPending;
        accessVerificationPending = false;
        await refreshPlayerChannels(false, verifyAccess);
        await refreshUnlockedViewerPreferences();
      } while (!pageInactive && accessRefreshQueued);
    } finally {
      accessRefreshInFlight = false;
    }
  }

  function connectAccessEvents() {
    if (accessEventSource) {
      accessEventSource.close();
      accessEventSource = null;
    }

    if (typeof EventSource === 'undefined') return;

    const source = new EventSource('/api/auth/access-events');
    accessEventSource = source;

    let first = true;
    source.addEventListener('access-update', ({ data }) => {
      if (accessEventSource !== source || pageInactive) return;
      if (first) {
        first = false;
        try {
          const notice = JSON.parse(data);
          if (notice.initial && accessRevision && notice.revision === accessRevision) return;
        } catch { /* Verify malformed notifications against the API. */ }
      }
      handleRealtimeAccessUpdate(true);
    });

    source.addEventListener('session-invalid', () => {
      source.close();
      if (channelEventSource) channelEventSource.close();
      if (catalogEventSource) catalogEventSource.close();
      suspendPlayer();
      window.location.href = '/login';
    });

    source.onerror = () => {
      // EventSource reconnects automatically. The server emits the current access
      // revision immediately after every reconnect, so missed permission changes
      // are recovered without waiting for the 30-second playback health check.
      console.warn('Account access event stream disconnected; waiting for reconnect.');
    };
  }

  function connectCatalogEvents() {
    if (catalogEventSource) catalogEventSource.close();
    if (typeof EventSource === 'undefined') return;

    catalogEventSource = new EventSource('/api/channels/catalog-events');
    window.dispatchEvent(new CustomEvent('simplitv:catalog-source', { detail: catalogEventSource }));
    const source = catalogEventSource;
    let first = true;
    source.addEventListener('catalog-update', ({ data }) => {
      if (source !== catalogEventSource || pageInactive) return;
      if (first) {
        first = false;
        if (catalogRevision !== null && data === catalogRevision) return;
      }
      handleRealtimeAccessUpdate();
    });
    catalogEventSource.onerror = () => {
      // Reconnection is automatic and starts with the current revision.
      console.warn('Library catalog event stream disconnected; waiting for reconnect.');
    };
  }

  function bufferedSecondsAhead(ranges, position) {
    for (let i = 0; i < ranges.length; i++) {
      if (ranges.start(i) <= position && position < ranges.end(i)) {
        return ranges.end(i) - position;
      }
    }
    return 0;
  }

  function applyDriftCorrection(expectedTime, recovering = false) {
    if (userPaused || video.seeking || video.ended || video.readyState < 2) return;
    const diff = expectedTime - video.currentTime;
    const absDiff = Math.abs(diff);
    if (absDiff <= 3) recoveringLivePosition = false;
    else if (recovering) recoveringLivePosition = true;
    let rate = 1;

    if (absDiff >= 2) {
      const ranges = video.buffered;
      const playbackBuffer = bufferedSecondsAhead(ranges, video.currentTime);
      const needsSeek = absDiff > 8 || recoveringLivePosition;
      if (needsSeek && performance.now() - lastDriftSeekAt >= DRIFT_SEEK_COOLDOWN_MS) {
        const liveBuffer = bufferedSecondsAhead(ranges, expectedTime);
        // A large delay may need a fresh Range request after playback stabilizes.
        const canLeaveBuffer = absDiff > DRIFT_HARD_LIMIT_SECONDS && playbackBuffer >= DRIFT_BUFFER_SECONDS;
        if (liveBuffer >= DRIFT_SEEK_BUFFER_SECONDS || canLeaveBuffer) {
          lastDriftSeekAt = performance.now();
          seekToLivePosition(expectedTime);
          return;
        }
      }
      if (playbackBuffer >= DRIFT_BUFFER_SECONDS) {
        rate = diff > 0 ? 1.06 : 0.94;
      }
    }
    if (video.playbackRate !== rate) video.playbackRate = rate;
  }

  function updateTimeLabel(element, seconds) {
    const text = formatTime(seconds);
    if (element.textContent !== text) element.textContent = text;
  }

  function paintProgress() {
    if (document.hidden || osdOverlay.classList.contains('hidden')) return;
    const current = video.currentTime;
    const duration = serverTotalDuration || video.duration || 1;

    const pct = (current / duration) * 100;
    progressBar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    updateTimeLabel(timeCurrent, current);
    updateTimeLabel(timeDuration, duration);

    const remaining = Math.max(0, duration - current);
    updateTimeLabel(timeRemaining, remaining);
  }

  video.addEventListener('timeupdate', () => {
    if (userPaused) return;
    paintProgress();
    applyDriftCorrection(getExpectedServerOffset());
  });

  // When episode naturally ends
  video.addEventListener('ended', () => {
    syncWithChannel();
  });

  // After buffering or stall, resynchronize to live broadcast position
  video.addEventListener('playing', () => {
    if (userPaused || pageInactive || resumePending) {
      video.pause();
      return;
    }
    clearPausedFeedback();
    markSwitch('playing');
    warmNeighbors();
    applyDriftCorrection(getExpectedServerOffset(), true);
  });

  function isViewerSettingsOpen() {
    return Boolean(viewerSettings?.open);
  }

  function setSettingsMessage(element, message = '', type = 'error') {
    if (!element) return;
    language.show(element, message);
    element.classList.toggle('success', Boolean(message) && type === 'success');
  }

  function getPwaInstallState() {
    const api = window.SimpliTVPWA;
    if (api && typeof api.getState === 'function') return api.getState();

    const standalone = Boolean(
      (typeof window.matchMedia === 'function' && window.matchMedia('(display-mode: standalone)').matches) ||
      window.navigator?.standalone === true
    );

    return {
      secureContext: Boolean(window.isSecureContext),
      serviceWorkerSupported: 'serviceWorker' in navigator,
      standalone,
      canPromptInstall: false,
      platform: 'desktop',
    };
  }

  function pwaInstallHelpText(state) {
    if (state.standalone) {
      return t("player.simplitv_is_already_running_as_an_app");
    }
    if (!state.secureContext) {
      return t("player.this_connection_uses_http_open_simplitv_over");
    }
    if (!state.serviceWorkerSupported) {
      return t("player.this_browser_cannot_install_simplitv_as_an");
    }
    if (state.platform === 'ios') {
      return t("player.on_iphone_or_ipad_open_the_browser");
    }
    if (state.canPromptInstall) {
      return t("player.select_install_simplitv_to_open_the_browser");
    }
    return t("player.look_for_install_simplitv_install_app_or");
  }

  function setPwaInstallHelpVisible(visible) {
    if (!pwaInstallHelp || !btnPwaInstallInfo) return;
    const state = getPwaInstallState();
    pwaInstallHelp.textContent = pwaInstallHelpText(state);
    pwaInstallHelp.classList.toggle('hidden', !visible);
    btnPwaInstallInfo.setAttribute('aria-expanded', String(Boolean(visible)));
  }

  function refreshPwaInstallUI() {
    if (!pwaInstallState || !btnInstallPwa) return;
    const state = getPwaInstallState();

    pwaInstallState.classList.remove('ready', 'warning');
    btnInstallPwa.disabled = false;

    if (state.standalone) {
      language.text(pwaInstallState, "player.installed");
      pwaInstallState.classList.add('ready');
      language.text(btnInstallPwa, "player.installed");
      btnInstallPwa.disabled = true;
    } else if (!state.secureContext) {
      language.text(pwaInstallState, "player.https_required");
      pwaInstallState.classList.add('warning');
      language.text(btnInstallPwa, "player.install_simplitv");
      btnInstallPwa.disabled = true;
    } else if (!state.serviceWorkerSupported) {
      language.text(pwaInstallState, "player.unsupported");
      pwaInstallState.classList.add('warning');
      language.text(btnInstallPwa, "player.install_simplitv");
      btnInstallPwa.disabled = true;
    } else if (state.canPromptInstall) {
      language.text(pwaInstallState, "player.available");
      pwaInstallState.classList.add('ready');
      language.text(btnInstallPwa, "player.install_simplitv");
    } else {
      language.text(pwaInstallState, "player.from_browser");
      language.text(btnInstallPwa, "player.how_to_install");
    }

    if (pwaInstallHelp && !pwaInstallHelp.classList.contains('hidden')) {
      pwaInstallHelp.textContent = pwaInstallHelpText(state);
    }
  }

  function lockChannelPreferences() {
    preferencesRevision++;
    preferencesPassword = null;
    viewerPreferences = null;
    if (settingsChannelPassword) settingsChannelPassword.value = '';
    if (formUnlockChannelSettings) formUnlockChannelSettings.classList.remove('hidden');
    if (channelSettingsContent) channelSettingsContent.classList.add('hidden');
    if (blockedChannelsList) blockedChannelsList.innerHTML = '';
    if (formUnlockChannelSettings) {
      clear(formUnlockChannelSettings);
      pending(formUnlockChannelSettings.querySelector('[type="submit"]'), channelSettingsUnlockProgress);
    }
    setSettingsMessage(channelSettingsUnlockMessage);
    setSettingsMessage(channelSettingsMessage);
    setSettingsMessage(channelSettingsProgress);
  }

  function openViewerSettings() {
    if (!viewerSettings || viewerSettings.open) return;
    settingsRevision++;
    clearTimeout(osdTimer);
    if (settingsUsername && currentUser) settingsUsername.value = currentUser.username || '';
    if (settingsCurrentPassword) settingsCurrentPassword.value = '';
    if (settingsNewPassword) settingsNewPassword.value = '';
    if (settingsConfirmPassword) settingsConfirmPassword.value = '';
    clear(formProfileSettings);
    setSettingsMessage(profileSettingsMessage);
    pending(formProfileSettings.querySelector('[type="submit"]'), profileSettingsProgress);
    lockChannelPreferences();
    setPwaInstallHelpVisible(false);
    refreshPwaInstallUI();
    viewerSettings.querySelector('.viewer-settings-scroll').scrollTop = 0;
    viewerSettings.showModal();
    document.getElementById('viewer-settings-title').focus();
    document.body.style.cursor = 'default';
  }

  function closeViewerSettings() {
    if (!isViewerSettingsOpen()) return;
    viewerSettings.close();
    settingsRevision++;
    formProfileSettings?.reset();
    lockChannelPreferences();
    showOSD();
    btnAccount?.focus({ preventScroll: true });
  }

  async function readJsonResponse(response) {
    try {
      return await response.json();
    } catch {
      return {};
    }
  }

  function renderViewerPreferences(data) {
    if (!data) return;
    viewerPreferences = data;
    if (!blockedChannelsList || !btnSensitiveToggle) return;
    const focusedId = blockedChannelsList.contains(document.activeElement)
      ? document.activeElement.dataset.channelId : null;

    const channels = Array.isArray(data.channels) ? data.channels : [];
    if (!channels.length) {
      blockedChannelsList.innerHTML = `<div class="blocked-channels-empty">${language.fragment("player.no_channels_available_in_this_view")}</div>`;
    } else {
      blockedChannelsList.innerHTML = '';
      channels.forEach((channel) => {
        const row = document.createElement('label');
        row.className = 'blocked-channel-row';

        const name = document.createElement('span');
        name.className = 'blocked-channel-name';
        name.textContent = channel.name;

        const control = document.createElement('span');
        control.className = 'blocked-channel-control';
        const text = document.createElement('span');
        language.text(text, "player.block");
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.className = 'blocked-channel-checkbox';
        checkbox.dataset.channelId = String(channel.id);
        checkbox.checked = Boolean(channel.blocked);
        checkbox.addEventListener('change', saveBlockedChannels);

        control.appendChild(text);
        control.appendChild(checkbox);
        row.appendChild(name);
        row.appendChild(control);
        blockedChannelsList.appendChild(row);
      });
    }

    const sensitiveEnabled = Boolean(data.sensitive_content_enabled);
    btnSensitiveToggle.classList.toggle('active', sensitiveEnabled);
    btnSensitiveToggle.setAttribute('aria-pressed', String(sensitiveEnabled));
    if (focusedId) {
      (blockedChannelsList.querySelector(`[data-channel-id="${Number(focusedId)}"]`) ||
        document.getElementById('channel-settings-title')).focus({ preventScroll: true });
    }
  }

  async function updateViewerPreferences(patch, control) {
    if (!preferencesPassword || preferencesUpdatePending) return;
    const revision = ++preferencesRevision;
    preferencesUpdatePending = true;
    setSettingsMessage(channelSettingsMessage);
    setSettingsMessage(channelSettingsProgress, { key: "player.saving_preferences" });

    const controls = blockedChannelsList
      ? blockedChannelsList.querySelectorAll('input, button')
      : [];
    controls.forEach((control) => { control.disabled = true; });
    if (btnSensitiveToggle) btnSensitiveToggle.disabled = true;
    let savedPreferences;

    try {
      const response = await fetch('/api/auth/preferences', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: preferencesPassword, ...patch }),
      });
      const data = await readJsonResponse(response);
      if (!response.ok) {
        if (revision !== preferencesRevision) return;
        if (response.status === 401) {
          lockChannelPreferences();
          setSettingsMessage(channelSettingsUnlockMessage, language.reply(data, "player.verify_your_password_again"));
          settingsChannelPassword?.focus();
          return;
        }
        throw new Error(data.detail || t("player.could_not_save_preferences"));
      }

      savedPreferences = data;
      await refreshPlayerChannels();
    } catch (err) {
      if (savedPreferences) {
        console.warn('Could not refresh player after saving preferences:', err);
      } else if (revision === preferencesRevision) {
        renderViewerPreferences(viewerPreferences);
        setSettingsMessage(channelSettingsMessage, err.message || { key: "player.could_not_save_preferences" });
      }
    } finally {
      preferencesUpdatePending = false;
      if (revision === preferencesRevision && savedPreferences) {
        renderViewerPreferences(savedPreferences);
        setSettingsMessage(channelSettingsMessage, { key: "player.preferences_updated" }, 'success');
      }
      if (blockedChannelsList) {
        blockedChannelsList.querySelectorAll('input, button').forEach((control) => {
          control.disabled = false;
        });
      }
      if (btnSensitiveToggle) btnSensitiveToggle.disabled = false;
      if (revision === preferencesRevision) {
        setSettingsMessage(channelSettingsProgress);
        if (document.activeElement === document.body || document.activeElement === viewerSettings) {
          const nextControl = control.dataset.channelId
            ? blockedChannelsList.querySelector(`[data-channel-id="${Number(control.dataset.channelId)}"]`)
            : btnSensitiveToggle;
          (nextControl || document.getElementById('channel-settings-title')).focus({ preventScroll: true });
        }
      }
    }
  }

  async function saveBlockedChannels(event) {
    if (!blockedChannelsList) return;
    const blockedIds = Array.from(
      blockedChannelsList.querySelectorAll('.blocked-channel-checkbox:checked')
    ).map((input) => Number(input.dataset.channelId));
    await updateViewerPreferences({ blocked_channel_ids: blockedIds }, event.currentTarget);
  }

  if (formProfileSettings) {
    settingsNewPassword.addEventListener('input', () => field(settingsConfirmPassword));
    formProfileSettings.addEventListener('submit', async (e) => {
      e.preventDefault();
      const submitButton = formProfileSettings.querySelector('[type="submit"]');
      if (submitButton.getAttribute('aria-disabled') === 'true') return;
      const revision = settingsRevision;
      const submitFocus = document.activeElement;
      setSettingsMessage(profileSettingsMessage);
      clear(formProfileSettings);

      const username = settingsUsername.value.trim();
      const currentPassword = settingsCurrentPassword.value;
      const newPassword = settingsNewPassword.value;
      const confirmPassword = settingsConfirmPassword.value;

      if (username.length < 3) {
        field(settingsUsername, { key: "player.username_must_be_at_least_3_characters" });
        settingsUsername.focus();
        return;
      }
      if (newPassword !== confirmPassword) {
        field(settingsConfirmPassword, { key: "setup.the_new_passwords_do_not_match" });
        settingsConfirmPassword.focus();
        return;
      }
      pending(submitButton, profileSettingsProgress, { key: "player.saving_changes" });
      try {
        const response = await fetch('/api/auth/me', {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            current_password: currentPassword,
            username,
            new_password: newPassword || null,
          }),
        });
        const data = await readJsonResponse(response);
        if (!response.ok) {
          if (revision !== settingsRevision) return;
          const message = language.reply(data, 'player.could_not_update_the_account');
          const invalidField = response.status === 409 ? settingsUsername
            : response.status === 400 && newPassword ? settingsNewPassword
            : response.status === 401 && data.code === "auth.invalid_current_password" ? settingsCurrentPassword
            : null;
          if (invalidField) {
            field(invalidField, message);
            if (document.activeElement === submitFocus) invalidField.focus();
          } else {
            setSettingsMessage(profileSettingsMessage, message);
          }
          return;
        }

        currentUser = data;
        if (newPassword) lockChannelPreferences();
        if (revision !== settingsRevision) return;
        settingsUsername.value = data.username;
        settingsCurrentPassword.value = '';
        settingsNewPassword.value = '';
        settingsConfirmPassword.value = '';
        setSettingsMessage(profileSettingsMessage, { key: "player.account_updated" }, 'success');
      } catch (err) {
        if (revision === settingsRevision) {
          setSettingsMessage(profileSettingsMessage, { key: "player.connection_error_while_updating_the_account" });
        }
      } finally {
        if (revision === settingsRevision) pending(submitButton, profileSettingsProgress);
      }
    });
  }

  if (formUnlockChannelSettings) {
    formUnlockChannelSettings.addEventListener('submit', async (e) => {
      e.preventDefault();
      const submitButton = formUnlockChannelSettings.querySelector('[type="submit"]');
      if (submitButton.getAttribute('aria-disabled') === 'true') return;
      const revision = ++preferencesRevision;
      clear(formUnlockChannelSettings);
      setSettingsMessage(channelSettingsUnlockMessage);
      const password = settingsChannelPassword.value;
      const submitFocus = document.activeElement;
      pending(submitButton, channelSettingsUnlockProgress, { key: "player.verifying_password" });

      try {
        const response = await fetch('/api/auth/preferences', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ current_password: password }),
        });
        const data = await readJsonResponse(response);
        if (revision !== preferencesRevision) return;
        if (!response.ok) {
          const message = language.reply(data, 'player.could_not_open_preferences');
          if (response.status === 401 && data.code === "auth.invalid_current_password") {
            field(settingsChannelPassword, message);
            if (document.activeElement === submitFocus) settingsChannelPassword.focus();
          } else {
            setSettingsMessage(channelSettingsUnlockMessage, message);
          }
          return;
        }

        preferencesPassword = password;
        settingsChannelPassword.value = '';
        const restoreFocus = formUnlockChannelSettings.contains(document.activeElement);
        formUnlockChannelSettings.classList.add('hidden');
        channelSettingsContent.classList.remove('hidden');
        renderViewerPreferences(data);
        if (restoreFocus) document.getElementById('channel-settings-title').focus();
      } catch (err) {
        if (revision === preferencesRevision) {
          setSettingsMessage(channelSettingsUnlockMessage, { key: "player.connection_error_while_verifying_the_password" });
        }
      } finally {
        if (revision === preferencesRevision) pending(submitButton, channelSettingsUnlockProgress);
      }
    });
  }

  if (btnSensitiveToggle) {
    btnSensitiveToggle.addEventListener('click', async () => {
      const nextValue = !Boolean(viewerPreferences?.sensitive_content_enabled);
      await updateViewerPreferences({ sensitive_content_enabled: nextValue }, btnSensitiveToggle);
    });
  }

  if (btnInstallPwa) {
    btnInstallPwa.addEventListener('click', async () => {
      const state = getPwaInstallState();
      const api = window.SimpliTVPWA;

      if (!state.canPromptInstall || !api || typeof api.promptInstall !== 'function') {
        setPwaInstallHelpVisible(true);
        return;
      }

      btnInstallPwa.disabled = true;
      try {
        const result = await api.promptInstall();
        if (result?.status === 'manual' || result?.status === 'unavailable') {
          setPwaInstallHelpVisible(true);
        }
      } finally {
        refreshPwaInstallUI();
      }
    });
  }

  if (btnPwaInstallInfo) {
    btnPwaInstallInfo.addEventListener('click', () => {
      const visible = pwaInstallHelp && !pwaInstallHelp.classList.contains('hidden');
      setPwaInstallHelpVisible(!visible);
    });
  }

  window.addEventListener('simplitv:pwa-statechange', refreshPwaInstallUI);
  window.addEventListener('simplitv:language-changed', () => {
    renderProgram();
    refreshPwaInstallUI();
  });

  if (btnCloseSettings) btnCloseSettings.addEventListener('click', closeViewerSettings);
  if (viewerSettings) {
    let pressedBackdrop = false;
    viewerSettings.addEventListener('pointerdown', (event) => {
      pressedBackdrop = event.target === viewerSettings;
    });
    viewerSettings.addEventListener('click', (e) => {
      if (pressedBackdrop && e.target === viewerSettings) closeViewerSettings();
    });
    viewerSettings.addEventListener('cancel', (event) => {
      event.preventDefault();
      closeViewerSettings();
    });
    viewerSettings.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        closeViewerSettings();
        return;
      }
      if (event.key !== 'Tab') return;
      const controls = [...viewerSettings.querySelectorAll('button, input, summary')]
        .filter(control => !control.disabled && control.getClientRects().length);
      const current = controls.indexOf(document.activeElement);
      if (event.shiftKey ? current <= 0 : current === controls.length - 1) {
        event.preventDefault();
        (event.shiftKey ? controls.at(-1) : controls[0])?.focus();
      }
    });
  }
  if (settingsLogout) {
    settingsLogout.addEventListener('click', async () => {
      await fetch('/api/auth/logout', { method: 'POST' });
      window.location.href = '/login';
    });
  }

  // Unmute Handler
  function handleUnmute() {
    setMuted(false, true);
  }

  unmuteBtn.addEventListener('click', handleUnmute);
  document.addEventListener('click', (e) => {
    if (isViewerSettingsOpen()) return;
    if (video.muted && !unmuteBanner.classList.contains('hidden')) {
      handleUnmute();
    }
  });

  // Fullscreen + automatic landscape orientation on mobile/tablet.
  // Screen Orientation API support depends on the browser; failures are
  // intentionally non-fatal so fullscreen continues to work everywhere.
  function isMobileFullscreenDevice() {
    return navigator.maxTouchPoints > 0 ||
      (window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
  }

  async function lockLandscapeOrientation() {
    if (!isMobileFullscreenDevice()) return false;

    try {
      if (screen.orientation && typeof screen.orientation.lock === 'function') {
        await screen.orientation.lock('landscape');
        return true;
      }

      // Legacy Android/Windows implementations.
      const legacyLock = screen.lockOrientation ||
        screen.mozLockOrientation ||
        screen.msLockOrientation;
      if (typeof legacyLock === 'function') {
        return Boolean(legacyLock.call(screen, 'landscape'));
      }
    } catch (err) {
      // Safari/iOS and some embedded browsers reject orientation locking.
      console.debug('Landscape orientation lock is not available:', err);
    }

    return false;
  }

  function unlockFullscreenOrientation() {
    if (!isMobileFullscreenDevice()) return;

    try {
      if (screen.orientation && typeof screen.orientation.unlock === 'function') {
        screen.orientation.unlock();
        return;
      }

      const legacyUnlock = screen.unlockOrientation ||
        screen.mozUnlockOrientation ||
        screen.msUnlockOrientation;
      if (typeof legacyUnlock === 'function') {
        legacyUnlock.call(screen);
      }
    } catch (err) {
      console.debug('Orientation unlock is not available:', err);
    }
  }

  async function enterAppFullscreen() {
    const target = document.documentElement;

    if (target.requestFullscreen) {
      try {
        await target.requestFullscreen();
        await lockLandscapeOrientation();
        return;
      } catch (err) {
        console.error('Error enabling fullscreen:', err);
      }
    }

    // iPhone/iPad fallback: use Safari's native video fullscreen when the
    // page Fullscreen API is unavailable or denied. Orientation locking is
    // controlled by iOS in this mode, but playback still enters fullscreen.
    if (typeof video.webkitEnterFullscreen === 'function') {
      try {
        video.webkitEnterFullscreen();
        await lockLandscapeOrientation();
        return;
      } catch (err) {
        console.error('Error enabling native video fullscreen:', err);
      }
    }

    if (typeof video.webkitRequestFullscreen === 'function') {
      try {
        video.webkitRequestFullscreen();
        await lockLandscapeOrientation();
      } catch (err) {
        console.error('Error enabling WebKit fullscreen:', err);
      }
    }
  }

  async function exitAppFullscreen() {
    unlockFullscreenOrientation();

    if (document.fullscreenElement && document.exitFullscreen) {
      try {
        await document.exitFullscreen();
        return;
      } catch (err) {
        console.error('Error exiting fullscreen:', err);
      }
    }

    if (video.webkitDisplayingFullscreen && typeof video.webkitExitFullscreen === 'function') {
      try {
        video.webkitExitFullscreen();
      } catch (err) {
        console.error('Error exiting native video fullscreen:', err);
      }
    }
  }

  function toggleFullscreen() {
    const isNativeVideoFullscreen = Boolean(video.webkitDisplayingFullscreen);
    if (!document.fullscreenElement && !isNativeVideoFullscreen) {
      enterAppFullscreen();
    } else {
      exitAppFullscreen();
    }
  }

  // Lock only after fullscreen is active: Chromium requires this ordering.
  document.addEventListener('fullscreenchange', () => {
    if (document.fullscreenElement) {
      lockLandscapeOrientation();
    } else {
      unlockFullscreenOrientation();
    }
  });

  // Safari native video fullscreen lifecycle.
  video.addEventListener('webkitbeginfullscreen', lockLandscapeOrientation);
  video.addEventListener('webkitendfullscreen', unlockFullscreenOrientation);

  btnFullscreen.addEventListener('click', toggleFullscreen);
  if (btnPlaybackToggle) {
    btnPlaybackToggle.addEventListener('click', (event) => {
      event.stopPropagation();
      togglePlayback();
    });
  }
  btnMute.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleMute();
    showOSD();
  });
  if (volumeSlider) {
    volumeSlider.addEventListener('input', (e) => {
      e.stopPropagation();
      setVolume(Number(e.target.value) / 100, true);
      showOSD();
    });
    volumeSlider.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        e.preventDefault();
        changeVolume(e.key === 'ArrowUp' ? 1 : -1);
        showOSD();
      }
    });
    volumeSlider.addEventListener('wheel', (e) => {
      if (e.deltaY === 0) return;
      e.preventDefault();
      e.stopPropagation();
      changeVolume(e.deltaY < 0 ? 1 : -1);
      showOSD();
    }, { passive: false });
    volumeSlider.addEventListener('click', (e) => e.stopPropagation());
  }
  btnChannelPrev.addEventListener('click', (e) => {
    e.stopPropagation();
    changeChannel(-1);
    showOSD();
  });
  btnChannelNext.addEventListener('click', (e) => {
    e.stopPropagation();
    changeChannel(1);
    showOSD();
  });

  updateMuteButton();
  updatePlaybackButton();

  // Sync button in OSD
  btnSync.addEventListener('click', () => {
    resumeLive();
  });

  if (btnAccount) {
    btnAccount.addEventListener('click', (e) => {
      e.stopPropagation();
      openViewerSettings();
    });
  }

  // Mouse activity shows OSD
  window.addEventListener('mousemove', showOSD);
  window.addEventListener('touchstart', showOSD);

// Keyboard Shortcuts
window.addEventListener('keydown', (e) => {

  if (isViewerSettingsOpen()) {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeViewerSettings();
    }
    return;
  }

  // Evitar que los atajos funcionen mientras se escribe
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') {
    return;
  }

  switch (e.key.toLowerCase()) {

    case '1':
      changeChannel(-1);
      showOSD();
      break;

    case '2':
      changeChannel(1);
      showOSD();
      break;

    case 'arrowleft':
      changeChannel(-1);
      showOSD();
      break;

    case 'arrowright':
      changeChannel(1);
      showOSD();
      break;

    case 'arrowup':
      e.preventDefault();
      changeVolume(1);
      showOSD();
      break;

    case 'arrowdown':
      e.preventDefault();
      changeVolume(-1);
      showOSD();
      break;

    case 'f':
      toggleFullscreen();
      break;

    case 'm':
      toggleMute();
      showOSD();
      break;

    case ' ':
      e.preventDefault();
      if (e.repeat || !currentChannelId) break;
      togglePlayback();
      break;

    case 's':
      resumeLive();
      break;

    case 'i':
      // Toggle OSD
      if (isChannelSelectOpen()) {
        closeChannelSelect();
        break;
      }
      osdOverlay.classList.toggle('hidden');
      paintProgress();
      break;
  }
});

  // Periodic health/sync check (every 30 seconds)
  periodicSyncTimer = setInterval(() => {
    if (!document.hidden && !video.paused) {
      // Fallback health check. Normally channel changes arrive instantly by SSE,
      // but this also recovers clients behind proxies that interrupt event streams.
      syncWithChannel();
    }
  }, 30000);

  function suspendPlayer() {
    pageInactive = true;
    pageGeneration++;
    channelListRequest?.abort();
    accessRevision = catalogRevision = null;
    cancelStateRequest();
    clearTimeout(nextMediaItemTimer);
    clearTimeout(emptyStatePollTimer);
    clearTimeout(channelListRetryTimer);
    accessVerificationPending = false;
    invalidateStateCache();
    channelEventSource?.close();
    accessEventSource?.close();
    catalogEventSource?.close();
    clearPause();
    stopVideoSource();
  }

  async function bootPlayer() {
    const generation = pageGeneration;
    const authenticated = await checkAuth();
    if (generation !== pageGeneration || pageInactive) return;
    if (authenticated) {
      restoreAudioPreferences();
      const channels = await loadChannels();
      if (generation !== pageGeneration || pageInactive) return;
      if (channels === null) {
        retryChannelList(false);
      } else if (channels.length > 0 && currentChannelId) {
        connectChannelEvents();
        syncWithChannel();
      } else {
        setEmptyStateMode('no-channels');
        emptyState.classList.remove('hidden');
        osdOverlay.classList.remove('hidden');
      }
      connectAccessEvents();
      connectCatalogEvents();
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      warmRequest?.abort();
      clearTimeout(warmTimer);
    } else if (!pageInactive && !userPaused && currentChannelId) {
      syncWithChannel();
    }
  });
  window.addEventListener('pagehide', suspendPlayer);
  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) return;
    pageInactive = false;
    bootPlayer();
  });
  bootPlayer();
})();
