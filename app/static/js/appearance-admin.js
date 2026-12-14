(() => {
  const form = document.getElementById('appearance-form');
  const fields = document.getElementById('appearance-fields');
  const status = document.getElementById('appearance-status');
  const preview = document.getElementById('appearance-preview');
  const photo = document.getElementById('appearance-logo');
  const editable = ['name', 'accent', 'background', 'surface'];
  const textDefaults = { text_main: '#f1f2f6', text_muted: '#8e99a8' };
  const customText = new Set();
  const colorVariables = { accent: '--primary-accent', background: '--bg-color', surface: '--surface-color' };
  const url = '/api/admin/appearance';
  const maxLogoBytes = 512 * 1024;
  const maxLogoSide = 1024;
  let published;
  let logoAction = 'keep';
  let draftLogo = '';

  function updatePreview() {
    preview.querySelector('strong').textContent = form.elements.name.value.trim() || published.defaults.name;
    preview.querySelector('img').src = draftLogo ||
      (logoAction === 'remove' ? published.default_logo_url : published.logo_url);
    for (const [key, variable] of Object.entries(colorVariables)) {
      preview.style.setProperty(variable, form.elements[key].value);
    }
    preview.style.setProperty('--on-accent', luminance(form.elements.accent.value) >= 0.175 ? '#000' : '#fff');
    preview.style.setProperty('--preview-bg-main', previewText('text_main', 'background'));
    preview.style.setProperty('--preview-bg-muted', previewText('text_muted', 'background'));
    preview.style.setProperty('--preview-panel-main', previewText('text_main', 'surface'));
    preview.style.setProperty('--preview-panel-muted', previewText('text_muted', 'surface'));
  }

  function luminance(color) {
    const rgb = color.slice(1).match(/../g)
      .map(value => parseInt(value, 16) / 255)
      .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
    return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
  }

  function previewText(field, backgroundField) {
    if (!customText.has(field)) return textDefaults[field];
    const color = form.elements[field].value;
    const text = luminance(color) + 0.05;
    const background = luminance(form.elements[backgroundField].value) + 0.05;
    if (Math.max(text, background) / Math.min(text, background) >= 4.5) return color;
    return background / 0.05 >= 1.05 / background ? '#000000' : '#ffffff';
  }

  function setTextColor(field, color) {
    form.elements[field].value = color ?? textDefaults[field];
    if (color == null) customText.delete(field);
    else customText.add(field);
  }

  function fillAppearance(result) {
    published = result;
    for (const key of editable) form.elements[key].value = result.appearance[key];
    for (const key of Object.keys(textDefaults)) setTextColor(key, result.appearance[key]);
    photo.value = '';
    draftLogo = '';
    logoAction = 'keep';
    updatePreview();
  }

  async function request(options) {
    const response = await fetch(url, { cache: 'no-store', ...options });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || 'No se pudo actualizar la apariencia.');
    return result;
  }

  async function loadAppearance() {
    if (published) return;
    status.textContent = 'Cargando apariencia…';
    try {
      fillAppearance(await request());
      fields.disabled = false;
      status.textContent = '';
    } catch {
      status.textContent = 'No se pudo cargar la apariencia. Vuelve a abrir Configuraciones para reintentar.';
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
    if (event.target !== photo) updatePreview();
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
        else reject(new Error('No se pudo preparar el logo.'));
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
        if (targetSide === 1) throw new Error('No se pudo reducir el logo.');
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
      status.textContent = 'Selecciona un logo PNG, WebP o JPG.';
      return;
    }

    fields.disabled = true;
    status.textContent = 'Preparando logo…';
    try {
      const prepared = await prepareLogo(file);
      draftLogo = await readLogoData(prepared);
      logoAction = 'replace';
      updatePreview();
      status.textContent = prepared === file ? '' : 'Logo ajustado. Guarda para aplicarlo.';
    } catch {
      photo.value = '';
      status.textContent = 'No se pudo preparar el logo. Selecciona otro archivo.';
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
    status.textContent = 'Guarda para aplicar los valores restaurados.';
    updatePreview();
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (fields.disabled) return;
    const appearance = Object.fromEntries(editable.map(key => [key, form.elements[key].value]));
    for (const key of Object.keys(textDefaults)) {
      appearance[key] = customText.has(key) ? form.elements[key].value : null;
    }
    fields.disabled = true;
    status.textContent = 'Guardando apariencia…';
    try {
      const result = await request({
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ appearance, logo_action: logoAction, logo: draftLogo.split(',')[1] }),
      });
      fillAppearance(result);
      window.SimpliTVAppearance.apply(result);
      status.textContent = 'Apariencia guardada.';
    } catch (error) {
      status.textContent = error.message || 'No se pudo guardar la apariencia.';
    } finally {
      fields.disabled = false;
    }
  });
})();
