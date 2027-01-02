"""The background framework: threads, services and children (`sanjuro/background.py`)."""

import errno
import logging
import re
import sys
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from sanjuro import background, channel, update_checks, updating
from sanjuro.db import after_commit, engine, get_db, write_transaction
from sanjuro.models import utcnow
from sanjuro.plugin_host import directory, lifecycle
from sanjuro.settings import get_setting, set_setting

from .conftest import new_client, signup, until


def test_only_the_framework_starts_threads():
    # Threads started elsewhere have no app context and die silently on their first error: start them with
    # `background.start_thread`.
    root = Path(background.__file__).parent
    found = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if path.name != "background.py" and re.search(r"\bThread\(", path.read_text())
    ]
    assert found == []


def test_a_thread_has_the_app_context_and_its_errors_are_logged(app, caplog):
    seen = threading.Event()

    def touch():
        get_db()
        seen.set()
        raise ValueError("boom")

    background.start_thread(app, "test-thread", touch).join(5)
    assert seen.is_set()
    assert "Background thread test-thread failed" in caplog.text


def test_a_childs_lines_are_written_from_the_callers_thread(app, monkeypatch):
    # The reader threads used to write progress themselves, without an app context: it failed on the first line
    # (and stopped draining the child's output), so the caption queue showed 0% all the way through.

    def write(line):
        with write_transaction() as db:
            set_setting(db, "test_progress", line.split()[1])

    monkeypatch.setattr(background, "POLL_S", 0.05)
    child = "import sys; print('heard 12.5'); print('progress 300.0', flush=True); print('oops', file=sys.stderr)"
    with app.app_context():
        lines = background.run_child(
            [sys.executable, "-c", child], lambda: False, write
        )
        assert lines == ["heard 12.5", "progress 300.0"]
        assert get_setting(get_db(), "test_progress", None) == "300.0"
        with pytest.raises(RuntimeError, match="boom"):
            background.run_child([sys.executable, "-c", "import sys; sys.exit('boom')"], lambda: False, lambda line: None)


def test_a_child_is_stopped_when_asked(app, monkeypatch):
    monkeypatch.setattr(background, "POLL_S", 0.05)
    with app.app_context():
        assert background.run_child([sys.executable, "-c", "import time; time.sleep(30)"], lambda: True, lambda line: None) is None


def test_a_service_steps_on_after_an_error(make_app, monkeypatch):
    app = make_app()
    app.config["NIGHTLY"] = True
    turns, done, again = [], threading.Event(), threading.Event()

    def step(app):
        turns.append(sum(1 for t in turns if t != "setup") + 1)
        if turns[-1] == 1:
            raise ValueError("first turn fails")
        if turns[-1] == 2:
            done.set()
        else:
            again.set()
        return 3600

    service = background.Service("test-service", step, start_delay_s=0, error_wait_s=0.01, setup=lambda app: turns.append("setup"))
    background.serve(app, [service])
    signup(app.test_client(), "alice")
    assert done.wait(5)
    assert turns[:3] == ["setup", 1, 2]
    # It waits an hour, unless woken.
    background.wake("test-service")
    assert again.wait(5)


def _turns_of(app, monkeypatch, step, setup=None):
    """A service whose turns are taken when asked: `turn()` has it take the next one, and waits until it has."""
    took = threading.Semaphore(0)

    def counted(app):
        try:
            step(app)
        finally:
            took.release()
        return 3600

    monkeypatch.setattr(background, "_wakes", {})
    service = background.Service("test-service", counted, start_delay_s=0, setup=setup)
    background.start_thread(app, service.name, background._loop(app, service))

    def turn(first=False):
        if not first:
            background._wakes[service.name].set()
        assert took.acquire(timeout=5)

    turn(first=True)
    return turn


