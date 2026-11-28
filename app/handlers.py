"""Job handlers: run the engine worker and store what it produces."""
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import config, db, secrets, ytguard
from .jobs import Cancelled, JobFailed

# ---- shared helpers ---------------------------------------------------------------------------


def library():
    p = Path(db.get_setting("library_dir") or config.DEFAULT_LIBRARY)
    p.mkdir(parents=True, exist_ok=True)
    return p


def creator_folder(creator_id):
    if creator_id:
        with db.session() as s:
            c = s.get(db.Creator, creator_id)
            if c and c.folder:
                p = Path(c.folder)
                p.mkdir(parents=True, exist_ok=True)
                return p
    p = library() / "No creator"
    p.mkdir(parents=True, exist_ok=True)
    return p


def ai_config():
    """The AI settings the engine needs, including the key from the secret store."""
    return {"provider": db.get_setting("ai_provider"), "model": db.get_setting("ai_model"),
            "base_url": db.get_setting("ai_base_url"), "key": secrets.get("ai_key", "")}


def ai_ready():
    from .ai import PROVIDERS
    cfg = ai_config()
    p = PROVIDERS.get(cfg["provider"])
    if not p:
        return False
    if cfg["provider"] == "custom":
        return bool(cfg["base_url"])
    return bool(cfg["key"]) or not p["needs_key"]


def log_ai(rec, creator_id=None):
    with db.session() as s:
        s.add(db.AICall(creator_id=creator_id, **{k: rec.get(k) for k in
                        ("kind", "provider", "model", "tokens_in", "tokens_out", "duration_ms", "ok", "error")}))
    if not rec.get("ok") and str(rec.get("error", "")).startswith(("Invalid AI key", "Quota exceeded")):
        db.notify("ai_error", "AI key problem", rec["error"][:300], "/app/settings/ai")


def transcript_cache_dir():
    p = config.DATA_DIR / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return str(p)


def fmt_secs(t):
    t = float(t or 0)
    return f"{t:.1f}s" if t < 60 else f"{int(t // 60)}m {int(t % 60):02d}s"


def timing_summary(t):
    """t = {"Download audio": 4.6, ..., "Total": 60.1} (older jobs used lower-case keys)."""
    return " · ".join(f"{k[0].upper() + k[1:]} {fmt_secs(v)}" for k, v in t.items())


def clip_options(creator_id, override=None):
    opts = db.get_setting("clip_options")
    if creator_id:
        with db.session() as s:
            c = s.get(db.Creator, creator_id)
            if c:
                opts.update(db.loads(c.options, {}) or {})
    opts.update({k: v for k, v in (override or {}).items() if v is not None and v != ""})
    return opts


def run_engine(ctx, spec, on_event):
    """Start `python -m app.engine`, feed it the spec, dispatch its events. Returns the error event, if any."""
    log_dir = config.DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    err_log = open(log_dir / f"job_{ctx.id}.log", "w", encoding="utf-8", errors="replace")
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    env = dict(__import__("os").environ, PYTHONIOENCODING="utf-8", HF_HUB_DISABLE_SYMLINKS_WARNING="1",
               PYTHONWARNINGS="ignore")
    proc = subprocess.Popen([sys.executable, "-m", "app.engine"], cwd=str(config.ROOT),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err_log,
                            env=env, creationflags=flags)
    ctx.proc = proc
    error = None
    try:
        proc.stdin.write(json.dumps(spec).encode("utf-8"))   # the key goes over stdin, not argv
        proc.stdin.close()
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("@@"):
                continue
            try:
                ev = json.loads(line[2:])
            except ValueError:
                continue
            if ev["t"] == "error":
                error = ev
                if ev.get("trace"):
                    err_log.write(ev["trace"])
            else:
                on_event(ev)
        proc.wait()
    finally:
        err_log.close()
        ctx.proc = None
    if ctx.cancelled.is_set():
        raise Cancelled()
    if error and error.get("code") == "bot_check":
        ytguard.pause()   # never retry straight away: it only extends YouTube's block
        db.notify("job_failed", "YouTube paused for 30 minutes", ytguard.BOT_CHECK_MSG[:300], "/app/home")
        raise JobFailed(ytguard.BOT_CHECK_MSG)
    if error:
        raise JobFailed(error["message"])
    if proc.returncode != 0:
        raise JobFailed(f"The clipping engine stopped unexpectedly (code {proc.returncode}). "
                        f"Details are in data\\logs\\job_{ctx.id}.log")


def defer_job(job):
    """Queued YouTube jobs wait (instead of failing) while YouTube downloads are paused."""
    if job.kind not in ("make_clips",):
        return False
    return ytguard.seconds_left() > 0 and ytguard.job_is_youtube(db.loads(job.payload, {}))


def stage_event(ctx, ev):
    if ev["t"] == "stage":
        ctx.update(stage=ev["stage"], progress=ev.get("pct") or 0, detail=ev.get("detail") or "")
        return True
    return False


