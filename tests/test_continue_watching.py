"""Continue watching: one card per series and set, offering the next episode once one is finished
(docs/plans/2026-12-20-12-01-50-continue-next-episode.md)."""

import re
from datetime import timedelta

import pytest
from sqlalchemy import text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import continuing, lists, resume
from sanjuro.models import SeriesResumePoint, Video, WatchProgress, utcnow
from sanjuro.web.pages import home, writes

from .library_helpers import add_video
from .test_library_data import assert_indexed, plan
from .test_sets import make_set, ref, site  # noqa: F401  (the fixture)
from .test_skips import profile_id

END = "590"  # of 600 seconds: past COMPLETED_AT


@pytest.fixture()
def show(site, monkeypatch):  # noqa: F811
    """A series of three episodes, and a clock each save moves on a minute."""
    with site.app_context(), write_transaction() as db:
        made = [add_video(db, f"show{n}.mp4", f"Part {n}", kind="episode", series="Show", season=1, episode=n) for n in (1, 2, 3)]
        site.show, site.parts = made[0].series_id, [v.id for v in made]
    site.now = utcnow()
    monkeypatch.setattr(writes, "utcnow", lambda: site.now)
    return site


def watch(site, video_id, position, client=None, context=None):  # noqa: F811
    site.now += timedelta(minutes=1)
    data = {"position": position, **({"in": context} if context else {})}
    sent = (client or site.bob).post(f"/watch/{ref(site, 'video', video_id)}/progress", data=data)
    assert sent.status_code == 204


def row(site, client=None):  # noqa: F811
    """Continue watching's cards on Home: `[(title, note or None)]`, and the row's HTML. Empty when it's not there."""
    page = (client or site.bob).get("/").data.decode()
    if 'id="continue-title"' not in page:
        return [], ""
    block = page.split('id="continue-title"', 1)[1].split("</section>", 1)[0]
    cards = []
    for card in block.split('<li class="card')[1:]:
        if "hist-tile" in card.split(">", 1)[0]:
            continue  # See all in Watch history
        title = re.search(r'class="card-title"[^>]*>([^<]+)<', card).group(1)
        note = re.search(r'class="card-note">([^<]+)<', card)
        cards.append((title, note.group(1) if note else None))
    return cards, block


def test_finishing_an_episode_offers_the_next_until_the_series_ends(show):
    watch(show, show.parts[0], "60")
    assert row(show)[0] == [("Part 1", None)]
    watch(show, show.parts[0], END)
    cards, block = row(show)
    assert cards == [("Part 2", "Next episode")]
    part2 = ref(show, "video", show.parts[1])
    assert f'href="/watch/{part2}?in=series:{ref(show, "series", show.show)}"' in block  # Up next follows the series
    assert "--watched" not in block  # from the start: no bar
    assert row(show, show.alice)[0] == []  # someone else's

    watch(show, show.parts[1], "100")  # left partway, then the last one watched to the end
    watch(show, show.parts[2], END)
    assert row(show)[0] == []  # the series is over: nothing after its last episode, and no older one in its place
    watch(show, show.parts[1], END)
    assert row(show)[0] == []
    with show.app_context(), write_transaction() as db:
        add_video(db, "show4.mp4", "Part 4", kind="episode", series="Show", season=2, episode=1)
    assert row(show)[0] == [("Part 4", "Next episode")]  # a new episode brings it back
    with show.app_context(), write_transaction() as db:
        db.get(Video, show.parts[2] + 1).visible = False
    assert row(show)[0] == []


def test_one_card_per_series_the_episode_watched_last(show):
    watch(show, show.parts[0], "60")
    watch(show, show.parts[2], "120")
    assert row(show)[0] == [("Part 3", None)]
    watch(show, show.parts[0], "90")
    assert row(show)[0] == [("Part 1", None)]
    # Finished, then the one after it is offered even though it was started earlier: with its bar, where it stopped.
    watch(show, show.parts[1], "200")
    watch(show, show.parts[0], END)
    cards, block = row(show)
    assert cards == [("Part 2", "Next episode")] and "--watched: 33.3%" in block


def test_series_and_movies_are_in_the_order_they_were_watched(show):
    watch(show, show.film, "60")
    watch(show, show.parts[0], END)
    assert [t for t, _ in row(show)[0]] == ["Part 2", "Ikiru"]
    watch(show, show.film, "90")
    assert [t for t, _ in row(show)[0]] == ["Ikiru", "Part 2"]
    watch(show, show.film, END)
    assert [t for t, _ in row(show)[0]] == ["Part 2"]  # a finished movie still leaves


