"""Being gentle with YouTube: one identity per video (no duplicate jobs) and a 30-minute pause of all
YouTube work after a "confirm you're not a bot" block. Retrying straight away only extends the block."""
import re
import time
from urllib.parse import parse_qs, urlparse

from . import db

PAUSE_SECONDS = 30 * 60
BOT_CHECK_MSG = ("YouTube asked to confirm this computer isn't a bot, so PeakCut has paused YouTube downloads for "
                 "30 minutes (retrying now would only make the block last longer). Upload the video file instead, "
                 "or try the link again after the pause.")


def is_youtube(link):
    return bool(re.search(r"(^|[/.])(youtube\.com|youtu\.be)(/|$)", link or "", re.I))


def video_key(link):
    """A stable identity for a video link, so the same video isn't processed twice at once."""
    t = (link or "").strip()
    if not re.match(r"^https?://", t, re.I):
        t = "https://" + t
    u = urlparse(t)
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return "youtube:" + u.path.strip("/").split("/")[0]
    if host.endswith("youtube.com"):
        v = parse_qs(u.query).get("v")
        if v:
            return "youtube:" + v[0]
        m = re.match(r"^/(?:shorts|live|embed|v)/([\w-]{6,})", u.path)
        if m:
            return "youtube:" + m.group(1)
    m = re.match(r"^/videos/(\d+)", u.path)
    if host.endswith("twitch.tv") and m:
        return "twitch:" + m.group(1)
    return f"{host}{u.path.rstrip('/')}".lower()


def paused_until():
    return float(db.get_setting("youtube_paused_until") or 0)


def seconds_left():
    return max(0, int(paused_until() - time.time()))


def pause(seconds=PAUSE_SECONDS):
    db.set_setting("youtube_paused_until", time.time() + seconds)


def status():
    left = seconds_left()
    return {"paused": left > 0, "seconds_left": left, "until": paused_until() if left else None}


def job_is_youtube(payload):
    return bool(payload.get("is_url")) and is_youtube(payload.get("source"))