def test_a_full_disk_is_logged_once_and_the_work_goes_on_after_it(app, monkeypatch, caplog):
    """A server that starts on a full disk can't do a service's `setup`. It's tried until there's space, and done again
    when the disk was full during a turn, which may have left a queue's job as running."""
    full = OperationalError("UPDATE", {}, Exception("database or disk is full"))
    setups = [full, full]
    steps = [None, OSError(errno.ENOSPC, "No space left on device"), full, None, ValueError("boom"), full]
    done = []
    finished = threading.Event()

    def setup(_app):
        done.append("setup")
        if setups:
            raise setups.pop(0)

    def step(_app):
        if not steps:
            finished.set()
            return 3600
        done.append("step")
        if (error := steps.pop(0)) is not None:
            raise error
        return 0

    service = background.Service("test-full", step, start_delay_s=0, error_wait_s=0, setup=setup)
    monkeypatch.setattr(background, "_wakes", {})
    background.start_thread(app, service.name, background._loop(app, service))
    assert finished.wait(5)
    assert " ".join(done) == "setup setup setup step step setup step setup step step step setup"
    # Once each time it got full, in a line of its own. Any other error is logged whole.
    said = [r for r in caplog.records if r.getMessage().startswith("test-full has to wait")]
    assert len(said) == 3 and not any(r.exc_info for r in said)
    assert [r.exc_info[1].args for r in caplog.records if r.getMessage() == "test-full failed"] == [("boom",)]


def test_the_log_file_says_nothing_of_a_full_disk(tmp_path, monkeypatch, capsys):
    handler = background.LogFile(tmp_path / "background.log", maxBytes=1000)
    record = logging.LogRecord("x", logging.INFO, "x", 1, "a line", None, None)

    def fail(code):
        def roll(_record):
            raise OSError(code, "it failed")

        monkeypatch.setattr(handler, "shouldRollover", roll)
        handler.emit(record)
        return capsys.readouterr().err

    assert fail(errno.ENOSPC) == "" and "it failed" in fail(errno.EIO)
    handler.close()


def _all_copied_back(app):
    """Whether what's written goes into the database itself, and doesn't pile up in the log beside it (`-wal`): SQLite
    copies nothing that's newer than the oldest read still open."""
    with app.app_context():
        with write_transaction() as db:
            set_setting(db, "test_written", "yes")
        with engine().connect() as conn:
            _busy, logged, copied = conn.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)").one()
    return copied == logged


def test_a_services_reads_end_with_its_turn(app, monkeypatch):
    seen = []

    def read(_app):
        seen.append(get_setting(get_db(), "test_setting", "before"))

    turn = _turns_of(app, monkeypatch, read, setup=read)
    until(lambda: _all_copied_back(app))
    with app.app_context(), write_transaction() as db:
        set_setting(db, "test_setting", "after")
    turn()
    assert seen == ["before", "before", "after"]
    until(lambda: _all_copied_back(app))


def test_a_services_read_ends_when_its_turn_fails(app, monkeypatch):
    def fail(_app):
        get_setting(get_db(), "test_setting", None)
        raise ValueError("boom")

    _turns_of(app, monkeypatch, fail)
    until(lambda: _all_copied_back(app))


@pytest.mark.parametrize("checks", [directory, update_checks], ids=["plugins", "sanjuro"])
def test_turning_a_daily_check_off_ends_it(app, monkeypatch, checks):
    asked = []
    monkeypatch.setattr(checks, "wait_s", lambda: 0)
    monkeypatch.setattr(directory.state, "names", lambda: ["example"])
    monkeypatch.setattr(directory, "refresh", lambda: asked.append(1))
    monkeypatch.setattr(updating, "installed", lambda: "0.2.0")
    monkeypatch.setattr(updating, "check", lambda: asked.append(1))
    turn = _turns_of(app, monkeypatch, checks.step)
    assert len(asked) == 1
    with app.app_context(), write_transaction() as db:
        checks.set_automatic(db, False)
    turn()
    assert len(asked) == 1


def test_a_wake_waits_for_the_commit(app, monkeypatch):
    # An event handler queues work and wakes its service in one write: woken before the commit, it would find
    # nothing and sleep again.
    event = threading.Event()
    monkeypatch.setitem(background._wakes, "test-service", event)
    with app.app_context():
        with write_transaction():
            background.wake("test-service")
            assert not event.is_set()
        assert event.is_set()
        event.clear()
        with pytest.raises(ValueError), write_transaction():
            background.wake("test-service")
            raise ValueError
        assert not event.is_set()  # rolled back: nothing to wake for
        background.wake("test-service")
        assert event.is_set()


