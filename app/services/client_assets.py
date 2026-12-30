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
from app.services.languages import LanguageSnapshot, json_bytes, registry
from app.services.runtime_version import runtime_version


STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_STATIC_REFERENCE_RE = re.compile(
    r'(?P<prefix>\b(?:src|href)=["\'])(?P<url>/static/[^"\']+)(?P<suffix>["\'])'
)
_TRANSLATION = re.compile(r"\{\{t:([a-z][a-z0-9_.]*)\}\}")


def _asset_versions(directory: Path) -> dict[str, str]:
    versions = {}
    for folder in ("js", "css", "icons"):
        for path in (directory / folder).glob("*"):
            if path.suffix not in {".js", ".css", ".png", ".svg", ".webp", ".woff2"}:
                continue
            if path.is_file() and path.resolve().is_relative_to(directory):
                versions[f"/static/{folder}/{path.name}"] = sha256(path.read_bytes()).hexdigest()[:20]
    return versions


# Freeze the URL map with the HTML shells for the lifetime of this deployment.
ASSET_VERSIONS = _asset_versions(STATIC_DIR)


def with_asset_version(url: str) -> str:
    """Add or replace the cache-busting version on a local static URL."""
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "v"
    ]
    query.append(("v", ASSET_VERSIONS[parts.path]))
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

    html = html.replace("<head>", (
        '<head>\n  {{language_bootstrap}}\n'
        '  <script src="/static/js/language-live.js" defer></script>'
    ), 1)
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
    filename: str, appearance: Appearance, logo_hash: str | None, *,
    initial_setup: bool = False, language: LanguageSnapshot | None = None,
) -> HTMLResponse:
    """Serve an HTML shell that browsers must revalidate on navigation."""
    html = render_client_page(filename)
    if language is None:
        language = LanguageSnapshot(registry.builtin["en"], 0, registry.builtin)
    html = html.replace('<html lang="en">', f'<html lang="{language.pack.code}" dir="{language.pack.direction}">')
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
    html = _TRANSLATION.sub(lambda match: escape(language.text(match[1])), html)
    html = re.sub(r"(<title[^>]*>)([^<]*)(</title>)", lambda match: (
        match[1] + match[2].replace("{name}", escape(appearance.name)) + match[3]
    ), html)
    bootstrap = json_bytes({**language.payload(), "messages": language.messages()}).decode("utf-8")
    bootstrap = bootstrap.replace("<", "\\u003c")
    html = html.replace("{{language_bootstrap}}", f'<script type="application/json" id="simplitv-language">{bootstrap}</script>', 1)
    return HTMLResponse(
        html,
        headers={
            "Content-Language": language.pack.code,
            "Cache-Control": "no-cache, max-age=0, must-revalidate",
            "Pragma": "no-cache",
        },
    )


def static_cache_control(path: str, requested_version: str | None) -> str:
    """Return the safe cache policy for a static asset request."""
    if requested_version and requested_version == ASSET_VERSIONS.get(path):
        return "public, max-age=31536000, immutable"
    return "no-cache, max-age=0, must-revalidate"
