"""PeakCut web server.   python -m app.server   ->  http://127.0.0.1:8765"""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from starlette.background import BackgroundTask

from . import ai, config, db, handlers, secrets, ytguard
from .jobs import JobQueue

queue: JobQueue = None
services = []          # background loops (live monitor, post scheduler...) started with the app


def build_queue():
    from . import live, social
    h = dict(handlers.HANDLERS)
    h.update(live.HANDLERS)
    h.update(social.HANDLERS)
    return JobQueue(h, handlers.LANES, defer=handlers.defer_job)


def start_services():
    from . import live, social, maintenance
    for fn in (live.monitor_loop, social.scheduler_loop, social.stats_loop, maintenance.cleanup_loop):
        t = threading.Thread(target=fn, args=(queue,), daemon=True, name=fn.__module__ + "." + fn.__name__)
        t.start()
        services.append(t)


@asynccontextmanager
async def lifespan(app):
    global queue
    if db.engine is None:
        db.init()
    queue = build_queue()
    queue.start()
    if not os.environ.get("PEAKCUT_NO_SERVICES"):
        start_services()
    yield
    queue.stop()


app = FastAPI(title=config.APP_NAME, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


def err(status, msg):
    raise HTTPException(status, msg)


@app.exception_handler(HTTPException)
async def _http_exc(_, e):
    return JSONResponse({"error": e.detail}, status_code=e.status_code)


# ---- pages ------------------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/")
def root():
    return RedirectResponse("/app/home")


@app.get("/app")
@app.get("/app/{path:path}")
def spa(path: str = ""):
    return HTMLResponse((config.STATIC_DIR / "index.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store"})


# ---- serializers ------------------------------------------------------------------------------

def iso(d):
    return d.isoformat(timespec="seconds") if d else None


def ser_creator(c, s=None):
    out = {"id": c.id, "name": c.name, "platform": c.platform, "handle": c.handle, "link": c.link,
           "folder": c.folder, "auto_record": bool(c.auto_record), "status": c.status or "idle",
           "recording_started": iso(c.recording_started), "live_title": c.live_title,
           "last_checked": iso(c.last_checked), "last_error": c.last_error,
           "options": db.loads(c.options, {})}
    if s is not None:
        out["clips"] = s.query(func.count(db.Clip.id)).filter(db.Clip.creator_id == c.id).scalar()
        out["posted"] = (s.query(func.count(db.Post.id)).join(db.Clip, db.Clip.id == db.Post.clip_id)
                         .filter(db.Clip.creator_id == c.id, db.Post.status == "posted").scalar())
    return out


def ser_clip(c, posts=None):
    import zlib
    v = zlib.crc32((c.file or "").encode()) % 10**8   # changes whenever the file is re-rendered
    return {"id": c.id, "video_id": c.video_id, "creator_id": c.creator_id,
            "url": f"/media/clip/{c.id}?v={v}", "thumb_url": f"/media/clip/{c.id}/thumb?v={v}" if c.thumb else None,
            "file": c.file, "start": c.start, "end": c.end, "duration": round((c.end or 0) - (c.start or 0), 1),
            "score": c.score, "hook": c.hook, "title": c.title, "description": c.description,
            "hashtags": db.loads(c.hashtags, []), "category": c.category, "reason": c.reason,
            "layout": c.layout, "created_at": iso(c.created_at),
            "posts": [{"platform": p.platform, "status": p.status, "url": p.url} for p in (posts or [])]}


def ser_job(j):
    return {"id": j.id, "kind": j.kind, "status": j.status, "stage": j.stage, "progress": j.progress,
            "detail": j.detail, "error": j.error, "video_id": j.video_id, "creator_id": j.creator_id,
            "label": db.loads(j.payload, {}).get("label"), "created_at": iso(j.created_at),
            "result": db.loads(j.result, {}) if j.status == "done" else None,
            "bot_check": bool(j.error and "isn't a bot" in j.error),
            "youtube_wait": (ytguard.seconds_left() if j.status == "queued" and j.kind == "make_clips"
                             and ytguard.job_is_youtube(db.loads(j.payload, {})) else 0),
            "started_at": iso(j.started_at), "finished_at": iso(j.finished_at)}


def ai_status():
    cfg = handlers.ai_config()
    p = ai.PROVIDERS.get(cfg["provider"], {})
    ready = handlers.ai_ready()
    return {"ready": ready, "provider": cfg["provider"], "label": p.get("label", cfg["provider"]),
            "model": cfg["model"] or p.get("model"), "key_last4": cfg["key"][-4:] if cfg["key"] else None,
            "base_url": cfg["base_url"], "key_url": p.get("key_url"), "test": db.get_setting("ai_last_test")}


def today_start():
    return datetime.combine(datetime.now().date(), datetime.min.time())


# ---- bootstrap / layout -----------------------------------------------------------------------

@app.get("/api/bootstrap")
def bootstrap():
    with db.session() as s:
        creators = [ser_creator(c) for c in s.query(db.Creator).order_by(db.Creator.name)]
        n_videos = s.query(func.count(db.Video.id)).scalar()
        n_clips = s.query(func.count(db.Clip.id)).scalar()
        unread = s.query(func.count(db.Notification.id)).filter(db.Notification.read.is_(False)).scalar()
    return {"app_name": db.get_setting("app_name"), "creators": creators, "videos": n_videos,
            "clips": n_clips, "unread": unread, "ai": ai_status(),
            "header_links": db.get_setting("header_links"), "theme": db.get_setting("theme"),
            "clip_options": db.get_setting("clip_options"), "posting_paused": db.get_setting("posting_paused")}


@app.get("/api/notifications")
def notifications():
    with db.session() as s:
        rows = s.query(db.Notification).order_by(db.Notification.id.desc()).limit(40).all()
        return [{"id": n.id, "at": iso(n.at), "kind": n.kind, "title": n.title, "body": n.body,
                 "link": n.link, "read": n.read} for n in rows]


@app.post("/api/notifications/read")
def notifications_read():
    with db.session() as s:
        s.query(db.Notification).filter(db.Notification.read.is_(False)).update({"read": True})
    return {"ok": True}


# ---- home -------------------------------------------------------------------------------------

@app.get("/api/home")
def home():
    from . import stats
    t0 = today_start()
    with db.session() as s:
        creators = [ser_creator(c, s) for c in s.query(db.Creator).order_by(db.Creator.name)]
        cards = {
            "recording": sum(c["status"] == "recording" for c in creators),
            "clips_today": s.query(func.count(db.Clip.id)).filter(db.Clip.created_at >= t0).scalar(),
            "posted_today": s.query(func.count(db.Post.id)).filter(db.Post.status == "posted",
                                                                   db.Post.posted_at >= t0).scalar(),
            "waiting": s.query(func.count(db.Post.id)).filter(db.Post.status.in_(("queued", "posting"))).scalar(),
        }
        calls_today = s.query(func.count(db.AICall.id)).filter(db.AICall.at >= t0).scalar()
        tokens_today = s.query(func.coalesce(func.sum(db.AICall.tokens_in + db.AICall.tokens_out), 0)) \
            .filter(db.AICall.at >= t0).scalar()
        n_accounts = s.query(func.count(db.Account.id)).scalar()
        queue_rows = (s.query(db.Post, db.Clip).join(db.Clip, db.Clip.id == db.Post.clip_id)
                      .order_by(db.Post.status.in_(("posted", "failed", "cancelled")), db.Post.scheduled_at.desc())
                      .limit(12).all())
        post_queue = [{"id": p.id, "clip_id": c.id, "title": c.title, "thumb_url": f"/media/clip/{c.id}/thumb",
                       "platform": p.platform, "status": p.status, "scheduled_at": iso(p.scheduled_at),
                       "posted_at": iso(p.posted_at), "url": p.url, "error": p.error} for p, c in queue_rows]
    st = ai_status()
    checklist = [
        {"key": "creator", "label": "Add your first creator", "done": bool(creators), "action": "new-creator"},
        {"key": "account", "label": "Connect a posting account", "done": n_accounts > 0,
         "action": "/app/settings/apps"},
        {"key": "ai", "label": "Add an AI key", "done": st["ready"], "action": "/app/settings/ai"},
    ]
    return {"cards": cards, "ai": dict(st, calls_today=calls_today, tokens_today=int(tokens_today)),
            "checklist": checklist, "creators": creators, "post_queue": post_queue,
            "posting_paused": db.get_setting("posting_paused"), "activity": stats.activity(14)}


# ---- uploads (chunked) ------------------------------------------------------------------------

def uploads_dir():
    d = handlers.library() / "sources" / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


@app.post("/api/uploads")
def upload_init(body: dict = Body(...)):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", Path(body.get("name") or "video.mp4").name).strip(" .") or "video.mp4"
    uid = uuid.uuid4().hex
    (uploads_dir() / f"{uid}.part").write_bytes(b"")
    (uploads_dir() / f"{uid}.json").write_text(json.dumps({"name": name, "size": body.get("size")}), encoding="utf-8")
    return {"id": uid, "chunk_size": 8 * 1024 * 1024}


@app.put("/api/uploads/{uid}")
async def upload_chunk(uid: str, request: Request, offset: int = 0):
    if not re.fullmatch(r"[0-9a-f]{32}", uid):
        err(400, "Bad upload id.")
    part = uploads_dir() / f"{uid}.part"
    if not part.exists():
        err(404, "This upload has expired - please try again.")
    if part.stat().st_size != offset:
        return JSONResponse({"error": "offset mismatch", "received": part.stat().st_size}, status_code=409)
    with open(part, "ab") as f:
        async for chunk in request.stream():
            f.write(chunk)
    return {"received": part.stat().st_size}


@app.post("/api/uploads/{uid}/finish")
def upload_finish(uid: str):
    if not re.fullmatch(r"[0-9a-f]{32}", uid):
        err(400, "Bad upload id.")
    d = uploads_dir()
    part, meta = d / f"{uid}.part", d / f"{uid}.json"
    if not part.exists() or not meta.exists():
        err(404, "This upload has expired - please try again.")
    info = json.loads(meta.read_text(encoding="utf-8"))
    if info.get("size") and part.stat().st_size != info["size"]:
        err(400, "The upload is incomplete - please try again.")
    dest = d / info["name"]
    stem, suf, n = dest.stem, dest.suffix, 1
    while dest.exists():
        dest = d / f"{stem} ({n}){suf}"
        n += 1
    os.replace(part, dest)
    meta.unlink(missing_ok=True)
    return {"path": str(dest), "name": dest.name}


# ---- jobs -------------------------------------------------------------------------------------

URL_RE = re.compile(r"^(https?://)?([\w-]+\.)*(youtube\.com|youtu\.be|twitch\.tv|kick\.com)/", re.I)


@app.post("/api/jobs")
def create_job(body: dict = Body(...)):
    link = (body.get("link") or "").strip()
    upload = body.get("upload_path")
    creator_id = body.get("creator_id") or None
    options = body.get("options") or {}
    if creator_id:
        with db.session() as s:
            if not s.get(db.Creator, creator_id):
                err(400, "That creator no longer exists.")
    if link:
        if not URL_RE.match(link):
            err(400, "Paste a YouTube, Twitch or Kick video link (e.g. https://www.youtube.com/watch?v=...).")
        payload = {"source": link, "is_url": True, "label": link, "dedupe": ytguard.video_key(link)}
    elif upload:
        p = Path(upload)
        if not p.exists() or uploads_dir().resolve() not in p.resolve().parents:
            err(400, "The uploaded file was not found - please upload it again.")
        payload = {"source": str(p), "is_url": False, "label": p.name, "dedupe": "file:" + str(p.resolve()).lower()}
    else:
        err(400, "Paste a link or upload a video first.")
    with db.session() as s:   # the same video already queued or running -> don't start it twice
        for j in s.query(db.Job).filter(db.Job.kind == "make_clips", db.Job.status.in_(("queued", "running"))):
            jp = db.loads(j.payload, {})
            same = jp.get("dedupe") or (ytguard.video_key(jp["source"]) if jp.get("is_url") else
                                        "file:" + str(Path(jp.get("source", "")).resolve()).lower())
            if same == payload["dedupe"]:
                err(409, "Already processing - this video is already in the queue (see the job below).")
    payload.update(creator_id=creator_id, options=_clean_options(options))
    jid = queue.submit("make_clips", payload, creator_id=creator_id, stage="Waiting")
    out = {"id": jid}
    if ytguard.job_is_youtube(payload) and ytguard.seconds_left():
        out["youtube_paused_seconds"] = ytguard.seconds_left()
    return out


def _clean_options(o):
    out = {}
    for k in ("clips", "min", "max"):
        if o.get(k) not in (None, ""):
            try:
                out[k] = int(o[k])
            except (TypeError, ValueError):
                err(400, f"'{k}' must be a number.")
    if "clips" in out and not 1 <= out["clips"] <= 30:
        err(400, "Number of clips must be between 1 and 30.")
    if "min" in out and "max" in out and out["min"] >= out["max"]:
        err(400, "Min length must be shorter than max length.")
    for k in ("min", "max"):
        if k in out and not 5 <= out[k] <= 180:
            err(400, "Clip length must be between 5 and 180 seconds.")
    if o.get("layout") in ("blur", "zoom", "crop"):
        out["layout"] = o["layout"]
    for k in ("captions", "hook"):
        if k in o:
            out[k] = bool(o[k])
    if o.get("caption_style") in ("yellow", "green", "orange", "white"):
        out["caption_style"] = o["caption_style"]
    if "language" in o:
        out["language"] = str(o["language"] or "").strip().lower()[:8]
    return out


@app.get("/api/jobs")
def list_jobs(active: int = 0, limit: int = 20):
    with db.session() as s:
        q = s.query(db.Job)
        if active:
            recent = datetime.now() - timedelta(seconds=20)
            q = q.filter((db.Job.status.in_(("queued", "running"))) | (db.Job.finished_at >= recent))
        return [ser_job(j) for j in q.order_by(db.Job.id.desc()).limit(limit)]


@app.get("/api/jobs/{jid}")
def get_job(jid: int):
    with db.session() as s:
        j = s.get(db.Job, jid)
        if not j:
            err(404, "Job not found.")
        return ser_job(j)


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: int):
    if not queue.cancel(jid):
        err(400, "This job has already finished.")
    return {"ok": True}


