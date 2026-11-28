"""Activity numbers for the Home page."""
from datetime import datetime, timedelta

from sqlalchemy import func

from . import db


def activity(days=14):
    start = datetime.combine(datetime.now().date(), datetime.min.time()) - timedelta(days=days - 1)
    labels = [(start + timedelta(days=i)).date() for i in range(days)]
    made = {d: 0 for d in labels}
    posted = {d: 0 for d in labels}
    with db.session() as s:
        for (at,) in s.query(db.Clip.created_at).filter(db.Clip.created_at >= start):
            made[at.date()] = made.get(at.date(), 0) + 1
        for (at,) in s.query(db.Post.posted_at).filter(db.Post.status == "posted", db.Post.posted_at >= start):
            posted[at.date()] = posted.get(at.date(), 0) + 1
        total_clips = s.query(func.count(db.Clip.id)).scalar()
        total_posted = s.query(func.count(db.Post.id)).filter(db.Post.status == "posted").scalar()
        views = int(s.query(func.coalesce(func.sum(db.Post.views), 0)).filter(db.Post.status == "posted").scalar())
        last_views = s.query(func.max(db.Post.views_updated)).scalar()
    rpm = float(db.get_setting("rpm") or 0)
    return {"days": [d.isoformat() for d in labels], "made": [made[d] for d in labels],
            "posted": [posted[d] for d in labels], "total_clips": total_clips, "total_posted": total_posted,
            "views": views, "earnings": round(views / 1000 * rpm, 2), "rpm": rpm,
            "views_updated": last_views.isoformat(timespec="minutes") if last_views else None}
