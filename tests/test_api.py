"""API endpoint tests. The clipping engine is replaced by a fast fake here (see test_engine.py for the real one)."""
import json
import shutil
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from app import db, live, secrets, social


def fake_make_clips(ctx):
    """Stands in for the engine: makes a video with two clips (copies of the sample file)."""
    p = ctx.payload
    lib = Path(db.get_setting("library_dir"))
    with db.session() as s:
        v = db.Video(creator_id=p.get("creator_id"), title="Sample video", channel="Chan", duration=12,
                     source_path=str(lib / "sources" / "uploads" / "src.mp4"), picked_by_ai=False,
                     ai_note="No AI key is set, so clips were picked by loudness only.")
        s.add(v)
        s.flush()
        v.folder = str(lib / "No creator" / f"video_{v.id}")
        Path(v.folder).mkdir(parents=True)
        vid = v.id
    ctx.update(video_id=vid, stage="Transcribing", progress=50)
    for i in (1, 2):
        shutil.copy(SAMPLE[0], Path(v.folder) / f"0{i}_clip.mp4")
        with db.session() as s:
            s.add(db.Clip(video_id=vid, creator_id=p.get("creator_id"), file=f"0{i}_clip.mp4", start=i, end=i + 5,
                          score=80 + i, hook="HOOK", title=f"Clip {i}", description="desc",
                          hashtags=json.dumps(["#a", "#b"]), category="funny", reason="why"))
    ctx.set_result({"video_id": vid})
    db.notify("job_done", "2 clips ready", "Sample video", f"/app/videos#video-{vid}")


SAMPLE = [None]


@pytest.fixture()
def app(client):
    from app import server
    SAMPLE[0] = client.sample
    server.queue.handlers["make_clips"] = fake_make_clips
    return client


def make_video(app):
    up = app.post("/api/uploads", json={"name": "v.mp4", "size": 4}).json()
    app.put(f"/api/uploads/{up['id']}?offset=0", content=b"abcd")
    path = app.post(f"/api/uploads/{up['id']}/finish").json()["path"]
    jid = app.post("/api/jobs", json={"upload_path": path}).json()["id"]
    assert app.wait(jid)["status"] == "done"
    return app.get("/api/videos").json()[0]


# ---- layout / home ---------------------------------------------------------------------------

def test_spa_routes_serve_index(app):
    for path in ("/app/home", "/app/videos", "/app/creators/3", "/app/usage", "/app/settings/ai"):
        r = app.get(path)
        assert r.status_code == 200 and "<title>PeakCut</title>" in r.text
    assert app.get("/", follow_redirects=False).headers["location"] == "/app/home"
    assert app.get("/static/vendor/chart.umd.min.js").status_code == 200


def test_bootstrap_and_home_defaults(app):
    b = app.get("/api/bootstrap").json()
    assert b["app_name"] == "PeakCut" and b["creators"] == [] and b["ai"]["ready"] is False
    h = app.get("/api/home").json()
    assert h["cards"] == {"recording": 0, "clips_today": 0, "posted_today": 0, "waiting": 0}
    assert [c["done"] for c in h["checklist"]] == [False, False, False]
    assert len(h["activity"]["days"]) == 14 and h["activity"]["earnings"] == 0


# ---- uploads + jobs ----------------------------------------------------------------------------

def test_chunked_upload(app):
    data = b"x" * 3000
    up = app.post("/api/uploads", json={"name": "../../evil name?.mp4", "size": len(data)}).json()
    assert app.put(f"/api/uploads/{up['id']}?offset=0", content=data[:1000]).json()["received"] == 1000
    r = app.put(f"/api/uploads/{up['id']}?offset=0", content=data[:1000])   # resend = offset mismatch
    assert r.status_code == 409 and r.json()["received"] == 1000
    assert app.post(f"/api/uploads/{up['id']}/finish").status_code == 400      # incomplete
    app.put(f"/api/uploads/{up['id']}?offset=1000", content=data[1000:])
    done = app.post(f"/api/uploads/{up['id']}/finish").json()
    assert done["name"] == "evil name_.mp4"   # no path traversal
    assert Path(done["path"]).read_bytes() == data
    assert app.put("/api/uploads/not-an-id?offset=0", content=b"a").status_code == 400


