"""`flask library check`: every copy, counter, search row, fold and id high-water mark against its source."""

from sqlalchemy import select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library.check import INVARIANTS
from sanjuro.models import FieldValue, LibraryStats, Series, Video

from .test_library_web import library  # noqa: F401  (the fixture)


def run(app, *args):
    return app.test_cli_runner().invoke(args=["library", *args])


def stored(app, sql):
    with app.app_context():
        return get_db().execute(text(sql)).all()


def test_a_sound_library_checks_out(library):
    result = run(library, "check")
    assert result.exit_code == 0, result.output
    assert result.output.startswith(f"Everything checks out ({len(INVARIANTS)} checks")


def test_each_kind_of_drift_is_reported_and_left_alone(library):
    with library.app_context(), write_transaction() as db:
        video = db.scalar(select(Video).where(Video.title == "Ikiru"))
        genre = db.scalar(select(FieldValue).where(FieldValue.value == "Drama"))
        show = db.scalar(select(Series).where(Series.title == "Wire"))
        video_id, genre_id, show_id = video.id, genre.id, show.id
        # Core statements, so neither meta nor the ORM events put anything right.
        db.execute(text("UPDATE videos SET sort_title = 'Ikiru (wrong)' WHERE id = :id"), {"id": video_id})
        db.execute(text("UPDATE video_values SET sort_title = 'zzz' WHERE video_id = :id"), {"id": video_id})
        db.execute(text("UPDATE field_values SET video_count = video_count + 5, fold = 'nope' WHERE id = :id"), {"id": genre_id})
        db.execute(text("UPDATE series SET visible_episodes = 99 WHERE id = :id"), {"id": show_id})
        db.execute(text("DELETE FROM search_index WHERE rowid = :id * 8 + 3"), {"id": show_id})
        db.execute(text("UPDATE library_stats SET last_video_id = 0"))
        db.execute(text("UPDATE field_values SET series_count = 4 WHERE id = :id"), {"id": genre_id})
        episode_id = db.scalar(select(Video.id).where(Video.series_id == show_id))
        db.execute(
            text(
                "INSERT INTO series_resume_points (profile_id, series_id, video_id, updated_at, times_finished)"
                " SELECT min(id), :s, :v, '2026-01-01 00:00:00', 7 FROM profiles"
            ),
            {"s": show_id, "v": episode_id},
        )
    before = stored(library, "SELECT title FROM videos ORDER BY id")
    result = run(library, "check")
    assert result.exit_code == 1
    out = result.output
    assert f"video {video_id}: sort_title is 'Ikiru (wrong)', should be 'Ikiru'" in out
    assert f"video {video_id} value {genre_id}: sort_title is 'zzz', should be 'Ikiru'" in out
    assert f"value {genre_id}: video_count is" in out and f"series {show_id}: visible_episodes is 99" in out
    assert f"search series {show_id} ('Wire'): missing" in out
    assert f"({'Drama'!r}): fold is 'nope', should be 'drama'" in out
    assert f"series {show_id}: times_finished is 7, should be 0" in out
    assert "library_stats.last_video_id is 0, below the highest id there" in out
    assert f"value {genre_id}: series_count is 4, should be 0" in out
    for invariant in INVARIANTS:
        assert f"{invariant.label}: " in out
    assert out.rstrip().endswith("To fix: flask library recount, then flask search rebuild.")
    # Checking changed nothing.
    assert stored(library, "SELECT title FROM videos ORDER BY id") == before
    assert stored(library, f"SELECT fold FROM field_values WHERE id = {genre_id}") == [("nope",)]
    # The fixes it names put everything right.
    assert run(library, "recount").exit_code == 0
    assert library.test_cli_runner().invoke(args=["search", "rebuild"]).exit_code == 0
    result = run(library, "check")
    assert result.exit_code == 0, result.output
    with library.app_context():
        assert get_db().scalar(select(LibraryStats.last_video_id)) >= video_id


def test_long_lists_are_cut_short(library, monkeypatch):
    from sanjuro.library import check

    monkeypatch.setattr(check, "SHOWN", 2)
    with library.app_context(), write_transaction() as db:
        db.execute(text("UPDATE video_values SET sort_title = 'zzz'"))
        links = db.scalar(text("SELECT count(*) FROM video_values"))
    assert links > 2
    out = run(library, "check").output
    assert sum(1 for line in out.splitlines() if line.startswith("  video ") and " value " in line) == 2
    assert f"… and {links - 2} more" in out


def test_only_the_command_line_runs_the_check():
    """Its table scans are approved for `flask library check` and tests; no page or job may run it."""
    from pathlib import Path

    import sanjuro

    from .test_layers import _imports

    root = Path(sanjuro.__file__).parent
    users = sorted(
        str(path.relative_to(root)) for path in root.rglob("*.py")
        if any(m == "sanjuro.library.check" or m.startswith("sanjuro.library.check.") for m in _imports(path))
    )
    assert users == ["cli.py"]