# ---- videos & clips ---------------------------------------------------------------------------

def _posts_by_clip(s, clip_ids):
    out = {}
    if clip_ids:
        for p in s.query(db.Post).filter(db.Post.clip_id.in_(clip_ids)):
            out.setdefault(p.clip_id, []).append(p)
    return out


@app.get("/api/videos")
def list_videos(creator_id: int = None):
    with db.session() as s:
        q = s.query(db.Video)
        if creator_id:
            q = q.filter(db.Video.creator_id == creator_id)
        videos = q.order_by(db.Video.id.desc()).all()
        ids = [v.id for v in videos]
        clips = s.query(db.Clip).filter(db.Clip.video_id.in_(ids)).order_by(db.Clip.score.desc()).all() if ids else []
        posts = _posts_by_clip(s, [c.id for c in clips])
        jobs = {j.video_id: j for j in s.query(db.Job).filter(db.Job.video_id.in_(ids),
                                                              db.Job.status.in_(("queued", "running")))} if ids else {}
        names = {c.id: c.name for c in s.query(db.Creator)}
        out = []
        for v in videos:
            vc = [ser_clip(c, posts.get(c.id)) for c in clips if c.video_id == v.id]
            out.append({"id": v.id, "title": v.title, "channel": v.channel, "duration": v.duration,
                        "source_url": v.source_url, "thumb_url": f"/media/video/{v.id}/thumb" if v.thumb else None,
                        "picked_by_ai": v.picked_by_ai, "ai_note": v.ai_note, "made_seconds": v.made_seconds,
                        "live": v.live, "created_at": iso(v.created_at), "creator_id": v.creator_id,
                        "creator": names.get(v.creator_id), "clips": vc,
                        "job": ser_job(jobs[v.id]) if v.id in jobs else None,
                        "has_source": bool(v.source_path and Path(v.source_path).exists())})
        return out


