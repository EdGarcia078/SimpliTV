"""Progressive Web App metadata and service-worker generation for SimpliTV.

The PWA layer deliberately caches only public, content-versioned static assets.
Authenticated HTML, API responses and media streams always remain network-only,
so installing SimpliTV cannot persist private application data in Cache Storage.
"""

from __future__ import annotations

import json
from functools import lru_cache
from hashlib import sha256

from app.core.config import settings
from app.services.appearance import Appearance, pwa_icon_url
from app.services.client_assets import with_asset_version
from app.services.runtime_version import runtime_version


PWA_CACHE_PREFIX = "simplitv-static-"
# Other versioned files (including admin and installation artwork) use the
# normal immutable HTTP cache on demand. Never enumerate arbitrary new files.
_PLAYER_ASSETS = (
    "css/style.css", "icons/pwa-192.png", "js/appearance-live.js",
    "js/language-live.js", "js/pwa.js", "js/version-watch.js",
    "js/channel-state-cache.js", "js/session-activity.js", "js/form-feedback.js",
    "js/player.js",
)


def _versioned_static_url(path: str) -> str:
    return with_asset_version(f"/static/{path}")


def pwa_precache_urls() -> tuple[str, ...]:
    return tuple(map(_versioned_static_url, _PLAYER_ASSETS))


def web_app_manifest(appearance: Appearance, logo_hash: str | None, *, language=None) -> dict[str, object]:
    """Build the install manifest using the current static-asset fingerprint."""
    name = appearance.name if appearance.name != Appearance().name else settings.APP_NAME
    return {
        "id": "/",
        "name": name,
        "short_name": appearance.name,
        "description": language.text("pwa.description") if language else "Private television for your local media library.",
        "lang": language.pack.code if language else "en",
        "dir": language.pack.direction if language else "ltr",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": appearance.background,
        "theme_color": appearance.background,
        "icons": [
            {
                "src": pwa_icon_url(logo_hash, "192") if logo_hash else _versioned_static_url("icons/pwa-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": pwa_icon_url(logo_hash, "512") if logo_hash else _versioned_static_url("icons/pwa-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": pwa_icon_url(logo_hash, "maskable") if logo_hash else _versioned_static_url("icons/pwa-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }


@lru_cache(maxsize=1)
def service_worker_script() -> str:
    """Build a deployment-aware service worker with a strict static-only cache."""
    precache = json.dumps(pwa_precache_urls(), separators=(",", ":"))
    config = json.dumps(
        {
            "assetVersion": sha256(precache.encode()).hexdigest()[:20],
            "cachePrefix": PWA_CACHE_PREFIX,
            "deploymentId": runtime_version.deployment_id,
            "staticPrefix": "/static/",
        },
        separators=(",", ":"),
    )

    return f"""'use strict';

const CONFIG = Object.freeze({config});
const PRECACHE_URLS = Object.freeze({precache});
const STATIC_CACHE = `${{CONFIG.cachePrefix}}${{CONFIG.assetVersion}}`;

function cacheable(response) {{
  return response.status === 200 && response.type === 'basic' && !response.redirected &&
    response.headers.get('cache-control')?.includes('immutable');
}}

self.addEventListener('install', (event) => {{
  event.waitUntil((async () => {{
    const cache = await caches.open(STATIC_CACHE);
    await Promise.all(PRECACHE_URLS.map(async (url) => {{
      if (await cache.match(url)) return;
      // A concurrent deployment may have replaced this URL. Keep the previous
      // worker active instead of storing a redirect or an unversioned response.
      const response = await fetch(url, {{ redirect: 'error' }});
      if (!cacheable(response)) throw new Error('Static version changed');
      await cache.put(url, response);
    }}));
  }})());
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil((async () => {{
    const keys = await caches.keys();
    await Promise.all(keys.map((key) => {{
      if (key.startsWith(CONFIG.cachePrefix) && key !== STATIC_CACHE) {{
        return caches.delete(key);
      }}
      return Promise.resolve(false);
    }}));
    await self.clients.claim();
  }})());
}});

self.addEventListener('fetch', (event) => {{
  const request = event.request;
  if (request.method !== 'GET' || request.headers.has('range')) return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // Security boundary: never intercept documents, /api/, media streams or any
  // future authenticated endpoint. Only current, fingerprinted /static/ assets
  // are eligible for Cache Storage.
  if (!url.pathname.startsWith(CONFIG.staticPrefix)) return;
  if (!PRECACHE_URLS.includes(url.pathname + url.search)) return;

  event.respondWith((async () => {{
    const cache = await caches.open(STATIC_CACHE);
    const cached = await cache.match(request);
    if (cached) return cached;

    const response = await fetch(request);
    if (cacheable(response)) {{
      await cache.put(request, response.clone());
    }}
    return response;
  }})());
}});
"""
