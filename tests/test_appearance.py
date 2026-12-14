from base64 import b64encode
from io import BytesIO

from PIL import Image


def png_logo(color="blue"):
    output = BytesIO()
    with Image.new("RGBA", (8, 8), color) as image:
        image.save(output, format="PNG")
    return b64encode(output.getvalue()).decode("ascii")


def test_appearance_publish_and_restore(admin_client):
    endpoint = "/api/admin/appearance"
    defaults = admin_client.get(endpoint).json()["defaults"]
    original_manifest = admin_client.get("/manifest.webmanifest").json()
    original_icons = [admin_client.get(icon["src"]).content for icon in original_manifest["icons"]]
    appearance = {**defaults, "name": "Ed <TV>", "accent": "#37D9C0", "background": "#111111"}
    saved = admin_client.put(endpoint, json={
        "appearance": appearance, "logo_action": "replace", "logo": png_logo(),
    })
    assert saved.status_code == 200, saved.text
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
        {"appearance": {**before["appearance"], "surface": "#ffffff"}, "logo_action": "keep"},
        {"appearance": before["appearance"], "logo_action": "replace", "logo": "aW1hZ2U="},
    ):
        assert admin_client.put(endpoint, json=changes).status_code == 422
        assert admin_client.get(endpoint).json() == before


def test_public_appearance_only_exposes_branding(unauth_client):
    response = unauth_client.get("/api/appearance")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert set(response.json()) == {"appearance", "css", "logo_url", "logo_type", "apple_icon"}


def test_viewers_cannot_edit_appearance(auth_client):
    response = auth_client.put("/api/admin/appearance", json={})
    assert response.status_code == 403