def test_remove_hides_a_next_episode_until_the_series_is_watched_again(show):
    watch(show, show.parts[0], END)
    part2 = ref(show, "video", show.parts[1])
    menu = show.bob.get(f"/collections/actions?video={part2}&history=next").data.decode()
    assert ">Remove from Continue watching<" in menu and 'action="/continue/dismiss"' in menu
    assert show.bob.post("/continue/dismiss", data={"video_id": part2}).status_code == 302
    assert row(show)[0] == []
    # A video that isn't there hides nothing, and says so.
    with show.app_context(), write_transaction() as db:
        db.get(Video, show.parts[2]).visible = False
    assert show.bob.post("/continue/dismiss", data={"video_id": ref(show, "video", show.parts[2])}).status_code == 404
    with show.app_context():
        point = get_db().get(SeriesResumePoint, (profile_id(show, "bob"), show.show))
        assert point.dismissed and point.video_id == show.parts[0]  # where they are is kept
        assert get_db().get(WatchProgress, (profile_id(show, "bob"), show.parts[0])).completed
    watch(show, show.parts[1], "60")
    assert row(show)[0] == [("Part 2", None)]


def test_remove_on_an_episode_in_progress_forgets_it_as_before(show):
    watch(show, show.parts[1], "60")
    part2 = ref(show, "video", show.parts[1])
    menu = show.bob.get(f"/collections/actions?video={part2}&history=1").data.decode()
    assert 'action="/history/remove"' in menu
    show.bob.post("/history/remove", data={"video_id": part2})
    assert row(show)[0] == []
    with show.app_context():
        assert get_db().get(WatchProgress, (profile_id(show, "bob"), show.parts[1])) is None


def test_a_set_offers_its_next_video(show):
    clips = show.clips
    with show.app_context(), write_transaction() as db:
        found = make_set(db, "Segments", clips["BB Segment 1"], clips["BB Segment 2"], clips["BB Segment 3"])
        set_ref = ref(show, "collection", found.id)
    watch(show, clips["BB Segment 1"], "60")
    watch(show, clips["BB Segment 2"], "60")
    assert row(show)[0] == [("BB Segment 2", None)]
    watch(show, clips["BB Segment 2"], END)
    cards, block = row(show)
    assert cards == [("BB Segment 3", "Next in set")] and f"?in=collection:{set_ref}" in block
    show.bob.post("/continue/dismiss", data={"video_id": ref(show, "video", clips["BB Segment 3"])})
    assert row(show)[0] == []
    watch(show, clips["BB Segment 1"], "90")
    assert row(show)[0] == [("BB Segment 1", None)]


def test_the_cap_and_the_tile_count_series_too(show, monkeypatch):
    monkeypatch.setattr(home, "CONTINUE_CAP", 2)
    watch(show, show.film, "60")
    watch(show, show.parts[0], END)
    cards, block = row(show)
    assert len(cards) == 2 and "See all in Watch history" not in block
    watch(show, show.clips["MST Short"], "60")
    cards, block = row(show)
    assert [t for t, _ in cards] == ["MST Short", "Part 2"] and "See all in Watch history" in block


def test_the_api_says_next_and_dismisses(show):
    from .test_api import _token

    watch(show, show.parts[0], END)
    token = _token(show, "bob")
    headers = {"Authorization": f"Bearer {token}"}
    sections = show.test_client().get("/api/v1/home", headers=headers).json["sections"]
    cards = next(s for s in sections if s["kind"] == "continue")["cards"]
    assert [(c["title"], c["next"], c["progress"]) for c in cards] == [("Part 2", "episode", None)]
    part2 = ref(show, "video", show.parts[1])
    sent = show.test_client().post("/api/v1/continue/dismiss", json={"video": part2}, headers=headers)
    assert sent.status_code == 204
    assert show.test_client().post("/api/v1/continue/dismiss", json={"video": "nope"}, headers=headers).status_code == 404
    sections = show.test_client().get("/api/v1/home", headers=headers).json["sections"]
    assert not any(s["kind"] == "continue" for s in sections)


