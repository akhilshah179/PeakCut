"""Creators + live recording.

Every 2 minutes the monitor checks creators with "Auto-record when live" on. When a channel is
live, yt-dlp pipes the stream into ffmpeg, which cuts it into segments (5 min by default). Each
finished segment becomes a `live_segment` job: transcribe, ask the AI for clip-worthy moments,
render - so clips appear while the stream is still running.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import requests
from fastapi import APIRouter, Body, HTTPException

from . import db, handlers

router = APIRouter()
CHECK_EVERY = 120
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
TWITCH_WEB_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"   # Twitch's public web client id
RECORDERS = {}     # creator id -> Recorder
_queue = None


# ---- channel links -----------------------------------------------------------------------------

def parse_link(link):
    """Return (platform, handle, canonical link) or raise ValueError with a friendly message."""
    t = (link or "").strip()
    if not t:
        raise ValueError("Paste the creator's channel link.")
    if not re.match(r"^https?://", t, re.I):
        t = "https://" + t
    m = re.match(r"^https?://(?:www\.|m\.)?twitch\.tv/([A-Za-z0-9_]{2,25})(?:/[\w/-]*)?(?:[?#].*)?$", t, re.I)
    if m and m.group(1).lower() not in ("videos", "directory", "settings", "downloads"):
        h = m.group(1).lower()
        return "twitch", h, f"https://www.twitch.tv/{h}"
    m = re.match(r"^https?://(?:www\.)?kick\.com/([A-Za-z0-9_-]{2,40})(?:/[\w/-]*)?(?:[?#].*)?$", t, re.I)
    if m and m.group(1).lower() not in ("categories", "video", "search"):
        h = m.group(1).lower()
        return "kick", h, f"https://kick.com/{h}"
    m = re.match(r"^https?://(?:www\.|m\.)?youtube\.com/(@[\w.\-]{2,60}|channel/UC[\w-]{20,}|c/[\w.\-]+|user/[\w.\-]+)(?:/[\w]*)?/?(?:[?#].*)?$", t, re.I)
    if m:
        h = m.group(1)
        return "youtube", h, f"https://www.youtube.com/{h}"
    if re.match(r"^https?://(www\.)?(youtube\.com/watch|youtu\.be/)", t, re.I):
        raise ValueError("That's a video link. Paste the channel link instead, e.g. youtube.com/@name.")
    raise ValueError("Paste a channel link like youtube.com/@name, twitch.tv/name or kick.com/name.")


def live_url(c):
    return {"twitch": f"https://www.twitch.tv/{c.handle}", "kick": f"https://kick.com/{c.handle}",
            "youtube": f"https://www.youtube.com/{c.handle}/live"}[c.platform]


def _twitch_gql(login):
    q = {"query": 'query($l:String!){user(login:$l){displayName stream{id title}}}', "variables": {"l": login}}
    r = requests.post("https://gql.twitch.tv/gql", json=q, headers={"Client-Id": TWITCH_WEB_CLIENT_ID, "User-Agent": UA}, timeout=10)
    r.raise_for_status()
    return (r.json().get("data") or {}).get("user")


def _kick_channel(slug):
    r = requests.get(f"https://kick.com/api/v2/channels/{slug}", headers={"User-Agent": UA, "Accept": "application/json"}, timeout=10)
    if r.status_code == 403:
        raise RuntimeError("Kick blocked the live check (HTTP 403). It will try again in 2 minutes.")
    if r.status_code == 404:
        raise RuntimeError("Kick channel not found.")
    r.raise_for_status()
    return r.json()


def _youtube_page(url):
    r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en"}, cookies={"CONSENT": "YES+1", "SOCS": "CAI"}, timeout=12)
    r.raise_for_status()
    return r.text


def resolve_name(platform, handle):
    try:
        if platform == "twitch":
            u = _twitch_gql(handle)
            return (u or {}).get("displayName") or handle
        if platform == "kick":
            d = _kick_channel(handle)
            return (d.get("user") or {}).get("username") or handle
        html = _youtube_page(f"https://www.youtube.com/{handle}")
        m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
        if m:
            import html as h
            return h.unescape(m.group(1))
    except Exception:
        pass
    return handle.lstrip("@").split("/")[-1]


def check_live(c):
    """Returns (is_live, title)."""
    fake = os.environ.get("PEAKCUT_FAKE_LIVE")   # test hook: treat every creator as live
    if fake:
        return True, "Test stream"
    if c.platform == "twitch":
        u = _twitch_gql(c.handle)
        if u is None:
            raise RuntimeError("Twitch channel not found.")
        s = u.get("stream")
        return bool(s), (s or {}).get("title")
    if c.platform == "kick":
        d = _kick_channel(c.handle)
        ls = d.get("livestream")
        return bool(ls and ls.get("is_live", True)), (ls or {}).get("session_title")
    html = _youtube_page(live_url(c))
    is_live = '"isLiveNow":true' in html or ('"isLive":true' in html and '"liveBroadcastDetails"' in html)
    m = re.search(r'<meta name="title" content="([^"]+)"', html)
    return is_live, (m.group(1) if m and is_live else None)


# ---- recorder ----------------------------------------------------------------------------------

class Recorder:
    def __init__(self, creator_id, queue, segment_seconds=300):
        self.creator_id = creator_id
        self.queue = queue
        self.segment_seconds = segment_seconds
        self.stop_evt = threading.Event()
        self.procs = []
        self.video_id = None
        self.seg_dir = None
        self.submitted = set()
        self.thread = threading.Thread(target=self.run, daemon=True, name=f"rec-{creator_id}")

    def start(self, title=None):
        with db.session() as s:
            c = s.get(db.Creator, self.creator_id)
            stamp = datetime.now()
            v = db.Video(creator_id=c.id, title=f"{c.name} live · {stamp:%b %d, %H:%M}" + (f" · {title}" if title else ""),
                         channel=c.name, source_url=live_url(c), live=True, duration=0, picked_by_ai=None)
            s.add(v)
            s.flush()
            v.folder = str(handlers.creator_folder(c.id) / f"live_{stamp:%Y%m%d_%H%M%S}")
            self.video_id = v.id
            self.seg_dir = Path(v.folder) / "segments"
            self.seg_dir.mkdir(parents=True, exist_ok=True)
            c.status, c.recording_started, c.live_title, c.last_error = "recording", stamp, title, None
            self.url = live_url(c)
        self.thread.start()

    def _source_cmd(self):
        fake = os.environ.get("PEAKCUT_FAKE_LIVE")
        if fake:   # test hook: replay a local file at real-time speed
            return None, ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-i", fake, "-c", "copy", "-f", "mpegts", "pipe:1"]
        return [sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-part", "-f", "best[height<=1080]/best",
                "-o", "-", self.url], None

    def run(self):
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        ytdlp_cmd, fake_cmd = self._source_cmd()
        log = open(self.seg_dir / "record.log", "w", encoding="utf-8", errors="replace")
        src = subprocess.Popen(ytdlp_cmd or fake_cmd, stdout=subprocess.PIPE, stderr=log, creationflags=flags)
        seg = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-map", "0:v:0?", "-map", "0:a:0?",
                                "-c", "copy", "-f", "segment", "-segment_time", str(self.segment_seconds),
                                "-reset_timestamps", "1", str(self.seg_dir / "seg_%04d.ts")],
                               stdin=src.stdout, stderr=log, creationflags=flags)
        src.stdout.close()
        self.procs = [src, seg]
        reason = "ended"
        try:
            while not self.stop_evt.is_set():
                if seg.poll() is not None:
                    break
                self._submit_finished(final=False)
                self.stop_evt.wait(5)
            if self.stop_evt.is_set():
                reason = "stopped"
        finally:
            for p in self.procs:
                _kill(p)
            for p in self.procs:
                try:
                    p.wait(timeout=10)
                except Exception:
                    pass
            log.close()
            self._submit_finished(final=True)
            with db.session() as s:
                c = s.get(db.Creator, self.creator_id)
                if c:
                    c.status, c.recording_started = "idle", None
                    if reason == "ended" and not self.submitted:
                        c.last_error = "The recording ended right away - see record.log in the live folder."
            RECORDERS.pop(self.creator_id, None)
            n = len(self.submitted)
            db.notify("job_done", "Recording " + ("stopped" if reason == "stopped" else "finished"),
                      f"{n} segment(s) recorded. Clips appear as each one is processed.", f"/app/creators/{self.creator_id}")

    def _segments(self):
        return sorted(self.seg_dir.glob("seg_*.ts"))

    def _submit_finished(self, final):
        segs = self._segments()
        ready = segs if final else segs[:-1]   # the newest file is still being written
        for i, f in enumerate(ready):
            if f.name in self.submitted:
                continue
            if final and f == segs[-1] and f.stat().st_size < 200_000:
                continue   # a tiny leftover at the end
            self.submitted.add(f.name)
            idx = int(re.search(r"(\d+)", f.stem).group(1))
            self.queue.submit("live_segment", {
                "source": str(f), "is_url": False, "creator_id": self.creator_id, "live": True, "keep_title": True,
                "file_prefix": f"s{idx:03d}_", "segment_source": str(f), "work_name": f"_work_s{idx:03d}",
                "ai_kind": "live_check", "label": f"Live segment {idx + 1}"},
                creator_id=self.creator_id, video_id=self.video_id)

    def stop(self):
        self.stop_evt.set()
        for p in self.procs:
            _kill(p)


def _kill(p):
    if p and p.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else:
            p.kill()


def start_recording(creator_id, title=None):
    if creator_id in RECORDERS:
        return RECORDERS[creator_id]
    with db.session() as s:
        c = s.get(db.Creator, creator_id)
        mins = (db.loads(c.options, {}) or {}).get("segment_minutes") or 5
    r = Recorder(creator_id, _queue, segment_seconds=int(float(os.environ.get("PEAKCUT_SEGMENT_SECONDS") or mins * 60)))
    RECORDERS[creator_id] = r
    r.start(title)
    return r


def check_creator(cid):
    with db.session() as s:
        c = s.get(db.Creator, cid)
        if not c:
            return None
        c_copy = db.Creator(id=c.id, platform=c.platform, handle=c.handle)
    try:
        is_live, title = check_live(c_copy)
        err = None
    except Exception as e:
        is_live, title, err = False, None, str(e)[:300]
    with db.session() as s:
        c = s.get(db.Creator, cid)
        c.last_checked, c.last_error = datetime.now(), err
        if c.status != "recording":
            c.live_title = title
    return is_live, title, err


def monitor_loop(queue):
    global _queue
    _queue = queue
    with db.session() as s:   # nothing can be recording when the app starts
        for c in s.query(db.Creator).filter(db.Creator.status == "recording"):
            c.status, c.recording_started = "idle", None
    while True:
        try:
            with db.session() as s:
                ids = [(c.id, c.platform) for c in s.query(db.Creator).filter(db.Creator.auto_record.is_(True))]
            from . import ytguard
            yt_paused = ytguard.seconds_left() > 0
            for cid, platform in ids:
                if cid in RECORDERS or (platform == "youtube" and yt_paused):   # gentle with YouTube
                    continue
                res = check_creator(cid)
                if res and res[0]:
                    start_recording(cid, res[1])
        except Exception as e:
            handlers_log(e)
        time.sleep(CHECK_EVERY)


def handlers_log(e):
    from .jobs import _log_error
    _log_error(f"live monitor: {e!r}")


def live_segment(ctx):
    """One recorded segment -> clips, added to the stream's video."""
    p = ctx.payload
    try:
        handlers.make_clips(ctx)
    finally:
        with db.session() as s:
            v = s.get(db.Video, ctx.video_id)
            if v and not v.thumb:
                thumb = Path(v.folder) / "thumb.jpg"
                if thumb.exists():
                    v.thumb = "thumb.jpg"


