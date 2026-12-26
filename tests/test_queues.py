"""Background queues (`sanjuro.queues`): the jobs every queue keeps in `queue_jobs`, ranks, tiers and fading, what
`process` returns, stopping and checkpoints, heavy slots taking turns, `ready` and look-ahead, walks, pausing,
uninstalling, the core forgetting what's deleted, the pages, and the query plans. The example plugin
(`tests/plugins/example`) has a queue, `example.notes`."""

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import delete, select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.models import QueueJob, Video, utcnow
from sanjuro.plugin_host import access, lifecycle, problems
from sanjuro.plugin_host.context import context
from sanjuro.queues import BAND, Done, Failed, Gone, Hold, Item, Later, Stopped, registry, runner, slots, store

from .conftest import new_client, signup
from .plugins import example

KEY = "example.notes"


@pytest.fixture
def site(make_app):
    app = make_app()
    signup(app.test_client(), "alice")
    app.alice = new_client(app, "alice")
    with app.app_context():
        lifecycle.install("example")
    example.BEHAVIOUR.clear()
    slots.reset()
    yield app
    example.BEHAVIOUR.clear()
    slots.reset()


def _videos(app, *titles):
    from .library_helpers import add_video

    with app.app_context(), write_transaction() as db:
        return [add_video(db, f"/m/{t}.mp4", t).id for t in titles]


def _queue(app):
    return context("example").queue("notes")


def _enqueue(app, items, **kwargs):
    with app.app_context(), context("example").write() as db:
        return _queue(app).enqueue(db, items, **kwargs)


def _order(app):
    with app.app_context():
        return [j.subject for j in store.page(get_db(), KEY)]


def _status(app):
    with app.app_context():
        return store.status(get_db(), KEY)


def _turn(app):
    with app.app_context():
        return runner.turn(app, KEY)


# Ranks


def test_reasons_order_the_queue_and_a_signal_only_moves_a_job_up(site):
    a, b, c = _videos(site, "A", "B", "C")
    assert _enqueue(site, [(a, "library"), (b, "new")]) == 2
    assert _order(site) == [b, a]
    _enqueue(site, [Item(c, "watching")])
    assert _order(site) == [c, b, a]
    # A worse reason doesn't move it down; a better one moves it up.
    assert _enqueue(site, [(c, "library")]) == 0
    _enqueue(site, [(a, "watching")])
    assert _order(site) == [c, a, b]
    s = _status(site)
    assert s.queued == 3 and s.held == 0


def test_moved_goes_before_the_head_and_stays_there(site):
    a, b, c = _videos(site, "A", "B", "C")
    _enqueue(site, [(a, "watching"), (b, "new"), (c, "library")])
    with site.app_context(), write_transaction() as db:
        job = store.jobs_for(db, KEY, "video", [c])[(c, 0)]
        assert store.to_front(db, KEY, job.id, None)
    assert _order(site) == [c, a, b]
    _enqueue(site, [(c, "watching")])
    with site.app_context():
        assert store.jobs_for(get_db(), KEY, "video", [c])[(c, 0)].reason == "moved"


def test_a_later_tier_waits_for_every_job_of_the_first(site):
    a, b = _videos(site, "A", "B")
    _enqueue(site, [Item(a, "watching", tier=1), Item(b, "library")])
    assert _order(site) == [b, a]
    # A signal moves it up within its tier; `retier` moves it across.
    _enqueue(site, [Item(a, "watching")])
    assert _order(site) == [b, a]
    with site.app_context(), context("example").write() as db:
        _queue(site).retier(db, {a: 0})
    assert _order(site) == [a, b]