def test_job_validation(app):
    assert app.post("/api/jobs", json={}).status_code == 400
    r = app.post("/api/jobs", json={"link": "https://example.com/video"})
    assert r.status_code == 400 and "YouTube, Twitch or Kick" in r.json()["error"]
    assert app.post("/api/jobs", json={"upload_path": "C:/Windows/notepad.exe"}).status_code == 400
    assert app.post("/api/jobs", json={"link": "https://youtu.be/x", "options": {"min": 50, "max": 20}}).status_code == 400
    assert app.post("/api/jobs", json={"link": "https://youtu.be/x", "creator_id": 999}).status_code == 400


def test_make_clips_job_and_notification(app):
    v = make_video(app)
    assert v["title"] == "Sample video" and len(v["clips"]) == 2 and v["picked_by_ai"] is False
    assert v["clips"][0]["score"] == 82   # best first
    jobs = app.get("/api/jobs?active=1").json()
    assert jobs[0]["status"] == "done" and jobs[0]["progress"] == 100
    n = app.get("/api/notifications").json()
    assert n and n[0]["kind"] == "job_done"
    assert app.get("/api/bootstrap").json()["unread"] == 1
    app.post("/api/notifications/read")
    assert app.get("/api/bootstrap").json()["unread"] == 0
    assert app.get("/api/home").json()["cards"]["clips_today"] == 2


def test_cancel_finished_job_is_rejected(app):
    v = make_video(app)
    jid = app.get("/api/jobs").json()[0]["id"]
    assert app.post(f"/api/jobs/{jid}/cancel").status_code == 400


# ---- videos & clips ----------------------------------------------------------------------------

