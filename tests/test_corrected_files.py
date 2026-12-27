"""What the core does with a file a plugin corrects (`provides`: `media_header`, `display_shape`), with the tests' example
plugin: `/media` sending the replacement in the file's place, and the file as it is when it changed, when the plugin is
off, or when the replacement isn't the plugin's own; pictures drawn, and sizes said, at the corrected shape."""

import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from sanjuro.library import display, probe
from sanjuro.models import Video
from sanjuro.db import get_db, write_transaction
from sanjuro.plugin_host import lifecycle, registry, state

from .library_helpers import add_video
from .test_library_web import library, ref  # noqa: F401  (the fixture)

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
BODY = bytes(range(256)) * 40
START, LENGTH, PART = 1000, 200, b"corrected" * 50


@pytest.fixture
def corrected(library, monkeypatch):  # noqa: F811
    """A video whose file the example corrects: `PART` in place of `LENGTH` bytes from `START`. `answer` is what it says."""
    app = library
    app.answer = {}
    example = replace(registry.available()["example"], provides={"media_header": lambda ctx, db, video: app.answer or None})
    monkeypatch.setitem(registry.available(), "example", example)
    with app.app_context():
        lifecycle.install("example")
        app.folder = Path(lifecycle.files("example"))
        app.folder.mkdir(parents=True, exist_ok=True)
        app.path = Path(app.config["CONTENT_DIR"]) / "Throne/throne.mp4"
        app.path.parent.mkdir(parents=True, exist_ok=True)
        app.path.write_bytes(BODY)
        with write_transaction() as w:
            app.video_id = add_video(w, "Throne/throne.mp4", "Throne").id
    (app.folder / "part.moov").write_bytes(PART)
    app.answer = {
        "path": str(app.folder / "part.moov"), "start": START, "length": LENGTH, "tag": "a",
        "size": len(BODY), "mtime": app.path.stat().st_mtime,
    }  # fmt: skip
    app.page = ref(app, "video", app.video_id)
    return app


def sent(app, first=0, last=len(BODY) + len(PART)):
    answer = app.alice.get(f"/media/{app.page}", headers={"Range": f"bytes={first}-{last}"})
    return b"".join(answer.response), answer.headers["ETag"]


def test_the_replacement_is_sent_in_the_files_place(corrected):
    whole = BODY[:START] + PART + BODY[START + LENGTH :]
    data, tag = sent(corrected)
    assert data == whole
    # A range across both ends of it, and one after it.
    assert sent(corrected, 990, 1500)[0] == whole[990:1501]
    assert sent(corrected, 5000, 5099)[0] == whole[5000:5100]
    corrected.answer["tag"] = "b"
    assert sent(corrected)[1] != tag
    corrected.answer = {}
    assert sent(corrected)[0] == BODY and sent(corrected)[1] != tag
    assert corrected.path.read_bytes() == BODY


def test_a_changed_file_or_the_plugin_off_sends_the_file_as_it_is(corrected):
    corrected.answer["mtime"] -= 5
    assert sent(corrected)[0] == BODY
    corrected.answer["mtime"] += 5
    assert sent(corrected)[0] != BODY
    corrected.answer["size"] += 1
    assert sent(corrected)[0] == BODY
    corrected.answer["size"] -= 1
    with corrected.app_context():
        lifecycle.disable("example")
        state.refresh()
    assert sent(corrected)[0] == BODY


def test_a_replacement_outside_the_plugins_folder_isnt_sent(corrected):
    secret = Path(corrected.config["DATA_DIR"]) / "secret.txt"
    secret.write_bytes(b"secret")
    link = corrected.folder / "link.moov"
    link.symlink_to(secret)
    right = dict(corrected.answer)
    for elsewhere in (secret, corrected.folder / ".." / ".." / "secret.txt", link, "relative.moov"):
        corrected.answer = {**right, "path": str(elsewhere)}
        assert sent(corrected)[0] == BODY, elsewhere
    corrected.answer = {**right, "mtime": None}
    assert sent(corrected)[0] == BODY
    corrected.answer = right
    assert sent(corrected)[0] != BODY


def test_a_card_still_that_couldnt_be_made_is_tried_again(corrected, monkeypatch):
    from sanjuro.plugin_api.library import picture_changed
    from sanjuro.web.browse import media

    app = corrected
    with app.app_context(), write_transaction() as w:
        picture_changed(w, [app.video_id])
    marker = display.remake_marker(app.config["DATA_DIR"], app.video_id)
    assert marker.is_file()
    monkeypatch.setattr(media, "make_card", lambda *a: False)
    app.alice.get(f"/thumb/{app.page}")
    assert marker.is_file()
    monkeypatch.setattr(media, "make_card", lambda *a: True)
    app.alice.get(f"/thumb/{app.page}")
    assert not marker.is_file()


def test_the_shape_it_is_shown_at(library, monkeypatch):  # noqa: F811
    from sanjuro.web.pages.watch import _media

    assert display.dar((640, 480)) == "4/3" and display.dar(None) is None
    doc = {"container": "mov,mp4", "video_codec": "h264", "audio_codecs": ["aac"], "width": 854, "height": 480}
    assert display.served(doc) == (854, 480) and display.served(doc, (640, 480)) == (640, 480)
    assert _media(doc)["display_width"] == 854
    assert (_media(doc, (640, 480))["display_width"], _media(doc, (640, 480))["width"]) == (640, 854)
    shapes = lambda ctx, db, videos: {v.id: (640, 480) for v in videos}  # noqa: E731
    monkeypatch.setitem(registry.available(), "example", replace(registry.available()["example"], provides={"display_shape": shapes}))
    with library.app_context():
        with write_transaction() as w:
            video_id = add_video(w, "Throne/throne.mp4", "Throne").id
        assert display.dar_of(get_db(), get_db().get(Video, video_id)) is None
        lifecycle.install("example")
        assert display.dar_of(get_db(), get_db().get(Video, video_id)) == "4/3"
        assert display.dar_by_id(video_id) == "4/3"


@needs_ffmpeg
def test_a_still_is_drawn_at_the_corrected_shape(tmp_path):
    clip, out = tmp_path / "clip.mp4", tmp_path / "still.jpg"
    source = ["-f", "lavfi", "-i", "testsrc2=size=854x480:rate=24:duration=6"]
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", *source, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    for dar, height in (("4/3", 360), (None, 268)):
        assert probe.make_thumbnail(clip, out, 6, width=480, dar=dar)
        size = ["-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(out)]
        assert subprocess.run([shutil.which("ffprobe"), *size], capture_output=True, text=True).stdout.strip() == f"480,{height}"


def test_seek_previews_make_frames_at_the_corrected_shape():
    from sanjuro.plugins.previews import sheets

    assert sheets.tag(240, 10) == "w240e10" and sheets.tag(240, 10, "4/3") == "w240e10s4x3"
    assert sheets.dar((640, 480)) == "4/3"
    assert "setdar=4/3,scale=240:trunc(ow/dar/2)*2,setsar=1" in " ".join(sheets.command("in.mp4", Path("out"), 10, 240, "4/3"))
    assert "scale=240:-2" in " ".join(sheets.command("in.mp4", Path("out"), 10, 240))
