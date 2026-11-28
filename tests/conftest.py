import itertools
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

# Isolate everything BEFORE the app is imported: temp database, temp secret store, no background loops.
TMP = Path(tempfile.mkdtemp(prefix="peakcut_test_"))
os.environ["PEAKCUT_DATA"] = str(TMP / "data")
os.environ["PEAKCUT_SECRETS"] = str(TMP / "secrets")
os.environ["PEAKCUT_NO_SERVICES"] = "1"
os.environ["PEAKCUT_POLL_SECONDS"] = "0.05"
for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "INSTAGRAM_APP_ID", "INSTAGRAM_APP_SECRET",
          "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"):
    os.environ[k] = "test-" + k.lower()

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402

_n = itertools.count()


@pytest.fixture(scope="session")
def sample_video():
    """A 12 s 640x360 test video with a loud beep in the middle."""
    out = TMP / "sample.mp4"
    if not out.exists():
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=12",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
                        "-af", "volume='if(between(t,5,8),1.0,0.05)':eval=frame",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)],
                       check=True)
    return out


@pytest.fixture()
def fresh_db():
    db.init(TMP / f"db_{next(_n)}.sqlite")
    lib = TMP / f"library_{next(_n)}"
    db.set_setting("library_dir", str(lib))
    from app import secrets
    secrets.put("ai_key", None)
    return lib


def wait_job(client, jid, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {jid} did not finish: {j}")


@pytest.fixture()
def client(fresh_db, sample_video):
    from app import server
    with TestClient(server.app) as c:
        c.library = fresh_db
        c.sample = sample_video
        c.wait = lambda jid, timeout=30: wait_job(c, jid, timeout)
        yield c


@pytest.fixture(scope="session")
def mock_ai():
    import mock_ai as m
    srv = m.serve(0)
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


@pytest.fixture()
def platforms():
    import mock_platforms as mp
    from app import social
    srv = mp.start()
    old = dict(social.EP)
    social.EP.update(mp.endpoints(srv.server_port))
    mp.STATE.update(uploads={}, yt_bytes=0, ig_bytes=0, tt_bytes=0, log=[], fail_upload=False)
    yield mp.STATE
    social.EP.update(old)
    srv.shutdown()
