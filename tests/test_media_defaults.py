from typing import Literal

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import Field
from sqlmodel import Session

from app.db.session import get_session
from app.main import app
from app.services.media_config import ChannelConfig, PlaybackConfig, SeriesConfig, save_channel_config
from app.services.media_defaults import (
    CONFIG_FACTORIES,
    MediaConfigDefaults,
    media_defaults_for_admin,
    read_media_defaults,
    save_media_defaults,
)
from app.services.scanner import scan_library, upsert_episode_file


@pytest.fixture
def defaults_client(test_db, admin_user, monkeypatch):
    def use_test_database():
        yield test_db

    monkeypatch.setitem(app.dependency_overrides, get_session, use_test_database)
    client = TestClient(app)
    assert client.post(
        "/api/auth/login", json={"username": admin_user.username, "password": "admin123"},
    ).status_code == 200
    yield client
    client.close()


def test_admin_validates_and_persists_only_overrides(defaults_client, test_db, normal_user):
    client = defaults_client
    url = "/api/admin/media-defaults/series"
    initial = client.get(url).json()
    assert initial["values"] == initial["factory"]
    assert not {"name", "version"} & initial["schema"]["properties"].keys()
    assert initial["schema"]["$defs"]["PlaybackConfig"]["properties"]["mode"]["enum"] == [
        "random", "sequential",
    ]

    response = client.put(url, json={"playback": {"mode": "sequential"}})
    assert response.status_code == 200
    assert response.json()["values"]["playback"]["mode"] == "sequential"
    with Session(test_db.get_bind()) as saved:
        assert saved.get(MediaConfigDefaults, "series").overrides == {
            "playback": {"mode": "sequential"},
        }

    for changes in ({"name": "Otro"}, {"version": 99}, {"episodes_per_airing": 0}, {"playback": {"mode": "unknown"}}):
        assert client.put(url, json=changes).status_code == 422
    assert client.get(url).json()["values"]["playback"]["mode"] == "sequential"
    assert client.put(url, json={}).json()["values"] == initial["factory"]

    assert client.post("/api/auth/login", json={"username": normal_user.username, "password": "viewer123"}).status_code == 200
    assert client.get(url).status_code == 403
    assert client.put(url, json={}).status_code == 403


@pytest.mark.asyncio
async def test_channel_local_settings_are_not_inherited(defaults_client, test_db, tmp_path):
    url = "/api/admin/media-defaults/channel"
    slots = [{"start": "20:00", "end": "22:00"}]
    weights = {"Movies/Loose.mp4": 9}
    test_db.add(MediaConfigDefaults(kind="channel", overrides={
        "sensitive_content": True,
        "schedule": {"default_weights": {"series": 7}, "slots": slots},
        "loose_movie_weights": weights,
    }))
    test_db.commit()

    settings = defaults_client.get(url).json()
    assert not settings["invalid_saved_values"]
    assert "loose_movie_weights" not in settings["schema"]["properties"]
    schedule_properties = settings["schema"]["$defs"]["ChannelScheduleConfig"]["properties"]
    assert set(schedule_properties) == {"default", "default_weights"}
    for values in (settings["values"], settings["factory"]):
        assert "loose_movie_weights" not in values
        assert "slots" not in values["schedule"]
    assert settings["values"]["sensitive_content"] is True
    assert settings["values"]["schedule"]["default_weights"] == {"series": 7, "movies": 1}

    for changes, field in (
        ({"schedule": {"slots": []}}, "schedule.slots"),
        ({"loose_movie_weights": {}}, "loose_movie_weights"),
    ):
        response = defaults_client.put(url, json=changes)
        assert response.status_code == 422
        assert field in response.json()["detail"]

    existing_channel = tmp_path / "Existing channel"
    existing_path = save_channel_config(existing_channel, ChannelConfig.model_validate({
        "name": existing_channel.name, "schedule": {"slots": slots}, "loose_movie_weights": weights,
    }))
    original = existing_path.read_bytes()
    new_channel = tmp_path / "New channel"
    new_channel.mkdir()
    await scan_library(test_db, tmp_path)

    assert existing_path.read_bytes() == original
    new_config = yaml.safe_load((new_channel / "channel.yaml").read_bytes())
    assert new_config["schedule"]["slots"] == []
    assert new_config["loose_movie_weights"] == {}
    assert new_config["sensitive_content"] is True
    assert new_config["schedule"]["default_weights"] == {"series": 7, "movies": 1}

    assert defaults_client.put(url, json=settings["values"]).status_code == 200
    with Session(test_db.get_bind()) as saved:
        assert saved.get(MediaConfigDefaults, "channel").overrides == {
            "sensitive_content": True, "schedule": {"default_weights": {"series": 7}},
        }


