from datetime import datetime, timedelta, timezone

from sqlmodel import select

from app.api.stream import _live_stream_access_check
from app.core.security import SESSION_COOKIE_NAME, as_utc, session_token_key
from app.models.channel import Channel
from app.models.media import MediaItem
from app.models.user import UserSession


def save_policy(client, idle_minutes, min_password_length=15):
    return client.put("/api/admin/account-policy", json={
        "idle_minutes": idle_minutes,
        "min_password_length": min_password_length,
    })


def login(client, username, password):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200
    return response.cookies[SESSION_COOKIE_NAME]


def viewer_session(client, normal_user):
    return login(client, normal_user.username, "viewer123")


def find_session(db, token):
    return db.exec(select(UserSession).where(UserSession.session_token == session_token_key(token))).one()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def restore_admin(client, token):
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, token)


def test_new_password_policy_leaves_existing_credentials_valid(client, test_db, normal_user):
    admin = client.cookies[SESSION_COOKIE_NAME]
    assert save_policy(client, 60).status_code == 200
    viewer = viewer_session(client, normal_user)
    assert save_policy(client, None).status_code == 403

    reset = f"/api/admin/users/{normal_user.id}/reset-password"
    restore_admin(client, admin)
    for password in ("The short one", "viewer_test123456789", "Password123456789", "漢" * 25):
        assert client.post(reset, json={"new_password": password}).status_code == 400

    assert client.post(reset, json={"new_password": "Three birds fly before dawn"}).status_code == 200
    assert test_db.exec(select(UserSession).where(UserSession.session_token == session_token_key(viewer))).first() is None
    login(client, normal_user.username, "Three birds fly before dawn")


def test_idle_uses_explicit_activity_and_expires_without_it(client, test_db, normal_user):
    assert save_policy(client, 1).status_code == 200
    token = viewer_session(client, normal_user)
    row = find_session(test_db, token)
    row.last_activity_at = datetime.now(timezone.utc) - timedelta(seconds=30)
    test_db.commit()
    before = as_utc(row.last_activity_at)
    assert client.get("/api/auth/me").status_code == 200
    assert as_utc(find_session(test_db, token).last_activity_at) == before
    assert client.post("/api/auth/activity").status_code == 204
    assert as_utc(find_session(test_db, token).last_activity_at) > before
    row.last_activity_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    test_db.commit()
    assert client.post("/api/auth/activity").status_code == 401


def test_unlimited_idle_preserves_hard_expiry(client, test_db, normal_user):
    assert save_policy(client, None).status_code == 200
    token = viewer_session(client, normal_user)
    row = find_session(test_db, token)
    row.last_activity_at = datetime.now(timezone.utc) - timedelta(days=40)
    test_db.commit()
    assert client.get("/api/auth/me").status_code == 200
    row.absolute_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    test_db.commit()
    assert client.get("/api/auth/me").status_code == 401


def test_individual_revocation_stops_stream_and_leaves_other_session(client, test_db, admin_user):
    first = client.cookies[SESSION_COOKIE_NAME]
    second = login(client, admin_user.username, "admin123")
    channel = Channel(name="Canal de prueba")
    test_db.add(channel)
    test_db.flush()
    media = MediaItem(
        channel_id=channel.id,
        media_title="Programa de prueba",
        episode_number=1,
        relative_path="demo.mp4",
        file_path="demo.mp4",
    )
    test_db.add(media)
    test_db.commit()
    stream_check = _live_stream_access_check(
        test_db.get_bind(), token=first, user_id=admin_user.id, channel_id=channel.id, media_id=media.id
    )
    assert stream_check()
    url = f"/api/admin/users/{admin_user.id}/sessions"
    sessions = client.get(url).json()
    assert len(sessions) == 2
    target = next(row for row in sessions if not row["current"])
    assert set(target) == {"id", "user_agent", "created_at", "last_activity_at", "current"}

    assert client.delete(f"{url}/{target['id']}").status_code == 204
    assert not stream_check()
    assert client.get("/api/auth/me").status_code == 200
    assert client.delete(url).status_code == 204
    client.cookies.clear()
    assert client.get("/api/auth/me", headers=bearer(second)).status_code == 401


def test_policy_activation_gives_legacy_sessions_a_full_initial_window(client, test_db):
    token = client.cookies[SESSION_COOKIE_NAME]
    row = find_session(test_db, token)
    row.created_at = datetime.now(timezone.utc) - timedelta(days=1)
    row.last_activity_at = None
    test_db.commit()
    assert save_policy(client, 1).status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    assert find_session(test_db, token).last_activity_at is not None