def _delete_video_files(v):
    if v.folder:
        shutil.rmtree(v.folder, ignore_errors=True)
    src = Path(v.source_path) if v.source_path else None
    lib_src = (handlers.library() / "sources").resolve()
    if src and src.exists() and lib_src in src.resolve().parents:
        src.unlink(missing_ok=True)


@app.delete("/api/videos/{vid}")
def delete_video(vid: int):
    with db.session() as s:
        v = s.get(db.Video, vid)
        if not v:
            err(404, "Video not found.")
        for j in s.query(db.Job).filter(db.Job.video_id == vid, db.Job.status.in_(("queued", "running"))):
            queue.cancel(j.id)
        _delete_video_files(v)
        s.query(db.Clip).filter(db.Clip.video_id == vid).delete()
        s.delete(v)
    return {"ok": True}


def _zip_response(files, name):
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_STORED) as z:
        used = set()
        for f in files:
            if f.exists():
                arc = f.name
                while arc in used:
                    arc = "_" + arc
                used.add(arc)
                z.write(f, arc)
    safe = re.sub(r"[^\w\- ]+", "", name).strip()[:60] or "clips"
    return FileResponse(tmp.name, filename=f"{safe}.zip", media_type="application/zip",
                        background=BackgroundTask(lambda: os.unlink(tmp.name)))


