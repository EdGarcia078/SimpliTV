import asyncio
import os
import threading

import pytest
from sqlalchemy import event
from sqlmodel import select

from app.api.admin import list_access_groups
from app.models.access import AccessGroup, GroupChannelAccess, UserAccessGroup
from app.models.channel import Channel
from app.models.media import MediaItem
from app.services import media_config, scanner
from app.services.access import group_to_read


def test_yaml_cache_is_private_and_detects_replacements(tmp_path, monkeypatch):
    calls = []
    original = media_config.yaml.safe_load

    def count(handle):
        calls.append(handle.name)
        return original(handle)

    monkeypatch.setattr(media_config.yaml, "safe_load", count)
    config = media_config.load_channel_config(tmp_path)
    config.schedule.default.clear()
    config.sensitive_content = True
    again = media_config.load_channel_config(tmp_path)
    assert again.schedule.default and not again.sensitive_content
    assert len(calls) == 1

    again.sensitive_content = True
    media_config.save_channel_config(tmp_path, again)
    assert media_config.load_channel_config(tmp_path).sensitive_content
    path = tmp_path / "channel.yaml"
    old = path.stat()
    replacement = tmp_path / "replacement"
    replacement.write_text(path.read_text().replace("sensitive_content: true", "sensitive_content: no  "))
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(path)
    assert path.stat().st_size == old.st_size
    assert not media_config.load_channel_config(tmp_path).sensitive_content
    assert len(calls) == 3
    path.unlink()
    assert not media_config.load_channel_config(tmp_path).sensitive_content
    assert path.exists() and len(calls) == 4


@pytest.mark.asyncio
async def test_audit_yields_and_holds_lock_on_cancellation(test_db, tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    original = scanner._scan_library_unlocked

    async def blocked(worker, root):
        assert worker is not test_db
        entered.set()
        assert release.wait(5)
        return await original(worker, root)

    monkeypatch.setattr(scanner, "_scan_library_unlocked", blocked)
    task = asyncio.create_task(scanner.scan_library(test_db, tmp_path))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert scanner.library_sync_lock.locked()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not scanner.library_sync_lock.locked()


def test_browse_pages_totals_search_and_folders(client, test_db):
    test_db.add_all([Channel(id=1, name="A", display_order=2), Channel(id=2, name="B", display_order=1)])
    test_db.flush()
    for i in range(103):
        movie = i >= 100
        test_db.add(MediaItem(
            channel_id=1 + i % 2, episode_number=i, media_title="Cine" if movie else "Árbol",
            episode_title="Fin%_!" if i == 99 else None, media_type="movie" if movie else "episode",
            franchise="Épica" if i in (100, 102) else None, relative_path=str(i), file_path=str(i),
            duration=30, file_size=42,
        ))
    scanner.bump_library_revision(test_db)
    test_db.commit()
    url = "/api/admin/library"
    tree = client.get(url + "/browse").json()
    assert tree["revision"] == 1 and tree["items"] == []
    assert [row["name"] for row in tree["channels"]] == ["B", "A"]
    assert tree["summary"] == dict(files=103, movies=3, episodes=100, series=2, franchises=1,
                                   size=4326, duration=3090)
    pages = [client.get(url + "/browse", params={"view": "files", "page": i}).json()
             for i in (1, 2, 999)]
    assert [len(page["items"]) for page in pages] == [50, 50, 3]
    assert pages[-1]["page"] == 3
    assert [item for page in pages for item in page["items"]] == client.get(url).json()
    for q, count in [(" árBOL ", 100), ("ÉPICA", 2), ("%_", 1), ("unknown", 0)]:
        result = client.get(url + "/browse", params={"q": q, "view": "files"}).json()
        assert result["summary"]["files"] == count
        assert len(result["items"]) == min(count, 50)
    folder = client.get(url + "/folder", params={"channel_id": 1, "q": "épica"}).json()
    assert folder["revision"] == tree["revision"]
    assert [item["episode_number"] for item in folder["items"]] == [100, 102]


def test_group_list_is_three_queries(test_db, admin_user):
    test_db.add(Channel(id=1, name="A"))
    groups = [AccessGroup(name=str(i)) for i in range(10)]
    test_db.add_all(groups)
    test_db.flush()
    for group in groups[::2]:
        test_db.add(UserAccessGroup(group_id=group.id, user_id=admin_user.id))
        test_db.add(GroupChannelAccess(group_id=group.id, channel_id=1))
    test_db.commit()
    expected = [group_to_read(test_db, g) for g in test_db.exec(select(AccessGroup).order_by(AccessGroup.name))]
    calls = []
    event.listen(test_db.get_bind(), "before_cursor_execute", lambda *args: calls.append(args[2]))
    assert list_access_groups(test_db) == expected
    assert len(calls) == 3


def test_dashboard_identifies_job_for_deferred_library(client, monkeypatch):
    from app.services.normalization import NormalizationJob, normalization_manager
    from app.services.optimization import OptimizationJob, optimization_manager

    job = NormalizationJob(id=17)
    monkeypatch.setattr(normalization_manager, "get_active_job", lambda: job)
    monkeypatch.setattr(optimization_manager, "get_active_job", lambda: OptimizationJob(id=18))
    url = "/api/admin/dashboard/processing"
    result = client.get(url).json()["job"]
    assert (result["id"], result["operation"]) == (17, "normalization")
    job = None
    result = client.get(url).json()["job"]
    assert (result["id"], result["operation"]) == (18, "optimization")
