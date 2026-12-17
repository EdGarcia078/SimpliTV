(() => {
  'use strict';

  const bootstrap = document.getElementById('simplitv-language');
  if (!bootstrap) return;

  let { messages, ...snapshot } = JSON.parse(bootstrap.textContent);
  bootstrap.remove();
  let source;
  let etag;
  let version = 0;
  let latestRevision = snapshot.revision;
  let reading = false;
  let retryNeeded = false;
  let pluralRules;
  const englishPlurals = new Intl.PluralRules('en');
  const bindings = new Map();
  const parameters = /\{([a-zA-Z][a-zA-Z_0-9]*)\}/g;
  const marker = /^i18n:([a-z][a-z0-9_.]*)(?::(.+))?$/;
  const translatedAttributes = ['aria-label', 'placeholder', 'title', 'alt', 'data-appearance-title'];

  function locale() {
    try {
      return Intl.getCanonicalLocales(snapshot.code)[0];
    } catch {
      return 'en';
    }
  }

  function t(key, params = {}) {
    let value = Object.hasOwn(messages, key) ? messages[key] : key;
    if (typeof value === 'object') {
      pluralRules ??= new Intl.PluralRules(locale());
      const rules = snapshot.fallback_plurals?.includes(key) ? englishPlurals : pluralRules;
      value = value[rules.select(params.count)] ?? value.other;
    }
    return value.replace(parameters, (part, name) => Object.hasOwn(params, name) ? String(params[name]) : part);
  }

  function paintTitle() {
    const title = document.querySelector('title[data-appearance-title]');
    const name = document.querySelector('meta[name="apple-mobile-web-app-title"]')?.content;
    if (title && name) document.title = title.dataset.appearanceTitle.replace(/\{name\}/g, () => name);
  }

  function paintMarkers(root) {
    if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_NODE) return;
    for (const attribute of translatedAttributes) {
      const selector = '[data-i18n-' + attribute + ']';
      const matched = Array.from(root.querySelectorAll(selector));
      if (root.matches?.(selector)) matched.unshift(root);
      for (const element of matched) {
        if (bindings.get(element)?.has(attribute)) continue;
        const [key, values] = element.getAttribute('data-i18n-' + attribute).split(':');
        element.setAttribute(attribute, t(key, values ? JSON.parse(decodeURIComponent(values)) : {}));
      }
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_COMMENT);
    while (walker.nextNode()) {
      const comment = walker.currentNode;
      const match = marker.exec(comment.data);
      const text = comment.nextSibling;
      if (match && text?.nodeType === Node.TEXT_NODE && text.nextSibling?.nodeValue === '/i18n') {
        text.nodeValue = t(match[1], match[2] ? JSON.parse(decodeURIComponent(match[2])) : {});
      }
    }
  }

  function html(key, params) {
    return t(key, params).replace(/[&<>"']/g, (char) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[char]);
  }

  function markerKey(key, params) {
    return params ? key + ':' + encodeURIComponent(JSON.stringify(params)).replace(/-/g, '%2D') : key;
  }

  function fragment(key, params) {
    return '<!--i18n:' + markerKey(key, params) + '-->' + html(key, params) + '<!--/i18n-->';
  }

  function htmlAttribute(attribute, key, params) {
    return attribute + '="' + html(key, params) + '" data-i18n-' + attribute + '="' + markerKey(key, params) + '"';
  }

  function setBinding(element, attribute, key, params) {
    if (!element) return;
    if (!bindings.has(element)) bindings.set(element, new Map());
    const properties = bindings.get(element);
    const value = t(key, params);
    properties.set(attribute, { key, params, value });
    if (attribute) element.setAttribute(attribute, value);
    else element.textContent = value;
  }

  function show(element, value = '') {
    if (value && typeof value === 'object') {
      setBinding(element, null, value.key, value.params);
    } else if (element) {
      bindings.get(element)?.delete(null);
      element.textContent = value;
    }
  }

  function reply(data, fallback) {
    if (typeof data?.code === 'string' && Object.hasOwn(messages, data.code)) {
      return { key: data.code, params: data.params };
    }
    if (typeof data?.detail === 'string') return data.detail;
    return { key: fallback };
  }

  function paintBindings() {
    for (const [element, properties] of bindings) {
      for (const [attribute, binding] of properties) {
        const current = attribute ? element.getAttribute(attribute) : element.textContent;
        if (current !== binding.value) {
          properties.delete(attribute);
          continue;
        }
        setBinding(element, attribute, binding.key, binding.params);
      }
      if (!element.isConnected || !properties.size) bindings.delete(element);
    }
  }

  async function apply(next) {
    if (next.revision < latestRevision) return false;
    latestRevision = next.revision;
    const previous = snapshot;
    const attempt = ++version;
    if (JSON.stringify(next) === JSON.stringify(previous)) return true;
    let catalog = messages;
    if (next.catalog !== previous.catalog) {
      const response = await fetch('/api/language/catalog/' + encodeURIComponent(next.catalog));
      if (!response.ok) return false;
      catalog = await response.json();
    }
    if (attempt !== version) return false;
    snapshot = next;
    messages = catalog;
    if (next.catalog !== previous.catalog || next.code !== previous.code || next.direction !== previous.direction ||
        JSON.stringify(next.fallback_plurals) !== JSON.stringify(previous.fallback_plurals)) {
      pluralRules = undefined;
      document.documentElement.lang = snapshot.code;
      document.documentElement.dir = snapshot.direction;
      paintMarkers(document);
      paintBindings();
      paintTitle();
      window.dispatchEvent(new Event('simplitv:language-changed'));
    }
    window.dispatchEvent(new Event('simplitv:languages-updated'));
    return true;
  }

  async function refresh(force = false) {
    if (reading || (!force && (document.hidden || (source?.readyState === 1 && !retryNeeded)))) return false;
    reading = true;
    const started = version;
    try {
      const response = await fetch('/api/language', {
        cache: 'no-store',
        headers: etag ? { 'If-None-Match': etag } : {},
      });
      if (response.status === 304) return true;
      if (!response.ok || started !== version) return false;
      const payload = await response.json();
      if (started !== version || !await apply(payload)) return false;
      etag = response.headers.get('ETag');
      retryNeeded = false;
      return true;
    } catch {
      return false;
    } finally {
      reading = false;
    }
  }

  window.SimpliTVLanguage = Object.freeze({
    get snapshot() { return snapshot; },
    t,
    show,
    reply,
    locale,
    number: (value, options) => Number(value).toLocaleString(locale(), options),
    html,
    fragment,
    htmlAttribute,
    text: (element, key, params) => setBinding(element, null, key, params),
    attribute: setBinding,
    apply,
    refresh,
  });

  const observer = new MutationObserver((changes) => {
    let removedElements = false;
    for (const change of changes) {
      for (const node of change.addedNodes) {
        if (node.nodeType === Node.ELEMENT_NODE) paintMarkers(node);
      }
      for (const node of change.removedNodes) {
        removedElements ||= node.nodeType === Node.ELEMENT_NODE && !node.isConnected;
      }
    }
    if (removedElements) {
      for (const element of bindings.keys()) {
        if (!element.isConnected) bindings.delete(element);
      }
    }
  });
  observer.observe(document.body, { childList: true, subtree: true });

  window.addEventListener('simplitv:catalog-source', ({ detail }) => {
    source = detail;
    detail.addEventListener('language-update', async ({ data }) => {
      if (source !== detail) return;
      etag = undefined;
      try {
        retryNeeded = !await apply(JSON.parse(data));
      } catch {
        retryNeeded = true;
      }
      if (retryNeeded) refresh(true);
    });
    detail.addEventListener('error', () => refresh());
  });
  document.addEventListener('visibilitychange', () => refresh());
  window.addEventListener('online', () => refresh());
  window.addEventListener('pageshow', () => refresh());
  window.setInterval(refresh, 2000);
})();
