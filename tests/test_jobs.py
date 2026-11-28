"""Job queue tests (no web server)."""
import threading
import time

import pytest

from app import db
from app.jobs import JobFailed, JobQueue


def wait(jid, statuses=("done", "failed", "cancelled"), timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        with db.session() as s:
            j = s.get(db.Job, jid)
            if j.status in statuses:
                return j
        time.sleep(0.02)
    raise AssertionError(f"job {jid} stuck in {j.status}")


@pytest.fixture()
def q(fresh_db):
    started = threading.Event()
    release = threading.Event()

    def ok(ctx):
        ctx.update(stage="Rendering", progress=40, detail="2/5")
        ctx.set_result({"n": ctx.payload.get("n")})

    def fail(ctx):
        raise JobFailed("The download failed: video is private.")

    def crash(ctx):
        raise ValueError("boom")

    def slow(ctx):
        started.set()
        while not release.is_set():
            ctx.check()
            time.sleep(0.01)

    queue = JobQueue({"ok": ok, "fail": fail, "crash": crash, "slow": slow, "post": ok},
                     {"engine": ["ok", "fail", "crash", "slow"], "post": ["post"]})
    queue.started, queue.release = started, release
    queue.start()
    yield queue
    release.set()
    queue.stop()


def test_job_runs_and_records_result(q):
    jid = q.submit("ok", {"n": 5})
    j = wait(jid)
    assert j.status == "done" and j.progress == 100 and j.stage == "Done"
    assert db.loads(j.result)["n"] == 5 and j.started_at and j.finished_at


def test_friendly_failure_message(q):
    j = wait(q.submit("fail"))
    assert j.status == "failed" and j.error == "The download failed: video is private."


def test_unexpected_error_is_wrapped(q):
    j = wait(q.submit("crash"))
    assert j.status == "failed" and j.error == "Something went wrong: boom"


def test_jobs_run_in_order_one_at_a_time(q):
    a = q.submit("slow")
    assert q.started.wait(5)
    b = q.submit("ok")
    time.sleep(0.3)
    with db.session() as s:
        assert s.get(db.Job, b).status == "queued"   # waits behind the running job
    q.release.set()
    assert wait(a).status == "done" and wait(b).status == "done"


def test_cancel_queued_and_running(q):
    a = q.submit("slow")
    assert q.started.wait(5)
    b = q.submit("ok")
    assert q.cancel(b)
    assert wait(b).status == "cancelled"
    assert q.cancel(a)
    assert wait(a).status == "cancelled"
    assert not q.cancel(a)   # already finished


def test_lanes_are_independent(q):
    q.submit("slow")
    assert q.started.wait(5)
    p = q.submit("post")
    assert wait(p).status == "done"   # posting isn't blocked by a long clipping job


def test_recover_marks_interrupted_jobs(fresh_db):
    with db.session() as s:
        j = db.Job(kind="ok", status="running")
        s.add(j)
        s.flush()
        jid = j.id
    JobQueue({"ok": lambda c: None}, {"engine": ["ok"]}).recover()
    with db.session() as s:
        j = s.get(db.Job, jid)
        assert j.status == "failed" and "closed" in j.error


def test_unknown_kind_rejected(q):
    with pytest.raises(ValueError):
        q.submit("nope")