def _clip_path(s, c):
    v = s.get(db.Video, c.video_id)
    return Path(v.folder) / c.file


@app.get("/api/videos/{vid}/zip")
def zip_video(vid: int):
    with db.session() as s:
        v = s.get(db.Video, vid)
        if not v:
            err(404, "Video not found.")
        files = [Path(v.folder) / c.file for c in s.query(db.Clip).filter(db.Clip.video_id == vid)]
        title = v.title or "clips"
    return _zip_response(files, title)


@app.post("/api/clips/zip")
def zip_clips(body: dict = Body(...)):
    with db.session() as s:
        files = [_clip_path(s, c) for c in s.query(db.Clip).filter(db.Clip.id.in_(body.get("ids") or []))]
    if not files:
        err(400, "Select at least one clip.")
    return _zip_response(files, "PeakCut clips")


def _get_clip(s, cid):
    c = s.get(db.Clip, cid)
    if not c:
        err(404, "Clip not found.")
    return c


@app.get("/api/clips/{cid}")
def get_clip(cid: int):
    with db.session() as s:
        c = _get_clip(s, cid)
        v = s.get(db.Video, c.video_id)
        out = ser_clip(c, _posts_by_clip(s, [c.id]).get(c.id))
        out["caption_text"] = c.caption_text if c.caption_text is not None else _transcript_text(v, c)
        seg = handlers.segment_info(v.folder, c.file)
        src = seg["source"] if seg else v.source_path
        piece = bool(seg and "offset" in seg)   # linked video: only this clip's time range was downloaded
        out["source_duration"] = v.duration if (not seg or piece) else _probe_duration(src)
        out["source_url"] = f"/media/clip/{c.id}/source"
        out["source_offset"] = seg["offset"] if piece else 0
        out["has_source"] = bool(src and Path(src).exists())
        out["can_retrim"] = out["has_source"] or bool(piece and v.source_url)
        out["video_title"] = v.title
        return out


