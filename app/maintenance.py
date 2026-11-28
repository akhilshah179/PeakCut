"""Housekeeping: auto-delete old source videos, clear stale uploads."""
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import db, handlers


def cleanup_once():
    days = int(db.get_setting("auto_delete_days") or 0)
    removed = 0
    lib = handlers.library()
    sources = (lib / "sources").resolve()
    if days > 0:
        cutoff = datetime.now() - timedelta(days=days)
        with db.session() as s:
            busy = {j.video_id for j in s.query(db.Job).filter(db.Job.status.in_(("queued", "running")))}
            for v in s.query(db.Video).filter(db.Video.created_at < cutoff, db.Video.source_path.isnot(None)):
                p = Path(v.source_path)
                if v.id in busy or not p.exists() or sources not in p.resolve().parents:
                    continue   # only delete files PeakCut downloaded/received itself
                p.unlink(missing_ok=True)
                removed += 1
    # unfinished uploads older than a day
    up = lib / "sources" / "uploads"
    if up.exists():
        for f in list(up.glob("*.part")) + list(up.glob("*.json")):
            if time.time() - f.stat().st_mtime > 86400:
                f.unlink(missing_ok=True)
    return removed


def cleanup_loop(queue):
    while True:
        try:
            cleanup_once()
        except Exception:
            pass
        time.sleep(3600)
