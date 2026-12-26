"""Only episodes are in a series: kind changes, edits from anywhere, and new records."""


from sqlalchemy import select, text

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import contexts, lists, meta
from sanjuro.models import Series, Video

from .library_helpers import add_video, assert_counters_match_recount
from .test_library_web import library, wire  # noqa: F401  (the fixture)


def test_another_kind_leaves_the_series(library):
    with library.app_context(), write_transaction() as db:
        shown = add_video(db, "a.mp4", "Short", kind="episode", series="Shorts", season=2, episode=5)
        add_video(db, "b.mp4", "Other short", kind="episode", series="Shorts", season=2, episode=6)
        shorts = shown.series_id
        meta.apply_changes(db, shown, {"kind": "video"})
        assert (shown.series_id, shown.season_no, shown.episode_no) == (None, 0, 0)
        assert (shown.series_id, shown.season_no, shown.episode_no) == (None, 0, 0)
        assert db.get(Series, shorts).visible_episodes == 1
        assert_counters_match_recount(db)


def test_the_last_one_out_deletes_the_series(library):
    with library.app_context(), write_transaction() as db:
        video = add_video(db, "a.mp4", "Short", kind="episode", series="Lonely", season=1, episode=1)
        lonely = video.series_id
        meta.apply_changes(db, video, {"kind": "movie"})
        assert db.get(Series, lonely) is None


def test_a_series_for_another_kind_is_ignored_whoever_sends_it(library):
    """A person's form, a lookup or a restore: a movie or video never gets a series, and none is made for it."""
    with library.app_context(), write_transaction() as db:
        movie = add_video(db, "m.mp4", "Film", kind="movie")
        meta.apply_changes(db, movie, {"series": "Made Up", "season_no": 3, "episode_no": 4})
        meta.apply_changes(db, movie, {"series": "From A Lookup", "season_no": 1}, source="lookup:omdb")
        meta.set_series(db, movie, meta.series_by_title(db, "Directly"))
        assert (movie.series_id, movie.season_no, movie.episode_no) == (None, 0, 0)
        titles = set(db.scalars(select(Series.title)))
        assert not titles & {"Made Up", "From A Lookup"}
        # Kind and series together make an episode.
        meta.apply_changes(db, movie, {"kind": "episode", "series": "Now A Show", "season_no": 1, "episode_no": 2})
        assert movie.series.title == "Now A Show" and (movie.season_no, movie.episode_no) == (1, 2)


def test_a_new_record_of_another_kind_has_no_series(library):
    with library.app_context(), write_transaction() as db:
        video = add_video(db, "v.mp4", "Clip", kind="video", series="Nobody's", season=1, episode=1)
        assert (video.series_id, video.season_no, video.episode_no) == (None, 0, 0)
        assert db.scalar(select(Series.id).where(Series.title == "Nobody's")) is None


def test_a_plain_video_opens_in_its_set_before_a_series(library, monkeypatch):
    asked = []
    monkeypatch.setattr(contexts, "parse_context", lambda db, param, url_for: asked.append(param))
    stray = Video(kind="video", series_id=1, set_id=2)  # not saved: only which context it asks for
    with library.app_context():
        contexts.default_context(get_db(), stray, url_for=None)
        assert asked == [contexts.context_param("collection", 2)]


def test_the_editor_shows_series_only_for_episodes(library):
    with library.app_context():
        ikiru = get_db().scalar(select(Video.id).where(Video.title == "Ikiru"))
        url = f"/library/videos/{public_ids.encode('video', ikiru)}"
    page = library.alice.get(url).data.decode()
    assert "data-episode-only" in page and "data-leaves-series" not in page  # a movie in no series: nothing to leave


def test_series_cards_count_their_seasons(library):
    """Wire has seasons 1 and 2; a special (season 0, still an episode) and a hidden season don't count as seasons."""
    with library.app_context(), write_transaction() as db:
        wire_id = db.scalar(select(Series.id).where(Series.title == "Wire"))
        add_video(db, "special.mp4", "Special", kind="episode", series="Wire", season=0, episode=1)
        hidden = add_video(db, "s3.mp4", "Later", kind="episode", series="Wire", season=3, episode=1)
        meta.set_visible(db, hidden, False)
        lonely = add_video(db, "solo.mp4", "Solo", kind="episode", series="Solo", season=1, episode=1).series_id
        assert lists.season_counts(db, [wire_id, lonely]) == {wire_id: 2, lonely: 1}
        sql = "EXPLAIN QUERY PLAN SELECT (WITH RECURSIVE q(n) AS (SELECT (SELECT min(season_no) FROM videos WHERE series_id = 1 AND visible = 1 AND season_no > 0) UNION ALL SELECT (SELECT min(season_no) FROM videos WHERE series_id = 1 AND visible = 1 AND season_no > q.n) FROM q WHERE q.n IS NOT NULL) SELECT count(n) FROM q)"
        steps = [row[3] for row in db.execute(text(sql))]
        # Seeks on `ix_videos_series`; the only scans are the walk's own queue (`q`) and the constant row.
        assert [s for s in steps if s.startswith("SEARCH")] and all("ix_videos_series" in s for s in steps if s.startswith("SEARCH"))
        assert not [s for s in steps if s.startswith("SCAN") and s not in ("SCAN q", "SCAN CONSTANT ROW")]
    page = library.bob.get("/series/all").data.decode()
    assert "<span>2 seasons</span><span>&nbsp;· 4 episodes</span>" in page and "<span>1 episode</span>" in page
