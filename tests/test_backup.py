"""Backup & restore: a zip of everything on one server, and a restore that replaces another's data with it."""

import io
import json
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sanjuro import public_ids, runs
from sanjuro.backup import NAMES
from sanjuro.backup import jobs, replace as replacing
from sanjuro.backup.export import write_backup
from sanjuro.backup.jobs import JobError, start_restore
from sanjuro.backup.replace import replace
from sanjuro.backup.restore import Backup, BackupError, PasswordNeeded, overview
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import genres, collection_store, meta, rules
from sanjuro.library.thumbs import thumb_path, wide_path
from sanjuro.models import (
    BackupRun,
    Collection,
    CollectionItem,
    Field,
    ImportRule,
    MediaFile,
    Profile,
    Role,
    ScanRun,
    Series,
    SeriesResumePoint,
    User,
    Video,
    WatchProgress,
    utcnow,
)
from sanjuro.settings import SIGNUP_ENABLED, get_setting, set_setting

from .conftest import new_client, pref, profile_id, set_pref, signup, user
from .library_helpers import add_video, assert_counters_match_recount

FILES = ["Movies/Ikiru.mp4", "Movies/Ran.mp4", "Shows/Wire/S01E01.mp4", "Movies/Only here.mp4"]


def collection(db, title, owner_id=None, **extra):
    now = utcnow()
    found = Collection(
        id=public_ids.new_id(db, "collection"), title=title, sort_title=title, description=extra.pop("description", ""),
        owner_id=owner_id, visibility=extra.pop("visibility", "private"),
        created_at=now, updated_at=now, **extra,
    )  # fmt: skip
    db.add(found)
    db.flush()
    return found


def by_path(db, path):
    return db.scalar(select(Video).join(MediaFile, MediaFile.id == Video.file_id).where(MediaFile.path == path))


@pytest.fixture
def source(make_app):
    """A library with something in every section."""
    app = make_app(JOB_RUNNER="inline")
    signup(app.test_client(), "alice")  # first account: admin
    signup(app.test_client(), "bob", email="bob@example.com")
    with app.app_context():
        with write_transaction() as db:
            db.add(Field(key="mood", label="Mood", multi=True, browsable=True, position=9, system=False))
            db.flush()
            # A genre and a mapping of this server's own.
            samurai, _waiting = genres.add_genre(db, "Samurai")
            genres.set_mapping(db, "Chanbara", [samurai.id])
            ikiru = add_video(db, FILES[0], "Ikiru", year=1952, values={"genre": ["Drama"], "mood": ["Hopeful"]})
            ran = add_video(db, FILES[1], "Ran", year=1985, values={"genre": ["Drama", "War", "Samurai"]})
            pilot = add_video(db, FILES[2], "The Target", kind="episode", series="The Wire", season=1, episode=1)
            db.get(Series, pilot.series_id).description = "Baltimore."
            mine = collection(db, "Kurosawa", description="Two films", visibility="public")
            collection_store.append_entry(db, mine.id, video_id=ran.id, added_by=None)
            collection_store.append_entry(db, mine.id, video_id=ikiru.id, added_by=None)
            collection_store.append_entry(db, mine.id, series_id=pilot.series_id, added_by=None)
            collection(db, "Dramas", rules=rules.validate(db, {"match": [{"field": "genre", "op": "has", "value": "Drama"}], "sort": "title"}))
            bob = db.scalar(select(User).where(User.email == "bob@example.com"))
            bobs = db.scalar(select(Profile.id).where(Profile.account_id == bob.id))
            theirs = collection(db, "Bob's picks", owner_id=bobs)
            collection_store.append_entry(db, theirs.id, video_id=pilot.id, added_by=bob.id)
            later = collection(db, "Watch later", owner_id=bobs, purpose="watch_later")
            collection_store.append_entry(db, later.id, video_id=ran.id, added_by=bob.id)
            collection_store.append_entry(db, later.id, series_id=pilot.series_id, added_by=bob.id)
            db.add(WatchProgress(profile_id=bobs, video_id=ikiru.id, position_s=600, completed=False, updated_at=utcnow()))
            db.add(ImportRule(glob="Movies/**", prefix="Movies/", sets={"genre": ["War"]}, priority=0))
            set_setting(db, SIGNUP_ENABLED, "true")
            curators = Role(name="curator", is_superuser=False)
            db.add(curators)
            data = Path(app.config["DATA_DIR"])
            for video in (ikiru, ran):
                thumb_path(data, video.id).parent.mkdir(parents=True, exist_ok=True)
                thumb_path(data, video.id).write_bytes(f"still of {video.title}".encode())
            wide_path(data, ikiru.id).parent.mkdir(parents=True, exist_ok=True)
            wide_path(data, ikiru.id).write_bytes(b"wide still of Ikiru")
    return app


@pytest.fixture
def target(make_app):
    """Another library with some of the same files, scanned in another order, and things of its own."""
    app = make_app(JOB_RUNNER="inline")
    signup(app.test_client(), "alice")
    signup(app.test_client(), "carol")
    with app.app_context(), write_transaction() as db:
        for path in reversed(FILES[1:]):
            add_video(db, path, Path(path).stem)
        collection(db, "Mine only")
        db.add(ImportRule(glob="Here/**", prefix="Here/", sets={}, priority=0))
        data = Path(app.config["DATA_DIR"])
        only = by_path(db, FILES[3])
        thumb_path(data, only.id).parent.mkdir(parents=True, exist_ok=True)
        thumb_path(data, only.id).write_bytes(b"still made here")
    return app


def make_backup(app, tmp_path, name="backup.zip", password=None):
    path = tmp_path / name
    with app.app_context():
        write_backup(path, data_dir=app.config["DATA_DIR"], source="source.local", password=password)
    return path


def restore(app, path, password=None):
    """Replace `app`'s data with the backup at `path`. Returns each section's outcome."""
    with app.app_context():
        found = Backup(path, password=password)
        try:
            return {name: outcome.as_dict() for name, outcome in replace(app, found, lambda section, detail: None).items()}
        finally:
            found.close()