def test_the_reads_use_their_indexes(show):
    watch(show, show.parts[0], END)
    with show.app_context(), write_transaction() as db:
        make_set(db, "Segments", show.clips["BB Segment 1"], show.clips["BB Segment 2"])
    watch(show, show.clips["BB Segment 1"], END)
    with show.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        for label, listing in {
            "videos in progress": lists.continue_watching(1),
            "series partway": lists.continued_series(1, False),
            "series finished": lists.continued_series(1, True),
            "sets partway": lists.continued_sets(1, False),
            "sets finished": lists.continued_sets(1, True),
        }.items():
            assert_indexed(db, listing, label)
        steps = []
        real = db.execute

        def spy(statement, params=None, *args, **kwargs):
            if str(statement).startswith("SELECT * FROM (SELECT 0 AS i"):
                steps.extend(plan(db, str(statement), params))
            return real(statement, params, *args, **kwargs)

        db.execute = spy
        items, _more = continuing.continuing(db, profile_id(show, "bob"), 20)
        del db.execute
        assert [i.next for i in items] == ["set", "episode"]
        # A `SCAN` of a subquery reads the at most `AHEAD` rows its range found, not a table.
        bad = [s for s in steps if (s.startswith("SCAN") and not s.startswith("SCAN (subquery")) or "TEMP B-TREE" in s]
        assert steps and not bad, steps
        assert any("ix_videos_series" in s for s in steps) and any("ix_collection_items_video" in s for s in steps)
        assert any("ix_collection_items_position" in s for s in steps)


def test_watching_a_series_again_offers_each_next_episode(show):
    for part in show.parts:
        watch(show, part, END)
    assert row(show)[0] == []
    show.now += timedelta(hours=2)  # long enough that finishing again counts again
    watch(show, show.parts[0], "60")
    watch(show, show.parts[0], END)
    assert row(show)[0] == [("Part 2", "Next episode")]
    show.now += timedelta(hours=2)  # long enough that finishing again counts again
    watch(show, show.parts[1], "60")
    watch(show, show.parts[1], END)
    assert row(show)[0] == [("Part 3", "Next episode")]
    show.now += timedelta(hours=2)  # long enough that finishing again counts again
    watch(show, show.parts[2], "60")
    watch(show, show.parts[2], END)
    assert row(show)[0] == []


def singles(site, count):  # noqa: F811
    """`count` one-episode series, each finished: a resume point that gives no card."""
    first = getattr(site, "singles", 0)
    site.singles = first + count
    with site.app_context(), write_transaction() as db:
        made = [
            add_video(db, f"one{n}.mp4", f"One {n}", kind="episode", series=f"Single {n}", season=1, episode=1).id
            for n in range(first, first + count)
        ]
    for video_id in made:
        watch(site, video_id, END)


def test_an_unfinished_series_isnt_lost_behind_finished_ones(show, monkeypatch):
    """Series partway are read apart from finished ones, so any number finished since leaves its card."""
    monkeypatch.setattr(continuing, "FINISHED", 2)
    watch(show, show.parts[0], "60")
    singles(show, 5)
    assert row(show)[0] == [("Part 1", None)]


def test_a_next_episode_drops_off_behind_more_finished_series_than_are_looked_at(show, monkeypatch):
    """Only the newest `FINISHED` finished series are looked at for a next episode; the series page still offers it."""
    monkeypatch.setattr(continuing, "FINISHED", 2)
    watch(show, show.parts[0], END)
    singles(show, 1)
    assert row(show)[0] == [("Part 2", "Next episode")]
    singles(show, 1)
    assert row(show)[0] == []
    with show.app_context():
        offered = resume.series_resume(get_db(), profile_id(show, "bob"), show.show)
    assert offered.video_id == show.parts[1] and offered.play


def test_the_row_reads_as_much_however_many_series_are_finished(show):
    """Bounded reads: as many statements for one finished series as for many."""
    from sqlalchemy import event

    from sanjuro.db import engine

    def count():
        seen = []
        with show.app_context():
            target = engine()
            db = get_db()

            def note(conn, cursor, statement, params, context, executemany):
                seen.append(statement)

            event.listen(target, "before_cursor_execute", note)
            try:
                continuing.continuing(db, profile_id(show, "bob"), 20)
            finally:
                event.remove(target, "before_cursor_execute", note)
        return len(seen)

    watch(show, show.parts[0], "60")
    singles(show, 1)
    few = count()
    singles(show, continuing.FINISHED + 5)
    assert count() == few


def offered(site):  # noqa: F811
    """What the series page's Play offers: `(video_id, play)`, or None."""
    with site.app_context():
        found = resume.series_resume(get_db(), profile_id(site, "bob"), site.show)
    return (found.video_id, found.play) if found is not None else None


def test_the_series_page_offers_what_continue_watching_does(show):
    """Its Play passes over an episode already seen, as the row does."""
    watch(show, show.parts[2], END)  # the finale first
    assert row(show)[0] == [] and offered(show) is None  # nothing after it: the page offers starting again
    watch(show, show.parts[0], END)
    assert row(show)[0] == [("Part 2", "Next episode")] and offered(show) == (show.parts[1], True)
    watch(show, show.parts[1], END)  # the next one is the finale, seen
    assert row(show)[0] == [] and offered(show) is None
    page = show.bob.get(f"/series/{ref(show, 'series', show.show)}/play")
    assert page.status_code == 302 and "/watch/" not in page.headers["Location"]  # the series page, not the finale