HANDLERS = {"live_segment": live_segment}


# ---- API ---------------------------------------------------------------------------------------

def _err(code, msg):
    raise HTTPException(code, msg)


@router.get("/api/creators/resolve")
def resolve(link: str):
    try:
        platform, handle, canon = parse_link(link)
    except ValueError as e:
        _err(400, str(e))
    return {"platform": platform, "handle": handle, "link": canon, "name": resolve_name(platform, handle)}


@router.post("/api/creators")
def create_creator(body: dict = Body(...)):
    try:
        platform, handle, canon = parse_link(body.get("link"))
    except ValueError as e:
        _err(400, str(e))
    name = (body.get("name") or "").strip()[:60] or handle.lstrip("@")
    with db.session() as s:
        if s.query(db.Creator).filter(db.Creator.platform == platform, db.Creator.handle == handle).first():
            _err(400, "You already have a workspace for this channel.")
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .") or handle.strip("@")
        folder = handlers.library() / "creators" / safe
        n = 2
        while folder.exists():
            folder = handlers.library() / "creators" / f"{safe} ({n})"
            n += 1
        folder.mkdir(parents=True)
        c = db.Creator(name=name, platform=platform, handle=handle, link=canon, folder=str(folder),
                       options=json.dumps({}))
        s.add(c)
        s.flush()
        from .server import ser_creator
        return ser_creator(c, s)


