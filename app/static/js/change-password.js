(() => {
  'use strict';

  const language = window.SimpliTVLanguage;

  const form = document.getElementById('password-change-form');
  if (!form) return;
  const error = document.getElementById('password-change-error');
  const progress = document.getElementById('password-change-progress');
  const button = document.getElementById('btn-change-required-password');
  const setupCode = document.getElementById('setup-code');
  const newPassword = document.getElementById('new-password-required');
  const confirmation = document.getElementById('confirm-password-required');
  const { field, clear, pending } = window.SimpliTVFormFeedback;

  newPassword.addEventListener('input', () => field(confirmation));

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (button.getAttribute('aria-disabled') === 'true') return;
    error.textContent = '';
    clear(form);
    if (newPassword.value !== confirmation.value) {
      field(confirmation, { key: 'setup.the_new_passwords_do_not_match' });
      confirmation.focus();
      return;
    }
    const submitFocus = document.activeElement;
    pending(button, progress, { key: 'setup.saving_password' });
    try {
      const response = await fetch('/api/auth/change-default-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          setup_code: setupCode.value.trim(),
          new_password: newPassword.value,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const message = language.reply(data, 'setup.could_not_change_the_password');
        const invalidField = response.status === 400 ? newPassword
          : response.status === 401 ? setupCode
          : null;
        if (invalidField) {
          field(invalidField, message);
          if (document.activeElement === submitFocus) invalidField.focus();
        } else {
          language.show(error, message);
        }
        return;
      }
      window.location.href = data.role === 'admin' ? '/admin' : '/';
    } catch {
      language.text(error, "setup.could_not_connect_to_the_server");
    } finally {
      pending(button, progress);
    }
  });
})();
