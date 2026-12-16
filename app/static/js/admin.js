(function () {
  'use strict';

  function renderIcons() {
    window.lucide?.createIcons();
    document.querySelectorAll('svg[data-lucide]').forEach((icon) => icon.removeAttribute('data-lucide'));
  }

  renderIcons();

  let currentUser = null;
  let channelsCache = [];
  let usersCache = [];
  let groupsCache = [];
  let currentDashboardChannelId = null;
  let searchDebounceTimer = null;
  let activeChannelConfiguration = null;
  let catalogEventSource = null;
  let audienceEventSource = null;
  let audienceChannels = null;
  let catalogRefreshInFlight = false;
  let catalogRefreshQueued = false;
  let channelOrderSaveInFlight = false;
  let channelOrderRevision = 0;
  let channelConfigurationRequest = 0;

  const openDialogs = [];
  const dialogOpeners = new WeakMap();

  function adminFocusFallback() {
    return document.querySelector('.tab-content.active > .section-toolbar h2');
  }

  function showAdminDialog(dialog, opener = document.activeElement) {
    if (dialog.open) return;
    dialogOpeners.set(dialog, { opener });
    dialog.showModal();
    openDialogs.push(dialog);
    const title = document.getElementById(dialog.getAttribute('aria-labelledby'));
    (dialog.querySelector('[autofocus]') || title)?.focus();
  }

  function closeAdminDialog(dialog, result = 'cancel') {
    if (!dialog?.open) return;
    const wasTop = openDialogs.at(-1) === dialog;
    openDialogs.splice(openDialogs.indexOf(dialog), 1);
    dialog.close(result);
    if (!wasTop) return;
    let opener = dialogOpeners.get(dialog)?.opener;
    const parent = openDialogs.at(-1);
    if (opener && !opener.isConnected) {
      const scope = parent || document.querySelector('.tab-content.active');
      const key = ['channelId', 'userId', 'groupId', 'relativeDir'].find((key) => opener.dataset[key]);
      if (opener.id) opener = document.getElementById(opener.id);
      else if (key) {
        opener = Array.from(scope?.querySelectorAll('button') || []).find((button) =>
          button.dataset[key] === opener.dataset[key] &&
          Array.from(opener.classList).every((name) => button.classList.contains(name))
        );
      }
    }
    if (opener?.getClientRects().length && !opener.disabled) {
      opener.focus();
    } else {
      (parent?.querySelector('.modal-close') || adminFocusFallback())?.focus();
    }
  }

  document.querySelectorAll('dialog.modal-backdrop').forEach((dialog) => {
    let pressedBackdrop = false;
    dialog.addEventListener('pointerdown', (event) => {
      pressedBackdrop = event.target === dialog;
    });
    dialog.addEventListener('click', (event) => {
      if (event.target.closest('.modal-close') || (event.target === dialog && pressedBackdrop)) {
        closeAdminDialog(dialog);
      }
    });
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      closeAdminDialog(dialog);
    });
    dialog.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && openDialogs.at(-1) === dialog) {
        event.preventDefault();
        closeAdminDialog(dialog);
        return;
      }
      if (event.key !== 'Tab') return;
      const controls = Array.from(dialog.querySelectorAll('button, input, select, textarea, summary, a[href], [tabindex]'))
        .filter((control) => control.tabIndex >= 0 && control.getClientRects().length &&
          !control.matches(':disabled') && !control.closest('[inert]'));
      const current = controls.indexOf(document.activeElement);
      if (event.shiftKey ? current <= 0 : current === controls.length - 1) {
        event.preventDefault();
        (event.shiftKey ? controls.at(-1) : controls[0])?.focus();
      }
    });
  });

  const confirmDialog = document.getElementById('modal-admin-confirm');
  const confirmButton = document.getElementById('btn-admin-confirm');
  confirmButton.addEventListener('click', () => closeAdminDialog(confirmDialog, 'confirm'));

  function confirmAdminAction(message, label, opener = document.activeElement) {
    if (confirmDialog.open) return Promise.resolve(false);
    document.getElementById('admin-confirm-message').textContent = message;
    confirmButton.textContent = label;
    return new Promise((resolve) => {
      confirmDialog.addEventListener('close', () => resolve(confirmDialog.returnValue === 'confirm'), { once: true });
      showAdminDialog(confirmDialog, opener);
    });
  }

  // =========================================================
  // UTILIDADES
  // =========================================================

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
    if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
    return `${mb.toFixed(1)} MB`;
  }

  function formatDate(isoStr) {
    if (!isoStr) return 'Nunca';

    const date = new Date(isoStr);
    if (Number.isNaN(date.getTime())) return String(isoStr);

    return date.toLocaleString('es-HN', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function formatEpisodeDescriptor(item, compact = false) {
    const episode = Number(item?.episode_number) || 0;
    const hasSeason = item?.season_number !== null
      && item?.season_number !== undefined
      && Number(item.season_number) > 0;
    if (!hasSeason) return compact ? `E${episode}` : `Episodio ${episode}`;
    return compact
      ? `T${Number(item.season_number)}E${episode}`
      : `Temporada ${Number(item.season_number)}, Episodio ${episode}`;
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

  async function readResponseData(response) {
    const contentType = response.headers.get('content-type') || '';

    if (contentType.includes('application/json')) {
      try {
        return await response.json();
      } catch {
        return null;
      }
    }

    try {
      return await response.text();
    } catch {
      return null;
    }
  }

  function getErrorMessage(data, fallback) {
    if (data && typeof data === 'object' && data.detail) {
      if (Array.isArray(data.detail)) {
        return data.detail
          .map((item) => item.msg || JSON.stringify(item))
          .join('\n');
      }

      return String(data.detail);
    }

    if (typeof data === 'string' && data.trim()) {
      return data;
    }

    return fallback;
  }

  function handleAuthFailure(response) {
    if (response.status === 401) {
      window.location.href = '/login?next=/admin';
      return true;
    }

    if (response.status === 403) {
      if (response.headers.get('X-SimpliTV-Password-Change-Required') === '1') {
        window.location.href = '/change-password';
        return true;
      }
      alert(
        'Acceso restringido: Se requieren permisos de administrador.'
      );

      window.location.href = '/';
      return true;
    }

    return false;
  }

  function setDashboardEmpty(message = 'Sin emisión activa') {
    detailClock = null;
    document.getElementById('dash-remaining').textContent = '—';
    const transition = document.getElementById('dash-transition');
    transition.textContent = '—';
    transition.removeAttribute('datetime');
    document.getElementById('dash-media').textContent = message;
    document.getElementById('dash-episode').textContent = '—';
    document.getElementById('dash-progress').textContent =
      '00:00 / 00:00';
    document.getElementById('dash-next').textContent = '—';
  }

  function setChannelsLoading() {
    const tbody = document.getElementById('channels-tbody');

    if (tbody) {
      tbody.innerHTML = `
        <tr>
          <td
            colspan="7"
            style="text-align:center; color:var(--text-muted);"
          >
            Cargando canales...
          </td>
        </tr>
      `;
    }
  }

  // =========================================================
  // AUTENTICACIÓN E INICIALIZACIÓN
  // =========================================================

  async function initAuth() {
    try {
      const res = await fetch('/api/auth/me', {
        credentials: 'same-origin',
      });

      if (!res.ok) {
        window.location.href = '/login?next=/admin';
        return;
      }

      currentUser = await res.json();

      if (currentUser.must_change_password) {
        window.location.href = '/change-password';
        return;
      }

      if (currentUser.role !== 'admin') {
        alert(
          'Acceso restringido: Se requieren permisos de administrador.'
        );

        window.location.href = '/';
        return;
      }

      document.getElementById(
        'current-username'
      ).textContent = `${currentUser.username} (${currentUser.role})`;
      syncAudienceConnection();

      // Primero cargamos los canales porque el Dashboard depende de ellos.
      await loadChannels({
        preserveSelection: true,
      });

      await Promise.all([
        loadDashboardStats(),
        loadUsers(),
        loadLibrary(),
        loadOptimizationProfile(),
        loadProcessingPriority(),
        loadSystemUpdateStatus(),
      ]);
      await loadGroups();

      // If an optimization survived a page reload/navigation, reconnect the
      // panel to the in-memory job and resume its progress polling.
      await restoreActiveNormalizationJob();
      await restoreActiveOptimizationJob();

      await loadSelectedChannelState();
      connectCatalogEvents();
      refreshDashboardProcessing();
    } catch (err) {
      console.error(
        'Error inicializando panel administrativo:',
        err
      );

      window.location.href = '/login?next=/admin';
    }
  }

  // =========================================================
  // ACTUALIZACIÓN DEL SISTEMA
  // =========================================================

  const systemUpdateButton = document.getElementById('btn-system-update');
  const systemUpdateLabel = document.getElementById('system-update-label');
  let systemUpdateStatus = null;

  function setSystemUpdateButton({
    label,
    title,
    enabled = false,
    checking = false,
    restarting = false,
  }) {
    if (!systemUpdateButton || !systemUpdateLabel) return;

    systemUpdateLabel.textContent = label;
    systemUpdateButton.title = title || label;
    systemUpdateButton.disabled = !enabled;
    systemUpdateButton.classList.toggle('update-available', enabled);
    systemUpdateButton.classList.toggle('checking', checking);
    systemUpdateButton.classList.toggle('restarting', restarting);
  }

  async function loadSystemUpdateStatus() {
    if (!systemUpdateButton) return;
    systemUpdateStatus = null;
    const notice = document.getElementById('dashboard-update');
    notice.hidden = true;

    setSystemUpdateButton({
      label: 'Comprobando...',
      title: 'Consultando origin/main.',
      checking: true,
    });

    try {
      const res = await fetch('/api/admin/system/update', {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (handleAuthFailure(res)) return;

      const data = await readResponseData(res);
      if (!res.ok) {
        throw new Error(getErrorMessage(data, 'No se pudo comprobar la actualización.'));
      }

      notice.hidden = !data.update_available;
      notice.textContent = data.can_update
        ? (data.rollback
          ? 'origin/main retrocedió. Puedes aplicar el retroceso desde la barra superior.'
          : 'Actualización pendiente. Disponible en la barra superior.')
        : 'Actualización pendiente. Revisa el estado en la barra superior.';

      if (data.can_update) {
        systemUpdateStatus = data;
        setSystemUpdateButton({
          label: 'Actualizar sistema',
          title: data.message,
          enabled: true,
        });
        return;
      }

      const labels = {
        up_to_date: 'Sistema actualizado',
        local_ahead: 'Copia local adelantada',
        local_changes: data.update_available ? 'Cambios locales' : 'Sistema actualizado',
        diverged: 'Revisión manual necesaria',
      };
      setSystemUpdateButton({
        label: labels[data.state] || 'Actualización no disponible',
        title: data.message,
      });
    } catch (err) {
      console.error('Error comprobando actualizaciones:', err);
      setSystemUpdateButton({
        label: 'No se pudo comprobar',
        title: err.message || 'No se pudo contactar con origin/main.',
      });
    }
  }

  async function waitForSystemRestart(previousDeploymentId) {
    await new Promise((resolve) => window.setTimeout(resolve, 2500));

    const deadline = Date.now() + 60000;
    while (Date.now() < deadline) {
      try {
        const res = await fetch(`/api/health?restart=${Date.now()}`, {
          cache: 'no-store',
        });
        if (res.ok) {
          const health = await res.json();
          if (!previousDeploymentId || health.deployment_id !== previousDeploymentId) {
            window.location.reload();
            return;
          }
        }
      } catch {
        // A connection failure is expected while the process is restarting.
      }
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
    }

    setSystemUpdateButton({
      label: 'Recarga la página',
      title: 'El reinicio está tardando más de lo esperado. Recarga la página manualmente.',
    });
  }

  systemUpdateButton?.addEventListener('click', async () => {
    if (!systemUpdateStatus) return;
    const { rollback, local_commit, remote_commit } = systemUpdateStatus;
    const question = rollback
      ? `origin/main retrocedió de ${local_commit.slice(0, 12)} a ${remote_commit.slice(0, 12)}. ¿Volver a esa versión y reiniciar SimpliTV ahora?`
      : '¿Actualizar desde origin/main y reiniciar SimpliTV ahora?';
    if (!await confirmAdminAction(question, rollback ? 'Volver y reiniciar' : 'Actualizar y reiniciar', systemUpdateButton)) return;

    setSystemUpdateButton({
      label: 'Actualizando...',
      title: rollback ? 'Aplicando el retroceso confirmado.' : 'Aplicando git pull --ff-only origin main.',
      restarting: true,
    });

    try {
      const res = await fetch('/api/admin/system/update', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: rollback ? JSON.stringify({ rollback_from: local_commit, rollback_to: remote_commit }) : undefined,
      });
      if (handleAuthFailure(res)) return;

      const data = await readResponseData(res);
      if (!res.ok) {
        throw new Error(getErrorMessage(data, 'No se pudo actualizar el sistema.'));
      }

      setSystemUpdateButton({
        label: 'Reiniciando...',
        title: data.message || 'Actualización aplicada. Reiniciando SimpliTV.',
        restarting: true,
      });
      const previousDeploymentId = document
        .querySelector('meta[name="simplitv-deployment"]')
        ?.content?.trim();
      await waitForSystemRestart(previousDeploymentId);
    } catch (err) {
      alert(err.message || 'No se pudo actualizar el sistema.');
      await loadSystemUpdateStatus();
    }
  });

  // =========================================================
  // NAVEGACIÓN POR PESTAÑAS
  // =========================================================

  document.querySelectorAll('.nav-tab').forEach((tabBtn) => {
    tabBtn.addEventListener('click', async () => {
      document
        .querySelectorAll('.nav-tab')
        .forEach((b) => {
          b.classList.remove('active');
          b.removeAttribute('aria-current');
        });

      document
        .querySelectorAll('.tab-content')
        .forEach((c) => c.classList.remove('active'));

      tabBtn.classList.add('active');
      tabBtn.setAttribute('aria-current', 'page');

      const targetId = tabBtn.dataset.tab;
      const target = document.getElementById(targetId);

      if (target) {
        target.classList.add('active');
      }

      clearTimeout(broadcastTimer);
      clearTimeout(processingTimer);
      syncAudienceConnection();
      if (targetId === 'tab-dashboard') {
        refreshDashboardProcessing();
        await loadDashboardStats();

        if (channelsCache.length === 0) {
          await loadChannels({
            preserveSelection: true,
          });
        }

        await loadSelectedChannelState();
      }

      if (targetId === 'tab-channels') {
        await loadChannels({
          preserveSelection: true,
        });
        loadMediaDefaultsForms();
      }

      if (targetId === 'tab-users') {
        await loadUsers();
      }

      if (targetId === 'tab-groups') {
        await Promise.all([loadUsers(), loadChannels({ preserveSelection: true })]);
        await loadGroups();
      }

      if (targetId === 'tab-library') {
        await loadLibrary();
      }

      if (targetId === 'tab-configuration') {
        window.dispatchEvent(new Event('simplitv:configuration-open'));
      }
    });
  });

  const mediaDefaultLabels = {
    random: 'Aleatorio', sequential: 'Secuencial', any: 'Cualquiera', even: 'Par', odd: 'Impar',
    series: 'Series', movies: 'Películas', all: 'Todo', off: 'Desactivado',
    only: 'Solo las rutas indicadas', except: 'Excepto las rutas indicadas',
    monday: 'Lunes', tuesday: 'Martes', wednesday: 'Miércoles', thursday: 'Jueves',
    friday: 'Viernes', saturday: 'Sábado', sunday: 'Domingo',
  };

  function defaultsElement(tag, text, className) {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  function defaultsButton(text, className = 'btn-sm btn-outline') {
    const button = defaultsElement('button', text, className);
    button.type = 'button';
    return button;
  }

  function renderDefaultField(parent, schema, value, definitions, title, required = false) {
    const reference = schema.$ref && definitions[schema.$ref.split('/').pop()];
    const field = { ...reference, ...schema };
    const choices = field.enum || ('const' in field ? [field.const] : null);
    const label = title ?? field.title;
    const initial = value === undefined ? field.default : value;
    const container = defaultsElement('div', '', 'form-group media-default-field');
    parent.append(container);

    if (field.properties) {
      const group = label ? defaultsElement('fieldset', '', 'media-default-group') : container;
      if (label) {
        group.append(defaultsElement('legend', label));
        container.append(group);
      }
      const fields = Object.entries(field.properties).map(([key, child]) => {
        const childLabel = child.title || key.replace(/_/g, ' ');
        return [key, renderDefaultField(group, child, initial?.[key], definitions, childLabel, field.required?.includes(key))];
      });
      return () => Object.fromEntries(fields.map(([key, read]) => [key, read()])
        .filter(([, entry]) => entry !== undefined));
    }

    if (field.type === 'array' && field.items) {
      const group = defaultsElement('fieldset', '', 'media-default-group');
      group.append(defaultsElement('legend', label));
      container.append(group);
      if (field.description) group.append(defaultsElement('p', field.description, 'text-muted'));
      const itemSchema = field.items;
      if (field.uniqueItems && itemSchema.enum) {
        const options = defaultsElement('div', '', 'media-default-choices');
        group.append(options);
        const checks = itemSchema.enum.map((option) => {
          const checkbox = defaultsElement('input');
          checkbox.type = 'checkbox';
          checkbox.checked = initial?.includes(option) || false;
          const caption = defaultsElement('label');
          caption.append(checkbox, mediaDefaultLabels[option] || String(option));
          options.append(caption);
          return [option, checkbox];
        });
        return () => checks.filter(([, checkbox]) => checkbox.checked).map(([option]) => option);
      }

      const list = defaultsElement('div');
      const readers = new Map();
      function addItem(entry) {
        const row = defaultsElement('div', '', 'media-default-entry');
        const fields = defaultsElement('div');
        const actions = defaultsElement('div', '', 'media-default-actions');
        const up = defaultsButton('Subir');
        const down = defaultsButton('Bajar');
        const remove = defaultsButton('Quitar');
        up.addEventListener('click', () => {
          if (row.previousElementSibling) list.insertBefore(row, row.previousElementSibling);
        });
        down.addEventListener('click', () => {
          if (row.nextElementSibling) list.insertBefore(row.nextElementSibling, row);
        });
        remove.addEventListener('click', () => {
          readers.delete(row);
          row.remove();
        });
        actions.append(up, down, remove);
        row.append(fields, actions);
        list.append(row);
        readers.set(row, renderDefaultField(fields, itemSchema, entry, definitions, 'Elemento', true));
      }
      const add = defaultsButton('Añadir');
      add.addEventListener('click', () => addItem(undefined));
      group.append(list, add);
      (initial || []).forEach(addItem);
      return () => {
        if (initial === undefined && !list.children.length && !required) return undefined;
        return Array.from(list.children, (row) => readers.get(row)());
      };
    }

    const caption = defaultsElement('label', label);
    let input;
    let read;
    if (choices) {
      input = defaultsElement('select');
      if (initial === undefined) input.add(new Option('Selecciona un valor', ''));
      choices.forEach((choice, index) => {
        input.add(new Option(mediaDefaultLabels[choice] || String(choice), String(index)));
      });
      input.value = initial === undefined ? '' : String(choices.indexOf(initial));
      read = () => input.value === '' ? undefined : choices[Number(input.value)];
    } else if (field.type === 'boolean') {
      input = defaultsElement('select');
      if (initial === undefined) input.add(new Option('Predeterminado', ''));
      input.add(new Option('Sí', 'true'));
      input.add(new Option('No', 'false'));
      input.value = initial === undefined ? '' : String(initial);
      read = () => input.value === '' ? undefined : input.value === 'true';
    } else if (['integer', 'number', 'string'].includes(field.type)) {
      input = defaultsElement('input');
      const numeric = field.type !== 'string';
      input.type = numeric ? 'number' : field.format === 'time' ? 'time' : 'text';
      input.value = initial ?? '';
      if (numeric) {
        input.step = field.type === 'integer' ? '1' : 'any';
        if (field.minimum !== undefined) input.min = field.minimum;
        if (field.maximum !== undefined) input.max = field.maximum;
      }
      read = () => {
        if (input.value === '' && initial === undefined && !required) return undefined;
        return numeric ? input.valueAsNumber : input.value;
      };
    } else {
      input = defaultsElement('textarea');
      input.rows = 4;
      input.spellcheck = false;
      input.value = initial === undefined ? '' : JSON.stringify(initial, null, 2);
      const hint = field.description ? `${field.description} Formato JSON.` : 'Formato JSON.';
      field.description = hint;
      read = () => {
        if (!input.value.trim() && !required && initial === undefined) return undefined;
        try {
          return JSON.parse(input.value);
        } catch {
          input.focus();
          throw new Error(`${label}: introduce un valor JSON válido.`);
        }
      };
    }
    input.required = required || initial !== undefined && input.type === 'number';
    caption.append(input);
    container.append(caption);
    if (field.description) container.append(defaultsElement('p', field.description, 'text-muted'));
    return read;
  }

  async function requestMediaDefaults(kind, values) {
    const response = await fetch(`/api/admin/media-defaults/${kind}`, values === undefined ? {} : {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(values),
    });
    const data = await readResponseData(response);
    if (!response.ok) {
      handleAuthFailure(response);
      throw new Error(getErrorMessage(data, 'No se pudo acceder a los valores predeterminados.'));
    }
    return data;
  }

  function loadMediaDefaultsForms() {
    const panel = document.getElementById('media-defaults-forms');
    if (panel.childElementCount) return;

    [['channel', 'Canales'], ['series', 'Series'], ['franchise', 'Franquicias']]
      .forEach(([kind, label]) => {
        const section = defaultsElement('details', '', 'config-section media-default-panel');
        const form = defaultsElement('form');
        const editor = defaultsElement('fieldset', '', 'media-default-editor');
        const fields = defaultsElement('div');
        const actions = defaultsElement('div', '', 'media-default-actions');
        const reset = defaultsButton('Usar valores de fábrica');
        const save = defaultsElement('button', 'Guardar', 'btn-primary');
        const status = defaultsElement('p', '', 'media-default-status');
        const retry = defaultsButton('Reintentar');
        let config;
        let read;

        status.setAttribute('role', 'status');
        save.type = 'submit';
        actions.append(reset, save);
        editor.append(fields, actions);
        form.append(editor, status, retry);
        section.append(defaultsElement('summary', label), form);
        panel.append(section);

        function showValues(values) {
          fields.replaceChildren();
          read = renderDefaultField(fields, config.schema, values, config.schema.$defs || {}, '');
        }

        async function load() {
          editor.hidden = true;
          retry.hidden = true;
          status.textContent = 'Cargando…';
          try {
            config = await requestMediaDefaults(kind);
            showValues(config.values);
            editor.hidden = false;
            status.textContent = config.invalid_saved_values
              ? 'Las preferencias guardadas dejaron de ser válidas. Se muestran los valores de fábrica.'
              : '';
          } catch (error) {
            status.textContent = error.message;
            retry.hidden = false;
          }
        }

        retry.addEventListener('click', load);
        reset.addEventListener('click', () => {
          showValues(config.factory);
          status.textContent = 'Guarda para aplicar los valores de fábrica.';
        });
        form.addEventListener('submit', async (event) => {
          event.preventDefault();
          if (!read || editor.disabled) return;
          try {
            const values = read();
            editor.disabled = true;
            status.textContent = 'Guardando…';
            config = await requestMediaDefaults(kind, values);
            showValues(config.values);
            status.textContent = 'Valores predeterminados guardados.';
          } catch (error) {
            status.textContent = error.message;
          } finally {
            editor.disabled = false;
          }
        });
        load();
      });
  }

  // =========================================================
  // 1. DASHBOARD
  // =========================================================

  async function loadDashboardStats() {
    try {
      const res = await fetch('/api/admin/stats', {
        credentials: 'same-origin',
      });

      if (handleAuthFailure(res)) {
        return;
      }

      if (!res.ok) {
        const data = await readResponseData(res);

        console.error(
          'No se pudieron cargar las estadísticas:',
          getErrorMessage(data, `HTTP ${res.status}`)
        );

        return;
      }

      const data = await res.json();
      const free = data.media?.free_bytes;
      document.getElementById('stat-free-space').textContent = Number.isFinite(free)
        ? `${(free / 1024 ** 3).toLocaleString(undefined, { maximumFractionDigits: 1 })} GiB`
        : 'No disponible';

      document.getElementById(
        'stat-total-episodes'
      ).textContent = data.media?.series_episodes ?? '—';
      document.getElementById('stat-total-movies').textContent = data.media?.total_movies ?? '—';

      document.getElementById(
        'stat-unique-series'
      ).textContent = data.media?.unique_series ?? 0;

      document.getElementById(
        'stat-total-hours'
      ).textContent = `${data.media?.total_duration_hours ?? 0}h`;

      document.getElementById(
        'stat-inactive-users'
      ).textContent = data.users.total_users - data.users.active_users;

      document.getElementById(
        'stat-active-users'
      ).textContent = data.users?.active_users ?? 0;
    } catch (err) {
      console.error(
        'Error loading dashboard stats:',
        err
      );
    }
  }

  let broadcastTimer;
  let detailRequest = 0;
  let detailClock;
  let skipInProgress = false;
  let processingTimer;
  let processingLoading = false;

  function dashboardVisible() {
    return !document.hidden && document.getElementById('tab-dashboard').classList.contains('active');
  }

  function renderChannelAudience() {
    const details = document.getElementById('dashboard-viewers');
    const channel = String(currentDashboardChannelId || '');
    if (details.dataset.channel !== channel) {
      details.dataset.channel = channel;
      details.open = false;
    }
    details.hidden = !channel;
    const viewers = audienceChannels?.find((row) => row.channel_id === currentDashboardChannelId)?.viewers ?? [];
    document.getElementById('dashboard-viewer-count').textContent = audienceChannels
      ? `Viendo este canal · ${viewers.length}`
      : 'Viendo este canal';
    document.getElementById('dashboard-viewer-names').textContent = audienceChannels
      ? viewers.join(', ') || 'Nadie está viendo este canal.'
      : 'Audiencia en vivo no disponible.';
  }

  function renderAudience(channels, message = '') {
    audienceChannels = channels;
    const status = document.getElementById('dashboard-audience-status');
    const rows = document.getElementById('dashboard-audience-rows');
    const table = document.getElementById('dashboard-audience-table');
    status.hidden = Boolean(channels?.length);
    status.textContent = channels?.length ? '' : message || 'Nadie está viendo un canal.';
    table.hidden = !channels?.length;
    rows.replaceChildren(...(channels ?? []).map(({ name, viewers }) => {
      const row = document.createElement('tr');
      row.insertCell().textContent = name;
      const count = row.insertCell();
      count.className = 'numeric-cell';
      count.textContent = String(viewers.length);
      return row;
    }));
    renderChannelAudience();
  }

  function closeAudienceConnection() {
    audienceEventSource?.close();
    audienceEventSource = null;
    renderAudience(null, 'Conectando con la audiencia…');
  }

  function syncAudienceConnection() {
    if (!dashboardVisible() || currentUser?.role !== 'admin') {
      if (audienceEventSource) closeAudienceConnection();
      return;
    }
    if (audienceEventSource) return;
    if (typeof EventSource === 'undefined') {
      renderAudience(null, 'Este navegador no admite la audiencia en vivo.');
      return;
    }
    const source = new EventSource('/api/admin/dashboard/audience-events');
    audienceEventSource = source;
    source.addEventListener('audience-update', (event) => {
      if (audienceEventSource === source) renderAudience(JSON.parse(event.data));
    });
    source.addEventListener('session-invalid', () => {
      if (audienceEventSource !== source) return;
      closeAudienceConnection();
      window.location.replace('/login?next=/admin');
    });
    source.onerror = () => {
      if (audienceEventSource === source) {
        renderAudience(null, source.readyState === EventSource.CLOSED
          ? 'No se pudo conectar con la audiencia en vivo.'
          : 'Reconectando con la audiencia…');
      }
    };
  }

  window.addEventListener('pagehide', closeAudienceConnection);
  window.addEventListener('pageshow', syncAudienceConnection);

  async function refreshDashboardProcessing() {
    clearTimeout(processingTimer);
    if (!dashboardVisible() || processingLoading || currentUser?.role !== 'admin') return;

    processingLoading = true;
    const button = document.getElementById('dashboard-job');
    try {
      const res = await fetch('/api/admin/dashboard/processing', { cache: 'no-store' });
      if (handleAuthFailure(res)) return;
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const { job } = await res.json();
      button.hidden = !job;
      if (job) button.textContent = `${job.kind} en curso · ${job.progress}% · Ver biblioteca`;
    } catch (err) {
      button.hidden = true;
      console.error('Error consultando el procesamiento:', err);
    } finally {
      processingLoading = false;
      if (dashboardVisible()) processingTimer = setTimeout(refreshDashboardProcessing, 30000);
    }
  }

  document.getElementById('dashboard-manage').addEventListener('click', (event) => {
    if (currentDashboardChannelId) openChannelConfigModal(currentDashboardChannelId, event.currentTarget);
  });
  document.getElementById('dashboard-job').addEventListener('click', () => {
    document.querySelector('[data-tab="tab-library"]').click();
  });
  document.addEventListener('visibilitychange', () => {
    clearTimeout(broadcastTimer);
    clearTimeout(processingTimer);
    syncAudienceConnection();
    if (!dashboardVisible() || currentUser?.role !== 'admin') return;
    loadSelectedChannelState();
    refreshDashboardProcessing();
  });

  function updateBroadcastClock() {
    if (!detailClock || !dashboardVisible() || detailClock.channelId !== currentDashboardChannelId) return;
    const { offset, duration, received } = detailClock;
    const elapsed = Math.min(duration, offset + (performance.now() - received) / 1000);
    document.getElementById('dash-progress').textContent = `${formatTime(elapsed)} / ${formatTime(duration)}`;
    document.getElementById('dash-remaining').textContent = formatTime(Math.ceil(duration - elapsed));
  }

  setInterval(updateBroadcastClock, 1000);

  async function loadSelectedChannelState() {
    const selector =
      document.getElementById('admin-dash-channel');

    const channelId = Number(
      selector?.value || currentDashboardChannelId
    );

    document.getElementById('dashboard-manage').disabled = !channelId;
    if (
      !Number.isInteger(channelId) ||
      channelId <= 0
    ) {
      clearTimeout(broadcastTimer);
      currentDashboardChannelId = null;
      renderChannelAudience();
      setDashboardEmpty('No hay canales disponibles');
      document.getElementById('dashboard-broadcast-status').textContent = 'No hay canales disponibles';

      document.getElementById(
        'btn-skip-episode'
      ).disabled = true;

      return;
    }

    currentDashboardChannelId = channelId;
    renderChannelAudience();
    if (detailClock?.channelId !== channelId) {
      setDashboardEmpty('Consultando emisión…');
      document.getElementById('dashboard-broadcast-status').textContent = 'Consultando emisión…';
      document.getElementById('btn-skip-episode').disabled = true;
    }

    await loadChannelNowPlaying(channelId);
  }

  async function loadChannelNowPlaying(channelId) {
    clearTimeout(broadcastTimer);
    const request = ++detailRequest;
    let delay = 30000;
    const status = document.getElementById('dashboard-broadcast-status');
    const skipButton =
      document.getElementById('btn-skip-episode');

    try {
      const res = await fetch(
        `/api/admin/channels/${channelId}/now-playing?include_viewers=false`,
        {
          credentials: 'same-origin',
          cache: 'no-store',
        }
      );

      if (handleAuthFailure(res)) {
        return;
      }

      if (request !== detailRequest || channelId !== currentDashboardChannelId) return;

      if (res.status === 404) {
        const data = await readResponseData(res);
        if (request !== detailRequest || channelId !== currentDashboardChannelId) return;

        const message = getErrorMessage(
          data,
          'Canal sin emisión activa'
        );

        setDashboardEmpty(message);
        status.textContent = '';

        skipButton.disabled = true;

        return;
      }

      if (!res.ok) {
        const data = await readResponseData(res);
        if (request !== detailRequest || channelId !== currentDashboardChannelId) return;

        setDashboardEmpty('No se pudo consultar la emisión');
        status.textContent = 'Se reintentará automáticamente.';

        skipButton.disabled = true;

        console.error(
          'Error consultando emisión:',
          getErrorMessage(
            data,
            `HTTP ${res.status}`
          )
        );

        return;
      }

      const state = await res.json();
      if (request !== detailRequest || channelId !== currentDashboardChannelId) return;
      const ep = state.episode;

      if (!ep) {
        setDashboardEmpty(
          'Canal sin emisión activa'
        );
        status.textContent = '';

        skipButton.disabled = true;

        return;
      }

      document.getElementById(
        'dash-media'
      ).textContent = ep.media_type === 'movie'
        ? (ep.franchise || ep.media_title || '—')
        : (ep.media_title || '—');

      document.getElementById(
        'dash-episode'
      ).textContent = ep.media_type === 'movie'
        ? `Película${ep.franchise && ep.media_title ? ` — ${ep.media_title}` : ''}`
        : `${formatEpisodeDescriptor(ep)}${
            ep.episode_title ? ` — ${ep.episode_title}` : ''
          }`;

      detailClock = { channelId, offset: state.current_time, duration: state.duration, received: performance.now() };
      updateBroadcastClock();
      const nextChange = new Date(Date.parse(state.started_at) + state.duration * 1000);
      const transition = document.getElementById('dash-transition');
      transition.dateTime = nextChange.toISOString();
      transition.textContent = nextChange.toLocaleString();
      status.textContent = '';
      delay = Math.min(delay, Math.max(5000, state.remaining_time * 1000 + 250));

      if (state.next_episode) {
        const next = state.next_episode;

        document.getElementById(
          'dash-next'
        ).textContent = next.media_type === 'movie'
          ? `${next.franchise ? `${next.franchise} — ` : ''}${next.media_title} (Película)`
          : `${next.media_title} (${formatEpisodeDescriptor(next, true)})${
              next.episode_title ? ` — ${next.episode_title}` : ''
            }`;
      } else {
        document.getElementById(
          'dash-next'
        ).textContent =
          'Final de cola / sin siguiente episodio';
      }

      skipButton.disabled = skipInProgress;
    } catch (err) {
      if (request !== detailRequest || channelId !== currentDashboardChannelId) return;
      console.error(
        'Error cargando estado del canal:',
        err
      );

      setDashboardEmpty(
        'Error de conexión con la emisión'
      );
      status.textContent = 'Se reintentará automáticamente.';
      skipButton.disabled = true;
    } finally {
      if (request === detailRequest && dashboardVisible()) {
        broadcastTimer = setTimeout(loadSelectedChannelState, delay);
      }
    }
  }

  const dashboardChannelSelector =
    document.getElementById(
      'admin-dash-channel'
    );

  if (dashboardChannelSelector) {
    dashboardChannelSelector.addEventListener(
      'change',
      async (e) => {
        currentDashboardChannelId = Number(
          e.target.value
        );

        await loadSelectedChannelState();
      }
    );
  }

  const skipMediaItemButton =
    document.getElementById(
      'btn-skip-episode'
    );

  if (skipMediaItemButton) {
    skipMediaItemButton.addEventListener(
      'click',
      async () => {
        const channelId = Number(
          document.getElementById(
            'admin-dash-channel'
          ).value
        );

        if (
          !Number.isInteger(channelId) ||
          channelId <= 0
        ) {
          alert(
            'Selecciona un canal válido.'
          );

          return;
        }

        if (!await confirmAdminAction(
          'La emisión de este canal pasará inmediatamente al siguiente episodio.',
          'Saltar episodio', skipMediaItemButton
        )) return;

        const button =
          document.getElementById(
            'btn-skip-episode'
          );

        const originalText =
          button.textContent;

        skipInProgress = true;
        button.disabled = true;
        button.textContent = 'Saltando...';

        try {
          const res = await fetch(
            `/api/admin/channels/${channelId}/skip`,
            {
              method: 'POST',
              credentials: 'same-origin',
            }
          );

          if (handleAuthFailure(res)) {
            return;
          }

          const data =
            await readResponseData(res);

          if (!res.ok) {
            alert(
              getErrorMessage(
                data,
                'No se pudo saltar el episodio.'
              )
            );

            return;
          }

          if (dashboardVisible() && channelId === currentDashboardChannelId) {
            await loadSelectedChannelState();
          }

        } catch (err) {
          console.error(
            'Error al saltar episodio:',
            err
          );

          alert(
            'Error de conexión al intentar saltar el episodio.'
          );
        } finally {
          button.textContent =
            originalText;

          skipInProgress = false;
          button.disabled = detailClock?.channelId !== currentDashboardChannelId;
        }
      }
    );
  }

  // =========================================================
  // 2. GESTIÓN DE CANALES
  // =========================================================

  async function loadChannels({
    preserveSelection = true,
  } = {}) {
    if (channelOrderSaveInFlight) return channelsCache;
    const orderRevision = channelOrderRevision;
    const selector =
      document.getElementById(
        'admin-dash-channel'
      );

    const previousId =
      preserveSelection
        ? Number(
            selector?.value ||
              currentDashboardChannelId
          )
        : null;

    if (!channelsCache.length) setChannelsLoading();

    try {
      const res = await fetch(
        '/api/admin/channels',
        {
          credentials: 'same-origin',
          cache: 'no-store',
        }
      );

      if (handleAuthFailure(res)) {
        return [];
      }

      if (orderRevision !== channelOrderRevision) return channelsCache;
      if (!res.ok) {
        const data =
          await readResponseData(res);

        const message =
          getErrorMessage(
            data,
            'No se pudieron cargar los canales.'
          );

        const tbody =
          document.getElementById(
            'channels-tbody'
          );

        if (tbody) {
          tbody.innerHTML = `
            <tr>
              <td
                colspan="7"
                style="text-align:center; color:var(--theme-error-edge);"
              >
                ${escapeHtml(message)}
              </td>
            </tr>
          `;
        }

        return [];
      }

      const channels =
        await res.json();
      if (orderRevision !== channelOrderRevision) return channelsCache;

      channelsCache =
        Array.isArray(channels)
          ? channels
          : [];

      renderChannelsTable(
        channelsCache
      );

      populateDashboardChannelSelector(
        channelsCache,
        previousId
      );

      return channelsCache;
    } catch (err) {
      if (orderRevision !== channelOrderRevision) return channelsCache;
      console.error(
        'Error loading channels:',
        err
      );

      channelsCache = [];

      const tbody =
        document.getElementById(
          'channels-tbody'
        );

      if (tbody) {
        tbody.innerHTML = `
          <tr>
            <td
              colspan="7"
              style="text-align:center; color:var(--theme-error-edge);"
            >
              Error de conexión al cargar los canales.
            </td>
          </tr>
        `;
      }

      populateDashboardChannelSelector(
        [],
        null
      );

      return [];
    }
  }

  function populateDashboardChannelSelector(
    channels,
    preferredId
  ) {
    const selector =
      document.getElementById(
        'admin-dash-channel'
      );

    if (!selector) {
      return;
    }

    selector.innerHTML = '';

    if (!channels.length) {
      const option =
        document.createElement('option');

      option.value = '';
      option.textContent = 'Sin canales';

      selector.appendChild(option);

      selector.disabled = true;

      currentDashboardChannelId = null;

      const button =
        document.getElementById(
          'btn-skip-episode'
        );

      if (button) {
        button.disabled = true;
      }

      setDashboardEmpty(
        'No hay canales disponibles'
      );

      return;
    }

    selector.disabled = false;

    channels.forEach((channel) => {
      const option =
        document.createElement('option');

      option.value =
        String(channel.id);

      option.textContent =
        channel.name;

      selector.appendChild(option);
    });

    const preferredExists =
      channels.some(
        (channel) =>
          Number(channel.id) ===
          Number(preferredId)
      );

    const selectedId =
      preferredExists
        ? Number(preferredId)
        : Number(channels[0].id);

    selector.value =
      String(selectedId);

    currentDashboardChannelId =
      selectedId;
  }

  function contentLabel(type) {
    return type === 'movies' ? 'Películas' : 'Series';
  }

  function startModeLabel(mode) {
    if (mode === 'odd') return 'inicio impar';
    if (mode === 'even') return 'inicio par';
    return 'inicio cualquiera';
  }

  function renderChannelsTable(channels) {
    const tbody = document.getElementById('channels-tbody');
    if (!tbody) return;
    const focused = document.activeElement;
    const focusedId = tbody.contains(focused) ? Number(focused.closest('tr')?.dataset.channelId) : null;
    const focusedAction = focused?.matches('.channel-drag-handle') ? '.channel-drag-handle' : '.btn-config-channel';

    tbody.innerHTML = '';

    if (!channels.length) {
      tbody.innerHTML = `
        <tr>
          <td colspan="7" style="text-align:center; color:var(--text-muted);">
            No hay canales registrados.
          </td>
        </tr>`;
      if (focusedId) adminFocusFallback()?.focus();
      return;
    }

    channels.forEach((channel) => {
      const defaults = (channel.schedule_default || [])
        .map(contentLabel)
        .join(' + ') || '—';
      const slotText = channel.schedule_slots
        ? `${channel.schedule_slots} franja(s)`
        : 'Sin franjas';
      const tr = document.createElement('tr');
      tr.dataset.channelId = String(channel.id);
      tr.className = 'channel-row';
      tr.innerHTML = `
        <td class="channel-drag-cell"><button type="button" class="channel-drag-handle" aria-label="Reordenar ${escapeHtml(channel.name)}" aria-describedby="channel-order-help" title="Reordenar"><span class="ui-icon" data-lucide="grip-vertical" aria-hidden="true"></span></button></td>
        <td class="numeric-cell">${channel.id}</td>
        <td><strong>${escapeHtml(channel.name)}</strong>${channel.sensitive_content ? ' <span class="badge-tag">Sensible</span>' : ''}</td>
        <td>${escapeHtml(channel.folder_name || channel.name)}</td>
        <td><span class="portable-status">Portable</span></td>
        <td>${escapeHtml(defaults)} <span class="text-muted">• ${escapeHtml(slotText)}</span></td>
        <td>
          <button type="button" class="btn-sm btn-outline btn-config-channel" data-channel-id="${channel.id}">
            <span class="ui-icon" data-lucide="settings" aria-hidden="true"></span> Administrar
          </button>
        </td>`;
      tbody.appendChild(tr);
    });

    renderIcons();
    attachChannelActionListeners();
    attachChannelReorder(tbody);
    if (focusedId) {
      (tbody.querySelector(`[data-channel-id="${focusedId}"] ${focusedAction}`) || adminFocusFallback())?.focus();
    }
  }

  function attachChannelReorder(tbody) {
    let dragging = null;
    let pointerId = null;
    const status = document.getElementById('channel-order-status');

    const clear = () => {
      if (dragging) dragging.classList.remove('channel-row-dragging');
      tbody.querySelectorAll('.channel-row-drop-target').forEach((row) => row.classList.remove('channel-row-drop-target'));
      dragging = null;
      pointerId = null;
    };

    const save = async () => {
      if (channelOrderSaveInFlight) return;
      const ids = Array.from(tbody.querySelectorAll('tr[data-channel-id]')).map((row) => Number(row.dataset.channelId));
      const previous = channelsCache.map((channel) => Number(channel.id));
      if (ids.length !== previous.length || ids.every((id, index) => id === previous[index])) return;
      channelOrderSaveInFlight = true;
      channelOrderRevision++;
      status.textContent = 'Guardando orden de canales…';
      try {
        const res = await fetch('/api/admin/channels/order', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ channel_ids: ids }),
        });
        if (handleAuthFailure(res)) return;
        if (!res.ok) {
          const data = await readResponseData(res);
          throw new Error(getErrorMessage(data, 'No se pudo guardar el orden de los canales.'));
        }
        channelsCache = await res.json();
        populateDashboardChannelSelector(channelsCache, currentDashboardChannelId);
        renderLibrary();
        status.textContent = 'Orden de canales guardado.';
      } catch (err) {
        console.error('Error saving channel order:', err);
        status.textContent = err.message || 'No se pudo guardar el orden de los canales.';
      } finally {
        renderChannelsTable(channelsCache);
        channelOrderSaveInFlight = false;
      }
    };

    tbody.querySelectorAll('.channel-drag-handle').forEach((handle) => {
      handle.addEventListener('keydown', (event) => {
        if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
        event.preventDefault();
        if (channelOrderSaveInFlight || dragging) return;
        const row = handle.closest('tr[data-channel-id]');
        const target = event.key === 'ArrowUp' ? row.previousElementSibling : row.nextElementSibling;
        if (!target) return;
        if (event.key === 'ArrowUp') target.before(row);
        else target.after(row);
        handle.focus();
        save();
      });
      handle.addEventListener('pointerdown', (event) => {
        if (channelOrderSaveInFlight) return;
        event.preventDefault();
        dragging = handle.closest('tr[data-channel-id]');
        if (!dragging) return;
        pointerId = event.pointerId;
        handle.setPointerCapture?.(pointerId);
        dragging.classList.add('channel-row-dragging');
      });
      handle.addEventListener('pointermove', (event) => {
        if (!dragging || pointerId !== event.pointerId) return;
        const target = document.elementFromPoint(event.clientX, event.clientY)?.closest('tr[data-channel-id]');
        tbody.querySelectorAll('.channel-row-drop-target').forEach((row) => row.classList.remove('channel-row-drop-target'));
        if (!target || target === dragging || !tbody.contains(target)) return;
        target.classList.add('channel-row-drop-target');
        const rect = target.getBoundingClientRect();
        if (event.clientY < rect.top + rect.height / 2) tbody.insertBefore(dragging, target);
        else tbody.insertBefore(dragging, target.nextSibling);
      });
      handle.addEventListener('pointerup', async (event) => {
        if (pointerId !== event.pointerId) return;
        clear();
        await save();
      });
      handle.addEventListener('pointercancel', () => {
        clear();
        renderChannelsTable(channelsCache);
      });
    });
  }

  function attachChannelActionListeners() {
    document.querySelectorAll('.btn-config-channel').forEach((btn) => {
      btn.addEventListener('click', () => {
        const channelId = Number(btn.dataset.channelId);
        if (Number.isInteger(channelId) && channelId > 0) {
          openChannelConfigModal(channelId, btn);
        }
      });
    });
  }

  function setPortableConfigError(elementId, message = '') {
    const box = document.getElementById(elementId);
    if (!box) return;
    box.textContent = message;
    box.classList.toggle('hidden', !message);
  }

  const scheduleWeekdays = [
    ['monday', 'Lun'], ['tuesday', 'Mar'], ['wednesday', 'Mié'], ['thursday', 'Jue'],
    ['friday', 'Vie'], ['saturday', 'Sáb'], ['sunday', 'Dom'],
  ];

  function playbackModeLabel(mode) {
    return mode === 'sequential' ? 'secuencial' : 'aleatorio';
  }

  function checkedProgrammingOptions(items, selectedValues, cssClass, valueKey, labelBuilder) {
    const selected = new Set(Array.isArray(selectedValues) ? selectedValues : []);
    const known = new Set();
    const options = [];

    items.forEach((item) => {
      const value = item[valueKey];
      known.add(value);
      options.push(`
        <label class="schedule-filter-option">
          <input type="checkbox" class="${cssClass}" value="${escapeHtml(value)}" ${selected.has(value) ? 'checked' : ''} />
          <span>${escapeHtml(labelBuilder(item))}</span>
        </label>`);
    });

    selected.forEach((value) => {
      if (known.has(value)) return;
      options.push(`
        <label class="schedule-filter-option schedule-filter-missing">
          <input type="checkbox" class="${cssClass}" value="${escapeHtml(value)}" checked />
          <span>${escapeHtml(value)} <small>(no encontrado actualmente)</small></span>
        </label>`);
    });

    return options.length
      ? options.join('')
      : '<span class="schedule-filter-empty">Sin contenido disponible.</span>';
  }

  function normalizeSlotProgramming(data) {
    if (data?.programming) {
      return {
        series: {
          mode: data.programming.series?.mode || 'all',
          items: Array.isArray(data.programming.series?.items) ? data.programming.series.items : [],
        },
        movies: {
          mode: data.programming.movies?.mode || 'all',
          franchises: Array.isArray(data.programming.movies?.franchises) ? data.programming.movies.franchises : [],
          movies: Array.isArray(data.programming.movies?.movies) ? data.programming.movies.movies : [],
        },
      };
    }

    // Compatibility with channels created before the unified programming model.
    const content = new Set(Array.isArray(data?.content) ? data.content : ['series', 'movies']);
    const seriesInclude = Array.isArray(data?.series_include) ? data.series_include : [];
    const seriesExclude = new Set(Array.isArray(data?.series_exclude) ? data.series_exclude : []);
    let seriesRule;
    if (!content.has('series')) {
      seriesRule = { mode: 'off', items: [] };
    } else if (seriesInclude.length) {
      const effective = seriesInclude.filter((value) => !seriesExclude.has(value));
      seriesRule = effective.length ? { mode: 'only', items: effective } : { mode: 'all', items: [] };
    } else if (seriesExclude.size) {
      seriesRule = { mode: 'except', items: Array.from(seriesExclude) };
    } else {
      seriesRule = { mode: 'all', items: [] };
    }

    const franchiseInclude = Array.isArray(data?.franchise_include) ? data.franchise_include : [];
    const movieInclude = Array.isArray(data?.movie_include) ? data.movie_include : [];
    let movieRule;
    if (!content.has('movies')) {
      movieRule = { mode: 'off', franchises: [], movies: [] };
    } else if (franchiseInclude.length || movieInclude.length) {
      movieRule = { mode: 'only', franchises: franchiseInclude, movies: movieInclude };
    } else {
      movieRule = { mode: 'all', franchises: [], movies: [] };
    }
    return { series: seriesRule, movies: movieRule };
  }

  function scheduleModeOptions(selected) {
    const options = [
      ['off', 'No emitir'],
      ['all', 'Todo'],
      ['only', 'Solo seleccionados'],
      ['except', 'Todo excepto seleccionados'],
    ];
    return options.map(([value, label]) =>
      `<option value="${value}" ${selected === value ? 'selected' : ''}>${label}</option>`
    ).join('');
  }

  function updateScheduleProgrammingVisibility(row) {
    if (!row) return;
    const seriesMode = row.querySelector('.schedule-series-mode')?.value || 'off';
    const moviesMode = row.querySelector('.schedule-movies-mode')?.value || 'off';
    const seriesList = row.querySelector('.schedule-series-selection');
    const moviesList = row.querySelector('.schedule-movies-selection');
    const weights = row.querySelector('.schedule-slot-weights');

    seriesList?.classList.toggle('hidden', !['only', 'except'].includes(seriesMode));
    moviesList?.classList.toggle('hidden', !['only', 'except'].includes(moviesMode));
    weights?.classList.toggle('hidden', seriesMode === 'off' || moviesMode === 'off');
  }

  function createScheduleSlot(slot = null) {
    const container = document.getElementById('schedule-slots-container');
    if (!container) return;

    const data = slot || {
      start: '18:00',
      end: '22:00',
      days: scheduleWeekdays.map(([value]) => value),
      programming: {
        series: { mode: 'all', items: [] },
        movies: { mode: 'all', franchises: [], movies: [] },
      },
      weights: { series: 1, movies: 1 },
    };
    const programming = normalizeSlotProgramming(data);
    const selectedDays = new Set(Array.isArray(data.days) && data.days.length
      ? data.days
      : scheduleWeekdays.map(([value]) => value));
    const series = Array.isArray(activeChannelConfiguration?.series) ? activeChannelConfiguration.series : [];
    const franchises = Array.isArray(activeChannelConfiguration?.franchises) ? activeChannelConfiguration.franchises : [];
    const looseMovies = Array.isArray(activeChannelConfiguration?.loose_movie_items) ? activeChannelConfiguration.loose_movie_items : [];

    const row = document.createElement('div');
    row.className = 'schedule-slot';
    row.innerHTML = `
      <div class="schedule-slot-main">
        <label class="schedule-time-field">
          <span>Desde</span>
          <input class="schedule-start" type="time" required value="${escapeHtml(data.start || '18:00')}" />
        </label>
        <label class="schedule-time-field">
          <span>Hasta</span>
          <input class="schedule-end" type="time" required value="${escapeHtml(data.end || '22:00')}" />
        </label>
        <div class="action-buttons">
          <button type="button" class="btn-sm btn-outline schedule-move-up" title="Mover arriba">↑</button>
          <button type="button" class="btn-sm btn-outline schedule-move-down" title="Mover abajo">↓</button>
          <button type="button" class="btn-sm btn-danger schedule-remove">Eliminar</button>
        </div>
      </div>

      <div class="schedule-slot-details">
        <div class="schedule-days-block">
          <span class="schedule-detail-label">Días</span>
          <div class="schedule-days">
            ${scheduleWeekdays.map(([value, label]) => `
              <label class="schedule-day">
                <input type="checkbox" class="schedule-day-input" value="${value}" ${selectedDays.has(value) ? 'checked' : ''} />
                <span>${label}</span>
              </label>`).join('')}
          </div>
          <small class="text-muted">En una franja que cruza medianoche, los días indican cuándo comienza la franja.</small>
        </div>

        <div class="schedule-programming-panel">
          <div class="schedule-programming-heading">
            <span class="schedule-detail-label">Programación de esta franja</span>
            <small class="text-muted">Cada tipo usa una sola regla. No existen combinaciones contradictorias de incluir y excluir.</small>
          </div>

          <div class="schedule-programming-grid">
            <div class="schedule-program-card">
              <label class="schedule-program-mode">
                <span>Series</span>
                <select class="schedule-series-mode">
                  ${scheduleModeOptions(programming.series.mode)}
                </select>
              </label>
              <div class="schedule-series-selection">
                <small class="text-muted">Marca las series a las que se aplica la regla elegida.</small>
                <div class="schedule-filter-list">
                  ${checkedProgrammingOptions(series, programming.series.items, 'schedule-series-item', 'relative_dir', (item) => item.name)}
                </div>
              </div>
            </div>

            <div class="schedule-program-card">
              <label class="schedule-program-mode">
                <span>Películas</span>
                <select class="schedule-movies-mode">
                  ${scheduleModeOptions(programming.movies.mode)}
                </select>
              </label>
              <div class="schedule-movies-selection">
                <small class="text-muted">La misma regla se aplica a las franquicias y películas sueltas seleccionadas.</small>
                <div class="schedule-filter-columns">
                  <div>
                    <span class="schedule-detail-label">Franquicias</span>
                    <div class="schedule-filter-list">
                      ${checkedProgrammingOptions(franchises, programming.movies.franchises, 'schedule-franchise-item', 'relative_dir', (item) => item.name)}
                    </div>
                  </div>
                  <div>
                    <span class="schedule-detail-label">Películas sueltas</span>
                    <div class="schedule-filter-list">
                      ${checkedProgrammingOptions(looseMovies, programming.movies.movies, 'schedule-movie-item', 'relative_path', (item) => item.name)}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div class="schedule-weight-grid schedule-slot-weights">
            <label>
              <span>Peso de Series</span>
              <input class="schedule-weight-series" type="number" min="1" max="1000" step="1" value="${Number(data.weights?.series || 1)}" />
            </label>
            <label>
              <span>Peso de Películas</span>
              <input class="schedule-weight-movies" type="number" min="1" max="1000" step="1" value="${Number(data.weights?.movies || 1)}" />
            </label>
            <small class="text-muted schedule-weight-help">Los pesos solo se usan cuando Series y Películas están habilitadas simultáneamente.</small>
          </div>
        </div>
      </div>`;

    container.appendChild(row);
    updateScheduleProgrammingVisibility(row);
    renderScheduleEmptyState();
  }

  function renderScheduleEmptyState() {
    const container = document.getElementById('schedule-slots-container');
    if (!container) return;

    const rows = container.querySelectorAll('.schedule-slot');
    const existingEmpty = container.querySelector('.schedule-empty');
    if (rows.length === 0 && !existingEmpty) {
      const empty = document.createElement('div');
      empty.className = 'schedule-empty';
      empty.textContent = 'Sin franjas: el canal usará la programación predeterminada durante todo el día.';
      container.appendChild(empty);
    } else if (rows.length > 0 && existingEmpty) {
      existingEmpty.remove();
    }
  }

  function renderPortableContentLists(configData) {
    const seriesContainer = document.getElementById('config-series-list');
    const franchiseContainer = document.getElementById('config-franchises-list');
    const looseMoviesContainer = document.getElementById('config-loose-movies-list');
    const looseMoviesText = document.getElementById('config-loose-movies');

    if (seriesContainer) {
      const series = Array.isArray(configData.series) ? configData.series : [];
      seriesContainer.innerHTML = series.length
        ? series.map((item) => {
            const cfg = item.config || {};
            const perAiring = Number(cfg.episodes_per_airing || 1);
            const mode = cfg.start_episode?.mode || 'any';
            const playback = cfg.playback?.mode || 'random';
            const weight = Number(cfg.selection_weight || 1);
            return `
              <div class="portable-config-item">
                <div class="portable-config-summary">
                  <strong>${escapeHtml(item.name)}</strong>
                  <span class="portable-config-meta">${Number(item.episode_count || 0)} episodio(s)</span>
                  <span class="portable-config-rule">${perAiring} por emisión • ${escapeHtml(startModeLabel(mode))} • ${escapeHtml(playbackModeLabel(playback))} • peso ${weight}</span>
                </div>
                <button type="button" class="btn-sm btn-outline btn-config-series" data-relative-dir="${escapeHtml(item.relative_dir)}">Configurar</button>
              </div>`;
          }).join('')
        : '<div class="schedule-empty">Este canal todavía no contiene series.</div>';
    }

    if (franchiseContainer) {
      const franchises = Array.isArray(configData.franchises) ? configData.franchises : [];
      franchiseContainer.innerHTML = franchises.length
        ? franchises.map((item) => {
            const playback = item.config?.playback?.mode || 'random';
            const weight = Number(item.config?.selection_weight || 1);
            return `
              <div class="portable-config-item">
                <div class="portable-config-summary">
                  <strong>${escapeHtml(item.name)}</strong>
                  <span class="portable-config-meta">Carpeta: ${escapeHtml(item.folder_name)} • ${Number(item.movie_count || 0)} película(s)</span>
                  <span class="portable-config-rule">${escapeHtml(playbackModeLabel(playback))} • peso ${weight}</span>
                </div>
                <button type="button" class="btn-sm btn-outline btn-config-franchise" data-relative-dir="${escapeHtml(item.relative_dir)}">Configurar</button>
              </div>`;
          }).join('')
        : '<div class="schedule-empty">Este canal no contiene franquicias de películas.</div>';
    }

    const looseMovies = Array.isArray(configData.loose_movie_items) ? configData.loose_movie_items : [];
    if (looseMoviesContainer) {
      looseMoviesContainer.innerHTML = looseMovies.length
        ? looseMovies.map((item) => `
            <label class="loose-movie-weight-row">
              <span>
                <strong>${escapeHtml(item.name)}</strong>
                <small>${escapeHtml(item.relative_path)}</small>
              </span>
              <span class="loose-movie-weight-control">
                Peso
                <input type="number" class="config-loose-movie-weight" data-relative-path="${escapeHtml(item.relative_path)}" min="1" max="1000" step="1" value="${Number(item.weight || 1)}" />
              </span>
            </label>`).join('')
        : '<div class="schedule-empty">No hay películas sueltas en este canal.</div>';
    }
    if (looseMoviesText) {
      looseMoviesText.textContent = looseMovies.length
        ? 'El peso de cada película suelta se guarda en channel.yaml. Se aplica cuando compite con otras películas o franquicias.'
        : '';
    }

    document.querySelectorAll('.btn-config-series').forEach((btn) => {
      btn.addEventListener('click', () => openSeriesConfigModal(btn.dataset.relativeDir, btn));
    });
    document.querySelectorAll('.btn-config-franchise').forEach((btn) => {
      btn.addEventListener('click', () => openFranchiseConfigModal(btn.dataset.relativeDir, btn));
    });
  }

  function renderChannelConfiguration(configData) {
    activeChannelConfiguration = configData;
    const channelConfig = configData.channel || {};
    const schedule = channelConfig.schedule || {};

    document.getElementById('config-channel-id').value = configData.channel_id;
    document.getElementById('config-channel-name').textContent = channelConfig.name || '—';
    document.getElementById('config-channel-display-name').value = channelConfig.name || '';
    document.getElementById('config-default-series').checked = (schedule.default || []).includes('series');
    document.getElementById('config-default-movies').checked = (schedule.default || []).includes('movies');
    document.getElementById('config-default-weight-series').value = Number(schedule.default_weights?.series || 1);
    document.getElementById('config-default-weight-movies').value = Number(schedule.default_weights?.movies || 1);
    document.getElementById('config-sensitive-content').checked = Boolean(channelConfig.sensitive_content);

    const slotsContainer = document.getElementById('schedule-slots-container');
    if (slotsContainer) slotsContainer.innerHTML = '';
    (schedule.slots || []).forEach((slot) => createScheduleSlot(slot));
    renderScheduleEmptyState();
    renderPortableContentLists(configData);
  }

  async function openChannelConfigModal(channelId, opener) {
    const modal = document.getElementById('modal-config-channel');
    if (!modal) return;

    const requestId = ++channelConfigurationRequest;
    activeChannelConfiguration = null;
    const form = document.getElementById('form-config-channel');
    const save = dialogSaveChannelButton();
    form.inert = true;
    save.disabled = true;
    form.reset();
    document.getElementById('config-channel-id').value = '';
    const channel = channelsCache.find((item) => Number(item.id) === Number(channelId));
    document.getElementById('config-channel-name').textContent = channel?.name || 'Cargando…';
    document.getElementById('config-series-list').innerHTML = '<div class="schedule-empty">Cargando series…</div>';
    document.getElementById('config-franchises-list').innerHTML = '<div class="schedule-empty">Cargando franquicias…</div>';
    document.getElementById('config-loose-movies-list').innerHTML = '<div class="schedule-empty">Cargando películas…</div>';
    document.getElementById('config-loose-movies').textContent = '';
    document.getElementById('schedule-slots-container').innerHTML = '<div class="schedule-empty">Cargando horario…</div>';
    setPortableConfigError('config-channel-error');
    document.getElementById('config-channel-success')?.classList.add('hidden');
    showAdminDialog(modal, opener);

    try {
      const res = await fetch(`/api/admin/channels/${channelId}/configuration`, {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (handleAuthFailure(res)) return;
      const data = await readResponseData(res);
      if (requestId !== channelConfigurationRequest || !modal.open) return;
      if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo cargar la configuración del canal.'));
      renderChannelConfiguration(data);
      form.inert = false;
      save.disabled = false;
    } catch (err) {
      if (requestId !== channelConfigurationRequest || !modal.open) return;
      setPortableConfigError('config-channel-error', err.message || 'No se pudo cargar la configuración del canal.');
    }
  }

  function dialogSaveChannelButton() {
    return document.querySelector('button[form="form-config-channel"]');
  }

  const addScheduleSlotButton = document.getElementById('btn-add-schedule-slot');
  if (addScheduleSlotButton) {
    addScheduleSlotButton.addEventListener('click', () => createScheduleSlot());
  }

  const scheduleSlotsContainer = document.getElementById('schedule-slots-container');
  if (scheduleSlotsContainer) {
    scheduleSlotsContainer.addEventListener('click', (e) => {
      const row = e.target.closest('.schedule-slot');
      if (!row) return;
      if (e.target.closest('.schedule-remove')) {
        row.remove();
        renderScheduleEmptyState();
        return;
      }
      if (e.target.closest('.schedule-move-up')) {
        const previous = row.previousElementSibling;
        if (previous?.classList.contains('schedule-slot')) {
          scheduleSlotsContainer.insertBefore(row, previous);
        }
        return;
      }
      if (e.target.closest('.schedule-move-down')) {
        const next = row.nextElementSibling;
        if (next?.classList.contains('schedule-slot')) {
          scheduleSlotsContainer.insertBefore(next, row);
        }
      }
    });
  }

  if (scheduleSlotsContainer) {
    scheduleSlotsContainer.addEventListener('change', (e) => {
      if (!e.target.matches('.schedule-series-mode, .schedule-movies-mode')) return;
      updateScheduleProgrammingVisibility(e.target.closest('.schedule-slot'));
    });
  }

  function checkedValues(row, selector) {
    return Array.from(row.querySelectorAll(`${selector}:checked`)).map((input) => input.value);
  }

  function collectChannelSchedule() {
    const defaultContent = [];
    if (document.getElementById('config-default-series').checked) defaultContent.push('series');
    if (document.getElementById('config-default-movies').checked) defaultContent.push('movies');
    if (!defaultContent.length) {
      throw new Error('La programación predeterminada debe permitir series, películas o ambas.');
    }
    const defaultSeriesWeight = Number(document.getElementById('config-default-weight-series').value);
    const defaultMoviesWeight = Number(document.getElementById('config-default-weight-movies').value);
    if (!Number.isInteger(defaultSeriesWeight) || defaultSeriesWeight < 1 || defaultSeriesWeight > 1000 ||
        !Number.isInteger(defaultMoviesWeight) || defaultMoviesWeight < 1 || defaultMoviesWeight > 1000) {
      throw new Error('Los pesos predeterminados deben ser enteros entre 1 y 1000.');
    }

    const slots = [];
    document.querySelectorAll('#schedule-slots-container .schedule-slot').forEach((row, index) => {
      const start = row.querySelector('.schedule-start')?.value;
      const end = row.querySelector('.schedule-end')?.value;
      const days = checkedValues(row, '.schedule-day-input');
      const seriesMode = row.querySelector('.schedule-series-mode')?.value || 'off';
      const moviesMode = row.querySelector('.schedule-movies-mode')?.value || 'off';
      const seriesItems = checkedValues(row, '.schedule-series-item');
      const franchiseItems = checkedValues(row, '.schedule-franchise-item');
      const movieItems = checkedValues(row, '.schedule-movie-item');
      const seriesWeight = Number(row.querySelector('.schedule-weight-series')?.value || 1);
      const moviesWeight = Number(row.querySelector('.schedule-weight-movies')?.value || 1);

      if (!start || !end) throw new Error(`Completa la hora de inicio y fin de la franja ${index + 1}.`);
      if (!days.length) throw new Error(`La franja ${index + 1} debe aplicarse al menos a un día.`);
      if (seriesMode === 'off' && moviesMode === 'off') {
        throw new Error(`La franja ${index + 1} debe emitir Series, Películas o ambas.`);
      }
      if (['only', 'except'].includes(seriesMode) && !seriesItems.length) {
        throw new Error(`Selecciona al menos una serie para la regla de Series de la franja ${index + 1}.`);
      }
      if (['only', 'except'].includes(moviesMode) && !franchiseItems.length && !movieItems.length) {
        throw new Error(`Selecciona al menos una franquicia o película para la regla de Películas de la franja ${index + 1}.`);
      }
      if (!Number.isInteger(seriesWeight) || seriesWeight < 1 || seriesWeight > 1000 ||
          !Number.isInteger(moviesWeight) || moviesWeight < 1 || moviesWeight > 1000) {
        throw new Error(`Los pesos de la franja ${index + 1} deben ser enteros entre 1 y 1000.`);
      }

      slots.push({
        start,
        end,
        days,
        programming: {
          series: {
            mode: seriesMode,
            items: ['only', 'except'].includes(seriesMode) ? seriesItems : [],
          },
          movies: {
            mode: moviesMode,
            franchises: ['only', 'except'].includes(moviesMode) ? franchiseItems : [],
            movies: ['only', 'except'].includes(moviesMode) ? movieItems : [],
          },
        },
        weights: { series: seriesWeight, movies: moviesWeight },
      });
    });

    return {
      default: defaultContent,
      default_weights: { series: defaultSeriesWeight, movies: defaultMoviesWeight },
      slots,
    };
  }

  function collectLooseMovieWeights() {
    const result = {};
    document.querySelectorAll('.config-loose-movie-weight').forEach((input) => {
      const relativePath = input.dataset.relativePath;
      const weight = Number(input.value);
      if (!relativePath) return;
      if (!Number.isInteger(weight) || weight < 1 || weight > 1000) {
        throw new Error(`El peso de “${relativePath}” debe ser un entero entre 1 y 1000.`);
      }
      result[relativePath] = weight;
    });
    return result;
  }

  const configChannelForm = document.getElementById('form-config-channel');
  if (configChannelForm) {
    configChannelForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (!activeChannelConfiguration || configChannelForm.inert) return;
      const requestId = channelConfigurationRequest;
      const dialog = configChannelForm.closest('dialog');
      const channelId = Number(document.getElementById('config-channel-id').value);
      const name = document.getElementById('config-channel-display-name').value.trim();
      const sensitiveContent = document.getElementById('config-sensitive-content').checked;
      const submitButton = e.submitter;
      setPortableConfigError('config-channel-error');
      document.getElementById('config-channel-success')?.classList.add('hidden');

      if (!Number.isInteger(channelId) || channelId <= 0) {
        setPortableConfigError('config-channel-error', 'ID de canal inválido.');
        return;
      }
      if (!name) {
        setPortableConfigError('config-channel-error', 'El nombre del canal no puede estar vacío.');
        return;
      }

      let schedule;
      let looseMovieWeights;
      try {
        schedule = collectChannelSchedule();
        looseMovieWeights = collectLooseMovieWeights();
      } catch (err) {
        setPortableConfigError('config-channel-error', err.message);
        return;
      }

      if (submitButton) submitButton.disabled = true;
      try {
        const res = await fetch(`/api/admin/channels/${channelId}/configuration`, {
          method: 'PUT',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            version: 1,
            name,
            sensitive_content: sensitiveContent,
            schedule,
            loose_movie_weights: looseMovieWeights,
          }),
        });
        if (handleAuthFailure(res)) return;
        const data = await readResponseData(res);
        if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo guardar la configuración del canal.'));

        if (requestId === channelConfigurationRequest && dialog.open) {
          renderChannelConfiguration(data);
          document.getElementById('config-channel-success')?.classList.remove('hidden');
        }
        await loadChannels({ preserveSelection: true });
        await loadSelectedChannelState();
      } catch (err) {
        if (requestId === channelConfigurationRequest && dialog.open) {
          setPortableConfigError('config-channel-error', err.message || 'No se pudo guardar la configuración del canal.');
        }
      } finally {
        if (submitButton && requestId === channelConfigurationRequest) submitButton.disabled = false;
      }
    });
  }

  function openSeriesConfigModal(relativeDir, opener) {
    if (!activeChannelConfiguration) return;
    const item = (activeChannelConfiguration.series || []).find((entry) => entry.relative_dir === relativeDir);
    if (!item) return;

    const cfg = item.config || {};
    document.getElementById('config-series-channel-id').value = activeChannelConfiguration.channel_id;
    document.getElementById('config-series-relative-dir').value = item.relative_dir;
    document.getElementById('config-series-name').textContent = item.name;
    document.getElementById('config-series-display-name').value = cfg.name || item.name;
    document.getElementById('config-series-meta').textContent = `${Number(item.episode_count || 0)} episodio(s) detectado(s)`;
    document.getElementById('config-series-episodes-per-airing').value = Number(cfg.episodes_per_airing || 1);
    document.getElementById('config-series-start-mode').value = cfg.start_episode?.mode || 'any';
    document.getElementById('config-series-playback-mode').value = cfg.playback?.mode || 'random';
    document.getElementById('config-series-selection-weight').value = Number(cfg.selection_weight || 1);
    setPortableConfigError('config-series-error');
    showAdminDialog(document.getElementById('modal-config-series'), opener);
  }

  const configSeriesForm = document.getElementById('form-config-series');
  if (configSeriesForm) {
    configSeriesForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const channelId = Number(document.getElementById('config-series-channel-id').value);
      const relativeDir = document.getElementById('config-series-relative-dir').value;
      const displayName = document.getElementById('config-series-display-name').value.trim();
      const episodesPerAiring = Number(document.getElementById('config-series-episodes-per-airing').value);
      const startMode = document.getElementById('config-series-start-mode').value;
      const playbackMode = document.getElementById('config-series-playback-mode').value;
      const selectionWeight = Number(document.getElementById('config-series-selection-weight').value);
      const submitButton = e.submitter;
      setPortableConfigError('config-series-error');

      if (!displayName) {
        setPortableConfigError('config-series-error', 'El nombre visible de la serie es obligatorio.');
        return;
      }

      if (!Number.isInteger(episodesPerAiring) || episodesPerAiring < 1 || episodesPerAiring > 100) {
        setPortableConfigError('config-series-error', 'Episodios por emisión debe estar entre 1 y 100.');
        return;
      }
      if (!['random', 'sequential'].includes(playbackMode)) {
        setPortableConfigError('config-series-error', 'Modo de reproducción inválido.');
        return;
      }
      if (!Number.isInteger(selectionWeight) || selectionWeight < 1 || selectionWeight > 1000) {
        setPortableConfigError('config-series-error', 'El peso debe estar entre 1 y 1000.');
        return;
      }

      if (submitButton) submitButton.disabled = true;
      try {
        const res = await fetch(`/api/admin/channels/${channelId}/series/configuration`, {
          method: 'PUT',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            relative_dir: relativeDir,
            config: {
              version: 1,
              name: displayName,
              episodes_per_airing: episodesPerAiring,
              start_episode: { mode: startMode },
              playback: { mode: playbackMode },
              selection_weight: selectionWeight,
            },
          }),
        });
        if (handleAuthFailure(res)) return;
        const data = await readResponseData(res);
        if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo guardar la configuración de la serie.'));

        activeChannelConfiguration = data;
        renderPortableContentLists(data);
        closeAdminDialog(document.getElementById('modal-config-series'));
        await loadSelectedChannelState();
      } catch (err) {
        setPortableConfigError('config-series-error', err.message || 'No se pudo guardar la configuración de la serie.');
      } finally {
        if (submitButton) submitButton.disabled = false;
      }
    });
  }

  function openFranchiseConfigModal(relativeDir, opener) {
    if (!activeChannelConfiguration) return;
    const item = (activeChannelConfiguration.franchises || []).find((entry) => entry.relative_dir === relativeDir);
    if (!item) return;

    document.getElementById('config-franchise-channel-id').value = activeChannelConfiguration.channel_id;
    document.getElementById('config-franchise-relative-dir').value = item.relative_dir;
    document.getElementById('config-franchise-title-name').textContent = item.name;
    document.getElementById('config-franchise-meta').textContent = `${Number(item.movie_count || 0)} película(s) • carpeta ${item.folder_name}`;
    document.getElementById('config-franchise-name').value = item.config?.name || item.name;
    document.getElementById('config-franchise-playback-mode').value = item.config?.playback?.mode || 'random';
    document.getElementById('config-franchise-selection-weight').value = Number(item.config?.selection_weight || 1);
    setPortableConfigError('config-franchise-error');
    showAdminDialog(document.getElementById('modal-config-franchise'), opener);
  }

  const configFranchiseForm = document.getElementById('form-config-franchise');
  if (configFranchiseForm) {
    configFranchiseForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const channelId = Number(document.getElementById('config-franchise-channel-id').value);
      const relativeDir = document.getElementById('config-franchise-relative-dir').value;
      const name = document.getElementById('config-franchise-name').value.trim();
      const playbackMode = document.getElementById('config-franchise-playback-mode').value;
      const selectionWeight = Number(document.getElementById('config-franchise-selection-weight').value);
      const submitButton = e.submitter;
      setPortableConfigError('config-franchise-error');

      if (!name) {
        setPortableConfigError('config-franchise-error', 'El nombre de la franquicia no puede estar vacío.');
        return;
      }
      if (!['random', 'sequential'].includes(playbackMode)) {
        setPortableConfigError('config-franchise-error', 'Modo de reproducción inválido.');
        return;
      }
      if (!Number.isInteger(selectionWeight) || selectionWeight < 1 || selectionWeight > 1000) {
        setPortableConfigError('config-franchise-error', 'El peso debe estar entre 1 y 1000.');
        return;
      }

      if (submitButton) submitButton.disabled = true;
      try {
        const res = await fetch(`/api/admin/channels/${channelId}/franchises/configuration`, {
          method: 'PUT',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            relative_dir: relativeDir,
            config: {
              version: 1,
              name,
              playback: { mode: playbackMode },
              selection_weight: selectionWeight,
            },
          }),
        });
        if (handleAuthFailure(res)) return;
        const data = await readResponseData(res);
        if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo guardar la franquicia.'));

        activeChannelConfiguration = data;
        renderPortableContentLists(data);
        closeAdminDialog(document.getElementById('modal-config-franchise'));
        await loadLibrary();
        await loadSelectedChannelState();
      } catch (err) {
        setPortableConfigError('config-franchise-error', err.message || 'No se pudo guardar la franquicia.');
      } finally {
        if (submitButton) submitButton.disabled = false;
      }
    });
  }

  // =========================================================
  // 3. GESTIÓN DE USUARIOS
  // =========================================================

  async function accountRequest(url, options) {
    const response = await fetch('/api/admin' + url, options);
    if (handleAuthFailure(response)) throw new Error('La sesión ha terminado.');
    if (response.status === 204) return;
    const data = await response.json();
    if (!response.ok) {
      throw new Error(typeof data.detail === 'string' ? data.detail : 'Revisa los valores e inténtalo de nuevo.');
    }
    return data;
  }

  const policyModal = document.getElementById('modal-account-policy');
  const policyForm = document.getElementById('form-account-policy');
  const policySave = policyForm.querySelector('[type="submit"]');
  const policyStatus = document.getElementById('account-policy-status');
  const idleUnit = document.getElementById('account-idle-unit');
  const idleAmount = document.getElementById('account-idle-amount');
  const passwordMinimum = document.getElementById('account-password-min');

  function updateIdleInput() {
    idleAmount.disabled = idleUnit.value === 'none';
    idleAmount.hidden = idleAmount.disabled;
    idleAmount.max = Math.floor(525600 / Number(idleUnit.value)) || 525600;
  }

  idleUnit.addEventListener('change', updateIdleInput);
  document.getElementById('btn-account-policy').addEventListener('click', async (event) => {
    showAdminDialog(policyModal, event.currentTarget);
    policySave.disabled = true;
    policyStatus.textContent = 'Cargando…';
    try {
      const policy = await accountRequest('/account-policy');
      const minutes = policy.idle_minutes;
      const unit = minutes === null ? 'none' : String([1440, 60, 1].find((value) => minutes % value === 0));
      idleUnit.value = unit;
      idleAmount.value = minutes === null ? 1 : minutes / Number(unit);
      updateIdleInput();
      passwordMinimum.value = policy.min_password_length;
      document.getElementById('account-absolute-limit').textContent =
        `Duración máxima: ${policy.absolute_days} días.`;
      policyStatus.textContent = '';
      policySave.disabled = false;
    } catch (err) {
      policyStatus.textContent = err.message;
    }
  });

  policyForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    policySave.disabled = true;
    policyStatus.textContent = '';
    try {
      await accountRequest('/account-policy', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          idle_minutes: idleUnit.value === 'none' ? null : Number(idleAmount.value) * Number(idleUnit.value),
          min_password_length: Number(passwordMinimum.value),
        }),
      });
      policyStatus.textContent = 'Cambios guardados.';
    } catch (err) {
      policyStatus.textContent = err.message;
    } finally {
      policySave.disabled = false;
    }
  });

  const sessionsModal = document.getElementById('modal-user-sessions');
  const sessionsList = document.getElementById('user-sessions-list');
  const sessionsStatus = document.getElementById('user-sessions-status');
  const revokeAll = document.getElementById('btn-revoke-all-sessions');
  let sessionsRequest = 0;

  function browserLabel(agent) {
    if (!agent) return 'Navegador desconocido';
    if (/smart-tv|smarttv|tizen|webos|hbbtv/i.test(agent)) return 'Televisor';
    if (/Edg\//.test(agent)) return 'Edge';
    if (/Firefox\//.test(agent)) return 'Firefox';
    if (/Android/.test(agent)) return 'Android';
    if (/Chrome\//.test(agent)) return 'Chrome';
    if (/Safari\//.test(agent)) return 'Safari';
    return 'Otro navegador';
  }

  async function showUserSessions(user, opener) {
    const requestId = ++sessionsRequest;
    const url = `/users/${user.id}/sessions`;
    document.getElementById('user-sessions-title').textContent = `Sesiones de ${user.username}`;
    sessionsList.replaceChildren();
    sessionsStatus.textContent = 'Cargando…';
    showAdminDialog(sessionsModal, opener);
    revokeAll.disabled = true;
    try {
      const sessions = await accountRequest(url);
      if (requestId !== sessionsRequest || !sessionsModal.open) return;
      sessionsStatus.textContent = sessions.length ? '' : 'Sin sesiones activas.';

      async function revoke(target) {
        const closesCurrent = target ? target.current : sessions.some((session) => session.current);
        const prompt = target ? '¿Cerrar esta sesión?' : '¿Cerrar todas las sesiones de esta cuenta?';
        if (!await confirmAdminAction(closesCurrent ? prompt + ' También saldrás del panel.' : prompt, 'Cerrar sesión')) return;
        const buttons = [revokeAll, ...sessionsList.querySelectorAll('button')];
        buttons.forEach((button) => { button.disabled = true; });
        try {
          await accountRequest(target ? url + '/' + encodeURIComponent(target.id) : url, { method: 'DELETE' });
          if (closesCurrent) window.location.replace('/login?next=/admin');
          else if (requestId === sessionsRequest && sessionsModal.open) {
            await showUserSessions(user);
          }
        } catch (err) {
          if (requestId !== sessionsRequest) return;
          sessionsStatus.textContent = err.message;
          buttons.forEach((button) => { button.disabled = false; });
        }
      }

      for (const session of sessions) {
        const item = document.createElement('li');
        const info = document.createElement('div');
        const label = document.createElement('strong');
        label.textContent = browserLabel(session.user_agent) + (session.current ? ' · Esta sesión' : '');
        const start = document.createElement('small');
        start.textContent = 'Inicio: ' + formatDate(session.created_at);
        const activity = document.createElement('small');
        activity.textContent = 'Última actividad: ' + (session.last_activity_at ? formatDate(session.last_activity_at) : 'Sin registro');
        info.append(label, start, activity);
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn-sm btn-outline';
        button.textContent = 'Cerrar sesión';
        button.addEventListener('click', () => revoke(session));
        item.append(info, button);
        sessionsList.append(item);
      }
      revokeAll.disabled = sessions.length === 0;
      revokeAll.onclick = () => revoke();
    } catch (err) {
      if (requestId === sessionsRequest) sessionsStatus.textContent = err.message;
    }
  }

  async function loadUsers() {
    try {
      const res = await fetch(
        '/api/admin/users',
        {
          credentials:
            'same-origin',
        }
      );

      if (handleAuthFailure(res)) {
        return;
      }

      if (!res.ok) {
        return;
      }

      const users =
        await res.json();

      usersCache = Array.isArray(users) ? users : [];

      const tbody =
        document.getElementById(
          'users-tbody'
        );

      if (!tbody) {
        return;
      }

      tbody.innerHTML = '';

      if (!users.length) {
        tbody.innerHTML = `
          <tr>
            <td
              colspan="7"
              style="text-align:center; color:var(--text-muted);"
            >
              No hay usuarios registrados.
            </td>
          </tr>
        `;

        return;
      }

      users.forEach((u) => {
        const tr =
          document.createElement(
            'tr'
          );

        const isSelf =
          currentUser &&
          Number(currentUser.id) ===
            Number(u.id);

        tr.innerHTML = `
          <td class="numeric-cell">${u.id}</td>

          <td>
            <strong>
              ${escapeHtml(
                u.username
              )}
            </strong>
            ${
              isSelf
                ? ' <span class="badge-self">(Tú)</span>'
                : ''
            }
          </td>

          <td>
            <select
              class="select-role"
              data-user-id="${u.id}"
              ${
                isSelf
                  ? 'disabled'
                  : ''
              }
            >
              <option
                value="user"
                ${
                  u.role === 'user'
                    ? 'selected'
                    : ''
                }
              >
                user
              </option>

              <option
                value="admin"
                ${
                  u.role === 'admin'
                    ? 'selected'
                    : ''
                }
              >
                admin
              </option>
            </select>
          </td>

          <td>
            <span
              class="badge-status ${
                u.is_active
                  ? 'active'
                  : 'inactive'
              }"
            >
              ${
                u.is_active
                  ? 'Activo'
                  : 'Inactivo'
              }
            </span>
          </td>

          <td class="text-muted">
            ${formatDate(
              u.created_at
            )}
          </td>

          <td>
            ${formatDate(
              u.last_login_at
            )}
          </td>

          <td class="action-buttons">
            <button class="btn-sm btn-outline btn-user-sessions" type="button" data-user-id="${u.id}">Sesiones</button>

            <button
              class="btn-sm btn-outline btn-toggle-active"
              data-user-id="${u.id}"
              data-active="${u.is_active}"
              ${
                isSelf
                  ? 'disabled'
                  : ''
              }
            >
              ${
                u.is_active
                  ? 'Desactivar'
                  : 'Activar'
              }
            </button>

            <button
              class="btn-sm btn-outline btn-reset-pw"
              data-user-id="${u.id}"
              data-username="${escapeHtml(
                u.username
              )}"
            >
              <span class="ui-icon" data-lucide="key-round" aria-hidden="true"></span> Reset Pass
            </button>

            ${
              !isSelf
                ? `
                  <button
                    class="btn-sm btn-danger btn-delete-user"
                    data-user-id="${u.id}"
                    data-username="${escapeHtml(
                      u.username
                    )}"
                  >
                    <span class="ui-icon" data-lucide="trash-2" aria-hidden="true"></span> Eliminar
                  </button>
                `
                : ''
            }

          </td>
        `;

        tr.querySelector('.btn-user-sessions').addEventListener('click', (event) => showUserSessions(u, event.currentTarget));
        tbody.appendChild(tr);
      });

      renderIcons();
      attachUserActionListeners();
    } catch (err) {
      console.error(
        'Error loading users:',
        err
      );
    }
  }

  function attachUserActionListeners() {
    document
      .querySelectorAll(
        '.select-role'
      )
      .forEach((sel) => {
        sel.addEventListener(
          'change',
          async (e) => {
            const userId =
              e.target.dataset.userId;

            const newRole =
              e.target.value;

            try {
              const res =
                await fetch(
                  `/api/admin/users/${userId}`,
                  {
                    method: 'PATCH',
                    credentials:
                      'same-origin',
                    headers: {
                      'Content-Type':
                        'application/json',
                    },
                    body: JSON.stringify({
                      role: newRole,
                    }),
                  }
                );

              if (
                handleAuthFailure(
                  res
                )
              ) {
                return;
              }

              if (!res.ok) {
                const data =
                  await readResponseData(
                    res
                  );

                alert(
                  getErrorMessage(
                    data,
                    'Error al actualizar el rol.'
                  )
                );

                await loadUsers();
              }
            } catch (err) {
              console.error(
                'Error actualizando rol:',
                err
              );

              alert(
                'Error de conexión al actualizar el rol.'
              );

              await loadUsers();
            }
          }
        );
      });

    document
      .querySelectorAll(
        '.btn-toggle-active'
      )
      .forEach((btn) => {
        btn.addEventListener(
          'click',
          async () => {
            const userId =
              btn.dataset.userId;

            const isCurrentlyActive =
              btn.dataset.active ===
              'true';

            try {
              const res =
                await fetch(
                  `/api/admin/users/${userId}`,
                  {
                    method:
                      'PATCH',
                    credentials:
                      'same-origin',
                    headers: {
                      'Content-Type':
                        'application/json',
                    },
                    body: JSON.stringify({
                      is_active:
                        !isCurrentlyActive,
                    }),
                  }
                );

              if (
                handleAuthFailure(
                  res
                )
              ) {
                return;
              }

              if (res.ok) {
                const restoreFocus = document.activeElement === btn;
                await loadUsers();
                if (restoreFocus && document.activeElement === document.body) adminFocusFallback()?.focus();
                document.getElementById('users-feedback').textContent = 'Usuario eliminado.';
                await loadDashboardStats();
              } else {
                const data =
                  await readResponseData(
                    res
                  );

                alert(
                  getErrorMessage(
                    data,
                    'Error al cambiar el estado del usuario.'
                  )
                );
              }
            } catch (err) {
              console.error(
                'Error cambiando estado del usuario:',
                err
              );

              alert(
                'Error de conexión.'
              );
            }
          }
        );
      });

    document
      .querySelectorAll(
        '.btn-reset-pw'
      )
      .forEach((btn) => {
        btn.addEventListener(
          'click',
          () => {
            document.getElementById(
              'reset-user-id'
            ).value =
              btn.dataset.userId;

            document.getElementById(
              'reset-target-user-label'
            ).textContent =
              `Usuario: ${btn.dataset.username}`;

            document.getElementById(
              'reset-new-password'
            ).value = '';

            document
              .getElementById(
                'reset-password-error'
              )
              .classList.add(
                'hidden'
              );

            showAdminDialog(document.getElementById('modal-reset-password'), btn);
          }
        );
      });

    document
      .querySelectorAll(
        '.btn-delete-user'
      )
      .forEach((btn) => {
        btn.addEventListener(
          'click',
          async () => {
            const userId =
              btn.dataset.userId;

            const username =
              btn.dataset.username;

            if (!await confirmAdminAction(
              `Se eliminará permanentemente la cuenta «${username}».`, 'Eliminar usuario', btn
            )) return;

            try {
              const res =
                await fetch(
                  `/api/admin/users/${userId}`,
                  {
                    method:
                      'DELETE',
                    credentials:
                      'same-origin',
                  }
                );

              if (
                handleAuthFailure(
                  res
                )
              ) {
                return;
              }

              if (res.ok) {
                await loadUsers();
                await loadDashboardStats();
              } else {
                const data =
                  await readResponseData(
                    res
                  );

                alert(
                  getErrorMessage(
                    data,
                    'Error al eliminar el usuario.'
                  )
                );
              }
            } catch (err) {
              console.error(
                'Error eliminando usuario:',
                err
              );

              alert(
                'Error de conexión.'
              );
            }
          }
        );
      });
  }

  // =========================================================
  // MODALES DE USUARIO
  // =========================================================

  function updateCreateUserGroupField() {
    const roleSelect = document.getElementById('new-role');
    const groupField = document.getElementById('new-user-group-field');
    const groupSelect = document.getElementById('new-user-group');
    const help = document.getElementById('new-user-group-help');
    if (!roleSelect || !groupField || !groupSelect) return;

    const isViewer = roleSelect.value !== 'admin';
    groupField.classList.toggle('hidden', !isViewer);
    groupSelect.required = isViewer;
    groupSelect.disabled = !isViewer;

    if (isViewer && help) {
      help.textContent = groupsCache.length
        ? 'Los espectadores deben pertenecer a un grupo.'
        : 'No hay grupos disponibles. Crea un grupo de acceso antes de crear un espectador.';
    }
  }

  function populateCreateUserGroups() {
    const groupSelect = document.getElementById('new-user-group');
    if (!groupSelect) return;

    if (!groupsCache.length) {
      groupSelect.innerHTML = '<option value="">No hay grupos disponibles</option>';
    } else {
      groupSelect.innerHTML = [
        '<option value="">Selecciona un grupo...</option>',
        ...groupsCache.map((group) =>
          `<option value="${group.id}">${escapeHtml(group.name)}</option>`
        ),
      ].join('');
    }
    updateCreateUserGroupField();
  }

  const createUserRoleSelect = document.getElementById('new-role');
  if (createUserRoleSelect) {
    createUserRoleSelect.addEventListener('change', updateCreateUserGroupField);
  }

  const createUserButton =
    document.getElementById(
      'btn-open-create-user'
    );

  createUserButton?.addEventListener('click', async () => {
    const dialog = document.getElementById('modal-create-user');
    dialog.querySelector('form').reset();
    dialog.querySelector('#create-user-error').classList.add('hidden');
    showAdminDialog(dialog, createUserButton);
    await loadGroups();
    populateCreateUserGroups();
  });

  const createUserForm =
    document.getElementById(
      'form-create-user'
    );

  if (createUserForm) {
    createUserForm.addEventListener(
      'submit',
      async (e) => {
        e.preventDefault();

        const errBox =
          document.getElementById(
            'create-user-error'
          );

        if (errBox) {
          errBox.classList.add(
            'hidden'
          );
        }

        const username =
          document
            .getElementById(
              'new-username'
            )
            .value.trim();

        const password =
          document.getElementById(
            'new-password'
          ).value;

        const role =
          document.getElementById(
            'new-role'
          ).value;

        const groupValue = document.getElementById('new-user-group')?.value || '';
        const groupId = groupValue ? Number(groupValue) : null;

        if (role !== 'admin' && !groupId) {
          if (errBox) {
            errBox.textContent = groupsCache.length
              ? 'Selecciona un grupo de acceso para el espectador.'
              : 'Debes crear un grupo de acceso antes de crear un espectador.';
            errBox.classList.remove('hidden');
          }
          return;
        }

        try {
          const res =
            await fetch(
              '/api/admin/users',
              {
                method: 'POST',
                credentials:
                  'same-origin',
                headers: {
                  'Content-Type':
                    'application/json',
                },
                body: JSON.stringify({
                  username,
                  password,
                  role,
                  group_id: role === 'admin' ? null : groupId,
                }),
              }
            );

          if (
            handleAuthFailure(res)
          ) {
            return;
          }

          const data =
            await readResponseData(
              res
            );

          if (!res.ok) {
            if (errBox) {
              errBox.textContent =
                getErrorMessage(
                  data,
                  'Error al crear usuario.'
                );

              errBox.classList.remove(
                'hidden'
              );
            }

            return;
          }

          closeAdminDialog(document.getElementById('modal-create-user'));

          await loadUsers();
          await loadGroups();
          await loadDashboardStats();
        } catch (err) {
          console.error(
            'Error creando usuario:',
            err
          );

          if (errBox) {
            errBox.textContent =
              'Error de conexión.';

            errBox.classList.remove(
              'hidden'
            );
          }
        }
      }
    );
  }

  const resetPasswordForm =
    document.getElementById(
      'form-reset-password'
    );

  if (resetPasswordForm) {
    resetPasswordForm.addEventListener(
      'submit',
      async (e) => {
        e.preventDefault();

        const errBox =
          document.getElementById(
            'reset-password-error'
          );

        if (errBox) {
          errBox.classList.add(
            'hidden'
          );
        }

        const userId =
          document.getElementById(
            'reset-user-id'
          ).value;

        const newPassword =
          document.getElementById(
            'reset-new-password'
          ).value;

        try {
          const res =
            await fetch(
              `/api/admin/users/${userId}/reset-password`,
              {
                method: 'POST',
                credentials:
                  'same-origin',
                headers: {
                  'Content-Type':
                    'application/json',
                },
                body: JSON.stringify({
                  new_password:
                    newPassword,
                }),
              }
            );

          if (
            handleAuthFailure(res)
          ) {
            return;
          }

          const data =
            await readResponseData(
              res
            );

          if (!res.ok) {
            if (errBox) {
              errBox.textContent =
                getErrorMessage(
                  data,
                  'Error al restablecer contraseña.'
                );

              errBox.classList.remove(
                'hidden'
              );
            }

            return;
          }

          closeAdminDialog(document.getElementById('modal-reset-password'));
          document.getElementById('users-feedback').textContent = 'Contraseña actualizada.';
        } catch (err) {
          console.error(
            'Error restableciendo contraseña:',
            err
          );

          if (errBox) {
            errBox.textContent =
              'Error de conexión.';

            errBox.classList.remove(
              'hidden'
            );
          }
        }
      }
    );
  }

  // =========================================================
  // 3.5 OPTIMIZACIÓN DE BIBLIOTECA
  // =========================================================

  const processingPrioritySelect = document.getElementById('processing-priority');
  const processingPriorityDescription = document.getElementById('processing-priority-description');
  const processingPriorityStatus = document.getElementById('processing-priority-status');
  let savedProcessingPriority = 'low';
  let processingPriorityStatusTimer = null;

  const processingPriorityDescriptions = {
    low: 'Protege la emisión · 1 CPU lógica',
    normal: 'Equilibrio · hasta 2 CPU lógicas',
    high: 'Máxima velocidad · CPU disponible',
  };

  function processingPriorityLabel(priority) {
    return { low: 'baja', normal: 'normal', high: 'alta' }[priority] || priority || '—';
  }

  function setProcessingPriorityStatus(message, tone = '') {
    if (!processingPriorityStatus) return;
    if (processingPriorityStatusTimer) clearTimeout(processingPriorityStatusTimer);
    processingPriorityStatus.textContent = message || '';
    processingPriorityStatus.classList.toggle('is-error', tone === 'error');
    processingPriorityStatus.classList.toggle('is-success', tone === 'success');
    if (message && tone !== 'error') {
      processingPriorityStatusTimer = setTimeout(() => {
        processingPriorityStatus.textContent = '';
        processingPriorityStatus.classList.remove('is-success');
      }, 3500);
    }
  }

  function renderProcessingPriority(profile) {
    const priority = profile.priority || 'low';
    savedProcessingPriority = priority;
    if (processingPrioritySelect) processingPrioritySelect.value = priority;
    if (processingPriorityDescription) {
      processingPriorityDescription.textContent = processingPriorityDescriptions[priority] || profile.description || '';
    }
  }

  async function loadProcessingPriority() {
    try {
      const res = await fetch('/api/admin/library/processing/priority', { credentials: 'same-origin' });
      if (handleAuthFailure(res)) return;
      const profile = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(profile, 'No se pudo cargar la prioridad de procesamiento.'));
      renderProcessingPriority(profile);
    } catch (err) {
      console.error('Error loading media processing priority:', err);
      setProcessingPriorityStatus('No se pudo cargar', 'error');
    }
  }

  async function saveProcessingPriority() {
    if (!processingPrioritySelect) return;
    const requestedPriority = processingPrioritySelect.value;
    processingPrioritySelect.disabled = true;
    setProcessingPriorityStatus('Guardando…');
    try {
      const res = await fetch('/api/admin/library/processing/priority', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ priority: requestedPriority }),
      });
      if (handleAuthFailure(res)) return;
      const profile = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(profile, 'No se pudo guardar la prioridad.'));
      renderProcessingPriority(profile);
      setProcessingPriorityStatus(profile.active_job ? 'Siguiente archivo' : 'Guardado', 'success');
    } catch (err) {
      console.error('Error saving media processing priority:', err);
      processingPrioritySelect.value = savedProcessingPriority;
      if (processingPriorityDescription) {
        processingPriorityDescription.textContent = processingPriorityDescriptions[savedProcessingPriority] || '';
      }
      setProcessingPriorityStatus('Error al guardar', 'error');
    } finally {
      processingPrioritySelect.disabled = false;
    }
  }

  if (processingPrioritySelect) {
    processingPrioritySelect.addEventListener('change', () => {
      if (processingPriorityDescription) {
        processingPriorityDescription.textContent = processingPriorityDescriptions[processingPrioritySelect.value] || '';
      }
      saveProcessingPriority();
    });
  }

  const processingDetailsModal = document.getElementById('modal-processing-details');
  const processingDetailsTitle = document.getElementById('processing-details-title');
  const processingDetailsSubtitle = document.getElementById('processing-details-subtitle');
  const processingDetailsSummary = document.getElementById('processing-details-summary');
  const processingDetailsList = document.getElementById('processing-details-list');
  let processingDetailsPollTimer = null;
  let processingDetailsContext = null;

  function processingActionLabel(action) {
    return {
      remux: 'Remux',
      transcode: 'Transcodificación',
      convert: 'Conversión',
      optimize: 'Optimización HEVC',
    }[action] || action || 'Procesamiento';
  }

  function processingFileVisual(status) {
    return {
      pending: { icon: '○', label: 'Pendiente' },
      processing: { icon: '●', label: 'En proceso' },
      completed: { icon: '✓', label: 'Procesado' },
      skipped: { icon: '↷', label: 'Omitido' },
      error: { icon: '!', label: 'Error' },
      cancelled: { icon: '×', label: 'Cancelado' },
    }[status] || { icon: '•', label: status || 'Desconocido' };
  }

  function renderProcessingDetails(job, kind) {
    if (!processingDetailsModal || !processingDetailsList) return;
    const files = Array.isArray(job.files) ? job.files : [];
    const kindLabel = kind === 'normalization' ? 'Conversión MP4' : 'Optimización HEVC';
    if (processingDetailsTitle) processingDetailsTitle.textContent = `Archivos · ${kindLabel}`;
    if (processingDetailsSubtitle) {
      processingDetailsSubtitle.textContent = `${job.processed ?? 0} de ${job.total ?? files.length} procesados · ${formatTime(job.elapsed_seconds ?? 0)} transcurridos`;
    }

    const counts = files.reduce((acc, file) => {
      const key = file.status || 'pending';
      acc[key] = (acc[key] || 0) + 1;
      return acc;
    }, {});
    if (processingDetailsSummary) {
      const chips = [
        ['Procesados', counts.completed || 0],
        ['En proceso', counts.processing || 0],
        ['Pendientes', counts.pending || 0],
        ['Omitidos', counts.skipped || 0],
        ['Errores', counts.error || 0],
      ];
      if (counts.cancelled) chips.push(['Cancelados', counts.cancelled]);
      processingDetailsSummary.innerHTML = chips
        .map(([label, value]) => `<span class="processing-details-chip"><strong>${value}</strong> ${label}</span>`)
        .join('');
    }

    if (!files.length) {
      processingDetailsList.innerHTML = '<div class="processing-details-empty">Este trabajo no tiene archivos pendientes de procesamiento.</div>';
      return;
    }

    processingDetailsList.innerHTML = files.map((file) => {
      const visual = processingFileVisual(file.status);
      const meta = [processingActionLabel(file.action), visual.label];
      if (file.priority) meta.push(`Prioridad ${processingPriorityLabel(file.priority)}`);
      if (file.started_at) meta.push(formatTime(file.elapsed_seconds ?? 0));
      if (file.result && file.result !== visual.label) meta.push(file.result);
      if (file.error) meta.push(file.error);
      const isCurrent = file.status === 'processing' || file.relative_path === job.current_file;
      return `
        <div class="processing-file-item status-${escapeHtml(file.status || 'pending')}${isCurrent ? ' is-current' : ''}" role="listitem">
          <span class="processing-file-icon" aria-hidden="true">${escapeHtml(visual.icon)}</span>
          <div class="processing-file-main">
            <div class="processing-file-path">${escapeHtml(file.relative_path || '—')}</div>
            <div class="processing-file-meta">${meta.map(escapeHtml).join(' · ')}</div>
          </div>
        </div>
      `;
    }).join('');
  }

  async function refreshProcessingDetails() {
    if (processingDetailsPollTimer) clearTimeout(processingDetailsPollTimer);
    const context = processingDetailsContext;
    if (!context || !processingDetailsModal || !processingDetailsModal.open) return;

    try {
      const res = await fetch(`/api/admin/library/${context.kind}/${context.jobId}/details`, {
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);
      if (processingDetailsContext !== context || !processingDetailsModal.open) return;
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo cargar el detalle del proceso.'));
      renderProcessingDetails(job, context.kind);
      if (job.status === 'queued' || job.status === 'running') {
        processingDetailsPollTimer = setTimeout(refreshProcessingDetails, 1000);
      }
    } catch (err) {
      if (processingDetailsContext !== context || !processingDetailsModal.open) return;
      console.error('Error loading processing details:', err);
      if (processingDetailsSubtitle) processingDetailsSubtitle.textContent = err.message || 'No se pudo cargar el detalle.';
    }
  }

  function openProcessingDetails(kind, jobId) {
    const numericId = Number(jobId);
    if (!processingDetailsModal || !Number.isFinite(numericId) || numericId <= 0) return;
    processingDetailsContext = { kind, jobId: numericId };
    if (processingDetailsTitle) {
      processingDetailsTitle.textContent = kind === 'normalization' ? 'Archivos · Conversión MP4' : 'Archivos · Optimización HEVC';
    }
    if (processingDetailsSubtitle) processingDetailsSubtitle.textContent = 'Cargando detalle...';
    if (processingDetailsSummary) processingDetailsSummary.innerHTML = '';
    if (processingDetailsList) processingDetailsList.innerHTML = '<div class="processing-details-empty">Cargando archivos...</div>';
    showAdminDialog(processingDetailsModal, kind === 'normalization' ? document.getElementById('btn-normalization-details') : document.getElementById('btn-optimization-details'));
    refreshProcessingDetails();
  }

  const btnAnalyzeNormalization = document.getElementById('btn-analyze-normalization');
  const btnNormalizeLibrary = document.getElementById('btn-normalize-library');
  const btnStopNormalization = document.getElementById('btn-stop-normalization');
  const btnNormalizationDetails = document.getElementById('btn-normalization-details');
  let normalizationPollTimer = null;
  let activeNormalizationJobId = null;

  function renderNormalizationAnalysis(analysis) {
    const summary = document.getElementById('normalization-summary');
    if (!summary) return;
    summary.classList.remove('hidden');
    document.getElementById('norm-total').textContent = analysis.total_files ?? 0;
    document.getElementById('norm-ready').textContent = analysis.ready ?? 0;
    document.getElementById('norm-convert').textContent = analysis.convert ?? 0;
    document.getElementById('norm-remux').textContent = analysis.remux ?? 0;
    document.getElementById('norm-transcode').textContent = analysis.transcode ?? 0;
    document.getElementById('norm-errors').textContent = analysis.errors ?? 0;
    document.getElementById('norm-protected').textContent = analysis.protected ?? 0;
    document.getElementById('norm-scan-time').textContent = `${Number(analysis.scan_seconds ?? 0).toFixed(2)} s`;
    if (btnNormalizeLibrary) btnNormalizeLibrary.disabled = !(analysis.convert > 0);
  }

  async function analyzeNormalizationLibrary() {
    if (!btnAnalyzeNormalization) return;
    const oldText = btnAnalyzeNormalization.textContent;
    btnAnalyzeNormalization.disabled = true;
    if (btnNormalizeLibrary) btnNormalizeLibrary.disabled = true;
    btnAnalyzeNormalization.textContent = 'Analizando...';
    try {
      const res = await fetch('/api/admin/library/normalization/analyze', { method: 'POST', credentials: 'same-origin' });
      if (handleAuthFailure(res)) return;
      const data = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo analizar la compatibilidad MP4.'));
      renderNormalizationAnalysis(data);
    } catch (err) {
      console.error('Error analyzing MP4 normalization:', err);
      alert(err.message || 'No se pudo analizar la compatibilidad MP4.');
    } finally {
      btnAnalyzeNormalization.disabled = false;
      btnAnalyzeNormalization.textContent = oldText;
    }
  }

  function renderNormalizationJob(job) {
    const panel = document.getElementById('normalization-progress');
    if (!panel) return;
    panel.classList.remove('hidden');
    const active = job.status === 'queued' || job.status === 'running';
    panel.dataset.active = active ? 'true' : 'false';
    if (btnAnalyzeNormalization) btnAnalyzeNormalization.disabled = active;
    if (btnNormalizeLibrary) btnNormalizeLibrary.disabled = active;
    activeNormalizationJobId = active ? job.id : null;
    if (btnStopNormalization) {
      btnStopNormalization.classList.toggle('hidden', !active);
      btnStopNormalization.disabled = !active;
    }
    const pct = Math.max(0, Math.min(100, Number(job.progress ?? 0)));
    document.getElementById('norm-job-bar').style.width = `${pct}%`;
    document.getElementById('norm-job-count').textContent = `${job.processed ?? 0} / ${job.total ?? 0}`;
    document.getElementById('norm-job-elapsed').textContent = formatTime(job.elapsed_seconds ?? 0);
    document.getElementById('norm-job-file').textContent = job.current_file || '—';
    document.getElementById('norm-job-result').textContent = `Remux: ${job.remuxed ?? 0} · Transcodificados: ${job.transcoded ?? 0} · Errores: ${job.errors ?? 0}`;
    if (btnNormalizationDetails) {
      btnNormalizationDetails.disabled = !job.id;
      btnNormalizationDetails.dataset.jobId = job.id || '';
    }
    const labels = {
      queued: 'En cola', running: `Convirtiendo ${pct.toFixed(0)}% · Prioridad ${processingPriorityLabel(job.current_priority || job.started_priority)}`, completed: 'Conversión completada',
      failed: 'Conversión fallida', cancelled: 'Conversión cancelada'
    };
    document.getElementById('norm-job-status').textContent = labels[job.status] || job.status;
  }

  async function pollNormalizationJob(jobId) {
    if (normalizationPollTimer) clearTimeout(normalizationPollTimer);
    try {
      const res = await fetch(`/api/admin/library/normalization/${jobId}`, { credentials: 'same-origin' });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo consultar la conversión.'));
      renderNormalizationJob(job);
      if (job.status === 'queued' || job.status === 'running') {
        normalizationPollTimer = setTimeout(() => pollNormalizationJob(jobId), 1000);
      } else {
        if (btnAnalyzeNormalization) btnAnalyzeNormalization.disabled = false;
        if (btnNormalizeLibrary) btnNormalizeLibrary.disabled = true;
        await Promise.all([loadLibrary(), loadDashboardStats()]);
      }
    } catch (err) {
      console.error('Error polling MP4 normalization:', err);
      if (btnAnalyzeNormalization) btnAnalyzeNormalization.disabled = false;
    }
  }

  async function restoreActiveNormalizationJob() {
    try {
      const res = await fetch('/api/admin/library/normalization/active', { credentials: 'same-origin' });
      if (handleAuthFailure(res)) return false;
      const job = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo consultar la conversión activa.'));
      if (!job || !job.id) return false;
      renderNormalizationJob(job);
      pollNormalizationJob(job.id);
      return true;
    } catch (err) {
      console.error('Error restoring MP4 normalization:', err);
      return false;
    }
  }

  async function startNormalizationLibrary() {
    if (!btnNormalizeLibrary) return;
    const proceed = await confirmAdminAction(
      'Los archivos compatibles se remuxearán sin pérdida. Los codecs incompatibles se transcodificarán a H.264/AAC.\n\n' +
      'El archivo original solo se elimina después de validar el MP4 resultante.', 'Convertir a MP4', btnNormalizeLibrary
    );
    if (!proceed) return;
    btnNormalizeLibrary.disabled = true;
    if (btnAnalyzeNormalization) btnAnalyzeNormalization.disabled = true;
    try {
      const res = await fetch('/api/admin/library/normalization', { method: 'POST', credentials: 'same-origin' });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);
      if (res.status === 409) {
        const restored = await restoreActiveNormalizationJob();
        if (restored) return;
      }
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo iniciar la conversión a MP4.'));
      renderNormalizationJob(job);
      pollNormalizationJob(job.id);
    } catch (err) {
      console.error('Error starting MP4 normalization:', err);
      alert(err.message || 'No se pudo iniciar la conversión a MP4.');
      if (btnAnalyzeNormalization) btnAnalyzeNormalization.disabled = false;
      btnNormalizeLibrary.disabled = false;
    }
  }


  async function stopNormalizationLibrary() {
    if (!activeNormalizationJobId || !btnStopNormalization) return;
    if (!await confirmAdminAction('El archivo que se está procesando conservará su original.', 'Detener conversión', btnStopNormalization)) return;
    btnStopNormalization.disabled = true;
    btnStopNormalization.querySelector('[data-stop-label]').textContent = 'Deteniendo...';
    try {
      const res = await fetch(`/api/admin/library/normalization/${activeNormalizationJobId}/stop`, {
        method: 'POST', credentials: 'same-origin'
      });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo detener la conversión.'));
      renderNormalizationJob(job);
      await Promise.all([loadLibrary(), loadDashboardStats()]);
    } catch (err) {
      console.error('Error stopping MP4 normalization:', err);
      alert(err.message || 'No se pudo detener la conversión.');
    } finally {
      btnStopNormalization.querySelector('[data-stop-label]').textContent = 'Detener';
    }
  }

  if (btnAnalyzeNormalization) btnAnalyzeNormalization.addEventListener('click', analyzeNormalizationLibrary);
  if (btnNormalizeLibrary) btnNormalizeLibrary.addEventListener('click', startNormalizationLibrary);
  if (btnStopNormalization) btnStopNormalization.addEventListener('click', stopNormalizationLibrary);
  if (btnNormalizationDetails) {
    btnNormalizationDetails.addEventListener('click', () => {
      openProcessingDetails('normalization', btnNormalizationDetails.dataset.jobId || activeNormalizationJobId);
    });
  }

  const btnAnalyzeLibrary = document.getElementById('btn-analyze-library');
  const btnOptimizeLibrary = document.getElementById('btn-optimize-library');
  const btnStopOptimization = document.getElementById('btn-stop-optimization');
  const btnOptimizationDetails = document.getElementById('btn-optimization-details');
  const btnSaveOptimizationProfile = document.getElementById('btn-save-optimization-profile');
  const optProfileResolution = document.getElementById('opt-profile-resolution');
  const optProfileCrf = document.getElementById('opt-profile-crf');
  const optProfileBitrate1080 = document.getElementById('opt-profile-bitrate-1080');
  const optProfileBitrate720 = document.getElementById('opt-profile-bitrate-720');
  const optProfileBitrateSd = document.getElementById('opt-profile-bitrate-sd');
  let optimizationPollTimer = null;
  let activeOptimizationJobId = null;
  let optimizationProfile = null;

  const optimizationResolutionHeights = { '1080p': 1080, '720p': 720, '480p': 480 };

  function updateResolutionWarning() {
    const warning = document.getElementById('opt-resolution-warning');
    if (!warning || !optProfileResolution) return;
    warning.classList.toggle('hidden', optProfileResolution.value === '1080p');
  }

  function setOptimizationProfileControlsDisabled(disabled) {
    [
      optProfileResolution, optProfileCrf, optProfileBitrate1080,
      optProfileBitrate720, optProfileBitrateSd, btnSaveOptimizationProfile
    ].forEach((el) => { if (el) el.disabled = disabled; });
  }

  function renderOptimizationProfile(profile) {
    optimizationProfile = profile;
    if (optProfileResolution) optProfileResolution.value = profile.resolution || '1080p';
    if (optProfileCrf) {
      const value = String(profile.crf ?? 24);
      if (![...optProfileCrf.options].some((o) => o.value === value)) {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = `Personalizada — CRF ${value}`;
        optProfileCrf.appendChild(option);
      }
      optProfileCrf.value = value;
    }
    if (optProfileBitrate1080) optProfileBitrate1080.value = profile.bitrate_1080_mbps ?? 2.5;
    if (optProfileBitrate720) optProfileBitrate720.value = profile.bitrate_720_mbps ?? 1.5;
    if (optProfileBitrateSd) optProfileBitrateSd.value = profile.bitrate_sd_mbps ?? 0.9;
    updateResolutionWarning();
  }

  async function loadOptimizationProfile() {
    try {
      const res = await fetch('/api/admin/library/optimization/profile', { credentials: 'same-origin' });
      if (handleAuthFailure(res)) return;
      const profile = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(profile, 'No se pudo cargar el perfil de optimización.'));
      renderOptimizationProfile(profile);
    } catch (err) {
      console.error('Error loading optimization profile:', err);
      const statusEl = document.getElementById('opt-profile-status');
      if (statusEl) statusEl.textContent = err.message || 'No se pudo cargar la configuración.';
    }
  }

  async function saveOptimizationProfile() {
    if (!btnSaveOptimizationProfile || !optProfileResolution || !optProfileCrf) return;

    const resolution = optProfileResolution.value;
    const crf = Number(optProfileCrf.value);
    const bitrate1080 = Number(optProfileBitrate1080?.value);
    const bitrate720 = Number(optProfileBitrate720?.value);
    const bitrateSd = Number(optProfileBitrateSd?.value);
    const statusEl = document.getElementById('opt-profile-status');

    if (![bitrate1080, bitrate720, bitrateSd].every((v) => Number.isFinite(v) && v > 0)) {
      if (statusEl) statusEl.textContent = 'Los bitrates deben ser números mayores que 0.';
      return;
    }

    const oldHeight = optimizationResolutionHeights[optimizationProfile?.resolution] || 1080;
    const newHeight = optimizationResolutionHeights[resolution] || 1080;
    let confirmResolutionLoss = false;

    if (newHeight < oldHeight) {
      confirmResolutionLoss = await confirmAdminAction(
        `Vas a reducir la resolución máxima de ${optimizationProfile?.resolution || '1080p'} a ${resolution}.\n\n` +
        'Los vídeos que superen ese límite podrán ser reemplazados por versiones de menor resolución. ' +
        'Esta pérdida NO se puede revertir aumentando después la configuración.\n\n' +
        '¿Guardar esta configuración?', 'Guardar perfil', btnSaveOptimizationProfile
      );
      if (!confirmResolutionLoss) return;
    }

    const oldText = btnSaveOptimizationProfile.textContent;
    setOptimizationProfileControlsDisabled(true);
    btnSaveOptimizationProfile.textContent = 'Guardando...';
    if (statusEl) statusEl.textContent = '';

    try {
      const res = await fetch('/api/admin/library/optimization/profile', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          resolution,
          crf,
          bitrate_1080_mbps: bitrate1080,
          bitrate_720_mbps: bitrate720,
          bitrate_sd_mbps: bitrateSd,
          confirm_resolution_loss: confirmResolutionLoss,
        }),
      });
      if (handleAuthFailure(res)) return;
      const profile = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(profile, 'No se pudo guardar el perfil.'));

      renderOptimizationProfile(profile);
      const summary = document.getElementById('optimization-summary');
      if (summary) summary.classList.add('hidden');
      if (btnOptimizeLibrary) btnOptimizeLibrary.disabled = true;
      if (statusEl) statusEl.textContent = 'Configuración guardada. Vuelve a analizar la biblioteca para aplicar estas reglas.';
    } catch (err) {
      console.error('Error saving optimization profile:', err);
      if (statusEl) statusEl.textContent = err.message || 'No se pudo guardar la configuración.';
    } finally {
      const active = document.getElementById('optimization-progress')?.dataset.active === 'true';
      setOptimizationProfileControlsDisabled(active);
      btnSaveOptimizationProfile.textContent = oldText;
    }
  }

  function renderOptimizationAnalysis(analysis) {
    const summary = document.getElementById('optimization-summary');
    if (!summary) return;
    summary.classList.remove('hidden');
    document.getElementById('opt-total').textContent = analysis.total_files ?? 0;
    document.getElementById('opt-ok').textContent = analysis.ok ?? 0;
    document.getElementById('opt-candidates').textContent = analysis.optimize ?? 0;
    document.getElementById('opt-skipped').textContent =
      (analysis.not_worth ?? 0) + (analysis.protected ?? 0);
    document.getElementById('opt-errors').textContent = analysis.errors ?? 0;
    document.getElementById('opt-current-size').textContent = formatBytes(analysis.total_size ?? 0);
    document.getElementById('opt-estimated-size').textContent = formatBytes(analysis.estimated_size ?? 0);
    document.getElementById('opt-savings').textContent = formatBytes(analysis.estimated_savings ?? 0);
    document.getElementById('opt-scan-time').textContent = `${Number(analysis.scan_seconds ?? 0).toFixed(2)} s`;
    if (btnOptimizeLibrary) btnOptimizeLibrary.disabled = !(analysis.optimize > 0);
  }

  async function analyzeOptimizationLibrary() {
    if (!btnAnalyzeLibrary) return;
    const oldText = btnAnalyzeLibrary.textContent;
    btnAnalyzeLibrary.disabled = true;
    if (btnOptimizeLibrary) btnOptimizeLibrary.disabled = true;
    btnAnalyzeLibrary.textContent = 'Analizando...';
    try {
      const res = await fetch('/api/admin/library/optimization/analyze', {
        method: 'POST', credentials: 'same-origin'
      });
      if (handleAuthFailure(res)) return;
      const data = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo analizar la biblioteca.'));
      renderOptimizationAnalysis(data);
    } catch (err) {
      console.error('Error analyzing library optimization:', err);
      alert(err.message || 'No se pudo analizar la biblioteca.');
    } finally {
      btnAnalyzeLibrary.disabled = false;
      btnAnalyzeLibrary.textContent = oldText;
    }
  }

  function renderOptimizationJob(job) {
    const panel = document.getElementById('optimization-progress');
    if (!panel) return;
    panel.classList.remove('hidden');

    const isActive = job.status === 'queued' || job.status === 'running';
    panel.dataset.active = isActive ? 'true' : 'false';
    if (btnAnalyzeLibrary) btnAnalyzeLibrary.disabled = isActive;
    if (btnOptimizeLibrary) btnOptimizeLibrary.disabled = isActive;
    setOptimizationProfileControlsDisabled(isActive);
    activeOptimizationJobId = isActive ? job.id : null;
    if (btnStopOptimization) {
      btnStopOptimization.classList.toggle('hidden', !isActive);
      btnStopOptimization.disabled = !isActive;
    }

    const pct = Math.max(0, Math.min(100, Number(job.progress ?? 0)));
    document.getElementById('opt-job-bar').style.width = `${pct}%`;
    document.getElementById('opt-job-count').textContent = `${job.processed ?? 0} / ${job.total ?? 0}`;
    document.getElementById('opt-job-elapsed').textContent = formatTime(job.elapsed_seconds ?? 0);
    document.getElementById('opt-job-file').textContent = job.current_file || '—';
    document.getElementById('opt-job-saved').textContent = `Ahorrado: ${formatBytes(job.bytes_saved ?? 0)}`;
    if (btnOptimizationDetails) {
      btnOptimizationDetails.disabled = !job.id;
      btnOptimizationDetails.dataset.jobId = job.id || '';
    }
    const labels = {
      queued: 'En cola', running: `Optimizando ${pct.toFixed(0)}% · Prioridad ${processingPriorityLabel(job.current_priority || job.started_priority)}`, completed: 'Optimización completada',
      failed: 'Optimización fallida', cancelled: 'Optimización cancelada'
    };
    document.getElementById('opt-job-status').textContent = labels[job.status] || job.status;
  }

  async function pollOptimizationJob(jobId) {
    if (optimizationPollTimer) clearTimeout(optimizationPollTimer);
    try {
      const res = await fetch(`/api/admin/library/optimization/${jobId}`, { credentials: 'same-origin' });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo consultar el trabajo.'));
      renderOptimizationJob(job);
      if (job.status === 'queued' || job.status === 'running') {
        optimizationPollTimer = setTimeout(() => pollOptimizationJob(jobId), 1000);
      } else {
        if (btnAnalyzeLibrary) btnAnalyzeLibrary.disabled = false;
        if (btnOptimizeLibrary) btnOptimizeLibrary.disabled = true;
        setOptimizationProfileControlsDisabled(false);
        await Promise.all([loadLibrary(), loadDashboardStats(), loadOptimizationProfile()]);
      }
    } catch (err) {
      console.error('Error polling optimization:', err);
      if (btnAnalyzeLibrary) btnAnalyzeLibrary.disabled = false;
    }
  }

  async function restoreActiveOptimizationJob() {
    try {
      const res = await fetch('/api/admin/library/optimization/active', {
        credentials: 'same-origin'
      });
      if (handleAuthFailure(res)) return false;

      const job = await readResponseData(res);
      if (!res.ok) {
        throw new Error(getErrorMessage(job, 'No se pudo consultar la optimización activa.'));
      }

      if (!job || !job.id) return false;

      renderOptimizationJob(job);
      pollOptimizationJob(job.id);
      return true;
    } catch (err) {
      console.error('Error restoring active optimization:', err);
      return false;
    }
  }

  async function startOptimizationLibrary() {
    if (!btnOptimizeLibrary) return;

    if (optimizationProfile?.resolution && optimizationProfile.resolution !== '1080p') {
      const proceed = await confirmAdminAction(
        `El perfil actual limita la resolución a ${optimizationProfile.resolution}.\n\n` +
        'Los vídeos de mayor resolución que sean candidatos serán reemplazados por versiones reducidas. ' +
        'Subir la configuración a 1080p más adelante NO restaurará el detalle perdido.\n\n' +
        '¿Iniciar la optimización?', 'Optimizar biblioteca', btnOptimizeLibrary
      );
      if (!proceed) return;
    }

    btnOptimizeLibrary.disabled = true;
    if (btnAnalyzeLibrary) btnAnalyzeLibrary.disabled = true;
    try {
      const res = await fetch('/api/admin/library/optimization', {
        method: 'POST', credentials: 'same-origin'
      });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);

      if (res.status === 409) {
        const restored = await restoreActiveOptimizationJob();
        if (restored) return;
      }

      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo iniciar la optimización.'));
      renderOptimizationJob(job);
      pollOptimizationJob(job.id);
    } catch (err) {
      console.error('Error starting optimization:', err);
      alert(err.message || 'No se pudo iniciar la optimización.');
      if (btnAnalyzeLibrary) btnAnalyzeLibrary.disabled = false;
      btnOptimizeLibrary.disabled = false;
    }
  }


  async function stopOptimizationLibrary() {
    if (!activeOptimizationJobId || !btnStopOptimization) return;
    if (!await confirmAdminAction('El archivo que se está procesando conservará su versión original.', 'Detener optimización', btnStopOptimization)) return;
    btnStopOptimization.disabled = true;
    btnStopOptimization.querySelector('[data-stop-label]').textContent = 'Deteniendo...';
    try {
      const res = await fetch(`/api/admin/library/optimization/${activeOptimizationJobId}/stop`, {
        method: 'POST', credentials: 'same-origin'
      });
      if (handleAuthFailure(res)) return;
      const job = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(job, 'No se pudo detener la optimización.'));
      renderOptimizationJob(job);
      setOptimizationProfileControlsDisabled(false);
      await Promise.all([loadLibrary(), loadDashboardStats(), loadOptimizationProfile()]);
    } catch (err) {
      console.error('Error stopping optimization:', err);
      alert(err.message || 'No se pudo detener la optimización.');
    } finally {
      btnStopOptimization.querySelector('[data-stop-label]').textContent = 'Detener';
    }
  }

  if (btnAnalyzeLibrary) btnAnalyzeLibrary.addEventListener('click', analyzeOptimizationLibrary);
  if (btnOptimizeLibrary) btnOptimizeLibrary.addEventListener('click', startOptimizationLibrary);
  if (btnStopOptimization) btnStopOptimization.addEventListener('click', stopOptimizationLibrary);
  if (btnOptimizationDetails) {
    btnOptimizationDetails.addEventListener('click', () => {
      openProcessingDetails('optimization', btnOptimizationDetails.dataset.jobId || activeOptimizationJobId);
    });
  }
  if (btnSaveOptimizationProfile) btnSaveOptimizationProfile.addEventListener('click', saveOptimizationProfile);
  if (optProfileResolution) optProfileResolution.addEventListener('change', updateResolutionWarning);

  // =========================================================
  // 4. BIBLIOTECA MULTIMEDIA
  // =========================================================

  const librarySearch = document.getElementById('library-search');
  const libraryContent = document.getElementById('library-content');
  const librarySummary = document.getElementById('library-summary');
  const libraryFeedback = document.getElementById('library-feedback');
  const libraryStatus = document.getElementById('library-status');
  const libraryRetry = document.getElementById('library-retry');
  let libraryRequest;
  let libraryItemsCache = [];
  let libraryViewMode = 'tree';

  librarySearch.addEventListener('input', () => {
    clearTimeout(searchDebounceTimer);
    libraryRequest?.abort();
    setLibraryState('loading', 'Buscando en la biblioteca…');
    searchDebounceTimer = setTimeout(() => loadLibrary(), 300);
  });

  libraryRetry.addEventListener('click', () => {
    document.getElementById('library-results-title').focus();
    loadLibrary();
  });

  function libraryChannelName(item) {
    if (item.channel_name) return item.channel_name;
    const channel = channelsCache.find((entry) => Number(entry.id) === Number(item.channel_id));
    return channel?.name || `Canal ${item.channel_id ?? '—'}`;
  }

  function libraryFormat(item) {
    const mimeType = item.mime_type || 'desconocido';
    return mimeType.includes('/') ? mimeType.split('/')[1] : mimeType;
  }

  function libraryMediaItemLabel(item) {
    if (item.media_type === 'movie') return 'Película';
    const hasSeason = item.season_number !== null
      && item.season_number !== undefined
      && Number(item.season_number) > 0;
    return hasSeason
      ? `T${Number(item.season_number)} · E${item.episode_number}`
      : `E${item.episode_number}`;
  }

  function libraryMetaLine(item) {
    return [
      formatTime(item.duration),
      libraryFormat(item).toUpperCase(),
      formatBytes(item.file_size),
      `${item.play_count ?? 0} reproducciones`,
    ].join(' · ');
  }

  function groupLibrary(items) {
    const channels = new Map();

    items.forEach((item) => {
      const channelName = libraryChannelName(item);
      if (!channels.has(channelName)) {
        channels.set(channelName, {
          name: channelName,
          series: new Map(),
          franchises: new Map(),
          standaloneMovies: [],
          count: 0,
          duration: 0,
          size: 0,
        });
      }

      const channel = channels.get(channelName);
      channel.count += 1;
      channel.duration += Number(item.duration) || 0;
      channel.size += Number(item.file_size) || 0;

      if (item.media_type === 'movie') {
        if (item.franchise) {
          if (!channel.franchises.has(item.franchise)) {
            channel.franchises.set(item.franchise, []);
          }
          channel.franchises.get(item.franchise).push(item);
        } else {
          channel.standaloneMovies.push(item);
        }
        return;
      }

      const seriesName = item.media_title || 'Serie sin nombre';
      if (!channel.series.has(seriesName)) {
        channel.series.set(seriesName, new Map());
      }
      const season = Number(item.season_number) || 0;
      if (!channel.series.get(seriesName).has(season)) {
        channel.series.get(seriesName).set(season, []);
      }
      channel.series.get(seriesName).get(season).push(item);
    });

    const channelOrder = new Map(
      channelsCache.map((channel, index) => [channel.name, index])
    );

    return Array.from(channels.values()).sort((a, b) => {
      const orderA = channelOrder.get(a.name) ?? Number.MAX_SAFE_INTEGER;
      const orderB = channelOrder.get(b.name) ?? Number.MAX_SAFE_INTEGER;

      return orderA - orderB;
    });
  }

  function libraryLeaf(item) {
    const title = item.media_type === 'movie'
      ? (item.media_title || item.episode_title || 'Película')
      : (item.episode_title || `Episodio ${item.episode_number}`);

    return `
      <div class="library-leaf">
        <div class="library-leaf-main">
          <div class="library-leaf-copy">
            <div class="library-leaf-title">
              ${item.media_type === 'movie' ? '' : `<span class="library-episode-code">${escapeHtml(libraryMediaItemLabel(item))}</span>`}
              <span>${escapeHtml(title)}</span>
            </div>
            <div class="library-leaf-meta">${escapeHtml(libraryMetaLine(item))}</div>
          </div>
        </div>
        <div class="library-leaf-last">
          <span class="text-muted">Última emisión</span>
          <span>${escapeHtml(formatDate(item.last_played_at))}</span>
        </div>
      </div>
    `;
  }

  function renderLibraryTree(items) {
    const container = document.getElementById('library-content');
    if (!container) return;

    const channels = groupLibrary(items);
    container.innerHTML = channels.map((channel, channelIndex) => {
      const seriesBlocks = Array.from(channel.series.entries())
        .sort(([a], [b]) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' }))
        .map(([seriesName, seasons]) => {
          const episodeCount = Array.from(seasons.values()).reduce((sum, eps) => sum + eps.length, 0);
          const seasonCount = Array.from(seasons.keys()).filter((season) => season > 0).length;
          const seasonBlocks = Array.from(seasons.entries())
            .sort(([a], [b]) => a - b)
            .map(([season, episodes]) => {
              const leaves = episodes
                .slice()
                .sort((a, b) => Number(a.episode_number) - Number(b.episode_number))
                .map(libraryLeaf)
                .join('');
              if (season === 0) {
                return `<div class="library-node-body">${leaves}</div>`;
              }
              return `
                <details class="library-node library-season-node">
                  <summary>
                    <span class="library-node-title"><span class="library-node-icon"><span class="ui-icon" data-lucide="folder" aria-hidden="true"></span></span>Temporada ${season}</span>
                    <span class="library-node-count">${episodes.length} episodio${episodes.length === 1 ? '' : 's'}</span>
                  </summary>
                  <div class="library-node-body">${leaves}</div>
                </details>
              `;
            }).join('');

          const seriesMeta = seasonCount > 0
            ? `${seasonCount} temp. · ${episodeCount} ep.`
            : `${episodeCount} ep.`;

          return `
            <details class="library-node library-series-node">
              <summary>
                <span class="library-node-title"><span class="library-node-icon"><span class="ui-icon" data-lucide="tv" aria-hidden="true"></span></span>${escapeHtml(seriesName)}</span>
                <span class="library-node-count">${seriesMeta}</span>
              </summary>
              <div class="library-node-body">${seasonBlocks}</div>
            </details>
          `;
        }).join('');

      const franchiseBlocks = Array.from(channel.franchises.entries())
        .sort(([a], [b]) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' }))
        .map(([franchise, movies]) => `
          <details class="library-node library-franchise-node">
            <summary>
              <span class="library-node-title"><span class="library-node-icon"><span class="ui-icon" data-lucide="film" aria-hidden="true"></span></span>${escapeHtml(franchise)}</span>
              <span class="library-node-count">${movies.length} película${movies.length === 1 ? '' : 's'}</span>
            </summary>
            <div class="library-node-body">
              ${movies
                .slice()
                .sort((a, b) => String(a.media_title || '').localeCompare(String(b.media_title || ''), undefined, { numeric: true, sensitivity: 'base' }))
                .map(libraryLeaf)
                .join('')}
            </div>
          </details>
        `).join('');

      const standaloneMovies = channel.standaloneMovies.length
        ? `
          <details class="library-node library-franchise-node">
            <summary>
              <span class="library-node-title">Películas sueltas</span>
              <span class="library-node-count">${channel.standaloneMovies.length}</span>
            </summary>
            <div class="library-node-body">
              ${channel.standaloneMovies
                .slice()
                .sort((a, b) => String(a.media_title || '').localeCompare(String(b.media_title || ''), undefined, { numeric: true, sensitivity: 'base' }))
                .map(libraryLeaf)
                .join('')}
            </div>
          </details>
        `
        : '';

      const seriesCount = channel.series.size;
      const movieCount = Array.from(channel.franchises.values()).reduce((sum, movies) => sum + movies.length, 0) + channel.standaloneMovies.length;

      return `
        <details class="library-channel">
          <summary class="library-channel-summary">
            <div class="library-channel-heading">
              <span class="library-channel-icon"><span class="ui-icon" data-lucide="radio" aria-hidden="true"></span></span>
              <div>
                <strong>${escapeHtml(channel.name)}</strong>
                <span>${seriesCount} series · ${movieCount} películas · ${channel.count} archivos</span>
              </div>
            </div>
            <div class="library-channel-meta">
              <span>${formatTime(channel.duration)} totales</span>
              <span>${formatBytes(channel.size)}</span>
            </div>
          </summary>
          <div class="library-channel-body">
            ${seriesBlocks ? `
              <section class="library-type-section">
                <div class="library-type-heading"><span>Series</span><span>${seriesCount}</span></div>
                ${seriesBlocks}
              </section>
            ` : ''}
            ${(franchiseBlocks || standaloneMovies) ? `
              <section class="library-type-section">
                <div class="library-type-heading"><span>Películas</span><span>${movieCount}</span></div>
                ${franchiseBlocks}${standaloneMovies}
              </section>
            ` : ''}
          </div>
        </details>
      `;
    }).join('');
  }

  function renderLibraryFiles(items) {
    const container = document.getElementById('library-content');
    if (!container) return;

    container.innerHTML = `
      <div class="library-file-list">
        ${items.map((item) => `
          <div class="library-file-row">
            <div class="library-file-kind"><span class="ui-icon" data-lucide="${item.media_type === 'movie' ? 'clapperboard' : 'play'}" aria-hidden="true"></span></div>
            <div class="library-file-copy">
              <strong>${escapeHtml(item.media_title || item.episode_title || 'Sin título')}</strong>
              <span>
                ${escapeHtml(libraryChannelName(item))}
                ${item.media_type === 'movie'
                  ? (item.franchise ? ` · ${escapeHtml(item.franchise)}` : ' · Película')
                  : ` · ${escapeHtml(libraryMediaItemLabel(item))}${item.episode_title ? ` · ${escapeHtml(item.episode_title)}` : ''}`}
              </span>
            </div>
            <div class="library-file-meta">${escapeHtml(libraryMetaLine(item))}</div>
          </div>
        `).join('')}
      </div>
    `;
  }

  function renderLibrarySummary(items) {
    const summary = document.getElementById('library-summary');
    if (!summary) return;

    const series = new Set();
    const franchises = new Set();
    let movies = 0;
    let episodes = 0;
    let duration = 0;
    let size = 0;

    items.forEach((item) => {
      duration += Number(item.duration) || 0;
      size += Number(item.file_size) || 0;
      if (item.media_type === 'movie') {
        movies += 1;
        if (item.franchise) franchises.add(`${libraryChannelName(item)}::${item.franchise}`);
      } else {
        episodes += 1;
        series.add(`${libraryChannelName(item)}::${item.media_title}`);
      }
    });

    summary.innerHTML = `
      <div class="library-summary-card"><strong>${items.length}</strong><span>Archivos</span></div>
      <div class="library-summary-card"><strong>${series.size}</strong><span>Series</span></div>
      <div class="library-summary-card"><strong>${episodes}</strong><span>Episodios</span></div>
      <div class="library-summary-card"><strong>${movies}</strong><span>Películas</span></div>
      <div class="library-summary-card"><strong>${franchises.size}</strong><span>Franquicias</span></div>
      <div class="library-summary-card library-summary-wide"><strong>${formatTime(duration)}</strong><span>Duración total</span></div>
      <div class="library-summary-card library-summary-wide"><strong>${formatBytes(size)}</strong><span>Almacenamiento</span></div>
    `;
  }

  function setLibraryState(state, message) {
    libraryFeedback.dataset.state = state;
    libraryStatus.textContent = message;
    libraryRetry.hidden = state !== 'error';
    librarySummary.hidden = state === 'loading' || state === 'error';
    libraryContent.setAttribute('aria-busy', state === 'loading');
    if (state !== 'ready') libraryContent.replaceChildren();
  }

  function renderLibrary() {
    document.getElementById('library-view-tree').setAttribute('aria-pressed', libraryViewMode === 'tree');
    document.getElementById('library-view-files').setAttribute('aria-pressed', libraryViewMode === 'files');

    if (libraryFeedback.dataset.state !== 'ready') return;
    if (libraryViewMode === 'files') renderLibraryFiles(libraryItemsCache);
    else renderLibraryTree(libraryItemsCache);
    renderIcons();
  }

  async function loadLibrary() {
    clearTimeout(searchDebounceTimer);
    libraryRequest?.abort();
    const controller = new AbortController();
    libraryRequest = controller;
    const query = librarySearch.value.trim();
    const url = query ? `/api/admin/library?q=${encodeURIComponent(query)}` : '/api/admin/library';
    setLibraryState('loading', query ? 'Buscando en la biblioteca…' : 'Cargando biblioteca…');

    try {
      const res = await fetch(url, { credentials: 'same-origin', signal: controller.signal });
      if (controller.signal.aborted || handleAuthFailure(res)) return;
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const items = await res.json();
      if (controller.signal.aborted) return;
      if (!Array.isArray(items)) throw new Error('Respuesta de biblioteca inválida.');

      libraryItemsCache = items;
      renderLibrarySummary(items);
      if (!items.length) {
        const message = query
          ? 'No hay coincidencias para esta búsqueda.'
          : 'La biblioteca está vacía. Añade archivos multimedia para verlos aquí.';
        setLibraryState('empty', message);
        return;
      }

      setLibraryState('ready', items.length === 1 ? '1 archivo encontrado.' : `${items.length} archivos encontrados.`);
      renderLibrary();
    } catch (err) {
      if (controller.signal.aborted) return;
      console.error('Error loading library:', err);
      setLibraryState('error', 'No se pudo cargar la biblioteca.');
    }
  }

  document.getElementById('library-view-tree').addEventListener('click', () => {
    libraryViewMode = 'tree';
    renderLibrary();
  });

  document.getElementById('library-view-files').addEventListener('click', () => {
    libraryViewMode = 'files';
    renderLibrary();
  });

  // =========================================================
  // GRUPOS DE ACCESO
  // =========================================================

  async function loadGroups() {
    const tbody = document.getElementById('groups-tbody');
    if (!tbody) return [];

    try {
      const res = await fetch('/api/admin/groups', { credentials: 'same-origin' });
      if (handleAuthFailure(res)) return [];
      const data = await readResponseData(res);
      if (!res.ok) throw new Error(getErrorMessage(data, `HTTP ${res.status}`));

      groupsCache = Array.isArray(data) ? data : [];
      tbody.innerHTML = '';

      if (!groupsCache.length) {
        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; color:var(--text-muted);">No hay grupos. Debes crear al menos uno antes de crear espectadores.</td></tr>';
        return groupsCache;
      }

      const usersById = new Map(usersCache.map((u) => [Number(u.id), u.username]));
      const channelsById = new Map(channelsCache.map((c) => [Number(c.id), c.name]));

      groupsCache.forEach((group) => {
        const userNames = (group.user_ids || []).map((id) => usersById.get(Number(id)) || `#${id}`);
        const channelNames = (group.channel_ids || []).map((id) => channelsById.get(Number(id)) || `#${id}`);
        const tr = document.createElement('tr');
        tr.innerHTML = `
          <td class="numeric-cell">${group.id}</td>
          <td><strong>${escapeHtml(group.name)}</strong></td>
          <td>${userNames.length ? userNames.map(escapeHtml).join(', ') : '<span class="text-muted">Sin usuarios</span>'}</td>
          <td>${channelNames.length ? channelNames.map(escapeHtml).join(', ') : '<span class="text-muted">Ninguno</span>'}</td>
          <td>
            <div class="action-buttons">
              <button type="button" class="btn-sm btn-outline btn-edit-group" data-group-id="${group.id}">Editar</button>
              <button type="button" class="btn-sm btn-danger btn-delete-group" data-group-id="${group.id}" data-group-name="${escapeHtml(group.name)}">Eliminar</button>
            </div>
          </td>`;
        tbody.appendChild(tr);
      });

      tbody.querySelectorAll('.btn-edit-group').forEach((btn) => {
        btn.addEventListener('click', () => {
          const group = groupsCache.find((g) => Number(g.id) === Number(btn.dataset.groupId));
          if (group) openGroupModal(group, btn);
        });
      });

      tbody.querySelectorAll('.btn-delete-group').forEach((btn) => {
        btn.addEventListener('click', async () => {
          if (!await confirmAdminAction(
            `Se eliminará el grupo «${btn.dataset.groupName}». SimpliTV rechazará la operación si deja a un espectador sin grupo.`,
            'Eliminar grupo', btn
          )) return;
          try {
            const res = await fetch(`/api/admin/groups/${btn.dataset.groupId}`, { method: 'DELETE', credentials: 'same-origin' });
            if (handleAuthFailure(res)) return;
            const data = await readResponseData(res);
            if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo eliminar el grupo.'));
            const restoreFocus = document.activeElement === btn;
            await loadGroups();
            if (restoreFocus && document.activeElement === document.body) adminFocusFallback()?.focus();
            document.getElementById('groups-feedback').textContent = 'Grupo eliminado.';
          } catch (err) {
            alert(err.message || 'No se pudo eliminar el grupo.');
          }
        });
      });

      return groupsCache;
    } catch (err) {
      console.error('Error loading access groups:', err);
      tbody.innerHTML = '<tr><td colspan="5" class="admin-table-error">Error cargando grupos.</td></tr>';
      return [];
    }
  }

  function renderAccessChecks(containerId, items, selectedIds, kind) {
    const container = document.getElementById(containerId);
    if (!container) return;
    const selected = new Set((selectedIds || []).map(Number));

    if (!items.length) {
      container.innerHTML = '<span class="text-muted">No hay elementos disponibles.</span>';
      return;
    }

    container.innerHTML = items.map((item) => {
      const label = kind === 'user'
        ? `${item.username}${item.role === 'admin' ? ' (admin)' : ''}`
        : item.name;
      return `<label class="access-check-item">
        <input type="checkbox" value="${item.id}" ${selected.has(Number(item.id)) ? 'checked' : ''} />
        <span>${escapeHtml(label)}</span>
      </label>`;
    }).join('');
  }

  function openGroupModal(group, opener) {
    const modal = document.getElementById('modal-access-group');
    const idInput = document.getElementById('access-group-id');
    const nameInput = document.getElementById('access-group-name');
    const title = document.getElementById('access-group-title');
    const errorBox = document.getElementById('access-group-error');
    if (!modal || !idInput || !nameInput) return;

    idInput.value = group ? group.id : '';
    nameInput.value = group ? group.name : '';
    if (title) title.textContent = group ? `Editar Grupo: ${group.name}` : 'Crear Grupo de Acceso';
    if (errorBox) errorBox.classList.add('hidden');

    renderAccessChecks('access-group-users', usersCache, group?.user_ids || [], 'user');
    renderAccessChecks('access-group-channels', channelsCache, group?.channel_ids || [], 'channel');
    showAdminDialog(modal, opener);
  }

  const openCreateGroupButton = document.getElementById('btn-open-create-group');
  if (openCreateGroupButton) {
    openCreateGroupButton.addEventListener('click', async () => {
      await Promise.all([loadUsers(), loadChannels({ preserveSelection: true })]);
      if (!openCreateGroupButton.closest('.tab-content').classList.contains('active') || openDialogs.length) return;
      openGroupModal(null, openCreateGroupButton);
    });
  }

  const accessGroupForm = document.getElementById('form-access-group');
  if (accessGroupForm) {
    const submitButton = accessGroupForm.querySelector('[type="submit"]');
    const dialog = accessGroupForm.closest('dialog');
    accessGroupForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (submitButton.disabled) return;
      const view = dialogOpeners.get(dialog);
      const id = document.getElementById('access-group-id').value;
      const name = document.getElementById('access-group-name').value.trim();
      const errorBox = document.getElementById('access-group-error');
      if (errorBox) errorBox.classList.add('hidden');

      const userIds = Array.from(document.querySelectorAll('#access-group-users input:checked')).map((el) => Number(el.value));
      const channelIds = Array.from(document.querySelectorAll('#access-group-channels input:checked')).map((el) => Number(el.value));

      submitButton.disabled = true;
      try {
        const res = await fetch(id ? `/api/admin/groups/${id}` : '/api/admin/groups', {
          method: id ? 'PATCH' : 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, user_ids: userIds, channel_ids: channelIds }),
        });
        if (handleAuthFailure(res)) return;
        const data = await readResponseData(res);
        if (!res.ok) throw new Error(getErrorMessage(data, 'No se pudo guardar el grupo.'));

        await loadGroups();
        if (dialogOpeners.get(dialog) === view) closeAdminDialog(dialog);
        document.getElementById('groups-feedback').textContent = id ? 'Grupo actualizado.' : 'Grupo creado.';
      } catch (err) {
        if (dialog.open && dialogOpeners.get(dialog) === view && errorBox) {
          errorBox.textContent = err.message || 'No se pudo guardar el grupo.';
          errorBox.classList.remove('hidden');
        }
      } finally {
        submitButton.disabled = false;
      }
    });
  }

  async function refreshAdminCatalog() {
    if (catalogRefreshInFlight) {
      catalogRefreshQueued = true;
      return;
    }

    catalogRefreshInFlight = true;
    try {
      do {
        catalogRefreshQueued = false;
        const configuredChannelId = Number(activeChannelConfiguration?.channel_id);
        await loadChannels({ preserveSelection: true });

        if (configuredChannelId && !channelsCache.some(
          (channel) => Number(channel.id) === configuredChannelId
        )) {
          activeChannelConfiguration = null;
          ['modal-config-franchise', 'modal-config-series', 'modal-config-channel']
            .forEach((id) => closeAdminDialog(document.getElementById(id)));
        }

        await Promise.all([
          loadDashboardStats(),
          loadLibrary(),
          loadGroups(),
        ]);
        await loadSelectedChannelState();
      } while (catalogRefreshQueued);
    } finally {
      catalogRefreshInFlight = false;
    }
  }

  function connectCatalogEvents() {
    if (catalogEventSource) catalogEventSource.close();
    if (typeof EventSource === 'undefined') return;

    catalogEventSource = new EventSource('/api/channels/catalog-events');
    window.dispatchEvent(new CustomEvent('simplitv:catalog-source', { detail: catalogEventSource }));
    catalogEventSource.addEventListener('catalog-update', refreshAdminCatalog);
    catalogEventSource.onerror = () => {
      // EventSource reconnects automatically and receives the latest revision.
      console.warn('Flujo del catálogo desconectado; esperando reconexión.');
    };
  }

  // =========================================================
  // CERRAR SESIÓN
  // =========================================================

  const logoutButton =
    document.getElementById(
      'btn-admin-logout'
    );

  if (logoutButton) {
    logoutButton.addEventListener(
      'click',
      async () => {
        try {
          if (catalogEventSource) catalogEventSource.close();
          closeAudienceConnection();
          await fetch(
            '/api/auth/logout',
            {
              method: 'POST',
              credentials:
                'same-origin',
            }
          );
        } finally {
          window.location.href =
            '/login';
        }
      }
    );
  }

  // =========================================================
  // BOOT
  // =========================================================

  initAuth();

  // Keep the indicator current when the administration panel remains open.
  window.setInterval(() => {
    if (!systemUpdateButton?.classList.contains('restarting')) {
      loadSystemUpdateStatus();
    }
  }, 5 * 60 * 1000);
})();
