import pytest

from sanjuro.db import write_transaction
from sanjuro.library.suggest import glob_matches, glob_prefix, guess, humanize, suggest
from sanjuro.models import ImportRule


@pytest.mark.parametrize(
    ("path", "kind", "series", "season", "episode", "title", "hints"),
    [
        ("BreakingBad/Season1/Episode1.mp4", "episode", "Breaking Bad", 1, 1, "Episode 1", []),
        ("BreakingBad/S1E01. Episode 1.mp4", "episode", "Breaking Bad", 1, 1, "Episode 1", []),
        ("Shows/The.Wire.S02E03.mp4", "episode", "Shows", 2, 3, "Episode 3", []),
        ("The.Wire.S02E03.mp4", "episode", "The Wire", 2, 3, "Episode 3", []),
        ("Ikiru.mp4", "movie", None, 0, 0, "Ikiru", []),
        ("AkiraKurosawa/Ikiru.mp4", "movie", None, 0, 0, "Ikiru", ["Akira Kurosawa"]),
        ("Anime/Akira (1988).mp4", "movie", None, 0, 0, "Akira", ["Anime"]),
        ("TV/BreakingBad/Season 2/S02E05.mp4", "episode", "Breaking Bad", 2, 5, "Episode 5", ["TV"]),
    ],
)
def test_guess(path, kind, series, season, episode, title, hints):
    s = guess(path, duration_s=5400)
    assert (s.kind, s.series, s.season_no, s.episode_no, s.title) == (kind, series, season, episode, title)
    assert [h["name"] for h in s.path_hints] == hints
    assert s.needs_review == bool(hints)


def test_numbered_files_without_season_need_review():
    s = guess("Lectures/03 - Intro.mp4", duration_s=1800)
    assert (s.kind, s.series, s.season_no, s.episode_no, s.title) == ("episode", "Lectures", 1, 3, "Intro")
    assert s.needs_review


def test_single_digit_index_is_the_episode_number():
    first = guess("New/___Night Train/1. 1_23_45.mp4", duration_s=3600)
    second = guess("New/___Night Train/2. Please Stand Clear.mp4", duration_s=3600)
    assert (first.kind, first.series, first.season_no, first.episode_no, first.title) == (
        "episode",
        "Night Train",
        1,
        1,
        "1:23:45",
    )
    assert (second.kind, second.series, second.season_no, second.episode_no, second.title) == (
        "episode",
        "Night Train",
        1,
        2,
        "Please Stand Clear",
    )
    assert first.needs_review and second.needs_review


def test_single_digit_index_leaves_season_and_year_patterns_alone():
    numbered = guess("Show/1. S01E02 Title.mp4", duration_s=3600)
    assert (numbered.kind, numbered.season_no, numbered.episode_no, numbered.title) == ("episode", 1, 2, "Title")
    movie = guess("Movies/8. Mile (2002).mp4", duration_s=6000)
    assert movie.kind == "movie" and movie.year == 2002 and movie.series is None


def test_short_videos_and_years():
    assert guess("clip.mp4", duration_s=90).kind == "video"
    assert guess("Seven.Samurai.1954.1080p.BluRay.x264.mp4", duration_s=12000).year == 1954


@pytest.mark.parametrize(
    ("path", "title"),
    [
        ("Alien - Romulus (2024)/Alien - Romulus.mp4", "Alien: Romulus"),
        ("Alien - Romulus (2024).mp4", "Alien: Romulus"),
        ("One - Two - Three (2001).mp4", "One: Two: Three"),
        ("Alien - Alien (1979).mp4", "Alien"),
        ("Alien - Director's Cut (1979).mp4", "Alien"),
        ("Spider-Man (2002).mp4", "Spider-Man"),
    ],
)
def test_a_films_subtitle_is_kept(path, title):
    s = guess(path, duration_s=6000)
    assert (s.kind, s.title) == ("movie", title)


def test_humanize():
    assert humanize("BreakingBad") == "Breaking Bad"
    assert humanize("The.Wire_HD") == "The Wire HD"
    assert humanize("AkiraKurosawa") == "Akira Kurosawa"


def test_globs():
    assert glob_prefix("Anime/**") == "Anime/"
    assert glob_prefix("Shows/*/Season*/**") == "Shows/"
    assert glob_prefix("Shows/Drama/*.mp4") == "Shows/Drama/"
    assert glob_prefix("**/Season*") is None
    assert glob_prefix("*.mp4") is None
    assert glob_prefix("/abs/**") is None
    assert glob_matches("Anime/**", "Anime/Akira.mp4")
    assert glob_matches("Anime/**", "Anime/Series/ep1.mp4")
    assert not glob_matches("Anime/*.mp4", "Anime/Series/ep1.mp4")
    assert glob_matches("Shows/*/Season*/**", "Shows/Wire/Season 1/e1.mp4")


def test_rules_apply_and_clear_hints(app):
    with app.app_context(), write_transaction() as db:
        without = suggest(db, "Anime/Akira (1988).mp4", 7000)
        assert without.needs_review and without.values == {}

        db.add(ImportRule(glob="Anime/**", prefix="Anime/", sets={"genre": ["Anime"]}, priority=0))
        db.add(ImportRule(glob="Anime/**", prefix="Anime/", sets={"genre": ["Animation"]}, priority=1))
        db.add(ImportRule(glob="Other/**", prefix="Other/", sets={"genre": ["Nope"]}, priority=0))
        db.flush()
        with_rule = suggest(db, "Anime/Akira (1988).mp4", 7000)
        assert with_rule.values == {"genre": ["Anime", "Animation"]}
        assert with_rule.path_hints == [] and not with_rule.needs_review


def test_rule_can_make_a_series(app):
    with app.app_context(), write_transaction() as db:
        db.add(ImportRule(glob="Lectures/**", prefix="Lectures/", sets={"series": "Physics 101"}, priority=0))
        db.flush()
        s = suggest(db, "Lectures/03 - Intro.mp4", 1800)
        assert (s.kind, s.series, s.needs_review) == ("episode", "Physics 101", False)