def test_what_waits_for_a_commit_is_its_own_threads(app):
    called = []
    with app.app_context(), write_transaction():
        background.start_thread(app, "other", lambda: after_commit(lambda: called.append("other"))).join(5)
        after_commit(lambda: called.append("here"))
        assert called == ["other"]
    assert called == ["other", "here"]


def test_a_failure_after_the_commit_does_not_look_like_a_failed_write(app, caplog):
    called = []

    def broken():
        raise ValueError("boom")

    with app.app_context():
        with write_transaction() as db:
            set_setting(db, "test_saved", "yes")
            after_commit(broken)
            after_commit(lambda: called.append("next"))
        assert called == ["next"] and get_setting(get_db(), "test_saved", None) == "yes"
    assert "Failed after a commit" in caplog.text and "boom" in caplog.text


def test_only_plain_values_go_to_background_work():
    with pytest.raises(TypeError):
        channel.tell("wake", name=lambda: None)


def _turn(monkeypatch, name, ago, **service):
    turn = background.Turn(background.Service(name, None, **service), utcnow() - ago)
    monkeypatch.setitem(background._turns, name, turn)
    return turn


def test_a_service_that_gets_no_further_is_logged_once(app, monkeypatch, caplog):
    _turn(monkeypatch, "fine", timedelta(minutes=29))
    looping = _turn(monkeypatch, "looping", timedelta(minutes=31), label="Looping")
    with app.app_context():
        assert [(s.label, s.since) for s in background.stuck()] == [("Looping", looping.since)]
        background._log_stuck(app)
        background._log_stuck(app)
        assert caplog.text.count("may be stuck") == 1 and "looping" in caplog.text


def test_only_getting_further_counts_as_still_working(app, monkeypatch):
    now = [utcnow()]
    monkeypatch.setattr(background, "utcnow", lambda: now[0])
    turn = background.Turn(background.Service("long", None), now[0])
    monkeypatch.setitem(background._turns, "long", turn)
    monkeypatch.setattr(background._thread, "turn", turn, raising=False)
    with app.app_context():
        # Slow but honest: a part every 20 minutes, for hours.
        for part in range(12):
            now[0] += timedelta(minutes=20)
            assert background.stuck() == []
            background.still_working(("built", part))
        # Round and round the same parts: busy, but stuck.
        for part in (3, 4, 3, 4):
            now[0] += timedelta(minutes=10)
            background.still_working(("built", part))
        assert len(background.stuck()) == 1


def test_still_working_is_about_the_services_own_turn(make_app):
    app = make_app()
    app.config["NIGHTLY"] = True  # now, so that the real services don't start too and take turns during later tests
    background.still_working("nowhere")  # outside a turn: nothing happens
    seen, done = [], threading.Event()

    def step(app):
        background.still_working(("part", 1))
        seen.append(set(background._turns["test-turn"].seen))
        if len(seen) == 2:
            done.set()
        return 0 if len(seen) < 2 else 3600

    background.serve(app, [background.Service("test-turn", step, start_delay_s=0)])
    signup(app.test_client(), "alice")
    assert done.wait(5)
    assert seen == [{("part", 1)}, {("part", 1)}]  # each turn starts afresh


def test_manage_shows_a_stuck_service(app, monkeypatch):
    signup(app.test_client(), "alice")  # the first account is the admin
    client = new_client(app, "alice")
    with app.app_context():
        lifecycle.install("example")
    assert "may be stuck" not in client.get("/admin/plugins").data.decode().lower()
    _turn(monkeypatch, "example:fetching", timedelta(hours=3), label="fetching", owner="example")
    _turn(monkeypatch, "queue:example.notes", timedelta(hours=1), label="Looking up", owner="example")
    _turn(monkeypatch, "featured-schedule", timedelta(hours=2), label="Featured picks")
    page = client.get("/admin/plugins").data.decode()
    row = page[page.index('id="pl-example"'):].split("</li>")[0]
    assert "<b>fetching</b> may be stuck" in row and "<b>Looking up</b> may be stuck" in row
    assert "<b>Featured picks</b> may be stuck" in page
