"""What the core does with the parts of a video a plugin finds (`provides["segments"]`), with the tests' example plugin: the
player's Skip intro and its bar, a plugin's small frames for it (`provides["previews"]`), Skip intros in its menu, the API's `segments`, and an episode counting as watched from its
credits."""

from dataclasses import replace

import pytest
from sqlalchemy import select

from sanjuro.db import get_db, write_transaction
from sanjuro.models import MediaFile, Video, WatchProgress
from sanjuro.plugin_host import lifecycle, registry

from .conftest import PASSWORD, profile_id
from .test_library_web import library, ref  # noqa: F401  (the fixture)


@pytest.fixture
def parts(library, monkeypatch):  # noqa: F811
    """The library, with the example plugin on and saying `found` of every video."""
    library.found = []
    example = replace(
        registry.available()["example"],
        provides={"segments": lambda ctx, db, videos: {v.id: list(library.found) for v in videos}},
    )
    monkeypatch.setitem(registry.available(), "example", example)
    with library.app_context():
        lifecycle.install("example")
        file_id = select(MediaFile.id).where(MediaFile.path == "Wire/Season 1/S01E01.mp4").scalar_subquery()
        library.video_id = get_db().scalar(select(Video.id).where(Video.file_id == file_id))
    library.video = ref(library, "video", library.video_id)
    return library


def test_the_player_skips_an_intro(parts):
    page = lambda: parts.bob.get(f"/watch/{parts.video}").data.decode()  # noqa: E731
    token = parts.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    api = lambda: parts.test_client().get(f"/api/v1/videos/{parts.video}", headers={"Authorization": f"Bearer {token}"}).json  # noqa: E731
    assert "data-skips=" not in page() and 'data-vp="skip-intro"' not in page()
    credits, intro = {"kind": "credits", "start": 500.0, "end": 600.0}, {"kind": "intro", "start": 1.0, "end": 3.0}
    parts.found = [credits, intro]
    assert "data-skips=" in page() and 'data-vp="skip-intro"' in page() and "vp-stretch" in page()
    assert 'data-vp="skip-intros"' in page() and 'data-skip-intros="0"' in page()  # an episode: the switch in the menu
    assert api()["segments"] == [intro, credits] and api()["preferences"]["core.skip_intros"] is False
    saved = parts.bob.post("/preferences", data={"key": "core.skip_intros", "value": "1"}, headers={"X-Fragment": "1"})
    assert saved.json == {"values": {"core.skip_intros": True}, "errors": {}}
    assert 'data-skip-intros="1"' in page() and api()["preferences"]["core.skip_intros"] is True
    with parts.app_context():
        lifecycle.disable("example")
    assert "data-skips=" not in page() and 'data-vp="skip-intros"' not in page()
    assert api()["segments"] == []


def test_the_player_gets_a_plugins_small_frames(parts, monkeypatch):
    token = parts.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    api = lambda: parts.test_client().get(f"/api/v1/videos/{parts.video}", headers={"Authorization": f"Bearer {token}"}).json["previews"]  # noqa: E731
    page = lambda: parts.bob.get(f"/watch/{parts.video}").data.decode()  # noqa: E731
    assert api() is None and "data-previews=" not in page()
    said = {"width": 240, "height": 136, "every": 10, "columns": 10, "rows": 10, "count": 3, "sheets": ["/plugins/example/1.jpg"]}
    example = replace(registry.available()["example"], provides={"previews": lambda ctx, db, videos: {v.id: said for v in videos}})
    monkeypatch.setitem(registry.available(), "example", example)
    assert api() == said
    assert "data-previews=" in page() and "data-vp-frame" in page()
    with parts.app_context():
        lifecycle.disable("example")
    assert api() is None and "data-previews=" not in page()


def test_an_episode_counts_as_watched_from_its_credits(parts):
    with parts.app_context(), write_transaction() as w:
        w.get(Video, parts.video_id).duration_s = 1000.0
    parts.found = [{"kind": "credits", "start": 900.0, "end": 1000.0}]
    watched = lambda: get_db().get(WatchProgress, (profile_id(parts, "bob"), parts.video_id)).completed  # noqa: E731
    for position, done in ((850, False), (905, True)):
        parts.bob.post(f"/watch/{parts.video}/progress", data={"position": str(position)})
        with parts.app_context():
            assert bool(watched()) is done