@router.get("/api/creators/{cid}")
def get_creator(cid: int):
    from .server import ser_creator
    with db.session() as s:
        c = s.get(db.Creator, cid)
        if not c:
            _err(404, "Creator not found.")
        out = ser_creator(c, s)
        out["videos"] = s.query(db.Video).filter(db.Video.creator_id == cid).count()
        accts = s.query(db.Account).filter((db.Account.creator_id == cid) | (db.Account.creator_id.is_(None))).all()
        out["accounts"] = [{"id": a.id, "platform": a.platform, "name": a.name, "shared": a.creator_id is None} for a in accts]
        rec = RECORDERS.get(cid)
        out["recording_video_id"] = rec.video_id if rec else None
        out["default_options"] = handlers.clip_options(cid)
        return out


@router.patch("/api/creators/{cid}")
def update_creator(cid: int, body: dict = Body(...)):
    from .server import _clean_options, ser_creator
    with db.session() as s:
        c = s.get(db.Creator, cid)
        if not c:
            _err(404, "Creator not found.")
        if "name" in body:
            c.name = (str(body["name"]).strip() or c.name)[:60]
        if "auto_record" in body:
            c.auto_record = bool(body["auto_record"])
        if "options" in body:
            o = _clean_options(body["options"] or {})
            seg = (body["options"] or {}).get("segment_minutes")
            if seg not in (None, ""):
                try:
                    seg = int(seg)
                except (TypeError, ValueError):
                    _err(400, "Segment length must be a number of minutes.")
                if not 2 <= seg <= 30:
                    _err(400, "Segment length must be between 2 and 30 minutes.")
                o["segment_minutes"] = seg
            c.options = json.dumps(dict(db.loads(c.options, {}) or {}, **o))
        out = ser_creator(c, s)
    if body.get("auto_record"):
        threading.Thread(target=_check_and_start, args=(cid,), daemon=True).start()
    return out