def edit_backup(path, out, edit):
    """Copy a backup, passing each JSON file through `edit(name, data)` (None leaves the file out), with the
    manifest's sizes and checksums made to match."""
    import hashlib

    with zipfile.ZipFile(path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        changed = {}
        for info in zf.infolist():
            if info.filename.endswith(".json") and info.filename not in ("backup.json", "manifest.json"):
                data = edit(info.filename, json.loads(zf.read(info)))
                changed[info.filename] = None if data is None else (json.dumps(data) + "\n").encode()
        plugin_sections = [p["section"] for p in (manifest.get("plugins") or {}).values() if p.get("section")]
        for section in [*manifest["sections"].values(), *plugin_sections]:
            files = section["files"]
            for name in list(files):
                if name not in changed:
                    continue
                recorded = files[name]
                previous = recorded.get("bytes") or 0 if isinstance(recorded, dict) else 0
                body = changed[name]
                if body is None:
                    del files[name]
                    delta, removed = -previous, 1
                else:
                    files[name] = {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
                    delta, removed = len(body) - previous, 0
                # The subtitle catalog is a JSON file inside the counted subtitles/ folder, so a rewrite
                # changes that folder's size as well as the file's own checksum.
                folder = files.get(name.split("/", 1)[0] + "/")
                if isinstance(folder, dict):
                    folder["bytes"] = (folder.get("bytes") or 0) + delta
                    folder["entries"] = (folder.get("entries") or 0) - removed
        with zipfile.ZipFile(out, "w") as copy:
            for info in zf.infolist():
                if info.filename == "manifest.json":
                    copy.writestr(info, json.dumps(manifest))
                elif info.filename in changed:
                    if changed[info.filename] is not None:
                        copy.writestr(info, changed[info.filename])
                else:
                    copy.writestr(info, zf.read(info))
    return out


def chips(outcome):
    return {text: count for _kind, count, text in outcome["chips"]}


def ids(app):
    """`{path: video id}` for every video."""
    with app.app_context():
        db = get_db()
        return dict(db.execute(select(MediaFile.path, Video.id).join(Video, Video.file_id == MediaFile.id)).all())


def snapshot(app):
    """What a restore sets, to compare two restores."""
    with app.app_context():
        db = get_db()
        return {
            table: db.execute(text(f"SELECT * FROM {table} ORDER BY 1")).all()
            for table in ("users", "profiles", "roles", "media_files", "videos", "series", "collections", "collection_items",
                          "watch_progress", "import_rules", "fields", "field_values", "video_values", "page_rows")
        }  # fmt: skip


def test_a_backup_holds_everything_with_a_manifest_per_layer(source, tmp_path):
    path = make_backup(source, tmp_path)
    with zipfile.ZipFile(path) as zf:
        assert zf.namelist()[0] == "backup.json"
        assert json.loads(zf.read("backup.json")) == {"format": "sanjuro-backup", "version": 3, "encrypted": False}
        manifest = json.loads(zf.read("manifest.json"))
        names = set(zf.namelist())
    assert manifest["format"] == "sanjuro-backup" and manifest["version"] == 3
    assert manifest["source"]["host"] == "source.local" and "time_zone" in manifest["source"]
    assert set(manifest["app"]) == {"version", "commit"}
    assert manifest["schema"]["core"] and set(manifest["plugins"]) == {"lookups", "ratings"}  # on every server
    assert set(manifest["sections"]) == set(NAMES)
    metadata = manifest["sections"]["metadata"]
    assert metadata["version"] == 2 and metadata["counts"] == {"records": 3, "fields": 7, "series": 1}
    assert set(metadata["files"]["metadata.json"]) == {"bytes", "sha256"}
    assert manifest["sections"]["thumbnails"]["files"]["thumbs/"] == {"entries": 3, "bytes": len(b"still of Ikiru") + len(b"still of Ran") + len(b"wide still of Ikiru")}
    assert manifest["sections"]["users"]["counts"] == {"accounts": 2, "profiles": 2}
    assert "thumbs/Movies/Ikiru.mp4.jpg" in names  # stills are named by fingerprint, which here is the path


def test_a_restore_replaces_everything(source, target, tmp_path):
    before = ids(target)
    path = make_backup(source, tmp_path)
    done = restore(target, path)
    assert chips(done["metadata"])["records"] == 3
    assert chips(done["users"]) == {"accounts": 2, "profiles": 2}
    with target.app_context():
        db = get_db()
        # Only what the backup has: this server's own account, shelf, rule and records are gone.
        assert sorted(db.scalars(select(User.email))) == ["alice@example.com", "bob@example.com"]
        assert db.scalar(select(Collection.id).where(Collection.title == "Mine only")) is None
        assert list(db.scalars(select(ImportRule.glob))) == ["Movies/**"]
        assert user(target, "alice").password_hash == user(source, "alice").password_hash
        assert get_setting(db, SIGNUP_ENABLED) == "true"
        assert db.scalar(select(Role.id).where(Role.name == "curator")) is not None

        # This server's files keep their video ids, and show the backup's records.
        ran = by_path(db, FILES[1])
        pilot = by_path(db, FILES[2])
        assert {path: i for path, i in ids(target).items() if path in before} == before
        assert (ran.title, ran.year) == ("Ran", 1985)
        assert meta.values_of(db, [ran.id])[ran.id]["genre"] == ["Drama", "Samurai", "War"]
        assert genres.resolve(db, ["chanbara"]).names == ["Samurai"]
        assert (pilot.title, pilot.series.title, pilot.series.description) == ("The Target", "The Wire", "Baltimore.")
        assert db.scalar(select(Field.label).where(Field.key == "mood")) == "Mood"
        # A record whose file isn't here is a hidden video on a missing file, from now; a file the backup has no
        # record for gets its details from its path.
        ikiru = by_path(db, FILES[0])
        assert ikiru.title == "Ikiru" and not ikiru.visible
        assert ikiru.file.status == "missing" and utcnow() - ikiru.file.missing_since < timedelta(minutes=5)
        assert meta.values_of(db, [ikiru.id])[ikiru.id]["mood"] == ["Hopeful"]
        only = by_path(db, FILES[3])
        assert only.title == "Only here" and only.id == before[FILES[3]]

        data = Path(target.config["DATA_DIR"])
        assert thumb_path(data, ran.id).read_bytes() == b"still of Ran"
        assert thumb_path(data, only.id).read_bytes() == b"still made here"  # a still of a file here stays

        kurosawa = db.scalar(select(Collection).where(Collection.title == "Kurosawa"))
        items = list(db.scalars(select(CollectionItem).where(CollectionItem.collection_id == kurosawa.id).order_by(CollectionItem.position)))
        assert [(i.video_id, i.series_id) for i in items] == [(ran.id, None), (ikiru.id, None), (None, pilot.series_id)]
        assert (kurosawa.visibility, kurosawa.description, kurosawa.owner_id) == ("public", "Two films", None)
        assert db.scalar(select(Collection).where(Collection.title == "Dramas")).rules["match"][0]["value"] == "Drama"

        bob = db.scalar(select(User).where(User.email == "bob@example.com"))
        assert bob.email == "bob@example.com"
        bobs = db.scalar(select(Profile.id).where(Profile.account_id == bob.id))
        assert db.scalar(select(Collection.owner_id).where(Collection.title == "Bob's picks")) == bobs
        later = collection_store.watch_later_id(db, bobs)
        entries = [(r[0], r[1]) for r in db.execute(text(
            "SELECT video_id, series_id FROM collection_items WHERE collection_id = :c ORDER BY position, id"
        ), {"c": later})]  # fmt: skip
        assert entries == [(ran.id, None), (None, pilot.series_id)]
        assert db.get(WatchProgress, (bobs, ikiru.id)).position_s == 600  # his place waits with it
        # Everyone was signed out.
        assert db.scalar(text("SELECT count(*) FROM sessions")) == 0
        db.rollback()
        with write_transaction() as db:
            assert_counters_match_recount(db)
    assert new_client(target, "bob")  # bob signs in with his password from the backup


def test_restoring_twice_changes_nothing(source, target, tmp_path):
    path = make_backup(source, tmp_path)
    first = restore(target, path)
    once = snapshot(target)
    again = restore(target, path)
    assert again == first
    twice = snapshot(target)
    # The new rows of the second restore get new ids (they're never reused), so compare without them.
    assert {k: len(v) for k, v in twice.items()} == {k: len(v) for k, v in once.items()}
    with target.app_context():
        db = get_db()
        assert db.scalar(select(func.count()).select_from(Collection).where(Collection.title == "Kurosawa")) == 1
        assert [v.title for v in db.scalars(select(Video).order_by(Video.id))] == [r.title for r in once["videos"]]


def test_a_backup_of_the_restored_server_restores_the_same(source, target, make_app, tmp_path):
    restore(target, make_backup(source, tmp_path))
    third = make_app(JOB_RUNNER="inline")
    signup(third.test_client(), "zed")
    with third.app_context(), write_transaction() as db:
        for path in FILES:
            add_video(db, path, "x")
    restore(third, make_backup(target, tmp_path, "second.zip"))
    with third.app_context():
        db = get_db()
        assert sorted(db.scalars(select(User.email))) == ["alice@example.com", "bob@example.com"]
        assert by_path(db, FILES[0]).title == "Ikiru"  # it was missing on the target, and came along


def test_files_that_arent_backups_or_are_older_are_refused(tmp_path):
    (tmp_path / "notes.zip").write_bytes(b"not a zip")
    with pytest.raises(BackupError, match="isn’t a Sanjuro backup"):
        Backup(tmp_path / "notes.zip", "notes.zip")
    for files, message in (
        ({"manifest.json": {"format": "something-else", "version": 1}}, "isn’t a Sanjuro backup"),
        ({"manifest.json": {"format": "sanjuro-backup", "version": 2}}, "earlier Sanjuro \\(backup format 2\\)"),
        ({"manifest.json": {"format": "sanjuro-backup", "version": 1}}, "earlier Sanjuro \\(backup format 1\\)"),
        ({"backup.json": {"format": "sanjuro-backup", "version": 4}}, "newer Sanjuro \\(backup format 4\\)"),
    ):
        path = tmp_path / "other.zip"
        with zipfile.ZipFile(path, "w") as zf:
            for name, body in files.items():
                zf.writestr(name, json.dumps(body))
        with pytest.raises(BackupError, match=message):
            Backup(path)


def _rewrite(path, out, change):
    """Copy a backup, changing its manifest with `change(manifest)`."""
    with zipfile.ZipFile(path) as zf, zipfile.ZipFile(out, "w") as copy:
        for info in zf.infolist():
            body = zf.read(info)
            if info.filename == "manifest.json":
                manifest = json.loads(body)
                change(manifest)
                body = json.dumps(manifest)
            copy.writestr(info, body)
    return out


def test_each_layer_is_checked(source, tmp_path):
    path = make_backup(source, tmp_path)

    def newer_schema(m):
        m["schema"]["core"] = "9999_from_the_future"

    def newer_section(m):
        m["sections"]["users"]["version"] = 3

    def older_users(m):
        m["sections"]["users"]["version"] = 1

    def unknown_section(m):
        m["sections"]["comments"] = {"version": 1, "files": {}, "counts": {}}

    def newer_plugin(m):
        m["plugins"] = {"example": {"version": "2", "schema": "example_0099", "state": "enabled"}}

    def checksum(m):
        m["sections"]["metadata"]["files"]["metadata.json"]["sha256"] = "0" * 64

    def folder(m):
        m["sections"]["thumbnails"]["files"]["thumbs/"]["entries"] = 99

    for change, message in (
        (newer_schema, "its database is newer"),
        (newer_section, "its users and profiles are a newer kind"),
        (older_users, "was made before accounts lost their usernames, and can’t be restored here"),
        (unknown_section, "parts this version doesn’t know \\(comments\\)"),
        (newer_plugin, "its Example is newer than this server’s"),
        (checksum, "damaged: metadata.json"),
        (folder, "damaged: thumbs/"),
    ):
        with pytest.raises(BackupError, match=message):
            Backup(_rewrite(path, tmp_path / f"{change.__name__}.zip", change))


def test_a_plugin_this_server_lacks_is_left_out(source, tmp_path):
    def elsewhere(m):
        m["plugins"] = {"trailers": {"version": "1.0", "state": "enabled"}}

    backup = Backup(_rewrite(make_backup(source, tmp_path), tmp_path / "elsewhere.zip", elsewhere))
    assert backup.plugins == {} and backup.plugins_left_out == ["trailers"]


def test_a_backup_without_an_admin_is_refused(source, tmp_path):
    with source.app_context(), write_transaction() as db:
        db.scalar(select(User).where(User.email == "alice@example.com")).role = db.scalar(select(Role).where(Role.name == "user"))
    with pytest.raises(BackupError, match="no admin account"):
        Backup(make_backup(source, tmp_path))


def test_a_password_protects_the_backup(source, target, tmp_path):
    path = make_backup(source, tmp_path, password="correct horse")
    with zipfile.ZipFile(path) as zf:
        assert json.loads(zf.read("backup.json"))["encrypted"] is True
        with pytest.raises(RuntimeError):
            zf.read("users.json")  # encrypted
    with pytest.raises(PasswordNeeded, match="protected with a password"):
        Backup(path)
    with pytest.raises(PasswordNeeded, match="isn’t right"):
        Backup(path, password="wrong")
    done = restore(target, path, password="correct horse")
    assert chips(done["users"])["accounts"] == 2


def test_a_failure_changes_nothing(source, target, tmp_path, monkeypatch):
    from sanjuro.backup import restore as restoring

    before = snapshot(target)
    files = sorted(p.relative_to(target.config["DATA_DIR"]) for p in Path(target.config["DATA_DIR"]).rglob("*") if p.is_file() and p.suffix == ".jpg")

    def broken(backup, ctx):
        raise RuntimeError("the disk is full")

    monkeypatch.setitem(restoring.AFTER_FILES, "watch_history", broken)
    with pytest.raises(RuntimeError, match="disk is full"):
        restore(target, make_backup(source, tmp_path))
    assert snapshot(target) == before
    data = Path(target.config["DATA_DIR"])
    assert sorted(p.relative_to(data) for p in data.rglob("*") if p.is_file() and p.suffix == ".jpg") == files
    assert not (data / "restore-staging").exists()


def test_the_overview_counts_files_here(source, target, tmp_path):
    path = make_backup(source, tmp_path)
    with target.app_context():
        found = Backup(path)
        sections = {s["name"]: s for s in overview(found, get_db())}
        found.close()
    assert sections["metadata"]["holds"] == "3 records · 7 fields · 1 series"
    assert sections["metadata"]["note"] == "2 match files here; 1 has no file here and will be missing files until a scan finds them (for 30 days)"
    assert sections["users"]["holds"] == "2 accounts · 2 profiles"


def test_web_export_upload_and_restore(source, target, tmp_path):
    alice = new_client(source, "alice")
    assert new_client(source, "bob").get("/admin/backup").status_code == 403
    page = alice.get("/admin/backup").data.decode()
    assert "What’s included" in page and 'type="checkbox"' not in page
    assert "The file holds password hashes and API keys" in page and 'name="password"' in page
    started = alice.post("/admin/backup/export", data={"password": "s3cret"})
    assert started.status_code == 302 and "wait=" in started.headers["Location"]
    assert "Backup ready" in alice.get(started.headers["Location"]).data.decode()
    zipped = alice.get("/admin/backup/download")
    assert zipped.status_code == 200 and zipped.headers["Content-Disposition"].startswith("attachment")
    body = zipped.get_data()

    admin = new_client(target, "alice")
    refused = admin.post("/admin/backup/upload", data={"file": (io.BytesIO(b"nope"), "x.json")}, content_type="multipart/form-data")
    assert refused.status_code == 400 and "isn’t a Sanjuro backup" in refused.data.decode()
    uploaded = admin.post("/admin/backup/upload", data={"file": (io.BytesIO(body), "nas.zip")}, content_type="multipart/form-data")
    assert uploaded.status_code == 302
    where = uploaded.headers["Location"]
    token = where.split("/restore/")[1].split("?")[0]
    locked = admin.get(where).data.decode()
    assert "nas.zip has a password" in locked
    wrong = admin.post(f"/admin/backup/restore/{token}/unlock", data={"password": "nope", "name": "nas.zip"})
    assert wrong.status_code == 400 and "That password isn’t right" in wrong.data.decode()
    opened = admin.post(f"/admin/backup/restore/{token}/unlock", data={"password": "s3cret", "name": "nas.zip"})
    assert opened.status_code == 302
    summary = admin.get(opened.headers["Location"]).data.decode()
    assert "nas.zip" in summary and "on localhost" in summary
    assert "3 records · 7 fields · 1 series" in summary and "2 match files here" in summary
    assert "Nothing has changed yet" in summary and "Replace this server’s data" in summary
    waiting = admin.get("/admin/backup").data.decode()
    assert "Not restored yet" in waiting and f"/admin/backup/restore/{token}" in waiting

    unconfirmed = admin.post(f"/admin/backup/restore/{token}", data={"name": "nas.zip"})
    assert unconfirmed.status_code == 302 and "/restore/" in unconfirmed.headers["Location"]
    with target.app_context():
        assert get_db().scalar(select(User.id).where(User.email == "carol@example.com")) is not None
    restored = admin.post(f"/admin/backup/restore/{token}", data={"name": "nas.zip", "confirm": "replace"})
    assert restored.status_code == 302
    run_page = restored.headers["Location"]
    # Everyone was signed out, the person who restored too: they sign in with the backup's account.
    assert admin.get(run_page).status_code == 302
    again = new_client(target, "alice")
    result = again.get(run_page).data.decode()
    assert "Restored" in result and "<b>3</b> records" in result and "download its backup" in result
    with target.app_context():
        db = get_db()
        assert db.scalar(select(Collection.id).where(Collection.title == "Kurosawa")) is not None
        assert db.scalar(select(User.id).where(User.email == "carol@example.com")) is None
        assert db.scalar(select(BackupRun.state).where(BackupRun.kind == "restore")) == "finished"
        backups = Path(target.config["DATA_DIR"]) / "backups"
        assert not list(backups.glob("upload-*"))
        assert len(list(backups.glob("before-restore-*.zip"))) == 1
    # The backup made first holds this server as it was: carol and all.
    safety = again.get("/admin/backup/download/before-restore")
    assert safety.status_code == 200
    with zipfile.ZipFile(io.BytesIO(safety.get_data())) as zf:
        assert "carol" in zf.read("users.json").decode()
    assert "Not restored yet" not in again.get("/admin/backup").data.decode()


def test_pages_wait_while_restoring(source):
    alice = new_client(source, "alice")
    assert alice.get("/").status_code == 200  # what's kept in memory has been read
    with source.app_context():
        run_id = runs.claim("restore", "busy", {"kind": "restore", "steps": []})
    page = alice.get("/")
    assert page.status_code == 503 and "being restored" in page.data.decode() and page.headers["Retry-After"]
    api = source.test_client().get("/api/v1/home")
    assert api.status_code == 503 and api.get_json()["error"] == "restoring"
    assert alice.get(f"/admin/backup/runs/{run_id}").status_code == 200  # its progress page answers
    # However long it takes: its heartbeat can't be written while the tables are replaced.
    with source.app_context(), write_transaction() as db:
        db.get(BackupRun, run_id).heartbeat_at = utcnow() - runs.STALE_AFTER - timedelta(hours=1)
    assert alice.get("/").status_code == 503
    with source.app_context(), write_transaction() as db:
        runs.end(db.get(BackupRun, run_id), "finished")
    assert alice.get("/").status_code == 200


def test_a_long_swap_of_the_tables_is_not_taken_for_dead(source, target, tmp_path, monkeypatch):
    path = tmp_path / "b.zip"
    with source.app_context():
        write_backup(path, data_dir=source.config["DATA_DIR"])
    real, seen = replacing._copy_in, []

    def slow(live, *args):
        with Session(live) as db, db.begin():
            db.scalar(select(BackupRun).where(BackupRun.active == 1)).heartbeat_at = utcnow() - timedelta(minutes=10)
        real(live, *args)
        with Session(live) as db:
            seen.append(db.scalar(select(BackupRun.heartbeat_at).where(BackupRun.active == 1)))

    monkeypatch.setattr(replacing, "_copy_in", slow)
    token = "a" * 32
    with target.app_context():
        (jobs.backups_dir(target) / f"upload-{token}.zip").write_bytes(path.read_bytes())
        run_id = start_restore(target, None, token)
        assert jobs.get_run(run_id).state == "finished"
    assert len(seen) == 1 and seen[0] > utcnow() - timedelta(minutes=1)


@pytest.mark.parametrize("ahead", [timedelta(0), timedelta(hours=1)])  # ahead: the clock was set back since
def test_pages_answer_at_once_after_a_restart_mid_restore(source, ahead):
    alice = new_client(source, "alice")
    with source.app_context(), write_transaction() as db:
        db.add(BackupRun(kind="restore", state="running", active=1, started_at=utcnow(), heartbeat_at=utcnow() + ahead, steps=[]))
        scan = ScanRun(state="running", active=1, heartbeat_at=utcnow(), counts={})
        db.add(scan)
        db.flush()
        scan_id = scan.id
    source.testing = False  # as on a real server
    assert alice.get("/").status_code == 200
    with source.app_context():
        assert get_db().scalar(select(BackupRun.state)) == "interrupted"
        # A `flask` command can be running the scan: it keeps its five minutes.
        assert get_db().get(ScanRun, scan_id).state == "running"


def test_a_backups_password_is_kept_nowhere(source, caplog):
    caplog.set_level("DEBUG")
    with source.app_context():
        run_id = jobs.start_export(source, None, password="open sesame 42")
        assert jobs.get_run(run_id).state == "finished"
        engine().dispose()
    assert "open sesame 42" not in caplog.text
    data = Path(source.config["DATA_DIR"])
    assert not [p for p in data.rglob("*") if p.is_file() and b"open sesame 42" in p.read_bytes()]


def test_restore_waits_for_scans(source, target, tmp_path):
    from werkzeug.datastructures import FileStorage

    path = make_backup(source, tmp_path)
    with target.app_context():
        with open(path, "rb") as f:
            token, found = jobs.save_upload(target, FileStorage(f, "b.zip"), "b.zip")
            found.close()
        with write_transaction() as db:
            db.add(ScanRun(state="running", active=1, counts={}, heartbeat_at=utcnow()))
        with pytest.raises(JobError, match="scan is running"):
            start_restore(target, None, token)


def test_series_and_caption_choices_travel(source, target, tmp_path):
    from sanjuro.plugin_host import lifecycle
    from sanjuro.plugins.captions.models import CaptionSeriesChoice, CaptionVideoChoice

    for app in (source, target):
        with app.app_context():
            lifecycle.install("captions")
    with source.app_context(), write_transaction() as db:
        wire = db.scalar(select(Series).where(Series.title == "The Wire"))
        wire.sort_title, wire.spoken_language = "Wire, The", "en"
        db.add(CaptionSeriesChoice(series_id=wire.id, captions="off"))
        ran = by_path(db, FILES[1])
        ran.spoken_language = "ja"
        db.add(CaptionVideoChoice(video_id=ran.id, captions="en"))
        db.add(CaptionVideoChoice(video_id=by_path(db, FILES[0]).id, captions="off"))
    with target.app_context(), write_transaction() as db:
        db.add(CaptionVideoChoice(video_id=by_path(db, FILES[1]).id, captions="ja"))  # replaced by the backup's
    done = restore(target, make_backup(source, tmp_path))
    assert chips(done["plugin:captions"]) == {"record choices": 2, "series choices": 1}
    with target.app_context():
        db = get_db()
        wire = db.scalar(select(Series).where(Series.title == "The Wire"))
        assert (wire.sort_title, wire.spoken_language, db.get(CaptionSeriesChoice, wire.id).captions) == ("Wire, The", "en", "off")
        ran = by_path(db, FILES[1])
        assert (ran.spoken_language, db.get(CaptionVideoChoice, ran.id).captions) == ("ja", "en")
        ikiru = by_path(db, FILES[0])
        assert db.get(CaptionVideoChoice, ikiru.id).captions == "off"  # a video waiting for its file has its choice too


def test_review_state_travels(source, target, tmp_path):
    from sanjuro.library import review

    with source.app_context(), write_transaction() as db:
        review.clear(db, [by_path(db, FILES[1]).id])
        review.flag(db, by_path(db, FILES[2]), "folder", name="Movies", folder="Movies/")
    with target.app_context(), write_transaction() as db:
        for path in FILES[1:3]:
            review.flag(db, by_path(db, path), "folder", name="Movies", folder="Movies/")
            review.flag(db, by_path(db, path), "changed")
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        ran, pilot = by_path(db, FILES[1]), by_path(db, FILES[2])
        found = review.groups_of(db, [ran.id, pilot.id])
        assert ran.id not in found
        assert [g.kind for g in found[pilot.id]] == ["restored"]  # still to review on the other server too
        assert review.total(db) == 1
        assert by_path(db, FILES[3]).title == "Only here"


def test_rows_follow_the_backups_order(source, target, tmp_path):
    from sanjuro.library import pages
    from sanjuro.models import PageRow

    with source.app_context(), write_transaction() as db:
        kurosawa = db.scalar(select(Collection).where(Collection.title == "Kurosawa"))
        pages.append(db, "movies", collection_id=kurosawa.id)
        db.flush()
        for row in db.scalars(select(PageRow).where(PageRow.page == "movies")):
            if row.kind == "builtin":
                row.position, row.shown = {"recent": (1, True), "other_genres": (2, False)}[row.builtin]
            else:
                row.position = 0
    with target.app_context(), write_transaction() as db:
        mine = db.scalar(select(Collection).where(Collection.title == "Mine only"))
        mine.visibility = "public"
        pages.append(db, "movies", collection_id=mine.id)
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        rows = [(r.label, r.shown) for r in pages.rows_of(get_db(), "movies")]
    assert rows == [("Kurosawa", True), ("Recently added", True), ("Every other genre", False), ("Everything else", True)]


def test_api_keys_travel(source, target, tmp_path):
    from sanjuro.plugins.lookups import client as lookup_client
    from sanjuro.plugins.lookups.models import LookupProvider

    with source.app_context(), write_transaction() as db:
        lookup_client.state(db, "omdb").api_key = "abc123"
    with target.app_context(), write_transaction() as db:
        lookup_client.state(db, "omdb").api_key = "mine"
    restore(target, make_backup(source, tmp_path))  # with Lookups' part
    with target.app_context():
        assert get_db().get(LookupProvider, "omdb").api_key == "abc123"


def test_the_ui_replaced_these_commands(source):
    runner = source.test_cli_runner()
    for args in (["backup", "create", "x.zip"], ["captions", "status"], ["lookups", "status"], ["lookups", "video", "1"]):
        assert runner.invoke(args=args).exit_code != 0


# The restore's approved scans (docs/plans/2026-12-08-17-15-00-full-backup.md, approved 2026-12-08), in the restore
# job only: emptying and filling every replaced table (`replace._copy_in`), and the keyset walk of `media_files`
# below, which is a range of its primary key per batch.
APPROVED_SCANS = {
    "DELETE FROM main.<table>": "emptying a table the backup replaces",
    "INSERT INTO main.<table> SELECT ... FROM staging.<table>": "filling it from the staging library",
    # docs/plans/2026-12-09-18-37-00-subtitle-catalog.md: the backup reads every subtitle row, in primary-key
    # batches, the same walk approved on 2026-11-26.
    "SELECT fingerprint, name FROM subtitle_tracks WHERE fingerprint > :fp OR (fingerprint = :fp AND name > :name) ORDER BY fingerprint, name LIMIT 1000": "exporting the subtitle catalog",
    "SELECT fingerprint FROM subtitle_extracted WHERE fingerprint > :fp ORDER BY fingerprint LIMIT 1000": "exporting which files were extracted",
}


def test_restore_reads_seek(target):
    with target.app_context():
        db = get_db()
        # No ANALYZE: with statistics for one collection, SQLite scans it. On real data these are seeks.
        for sql in (
            # The overview: the backup's fingerprints with a file here.
            "SELECT fingerprint FROM media_files WHERE fingerprint IN ('a', 'b')",
            "SELECT mf.fingerprint, v.id, v.visible FROM media_files mf JOIN videos v ON v.file_id = mf.id WHERE mf.fingerprint IN ('a', 'b')",
            # Attaching the files: a batch of `media_files` by id, and their videos here.
            "SELECT id, path, fingerprint FROM media_files WHERE id > 5 ORDER BY id LIMIT 1000",
            "SELECT file_id, id, visible, added_at, duration_s FROM videos WHERE file_id IN (1, 2)",
            # What's kept through a restore: settings by key, the high-water marks, the newest ids.
            "SELECT key, value FROM settings WHERE key IN ('public_id_key', 'scan_watch')",
            "SELECT * FROM library_stats WHERE id = 1",
            "SELECT max(id) FROM videos",
            "SELECT id FROM users WHERE email = 'x'",
            "SELECT id FROM users WHERE email = 'x'",
            "SELECT id FROM roles WHERE name = 'x'",
            "SELECT id FROM page_rows WHERE page = 'movies' ORDER BY position, id",
            "SELECT name FROM subtitle_tracks WHERE fingerprint = 'a'",
            "SELECT language FROM subtitle_tracks WHERE fingerprint = 'a' AND name = 'en.vtt'",
            "SELECT fingerprint FROM subtitle_extracted WHERE fingerprint = 'a'",
        ):
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (sql, steps)
        for sql in (
            "SELECT fingerprint, name FROM subtitle_tracks WHERE fingerprint > '' OR (fingerprint = '' AND name > '') ORDER BY fingerprint, name LIMIT 1000",
            "SELECT fingerprint FROM subtitle_extracted WHERE fingerprint > '' ORDER BY fingerprint LIMIT 1000",
        ):
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            # Approved in the plan: this walk reads the catalog. It must not sort the rows to do it.
            assert not any("TEMP B-TREE" in s for s in steps), (sql, steps)


def test_a_shown_record_beats_its_leftover_duplicate(target):
    from sanjuro.backup.records import plan_records

    with target.app_context():
        fields = meta.fields_by_key(get_db(), ["genre"])
    records = [
        {"title": "SOCIETY", "kind": "movie", "fingerprints": ["Movies/Ran.mp4"], "shown": False},
        {"title": "Society", "kind": "movie", "fingerprints": ["Movies/Ran.mp4"], "shown": True},
    ]
    plan = plan_records(records, fields)
    assert plan.duplicates == 1 and [record.changes["title"] for record in plan.created] == ["Society"]
    records[0]["shown"] = True
    assert len(plan_records(records, fields).created) == 2  # two shown: both kept


def test_subtitles_travel_by_fingerprint(source, target, tmp_path):
    """Every track goes in the zip, orphans too, with the catalog. A restore replaces the rows and the files of
    the same name, and leaves a file the backup has nothing for on disk."""
    from sanjuro.library import subtitles
    from sanjuro.models import SubtitleTrack

    shown, orphan, local = "a" * 64, "b" * 64, "d" * 64
    french_mtime = 1_700_000_000_000_000_000
    with source.app_context(), write_transaction() as db:
        data = source.config["DATA_DIR"]
        subtitles.add_track(db, data, shown, "en", "WEBVTT\n\nEnglish\n", generated=False, origin="en.srt", source_mtime_ns=french_mtime)
        subtitles.add_track(db, data, shown, "en", "WEBVTT\n\nStream\n", generated=False, origin="2")
        subtitles._mark_extracted(db, shown)
        subtitles.add_track(
            db, data, orphan, "fr", "WEBVTT\n\nFrançais\n", generated=False, origin="fr.srt", source_mtime_ns=french_mtime,
        )
        (Path(data) / "subtitles" / ".partial").write_text("half")
    with target.app_context(), write_transaction() as db:
        data = target.config["DATA_DIR"]
        subtitles.add_track(db, data, shown, "en", "WEBVTT\n\nTheirs\n", generated=False, origin="en.srt")
        subtitles.add_track(db, data, local, "en", "WEBVTT\n\nOnly here\n", generated=False, origin="3")

    path = make_backup(source, tmp_path)
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["sections"]["subtitles"]["version"] == 2
    assert manifest["sections"]["subtitles"]["counts"] == {"tracks": 3, "files": 2}
    assert {n for n in names if n.startswith("subtitles/")} == {
        f"subtitles/{shown}.en.vtt", f"subtitles/{shown}.en.2.vtt", f"subtitles/{orphan}.fr.vtt", "subtitles/catalog.json",
    }
    done = restore(target, path)
    assert chips(done["subtitles"]) == {"tracks": 3}
    data = Path(target.config["DATA_DIR"])
    assert (data / "subtitles" / f"{shown}.en.vtt").read_text() == "WEBVTT\n\nEnglish\n"
    assert (data / "subtitles" / f"{shown}.en.2.vtt").read_text() == "WEBVTT\n\nStream\n"
    assert (data / "subtitles" / f"{orphan}.fr.vtt").read_text() == "WEBVTT\n\nFrançais\n"
    kept = data / "subtitles" / f"{local}.en.vtt"
    assert kept.read_text() == "WEBVTT\n\nOnly here\n"  # a file the backup has nothing for stays on disk
    with target.app_context():
        db = get_db()
        assert subtitles.extracted(db, shown)
        french = db.get(SubtitleTrack, (orphan, "fr.vtt"))
        assert french.source_mtime_ns == french_mtime  # the catalog's mtime, not the zip entry's
        assert db.get(SubtitleTrack, (local, "en.vtt")) is None


def _legacy_subtitles(path, out, bodies):
    """A copy of a backup whose subtitle files are per-video folders, and whose section says version 1."""
    with zipfile.ZipFile(path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        kept = [(info, zf.read(info)) for info in zf.infolist() if not info.filename.startswith("subtitles/")]
    section = manifest["sections"]["subtitles"]
    section["version"] = 1
    section["files"] = {name: meta for name, meta in section["files"].items() if not str(name).startswith("subtitles")}
    section["files"]["subtitles/"] = {"entries": len(bodies), "bytes": sum(len(body) for body in bodies.values())}
    with zipfile.ZipFile(out, "w") as copy:
        for info, body in kept:
            copy.writestr(info.filename if info.filename != "manifest.json" else info, json.dumps(manifest) if info.filename == "manifest.json" else body)
        for name, body in bodies.items():
            copy.writestr(name, body)
    return out


def test_a_version_1_subtitle_backup_is_converted(source, target, tmp_path):
    """Per-video folders are read and stored as flat names. A stream's language comes from the file's probe."""
    from sanjuro.library import subtitles
    from sanjuro.models import MediaFile, SubtitleTrack

    fingerprint = "c" * 64
    with target.app_context(), write_transaction() as db:
        db.add(MediaFile(
            path="stream.mkv", size=1, mtime=0.0, fingerprint=fingerprint, status="ok",
            probe={"subtitle_tracks": [{"codec": "subrip", "language": "eng"}]},
        ))
    legacy = _legacy_subtitles(make_backup(source, tmp_path), tmp_path / "legacy.zip", {
        f"subtitles/{fingerprint}/side/en.srt.vtt": b"WEBVTT\n\nEnglish\n",
        f"subtitles/{fingerprint}/0.vtt": b"WEBVTT\n\nStream\n",
        f"subtitles/{fingerprint}/.extracted": b"",
    })
    done = restore(target, legacy)
    assert chips(done["subtitles"]) == {"tracks": 2}
    data = Path(target.config["DATA_DIR"]) / "subtitles"
    assert (data / f"{fingerprint}.en.vtt").read_text() == "WEBVTT\n\nEnglish\n"
    assert (data / f"{fingerprint}.en.2.vtt").read_text() == "WEBVTT\n\nStream\n"
    with target.app_context():
        db = get_db()
        assert subtitles.extracted(db, fingerprint)
        stream = db.get(SubtitleTrack, (fingerprint, "en.2.vtt"))
        assert stream.origin == "0" and stream.language == "en.2"


def test_lookup_matches_and_settings_travel(source, target, tmp_path):
    from sanjuro.plugins.lookups import config as lookup_config
    from sanjuro.plugins.lookups.models import LookupProvider, SeriesSource, VideoSource

    with source.app_context(), write_transaction() as db:
        ran = by_path(db, "Movies/Ran.mp4")
        db.add(VideoSource(video_id=ran.id, provider="omdb", ref="tt0089881", filled=["description"]))
        pilot = by_path(db, "Shows/Wire/S01E01.mp4")
        db.add(SeriesSource(series_id=pilot.series_id, provider="tvmaze", ref="7"))
        cfg = lookup_config.load(db)
        cfg.enabled = True
        lookup_config.save(db, cfg)
        db.get(LookupProvider, "omdb").daily_budget = 450
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        ran = by_path(db, "Movies/Ran.mp4")
        assert db.get(VideoSource, (ran.id, "omdb")).filled == ["description"]
        pilot = by_path(db, "Shows/Wire/S01E01.mp4")
        assert db.get(SeriesSource, (pilot.series_id, "tvmaze")).ref == "7"
        assert lookup_config.load(db).enabled
        assert db.get(LookupProvider, "omdb").daily_budget == 450
        # The lookups queue is planned again: the records here without a match wait for a lookup; Ran has one.
        queued = set(db.scalars(text("SELECT subject_id FROM queue_jobs WHERE queue = 'lookups.lookups' AND subject_kind = 'video'")))
        assert queued == {by_path(db, path).id for path in (FILES[0], FILES[2], FILES[3])}


def test_intros_and_credits_travel(source, target, tmp_path):
    from sanjuro.plugin_host import lifecycle, state
    from sanjuro.plugins.skips import detect, marks
    from sanjuro.plugins.skips.models import SkipMarks, SkipSeries

    with source.app_context():
        lifecycle.install("skips")
        with write_transaction() as db:
            wire = db.scalar(select(Series).where(Series.title == "The Wire"))
            db.add(SkipSeries(series_id=wire.id, off=True))
            found = detect.Marks(intro_start=0.0, intro_end=30.0, intro_votes=3, credits_start=500.0, credits_source="audio")
            marks.store_found(db, FILES[1], found)
            marks.set_by_hand(db, FILES[2], None, intro=(5.0, 40.0))
    with target.app_context():
        lifecycle.install("skips")
        with write_transaction() as db:
            marks.store_found(db, FILES[3], detect.Marks(intro_start=2.0, intro_end=22.0, intro_votes=2))
    path = make_backup(source, tmp_path)
    with zipfile.ZipFile(path) as z:
        manifest = json.loads(z.read("manifest.json"))
    assert manifest["plugins"]["skips"]["state"] == "enabled"
    assert manifest["plugins"]["skips"]["section"]["counts"] == {"marks": 2, "series_off": 1}
    done = restore(target, path)
    assert chips(done["plugin:skips"])["marks"] == 2
    with target.app_context():
        db = get_db()
        state.refresh(db)
        assert state.enabled("skips")
        wire = db.scalar(select(Series.id).where(Series.title == "The Wire"))
        assert db.get(SkipSeries, wire).off
        hand = db.get(SkipMarks, FILES[2])
        assert (hand.intro_start_s, hand.intro_end_s, hand.intro_source) == (5.0, 40.0, "hand")
        assert db.get(SkipMarks, FILES[1]).intro_start_s == 0.0
        assert db.get(SkipMarks, FILES[3]) is None  # replaced: the backup has none for it


def test_a_plugin_only_in_the_backup_is_installed(source, target, tmp_path):
    from sanjuro.plugin_host import lifecycle, state
    from sanjuro.plugins.skips import detect, marks
    from sanjuro.plugins.skips.models import SkipMarks

    with source.app_context():
        lifecycle.install("skips")
        with write_transaction() as db:
            marks.store_found(db, FILES[1], detect.Marks(intro_start=1.0, intro_end=20.0, intro_votes=2))
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        state.refresh(db)
        assert state.enabled("skips")
        assert db.get(SkipMarks, FILES[1]).intro_end_s == 20.0


def test_a_plugin_not_in_the_backup_is_kept_off_and_empty(source, target, tmp_path):
    from sanjuro.plugin_host import lifecycle, state
    from sanjuro.plugins.skips import detect, marks

    with target.app_context():
        lifecycle.install("skips")
        with write_transaction() as db:
            marks.store_found(db, FILES[3], detect.Marks(intro_start=2.0, intro_end=22.0, intro_votes=2))
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        state.refresh(db)
        assert state.status("skips") == "disabled"
        assert db.scalar(text("SELECT count(*) FROM skip_marks")) == 0


def test_a_plugin_whose_code_is_gone_is_kept_off_and_empty(source, target, tmp_path):
    """What its tables say is about the videos that were here, so they're emptied even though the backup has the
    plugin; only its code could load the backup's part."""
    from sanjuro.plugin_host import lifecycle, state
    from sanjuro.plugins.skips import detect, marks

    from .conftest import code_gone

    for app in (source, target):
        with app.app_context():
            lifecycle.install("skips")
            with write_transaction() as db:
                marks.store_found(db, FILES[3], detect.Marks(intro_start=2.0, intro_end=22.0, intro_votes=2))
    path = make_backup(source, tmp_path)
    with code_gone("skips"):
        assert "plugin:skips" not in restore(target, path)
    with target.app_context():
        db = get_db()
        state.refresh(db)
        assert state.status("skips") == "disabled"
        assert db.scalar(text("SELECT count(*) FROM skip_marks")) == 0
        assert db.scalar(text("SELECT version_num FROM alembic_version_skips")) == "skips_0001"
        lifecycle.enable("skips")


def test_a_plugin_neither_here_nor_in_the_backup_isnt_installed(source, target, tmp_path):
    """A new database starts with Ratings: uninstalled on both sides, a restore doesn't bring it back."""
    from sanjuro.plugin_host import lifecycle, state

    for app in (source, target):
        with app.app_context():
            lifecycle.uninstall("ratings")
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        state.refresh(db)
        assert state.status("ratings") == "available" and state.enabled("lookups")
        assert db.scalar(text("SELECT count(*) FROM sqlite_master WHERE name = 'video_ratings'")) == 0
    assert target.test_client().get("/").status_code in (200, 302)


def test_videos_are_those_of_the_backup(source, target, tmp_path):
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        titles = sorted(get_db().scalars(select(Video.title)))
    assert titles == ["Ikiru", "Only here", "Ran", "The Target"]


def test_profile_ids_follow_the_backup(source, target, tmp_path):
    restore(target, make_backup(source, tmp_path))
    assert profile_id(target, "bob") is not None


def test_a_profiles_preferences_come_back(source, target, tmp_path):
    set_pref(source, profile_id(source, "bob"), "core.subtitle_language", "en")
    set_pref(source, profile_id(source, "bob"), "core.autoplay_next", False)
    path = make_backup(source, tmp_path)
    with zipfile.ZipFile(path) as z:
        users = {u["email"].partition("@")[0]: u for u in json.loads(z.read("users.json"))}
    assert all("username" not in u for u in users.values())
    bob = users["bob"]["profiles"][0]
    assert "autoplay_next" not in bob and "history_paused" not in bob  # only in `prefs` now
    assert bob["prefs"] == {"core.autoplay_next": "false", "core.subtitle_language": '"en"'}
    restore(target, path)
    assert pref(target, profile_id(target, "bob"), "core.subtitle_language") == "en"
    assert pref(target, profile_id(target, "bob"), "core.autoplay_next") is False


def test_files_with_the_same_contents_keep_their_own_details(source, target, tmp_path):
    """Two files alike: each record goes to the file at its path, or with its name, and so does what names it."""
    with source.app_context(), write_transaction() as db:
        twins = [add_video(db, f"Twins/{name}.mp4", name) for name in ("One", "Two")]
        for video in twins:
            video.file.fingerprint = "twin"
        db.flush()
        bobs = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        for video, position in zip(twins, (111, 222)):
            db.add(WatchProgress(profile_id=bobs, video_id=video.id, position_s=position, completed=False, updated_at=utcnow()))
        picks = db.scalar(select(Collection).where(Collection.title == "Bob's picks"))
        for video in reversed(twins):
            collection_store.append_entry(db, picks.id, video_id=video.id, added_by=None)
    with target.app_context(), write_transaction() as db:
        for path in ("Twins/Two.mp4", "Moved/One.mp4"):  # the other way round, and one in another folder
            add_video(db, path, "x").file.fingerprint = "twin"
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        one, two = by_path(db, "Moved/One.mp4"), by_path(db, "Twins/Two.mp4")
        assert (one.title, two.title) == ("One", "Two")
        bobs = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        assert [db.get(WatchProgress, (bobs, v.id)).position_s for v in (one, two)] == [111, 222]
        picks = db.scalar(select(Collection).where(Collection.title == "Bob's picks"))
        items = db.scalars(select(CollectionItem.video_id).where(CollectionItem.collection_id == picks.id).order_by(CollectionItem.position)).all()
        assert items[-2:] == [two.id, one.id]


def test_finished_counts_travel(source, target, tmp_path):
    """How often each video was finished comes back; how often a whole series was is worked out again."""
    last = utcnow().replace(microsecond=0) - timedelta(days=3)
    with source.app_context(), write_transaction() as db:
        bobs = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        for n, times in ((1, 3), (2, 2)):
            video = add_video(db, f"Seen/{n}.mp4", f"Seen {n}", kind="episode", series="Seen twice", season=1, episode=n)
            # The second is being watched again.
            db.add(WatchProgress(profile_id=bobs, video_id=video.id, position_s=60, completed=n == 1, updated_at=utcnow(),
                                 times_finished=times, last_finished_at=last))
    with target.app_context(), write_transaction() as db:
        for n in (1, 2):
            add_video(db, f"Seen/{n}.mp4", "x")
    restore(target, make_backup(source, tmp_path))
    with target.app_context():
        db = get_db()
        bobs = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        videos = [by_path(db, f"Seen/{n}.mp4") for n in (1, 2)]
        rows = [db.get(WatchProgress, (bobs, v.id)) for v in videos]
        assert [(r.times_finished, r.completed, r.last_finished_at) for r in rows] == [(3, True, last), (2, False, last)]
        assert db.get(SeriesResumePoint, (bobs, videos[0].series_id)).times_finished == 2


def test_records_go_to_files_one_each():
    from sanjuro.backup.records import Record, assign

    def record(path, *prints, shown=True):
        return Record(changes={}, fingerprints=list(prints), path=path, size=0, shown=shown, reviewed=None)

    records = [record("a/One.mp4", "x"), record("a/Two.mp4", "x"), record("b/Gone.mp4", "y")]
    files = [(1, "z/Other.mp4", "x", False), (2, "a/Two.mp4", "x", False), (3, "c/One.mp4", "x", False)]
    assert assign(records, files) == {2: 1, 3: 0, 1: 0}  # its path, its name, and another copy gets the first's
    assert assign(records, [(1, "n/1.mp4", "x", True), (2, "n/2.mp4", "x", False)]) == {2: 0, 1: 1}  # files here first
    # Version 1: no paths, and a record can be several files'.
    assert assign([record(None, "x", "y")], [(1, "a", "x", False), (2, "b", "x", False), (3, "c", "y", False)]) == {1: 0, 2: 0, 3: 0}
    assert assign([record(None, "x"), record(None, "x")], [(1, "a", "x", False), (2, "b", "x", False)]) == {1: 0, 2: 1}


def test_a_version_1_metadata_section_is_read(source, target, tmp_path):
    """Records apart from videos: every fingerprint a record had, no paths, and leftovers no video showed."""

    def old(name, data):
        if name == "metadata.json":
            for entry in data["records"]:
                entry["fingerprints"] = [entry.pop("fingerprint"), "older-" + entry["title"]]
                entry.pop("path")
                entry.pop("size")
            data["records"].append({"title": "Leftover", "kind": "movie", "fingerprints": [FILES[1]], "shown": False})
            data["records"].append({"title": "Waiting", "kind": "movie", "fingerprints": ["b-waiting"], "shown": False})
        elif name == "watch_history.json":
            for person in data:
                for entry in person["progress"] + person["my_list"]:
                    entry.pop("path", None)
        elif name == "library_collections.json":
            for entry in data:
                for item in entry["items"]:
                    item.pop("path", None)
        return data

    path = edit_backup(make_backup(source, tmp_path), tmp_path / "old.zip", old)
    done = restore(target, path)
    assert chips(done["metadata"])["duplicates of a shown record, left out"] == 1
    with target.app_context():
        db = get_db()
        assert by_path(db, FILES[1]).title == "Ran" and by_path(db, FILES[1]).visible
        hidden = {v.title: v for v in db.scalars(select(Video).where(Video.visible.is_(False)))}
        assert set(hidden) == {"Ikiru", "Waiting"}
        # Its current fingerprint is the one its still was stored under.
        assert hidden["Ikiru"].file.fingerprint == FILES[0] and hidden["Ikiru"].file.path.startswith(".missing/")
        kurosawa = db.scalar(select(Collection.id).where(Collection.title == "Kurosawa"))
        items = db.scalars(select(CollectionItem.video_id).where(CollectionItem.collection_id == kurosawa).order_by(CollectionItem.position)).all()
        assert items[:2] == [by_path(db, FILES[1]).id, hidden["Ikiru"].id]
        db.rollback()
        with write_transaction() as db:
            assert_counters_match_recount(db)