def test_after_the_finale_and_a_skipped_episode_the_next_is_offered(show):
    """Four episodes: the finale, then the second; the third comes next on both."""
    with show.app_context(), write_transaction() as db:
        finale = add_video(db, "show4.mp4", "Part 4", kind="episode", series="Show", season=1, episode=4).id
    watch(show, finale, END)
    watch(show, show.parts[1], END)
    assert row(show)[0] == [("Part 3", "Next episode")] and offered(show) == (show.parts[2], True)
    watch(show, show.parts[2], END)
    assert row(show)[0] == [] and offered(show) is None  # the first was never watched, and isn't offered


def test_the_set_page_offers_what_continue_watching_does(show):
    """Its Play passes over a video already seen, as the row does."""
    clips = show.clips
    one, two, three = (clips[f"BB Segment {n}"] for n in (1, 2, 3))
    with show.app_context(), write_transaction() as db:
        found = make_set(db, "Segments", one, two, three)
    collection_id = found.id

    def set_offered():
        with show.app_context():
            got = resume.set_resume(get_db(), profile_id(show, "bob"), collection_id)
        return (got.video_id, got.play) if got is not None else None

    watch(show, three, END)  # the last first
    watch(show, one, END)
    assert row(show)[0] == [("BB Segment 2", "Next in set")] and set_offered() == (two, True)
    watch(show, two, END)  # the next one is the last, seen
    assert row(show)[0] == [] and set_offered() is None


def test_the_pages_read_on_past_ahead_where_the_row_stops(show, monkeypatch):
    """A series' or set's page reads on, `AHEAD` at a time, to the next one not seen; the row looks at `AHEAD`."""
    monkeypatch.setattr(continuing, "AHEAD", 2)
    with show.app_context(), write_transaction() as db:
        more = [
            add_video(db, f"show{n}.mp4", f"Part {n}", kind="episode", series="Show", season=1, episode=n).id
            for n in (4, 5)
        ]
    for part in (show.parts[1], show.parts[2], more[0], show.parts[0]):  # the second to the fourth, then the first
        watch(show, part, END)
    assert row(show)[0] == [] and offered(show) == (more[1], True)

    clips = show.clips
    entries = [clips["BB Segment 1"], clips["BB Segment 2"], clips["BB Segment 3"], clips["MST Short"]]
    with show.app_context(), write_transaction() as db:
        collection_id = make_set(db, "Segments", *entries).id
    for clip in (entries[1], entries[2], entries[0]):
        watch(show, clip, END)
    with show.app_context():
        got = resume.set_resume(get_db(), profile_id(show, "bob"), collection_id)
    assert (got.video_id, got.play) == (entries[3], True)
    assert ("MST Short", "Next in set") not in row(show)[0]


def test_a_sets_next_entry_may_be_a_series(show):
    """As the set's page plays on: after a video, a series entry's first episode."""
    from sanjuro.library import collection_store, sets as set_store
    from sanjuro.models import Collection

    clips = show.clips
    with show.app_context(), write_transaction() as db:
        found = make_set(db, "Mixed", clips["BB Segment 1"])
        collection_store.append_entry(db, found.id, series_id=show.show, added_by=None)
        collection_store.append_entry(db, found.id, video_id=clips["BB Segment 2"], added_by=None)
        set_store.settle(db, db.get(Collection, found.id))
        set_ref = ref(show, "collection", found.id)
    watch(show, clips["BB Segment 1"], END)
    cards, block = row(show)
    assert cards == [("Part 1", "Next in set")] and f"?in=collection:{set_ref}" in block
    page = show.bob.get(f"/c/{set_ref}").data.decode()
    assert "Part 1" in page.split('class="series-hero"', 1)[1].split("</a>", 1)[0]  # the set page offers the same

    # Remove: the card is the set's, though the episode isn't in the set itself. The menu sends its `in`.
    part1 = ref(show, "video", show.parts[0])
    menu = show.bob.get(f"/collections/actions?video={part1}&history=next&in=collection:{set_ref}").data.decode()
    assert f'name="in" value="collection:{set_ref}"' in menu
    sent = show.bob.post("/continue/dismiss", data={"video_id": part1, "in": f"collection:{set_ref}"})
    assert sent.status_code == 302
    assert row(show)[0] == []