def test_stale_reasons_fade(site):
    a, b = _videos(site, "A", "B")
    old = utcnow() - timedelta(days=40)
    _enqueue(site, [(a, "watching")], now=old)
    _enqueue(site, [(b, "watching")])
    with site.app_context(), write_transaction() as db:
        store.fade(db, registry.get(KEY))
    with site.app_context():
        jobs = store.jobs_for(get_db(), KEY, "video", [a, b])
    assert jobs[(a, 0)].reason == "library" and jobs[(b, 0)].reason == "watching"
    assert int(jobs[(a, 0)].rank // BAND) == 3


def test_finished_jobs_come_back_only_when_asked(site):
    (a,) = _videos(site, "A")
    _enqueue(site, [(a, "new")])
    _turn(site)
    assert _enqueue(site, [(a, "new")]) == 0
    assert _enqueue(site, [(a, "new")], again=True) == 1
    assert _status(site).queued == 1


# Running


def test_a_turn_runs_the_head_and_records_it(site):
    a, b = _videos(site, "A", "B")
    _enqueue(site, [(a, "new"), (b, "library")])
    assert _turn(site) == 0
    with site.app_context():
        done = store.finished(get_db(), KEY)
        assert [(j.subject, j.outcome, j.result) for j in done] == [(a, "done", {"noted": True})]
        assert get_db().execute(text("SELECT text FROM example_notes WHERE video_id = :v"), {"v": a}).scalar() == "processed for new"
    s = _status(site)
    assert s.queued == 1 and s.state == "working"
    _turn(site)
    _turn(site)
    assert _status(site).state == "empty"


def test_what_process_returns_is_applied(site):
    a, b, c, d, e = _videos(site, "A", "B", "C", "D", "E")
    later = utcnow() + timedelta(hours=1)
    example.BEHAVIOUR.update({
        a: lambda ctx, job, run: Failed("the network"),
        b: lambda ctx, job, run: Later(later, "resting"),
        c: lambda ctx, job, run: Hold({"choices": [1, 2]}, "two close matches"),
        d: lambda ctx, job, run: Gone("deleted"),
        e: lambda ctx, job, run: Done("not_needed", "already has one"),
    })  # fmt: skip
    _enqueue(site, [(v, "new") for v in (a, b, c, d, e)])
    for _ in range(5):
        _turn(site)
    with site.app_context():
        jobs = store.jobs_for(get_db(), KEY, "video", [a, b, c, d, e])
    # Failed once of two attempts: queued again after the backoff, then it's B's turn (resting) and the rest.
    assert jobs[(a, 0)].state == "queued" and jobs[(a, 0)].attempts == 1 and jobs[(a, 0)].retry_at is not None
    assert jobs[(b, 0)].state == "queued" and jobs[(b, 0)].retry_at == later
    assert jobs[(c, 0)].state == "held" and jobs[(c, 0)].data == {"choices": [1, 2]}
    assert (jobs[(d, 0)].state, jobs[(d, 0)].outcome) == ("finished", "gone")
    assert (jobs[(e, 0)].outcome, jobs[(e, 0)].detail) == ("not_needed", "already has one")
    s = _status(site)
    assert (s.queued, s.held) == (2, 1)
    # Nothing can run until the retry times: resting.
    _turn(site)
    assert _status(site).state == "resting"
    # The second failure finishes it.
    with site.app_context(), write_transaction() as db:
        db.execute(QueueJob.__table__.update().where(QueueJob.subject_id == a).values(retry_at=None))
    _turn(site)
    with site.app_context():
        assert store.jobs_for(get_db(), KEY, "video", [a])[(a, 0)].outcome == "failed"


def test_an_exception_fails_the_job_and_is_shown_on_manage(site):
    (a,) = _videos(site, "A")

    def broken(ctx, job, run):
        raise RuntimeError("boom")

    example.BEHAVIOUR[a] = broken
    _enqueue(site, [(a, "new")])
    _turn(site)
    with site.app_context():
        assert store.jobs_for(get_db(), KEY, "video", [a])[(a, 0)].attempts == 1
    assert problems.last("example").what == "failed in the background"


def _fails(ctx, job, run):
    return Failed("the file is missing")


def _due(app, video_id, **values):
    """Let a job that waits to be tried again run now."""
    with app.app_context(), write_transaction() as db:
        db.execute(QueueJob.__table__.update().where(QueueJob.subject_id == video_id).values(**(values or {"retry_at": None})))


def _job(app, video_id):
    with app.app_context():
        return store.jobs_for(get_db(), KEY, "video", [video_id])[(video_id, 0)]


def _fail_for_good(app, *ids):
    """Fail these jobs twice: all the example queue's attempts."""
    for video_id in ids:
        example.BEHAVIOUR[video_id] = _fails
        _enqueue(app, [(video_id, "new")])
        _turn(app)
        _due(app, video_id)
        _turn(app)
        assert _job(app, video_id).outcome == "failed"


def test_every_queue_tries_a_failed_job_again(make_app):
    from sanjuro.plugins.captions import QUEUE as captions
    from sanjuro.plugins.lookups import QUEUE as lookups
    from sanjuro.plugins.previews import QUEUE as previews
    from sanjuro.plugins.ratings import QUEUE as similar
    from sanjuro.plugins.skips import QUEUE as skips

    for spec in (captions, previews, similar, skips):
        assert (spec.attempts, spec.backoff_s, spec.retry_failed_days) == (3, (3600, 86400), 14), spec.label
    assert (lookups.attempts, lookups.backoff_s) == (3, (600, 1200))


def test_a_job_that_fails_once_waits_then_succeeds_and_holds_nothing_up(site, monkeypatch):
    a, b = _videos(site, "A", "B")
    bound = registry.get(KEY)
    spec = replace(bound.spec, attempts=3, backoff_s=(3600, 86400))
    monkeypatch.setattr(registry, "get", lambda key: replace(bound, spec=spec) if key == KEY else None)
    example.BEHAVIOUR[a] = _fails
    _enqueue(site, [(a, "new"), (b, "library")])
    _turn(site)
    job = _job(site, a)
    assert (job.state, job.attempts, job.detail) == ("queued", 1, "the file is missing")
    assert timedelta(minutes=59) < job.retry_at - utcnow() <= timedelta(hours=1)
    _turn(site)
    assert _job(site, b).outcome == "done"
    _due(site, a)
    _turn(site)
    assert timedelta(hours=23) < _job(site, a).retry_at - utcnow() <= timedelta(days=1)
    del example.BEHAVIOUR[a]
    _due(site, a)
    _turn(site)
    assert _job(site, a).outcome == "done"


def test_many_failures_rest_the_queue_until_the_first_is_due(site, monkeypatch):
    monkeypatch.setattr(store, "LOOKAHEAD", 3)
    ids = _videos(site, "A", "B", "C", "D")
    for video_id in ids:
        example.BEHAVIOUR[video_id] = _fails
    _enqueue(site, [(i, "library") for i in ids])
    for _ in range(4):
        _turn(site)
    # The first three wait to be tried again, so the fourth wasn't: what's wrong may be wrong for all of them.
    assert [_job(site, i).attempts for i in ids] == [1, 1, 1, 0]
    assert _status(site).state == "resting"
    assert "What failed is tried again" in site.alice.get("/plugins/example/queue/notes/live").get_data(as_text=True)
    _due(site, ids[0])
    _turn(site)
    assert _job(site, ids[0]).outcome == "failed"
    _turn(site)
    assert _job(site, ids[3]).attempts == 1


def test_a_failed_job_is_queued_again_after_two_weeks(site):
    a, b, c = _videos(site, "A", "B", "C")
    _fail_for_good(site, a, b)
    _enqueue(site, [(c, "new")])
    _turn(site)
    _due(site, a, finished_at=utcnow() - timedelta(days=15))
    _due(site, b, finished_at=utcnow() - timedelta(days=13))
    _due(site, c, finished_at=utcnow() - timedelta(days=29))
    with site.app_context():
        with write_transaction() as db:
            store.set_state(db, KEY, daily_on=None)
        runner._daily(registry.get(KEY), utcnow())
    job = _job(site, a)
    assert (job.state, job.attempts, job.outcome, job.detail, job.finished_at) == ("queued", 0, None, None, None)
    assert _job(site, b).outcome == "failed" and _job(site, c).outcome == "done"
    assert _status(site).queued == 1
    del example.BEHAVIOUR[a]
    _turn(site)
    assert _job(site, a).outcome == "done"


def test_a_stopped_job_goes_back_with_its_checkpoint(site):
    a, b = _videos(site, "A", "B")

    def stops(ctx, job, run):
        run.progress(30, 100, force=True)
        run.checkpoint({"at": 30})
        return Stopped()

    example.BEHAVIOUR[a] = stops
    _enqueue(site, [(a, "new"), (b, "library")])
    _turn(site)
    with site.app_context():
        job = store.jobs_for(get_db(), KEY, "video", [a])[(a, 0)]
    assert (job.state, job.checkpoint, job.done, job.of) == ("queued", {"at": 30}, 30, 100)
    assert _order(site) == [a, b]
    seen = {}

    def resumes(ctx, job, run):
        seen["checkpoint"] = job.checkpoint
        return Done()

    example.BEHAVIOUR[a] = resumes
    _turn(site)
    assert seen["checkpoint"] == {"at": 30}


def test_should_stop_when_paused_and_a_job_taken_out_is_left_alone(site, monkeypatch):
    a, b = _videos(site, "A", "B")
    monkeypatch.setattr(runner, "RECHECK_S", 0)

    def pauses(ctx, job, run):
        assert not run.should_stop()
        with access.scope(None), write_transaction() as db:
            store.set_paused(db, KEY, {"by": 1, "name": "alice", "at": utcnow().isoformat()})
        return Stopped() if run.should_stop() else Done()

    def forgotten(ctx, job, run):
        with ctx.write() as db:
            ctx.queue("notes").forget(db, [job.subject])
            assert not run.still_running(db)
        return Done()

    example.BEHAVIOUR.update({a: pauses, b: forgotten})
    _enqueue(site, [(a, "new"), (b, "library")])
    _turn(site)
    assert _order(site) == [a, b]
    assert _turn(site) == runner.WAIT_S and _status(site).state == "paused"
    with site.app_context(), write_transaction() as db:
        store.set_paused(db, KEY, None)
        store.forget(db, KEY, "video", [a])
    _turn(site)
    with site.app_context():
        assert store.jobs_for(get_db(), KEY, "video", [b]) == {}
    assert _status(site).queued == 0


def test_running_jobs_go_back_when_the_server_starts(site):
    (a,) = _videos(site, "A")
    _enqueue(site, [(a, "new")])
    with site.app_context(), write_transaction() as db:
        store.claim(db, registry.get(KEY), utcnow())
    with site.app_context():
        runner._setup(KEY)(site)
    assert _order(site) == [a]


def test_heavy_queues_take_turns():
    slots.reset()
    assert slots.acquire("a.one", 1)
    assert not slots.acquire("b.two", 1)
    slots.release("a.one")
    # B waited: A can't take the slot back before B has had its turn.
    assert not slots.acquire("a.one", 1)
    assert slots.acquire("b.two", 1)
    slots.release("b.two")
    assert slots.acquire("a.one", 1)
    assert slots.acquire("b.two", 2)
    slots.reset()


def test_a_heavy_queue_waits_for_its_slot(site, monkeypatch):
    (a,) = _videos(site, "A")
    bound = registry.get(KEY)
    monkeypatch.setattr(registry, "get", lambda key: replace(bound, spec=replace(bound.spec, heavy=True)) if key == KEY else None)
    _enqueue(site, [(a, "new")])
    assert slots.acquire("other.queue", 1)
    assert _turn(site) == runner.SLOT_S
    assert _status(site).state == "waiting" and _status(site).waiting_for == "other.queue"
    slots.release("other.queue")
    _turn(site)
    assert _status(site).queued == 0


def test_ready_holds_jobs_back_within_the_lookahead(site, monkeypatch):
    a, b, c = _videos(site, "A", "B", "C")
    bound = registry.get(KEY)
    until = utcnow() + timedelta(minutes=5)

    def ready(ctx, db, jobs):
        return {j.id: (until if j.subject == a else False) for j in jobs if j.subject in (a, b)}

    spec = replace(bound.spec, ready=ready, lookahead=3)
    monkeypatch.setattr(registry, "get", lambda key: replace(bound, spec=spec) if key == KEY else None)
    _enqueue(site, [(a, "watching"), (b, "new"), (c, "library")])
    _turn(site)
    assert _order(site) == [a, b]
    _turn(site)
    assert _status(site).state == "resting"


# Walks


def test_a_walk_queues_in_batches_only_when_asked(site):
    videos = _videos(site, "A", "B", "C", "D", "E")
    _turn(site)
    assert _order(site) == []
    with site.app_context(), context("example").write() as db:
        _queue(site).restart_walk(db, "library")
    with site.app_context():
        from sanjuro.queues import walks

        bound = registry.get(KEY)
        # Two batches of two a turn.
        walks.turn(bound, runner.local_now())
        assert len(store.page(get_db(), KEY)) == 4
        walks.turn(bound, runner.local_now())
        get_db().rollback()
        assert sorted(j.subject for j in store.page(get_db(), KEY)) == sorted(videos)
        assert not walks.state(get_db(), KEY, bound.spec.walks[0])[0]


def test_a_walk_needs_an_approved_scan(site):
    from sanjuro.plugin_host import _check_queues
    from sanjuro.plugin_host import registry as plugins

    plugin = plugins.available()["example"]
    bad = replace(plugin, scans=())
    with pytest.raises(RuntimeError, match="approved Scan"):
        _check_queues(bad)


# The core's part


def test_deleting_a_video_takes_its_jobs_out_of_every_queue(site):
    a, b = _videos(site, "A", "B")
    _enqueue(site, [(a, "new"), (b, "new")])
    with site.app_context(), write_transaction() as db:
        db.execute(delete(Video).where(Video.id == a))
    assert _order(site) == [b]
    assert _status(site).queued == 1


def test_uninstalling_deletes_the_queue(site):
    (a,) = _videos(site, "A")
    _enqueue(site, [(a, "new")])
    with site.app_context():
        lifecycle.uninstall("example")
        assert get_db().scalar(select(QueueJob.id)) is None
    with site.app_context():
        lifecycle.install("example")
        assert store.status(get_db(), KEY).queued == 0


def test_a_restore_keeps_the_heavy_setting():
    from sanjuro.backup.replace import KEPT_SETTINGS

    assert slots.SETTING in KEPT_SETTINGS


# Pages


def test_the_queue_page_and_its_actions(site):
    a, b, c = _videos(site, "A", "B", "C")
    _enqueue(site, [(a, "new"), (b, "library"), (c, "library")])
    _turn(site)
    client = site.alice
    page = client.get("/plugins/example/queue").get_data(as_text=True)
    assert "Notes" in page and "Up next" in page and "Recently finished" in page
    assert "Someone" not in page and "New" not in page.split("Up next", 1)[1].split("Recently", 1)[0]
    assert page.index(">B<") < page.index(">C<")
    with site.app_context():
        job_c = store.jobs_for(get_db(), KEY, "video", [c])[(c, 0)]
        job_a = store.jobs_for(get_db(), KEY, "video", [a])[(a, 0)]
    assert client.post(f"/plugins/example/queue/notes/jobs/{job_c.id}/front", headers={"X-Requested-With": "fetch"}).status_code == 204
    assert _order(site) == [c, b]
    assert client.post("/plugins/example/queue/notes/pause").status_code == 302
    assert _status(site).paused["name"] == "alice"
    assert "Paused" in client.get("/plugins/example/queue/notes/live").get_data(as_text=True)
    client.post("/plugins/example/queue/notes/resume")
    assert _status(site).paused is None
    client.post(f"/plugins/example/queue/notes/jobs/{job_a.id}/again")
    assert _order(site) == [a, c, b]
    # The plugin's address opens it from its sidebar item; off, it's gone.
    with site.app_context():
        lifecycle.disable("example")
    assert client.get("/plugins/example/queue").status_code == 404


def test_failed_jobs_stay_in_sight(site, monkeypatch):
    a, b = _videos(site, "A", "B")
    client = site.alice

    def page(path="/plugins/example/queue"):
        return client.get(path).get_data(as_text=True)

    _enqueue(site, [(b, "new")])
    _turn(site)
    _turn(site)
    assert 'id="failed"' not in page() and "Everything queued is done" in page() and " failed" not in page("/admin/plugins")
    example.BEHAVIOUR[a] = _fails
    _enqueue(site, [(a, "new")])
    _turn(site)
    waiting = page().split("Up next", 1)[1]
    assert "failed: the file is missing · tries again " in waiting and 'id="failed"' not in waiting
    _due(site, a)
    _turn(site)
    _turn(site)
    shown = page()
    assert "Nothing left to do" in shown and "1 failed" in shown and "Everything queued is done" not in shown
    section = shown.split('id="failed"', 1)[1].split("</section>", 1)[0]
    recent = shown.split("Recently finished", 1)[1].split("</section>", 1)[0]
    assert ">B<" in recent and ">A<" not in recent
    assert ">A<" in section and "the file is missing" in section and "queued again 20" in section and ">B<" not in section
    assert "1 failed" in page("/admin/plugins")
    # Run again takes it out of the list.
    del example.BEHAVIOUR[a]
    client.post(f"/plugins/example/queue/notes/jobs/{_job(site, a).id}/again")
    assert 'id="failed"' not in page() and " failed" not in page("/admin/plugins")


def test_a_long_list_of_failures_is_cut_short(site, monkeypatch):
    from sanjuro.web import queues as queue_pages

    monkeypatch.setattr(queue_pages, "RECENT", 2)
    (well,) = _videos(site, "Well")
    _enqueue(site, [(well, "new")])
    _turn(site)
    _fail_for_good(site, *_videos(site, "A", "B", "C", "D", "E"))
    # What went well keeps its places in Recently finished, however many failed since.
    with site.app_context():
        assert [j.subject for j in store.finished(get_db(), KEY, 2)] == [well]
    assert "and 3 more" in site.alice.get("/plugins/example/queue").get_data(as_text=True)
    monkeypatch.setattr(store, "FAILED_MAX", 4)
    _turn(site)
    page = site.alice.get("/plugins/example/queue").get_data(as_text=True)
    assert "and 2+ more" in page and "4+ failed" in page


def test_the_failed_jobs_statements_use_their_index(site):
    from sqlalchemy import event

    from sanjuro.db import engine

    seen = []
    with site.app_context():
        listen = lambda _c, _cur, sql, params, *_: seen.append((sql, params))  # noqa: E731
        event.listen(engine(), "before_cursor_execute", listen)
        try:
            store.failed(get_db(), KEY)
            store.failed_count(get_db(), KEY)
            with write_transaction() as db:
                store.retry_failed(db, KEY, 14)
        finally:
            event.remove(engine(), "before_cursor_execute", listen)
        reads = [(sql, params) for sql, params in seen if "queue_jobs" in sql]
        assert len(reads) == 3
        for sql, params in reads:
            plan = " ".join(row[3] for row in get_db().connection().exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params))
            assert "ix_queue_jobs_failed (queue=?" in plan and "SCAN queue_jobs" not in plan and "TEMP B-TREE" not in plan, plan


