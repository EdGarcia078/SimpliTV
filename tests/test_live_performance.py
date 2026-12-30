import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlmodel import select

from app.api.live_checks import live_check, commit_access_change, wait_for_access_change
from app.core.security import generate_session_token, session_token_key
from app.core.telemetry import TelemetryTracker
from app.models.access import AccessGroup, GroupChannelAccess, UserAccessGroup
from app.models.channel import Channel
from app.models.media import MediaItem
from app.models.preferences import UserBlockedChannel
from app.models.user import User, UserSession
from app.services.access_realtime import build_user_access_fingerprint
from app.services.account_policy import AccountPolicy
from app.services.cache_warmer import CacheWarmer
from app.services.channel import ChannelEngine
from app.services.normalization import normalization_manager


@pytest.mark.asyncio
async def test_simultaneous_checks_share_sql_but_not_authorization(test_db):
    db = test_db
    bind = db.get_bind()
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=1)
    db.add(Channel(id=1, name="Live"))
    db.add(AccessGroup(id=1, name="Family"))
    db.add(AccountPolicy(id=1, idle_minutes=10))
    tokens = {}
    for uid in range(1, 11):
        db.add(User(id=uid, username=f"viewer{uid}", password_hash="unused",
                    is_active=uid != 7, must_change_password=uid == 8))
        tokens[uid] = generate_session_token()
    db.flush()
    db.add(GroupChannelAccess(group_id=1, channel_id=1))
    for uid, token in tokens.items():
        if uid != 6:
            db.add(UserAccessGroup(user_id=uid, group_id=1))
        db.add(UserSession(
            user_id=uid, session_token=session_token_key(token), expires_at=end,
            absolute_expires_at=now if uid == 9 else end,
            last_activity_at=now - timedelta(minutes=20) if uid == 10 else now,
        ))
    db.add(UserBlockedChannel(user_id=5, channel_id=1))
    db.commit()
    baseline = [build_user_access_fingerprint(db, db.get(User, uid)) for uid in range(1, 7)]
    queries = []

    def count(*args):
        queries.append(args[2])

    event.listen(bind, "before_cursor_execute", count)
    try:
        calls = [live_check(bind, token, uid, fingerprint=build_user_access_fingerprint)
                 for uid, token in tokens.items()]
        calls += [live_check(bind, token, uid) for uid, token in tokens.items()]
        results = await asyncio.gather(*calls)
        assert results[:10] == baseline + [None] * 4
        assert results[10:] == [True] * 6 + [None] * 4
        assert len(queries) == 4
    finally:
        event.remove(bind, "before_cursor_execute", count)
    assert not await live_check(bind, tokens[1], 2)
    assert not await live_check(bind, session_token_key(tokens[1]), 1)
    assert await live_check(bind, tokens[1], 1, 1)
    for uid in (5, 6):
        assert not await live_check(bind, tokens[uid], uid, 1)

    wake = asyncio.create_task(wait_for_access_change(bind))
    await asyncio.sleep(0)
    db.add(UserBlockedChannel(user_id=1, channel_id=1))
    commit_access_change(db)
    await asyncio.wait_for(wake, timeout=0.25)
    assert not await live_check(bind, tokens[1], 1, 1)
    assert await live_check(bind, tokens[2], 2, 1)
    db.delete(db.exec(select(UserSession).where(UserSession.user_id == 2)).one())
    db.commit()
    assert not await live_check(bind, tokens[2], 2)


@pytest.mark.asyncio
async def test_catchup_reads_candidate_projection_once_and_keeps_history(test_db):
    db = test_db
    db.add(Channel(id=1, name="Catchup", batch_size=3))
    db.flush()
    for number in range(1, 5):
        db.add(MediaItem(channel_id=1, media_title="A", episode_number=number, duration=10,
                         relative_path=f"A/{number}.mp4", file_path=f"/A/{number}.mp4"))
    db.commit()
    engine = ChannelEngine()
    await engine.initialize(db)
    pb = engine._get_playback_state(1)
    target = pb._started_at + timedelta(seconds=105)
    queries = []

    def count(*args):
        if "media_items.last_played_at" in args[2] and "WHERE media_items.channel_id =" in args[2]:
            queries.append(args[2])

    event.listen(db.get_bind(), "before_cursor_execute", count)
    try:
        async with pb._lock:
            assert await engine._catch_up_locked(db, pb, target) == 10
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", count)
    assert len(queries) == 1
    assert "file_path" not in queries[0]
    items = db.exec(select(MediaItem)).all()
    assert sum(item.play_count for item in items) == 11
    assert pb._next_episode_id in {item.id for item in items}
    assert (target - pb._started_at).total_seconds() == 5


def test_warming_yields_to_conversion_and_slow_starts(monkeypatch):
    warmer = CacheWarmer()
    monkeypatch.setattr(normalization_manager, "get_active_job", lambda: object())
    assert warmer.should_defer()
    tracker = TelemetryTracker()
    for _ in range(2):
        tracker.record_range_request("video", None, 300)
    assert tracker.slow_start_recently()
    for _ in range(5):
        tracker.record_range_request("video", None, 20)
    assert not tracker.slow_start_recently()


@pytest.mark.asyncio
async def test_broadcast_sharing_expires_at_turn_and_revision(test_db, monkeypatch):
    from types import SimpleNamespace
    from app.api.channels import _broadcast, channel_engine

    reads = []

    async def sample(session, channel_id):
        reads.append(channel_id)
        return SimpleNamespace(remaining_time=60)

    monkeypatch.setattr(channel_engine, "get_current_state", sample)
    await asyncio.gather(*(_broadcast(test_db, 2) for _ in range(10)))
    assert reads == [2]
    await _broadcast(test_db, 2)
    channel_engine._publish_channel_changed(channel_engine._get_playback_state(2))
    await _broadcast(test_db, 2)
    assert reads == [2, 2, 2]


def test_initial_revisions_and_speculative_requests(client, test_db, monkeypatch):
    from app.services.channel import channel_engine
    from app.services.scanner import get_library_revision

    test_db.add(Channel(id=1, name="Live"))
    test_db.flush()
    test_db.add(MediaItem(channel_id=1, media_title="A", episode_number=1, duration=300,
                          relative_path="Live/A.mp4", file_path="/A.mp4"))
    test_db.commit()
    listing = client.get("/api/channels")
    assert listing.headers["X-Catalog-Revision"] == str(get_library_revision(test_db))
    assert len(listing.headers["X-Access-Revision"]) == 16
    assert client.get("/api/admin/channels").headers["X-Catalog-Revision"] == listing.headers["X-Catalog-Revision"]
    warming = []
    monkeypatch.setattr(channel_engine, "queue_neighbor_warming", lambda *args: warming.append(args))
    state = client.get("/api/channels/1/now-playing?warm=false")
    assert state.status_code == 200
    assert state.headers["X-Channel-Revision"] == str(channel_engine.revision(1))
    assert not warming
    assert client.get("/api/channels/1/now-playing").status_code == 200
    assert len(warming) == 1
