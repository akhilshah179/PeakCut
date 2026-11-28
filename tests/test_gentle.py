"""Gentle YouTube handling: no duplicate jobs, 30-minute pause after a bot check, pacing, yt-dlp update.
Nothing here talks to YouTube."""
import subprocess
import sys
import time
import types

import pytest

from app import db, handlers, pipeline, ytguard
from app.jobs import JobFailed


@pytest.fixture()
def app(client):
    from app import server
    ran = []

    def fake_make_clips(ctx):
        ran.append(ctx.payload["source"])
        ctx.set_result({"video_id": None})

    server.queue.handlers["make_clips"] = fake_make_clips
    client.ran = ran
    yield client
    ytguard.pause(0)


@pytest.mark.parametrize("link,key", [
    ("https://www.youtube.com/watch?v=QtxVdC7pBQM&t=30s", "youtube:QtxVdC7pBQM"),
    ("youtu.be/QtxVdC7pBQM?si=abc", "youtube:QtxVdC7pBQM"),
    ("https://m.youtube.com/shorts/QtxVdC7pBQM", "youtube:QtxVdC7pBQM"),
    ("https://www.twitch.tv/videos/123456?t=1h", "twitch:123456"),
])
def test_video_key(link, key):
    assert ytguard.video_key(link) == key


def test_duplicate_job_and_pause_countdown_then_resume(app):
    ytguard.pause(600)
    r = app.post("/api/jobs", json={"link": "https://www.youtube.com/watch?v=QtxVdC7pBQM"})
    assert r.status_code == 200 and r.json()["youtube_paused_seconds"] > 590
    jid = r.json()["id"]
    # same video, different spelling -> "Already processing"
    dup = app.post("/api/jobs", json={"link": "https://youtu.be/QtxVdC7pBQM"})
    assert dup.status_code == 409 and "Already processing" in dup.json()["error"]
    # paused: the job waits in the queue (not failed) and shows the countdown
    time.sleep(2.5)
    j = next(x for x in app.get("/api/jobs?active=1").json() if x["id"] == jid)
    assert j["status"] == "queued" and j["youtube_wait"] > 590 and not app.ran
    assert app.get("/api/youtube/status").json()["paused"] is True
    # pause over -> it runs; after that the same video can be submitted again
    ytguard.pause(0)
    assert app.wait(jid)["status"] == "done"
    assert app.post("/api/jobs", json={"link": "https://youtu.be/QtxVdC7pBQM"}).status_code == 200


def test_bot_check_pauses_youtube_and_is_not_retried(client, monkeypatch):
    ev = '@@{"t": "error", "message": "blocked", "code": "bot_check"}'
    real_popen = subprocess.Popen
    calls = []

    def fake_popen(cmd, **kw):
        calls.append(cmd)
        return real_popen([sys.executable, "-c", f"print({ev!r})"], **kw)

    monkeypatch.setattr(handlers.subprocess, "Popen", fake_popen)
    ctx = types.SimpleNamespace(id=999, proc=None, cancelled=types.SimpleNamespace(is_set=lambda: False))
    with pytest.raises(JobFailed) as e:
        handlers.run_engine(ctx, {}, lambda ev: None)
    assert "isn't a bot" in str(e.value) and "Upload the video file instead" in str(e.value)
    assert len(calls) == 1                       # no automatic retry
    assert 1790 <= ytguard.seconds_left() <= 1800  # paused for 30 minutes
    ytguard.pause(0)


def test_pacer_spaces_requests():
    p = pipeline.Pacer((0.1, 0.15))
    t = time.time()
    for _ in range(3):
        p.wait()
    assert time.time() - t >= 0.2


def test_gentle_ydl_options():
    o = pipeline._ydl_opts(gentle=True)
    assert o["concurrent_fragment_downloads"] == 3 and o["sleep_interval"] == 2 and o["max_sleep_interval"] == 5
    assert o["sleep_interval_requests"] == 2 and pipeline.RANGE_WORKERS == 2
    assert "sleep_interval" not in pipeline._ydl_opts()
    assert isinstance(pipeline._friendly_download_error(Exception("Sign in to confirm you're not a bot")), pipeline.BotCheck)


def test_ytdlp_version_and_update(client, monkeypatch):
    versions = iter(["2026.10.26", "2026.10.26", "2026.11.20"])

    def fake_run(cmd, **kw):
        if "pip" in cmd:
            assert cmd[-3:] == ["install", "-U", "yt-dlp"]
            return subprocess.CompletedProcess(cmd, 0, "Successfully installed yt-dlp", "")
        return subprocess.CompletedProcess(cmd, 0, next(versions) + "\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert client.get("/api/ytdlp").json()["version"] == "2026.10.26"
    r = client.post("/api/ytdlp/update").json()
    assert r["updated"] and r["version"] == "2026.11.20" and "2026.10.26 → 2026.11.20" in r["message"]
