"""Needs review: groups kept as scans flag videos and people decide them (docs/plans/2026-12-12-23-13-55-needs-review-page.md)."""

import re

from sqlalchemy import select

from sanjuro.db import get_db, write_transaction
from sanjuro.library import meta, review
from sanjuro.library.scan import purge
from sanjuro.models import ImportRule, Series, Video

from .library_helpers import add_video, assert_counters_match_recount, flag_for_review, review_kinds
from .test_library_web import ids, library, statements  # noqa: F401  (the fixture)
from .test_scan import Probe, put, run_scan


def group_ids(page, section_id):
    """The editor links of a section's rows: `[(group id, name)]`."""
    section = page.split(f'id="{section_id}"', 1)[1].split("</section>", 1)[0]
    return [(int(i), name) for i, name in re.findall(r'href="/library/metadata\?review=(\d+)"><b>([^<]+)</b>', section)]


# Scans fill the groups


def test_a_scan_puts_what_it_cant_decide_in_groups(app, tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    put(content, "Noir Pack/Gun Crazy (1950).mp4", b"gun crazy")
    put(content, "Noir Pack/Detour (1945).mp4", b"detour")
    put(content, "Garden Diaries/01.mp4", b"one")
    put(content, "Garden Diaries/02.mp4", b"two")
    put(content, "Plain (1999).mp4", b"plain")
    with app.app_context():
        run_scan(content, probe=Probe())
        db = get_db()
        by_title = {v.title: v for v in db.scalars(select(Video))}
        noir = review.find(db, "folder", name="Noir Pack", folder="Noir Pack/")
        assert noir.videos == 2
        episodes = [v for v in by_title.values() if v.series_id is not None]
        assert len(episodes) == 2 and {review_kinds(db, v.id)[0] for v in episodes} == {"series"}
        garden = review.find(db, "series", series_id=episodes[0].series_id)
        assert garden.videos == 2 and garden.name == str(episodes[0].series_id)
        assert review_kinds(db, by_title["Plain"].id) == []
        assert review.total(db) == 4
        with write_transaction() as db:
            assert_counters_match_recount(db)
            db.rollback()


def test_counts_follow_videos_hidden_shown_and_deleted(app, tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    gone = put(content, "Noir Pack/Gun Crazy (1950).mp4", b"gun crazy")
    put(content, "Noir Pack/Detour (1945).mp4", b"detour")
    with app.app_context():
        run_scan(content, probe=Probe())
        gone.unlink()
        run_scan(content, probe=Probe())  # missing: hidden, still in its group
        db = get_db()
        noir = review.find(db, "folder", name="Noir Pack", folder="Noir Pack/")
        assert (noir.videos, review.total(db)) == (1, 1)
        db.rollback()
        assert purge() == 1
        db = get_db()
        noir = review.find(db, "folder", name="Noir Pack", folder="Noir Pack/")
        assert (noir.videos, review.total(db)) == (1, 1)
        detour_id = db.scalar(select(Video.id))
        db.rollback()
        with write_transaction() as db:
            meta.delete_video(db, db.get(Video, detour_id))
        db = get_db()
        assert review.find(db, "folder", name="Noir Pack", folder="Noir Pack/") is None and review.total(db) == 0


def test_a_released_series_takes_its_group(app):
    with app.app_context(), write_transaction() as db:
        first = add_video(db, "Show/01.mp4", "One", kind="episode", series="Show", season=1, episode=1)
        flag_for_review(db, first, "series", series_id=first.series_id)
        series_id = first.series_id
        meta.apply_changes(db, first, {"series": "Another Show"})  # nothing uses Show now: it goes
        assert db.get(Series, series_id) is None
        assert review.find(db, "series", series_id=series_id) is None and review.total(db) == 0
        assert_counters_match_recount(db)


# The page


def test_needs_review_page_lists_groups_and_decides_folder_names(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        ikiru = db.get(Video, v["Ikiru"])
        flag_for_review(db, ikiru, "changed")
        flag_for_review(db, ikiru, "folder", name="Japan", folder="Japan/")
    page = library.alice.get("/library/review").data.decode()
    assert "<h1>Needs review</h1>" in page and 'aria-current="page">Needs review<' in page
    assert "<h3>“Kurosawa”</h3>" in page and "<h3>“Japan”</h3>" in page  # every folder name has its choices
    assert "Also create a rule for files under this folder" in page
    assert "Add to" not in page  # a shelf is no longer a choice
    (changed, name), = group_ids(page, "rv-checks")
    assert name == "Changed files"
    with library.app_context():
        japan = review.find(get_db(), "folder", name="Japan", folder="Japan/").id
    # Deciding one group leaves the video in its other group. A selected choice is still submitted with
    # Ignore; it must not apply, or make a rule.
    library.alice.post(
        f"/library/review/{japan}/decide",
        data={"action": "ignore", "choice": "field:director", "make_rule": "1"},
    )
    with library.app_context():
        db = get_db()
        assert review_kinds(db, v["Ikiru"]) == ["changed"]
        assert "Japan" not in meta.values_of(db, [v["Ikiru"]])[v["Ikiru"]].get("director", [])
        assert db.scalar(select(ImportRule)) is None
    # Marking a group reviewed, from the page.
    done = library.alice.post(f"/library/review/{changed}/reviewed")
    assert done.status_code == 302 and done.headers["Location"].endswith("/library/review")
    with library.app_context():
        db = get_db()
        assert review_kinds(db, v["Ikiru"]) == [] and db.scalar(select(ImportRule)) is None  # ignore makes no rule


def test_series_group_opens_metadata_with_its_note(library):
    with library.app_context(), write_transaction() as db:
        episode = db.scalar(select(Video).where(Video.series_id.is_not(None)))
        flag_for_review(db, episode, "series", series_id=episode.series_id)
        title = db.get(Series, episode.series_id).title
    page = library.alice.get("/library/review").data.decode()
    (group, name), = group_ids(page, "rv-series")
    assert name == title
    listed = library.alice.get(f"/library/metadata?review={group}").data.decode()
    assert f"Needs review: {title}" in listed and "Numbered files without a season pattern" in listed
    assert "Edit this series" in listed and "Mark it reviewed" in listed
    assert "<h1>Metadata</h1>" in listed and "Needs review <span>" not in listed  # no view tab any more
    library.alice.post(f"/library/review/{group}/reviewed", data={"next": "/library/review"})
    with library.app_context():
        assert review.total(get_db()) == 1  # Rashomon's “Kurosawa” is left


def test_the_pages_script_posts_in_the_background(library):
    """Apply, Ignore and Mark reviewed answer the page's script with JSON, so it folds the row away in place."""
    with library.app_context():
        kurosawa = review.find(get_db(), "folder", name="Kurosawa", folder="Kurosawa/").id
    page = library.alice.get("/library/review").data.decode()
    assert page.count("data-rv-post") >= 1 and "data-rv-error" in page
    script = {"X-Fragment": "1"}
    refused = library.alice.post(f"/library/review/{kurosawa}/decide", data={"action": "nonsense"}, headers=script)
    assert refused.status_code == 400 and refused.get_json() == {"message": "Pick what it is."}
    done = library.alice.post(f"/library/review/{kurosawa}/decide", data={"action": "ignore"}, headers=script)
    assert done.status_code == 200 and done.get_json() == {"message": "Updated 1 video for “Kurosawa”."}
    # Nothing waits to be flashed on the next page.
    assert "Updated 1 video" not in library.alice.get("/library/review").data.decode()
    assert library.alice.post(f"/library/review/{kurosawa}/reviewed", headers=script).status_code == 404  # gone


def test_ten_at_a_time_and_show_more(library, monkeypatch):
    from sanjuro.web.manage import review as page_module

    monkeypatch.setattr(page_module, "PAGE", 2)
    with library.app_context(), write_transaction() as db:
        for i in range(3):
            flag_for_review(db, add_video(db, f"G{i}/v.mp4", f"G{i}"), "folder", name=f"G{i}", folder=f"G{i}/")
    first = library.alice.get("/library/review").data.decode()
    assert "Show more <span>· <span data-rv-shown>2</span> of <span data-rv-total>4</span></span>" in first
    link = re.search(r'href="(/library/review\?[^"]+)" data-rv-more="folders"', first).group(1).replace("&amp;", "&")
    shown = lambda page: set(re.findall(r"<h3>“(G\d|Kurosawa)”</h3>", page))  # noqa: E731
    # With script: the next rows alone, with the next Show more (none: this is the last of them).
    rows = library.alice.get(link + "&part=folders", headers={"X-Fragment": "1"}).data.decode()
    assert "<html" not in rows and "<h1>" not in rows and "Show more" not in rows
    assert len(shown(first)) == 2 and len(shown(rows)) == 2 and not shown(first) & shown(rows)
    # Without: the page from there on.
    page = library.alice.get(link).data.decode()
    assert "<h1>Needs review</h1>" in page and shown(page) == shown(rows)
    # One row, to take the place of one settled on the page, with the next Show more after it.
    one = library.alice.get(link + "&part=folders&one=1", headers={"X-Fragment": "1"}).data.decode()
    assert len(shown(one)) == 1 and "data-rv-shown>3</span>" in one


def test_the_page_reads_in_bulk(library):
    """More groups in the same sections, and more videos in them, read no more statements."""
    url = "/library/review"
    with library.app_context(), write_transaction() as db:
        video = add_video(db, "Other/first.mp4", "First")
        flag_for_review(db, video, "folder", name="Other", folder="Other/")
        flag_for_review(db, video, "changed")
        episode = db.scalar(select(Video).where(Video.series_id.is_not(None)))
        flag_for_review(db, episode, "series", series_id=episode.series_id)
    statements(library, library.alice, url)
    before = statements(library, library.alice, url)
    with library.app_context(), write_transaction() as db:
        for i in range(5):
            video = add_video(db, f"Kurosawa/more{i}.mp4", f"More {i}")
            flag_for_review(db, video, "folder", name="Kurosawa", folder="Kurosawa/")
            flag_for_review(db, video, "folder", name=f"Other {i}", folder=f"Other {i}/")
            flag_for_review(db, video, "changed")
    assert statements(library, library.alice, url) == before


# Elsewhere


def test_the_video_page_shows_its_groups_and_clears_them(library):
    v = ids(library)
    page = library.alice.get(f"/library/videos/{v['Rashomon']}").data.decode()
    assert "Still needs review" in page and "“Kurosawa” in Kurosawa/" in page
    assert "Still needs review" not in library.alice.get(f"/library/videos/{v['Ikiru']}").data.decode()
    with library.app_context():
        db = get_db()
        video = db.get(Video, v["Rashomon"])
        form = {"title": video.title, "kind": video.kind, "year": str(video.year or ""), "series": "", "season_no": "0",
                "episode_no": "0", "description": "", "field_genre": ["Drama"]}  # fmt: skip
    assert library.alice.post(f"/library/videos/{v['Rashomon']}", data=form).status_code == 302
    with library.app_context():
        assert review_kinds(get_db(), v["Rashomon"]) == []


def test_resuggest_replaces_folder_names_and_keeps_other_groups(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        flag_for_review(db, db.get(Video, v["Rashomon"]), "changed")
        flag_for_review(db, db.get(Video, v["Rashomon"]), "folder", name="Old", folder="Old/")
    library.alice.post("/library/resuggest", data={"video_id": [v["Rashomon"]]})
    with library.app_context():
        db = get_db()
        assert review_kinds(db, v["Rashomon"]) == ["changed", "folder"]
        assert [g.name for g in review.groups_of(db, [v["Rashomon"]])[v["Rashomon"]] if g.kind == "folder"] == ["Kurosawa"]
        assert review.find(db, "folder", name="Old", folder="Old/") is None


def test_home_and_overview_lead_to_the_page(library):
    assert 'href="/library/review"' in library.alice.get("/").data.decode()
    assert 'href="/library/review"' in library.alice.get("/library").data.decode()
    with library.app_context(), write_transaction() as db:
        review.clear(db, [ids(library)["Rashomon"]])
    assert "need review" not in library.alice.get("/").data.decode()


# The migration
