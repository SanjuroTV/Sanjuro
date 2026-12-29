"""Resume points: sets resume like series, and both read a stored pointer (docs/plans/2026-12-02-23-32-23-resume-points.md)."""


from sqlalchemy import select

from sanjuro.db import get_db, write_transaction
from sanjuro.library import resume, sets
from sanjuro.models import Collection, SeriesResumePoint, SetResumePoint, User

from .conftest import PASSWORD
from .library_helpers import add_video
from .test_library_data import plan
from .test_sets import make_set, ref, site  # noqa: F401  (the fixture)

FINISHED = "590"  # of 600 seconds: past COMPLETED_AT


def _set(site, *titles):
    with site.app_context(), write_transaction() as db:
        found = make_set(db, "Segments", *(site.clips[t] for t in titles))
        return found.id


def _page(site, collection_id, client=None):
    return (client or site.bob).get(f"/c/{ref(site, 'collection', collection_id)}").data.decode()


def _card(page):
    """The set page's picture when it resumes or plays next; None when it offers the start (not started, or
    finished)."""
    if 'class="series-hero"' not in page:
        return None
    start = page.index('class="series-hero"')
    hero = page[start:page.index("</a>", start)]
    kicker = hero.split('class="sh-kicker">', 1)[1].split("<", 1)[0]
    return hero if kicker in ("Resume", "Up next") else None


def _watch(site, title, position, client=None):
    (client or site.bob).post(f"/watch/{ref(site, 'video', site.clips[title])}/progress", data={"position": position})


def test_a_set_resumes_then_plays_next_then_ends(site):
    set_id = _set(site, "BB Segment 1", "BB Segment 2", "BB Segment 3")
    context = f"in=collection:{ref(site, 'collection', set_id)}"
    assert _card(_page(site, set_id)) is None

    _watch(site, "BB Segment 2", "120")
    page = _page(site, set_id)
    card = _card(page)
    assert "Play from the start" in page
    assert "BB Segment 2" in card and "Resume" in card and "2:00 of 10:00" in card
    assert f'href="/watch/{ref(site, "video", site.clips["BB Segment 2"])}?{context}"' in card
    assert _card(_page(site, set_id, site.alice)) is None  # someone else's place

    _watch(site, "BB Segment 2", FINISHED)
    card = _card(_page(site, set_id))
    assert "BB Segment 3" in card and "Up next" in card and "Resume" not in card

    # Watching an earlier one moves the place back: the one watched last wins.
    _watch(site, "BB Segment 1", "30")
    assert "BB Segment 1" in _card(_page(site, set_id))

    _watch(site, "BB Segment 3", FINISHED)
    assert _card(_page(site, set_id)) is None
    _watch(site, "BB Segment 1", FINISHED)
    _watch(site, "BB Segment 3", FINISHED)
    assert "Watch again" in _page(site, set_id)


def test_watched_from_anywhere_counts(site):
    """A set's video watched with no list, or from another list, still moves the set's place."""
    set_id = _set(site, "BB Segment 1", "BB Segment 2")
    site.bob.post(f"/watch/{ref(site, 'video', site.clips['BB Segment 1'])}/progress", data={"position": "60", "in": "nope"})
    assert "BB Segment 1" in _card(_page(site, set_id))


def test_the_api_returns_a_sets_resume(site):
    set_id = _set(site, "BB Segment 1", "BB Segment 2")
    public = ref(site, "collection", set_id)
    token = site.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]

    def get():
        response = site.test_client().get(f"/api/v1/collections/{public}", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200, response.data[:300]
        return response.json

    assert get()["resume"] is None
    _watch(site, "BB Segment 1", FINISHED)
    found = get()["resume"]
    assert found["play"] and found["position_s"] == 0 and found["card"]["title"] == "BB Segment 2"


def test_only_visible_sets_resume(site):
    set_id = _set(site, "BB Segment 1", "BB Segment 2")
    _watch(site, "BB Segment 1", "60")
    with site.app_context(), write_transaction() as db:
        collection = db.get(Collection, set_id)
        collection.is_set = False
        sets.settle(db, collection)
    assert _card(_page(site, set_id, site.alice)) is None
    # Made a set again, the pointer is still there and still valid.
    with site.app_context(), write_transaction() as db:
        collection = db.get(Collection, set_id)
        collection.is_set = True
        sets.settle(db, collection)
    assert "BB Segment 1" in _card(_page(site, set_id))


def test_a_video_moved_out_of_the_set_offers_nothing(site):
    set_id = _set(site, "BB Segment 1", "BB Segment 2")
    _watch(site, "BB Segment 2", "60")
    with site.app_context(), write_transaction() as db:
        make_set(db, "Other", site.clips["BB Segment 2"])  # a video is in one set at a time
    assert _card(_page(site, set_id)) is None


def test_forgetting_drops_the_place(site):
    set_id = _set(site, "BB Segment 1", "BB Segment 2")
    _watch(site, "BB Segment 1", "60")
    site.bob.post("/history/remove", data={"video_id": ref(site, "video", site.clips["BB Segment 1"])})
    assert _card(_page(site, set_id)) is None
    with site.app_context():
        assert get_db().scalar(select(SetResumePoint.video_id)) is None
    _watch(site, "BB Segment 2", "60")
    site.bob.post("/history/clear")
    assert _card(_page(site, set_id)) is None
    with site.app_context():
        assert get_db().scalar(select(SetResumePoint.video_id)) is None


def test_series_keep_a_pointer_too(site):
    with site.app_context(), write_transaction() as db:
        first = add_video(db, "s1e1.mp4", "Pilot", kind="episode", series="Show", season=1, episode=1)
        second = add_video(db, "s1e2.mp4", "Second", kind="episode", series="Show", season=1, episode=2)
        show, first, second = first.series_id, first.id, second.id
    site.bob.post(f"/watch/{ref(site, 'video', first)}/progress", data={"position": FINISHED})
    with site.app_context():
        db = get_db()
        bob = db.scalar(select(User.id).where(User.email == "bob@example.com"))
        assert db.get(SeriesResumePoint, (bob, show)).video_id == first
        assert resume.series_resume(db, bob, show) == resume.Resume(video_id=second, position_s=0, play=True)
    page = site.bob.get(f"/series/{ref(site, 'series', show)}").data.decode()
    hero = page[page.index('class="series-hero"'):]
    hero = hero[:hero.index("</a>")]
    assert "Up next · S01E02" in hero and "Second" in hero


def test_pointer_reads_are_seeks(site):
    with site.app_context():
        db = get_db()
        for sql in (
            "SELECT video_id FROM series_resume_points WHERE profile_id = :u AND series_id = :c",
            "SELECT video_id FROM set_resume_points WHERE profile_id = :u AND collection_id = :c",
            "DELETE FROM series_resume_points WHERE series_id = :c",
            "DELETE FROM set_resume_points WHERE collection_id = :c",
            "DELETE FROM set_resume_points WHERE profile_id = :u",
        ):
            steps = plan(db, sql, {"u": 1, "c": 1})
            assert not [s for s in steps if s.startswith("SCAN")], (sql, steps)
