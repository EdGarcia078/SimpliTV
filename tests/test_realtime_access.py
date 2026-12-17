import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from threading import get_ident
from unittest.mock import Mock

import pytest
import yaml
from fastapi import Request
from sqlmodel import Session, select

from app.api.auth import access_events
from app.api.channels import catalog_events
from app.core.security import (
    generate_session_token, get_session_absolute_expiry, get_session_expiry,
    hash_password, session_token_key,
)
from app.models.access import AccessGroup, GroupChannelAccess, UserAccessGroup
from app.models.channel import Channel
from app.models.preferences import UserBlockedChannel, UserPreference
from app.models.user import User, UserSession
from app.services.access import user_can_access_channel
from app.services.access_realtime import (
    build_user_access_fingerprint,
    build_user_access_snapshot,
)
from app.services import appearance
from app.services.appearance import Appearance, AppearanceUpdate, save_appearance
from app.services.languages import save_language
from app.services.media_config import ensure_channel_config
from app.services.scanner import bump_library_revision, get_library_revision


def _channel(
    session: Session,
    root: Path,
    name: str,
    *,
    sensitive: bool = False,
) -> Channel:
    channel_dir = root / name
    channel_dir.mkdir(parents=True, exist_ok=True)
    config_path = ensure_channel_config(channel_dir)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    data["name"] = name
    data["sensitive_content"] = sensitive
    config_path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    channel = Channel(name=name, folder_name=name)
    session.add(channel)
    session.commit()
    session.refresh(channel)
    return channel


