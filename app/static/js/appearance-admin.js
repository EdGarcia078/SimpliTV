(() => {
  const language = window.SimpliTVLanguage;
  const { t } = language;
  const form = document.getElementById('appearance-form');
  const fields = document.getElementById('appearance-fields');
  const status = document.getElementById('appearance-status');
  const preview = document.getElementById('appearance-preview');
  const previewStatus = document.getElementById('appearance-preview-status');
  const photo = document.getElementById('appearance-logo');
  const textMode = form.elements.auto_text_colors;
  const manualText = document.getElementById('appearance-manual-text');
  const colors = ['accent', 'background', 'surface'];
  const editable = ['name', ...colors];
  const textDefaults = { text_main: '#f1f2f6', text_muted: '#8e99a8' };
  const customText = new Set();
  const url = '/api/admin/appearance';
  const maxLogoBytes = 512 * 1024;
  const maxLogoSide = 1024;
  let published;
  let logoAction = 'keep';
  let draftLogo = '';
  let previewTimer;
  let previewRequest;

  function updatePreviewIdentity() {
    preview.querySelector('strong').textContent = form.elements.name.value.trim() || published.defaults.name;
    preview.querySelector('img').src = draftLogo ||
      (logoAction === 'remove' ? published.default_logo_url : published.logo_url);
  }

  function draftColors() {
    const draft = Object.fromEntries(colors.map(key => [key, form.elements[key].value]));
    draft.auto_text_colors = textMode.value === 'automatic';
    for (const key of Object.keys(textDefaults)) {
      draft[key] = customText.has(key) ? form.elements[key].value : null;
    }
    return draft;
  }

  function showPreviewColors(css) {
    for (const [key, value] of Object.entries(css)) preview.style.setProperty(key, value);
    previewStatus.textContent = '';
  }

  function updatePreviewColors() {
    clearTimeout(previewTimer);
    previewRequest?.abort();
    const draft = draftColors();
    if (Object.entries(draft).every(([key, value]) => value === published.appearance[key])) {
      showPreviewColors(published.css);
      return;
    }

    language.text(previewStatus, "appearance.updating_preview");
    const controller = new AbortController();
    previewRequest = controller;
    previewTimer = setTimeout(async () => {
      try {
        const result = await request({
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(draft),
          signal: controller.signal,
        }, '/preview');
        if (!controller.signal.aborted) showPreviewColors(result.css);
      } catch {
        if (!controller.signal.aborted) {
          language.text(previewStatus, "appearance.could_not_update_the_preview_change_a");
        }
      }
    }, 120);
  }

  function setTextColor(field, color) {
    form.elements[field].value = color ?? textDefaults[field];
    if (color == null) customText.delete(field);
    else customText.add(field);
  }

  function setTextMode(automatic) {
    textMode.value = automatic ? 'automatic' : 'manual';
    manualText.hidden = automatic;
  }

  function fillAppearance(result) {
    published = result;
    for (const key of editable) form.elements[key].value = result.appearance[key];
    setTextMode(result.appearance.auto_text_colors);
    for (const key of Object.keys(textDefaults)) setTextColor(key, result.appearance[key]);
    photo.value = '';
    draftLogo = '';
    logoAction = 'keep';
    updatePreviewIdentity();
    updatePreviewColors();
  }

  async function request(options, path = '') {
    const response = await fetch(url + path, { cache: 'no-store', ...options });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || t("appearance.could_not_update_appearance"));
    return result;
  }

  async function loadAppearance() {
    if (published) return;
    language.text(status, "appearance.loading_appearance");
    try {
      fillAppearance(await request());
      fields.disabled = false;
      status.textContent = '';
    } catch {
      language.text(status, "appearance.could_not_load_appearance_reopen_preferences_to");
    }
  }

  window.addEventListener('simplitv:configuration-open', loadAppearance);
  if (document.getElementById('tab-configuration')?.classList.contains('active')) {
    loadAppearance();
  }

  form.addEventListener('input', event => {
    if (Object.prototype.hasOwnProperty.call(textDefaults, event.target.name)) {
      customText.add(event.target.name);
    }
    if (event.target.name === 'name') updatePreviewIdentity();
    if (event.target.type === 'color') updatePreviewColors();
  });

  textMode.addEventListener('change', () => {
    manualText.hidden = textMode.value === 'automatic';
    updatePreviewColors();
  });

  function readLogoData(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }

  async function decodeLogo(file) {
    if (typeof createImageBitmap === 'function') {
      try {
        return await createImageBitmap(file);
      } catch {
        // Some browsers can display formats their bitmap API cannot decode.
      }
    }

    const image = new Image();
    const data = await readLogoData(file);
    return new Promise((resolve, reject) => {
      image.onload = () => resolve(image);
      image.onerror = reject;
      image.src = data;
    });
  }

  function encodeLogo(canvas, quality) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(blob => {
        if (blob) resolve(blob);
        else reject(new Error(t("appearance.could_not_prepare_the_logo")));
      }, 'image/webp', quality);
    });
  }

  async function prepareLogo(file) {
    const image = await decodeLogo(file);
    try {
      const width = image.naturalWidth ?? image.width;
      const height = image.naturalHeight ?? image.height;
      const longestSide = Math.max(width, height);
      if (longestSide <= maxLogoSide && file.size <= maxLogoBytes) return file;

      const canvas = document.createElement('canvas');
      const context = canvas.getContext('2d');
      let targetSide = Math.min(maxLogoSide, longestSide);
      while (true) {
        const scale = targetSide / longestSide;
        canvas.width = Math.max(1, Math.round(width * scale));
        canvas.height = Math.max(1, Math.round(height * scale));
        context.imageSmoothingQuality = 'high';
        context.drawImage(image, 0, 0, canvas.width, canvas.height);

        // Browsers without WebP encoding return PNG, which also preserves alpha.
        let output = await encodeLogo(canvas, 0.9);
        if (output.size <= maxLogoBytes) return output;
        if (output.type === 'image/webp') {
          output = await encodeLogo(canvas, 0.75);
          if (output.size <= maxLogoBytes) return output;
        }
        if (targetSide === 1) throw new Error(t("appearance.could_not_resize_the_logo"));
        targetSide = Math.max(1, Math.floor(targetSide * 0.75));
      }
    } finally {
      image.close?.();
    }
  }

  photo.addEventListener('change', async () => {
    const file = photo.files[0];
    if (!file) return;
    const isJpeg = file.type === 'image/jpeg' || /\.jpe?g$/i.test(file.name);
    if (!isJpeg && !['image/png', 'image/webp'].includes(file.type)) {
      photo.value = '';
      language.text(status, "appearance.select_a_png_webp_or_jpg_logo");
      return;
    }

    fields.disabled = true;
    language.text(status, "appearance.preparing_logo");
    try {
      const prepared = await prepareLogo(file);
      draftLogo = await readLogoData(prepared);
      logoAction = 'replace';
      updatePreviewIdentity();
      language.show(status, prepared === file ? '' : { key: "appearance.logo_resized_save_to_apply_it" });
    } catch {
      photo.value = '';
      language.text(status, "appearance.could_not_prepare_the_logo_select_another");
    } finally {
      fields.disabled = false;
    }
  });

  form.addEventListener('click', event => {
    const key = event.target.dataset.appearanceReset;
    if (!key) return;
    if (key === 'logo' || key === 'all') {
      photo.value = '';
      draftLogo = '';
      logoAction = 'remove';
    }
    for (const field of editable) {
      if (key === 'all' || key === field) form.elements[field].value = published.defaults[field];
    }
    for (const field of Object.keys(textDefaults)) {
      if (key === 'all' || key === field) setTextColor(field, null);
    }
    if (key === 'all') {
      setTextMode(published.defaults.auto_text_colors);
    }
    language.text(status, "appearance.save_to_apply_the_reset_values");
    updatePreviewIdentity();
    updatePreviewColors();
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (fields.disabled) return;
    const appearance = { ...draftColors(), name: form.elements.name.value };
    const focusedControl = document.activeElement;
    fields.disabled = true;
    language.text(status, "appearance.saving_appearance");
    try {
      const result = await request({
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ appearance, logo_action: logoAction, logo: draftLogo.split(',')[1] }),
      });
      fillAppearance(result);
      window.SimpliTVAppearance.apply(result);
      language.text(status, "appearance.appearance_saved");
    } catch (error) {
      status.textContent = error.message || t("appearance.could_not_save_appearance");
    } finally {
      fields.disabled = false;
      if (fields.contains(focusedControl) && document.activeElement === document.body) {
        focusedControl.focus({ preventScroll: true });
      }
    }
  });
})();
