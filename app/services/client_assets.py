"""Versioned browser assets and HTML shells for SimpliTV clients."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi.responses import HTMLResponse

from app.services.appearance import Appearance, logo_url, pwa_icon_url
from app.services.runtime_version import runtime_version


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_STATIC_REFERENCE_RE = re.compile(
    r'(?P<prefix>\b(?:src|href)=["\'])(?P<url>/static/[^"\']+)(?P<suffix>["\'])'
)


def with_asset_version(url: str) -> str:
    """Add or replace the cache-busting version on a local static URL."""
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "v"
    ]
    query.append(("v", runtime_version.asset_version))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


@lru_cache(maxsize=8)
def render_client_page(filename: str) -> str:
    """Render one HTML shell with automatic deployment metadata and asset URLs."""
    html = (STATIC_DIR / filename).read_text(encoding="utf-8")
    deployment_bootstrap = (
        f'<meta name="simplitv-deployment" content="{runtime_version.deployment_id}" />\n'
        '<meta name="theme-color" content="{{appearance_background}}" />\n'
        '<meta name="apple-mobile-web-app-capable" content="yes" />\n'
        '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />\n'
        '<meta name="apple-mobile-web-app-title" content="{{appearance_name}}" />\n'
        '<link rel="manifest" href="/manifest.webmanifest" />\n'
        '<link rel="apple-touch-icon" href="{{appearance_apple_icon}}" />\n'
        '<script src="/static/js/appearance-live.js" defer></script>\n'
        '<script src="/static/js/pwa.js" defer></script>\n'
        '<script src="/static/js/version-watch.js" defer></script>\n'
    )

    if "</head>" in html:
        html = html.replace("</head>", f"  {deployment_bootstrap}</head>", 1)
    else:
        html = deployment_bootstrap + html

    return _STATIC_REFERENCE_RE.sub(
        lambda match: (
            f'{match.group("prefix")}'
            f'{with_asset_version(match.group("url"))}'
            f'{match.group("suffix")}'
        ),
        html,
    )


def appearance_assets(appearance: Appearance, logo_hash: str | None) -> dict:
    return {
        "appearance": appearance.model_dump(),
        "css": appearance.css_values(),
        "logo_url": logo_url(logo_hash) if logo_hash else with_asset_version(logo_url(None)),
        "logo_type": "image/webp" if logo_hash else "image/png",
        "apple_icon": pwa_icon_url(logo_hash, "apple") if logo_hash else with_asset_version("/static/icons/apple-touch-icon.png"),
    }


@dataclass(frozen=True)
class AppearanceWire:
    body: bytes
    etag: str
    event: str


@lru_cache(maxsize=8)
def appearance_wire(appearance: Appearance, logo_hash: str | None) -> AppearanceWire:
    payload = json.dumps(appearance_assets(appearance, logo_hash), separators=(",", ":"))
    body = payload.encode("utf-8")
    return AppearanceWire(
        body=body,
        etag='"' + sha256(body).hexdigest() + '"',
        event=f"event: appearance-update\ndata: {payload}\n\n",
    )


def client_page(
    filename: str, appearance: Appearance, logo_hash: str | None, *, initial_setup: bool = False,
) -> HTMLResponse:
    """Serve an HTML shell that browsers must revalidate on navigation."""
    html = render_client_page(filename)
    assets = appearance_assets(appearance, logo_hash)
    css = ";".join(f"{key}:{value}" for key, value in assets["css"].items())
    replacements = {
        "name": escape(appearance.name),
        "background": appearance.background,
        "apple_icon": assets["apple_icon"],
        "logo": escape(assets["logo_url"]),
        "logo_type": assets["logo_type"],
        "theme": f'<style id="appearance-theme">:root{{{css}}}</style>',
    }
    html = re.sub(r"\{\{appearance_(\w+)\}\}", lambda m: replacements[m[1]], html)
    html = html.replace("{{initial_setup_hidden}}", "" if initial_setup else "hidden")
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-cache, max-age=0, must-revalidate",
            "Pragma": "no-cache",
        },
    )


def static_cache_control(requested_version: str | None) -> str:
    """Return the safe cache policy for a static asset request."""
    if requested_version == runtime_version.asset_version:
        return "public, max-age=31536000, immutable"
    return "no-cache, max-age=0, must-revalidate"