def _check_and_start(cid):
    res = check_creator(cid)
    if res and res[0] and cid not in RECORDERS:
        start_recording(cid, res[1])


@router.post("/api/creators/{cid}/check")
def check_now(cid: int):
    res = check_creator(cid)
    if res is None:
        _err(404, "Creator not found.")
    is_live, title, err = res
    return {"live": is_live, "title": title, "error": err}


@router.post("/api/creators/{cid}/record")
def record_now(cid: int):
    res = check_creator(cid)
    if res is None:
        _err(404, "Creator not found.")
    if not res[0]:
        _err(400, res[2] or "This channel isn't live right now.")
    start_recording(cid, res[1])
    return {"ok": True}


@router.post("/api/creators/{cid}/stop")
def stop_recording(cid: int):
    r = RECORDERS.get(cid)
    if not r:
        with db.session() as s:
            c = s.get(db.Creator, cid)
            if c:
                c.status = "idle"
        return {"ok": True, "was_recording": False}
    r.stop()
    return {"ok": True, "was_recording": True}


@router.delete("/api/creators/{cid}")
def delete_creator(cid: int):
    r = RECORDERS.get(cid)
    if r:
        r.stop()
    with db.session() as s:
        c = s.get(db.Creator, cid)
        if not c:
            _err(404, "Creator not found.")
        for v in s.query(db.Video).filter(db.Video.creator_id == cid):
            v.creator_id = None      # keep the videos; they move to "No creator"
        s.query(db.Clip).filter(db.Clip.creator_id == cid).update({"creator_id": None})
        s.query(db.Account).filter(db.Account.creator_id == cid).update({"creator_id": None})
        s.delete(c)
    return {"ok": True}
