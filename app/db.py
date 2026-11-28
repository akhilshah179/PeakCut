"""SQLite database (SQLAlchemy). Times are stored as local time - this is a single-user desktop app."""
import json
import threading
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text,
                        create_engine, event)
from sqlalchemy.orm import declarative_base, sessionmaker

from . import config

Base = declarative_base()
now = datetime.now


def _j(default):
    return Column(Text, default=lambda: json.dumps(default))


class Setting(Base):
    __tablename__ = "settings"
    key = Column(String, primary_key=True)
    value = Column(Text)


class Creator(Base):
    __tablename__ = "creators"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    platform = Column(String)            # youtube | twitch | kick
    handle = Column(String)
    link = Column(String)
    folder = Column(String)
    auto_record = Column(Boolean, default=False)
    options = _j({})                     # default clip options
    status = Column(String, default="idle")   # idle | recording
    recording_started = Column(DateTime)
    live_title = Column(String)
    last_checked = Column(DateTime)
    last_error = Column(Text)
    created_at = Column(DateTime, default=now)


class Video(Base):
    __tablename__ = "videos"
    id = Column(Integer, primary_key=True)
    creator_id = Column(Integer, ForeignKey("creators.id", ondelete="SET NULL"))
    source_url = Column(Text)
    source_path = Column(Text)
    title = Column(Text)
    channel = Column(String)
    duration = Column(Float)
    folder = Column(Text)
    thumb = Column(Text)
    picked_by_ai = Column(Boolean)
    ai_note = Column(Text)
    made_seconds = Column(Float)
    live = Column(Boolean, default=False)
    created_at = Column(DateTime, default=now)


class Clip(Base):
    __tablename__ = "clips"
    id = Column(Integer, primary_key=True)
    video_id = Column(Integer, ForeignKey("videos.id", ondelete="CASCADE"))
    creator_id = Column(Integer)
    file = Column(Text)
    thumb = Column(Text)
    start = Column(Float)
    end = Column(Float)
    score = Column(Integer)
    hook = Column(Text)
    title = Column(Text)
    description = Column(Text)
    hashtags = _j([])
    category = Column(String)
    reason = Column(Text)
    layout = Column(String)
    caption_text = Column(Text)          # user-edited caption words (None = from transcript)
    created_at = Column(DateTime, default=now)


class Job(Base):
    __tablename__ = "jobs"
    id = Column(Integer, primary_key=True)
    kind = Column(String)                # make_clips | rerender | post | live_segment
    status = Column(String, default="queued")   # queued | running | done | failed | cancelled
    stage = Column(String, default="Waiting")
    progress = Column(Float, default=0)
    detail = Column(Text, default="")
    error = Column(Text)
    payload = _j({})
    result = _j({})
    creator_id = Column(Integer)
    video_id = Column(Integer)
    created_at = Column(DateTime, default=now)
    started_at = Column(DateTime)
    finished_at = Column(DateTime)


class AICall(Base):
    __tablename__ = "ai_calls"
    id = Column(Integer, primary_key=True)
    at = Column(DateTime, default=now)
    creator_id = Column(Integer)
    kind = Column(String)                # pick_clips | titles | live_check | social_caption | test
    provider = Column(String)
    model = Column(String)
    tokens_in = Column(Integer, default=0)
    tokens_out = Column(Integer, default=0)
    duration_ms = Column(Integer, default=0)
    ok = Column(Boolean, default=True)
    error = Column(Text)


class Account(Base):
    __tablename__ = "accounts"
    id = Column(Integer, primary_key=True)
    platform = Column(String)            # youtube | instagram | tiktok
    name = Column(String)
    avatar = Column(Text)
    external_id = Column(String)
    creator_id = Column(Integer)         # None = available to all creators
    created_at = Column(DateTime, default=now)


class Post(Base):
    __tablename__ = "posts"
    id = Column(Integer, primary_key=True)
    clip_id = Column(Integer, ForeignKey("clips.id", ondelete="CASCADE"))
    account_id = Column(Integer)
    platform = Column(String)
    caption = Column(Text)
    scheduled_at = Column(DateTime)
    status = Column(String, default="queued")   # queued | posting | posted | failed | cancelled
    external_id = Column(String)
    url = Column(Text)
    views = Column(Integer, default=0)
    views_updated = Column(DateTime)
    error = Column(Text)
    posted_at = Column(DateTime)
    created_at = Column(DateTime, default=now)


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True)
    at = Column(DateTime, default=now)
    kind = Column(String)                # job_done | job_failed | posted | post_failed | ai_error
    title = Column(Text)
    body = Column(Text)
    link = Column(Text)
    read = Column(Boolean, default=False)


engine = None
SessionLocal = None
_init_lock = threading.Lock()


def init(path=None):
    """Create (or re-create, for tests) the engine and tables."""
    global engine, SessionLocal
    with _init_lock:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = path or (config.DATA_DIR / "peakcut.db")
        engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(engine, "connect")
        def _pragmas(conn, _):
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        Base.metadata.create_all(engine)
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session():
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


# ---- settings (non-secret preferences) ------------------------------------------------------

DEFAULT_SETTINGS = {
    "ai_provider": "gemini",
    "ai_model": "gemini-2.5-flash",
    "ai_base_url": "",                  # for the custom OpenAI-compatible service
    "whisper_model": "base",
    "library_dir": str(config.DEFAULT_LIBRARY),
    "auto_delete_days": 0,              # 0 = never
    "rpm": 0.05,                       # est. earnings per 1000 views (USD)
    "header_links": [],                 # [{"label": "GitHub", "url": "..."}]
    "theme": "light",
    "app_name": config.APP_NAME,
    "posting_paused": False,
    "clip_options": {"clips": 6, "min": 20, "max": 60, "layout": "blur", "captions": True,
                     "caption_style": "yellow", "hook": True, "language": ""},
}


def get_setting(key):
    with session() as s:
        row = s.get(Setting, key)
        if row is None:
            v = DEFAULT_SETTINGS.get(key)
            return json.loads(json.dumps(v))  # copy
        return json.loads(row.value)


def set_setting(key, value):
    with session() as s:
        row = s.get(Setting, key)
        if row is None:
            s.add(Setting(key=key, value=json.dumps(value)))
        else:
            row.value = json.dumps(value)


def all_settings():
    out = {k: get_setting(k) for k in DEFAULT_SETTINGS}
    return out


def notify(kind, title, body="", link=""):
    with session() as s:
        s.add(Notification(kind=kind, title=title, body=body, link=link))


def loads(text, default=None):
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default
