(() => {
  'use strict';

  const language = window.SimpliTVLanguage;

  function safeInternalDestination(candidate, fallback) {
    if (!candidate || !candidate.startsWith('/') || candidate.startsWith('//')) {
      return fallback;
    }
    try {
      const resolved = new URL(candidate, window.location.origin);
      if (resolved.origin !== window.location.origin) return fallback;
      return `${resolved.pathname}${resolved.search}${resolved.hash}`;
    } catch {
      return fallback;
    }
  }

  const form = document.getElementById('login-form');
  if (!form) return;
  const error = document.getElementById('login-error');
  const progress = document.getElementById('login-progress');
  const button = document.getElementById('btn-submit');
  const { pending } = window.SimpliTVFormFeedback;

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (button.getAttribute('aria-disabled') === 'true') return;
    const username = document.getElementById('username').value.trim();
    const password = document.getElementById('password').value;

    language.show(error);
    pending(button, progress, { key: 'auth.verifying_credentials' });

    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ username, password }),
      });
      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        language.show(error, language.reply(data,
          res.status === 401 ? 'auth.incorrect_username_or_password' : 'auth.could_not_sign_in_try_again'));
        return;
      }

      if (data.must_change_password) {
        window.location.href = '/change-password';
        return;
      }

      const fallback = data.role === 'admin' ? '/admin' : '/';
      const candidate = new URLSearchParams(window.location.search).get('next');
      window.location.href = safeInternalDestination(candidate, fallback);
    } catch {
      language.text(error, "setup.could_not_connect_to_the_server");
    } finally {
      pending(button, progress);
    }
  });
})();