def _transcript_text(v, c):
    seg = handlers.segment_info(v.folder, c.file)
    f = Path(v.folder) / (seg["work"] if seg else "_work") / "transcript.json"
    if not f.exists():
        return ""
    words = db.loads(f.read_text(encoding="utf-8"), {}).get("words", [])
    return " ".join(w["word"].strip() for w in words
                    if w["start"] >= c.start - 0.05 and w["end"] <= c.end + 0.3).strip()


@app.patch("/api/clips/{cid}")
def edit_clip(cid: int, body: dict = Body(...)):
    with db.session() as s:
        c = _get_clip(s, cid)
        for k in ("title", "hook", "description"):
            if k in body:
                setattr(c, k, str(body[k] or "")[:500])
        if "hashtags" in body:
            tags = body["hashtags"] if isinstance(body["hashtags"], list) else re.split(r"[\s,]+", body["hashtags"] or "")
            c.hashtags = json.dumps(["#" + t.lstrip("#") for t in tags if t.strip("# ")][:15])
        return ser_clip(c)


@app.post("/api/clips/{cid}/rerender")
def rerender_clip(cid: int, body: dict = Body(...)):
    with db.session() as s:
        c = _get_clip(s, cid)
        v = s.get(db.Video, c.video_id)
        seg = handlers.segment_info(v.folder, c.file)
        src = seg["source"] if seg else v.source_path
        can_redownload = bool(seg and "offset" in seg and v.source_url)
        if (not src or not Path(src).exists()) and not can_redownload:
            err(400, "The source video was deleted, so this clip can't be re-rendered.")
        start, end = float(body.get("start", c.start)), float(body.get("end", c.end))
        if end - start < 1:
            err(400, "The clip must be at least 1 second long.")
        if end - start > 180:
            err(400, "Clips can be at most 3 minutes long.")
        title = (body.get("title") or c.title or "Clip")[:100]
        creator_id, vid = c.creator_id, c.video_id
    payload = {"clip_id": cid, "start": start, "end": end, "title": title,
               "hook": (body.get("hook") if body.get("hook") is not None else "")[:60],
               "layout": body.get("layout") if body.get("layout") in ("blur", "zoom", "crop") else None,
               "label": f"Re-render: {title}"}
    if body.get("caption_text") is not None:
        payload["caption_text"] = str(body["caption_text"])
    jid = queue.submit("rerender", payload, creator_id=creator_id, video_id=vid, stage="Waiting")
    return {"id": jid}


@app.post("/api/clips/{cid}/duplicate")
def duplicate_clip(cid: int):
    with db.session() as s:
        c = _get_clip(s, cid)
        v = s.get(db.Video, c.video_id)
        folder = Path(v.folder)
        stem = Path(c.file).stem.split("_v")[0]
        new_file = f"{stem}_copy_v{int(time.time() * 1000) % 10**9}.mp4"
        shutil.copy2(folder / c.file, folder / new_file)
        new_thumb = None
        if c.thumb and (folder / c.thumb).exists():
            new_thumb = Path(new_file).stem + ".jpg"
            shutil.copy2(folder / c.thumb, folder / new_thumb)
        n = db.Clip(video_id=c.video_id, creator_id=c.creator_id, file=new_file, thumb=new_thumb,
                    start=c.start, end=c.end, score=c.score, hook=c.hook, title=f"{c.title} (copy)",
                    description=c.description, hashtags=c.hashtags, category=c.category,
                    reason=c.reason, layout=c.layout, caption_text=c.caption_text)
        s.add(n)
        s.flush()
        seg = folder / "_work" / "segments.json"
        if seg.exists():
            m = db.loads(seg.read_text(encoding="utf-8"), {})
            if c.file in m:
                m[new_file] = m[c.file]
                seg.write_text(json.dumps(m), encoding="utf-8")
        return ser_clip(n)


