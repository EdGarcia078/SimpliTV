(() => {
  'use strict';

  function field(input, message = '') {
    const error = document.getElementById(input.dataset.fieldError);
    const descriptions = (input.getAttribute('aria-describedby') || '').split(/\s+/)
      .filter(id => id && id !== error.id);
    if (message) {
      input.setAttribute('aria-invalid', 'true');
      descriptions.push(error.id);
    } else {
      input.removeAttribute('aria-invalid');
    }
    if (descriptions.length) input.setAttribute('aria-describedby', descriptions.join(' '));
    else input.removeAttribute('aria-describedby');
    window.SimpliTVLanguage.show(error, message);
  }

  function clear(form) {
    form.querySelectorAll('[data-field-error][aria-invalid]').forEach(input => field(input));
  }

  function pending(button, status, message = '') {
    if (message) button.setAttribute('aria-disabled', 'true');
    else button.removeAttribute('aria-disabled');
    window.SimpliTVLanguage.show(status, message);
  }

  document.addEventListener('input', event => {
    if (event.target.matches('[data-field-error][aria-invalid]')) field(event.target);
  });

  window.SimpliTVFormFeedback = Object.freeze({ field, clear, pending });
})();
