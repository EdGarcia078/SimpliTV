from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

from httpx import ASGITransport, AsyncClient
import pytest
from sqlmodel import Session

from app.core.config import settings
from app.core.security import SESSION_COOKIE_NAME, generate_session_token, session_token_key
from app.db.session import get_session
from app.main import app
from app.models.user import UserSession
from app.services import languages


def test_language_catalog_covers_both_built_in_languages():
    english = languages.registry.builtin["en"].messages
    spanish = languages.registry.builtin["es"].messages
    assert english.keys() == spanish.keys()
    for path in Path("app/static").glob("*.html"):
        assert set(re.findall(r"\{\{t:([\w.]+)\}\}", path.read_text())) <= english.keys()
    for path in Path("app/static/js").glob("*.js"):
        if path.name != "lucide.min.js":
            for key in re.findall(r'\b(?:t|fragment|html)\(["\']([\w.]+)["\']', path.read_text()):
                assert key in english, (path, key)


def test_local_pack_cannot_change_message_arguments():
    pack = {
        "version": 1, "code": "fr", "name": "Français", "direction": "ltr",
        "messages": {"ui.sign_in_name": "Connexion — {installation}"},
    }
    with pytest.raises(ValueError, match="Invalid variables"):
        languages.parse_pack(
            json.dumps(pack).encode(), "fr", languages.registry.builtin["en"],
        )


@pytest.mark.asyncio
async def test_public_language_uses_english_and_keeps_admin_writes_private(test_db, monkeypatch):
    monkeypatch.setattr("app.main.engine", test_db.get_bind())
    app.dependency_overrides[get_session] = lambda: test_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as browser:
            initial = await browser.get("/api/language")
            assert initial.json()["code"] == "en"
            assert initial.json()["revision"] == 0
            assert (await browser.get("/api/language", headers={
                "If-None-Match": initial.headers["ETag"],
            })).status_code == 304
            assert (await browser.get("/login")).headers["Content-Language"] == "en"
            assert (await browser.put("/api/admin/language", json={"code": "es"})).status_code == 401
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest.mark.asyncio
async def test_switching_language_and_reloading_packs(admin_user, test_db, tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.engine", test_db.get_bind())
    monkeypatch.setattr(settings, "LANGUAGE_PACK_DIR", tmp_path)
    monkeypatch.setattr(languages, "SCAN_INTERVAL_SECONDS", 0)

    def override_get_session():
        with Session(test_db.get_bind()) as session:
            yield session

    token = generate_session_token()
    now = datetime.now(timezone.utc)
    test_db.add(UserSession(
        user_id=admin_user.id, session_token=session_token_key(token),
        expires_at=now + timedelta(days=1), absolute_expires_at=now + timedelta(days=2),
    ))
    test_db.commit()
    app.dependency_overrides[get_session] = override_get_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver",
            cookies={SESSION_COOKIE_NAME: token},
        ) as client:
            saved = await client.put("/api/admin/language", json={"code": "es"})
            assert saved.status_code == 200
            assert saved.json()["code"] == "es"
            assert saved.json()["revision"] == 1
            repeated = await client.put("/api/admin/language", json={"code": "es"})
            assert repeated.json()["revision"] == 1
            assert (await client.get("/admin")).headers["Content-Language"] == "es"
            assert "Idioma del sistema" in (await client.get("/admin")).text
            assert (await client.get("/manifest.webmanifest")).json()["lang"] == "es"
            invalid = await client.patch("/api/auth/me", json={})
            assert invalid.json()["detail"][0]["msg"] == "El campo es obligatorio."
            assert (await client.patch("/api/auth/me", json={"current_password": "wrong"})).json() == {
                "code": "auth.invalid_current_password",
                "detail": "La contraseña actual no es correcta.",
                "params": {},
            }
            with Session(test_db.get_bind()) as reopened:
                assert languages.current_language(reopened).pack.code == "es"

            french = tmp_path / "fr.json"
            data = {"version": 1, "code": "fr", "name": "Français", "direction": "ltr",
                    "messages": {"language.heading": "Langues"}}
            french.write_text(json.dumps(data), encoding="utf-8")
            listed = (await client.get("/api/language")).json()
            assert [pack["code"] for pack in listed["available"]] == ["en", "es", "fr"]

            selected = (await client.put("/api/admin/language", json={"code": "fr"})).json()
            messages = (await client.get(f"/api/language/catalog/{selected['catalog']}")).json()
            assert messages["language.heading"] == "Langues"
            assert messages["language.label"] == "System language"

            # A failed replacement keeps the previously validated pack.
            french.write_text('{"version": 1', encoding="utf-8")
            assert (await client.get("/api/language")).json()["catalog"] == selected["catalog"]
            data["messages"]["language.heading"] = '</script><span aria-label="example">Texte</span>'
            french.write_text(json.dumps(data), encoding="utf-8")
            html = (await client.get("/admin")).text
            assert "&lt;/script&gt;&lt;span" in html
            assert "</script><span" not in html
            assert (await client.get("/api/language")).json()["catalog"] != selected["catalog"]

            french.unlink()
            assert (await client.get("/api/language")).json()["code"] == "en"
            assert (await client.put("/api/admin/language", json={"code": "fr"})).status_code == 422

    finally:
        app.dependency_overrides.pop(get_session, None)