def _delete_clip(s, c):
    v = s.get(db.Video, c.video_id)
    for f in (c.file, c.thumb):
        if f:
            (Path(v.folder) / f).unlink(missing_ok=True)
    s.delete(c)


@app.delete("/api/clips/{cid}")
def delete_clip(cid: int):
    with db.session() as s:
        _delete_clip(s, _get_clip(s, cid))
    return {"ok": True}


@app.post("/api/clips/bulk-delete")
def bulk_delete(body: dict = Body(...)):
    with db.session() as s:
        n = 0
        for c in s.query(db.Clip).filter(db.Clip.id.in_(body.get("ids") or [])).all():
            _delete_clip(s, c)
            n += 1
    return {"deleted": n}


# ---- media ------------------------------------------------------------------------------------

def _file(path, media_type=None):
    if not path or not Path(path).is_file():
        err(404, "File not found.")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "max-age=3600"})


@app.get("/media/clip/{cid}")
def media_clip(cid: int, download: int = 0):
    with db.session() as s:
        c = _get_clip(s, cid)
        p = _clip_path(s, c)
    if download:
        return FileResponse(p, filename=p.name, media_type="video/mp4")
    return _file(p, "video/mp4")


@app.get("/media/clip/{cid}/thumb")
def media_clip_thumb(cid: int):
    with db.session() as s:
        c = _get_clip(s, cid)
        v = s.get(db.Video, c.video_id)
        p = Path(v.folder) / c.thumb if c.thumb else None
    return _file(p, "image/jpeg")


@app.get("/media/video/{vid}/thumb")
def media_video_thumb(vid: int):
    with db.session() as s:
        v = s.get(db.Video, vid)
        p = Path(v.folder) / v.thumb if v and v.thumb else None
    return _file(p, "image/jpeg")


def _probe_duration(path):
    try:
        import clipper
        return clipper.probe(path)["duration"]
    except Exception:
        return None


@app.get("/media/clip/{cid}/source")
def media_clip_source(cid: int):
    with db.session() as s:
        c = _get_clip(s, cid)
        v = s.get(db.Video, c.video_id)
        seg = handlers.segment_info(v.folder, c.file)
        p = seg["source"] if seg else v.source_path
    return _file(p)


@app.get("/media/video/{vid}/source")
def media_video_source(vid: int):
    with db.session() as s:
        v = s.get(db.Video, vid)
        p = v.source_path if v else None
    return _file(p)


# ---- settings ---------------------------------------------------------------------------------

EDITABLE = {"whisper_model", "auto_delete_days", "rpm", "header_links", "theme", "app_name",
            "clip_options", "library_dir", "posting_paused"}


@app.get("/api/settings")
def get_settings():
    out = {k: v for k, v in db.all_settings().items() if k in EDITABLE}
    out["ai"] = ai_status()
    gk = secrets.get("groq_key", "")
    out["transcription"] = {"groq_key_last4": gk[-4:] if gk else None}
    return out


@app.get("/api/youtube/status")
def youtube_status():
    return ytguard.status()


_ytdlp_lock = threading.Lock()


