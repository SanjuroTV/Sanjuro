"""Static files are kept by the browser until they change (`web/static_files.py`)."""

import os
import re

from flask import url_for

from sanjuro.web import static_files

from .conftest import signup


def _address(app, filename):
    with app.test_request_context():
        return url_for("static", filename=filename)


def test_pages_name_every_static_file_by_its_contents(app, client):
    signup(client, "alice")
    for path in ("/account", "/login"):
        page = client.get(path, follow_redirects=True).data.decode()
        found = re.findall(r'(?:src|href)="(/static/[^"]+)"', page) + re.findall(r"url\(['\"]?(/static/[^)'\"]+)", page)
        assert found
        for address in found:
            assert re.search(r"\?v=[0-9a-f]{12}$", address), address


def test_a_file_by_its_current_hash_is_kept(app, client):
    address = _address(app, "css/app.css")
    response = client.get(address)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    again = client.get(address, headers={"If-None-Match": response.headers["ETag"]})
    assert again.status_code == 304 and "immutable" in again.headers["Cache-Control"]


def test_any_other_address_is_checked_each_time(app, client):
    for address in ("/static/css/app.css", "/static/css/app.css?v=000000000000"):
        response = client.get(address)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-cache", address
    missing = client.get("/static/css/nothing.css?v=000000000000")
    assert missing.status_code == 404 and "immutable" not in missing.headers.get("Cache-Control", "")


def test_a_changed_file_has_a_new_address(app, client, tmp_path, monkeypatch):
    file = tmp_path / "site.css"
    file.write_text("a { color: red }")
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    before = _address(app, "site.css")
    assert "immutable" in client.get(before).headers["Cache-Control"]
    file.write_text("a { color: blue }")
    os.utime(file, (1, 1))
    after = _address(app, "site.css")
    assert after != before and "immutable" in client.get(after).headers["Cache-Control"]
    # A page from before the update gets the new file, and isn't told to keep it under the old address.
    old = client.get(before)
    assert b"blue" in old.data and old.headers["Cache-Control"] == "no-cache"


def test_a_file_that_is_not_there_has_no_hash(app):
    assert _address(app, "css/nothing.css") == "/static/css/nothing.css"
    with app.app_context():
        assert static_files.version("css") is None