@pytest.mark.asyncio
async def test_scan_and_live_additions_use_defaults_and_preserve_existing_yaml(test_db, tmp_path):
    save_media_defaults(test_db, "channel", {
        "sensitive_content": True,
        "schedule": {"default_weights": {"series": 7}},
    })
    save_media_defaults(test_db, "series", {"playback": {"mode": "sequential"}})
    save_media_defaults(test_db, "franchise", {"selection_weight": 4})
    channel = tmp_path / "Canal"
    series = channel / "Series" / "Serie"
    imported = channel / "Series" / "Importada"
    franchise = channel / "Movies" / "Saga"
    for folder in (series, imported, franchise):
        folder.mkdir(parents=True)

    imported_yaml = imported / "series.yaml"
    original = (
        "# Configuración importada\nversion: 1\nname: Importada\n"
        "episodes_per_airing: 2\nstart_episode: {mode: odd}\n"
        "playback: {mode: random}\nselection_weight: 3\n"
    )
    imported_yaml.write_text(original, encoding="utf-8")
    await scan_library(test_db, tmp_path)

    channel_yaml = channel / "channel.yaml"
    series_yaml = series / "series.yaml"
    franchise_yaml = franchise / "franchise.yaml"
    first_channel = yaml.safe_load(channel_yaml.read_bytes())
    assert first_channel["sensitive_content"] is True
    assert first_channel["schedule"]["default_weights"] == {"series": 7, "movies": 1}
    assert yaml.safe_load(series_yaml.read_bytes())["playback"]["mode"] == "sequential"
    assert yaml.safe_load(franchise_yaml.read_bytes())["selection_weight"] == 4
    assert imported_yaml.read_text(encoding="utf-8") == original

    existing_files = (channel_yaml, series_yaml, franchise_yaml, imported_yaml)
    before = [path.read_bytes() for path in existing_files]
    save_media_defaults(test_db, "channel", {"schedule": {"default": ["movies"]}})
    save_media_defaults(test_db, "series", {"episodes_per_airing": 3})
    save_media_defaults(test_db, "franchise", {"playback": {"mode": "sequential"}})

    live_channel = tmp_path / "Canal en vivo"
    media = live_channel / "Series" / "Serie en vivo" / "E01.mp4"
    movie = live_channel / "Movies" / "Saga en vivo" / "01.mp4"
    for file in (media, movie):
        file.parent.mkdir(parents=True)
        file.write_bytes(b"video")
        assert await upsert_episode_file(test_db, file, tmp_path) is not None

    assert yaml.safe_load((live_channel / "channel.yaml").read_bytes())["schedule"]["default"] == ["movies"]
    live_series = yaml.safe_load((media.parent / "series.yaml").read_bytes())
    assert live_series["name"] == "Serie en vivo"
    assert live_series["episodes_per_airing"] == 3
    assert yaml.safe_load((movie.parent / "franchise.yaml").read_bytes())["playback"]["mode"] == "sequential"
    await scan_library(test_db, tmp_path)
    assert [path.read_bytes() for path in existing_files] == before


def test_new_model_fields_and_choices_are_inherited_automatically(test_db, monkeypatch):
    save_media_defaults(test_db, "series", {"playback": {"mode": "sequential"}})

    class UpdatedPlayback(PlaybackConfig):
        mode: Literal["random", "sequential", "rotate"] = "random"
        repeat: bool = True

    class UpdatedSeries(SeriesConfig):
        playback: UpdatedPlayback = Field(default_factory=UpdatedPlayback)
        intermission_seconds: int = 10

    monkeypatch.setitem(CONFIG_FACTORIES, "series", lambda name: UpdatedSeries(name=name))
    settings = media_defaults_for_admin(test_db, "series")
    assert settings["schema"]["$defs"]["UpdatedPlayback"]["properties"]["mode"]["enum"][-1] == "rotate"
    assert "intermission_seconds" in settings["schema"]["properties"]
    assert settings["values"]["intermission_seconds"] == 10
    assert read_media_defaults(test_db)["series"]["playback"] == {"mode": "sequential", "repeat": True}

    save_media_defaults(test_db, "series", {"playback": {"mode": "rotate"}})
    assert read_media_defaults(test_db)["series"]["playback"]["mode"] == "rotate"
