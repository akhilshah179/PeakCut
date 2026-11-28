"""Runs the real clipping engine end to end (ffmpeg + Whisper). Slower: ~20-60 s."""
from pathlib import Path

import pytest

from app import db
from app.engine import edited_words


def test_edited_words_keeps_timing_when_counts_match():
    words = [{"start": 1.0, "end": 1.4, "word": " hello"}, {"start": 1.5, "end": 1.9, "word": " world"},
             {"start": 9.0, "end": 9.5, "word": " outside"}]
    out = edited_words(words, 0.5, 2.5, "HI THERE")
    assert [w["word"] for w in out] == [" HI", " THERE", " outside"]
    assert out[0]["start"] == 1.0 and out[1]["end"] == 1.9


def test_edited_words_spreads_new_word_count():
    words = [{"start": 1.0, "end": 2.0, "word": " a"}, {"start": 2.0, "end": 3.0, "word": " b"}]
    out = edited_words(words, 0, 4, "one two three four")
    assert len(out) == 4 and out[0]["start"] == 1.0 and out[-1]["end"] <= 3.0


@pytest.mark.slow
def test_real_engine_make_and_rerender(client, mock_ai):
    """Upload -> transcribe -> AI pick (mock) -> render -> re-render with edited captions."""
    data = Path(client.sample).read_bytes()
    up = client.post("/api/uploads", json={"name": "sample.mp4", "size": len(data)}).json()
    client.put(f"/api/uploads/{up['id']}?offset=0", content=data)
    path = client.post(f"/api/uploads/{up['id']}/finish").json()["path"]
    client.put("/api/ai", json={"provider": "custom", "base_url": mock_ai, "key": "good-key", "model": "mock-large"})
    db.set_setting("whisper_model", "tiny")
    jid = client.post("/api/jobs", json={"upload_path": path, "options": {"clips": 2, "min": 5, "max": 8}}).json()["id"]
    j = client.wait(jid, timeout=600)
    assert j["status"] == "done", j
    v = client.get("/api/videos").json()[0]
    assert v["duration"] == pytest.approx(12, abs=0.5) and v["thumb_url"]
    assert v["clips"], "no clips were made"
    c = v["clips"][0]
    assert 5 <= c["duration"] <= 8.5
    assert client.get(c["url"]).status_code == 200 and client.get(c["thumb_url"]).status_code == 200
    assert client.get("/api/notifications").json()[0]["title"].endswith("clips ready")
    usage = client.get("/api/usage").json()
    assert usage["by_kind"][0]["kind"] == "pick_clips"
    r = client.post(f"/api/clips/{c['id']}/rerender", json={"start": 1, "end": 7, "hook": "NEW HOOK", "layout": "crop",
                                                         "caption_text": "edited words here"}).json()
    j = client.wait(r["id"], timeout=300)
    assert j["status"] == "done", j
    c2 = client.get(f"/api/clips/{c['id']}").json()
    assert c2["hook"] == "NEW HOOK" and c2["layout"] == "crop" and c2["start"] == 1 and c2["file"] != c["file"]
    assert c2["caption_text"] == "edited words here"
