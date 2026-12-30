"""bin/release makes what servers install, and what it says of itself is so."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def git(folder, *args):
    who = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
    subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=folder, env={**os.environ, **who}, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path):
    """This code, committed as version 7.8.9, with its notes."""
    folder = tmp_path / "checkout"
    skip = shutil.ignore_patterns("__pycache__", "images", "*.pyc")
    for name in ("sanjuro", "migrations"):
        shutil.copytree(ROOT / name, folder / name, ignore=skip)
    (folder / "bin").mkdir()
    for name in ("bin/release", "alembic.ini", "LICENSE", "requirements.txt"):
        shutil.copy2(ROOT / name, folder / name)
    project = (ROOT / "pyproject.toml").read_text()
    (folder / "pyproject.toml").write_text(re.sub(r'(?m)^version = ".*"$', 'version = "7.8.9"', project))
    (folder / "docs" / "releases").mkdir(parents=True)
    (folder / "docs" / "releases" / "7.8.9.md").write_text("- It’s faster.\n")
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "All of it")
    return folder


def make(checkout, *args):
    return subprocess.run([sys.executable, str(checkout / "bin" / "release"), *args], capture_output=True, text=True)


def test_its_files(checkout, tmp_path):
    (checkout / "sanjuro" / "not_committed.py").touch()
    done = make(checkout, "--tag", "v7.8.9", "--out", str(tmp_path / "a"))
    assert done.returncode == 0, done.stderr
    said, file = json.loads((tmp_path / "a" / "release.json").read_text()), tmp_path / "a" / "sanjuro-7.8.9.zip"
    assert said["version"] == "7.8.9" and said["notes"] == "- It’s faster." and re.fullmatch(r"\d{4}-\d\d-\d\d", said["date"])
    assert said["file"] == {"name": file.name, "size": file.stat().st_size, "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}
    with zipfile.ZipFile(file) as archive:
        names = set(archive.namelist())
    assert {"sanjuro/start.py", "sanjuro/templates/base.html", "migrations/env.py", "alembic.ini", "pyproject.toml", "LICENSE", "requirements.txt"} <= names
    assert {name.split("/")[0] for name in names} == {"sanjuro", "migrations", "alembic.ini", "pyproject.toml", "LICENSE", "requirements.txt"}
    assert "sanjuro/not_committed.py" not in names
    # The same commit makes the same file.
    make(checkout, "--out", str(tmp_path / "b"))
    assert (tmp_path / "b" / file.name).read_bytes() == file.read_bytes()


def test_the_tag_is_the_version_s_and_there_are_notes(checkout, tmp_path):
    wrong = make(checkout, "--tag", "v7.8.10", "--out", str(tmp_path / "a"))
    assert wrong.returncode and "the tag is v7.8.10" in wrong.stderr
    git(checkout, "rm", "-q", "docs/releases/7.8.9.md")
    git(checkout, "commit", "-qm", "No notes")
    without = make(checkout, "--out", str(tmp_path / "a"))
    assert without.returncode and "docs/releases/7.8.9.md isn't there" in without.stderr
    assert not (tmp_path / "a").exists()


def test_what_it_says_it_needs_is_what_s_tested():
    needs = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["sanjuro"]["release"]
    tested = re.findall(r'python-version: "([\d.]+)"', (ROOT / ".github" / "workflows" / "tests.yml").read_text())
    assert set(needs["python"]) == set(tested)
    # The Python that the image has, by the first number of its tag. A new Python always gets a new one.
    image = re.search(r"^FROM ghcr\.io/sanjurotv/sanjuro:(\d+)$", (ROOT / "Dockerfile").read_text(), re.M)[1]
    assert {"1": "3.13"}[image] in needs["python"]
    assert isinstance(needs["launcher"], int) and re.fullmatch(r"\d+\.\d+", needs["ffmpeg"])
