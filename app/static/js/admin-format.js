window.SimpliTVAdminFormat = (() => {
  'use strict';
  const language = window.SimpliTVLanguage;
  const { t } = language;

  function formatTime(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value) || value < 0) return '00:00';

    const totalSecs = Math.floor(value);
    const hrs = Math.floor(totalSecs / 3600);
    const mins = Math.floor((totalSecs % 3600) / 60);
    const secs = totalSecs % 60;
    const pad = (n) => String(n).padStart(2, '0');

    if (hrs > 0) return `${hrs}:${pad(mins)}:${pad(secs)}`;
    return `${pad(mins)}:${pad(secs)}`;
  }

  function formatBytes(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) return '0 MB';

    const mb = value / (1024 * 1024);
    if (mb >= 1024) return `${language.number(mb / 1024, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} GB`;
    return `${language.number(mb, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} MB`;
  }

  function formatDate(isoStr) {
    if (!isoStr) return t("admin.never");

    const date = new Date(isoStr);
    if (Number.isNaN(date.getTime())) return String(isoStr);

    return date.toLocaleString(language.locale(), {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function dateMarkup(value) {
    return `<span data-admin-date="${escapeHtml(value || '')}">${escapeHtml(formatDate(value))}</span>`;
  }

  function formatEpisodeDescriptor(item, compact = false) {
    const episode = Number(item?.episode_number) || 0;
    const hasSeason = item?.season_number !== null
      && item?.season_number !== undefined
      && Number(item.season_number) > 0;
    if (!hasSeason) return compact ? `E${episode}` : t("admin.episode_episode", { episode: episode });
    return compact
      ? t("admin.s_season_e_episode", { season: Number(item.season_number), episode: episode })
      : t("admin.season_season_episode_episode", { season: Number(item.season_number), episode: episode });
  }

  function escapeHtml(value) {
    if (value === null || value === undefined) return '';

    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  return Object.freeze({ formatTime, formatBytes, formatDate, dateMarkup, formatEpisodeDescriptor, escapeHtml });
})();
