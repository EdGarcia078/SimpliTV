from base64 import b64encode
from io import BytesIO

import pytest
from PIL import Image
from sqlmodel import Session

from app.services.appearance import Appearance, AppearanceUpdate, contrast, load_appearance, save_appearance


def png_logo(color="blue"):
    output = BytesIO()
    with Image.new("RGBA", (8, 8), color) as image:
        image.save(output, format="PNG")
    return b64encode(output.getvalue()).decode("ascii")


def test_appearance_publish_and_restore(admin_client):
    endpoint = "/api/admin/appearance"
    defaults = admin_client.get(endpoint).json()["defaults"]
    baseline = admin_client.get("/api/appearance")
    original_etag = baseline.headers["etag"]
    original_manifest = admin_client.get("/manifest.webmanifest").json()
    original_icons = [admin_client.get(icon["src"]).content for icon in original_manifest["icons"]]
    appearance = {
        **defaults, "name": "Ed <TV>", "accent": "#37D9C0",
        "background": "#ffffff", "surface": "#37d9c0",
    }
    saved = admin_client.put(endpoint, json={
        "appearance": appearance, "logo_action": "replace", "logo": png_logo(),
    })
    assert saved.status_code == 200, saved.text
    published = admin_client.get("/api/appearance", headers={"If-None-Match": original_etag})
    assert published.status_code == 200
    assert published.json()["appearance"] == saved.json()["appearance"]
    assert published.headers["etag"] != original_etag
    logo_url = saved.json()["logo_url"]
    assert logo_url.startswith("/appearance/logo/")
    logo = admin_client.get(logo_url)
    assert logo.headers["content-type"] == "image/webp"
    assert "immutable" in logo.headers["cache-control"]
    with Image.open(BytesIO(logo.content)) as image:
        assert image.size == (8, 8)

    for page in ("/", "/admin"):
        html = admin_client.get(page).text
        assert "Ed &lt;TV&gt;" in html
        assert "--primary-accent:#37d9c0" in html
        assert logo_url in html
    manifest = admin_client.get("/manifest.webmanifest").json()
    assert manifest["id"] == "/"
    assert manifest["name"] == manifest["short_name"] == appearance["name"]
    assert manifest["theme_color"] == manifest["background_color"] == appearance["background"]
    assert manifest["start_url"] == original_manifest["start_url"]
    assert manifest["scope"] == original_manifest["scope"]
    assert [icon["src"] for icon in manifest["icons"]] != [icon["src"] for icon in original_manifest["icons"]]
    for icon, original_icon in zip(manifest["icons"], original_icons, strict=True):
        response = admin_client.get(icon["src"])
        assert response.status_code == 200
        assert response.content != original_icon
        with Image.open(BytesIO(response.content)) as image:
            assert "%dx%d" % image.size == icon["sizes"]

    renamed = admin_client.put(endpoint, json={
        "appearance": {**appearance, "name": "Otro nombre"}, "logo_action": "keep",
    })
    assert renamed.json()["logo_url"] == logo_url
    assert admin_client.get("/manifest.webmanifest").json()["name"] == "Otro nombre"

    relogo = admin_client.put(endpoint, json={
        "appearance": appearance, "logo_action": "replace", "logo": png_logo("orange"),
    })
    assert relogo.status_code == 200, relogo.text
    new_manifest = admin_client.get("/manifest.webmanifest").json()
    for old_icon, new_icon in zip(manifest["icons"], new_manifest["icons"], strict=True):
        assert old_icon["src"] != new_icon["src"]
        response = admin_client.get(new_icon["src"])
        assert response.status_code == 200
        with Image.open(BytesIO(response.content)) as image:
            center = image.getpixel((image.width // 2, image.height // 2))
            assert center[0] > center[2]

    restored = admin_client.put(endpoint, json={
        "appearance": defaults, "logo_action": "remove",
    })
    assert restored.status_code == 200
    assert restored.json()["appearance"] == defaults
    restored_public = admin_client.get("/api/appearance", headers={"If-None-Match": original_etag})
    assert restored_public.status_code == 304
    assert restored_public.content == b""
    assert restored.json()["logo_url"] == restored.json()["default_logo_url"]
    assert admin_client.get(logo_url).status_code == 404
    restored_manifest = admin_client.get("/manifest.webmanifest").json()
    assert restored_manifest == original_manifest
    for icon, original_icon in zip(restored_manifest["icons"], original_icons, strict=True):
        response = admin_client.get(icon["src"])
        assert response.status_code == 200
        assert response.content == original_icon


def test_appearance_rejects_invalid_drafts_without_publishing(admin_client):
    endpoint = "/api/admin/appearance"
    before = admin_client.get(endpoint).json()
    for changes in (
        {"appearance": {**before["appearance"], "surface": "#fffffg"}, "logo_action": "keep"},
        {"appearance": before["appearance"], "logo_action": "replace", "logo": "aW1hZ2U="},
    ):
        assert admin_client.put(endpoint, json=changes).status_code == 422
        assert admin_client.get(endpoint).json() == before


def test_appearance_preview_matches_saved_css_without_publishing(admin_client):
    endpoint = "/api/admin/appearance"
    before = admin_client.get("/api/appearance")
    draft = {"accent": "#f4f4f5", "background": "#f4f4f5", "surface": "#f4f4f5"}

    assert admin_client.post(f"{endpoint}/preview", json={**draft, "surface": "#invalid"}).status_code == 422
    preview = admin_client.post(f"{endpoint}/preview", json=draft)
    assert preview.status_code == 200
    assert admin_client.get("/api/appearance", headers={"If-None-Match": before.headers["etag"]}).status_code == 304

    saved = admin_client.put(endpoint, json={"appearance": draft, "logo_action": "keep"})
    assert saved.status_code == 200
    css = preview.json()["css"]
    assert css == saved.json()["css"] == admin_client.get("/api/appearance").json()["css"]
    for foreground, background, minimum in (
        ("--preferred-text-main", "--bg-color", 4.5),
        ("--surface-text-muted", "--surface-color", 4.5),
        ("--on-accent-hover", "--primary-hover", 4.5),
        ("--theme-panel-focus", "--surface-color", 3),
        ("--admin-panel-warning-ink", "--admin-panel-warning-fill", 4.5),
        ("--admin-selection-text", "--admin-selection", 4.5),
    ):
        assert contrast(css[foreground], css[background]) >= minimum


def test_appearance_text_mode_preserves_choices_and_matches_preview(admin_client):
    endpoint = "/api/admin/appearance"
    manual = {
        "background": "#ffffff",
        "surface": "#ffffff",
        "auto_text_colors": False,
        "text_main": "#ffffff",
        "text_muted": "#fefefe",
    }
    preview = admin_client.post(f"{endpoint}/preview", json=manual)
    saved = admin_client.put(endpoint, json={"appearance": manual, "logo_action": "keep"})
    assert saved.status_code == 200, saved.text
    assert preview.json()["css"] == saved.json()["css"]
    css = admin_client.get("/api/appearance").json()["css"]
    assert css == saved.json()["css"]
    assert css["--preferred-text-main"] == "#ffffff"
    assert css["--surface-text-muted"] == "#fefefe"
    assert css["--admin-selection-text"] == "#ffffff"
    assert css["--admin-row-hover-muted"] == "#fefefe"
    assert admin_client.get(endpoint).json()["appearance"]["auto_text_colors"] is False

    automatic = {**manual, "auto_text_colors": True}
    saved = admin_client.put(endpoint, json={"appearance": automatic, "logo_action": "keep"})
    assert saved.status_code == 200, saved.text
    css = saved.json()["css"]
    assert css == Appearance(background="#ffffff", surface="#ffffff").css_values()
    assert saved.json()["appearance"]["text_main"] == "#ffffff"
    assert saved.json()["appearance"]["text_muted"] == "#fefefe"

    saved = admin_client.put(endpoint, json={
        "appearance": {"background": "#ffffff", "surface": "#ffffff", "auto_text_colors": False},
        "logo_action": "keep",
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["css"] == preview.json()["css"]


def test_public_appearance_only_exposes_branding(unauth_client):
    response = unauth_client.get("/api/appearance")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert set(response.json()) == {"appearance", "css", "logo_url", "logo_type", "apple_icon"}
    unchanged = unauth_client.get("/api/appearance", headers={"If-None-Match": response.headers["etag"]})
    assert unchanged.status_code == 304
    assert unchanged.content == b""
    assert unchanged.headers["cache-control"] == "no-store"


def test_viewers_cannot_edit_or_preview_appearance(auth_client):
    response = auth_client.put("/api/admin/appearance", json={})
    assert response.status_code == 403
    assert auth_client.post("/api/admin/appearance/preview", json={}).status_code == 403


def test_failed_appearance_commit_keeps_published_snapshot(test_db, monkeypatch):
    original = load_appearance(test_db)

    def fail_commit():
        raise RuntimeError("commit failed")

    with Session(test_db.get_bind()) as writer:
        monkeypatch.setattr(writer, "commit", fail_commit)
        update = AppearanceUpdate(appearance=Appearance(name="Failed appearance"), logo_action="keep")
        with pytest.raises(RuntimeError, match="commit failed"):
            save_appearance(writer, update)

    assert load_appearance(test_db) == original
