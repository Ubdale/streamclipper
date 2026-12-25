"""Tiny SQLite layer: jobs, clips, settings."""
import json, os, sqlite3, threading, time
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
(DATA / "clips").mkdir(exist_ok=True)
(DATA / "work").mkdir(exist_ok=True)
(DATA / "uploads").mkdir(exist_ok=True)
_path = DATA / "clipper.db"
_lock = threading.RLock()
_con = sqlite3.connect(_path, check_same_thread=False)
_con.row_factory = sqlite3.Row
os.chmod(_path, 0o600)  # holds the account tokens
_con.executescript("""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, url TEXT, title TEXT, channel TEXT, status TEXT, step TEXT,
  progress INTEGER DEFAULT 0, rights TEXT, credit TEXT, error TEXT, created REAL);
CREATE TABLE IF NOT EXISTS clips(
  id INTEGER PRIMARY KEY, job_id INTEGER, token TEXT, start REAL, "end" REAL, score REAL,
  title TEXT, description TEXT, music INTEGER, layout TEXT, publish_at REAL,
  yt_state TEXT DEFAULT 'waiting', yt_id TEXT, yt_at REAL, yt_error TEXT,
  ig_state TEXT DEFAULT 'waiting', ig_id TEXT, ig_error TEXT,
  attempts INTEGER DEFAULT 0, retry_at REAL DEFAULT 0, created REAL);
""")

DEFAULTS = dict(
    clips_per_stream=5, min_len=20, max_len=58, hours_between_posts=3, live_minutes=60,
    language="", hashtags="#shorts #clips", permitted=[], auto_publish=True, check_minutes=20,
    made_for_kids=False, avoid_music=True, gemini_key="", gemini_model="gemini-flash-latest",
    google_client_id="", google_client_secret="", yt_refresh="", yt_channel_id="", yt_channel="",
    ig_token="", ig_user_id="", ig_username="", ig_refreshed=0, session_key="",
    ig_app_id="", ig_app_secret="")


def q(sql, *a):
    with _lock:
        return [dict(r) for r in _con.execute(sql, a).fetchall()]


def one(sql, *a):
    r = q(sql, *a)
    return r[0] if r else None


def run(sql, *a):
    with _lock:
        cur = _con.execute(sql, a)
        _con.commit()
        return cur.lastrowid


def update(table, id_, **kw):
    cols = ", ".join(f'"{k}"=?' for k in kw)
    run(f"UPDATE {table} SET {cols} WHERE id=?", *kw.values(), id_)


def insert(table, **kw):
    kw.setdefault("created", time.time())
    cols = ", ".join(f'"{k}"' for k in kw)
    return run(f"INSERT INTO {table}({cols}) VALUES({','.join('?' * len(kw))})", *kw.values())


def settings():
    s = dict(DEFAULTS)
    s.update({r["k"]: json.loads(r["v"]) for r in q("SELECT * FROM settings")})
    return s


def save(**kw):
    for k, v in kw.items():
        run("INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, json.dumps(v))