def _viewer(session: Session) -> User:
    user = User(
        username="realtime_viewer",
        password_hash=hash_password("password123"),
        role="user",
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def test_access_fingerprint_tracks_preferences_groups_and_sensitive_yaml(
    test_db: Session,
    sample_media_dir: Path,
):
    viewer = _viewer(test_db)
    channel_a = _channel(test_db, sample_media_dir, "Realtime A")
    channel_b = _channel(test_db, sample_media_dir, "Realtime B")

    group = AccessGroup(name="Realtime group")
    test_db.add(group)
    test_db.commit()
    test_db.refresh(group)
    test_db.add(UserAccessGroup(user_id=viewer.id, group_id=group.id))
    test_db.add(GroupChannelAccess(group_id=group.id, channel_id=channel_a.id))
    test_db.commit()

    initial = build_user_access_snapshot(test_db, viewer)
    initial_fp = build_user_access_fingerprint(test_db, viewer)
    assert initial["visible_channel_ids"] == [channel_a.id]
    assert user_can_access_channel(test_db, viewer, channel_a.id)
    assert not user_can_access_channel(test_db, viewer, channel_b.id)

    # Personal channel block: another device must observe the preference change
    # even though the viewer/group objects themselves did not change.
    test_db.add(UserBlockedChannel(user_id=viewer.id, channel_id=channel_a.id))
    test_db.commit()
    blocked_fp = build_user_access_fingerprint(test_db, viewer)
    assert blocked_fp != initial_fp
    assert build_user_access_snapshot(test_db, viewer)["visible_channel_ids"] == []
    assert not user_can_access_channel(test_db, viewer, channel_a.id)

    test_db.delete(test_db.get(UserBlockedChannel, (viewer.id, channel_a.id)))
    test_db.commit()

    # Group permission update: revoke A and grant B.
    grant_a = test_db.get(GroupChannelAccess, (group.id, channel_a.id))
    assert grant_a is not None
    test_db.delete(grant_a)
    test_db.add(GroupChannelAccess(group_id=group.id, channel_id=channel_b.id))
    test_db.commit()
    group_fp = build_user_access_fingerprint(test_db, viewer)
    assert group_fp != initial_fp
    assert build_user_access_snapshot(test_db, viewer)["visible_channel_ids"] == [channel_b.id]
    assert not user_can_access_channel(test_db, viewer, channel_a.id)
    assert user_can_access_channel(test_db, viewer, channel_b.id)

    # Editing the portable channel.yaml sensitivity flag must also be visible to
    # the realtime detector, even though that operation does not touch SQLite.
    config_path = sample_media_dir / "Realtime B" / "channel.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["sensitive_content"] = True
    config_path.write_text(
        yaml.safe_dump(config, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    sensitive_fp = build_user_access_fingerprint(test_db, viewer)
    assert sensitive_fp != group_fp
    assert build_user_access_snapshot(test_db, viewer)["visible_channel_ids"] == []
    assert not user_can_access_channel(test_db, viewer, channel_b.id)

    # Enabling sensitive mode on another device restores B and changes the same
    # account-wide fingerprint.
    test_db.add(UserPreference(user_id=viewer.id, sensitive_content_enabled=True))
    test_db.commit()
    sensitive_mode_fp = build_user_access_fingerprint(test_db, viewer)
    assert sensitive_mode_fp != sensitive_fp
    assert build_user_access_snapshot(test_db, viewer)["visible_channel_ids"] == [channel_b.id]
    assert user_can_access_channel(test_db, viewer, channel_b.id)


@pytest.mark.asyncio
async def test_access_sse_sends_authoritative_revision_on_every_connection(
    test_db: Session,
    sample_media_dir: Path,
    monkeypatch,
):
    viewer = _viewer(test_db)
    channel = _channel(test_db, sample_media_dir, "Realtime SSE")
    group = AccessGroup(name="Realtime SSE group")
    test_db.add(group)
    test_db.commit()
    test_db.refresh(group)
    test_db.add(UserAccessGroup(user_id=viewer.id, group_id=group.id))
    test_db.add(GroupChannelAccess(group_id=group.id, channel_id=channel.id))

    token = generate_session_token()
    test_db.add(
        UserSession(
            session_token=token,
            user_id=viewer.id,
            expires_at=get_session_expiry(),
        )
    )
    test_db.commit()
    event_loop_thread = get_ident()
    fingerprint_threads = []

    def fingerprint(session, user):
        fingerprint_threads.append(get_ident())
        return build_user_access_fingerprint(session, user)

    monkeypatch.setattr("app.api.auth.build_user_access_fingerprint", fingerprint)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(
        {"type": "http", "method": "GET", "path": "/api/auth/access-events", "headers": []},
        receive=receive,
    )
    response = await access_events(
        request=request,
        session_cookie=token,
        current_user=viewer,
        session=test_db,
    )

    iterator = response.body_iterator
    first = await iterator.__anext__()
    second = await iterator.__anext__()
    assert "retry: 1000" in first
    assert "event: access-update" in second
    assert '"initial": true' in second

    # Simulate device B blocking the current channel. Device A's already-open
    # SSE iterator must emit a new access revision on the next polling cycle.
    test_db.add(UserBlockedChannel(user_id=viewer.id, channel_id=channel.id))
    test_db.commit()
    changed = await iterator.__anext__()
    assert "event: access-update" in changed
    assert '"initial": true' not in changed
    assert len(fingerprint_threads) == 2
    assert event_loop_thread not in fingerprint_threads

    test_db.delete(test_db.exec(select(UserSession)).one())
    test_db.commit()
    assert await iterator.__anext__() == "event: session-invalid\ndata: {}\n\n"
    with pytest.raises(StopAsyncIteration):
        await iterator.__anext__()


@pytest.mark.asyncio
async def test_catalog_sse_shares_revision_and_checks_each_session(test_db, monkeypatch):
    viewer = _viewer(test_db)
    tokens = [generate_session_token() for _ in range(3)]
    now = datetime.now(timezone.utc)
    sessions = [UserSession(
        user_id=viewer.id,
        session_token=session_token_key(token),
        expires_at=get_session_expiry(),
        absolute_expires_at=get_session_absolute_expiry(now),
    ) for token in tokens]
    test_db.add_all(sessions)
    test_db.commit()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    revision_read = Mock(wraps=get_library_revision)
    monkeypatch.setattr("app.api.channels.get_library_revision", revision_read)
    appearance_read = Mock(wraps=appearance._read_appearance)
    monkeypatch.setattr(appearance, "_read_appearance", appearance_read)
    streams = []
    for token in tokens:
        request = Request({"type": "http", "headers": []}, receive=receive)
        response = await catalog_events(request, token, None, viewer, test_db)
        stream = response.body_iterator
        streams.append(stream)
        assert "retry: 1000" in await anext(stream)
        assert await anext(stream) == "event: catalog-update\ndata: 0\n\n"

        initial = await anext(stream)
        assert initial.startswith("event: appearance-update\n")
        assert json.loads(initial.splitlines()[1][6:])["appearance"]["name"] == "SimpliTV"
        language = await anext(stream)
        assert language.startswith("event: language-update\n")
        assert json.loads(language.splitlines()[1][6:])["code"] == "en"

    revision_read.reset_mock()
    bump_library_revision(test_db)
    test_db.delete(sessions[-1])
    test_db.commit()

    try:
        events = await asyncio.wait_for(
            asyncio.gather(*(anext(stream, None) for stream in streams)), timeout=3,
        )
        assert events == ["event: catalog-update\ndata: 1\n\n"] * 2 + [None]
        assert revision_read.call_count == 1
        assert appearance_read.call_count == 1
        changed = Appearance(name="Canal Ed", accent="#37d9c0")
        save_appearance(test_db, AppearanceUpdate(appearance=changed, logo_action="keep"))
        event = await asyncio.wait_for(anext(streams[0]), timeout=3)
        assert event.startswith("event: appearance-update\n")
        assert json.loads(event.splitlines()[1][6:])["appearance"] == changed.model_dump()

        save_appearance(test_db, AppearanceUpdate(appearance=Appearance(), logo_action="remove"))
        event = await asyncio.wait_for(anext(streams[0]), timeout=3)
        assert event == initial

        save_language(test_db, "es")
        language = await asyncio.wait_for(anext(streams[0]), timeout=3)
        assert language.startswith("event: language-update\n")
        assert json.loads(language.splitlines()[1][6:])["code"] == "es"

        request = Request({"type": "http", "headers": []}, receive=receive)
        response = await catalog_events(request, tokens[0], None, viewer, test_db)
        reconnected = response.body_iterator
        streams.append(reconnected)
        await anext(reconnected)
        assert await anext(reconnected) == "event: catalog-update\ndata: 1\n\n"
        assert await anext(reconnected) == initial
        assert await anext(reconnected) == language
    finally:
        await asyncio.gather(*(stream.aclose() for stream in streams))
