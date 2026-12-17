(() => {
  'use strict';

  const form = document.getElementById('language-form');
  if (!form) return;
  const field = document.getElementById('system-language');
  const fields = document.getElementById('language-fields');
  const status = document.getElementById('language-status');
  const language = window.SimpliTVLanguage;
  let lastOptions;
  let published;

  function showOptions() {
    const { available, code } = language.snapshot;
    const options = JSON.stringify(available);
    const draft = field.value;
    if (options !== lastOptions) {
      field.replaceChildren(...available.map(({ code: value, name, direction }) => {
        const option = new Option(name, value);
        option.lang = value;
        option.dir = direction;
        return option;
      }));
      lastOptions = options;
    }
    field.value = code === published && available.some((pack) => pack.code === draft) ? draft : code;
    published = code;
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const code = field.value;
    const focused = document.activeElement;
    fields.disabled = true;
    field.removeAttribute('aria-invalid');
    language.text(status, 'language.saving');
    try {
      const response = await fetch('/api/admin/language', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code }),
      });
      if (response.status === 422) {
        await language.refresh(true);
        field.setAttribute('aria-invalid', 'true');
        language.text(status, 'language.unavailable');
        return;
      }
      if (!response.ok) throw new Error('Failed to save language');
      const snapshot = await response.json();
      if (!await language.apply(snapshot)) await language.refresh(true);
      language.text(status, 'language.saved');
    } catch {
      language.text(status, 'language.save_error');
    } finally {
      fields.disabled = false;
      if (document.activeElement === document.body) focused?.focus();
    }
  });
  field.addEventListener('change', () => field.removeAttribute('aria-invalid'));
  window.addEventListener('simplitv:languages-updated', showOptions);
  showOptions();
})();
