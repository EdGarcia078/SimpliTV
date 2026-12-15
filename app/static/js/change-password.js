(() => {
  'use strict';

  const form = document.getElementById('password-change-form');
  if (!form) return;
  const error = document.getElementById('password-change-error');
  const progress = document.getElementById('password-change-progress');
  const button = document.getElementById('btn-change-required-password');
  const currentPassword = document.getElementById('current-password');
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
      field(confirmation, 'Las nuevas contraseñas no coinciden.');
      confirmation.focus();
      return;
    }
    const submitFocus = document.activeElement;
    pending(button, progress, 'Guardando contraseña…');
    try {
      const response = await fetch('/api/auth/change-default-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          current_password: currentPassword.value,
          new_password: newPassword.value,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const message = typeof data.detail === 'string' ? data.detail : 'No se pudo cambiar la contraseña.';
        const invalidField = response.status === 400 ? newPassword
          : response.status === 401 && data.detail === 'La contraseña actual no es correcta.' ? currentPassword
          : null;
        if (invalidField) {
          field(invalidField, message);
          if (document.activeElement === submitFocus) invalidField.focus();
        } else {
          error.textContent = message;
        }
        return;
      }
      window.location.href = data.role === 'admin' ? '/admin' : '/';
    } catch {
      error.textContent = 'Error de conexión con el servidor.';
    } finally {
      pending(button, progress);
    }
  });
})();
