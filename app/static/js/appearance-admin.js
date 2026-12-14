(() => {
  const form = document.getElementById('appearance-form');
  const fields = document.getElementById('appearance-fields');
  const status = document.getElementById('appearance-status');
  const preview = document.getElementById('appearance-preview');
  const photo = document.getElementById('appearance-logo');
  const editable = ['name', 'accent', 'background', 'surface'];
  const colorVariables = { accent: '--primary-accent', background: '--bg-color', surface: '--surface-color' };
  const url = '/api/admin/appearance';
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
    const rgb = form.elements.accent.value.slice(1).match(/../g)
      .map(value => parseInt(value, 16) / 255)
      .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
    const luminance = rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
    preview.style.setProperty('--on-accent', luminance >= 0.175 ? '#000' : '#fff');
  }

  function fillAppearance(result) {
    published = result;
    for (const key of editable) form.elements[key].value = result.appearance[key];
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
    if (event.target !== photo) updatePreview();
  });

  photo.addEventListener('change', () => {
    const file = photo.files[0];
    if (!file) return;
    if (file.size > 512 * 1024 || !['image/png', 'image/webp'].includes(file.type)) {
      photo.value = '';
      status.textContent = 'Selecciona un PNG o WebP de hasta 512 KB.';
      return;
    }
    const reader = new FileReader();
    reader.addEventListener('load', () => {
      if (photo.files[0] !== file) return;
      draftLogo = reader.result;
      logoAction = 'replace';
      status.textContent = '';
      updatePreview();
    });
    reader.addEventListener('error', () => {
      if (photo.files[0] === file) status.textContent = 'No se pudo leer el logo seleccionado.';
    });
    reader.addEventListener('loadend', () => {
      fields.disabled = false;
    });
    fields.disabled = true;
    reader.readAsDataURL(file);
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
    status.textContent = 'Guarda para aplicar los valores restaurados.';
    updatePreview();
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (fields.disabled) return;
    const appearance = Object.fromEntries(editable.map(key => [key, form.elements[key].value]));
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