def add_clip(s, video, c, creator_id):
    clip = db.Clip(video_id=video.id, creator_id=creator_id, file=c["file"], thumb=c.get("thumb"),
                   start=c["start"], end=c["end"], score=c.get("score"), hook=c.get("hook"),
                   title=c.get("title"), description=c.get("description"),
                   hashtags=json.dumps(c.get("hashtags") or []), category=c.get("category"),
                   reason=c.get("reason"), layout=c.get("layout"))
    s.add(clip)
    return clip


# ---- make clips -------------------------------------------------------------------------------


def make_clips(ctx):
    p = ctx.payload
    creator_id = p.get("creator_id")
    t0 = time.time()
    with db.session() as s:
        v = s.get(db.Video, ctx.video_id) if ctx.video_id else None
        if v is None:
            v = db.Video(creator_id=creator_id, source_url=p["source"] if p.get("is_url") else None,
                         source_path=None if p.get("is_url") else p["source"],
                         title=p.get("title") or Path(p["source"]).name, live=bool(p.get("live")))
            s.add(v)
            s.flush()
            v.folder = str(creator_folder(creator_id) / f"video_{v.id}")
        vid, folder = v.id, v.folder
    ctx.video_id = vid
    ctx.update(video_id=vid)

    spec = {"mode": "make", "source": p["source"], "is_url": bool(p.get("is_url")), "folder": folder,
            "downloads": str(library() / "sources" / "downloads"), "title": p.get("title"),
            "options": clip_options(creator_id, p.get("options")),
            "whisper_model": db.get_setting("whisper_model") or "base",
            "groq_key": secrets.get("groq_key", ""), "cache_dir": transcript_cache_dir(),
            "ai": ai_config() if ai_ready() else None, "file_prefix": p.get("file_prefix", ""),
            "work_name": p.get("work_name", "_work"), "ai_kind": p.get("ai_kind", "pick_clips")}
    if p.get("live"):   # a few strong moments per segment, not a full set
        spec["options"]["clips"] = min(int(spec["options"].get("clips", 6)), 3)
    made = {"n": 0, "title": None, "timings": None, "method": None, "encoder": None}

    def on_event(ev):
        if stage_event(ctx, ev):
            return
        with db.session() as s:
            v = s.get(db.Video, vid)
            if ev["t"] == "meta":
                if not p.get("keep_title"):
                    v.title = ev["title"]
                v.channel = ev.get("channel") or v.channel
                v.duration = ev["duration"] if not p.get("live") else (v.duration or 0) + ev["duration"]
                v.source_path = v.source_path if p.get("live") else ev["source_path"]
                v.thumb = v.thumb or ev.get("thumb")
                made["title"] = v.title
            elif ev["t"] == "ai":
                log_ai(ev["record"], creator_id)
            elif ev["t"] == "picked":
                v.picked_by_ai = ev["picked_by_ai"] if v.picked_by_ai is None else (v.picked_by_ai and ev["picked_by_ai"])
                v.ai_note = ev.get("ai_note") or None
                ctx.update(detail=f"{ev['count']} clips chosen")
            elif ev["t"] == "clip":
                add_clip(s, v, ev["clip"], creator_id)
                made["n"] += 1
        if ev["t"] == "transcript":
            made["method"] = ev.get("method")
        elif ev["t"] == "timings":
            made.update(timings=ev["timings"], encoder=ev.get("encoder"))
        elif ev["t"] == "profile":
            made["profile"] = ev.get("report")
        elif ev["t"] == "clip" and ev["clip"].get("piece"):   # linked video: the clip's downloaded range
            _remember_segment_source(vid, ev["clip"]["file"], ev["clip"]["piece"], p.get("work_name") or "_work",
                                     offset=ev["clip"]["offset"])
        elif ev["t"] == "clip" and p.get("segment_source"):
            _remember_segment_source(vid, ev["clip"]["file"], p["segment_source"], p.get("work_name"))

    try:
        run_engine(ctx, spec, on_event)
    except (JobFailed, Cancelled) as e:
        _finish_video(vid, t0, made["n"], keep=made["n"] > 0 or p.get("live"))
        if isinstance(e, JobFailed) and not p.get("live"):
            db.notify("job_failed", "Making clips failed", str(e)[:300], "/app/home")
        raise
    _finish_video(vid, t0, made["n"], keep=True)
    result = {"video_id": vid, "clips": made["n"], "timings": made["timings"],
              "transcript_method": made["method"], "encoder": made["encoder"], "total": round(time.time() - t0, 1)}
    ctx.set_result(result)
    if made["timings"]:
        ctx.update(detail=timing_summary(made["timings"]))
        _log_timings(ctx.id, result, made.get("profile"))
    if not p.get("live"):
        db.notify("job_done", f"{made['n']} clips ready", made["title"] or "", f"/app/videos#video-{vid}")


