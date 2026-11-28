"""Paths and constants. Everything personal (database, key, videos) lives outside the code."""
import os
from pathlib import Path

APP_NAME = "PeakCut"
ROOT = Path(__file__).resolve().parent.parent          # the AIClipper folder
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

# Database + logs. Override with PEAKCUT_DATA (the tests do this).
DATA_DIR = Path(os.environ.get("PEAKCUT_DATA") or (ROOT / "data"))
# Secrets (AI key, OAuth tokens) are kept in the user profile, never in the project folder.
SECRETS_DIR = Path(os.environ.get("PEAKCUT_SECRETS") or
                   Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "PeakCut")
DEFAULT_LIBRARY = ROOT / "library"


def load_dotenv():
    """Read KEY=VALUE lines from .env (developer app client IDs for posting)."""
    f = ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()

HOST = "127.0.0.1"
PORT = int(os.environ.get("PEAKCUT_PORT") or 8765)   # set PEAKCUT_PORT in .env if 8765 is taken
BASE_URL = f"http://{HOST}:{PORT}"
