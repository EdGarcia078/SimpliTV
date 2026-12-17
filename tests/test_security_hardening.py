from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock

import httpx
import pytest
from fastapi import Request
from sqlmodel import Session, select

from app.api import auth
from app.api.deps import _find_valid_user_session
from app.core import request_security
from app.core.config import settings
from app.core.request_security import LoginRateLimiter, get_client_ip
from app.core.security import (
    SESSION_COOKIE_NAME,
    as_utc,
    generate_session_token,
    get_session_expiry,
    hash_password,
    session_token_key,
    session_token_matches,
)
from app.db.session import ensure_default_admin, get_session
from app.main import app
from app.models.user import AdminSetupCode, User, UserSession
from app.services.admin_setup import MAX_SETUP_ATTEMPTS, issue_admin_setup_code


def test_security_headers_and_private_same_origin_policy(unauth_client):
    response = unauth_client.get('/login')
    assert response.status_code == 200
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['x-frame-options'] == 'DENY'
    assert response.headers['referrer-policy'] == 'no-referrer'
    assert "frame-ancestors 'none'" in response.headers['content-security-policy']
    assert "script-src 'self'" in response.headers['content-security-policy']
    assert 'access-control-allow-origin' not in response.headers


def test_api_docs_are_disabled_by_default(unauth_client):
    assert settings.ENABLE_API_DOCS is False
    assert unauth_client.get('/docs').status_code == 404
    assert unauth_client.get('/redoc').status_code == 404
    assert unauth_client.get('/openapi.json').status_code == 404


def test_sensitive_project_files_are_not_http_static_files(unauth_client):
    for path in ('/.env', '/simplitv.db', '/.git/HEAD', '/optimization_profile.json'):
        assert unauth_client.get(path).status_code == 404


def test_cross_site_browser_mutation_is_rejected(auth_client):
    blocked = auth_client.post(
        '/api/auth/logout',
        headers={
            'Origin': 'https://evil.example',
            'Sec-Fetch-Site': 'cross-site',
        },
    )
    assert blocked.status_code == 403

    # Same-host browser traffic remains valid for HTTP LAN installations.
    allowed = auth_client.post(
        '/api/auth/logout',
        headers={
            'Origin': 'http://testserver',
            'Sec-Fetch-Site': 'same-origin',
        },
    )
    assert allowed.status_code == 200


@pytest.mark.asyncio
async def test_body_limit_applies_to_streamed_json(unauth_client, normal_user, monkeypatch):
    json_body = b'{"username":"viewer_test","password":"viewer123"}'
    monkeypatch.setattr(settings, "MAX_REQUEST_BODY_BYTES", len(json_body))

    async def chunks(suffix=b""):
        yield json_body[:16]
        yield json_body[16:] + suffix

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver",
    ) as client:
        headers = {"Content-Type": "application/json"}
        allowed = await client.post("/api/auth/login", headers=headers, content=chunks())
        assert allowed.status_code == 200
        assert "content-length" not in allowed.request.headers

        rejected = await client.post("/api/auth/login", headers=headers, content=chunks(b" "))
        assert rejected.status_code == 413
        assert rejected.headers["cache-control"] == "no-store"
        assert rejected.headers["x-content-type-options"] == "nosniff"


def test_login_cookie_supports_http_lan_by_default(unauth_client, normal_user):
    response = unauth_client.post(
        '/api/auth/login',
        json={'username': normal_user.username, 'password': 'viewer123'},
    )
    assert response.status_code == 200
    cookie = response.headers['set-cookie']
    assert 'HttpOnly' in cookie
    assert 'SameSite=lax' in cookie
    assert 'Secure' not in cookie


def test_login_cookie_can_be_hardened_for_https(unauth_client, normal_user, monkeypatch):
    monkeypatch.setattr(settings, 'SECURE_COOKIES', True)
    response = unauth_client.post(
        '/api/auth/login',
        json={'username': normal_user.username, 'password': 'viewer123'},
    )
    assert response.status_code == 200
    assert 'Secure' in response.headers['set-cookie']


def test_new_sessions_are_hashed_in_database(unauth_client, test_db: Session, normal_user):
    response = unauth_client.post(
        '/api/auth/login',
        json={'username': normal_user.username, 'password': 'viewer123'},
    )
    assert response.status_code == 200
    raw_token = response.cookies.get(SESSION_COOKIE_NAME)
    assert raw_token

    stored = test_db.exec(
        select(UserSession).where(UserSession.user_id == normal_user.id)
    ).all()
    assert stored
    assert any(row.session_token == session_token_key(raw_token) for row in stored)
    assert all(row.session_token != raw_token for row in stored)


