"""Background job queue backed by the jobs table.

Jobs are rows in SQLite, so they survive page refreshes; worker threads pick them up.
Each "lane" has its own worker, so a long clipping job never blocks posting.
"""
import json
import subprocess
import sys
import threading
import traceback
from datetime import datetime

from . import db


class Cancelled(Exception):
    pass


class JobFailed(Exception):
    """A failure with a plain-language message for the user."""


class JobContext:
    def __init__(self, queue, job):
        self.queue = queue
        self.id = job.id
        self.kind = job.kind
        self.payload = db.loads(job.payload, {})
        self.creator_id = job.creator_id
        self.video_id = job.video_id
        self.cancelled = threading.Event()
        self.proc = None

    def update(self, stage=None, progress=None, detail=None, **cols):
        with db.session() as s:
            j = s.get(db.Job, self.id)
            if stage is not None:
                j.stage = stage
            if progress is not None:
                j.progress = max(0.0, min(100.0, float(progress)))
            if detail is not None:
                j.detail = detail
            for k, v in cols.items():
                setattr(j, k, v)

    def set_result(self, result):
        self.update(result=json.dumps(result))

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def kill(self):
        p = self.proc
        if p and p.poll() is None:
            if sys.platform == "win32":   # kill the whole tree (ffmpeg children too)
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            else:
                p.kill()


class JobQueue:
    def __init__(self, handlers, lanes, defer=None):
        """handlers: kind -> fn(ctx).  lanes: lane name -> list of kinds.
        defer: fn(job) -> True to leave a queued job waiting for now (e.g. YouTube is paused)."""
        self.handlers = handlers
        self.lanes = lanes
        self.defer = defer
        self.running = {}            # job id -> JobContext
        self.wake = threading.Condition()
        self.stop_flag = False
        self.threads = []

    # ---- public ----
    def submit(self, kind, payload=None, creator_id=None, video_id=None, stage="Waiting"):
        if kind not in self.handlers:
            raise ValueError(f"unknown job kind {kind}")
        with db.session() as s:
            j = db.Job(kind=kind, payload=json.dumps(payload or {}), creator_id=creator_id,
                       video_id=video_id, stage=stage)
            s.add(j)
            s.flush()
            jid = j.id
        with self.wake:
            self.wake.notify_all()
        return jid

    def cancel(self, job_id):
        with db.session() as s:
            j = s.get(db.Job, job_id)
            if not j or j.status not in ("queued", "running"):
                return False
            if j.status == "queued":
                j.status, j.finished_at, j.stage = "cancelled", datetime.now(), "Cancelled"
                return True
        ctx = self.running.get(job_id)
        if ctx:
            ctx.cancelled.set()
            ctx.kill()
        return True

    def start(self):
        self.recover()
        for lane in self.lanes:
            t = threading.Thread(target=self._worker, args=(lane,), daemon=True, name=f"jobs-{lane}")
            t.start()
            self.threads.append(t)

    def stop(self):
        self.stop_flag = True
        with self.wake:
            self.wake.notify_all()
        for ctx in list(self.running.values()):
            ctx.cancelled.set()
            ctx.kill()

    def recover(self):
        """Jobs that were running when the app closed can't resume mid-way."""
        with db.session() as s:
            for j in s.query(db.Job).filter(db.Job.status == "running"):
                j.status, j.finished_at = "failed", datetime.now()
                j.error = "Interrupted because PeakCut was closed. Start it again to retry."

    # ---- worker ----
    def _next(self, lane):
        kinds = self.lanes[lane]
        with db.session() as s:
            j = None
            for cand in (s.query(db.Job).filter(db.Job.status == "queued", db.Job.kind.in_(kinds))
                         .order_by(db.Job.id)):
                if self.defer and self.defer(cand):
                    continue
                j = cand
                break
            if not j:
                return None
            j.status, j.started_at, j.stage = "running", datetime.now(), "Starting"
            s.flush()
            s.expunge(j)
            return j

    def _worker(self, lane):
        while not self.stop_flag:
            job = self._next(lane)
            if job is None:
                with self.wake:
                    self.wake.wait(timeout=2)
                continue
            ctx = JobContext(self, job)
            self.running[job.id] = ctx
            status, error = "done", None
            try:
                self.handlers[job.kind](ctx)
                if ctx.cancelled.is_set():
                    status = "cancelled"
            except Cancelled:
                status = "cancelled"
            except JobFailed as e:
                status, error = ("cancelled", None) if ctx.cancelled.is_set() else ("failed", str(e))
            except Exception as e:
                if ctx.cancelled.is_set():
                    status = "cancelled"
                else:
                    status, error = "failed", f"Something went wrong: {e}"
                    _log_error(traceback.format_exc())
            finally:
                self.running.pop(job.id, None)
            with db.session() as s:
                j = s.get(db.Job, job.id)
                j.status, j.error, j.finished_at = status, error, datetime.now()
                if status == "done":
                    j.progress, j.stage = 100, "Done"
                elif status == "cancelled":
                    j.stage = "Cancelled"


def _log_error(text):
    from . import config
    try:
        with open(config.DATA_DIR / "error_log.txt", "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")
    except OSError:
        pass
