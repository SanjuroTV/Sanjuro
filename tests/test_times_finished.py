"""Counting finished watches, and the Watched mark on cards: a video's, and a series' once all of it has been seen
(docs/plans/2026-12-20-09-42-10-series-watched-badge.md)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from sanjuro.backup.restore import _times_finished
from sanjuro.db import get_db, write_transaction
from sanjuro.library import finished, meta
from sanjuro.models import SeriesResumePoint, Video, WatchProgress, utcnow
from sanjuro.web.pages import writes

from .conftest import PASSWORD
from .library_helpers import add_video
from .test_library_data import plan
from .test_sets import ref, site  # noqa: F401  (the fixture)
from .test_skips import profile_id

END = "590"  # of 600 seconds: past COMPLETED_AT
MARK = 'class="seen-mark"'


@pytest.fixture()
def show(site, monkeypatch):  # noqa: F811
    """A series of three episodes, one of them without a season (Other), and a clock tests move."""
    with site.app_context(), write_transaction() as db:
        made = [
            add_video(db, f"show{n}.mp4", f"Part {n}", kind="episode", series="Show", season=season, episode=n)
            for n, season in ((1, 0), (2, 1), (3, 1))
        ]
        site.show, site.parts = made[0].series_id, [v.id for v in made]
    site.now = utcnow()
    monkeypatch.setattr(writes, "utcnow", lambda: site.now)
    return site


def watch(site, video_id, *positions, client=None, wait=3600):  # noqa: F811
    """Play to each position. An hour passes first, so a finish is a new watch."""
    site.now += timedelta(seconds=wait)
    for position in positions:
        sent = (client or site.bob).post(f"/watch/{ref(site, 'video', video_id)}/progress", data={"position": position})
        assert sent.status_code == 204


def times(site, video_id, name="bob"):  # noqa: F811
    with site.app_context():
        row = get_db().get(WatchProgress, (profile_id(site, name), video_id))
        return row and row.times_finished


def seen(site, name="bob", series_id=None):  # noqa: F811
    with site.app_context():
        row = get_db().get(SeriesResumePoint, (profile_id(site, name), series_id or site.show))
        return row and row.times_finished


def change(site, fn):  # noqa: F811
    with site.app_context(), write_transaction() as db:
        fn(db)


def all_series(site, client=None):  # noqa: F811
    return (client or site.bob).get("/series/all").data.decode()


def test_a_series_is_marked_once_every_episode_is_finished(show):
    watch(show, show.parts[1], END)
    watch(show, show.parts[2], END)
    assert seen(show) == 0 and MARK not in all_series(show)  # the one in Other isn't
    watch(show, show.parts[0], "60")
    assert seen(show) == 0
    watch(show, show.parts[0], END)
    assert seen(show) == 1 and all_series(show).count(MARK) == 1
    assert seen(show, "alice") is None and MARK not in all_series(show, show.alice)


def test_stills_and_posters_are_both_marked(show):
    for part in show.parts:
        watch(show, part, END)
    for on in ("1", "0"):
        assert show.bob.post("/preferences", data={"key": "core.posters", "value": on}, headers={"X-Fragment": "1"}).status_code == 200
        page = all_series(show)
        assert ("is-poster" in page) == (on == "1") and page.count(MARK) == 1


def test_a_series_has_been_seen_as_often_as_its_least_seen_episode(show):
    first, second, third = show.parts
    for part, count in ((first, 3), (second, 1), (third, 2)):
        for _ in range(count):
            watch(show, part, "30", END)
    assert [times(show, p) for p in show.parts] == [3, 1, 2] and seen(show) == 1
    watch(show, first, "30", END)
    assert seen(show) == 1
    watch(show, second, "30", END)
    assert seen(show) == 2


def test_the_marks_stay_while_its_watched_again(show):
    for part in show.parts:
        watch(show, part, END)
    watch(show, show.parts[1], "120")
    with show.app_context():
        row = get_db().get(WatchProgress, (profile_id(show, "bob"), show.parts[1]))
        assert not row.completed and row.times_finished == 1
    assert seen(show) == 1 and MARK in all_series(show)
    page = show.bob.get(f"/series/{ref(show, 'series', show.show)}", query_string={"season": 1}).data.decode()
    assert page.count(MARK) == 2 and "--watched: 20.0%" in page  # both finished ones, and how far into this one
    assert "Part 2" in show.bob.get("/history?show=progress").data.decode()


def test_skipping_back_from_the_credits_is_the_same_watch(show):
    part = show.parts[0]
    watch(show, part, END)
    watch(show, part, "500", END, wait=60)
    assert times(show, part) == 1
    watch(show, part, "580", END, wait=200)  # under half of the 600 s since it counted
    assert times(show, part) == 1
    watch(show, part, "30", END, wait=600)
    assert times(show, part) == 2
    watch(show, part, "595", "600")  # still at the end: nothing new
    assert times(show, part) == 2


def test_nothing_counts_while_history_is_paused(show):
    paused = show.bob.post("/preferences", data={"key": "core.history_paused", "value": "1"}, headers={"X-Fragment": "1"})
    assert paused.status_code == 200
    watch(show, show.parts[0], END)
    assert times(show, show.parts[0]) is None


def test_removing_from_history_takes_the_marks_away(show):
    for part in show.parts:
        watch(show, part, END)
    show.bob.post("/history/remove", data={"video_id": ref(show, "video", show.parts[0])})
    assert times(show, show.parts[0]) is None and seen(show) == 0 and MARK not in all_series(show)
    watch(show, show.parts[0], END)
    assert seen(show) == 1
    show.bob.post("/history/clear")
    assert seen(show) is None


def test_the_count_follows_the_visible_episodes(show):
    for client in (show.bob, show.alice):
        watch(show, show.parts[1], END, client=client)
    watch(show, show.parts[2], END)
    assert seen(show) == 0
    # Hiding the one Bob hasn't seen leaves him with all of it, and Alice without.
    change(show, lambda db: meta.set_visible(db, db.get(Video, show.parts[0]), False))
    assert (seen(show), seen(show, "alice")) == (1, 0)
    change(show, lambda db: meta.set_visible(db, db.get(Video, show.parts[0]), True))
    assert seen(show) == 0
    change(show, lambda db: meta.delete_video(db, db.get(Video, show.parts[0])))
    assert (seen(show), seen(show, "alice")) == (1, 0)
    change(show, lambda db: add_video(db, "new.mp4", "New", kind="episode", series="Show", season=2, episode=1))
    assert seen(show) == 0
    # Out to another series, and everything hidden: nothing to have seen.
    with show.app_context():
        new = get_db().scalar(select(Video.id).where(Video.title == "New"))
    change(show, lambda db: meta.set_series(db, db.get(Video, new), meta.series_by_title(db, "Elsewhere")))
    assert seen(show) == 1
    change(show, lambda db: [meta.set_visible(db, db.get(Video, p), False) for p in show.parts[1:]])
    assert seen(show) == 0
    result = show.test_cli_runner().invoke(args=["library", "check"])
    assert result.exit_code == 0, result.output


def test_an_episode_moved_in_counts_for_those_who_started_the_series(show):
    watch(show, show.parts[1], END)
    change(show, lambda db: meta.set_series(db, db.get(Video, show.parts[1]), meta.series_by_title(db, "Other show")))
    with show.app_context():
        other = get_db().get(Video, show.parts[1]).series_id
    watch(show, show.parts[1], "30")  # it's theirs once they watch something in it
    assert seen(show, series_id=other) == 1
    change(show, lambda db: meta.set_series(db, db.get(Video, show.parts[0]), meta.series_by_title(db, "Other show")))
    assert seen(show, series_id=other) == 0


def test_the_api_carries_both_counts(show):
    for part in show.parts:
        watch(show, part, END)
    token = show.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    headers = {"Authorization": f"Bearer {token}"}
    cards = show.test_client().get("/api/v1/series/all", headers=headers).json["cards"]
    assert [c["times_finished"] for c in cards if c["title"] == "Show"] == [1]
    video = show.test_client().get(f"/api/v1/videos/{ref(show, 'video', show.parts[0])}", headers=headers).json["video"]
    assert video["progress"]["times_finished"] == 1


def test_refreshing_seeks(show):
    with show.app_context():
        for sql in (finished.ONE_PROFILE, finished.EVERYONE):
            steps = plan(get_db(), sql, {"profile_id": 1, "series_id": 1})
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], steps


def test_a_backups_counts():
    when = utcnow()
    assert _times_finished({"completed": True}, when) == (1, when)  # from before they were counted
    assert _times_finished({"completed": False}, when) == (0, None)
    assert _times_finished({"completed": False, "times_finished": 3, "last_finished_at": None}, when) == (3, when)
    assert _times_finished({"completed": True, "times_finished": "x"}, when) == (1, when)