def test_clip_actions(app):
    v = make_video(app)
    c = v["clips"][0]
    r = app.get(c["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert app.get(c["url"], headers={"Range": "bytes=0-9"}).status_code == 206
    e = app.patch(f"/api/clips/{c['id']}", json={"title": "New title", "hashtags": "one, #two"}).json()
    assert e["title"] == "New title" and e["hashtags"] == ["#one", "#two"]
    d = app.post(f"/api/clips/{c['id']}/duplicate").json()
    assert d["title"] == "New title (copy)" and d["file"] != c["file"]
    z = app.post("/api/clips/zip", json={"ids": [c["id"], d["id"]]})
    assert z.status_code == 200 and len(zipfile.ZipFile(BytesIO(z.content)).namelist()) == 2
    assert len(zipfile.ZipFile(BytesIO(app.get(f"/api/videos/{v['id']}/zip").content)).namelist()) == 3
    assert app.delete(f"/api/clips/{d['id']}").json()["ok"]
    assert app.get(f"/api/clips/{d['id']}").status_code == 404
    assert app.post("/api/clips/bulk-delete", json={"ids": [c["id"]]}).json()["deleted"] == 1
    assert len(app.get("/api/videos").json()[0]["clips"]) == 1


def test_rerender_validation(app):
    v = make_video(app)
    cid = v["clips"][0]["id"]
    r = app.post(f"/api/clips/{cid}/rerender", json={"start": 1, "end": 1.5})
    assert r.status_code == 400   # source file of the fake video doesn't exist / too short


def test_delete_video_removes_files(app):
    v = make_video(app)
    folder = Path(app.library) / "No creator" / f"video_{v['id']}"
    assert folder.exists()
    assert app.delete(f"/api/videos/{v['id']}").json()["ok"]
    assert not folder.exists() and app.get("/api/videos").json() == []


# ---- settings -----------------------------------------------------------------------------------

def test_settings_validation(app):
    assert app.put("/api/settings", json={"theme": "purple"}).status_code == 400
    assert app.put("/api/settings", json={"header_links": [{"label": "x", "url": "javascript:alert(1)"}]}).status_code == 400
    s = app.put("/api/settings", json={"rpm": "0.08", "header_links": [{"label": "GitHub", "url": "https://github.com/me"}],
                                       "theme": "dark", "app_name": "  "}).json()
    assert s["rpm"] == 0.08 and s["header_links"][0]["label"] == "GitHub" and s["theme"] == "dark" and s["app_name"] == "PeakCut"
    st = app.get("/api/storage").json()
    assert st["free"] > 0 and Path(st["dir"]).samefile(app.library)


# ---- AI -----------------------------------------------------------------------------------------

def test_ai_settings_test_and_usage_logging(app, mock_ai):
    r = app.put("/api/ai", json={"provider": "custom", "base_url": mock_ai, "key": "bad-key", "model": "mock-large"}).json()
    assert r["ready"] and r["key_last4"] == "-key"
    t = app.post("/api/ai/test").json()
    assert not t["ok"] and t["message"].startswith("Invalid AI key")
    assert any(n["kind"] == "ai_error" for n in app.get("/api/notifications").json())
    app.put("/api/ai", json={"provider": "custom", "base_url": mock_ai, "key": "good-key", "model": "broken-model, mock-large"})
    t = app.post("/api/ai/test").json()
    assert t["ok"], t
    assert app.post("/api/ai/models", json={"provider": "custom", "base_url": mock_ai}).json()["models"] == ["mock-large", "mock-small"]
    u = app.get("/api/usage").json()
    assert u["total_calls"] == 3 and u["total_tokens"] == 1234 + 321
    assert [r["ok"] for r in u["recent"]] == [True, False, False]   # newest first: fallback worked after broken-model
    assert len(u["per_day"]) == 30
    # key is not in the API output or the database
    assert "good-key" not in json.dumps(app.get("/api/settings").json())
    with db.session() as s:
        assert not any("good-key" in (row.value or "") for row in s.query(db.Setting))
    assert secrets.get("ai_key") == "good-key"


def test_ai_clear_key(app):
    app.put("/api/ai", json={"provider": "gemini", "key": "AIzaTESTKEY1234", "model": ""})
    assert app.get("/api/bootstrap").json()["ai"]["ready"]
    app.put("/api/ai", json={"provider": "gemini", "clear_key": True})
    assert not app.get("/api/bootstrap").json()["ai"]["ready"]


def test_social_caption_falls_back_without_ai(app):
    v = make_video(app)
    r = app.post(f"/api/clips/{v['clips'][0]['id']}/caption", json={}).json()
    assert r["ai"] is False and "#a" in r["caption"]


# ---- creators -----------------------------------------------------------------------------------

def test_creators_crud(app, monkeypatch):
    monkeypatch.setattr(live, "resolve_name", lambda p, h: "Shroud")
    assert app.get("/api/creators/resolve", params={"link": "https://youtu.be/abc"}).status_code == 400
    r = app.get("/api/creators/resolve", params={"link": "twitch.tv/Shroud/videos"}).json()
    assert r == {"platform": "twitch", "handle": "shroud", "link": "https://www.twitch.tv/shroud", "name": "Shroud"}
    c = app.post("/api/creators", json={"link": "twitch.tv/shroud", "name": "Shroud"}).json()
    assert Path(c["folder"]).is_dir()
    assert app.post("/api/creators", json={"link": "https://www.twitch.tv/shroud"}).status_code == 400   # duplicate
    assert app.patch(f"/api/creators/{c['id']}", json={"options": {"segment_minutes": 99}}).status_code == 400
    u = app.patch(f"/api/creators/{c['id']}", json={"options": {"clips": 3, "segment_minutes": 4}, "name": "S"}).json()
    assert u["options"]["clips"] == 3 and u["name"] == "S"
    g = app.get(f"/api/creators/{c['id']}").json()
    assert g["default_options"]["clips"] == 3 and g["default_options"]["segment_minutes"] == 4
    assert app.get("/api/bootstrap").json()["creators"][0]["name"] == "S"
    jid = app.post("/api/jobs", json={"link": "https://youtu.be/x", "creator_id": c["id"]}).json()["id"]
    app.wait(jid)
    assert app.delete(f"/api/creators/{c['id']}").json()["ok"]
    assert app.get("/api/bootstrap").json()["creators"] == []


def test_record_now_when_not_live(app, monkeypatch):
    monkeypatch.setattr(live, "check_live", lambda c: (False, None))
    monkeypatch.setattr(live, "resolve_name", lambda p, h: h)
    c = app.post("/api/creators", json={"link": "kick.com/someone"}).json()
    r = app.post(f"/api/creators/{c['id']}/record")
    assert r.status_code == 400 and "isn't live" in r.json()["error"]
    assert app.post(f"/api/creators/{c['id']}/check").json() == {"live": False, "title": None, "error": None}


@pytest.mark.parametrize("link,expected", [
    ("youtube.com/@MrBeast", ("youtube", "@MrBeast")),
    ("https://www.youtube.com/channel/UCX6OQ3DkcsbYNE6H8uQQuVA", ("youtube", "channel/UCX6OQ3DkcsbYNE6H8uQQuVA")),
    ("https://m.twitch.tv/xqc", ("twitch", "xqc")),
    ("kick.com/Trainwreckstv/", ("kick", "trainwreckstv")),
])
def test_parse_link(link, expected):
    assert live.parse_link(link)[:2] == expected


# ---- connected apps + posting -------------------------------------------------------------------

def connect_youtube(app):
    r = app.get("/api/oauth/youtube/start", follow_redirects=False)
    assert r.status_code in (302, 307)
    state = r.headers["location"].split("state=")[1].split("&")[0]
    assert app.get("/api/oauth/youtube/callback", params={"code": "c", "state": "wrong"}).status_code == 400
    ok = app.get("/api/oauth/youtube/callback", params={"code": "c", "state": state})
    assert ok.status_code == 200 and "Connected Test Channel" in ok.text
    return app.get("/api/accounts").json()["accounts"][-1]


def run_due_posts(app):
    from app import server
    n = social.schedule_due(server.queue)
    deadline = time.time() + 20
    while time.time() < deadline:
        if not app.get("/api/posts", params={"status": "posting"}).json():
            break
        time.sleep(0.05)
    return n


def test_youtube_connect_post_and_views(app, platforms):
    acct = connect_youtube(app)
    assert acct["name"] == "Test Channel"
    assert secrets.get(f"account:{acct['id']}")["refresh_token"] == "yt-refresh"
    v = make_video(app)
    cid = v["clips"][0]["id"]
    r = app.post("/api/posts", json={"clip_ids": [cid], "account_ids": [acct["id"]], "captions": {str(cid): "Hello #x"}})
    assert r.json()["created"] == 1
    assert app.get("/api/home").json()["cards"]["waiting"] == 1
    assert run_due_posts(app) == 1
    p = app.get("/api/posts").json()[0]
    assert p["status"] == "posted", p
    assert p["url"] == "https://www.youtube.com/shorts/ytvid1"
    assert platforms["yt_bytes"] == Path(app.sample).stat().st_size
    meta = platforms["uploads"]["1"]["meta"]
    assert meta["snippet"]["title"].endswith("#Shorts") and meta["snippet"]["description"] == "Hello #x"
    assert any(n["kind"] == "posted" for n in app.get("/api/notifications").json())
    assert app.post("/api/stats/refresh").json()["updated"] == 1
    a = app.get("/api/home").json()["activity"]
    assert a["views"] == 1500 and a["total_posted"] == 1
    app.put("/api/settings", json={"rpm": 2})
    assert app.get("/api/home").json()["activity"]["earnings"] == 3.0


def test_post_failure_is_reported(app, platforms):
    acct = connect_youtube(app)
    v = make_video(app)
    platforms["fail_upload"] = True
    app.post("/api/posts", json={"clip_ids": [v["clips"][0]["id"]], "account_ids": [acct["id"]]})
    run_due_posts(app)
    p = app.get("/api/posts").json()[0]
    assert p["status"] == "failed" and "quota" in p["error"].lower()
    assert any(n["kind"] == "post_failed" for n in app.get("/api/notifications").json())
    platforms["fail_upload"] = False
    assert app.post(f"/api/posts/{p['id']}/retry").json()["ok"]
    run_due_posts(app)
    assert app.get("/api/posts").json()[0]["status"] == "posted"


def test_instagram_token_and_reel(app, platforms):
    assert app.post("/api/accounts/token", json={"platform": "instagram", "token": "short"}).status_code == 400
    a = app.post("/api/accounts/token", json={"platform": "instagram", "token": "IGAA" + "x" * 30}).json()
    assert a["name"] == "@testgram"
    v = make_video(app)
    app.post("/api/posts", json={"clip_ids": [v["clips"][0]["id"]], "account_ids": [a["id"]]})
    run_due_posts(app)
    p = app.get("/api/posts").json()[0]
    assert p["status"] == "posted" and p["url"] == "https://www.instagram.com/reel/media99/", p["error"]
    assert platforms["ig_bytes"] == Path(app.sample).stat().st_size


def test_tiktok_oauth_and_post(app, platforms):
    r = app.get("/api/oauth/tiktok/start", follow_redirects=False)
    state = r.headers["location"].split("state=")[1].split("&")[0]
    assert "Connected TT User" in app.get("/api/oauth/tiktok/callback", params={"code": "c", "state": state}).text
    acct = app.get("/api/accounts").json()["accounts"][0]
    v = make_video(app)
    app.post("/api/posts", json={"clip_ids": [v["clips"][0]["id"]], "account_ids": [acct["id"]]})
    run_due_posts(app)
    p = app.get("/api/posts").json()[0]
    assert p["status"] == "posted" and "7300000001" in p["url"]
    assert platforms["tt_bytes"] == Path(app.sample).stat().st_size


def test_schedule_pause_and_cancel(app, platforms):
    acct = connect_youtube(app)
    v = make_video(app)
    ids = [c["id"] for c in v["clips"]]
    assert app.post("/api/posts", json={"clip_ids": ids, "account_ids": [acct["id"]], "schedule_at": "2001-01-01T10:00"}).status_code == 400
    from datetime import datetime, timedelta
    when = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    r = app.post("/api/posts", json={"clip_ids": ids, "account_ids": [acct["id"]], "schedule_at": when, "spacing_minutes": 30}).json()
    assert r["created"] == 2
    posts = sorted(app.get("/api/posts").json(), key=lambda p: p["scheduled_at"])
    t0, t1 = (datetime.fromisoformat(p["scheduled_at"]) for p in posts)
    assert t1 - t0 == timedelta(minutes=30)
    assert run_due_posts(app) == 0   # not due yet
    assert app.delete(f"/api/posts/{posts[0]['id']}").json()["ok"]
    # paused: due posts wait
    app.put("/api/settings", json={"posting_paused": True})
    app.post("/api/posts", json={"clip_ids": ids[:1], "account_ids": [acct["id"]]})
    assert run_due_posts(app) == 0
    app.put("/api/settings", json={"posting_paused": False})
    assert run_due_posts(app) == 1


def test_expired_token_is_refreshed(app, platforms):
    acct = connect_youtube(app)
    t = secrets.get(f"account:{acct['id']}")
    t.update(access_token="expired-token", expires_at=time.time() - 10)
    secrets.put(f"account:{acct['id']}", t)
    v = make_video(app)
    app.post("/api/posts", json={"clip_ids": [v["clips"][0]["id"]], "account_ids": [acct["id"]]})
    run_due_posts(app)
    assert app.get("/api/posts").json()[0]["status"] == "posted"
    assert secrets.get(f"account:{acct['id']}")["access_token"] == "yt-refreshed"


def test_oauth_start_needs_setup(app, monkeypatch):
    monkeypatch.delenv("YOUTUBE_CLIENT_ID")
    r = app.get("/api/oauth/youtube/start")
    assert r.status_code == 400 and "YOUTUBE_CLIENT_ID" in r.text
    plats = {p["id"]: p for p in app.get("/api/accounts").json()["platforms"]}
    assert plats["youtube"]["configured"] is False and plats["tiktok"]["configured"] is True