def _ytdlp_version():
    """Asked from a fresh process, so it's right even right after an update."""
    import subprocess
    try:
        r = subprocess.run([sys.executable, "-m", "yt_dlp", "--version"], capture_output=True, text=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        return r.stdout.strip() or None
    except Exception:
        return None


@app.get("/api/ytdlp")
def ytdlp_info():
    return {"version": _ytdlp_version()}


@app.post("/api/ytdlp/update")
def ytdlp_update():
    """pip install -U yt-dlp. Each clip job starts a new engine process, so the next job uses the new version."""
    import subprocess
    with db.session() as s:
        if s.query(db.Job).filter(db.Job.status == "running", db.Job.kind.in_(("make_clips", "rerender", "live_segment"))).count():
            err(409, "A clip job is running. Update yt-dlp when it has finished.")
    if not _ytdlp_lock.acquire(blocking=False):
        err(409, "An update is already running.")
    try:
        before = _ytdlp_version()
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp"], capture_output=True, text=True,
                           timeout=600, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        after = _ytdlp_version()
    except subprocess.TimeoutExpired:
        err(500, "The update took too long. Check your internet connection and try again.")
    finally:
        _ytdlp_lock.release()
    if r.returncode != 0:
        err(500, "The update failed: " + (r.stderr or r.stdout).strip()[-400:])
    return {"ok": True, "before": before, "version": after, "updated": before != after,
            "message": f"Updated yt-dlp {before} → {after}." if before != after else f"yt-dlp {after} is already the latest."}


@app.put("/api/transcription")
def save_transcription(body: dict = Body(...)):
    """The Groq key used for fast Whisper transcription (stored encrypted, like the AI key)."""
    if body.get("clear_groq_key"):
        secrets.put("groq_key", None)
    elif body.get("groq_key"):
        key = str(body["groq_key"]).strip()
        if not key.startswith("gsk_") or len(key) < 20:
            err(400, "That doesn't look like a Groq key (they start with gsk_). Get one at https://console.groq.com/keys")
        secrets.put("groq_key", key)
    if body.get("whisper_model"):
        put_settings({"whisper_model": body["whisper_model"]})
    return get_settings()


@app.put("/api/settings")
def put_settings(body: dict = Body(...)):
    for k, v in body.items():
        if k not in EDITABLE:
            continue
        if k == "rpm":
            try:
                v = max(0.0, float(v))
            except (TypeError, ValueError):
                err(400, "RPM must be a number.")
        if k == "auto_delete_days":
            try:
                v = max(0, int(v))
            except (TypeError, ValueError):
                err(400, "Days must be a whole number.")
        if k == "theme" and v not in ("system", "light", "dark"):
            err(400, "Theme must be system, light or dark.")
        if k == "whisper_model" and v not in ("tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"):
            err(400, "Unknown Whisper model.")
        if k == "header_links":
            links = []
            for l in (v or [])[:4]:
                url = str(l.get("url", "")).strip()
                if url and not re.match(r"^https?://", url):
                    err(400, f"Links must start with http:// or https:// ({url}).")
                if url:
                    links.append({"label": str(l.get("label") or "Link")[:24], "url": url})
            v = links
        if k == "app_name":
            v = str(v or config.APP_NAME).strip()[:30] or config.APP_NAME
        if k == "clip_options":
            v = dict(db.get_setting("clip_options"), **_clean_options(v or {}))
        if k == "library_dir":
            p = Path(str(v)).expanduser()
            try:
                p.mkdir(parents=True, exist_ok=True)
                (p / ".peakcut_write_test").write_text("ok")
                (p / ".peakcut_write_test").unlink()
            except OSError as e:
                err(400, f"Can't use that folder: {e}")
            v = str(p.resolve())
        db.set_setting(k, v)
    return get_settings()


@app.get("/api/storage")
def storage():
    lib = handlers.library()
    used = 0
    for root, _, files in os.walk(lib):
        for f in files:
            try:
                used += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    du = shutil.disk_usage(lib)
    return {"dir": str(lib), "used": used, "free": du.free, "total": du.total,
            "auto_delete_days": db.get_setting("auto_delete_days")}


@app.post("/api/storage/open")
def storage_open(body: dict = Body(default={})):
    target = Path(body.get("path") or handlers.library())
    if not target.exists():
        err(404, "Folder not found.")
    if sys.platform == "win32":
        os.startfile(str(target))
    return {"ok": True}


# ---- AI settings + usage ----------------------------------------------------------------------

@app.get("/api/ai/providers")
def ai_providers():
    return [{"id": k, **v} for k, v in ai.PROVIDERS.items()]


def _ai_cfg_from(body):
    provider = body.get("provider") or db.get_setting("ai_provider")
    if provider not in ai.PROVIDERS:
        err(400, "Unknown AI service.")
    key = body.get("key")
    stored = secrets.get("ai_key", "")
    same_provider = provider == db.get_setting("ai_provider")
    return {"provider": provider, "model": (body.get("model") or "").strip(),
            "base_url": (body.get("base_url") or "").strip(),
            "key": key.strip() if key else (stored if same_provider else "")}


@app.put("/api/ai")
def save_ai(body: dict = Body(...)):
    cfg = _ai_cfg_from(body)
    if cfg["provider"] == "custom" and not re.match(r"^https?://", cfg["base_url"]):
        err(400, "Enter the base URL of your OpenAI-compatible service (e.g. http://localhost:1234/v1).")
    db.set_setting("ai_provider", cfg["provider"])
    db.set_setting("ai_model", cfg["model"] or ai.PROVIDERS[cfg["provider"]]["model"])
    db.set_setting("ai_base_url", cfg["base_url"])
    if body.get("key"):
        secrets.put("ai_key", cfg["key"])
    elif body.get("clear_key") or cfg["key"] == "":
        secrets.put("ai_key", None)
    db.set_setting("ai_last_test", None)
    return ai_status()


@app.post("/api/ai/test")
def test_ai(body: dict = Body(default={})):
    cfg = handlers.ai_config()
    try:
        reply = ai.test(cfg, log=handlers.log_ai)
        result = {"ok": True, "message": f"Connected - {ai.PROVIDERS[cfg['provider']]['label']} replied \"{reply}\".",
                  "at": iso(datetime.now())}
    except ai.AIError as e:
        msg = str(e)
        if "404" in msg or "not found" in msg.lower() or "does not exist" in msg.lower():
            msg = "This model was retired – click Find models."
        result = {"ok": False, "message": msg, "at": iso(datetime.now())}
    except Exception as e:
        msg = str(e)
        if "404" in msg or "not found" in msg.lower() or "does not exist" in msg.lower():
            msg = "This model was retired – click Find models."
        result = {"ok": False, "message": f"Connection error: {msg}", "at": iso(datetime.now())}
    db.set_setting("ai_last_test", result)
    return result


@app.post("/api/ai/models")
def find_models(body: dict = Body(default={})):
    cfg = _ai_cfg_from(body)
    if ai.PROVIDERS.get(cfg["provider"], {}).get("needs_key") and not cfg.get("key"):
        err(400, "Paste your API key first")
    try:
        return {"models": ai.list_models(cfg)}
    except ai.AIError as e:
        err(400, str(e))
    except Exception as e:
        err(400, str(e))


@app.get("/api/usage")
def usage():
    t0 = today_start()
    with db.session() as s:
        tok = db.AICall.tokens_in + db.AICall.tokens_out
        q = s.query

        def agg(*filters):
            return q(func.count(db.AICall.id), func.coalesce(func.sum(tok), 0)).filter(*filters).one()

        today_calls, today_tokens = agg(db.AICall.at >= t0)
        total_calls, total_tokens = agg()
        since = t0 - timedelta(days=29)
        per_day = {(since + timedelta(days=i)).date().isoformat(): 0 for i in range(30)}
        for at, t in q(db.AICall.at, tok).filter(db.AICall.at >= since):
            per_day[at.date().isoformat()] = per_day.get(at.date().isoformat(), 0) + (t or 0)
        names = {c.id: c.name for c in q(db.Creator)}
        by_kind = [{"kind": k, "calls": n, "tokens": int(t or 0)} for k, n, t in
                   q(db.AICall.kind, func.count(db.AICall.id), func.sum(tok)).group_by(db.AICall.kind)]
        by_creator = [{"creator": names.get(cid, "No creator"), "calls": n, "tokens": int(t or 0)} for cid, n, t in
                      q(db.AICall.creator_id, func.count(db.AICall.id), func.sum(tok)).group_by(db.AICall.creator_id)]
        recent = [{"at": iso(r.at), "creator": names.get(r.creator_id, "—"), "kind": r.kind,
                   "provider": r.provider, "model": r.model, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
                   "duration_ms": r.duration_ms, "ok": r.ok, "error": r.error}
                  for r in q(db.AICall).order_by(db.AICall.id.desc()).limit(50)]
    return {"ai": ai_status(), "today_calls": today_calls, "today_tokens": int(today_tokens),
            "total_calls": total_calls, "total_tokens": int(total_tokens),
            "per_day": [{"day": d, "tokens": t} for d, t in sorted(per_day.items())],
            "by_kind": by_kind, "by_creator": by_creator, "recent": recent}


# ---- creators, live, accounts, posts: see live.py / social.py -----------------------------------

def _include_routers():
    from . import live, social
    app.include_router(live.router)
    app.include_router(social.router)


_include_routers()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            h_stdin = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE = -10
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(h_stdin, ctypes.byref(mode)):
                # Disable ENABLE_QUICK_EDIT_MODE (0x0040), ensure ENABLE_EXTENDED_FLAGS (0x0080)
                new_mode = (mode.value & ~0x0040) | 0x0080
                kernel32.SetConsoleMode(h_stdin, new_mode)
        except Exception:
            pass
    import socket
    import uvicorn
    with socket.socket() as sock:
        if sock.connect_ex((config.HOST, config.PORT)) == 0:
            print(f"\n  Port {config.PORT} is already used by another program.\n"
                  f"  Close it, or add a line like  PEAKCUT_PORT=8766  to the .env file and start again.\n")
            sys.exit(1)
    db.init()
    url = config.BASE_URL + "/app/home"
    print(f"\n  {config.APP_NAME} is running at {url}\n  Keep this window open. Press Ctrl+C to stop.\n")
    if "--open" in sys.argv:
        threading.Timer(1.5, lambda: __import__("webbrowser").open(url)).start()
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