def test_session_comparison_reserves_the_digest_format():
    token = generate_session_token()
    digest = session_token_key(token)
    assert session_token_matches(digest, token)
    assert session_token_matches(token, token)
    assert not session_token_matches(digest, digest)


def test_session_lookup_rejects_the_reserved_format_before_querying():
    db = Mock(spec=Session)
    assert _find_valid_user_session(db, session_token_key(generate_session_token())) is None
    db.exec.assert_not_called()


def test_legacy_plaintext_session_is_migrated_on_use(
    unauth_client,
    test_db: Session,
    normal_user,
):
    token = generate_session_token()
    legacy = UserSession(
        session_token=token,
        user_id=normal_user.id,
        expires_at=get_session_expiry(),
    )
    test_db.add(legacy)
    test_db.commit()

    unauth_client.cookies.set(SESSION_COOKIE_NAME, token)
    response = unauth_client.get('/api/auth/me')
    assert response.status_code == 200

    test_db.refresh(legacy)
    assert legacy.session_token == session_token_key(token)
    assert legacy.absolute_expires_at is not None

    unauth_client.cookies.clear()
    response = unauth_client.get('/api/auth/me', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200


def test_session_renewal_never_crosses_absolute_expiry(
    auth_client,
    test_db: Session,
    normal_user,
):
    token = auth_client.cookies.get(SESSION_COOKIE_NAME)
    row = test_db.exec(
        select(UserSession).where(UserSession.session_token == session_token_key(token))
    ).one()
    hard_limit = datetime.now(timezone.utc) + timedelta(minutes=30)
    row.absolute_expires_at = hard_limit
    row.expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
    test_db.add(row)
    test_db.commit()

    assert auth_client.get('/api/auth/me').status_code == 200
    test_db.refresh(row)
    assert as_utc(row.expires_at) <= hard_limit


def test_login_rate_limit_blocks_repeated_guessing(unauth_client, normal_user):
    for _ in range(settings.LOGIN_MAX_FAILURES):
        response = unauth_client.post(
            '/api/auth/login',
            json={'username': normal_user.username, 'password': 'incorrect-password'},
        )
        assert response.status_code == 401

    blocked = unauth_client.post(
        '/api/auth/login',
        json={'username': normal_user.username, 'password': 'incorrect-password'},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers['retry-after']) > 0


def test_login_limiter_bounds_state_and_expires_entries(monkeypatch):
    now = 100.0
    monkeypatch.setattr(request_security, "monotonic", lambda: now)
    monkeypatch.setattr(settings, "LOGIN_IP_MAX_FAILURES", 2)
    monkeypatch.setattr(settings, "LOGIN_WINDOW_SECONDS", 60)
    monkeypatch.setattr(settings, "LOGIN_LOCKOUT_SECONDS", 60)
    limiter = LoginRateLimiter()
    monkeypatch.setattr(limiter, "_MAX_IP_BUCKETS", 2)
    monkeypatch.setattr(limiter, "_MAX_PAIR_BUCKETS", 2)
    first_ip, second_ip, third_ip = "192.0.2.1", "192.0.2.2", "192.0.2.3"

    assert limiter.check(first_ip, "viewer") == (True, 0)
    assert not limiter._pair and not limiter._ip
    limiter.record_failure(first_ip, "viewer")
    limiter.record_failure(first_ip, "viewer")
    assert limiter.check(first_ip, "other") == (False, 60)
    assert len(limiter._pair) == 1

    limiter.record_failure(second_ip, "viewer")
    assert limiter.check(second_ip, "viewer") == (True, 0)
    assert limiter.check(second_ip, "other") == (False, 30)
    assert limiter.check(third_ip, "viewer") == (False, 30)

    # A login can finish after other requests fill the maps.
    limiter.record_failure(third_ip, "viewer")
    assert len(limiter._pair) == len(limiter._ip) == 2

    now += 61
    assert limiter.check(third_ip, "viewer") == (True, 0)
    assert not limiter._pair and not limiter._ip


def test_initial_admin_setup_creates_a_session_and_consumes_console_code(
    unauth_client,
    test_db: Session,
    capsys,
):
    admin = ensure_default_admin(test_db)
    assert admin is not None
    assert admin.must_change_password is True

    assert unauth_client.get('/api/admin/users').status_code == 401
    setup_page = unauth_client.get('/change-password')
    assert setup_page.status_code == 200
    assert 'session-activity.js' not in setup_page.text
    assert 'change-password.js' in setup_page.text
    existing = UserSession(
        user_id=admin.id, session_token=session_token_key(generate_session_token()),
        expires_at=get_session_expiry(),
    )
    test_db.add(existing)
    test_db.commit()
    existing_id = existing.id
    issue_admin_setup_code(test_db)
    assert test_db.get(UserSession, existing_id) is None
    first_code = capsys.readouterr().err.strip().rsplit(" ", 1)[-1]
    issue_admin_setup_code(test_db)
    code = capsys.readouterr().err.strip().rsplit(" ", 1)[-1]
    assert code != first_code
    assert test_db.get(AdminSetupCode, admin.id).digest == session_token_key(code)
    endpoint = '/api/auth/change-default-password'
    payload = {'setup_code': code, 'new_password': 'a-stronger-admin-password'}
    assert unauth_client.post(endpoint, json={**payload, 'setup_code': first_code}).status_code == 401
    assert unauth_client.post(endpoint, json={**payload, 'new_password': 'short'}).status_code == 400

    changed = unauth_client.post(endpoint, json=payload)
    assert changed.status_code == 200
    assert changed.json()['must_change_password'] is False
    assert unauth_client.get('/api/admin/users').status_code == 200
    assert unauth_client.post(endpoint, json=payload).status_code == 409


def test_initial_admin_setup_rejects_expired_and_exhausted_codes(unauth_client, test_db, capsys):
    admin = ensure_default_admin(test_db)
    issue_admin_setup_code(test_db)
    code = capsys.readouterr().err.strip().rsplit(" ", 1)[-1]
    record = test_db.get(AdminSetupCode, admin.id)
    record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    test_db.commit()

    endpoint = '/api/auth/change-default-password'
    password = 'a-stronger-admin-password'
    assert unauth_client.post(endpoint, json={'setup_code': code, 'new_password': password}).status_code == 401

    issue_admin_setup_code(test_db)
    code = capsys.readouterr().err.strip().rsplit(" ", 1)[-1]
    for _ in range(MAX_SETUP_ATTEMPTS):
        result = unauth_client.post(endpoint, json={'setup_code': 'invalid', 'new_password': password})
        assert result.status_code == 401
    assert unauth_client.post(endpoint, json={'setup_code': code, 'new_password': password}).status_code == 401


def test_initial_admin_code_can_only_be_consumed_by_one_request(
    unauth_client, test_db, capsys, monkeypatch,
):
    admin = ensure_default_admin(test_db)
    issue_admin_setup_code(test_db)
    code = capsys.readouterr().err.strip().rsplit(" ", 1)[-1]
    bind = test_db.get_bind()
    before_save = Barrier(2)

    def separate_session():
        with Session(bind) as session:
            yield session

    def synchronized_hash(password):
        result = hash_password(password)
        before_save.wait(timeout=10)
        return result

    monkeypatch.setitem(app.dependency_overrides, get_session, separate_session)
    monkeypatch.setattr(auth, "hash_password", synchronized_hash)

    def submit(password):
        return unauth_client.post('/api/auth/change-default-password', json={
            'setup_code': code, 'new_password': password,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, ['a-stronger-admin-password', 'another-admin-password']))
    assert sorted(response.status_code for response in responses) == [200, 401]
    with Session(bind) as session:
        assert len(session.exec(select(UserSession).where(UserSession.user_id == admin.id)).all()) == 1


def test_new_password_policy_does_not_break_existing_short_passwords(
    unauth_client,
    admin_client,
    normal_user,
):
    # Existing installations keep authenticating; only newly-set passwords need 12+.
    assert unauth_client.post(
        '/api/auth/login',
        json={'username': normal_user.username, 'password': 'viewer123'},
    ).status_code == 200

    rejected = admin_client.post(
        f'/api/admin/users/{normal_user.id}/reset-password',
        json={'new_password': 'shortpass'},
    )
    assert rejected.status_code == 400
    assert '12' in rejected.json()['detail']


def test_forwarded_client_ip_is_ignored_unless_peer_is_trusted(monkeypatch):
    scope = {
        'type': 'http',
        'method': 'POST',
        'path': '/api/auth/login',
        'headers': [(b'x-forwarded-for', b'203.0.113.50')],
        'client': ('192.0.2.10', 50000),
        'server': ('simplitv', 8000),
        'scheme': 'http',
        'query_string': b'',
    }
    request = Request(scope)
    monkeypatch.setattr(settings, 'TRUSTED_PROXIES', '')
    assert get_client_ip(request) == '192.0.2.10'

    monkeypatch.setattr(settings, 'TRUSTED_PROXIES', '192.0.2.10')
    assert get_client_ip(request) == '203.0.113.50'


def test_oversized_session_token_is_rejected_without_database_lookup(unauth_client):
    unauth_client.cookies.set(SESSION_COOKIE_NAME, 'x' * 1000)
    response = unauth_client.get('/api/auth/me')
    assert response.status_code == 401
