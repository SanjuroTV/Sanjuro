"""The web's logo is built from artwork/mark.svg (artwork/web.py, run by bin/render-artwork); it mustn't fall behind."""

import importlib.util
from pathlib import Path

from .conftest import signup

ROOT = Path(__file__).resolve().parent.parent


def _web():
    spec = importlib.util.spec_from_file_location("artwork_web", ROOT / "artwork" / "web.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_webs_logo_is_built_from_the_mark():
    web = _web()
    source = web.MARK.read_text()
    assert web.FAVICON.read_text() == web.favicon(source), "run bin/render-artwork"
    assert web.BRAND.read_text() == web.brand(source), "run bin/render-artwork"


def test_the_mark_is_shown_beside_the_name(app, client):
    signup(app.test_client(), "alice")
    page = client.get("/login").data.decode()
    assert '<svg class="brand-mark"' in page and 'clip-path="url(#brand-above)"' in page and 'class="letter"' in page
