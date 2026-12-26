"""ffmpeg and ffprobe failing: a slow or broken tool never raises out of `probe.run_tool` and its callers."""

import subprocess

import pytest

from sanjuro.db import get_db
from sanjuro.library import art, probe, subtitles


@pytest.fixture
def tools_time_out(monkeypatch, tmp_path):
    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr(probe.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(probe.subprocess, "run", timeout)
    video = tmp_path / "slow.mp4"
    video.write_bytes(b"x")
    return video


def test_a_timeout_makes_a_file_unplayable_not_a_failed_scan(tools_time_out):
    doc, reason = probe.probe_file(tools_time_out)
    assert reason == f"ffprobe: didn't finish within {probe.PROBE_TIMEOUT_S} seconds" and "error" in doc


def test_ffprobe_output_that_isnt_json_is_a_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        probe.subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0, "{oops", "")
    )
    assert probe.probe_file(tmp_path / "a.mp4")[1] == "ffprobe: its output couldn't be read"


def test_timeouts_mean_no_image_and_no_tracks(tools_time_out, tmp_path, app):
    assert probe.make_thumbnail(tools_time_out, tmp_path / "t.jpg", 100) is False
    assert art.frame(tools_time_out, 1, art.FRAME_WIDTHS[0]) is None
    assert art.frame_rate(tools_time_out) is None
    assert art.bars(tools_time_out, 100, 640, 360) is None
    with pytest.raises(art.ArtError, match="took too long"):
        art.grab(tmp_path, tools_time_out, "video", 1, next(iter(art.SHAPES)), 1, (0, 0, 1, 1))
    ass = tmp_path / "slow.en.ass"
    ass.write_text("[Script Info]\n")
    assert subtitles.to_vtt(ass) is None
    probed = {"subtitle_tracks": [{"codec": "subrip", "language": "eng"}]}
    with app.app_context():
        assert subtitles.extract(tools_time_out, app.config["DATA_DIR"], "f" * 64, probed) == 0
        assert subtitles.extracted(get_db(), "f" * 64)


def test_a_missing_binary_is_none(monkeypatch):
    monkeypatch.setattr(probe.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("ffmpeg")))
    assert probe.run_tool(["ffmpeg"]) is None


def test_chapters_from_a_probe_become_a_short_list():
    raw = {
        "chapters": [
            {"start_time": "12.3456", "tags": {"title": "  Opening   credits  "}},
            {"start_time": "0"},
            {"start_time": "12.36", "tags": {"title": "too close"}},
            {"start_time": "90", "tags": {"title": "x" * 250}},
            {"start_time": "100", "tags": {"title": "at the end"}},
            {"start_time": "200", "tags": {"title": "past the end"}},
            {"start_time": "-3", "tags": {"title": "no"}},
            {"start_time": "nope"},
        ]
    }
    assert probe.chapters_from(raw, 100) == [
        {"start": 0.0, "title": "Chapter 1"},
        {"start": 12.346, "title": "Opening credits"},
        {"start": 90.0, "title": "x" * 200},
    ]


def test_one_chapter_is_kept_and_a_failed_read_is_not(monkeypatch, tmp_path):
    assert probe.chapters_from({"chapters": [{"start_time": "3", "tags": {"title": "Only"}}]}, 10) == [
        {"start": 3.0, "title": "Only"}
    ]
    monkeypatch.setattr(probe.shutil, "which", lambda name: None)
    assert probe.read_chapters(tmp_path / "a.mp4", 10) is None


def test_a_playable_file_keeps_its_chapters():
    raw = {
        "format": {"format_name": "mov,mp4", "duration": "30"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 320, "height": 240},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }
    empty, reason = probe.classify("film.mp4", raw)
    assert reason is None and empty["chapters"] == []
    raw["chapters"] = [
        {"start_time": "0", "tags": {"title": "One"}},
        {"start_time": "10", "tags": {"title": "Two"}},
    ]
    doc, reason = probe.classify("film.mp4", raw)
    assert reason is None
    assert doc["chapters"] == [{"start": 0.0, "title": "One"}, {"start": 10.0, "title": "Two"}]
