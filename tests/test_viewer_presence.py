import asyncio
import json

import pytest
from fastapi import HTTPException, Request, Response

from app.api.admin_audience import audience_events
from app.api.auth import record_activity
from app.core.security import generate_session_token, get_session_expiry, session_token_key
from app.models.access import AccessGroup, GroupChannelAccess, UserAccessGroup
from app.models.channel import Channel
from app.models.user import UserSession
from app.services.viewer_presence import ViewerPresence


def test_presence_ignores_late_reports_and_expires_without_heartbeat(monkeypatch):
    now = 100.0
    monkeypatch.setattr("app.services.viewer_presence.monotonic", lambda: now)
    presence = ViewerPresence()
    presence.report(1, "session", "first", 1, 10)
    presence.report(1, "session", "second", 1, 10)
    revision, signals = presence.snapshot()
    assert signals == {(1, "session", 10)}

    now += 10
    presence.report(1, "session", "second", 2, 10)
    assert presence.revision() == revision

    presence.report(1, "session", "first", 3, 0)
    presence.report(1, "session", "first", 2, 20)
    assert presence.snapshot()[1] == {(1, "session", 10)}

    now += 31
    assert presence.snapshot()[1] == set()


@pytest.mark.asyncio
async def test_admin_audience_tracks_playback_separately_from_session_activity(
    test_db, admin_user, normal_user, monkeypatch,
):
    monkeypatch.setattr("app.api.admin_audience._PRESENCE_CHECK_SECONDS", 0.01)
    monkeypatch.setattr("app.api.admin_audience._VALIDATION_SECONDS", 0.03)
    # An ordinary user can submit activity but cannot subscribe to the audience.
    monitor_token, first_token, second_token, viewer_token = (generate_session_token() for _ in range(4))
    monitor, first_session, second_session, viewer = [
        UserSession(user_id=user.id, session_token=session_token_key(token), expires_at=get_session_expiry())
        for token, user in (
            (monitor_token, admin_user), (first_token, admin_user),
            (second_token, admin_user), (viewer_token, normal_user),
        )
    ]
    alpha = Channel(name="Alfa")
    beta = Channel(name="Beta")
    test_db.add_all([monitor, first_session, second_session, viewer, alpha, beta])
    test_db.commit()
    alpha_id, beta_id = alpha.id, beta.id

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request({"type": "http", "headers": []}, receive=receive)
    with pytest.raises(HTTPException) as denied:
        await audience_events(request, viewer_token, None, normal_user, test_db)
    assert denied.value.status_code == 403

    def report(token, page, sequence, channel):
        record_activity(
            Response(), token, None, str(channel), f"{page:032x}:{sequence}", test_db,
        )

    response = await audience_events(request, monitor_token, None, admin_user, test_db)
    stream = response.body_iterator

    async def read_update():
        event = await asyncio.wait_for(anext(stream), 2)
        assert event.startswith("event: audience-update\ndata: ")
        return json.loads(event.splitlines()[1][6:])

    def row(channel_id, name, *other_viewers):
        return {"channel_id": channel_id, "name": name, "viewers": [admin_user.username, *other_viewers]}

    try:
        assert await anext(stream) == "retry: 1000\n\n"
        assert await read_update() == []
        report(viewer_token, 1, 1, beta_id)  # No group grants access to Beta.
        record_activity(Response(), first_token, None, None, None, test_db)
        last_activity = first_session.last_activity_at
        report(first_token, 1, 1, alpha_id)
        report(first_token, 2, 1, alpha_id)
        report(second_token, 1, 1, alpha_id)
        assert await read_update() == [row(alpha_id, "Alfa")]
        test_db.refresh(first_session)
        assert first_session.last_activity_at == last_activity

        group = AccessGroup(name="Beta")
        test_db.add(group)
        test_db.flush()
        test_db.add_all([
            UserAccessGroup(user_id=normal_user.id, group_id=group.id),
            GroupChannelAccess(group_id=group.id, channel_id=beta_id),
        ])
        test_db.commit()
        report(first_token, 1, 2, beta_id)
        report(viewer_token, 1, 2, beta_id)
        assert await read_update() == [
            row(beta_id, "Beta", normal_user.username),
            row(alpha_id, "Alfa"),
        ]

        report(first_token, 1, 3, 0)
        report(first_token, 1, 2, beta_id)  # A delayed start cannot revive a stopped tab.
        report(viewer_token, 1, 3, 0)
        assert await read_update() == [row(alpha_id, "Alfa")]

        report(first_token, 2, 2, 0)
        test_db.delete(second_session)
        test_db.commit()
        assert await read_update() == []

        test_db.delete(monitor)
        test_db.commit()
        assert await asyncio.wait_for(anext(stream), 2) == "event: session-invalid\ndata: {}\n\n"
    finally:
        await stream.aclose()