def test_the_queue_page_reads_in_bulk(site):
    from .test_captions_screens import statements

    ids = _videos(site, *[f"V{i}" for i in range(12)])
    _enqueue(site, [(i, "library") for i in ids[:3]])
    _turn(site)
    few = statements(site, site.alice, "/plugins/example/queue")
    _enqueue(site, [(i, "library") for i in ids[3:]])
    _turn(site)
    many = statements(site, site.alice, "/plugins/example/queue")
    assert many == few


def test_the_queues_statements_seek(site):
    with site.app_context():
        db = get_db()
        for sql in (
            "SELECT id FROM queue_jobs WHERE queue = 'x' AND state = 'queued' ORDER BY rank, id LIMIT 50",
            "SELECT id FROM queue_jobs WHERE queue = 'x' AND state = 'queued' AND (rank > 1 OR (rank = 1 AND id > 2)) ORDER BY rank, id LIMIT 50",
            "SELECT id FROM queue_jobs WHERE queue = 'x' AND state = 'finished' AND outcome IS NOT 'failed' ORDER BY finished_at DESC, id DESC LIMIT 20",
            "SELECT id FROM queue_jobs WHERE queue = 'x' AND state = 'finished' AND finished_at < '2026-01-01' LIMIT 500",
            "SELECT id FROM queue_jobs WHERE queue = 'x' AND subject_kind = 'video' AND subject_id IN (1, 2, 3)",
            "SELECT id FROM queue_jobs WHERE subject_kind = 'video' AND subject_id = 1",
            "SELECT id FROM queue_jobs WHERE queue = 'x' AND state = 'queued' AND rank >= 1 AND rank < 2 AND queued_at < '2026-01-01'",
            "DELETE FROM queue_jobs WHERE queue = 'x'",
            "SELECT state FROM queue_status WHERE queue = 'x'",
            "SELECT after FROM queue_walks WHERE queue = 'x' AND walk = 'y'",
        ):
            plan = " ".join(row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql)))
            assert "SCAN" not in plan and "TEMP B-TREE" not in plan, (sql, plan)


def test_manage_shows_the_queue(site):
    page = site.alice.get("/admin/plugins").get_data(as_text=True)
    assert "Runs a queue: Notes, any time" in page or "runs a queue: Notes, any time" in page