def _log_timings(job_id, r, profile=None):
    try:
        with open(config.DATA_DIR / "logs" / f"job_{job_id}.log", "a", encoding="utf-8") as f:
            f.write(f"\nTime breakdown: {timing_summary(r['timings'])}\n"
                    f"Transcript: {r.get('transcript_method')} · Encoder: {r.get('encoder')}\n\n"
                    f"{profile or ''}\n")
    except OSError:
        pass


def _remember_segment_source(vid, file, source, work_name, offset=None):
    """Live videos have one source file (and work folder) per segment, and linked videos one downloaded
    time range per clip (starting at `offset` seconds); remember it for re-rendering."""
    f = Path(_video_folder(vid)) / "_work" / "segments.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    data = db.loads(f.read_text(encoding="utf-8"), {}) if f.exists() else {}
    data[file] = {"source": source, "work": work_name}
    if offset is not None:
        data[file]["offset"] = offset
    f.write_text(json.dumps(data), encoding="utf-8")


def segment_info(folder, file):
    f = Path(folder) / "_work" / "segments.json"
    if not f.exists():
        return None
    return db.loads(f.read_text(encoding="utf-8"), {}).get(file)


def _video_folder(vid):
    with db.session() as s:
        return s.get(db.Video, vid).folder


def _finish_video(vid, t0, n, keep):
    with db.session() as s:
        v = s.get(db.Video, vid)
        if v is None:
            return
        if not keep:
            folder = v.folder
            s.delete(v)
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
            return
        v.made_seconds = (v.made_seconds or 0) + (time.time() - t0)


# ---- re-render one clip -----------------------------------------------------------------------


def rerender(ctx):
    p = ctx.payload
    with db.session() as s:
        c = s.get(db.Clip, p["clip_id"])
        if not c:
            raise JobFailed("That clip no longer exists.")
        v = s.get(db.Video, c.video_id)
        folder, old_file, creator_id = v.folder, c.file, c.creator_id
        source, work_name = v.source_path, "_work"
        source_url, duration = v.source_url, v.duration
        seg_map = Path(folder) / "_work" / "segments.json"
        seg = segment_info(folder, c.file)
        if seg:
            source, work_name = seg["source"], seg["work"]
        clip = {"start": p.get("start", c.start), "end": p.get("end", c.end), "score": c.score,
                "hook": p.get("hook", c.hook) or "", "title": p.get("title", c.title) or "Clip",
                "description": c.description, "hashtags": db.loads(c.hashtags, []),
                "category": c.category, "reason": c.reason}
        caption_text = p.get("caption_text", c.caption_text)
    stem = Path(old_file).stem.split("_v")[0]
    new_file = f"{stem}_v{int(time.time())}.mp4"
    opts = clip_options(creator_id, {"layout": p.get("layout") or None,
                                     "captions": p.get("captions"), "hook": p.get("hook_on")})
    spec = {"mode": "rerender", "folder": folder, "source_path": source, "clip": clip,
            "caption_text": caption_text, "out_file": new_file, "options": opts, "work_name": work_name,
            "piece": seg if seg and "offset" in seg else None, "source_url": source_url, "duration": duration,
            "cache_dir": transcript_cache_dir()}
    out = {}
    new_piece = {}

    def on_event(ev):
        if stage_event(ctx, ev):
            return
        if ev["t"] == "clip":
            out.update(ev["clip"])
        elif ev["t"] == "piece":
            new_piece.update(source=ev["source"], offset=ev["offset"])

    run_engine(ctx, spec, on_event)
    with db.session() as s:
        c = s.get(db.Clip, p["clip_id"])
        old_thumb = c.thumb
        c.file, c.thumb = out["file"], out.get("thumb")
        c.start, c.end, c.hook, c.title = out["start"], out["end"], out["hook"], out["title"]
        c.layout = out.get("layout")
        if "caption_text" in p:
            c.caption_text = p["caption_text"]
    if seg_map.exists():
        data = db.loads(seg_map.read_text(encoding="utf-8"), {})
        if old_file in data:
            data[new_file] = data.pop(old_file)
            if new_piece:   # a new time range was downloaded; drop the old one if nothing else uses it
                old_src = data[new_file]["source"]
                data[new_file].update(new_piece)
                if not any(d.get("source") == old_src for d in data.values()):
                    Path(old_src).unlink(missing_ok=True)
            seg_map.write_text(json.dumps(data), encoding="utf-8")
    for f in (old_file, old_thumb):
        if f and f != out["file"]:
            (Path(folder) / f).unlink(missing_ok=True)
    ctx.set_result({"clip_id": p["clip_id"]})
    db.notify("job_done", "Clip re-rendered", out["title"], f"/app/videos#clip-{p['clip_id']}")


HANDLERS = {"make_clips": make_clips, "rerender": rerender}
LANES = {"engine": ["make_clips", "rerender", "live_segment"], "post": ["post"]}
