"""Web panel and API."""
import hmac, html, os, re, secrets, shutil, time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import db, publish, worker

USERNAME = os.environ.get("APP_USERNAME", "").strip() or "admin"
PASSWORD = os.environ.get("APP_PASSWORD", "")
if len(PASSWORD) < 12:
    raise SystemExit("Set APP_PASSWORD to at least 12 characters")
SECRET = ("gemini_key", "google_client_secret", "yt_refresh", "ig_token", "session_key", "ig_app_secret")
COOKIE, REMEMBER, SESSION = "clipper_session", 30 * 86400, 86400
EDITABLE = {"clips_per_stream": (1, 20), "min_len": (8, 60), "max_len": (15, 90), "hours_between_posts": (0, 168),
            "live_minutes": (5, 720), "check_minutes": (5, 1440), "language": str, "hashtags": str,
            "gemini_model": str, "gemini_key": str, "google_client_id": str, "google_client_secret": str,
            "ig_app_id": str, "ig_app_secret": str,
            "permitted": list, "auto_publish": bool, "made_for_kids": bool, "avoid_music": bool}
KEY_SHAPE = {"google_client_id": (re.compile(r"[\w.-]+\.apps\.googleusercontent\.com"),
                                  "The Google client ID ends in .apps.googleusercontent.com"),
             "ig_app_id": (re.compile(r"[0-9]{6,25}"), "The Instagram app ID is a long number")}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
VIDEO = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".flv"}
STATIC = Path(__file__).parent / "static"
_states = {}


def _sign(expires):
    """Changing APP_USERNAME or APP_PASSWORD changes the signature, which signs every browser out."""
    key = db.settings()["session_key"]
    if not key:
        key = secrets.token_urlsafe(32)
        db.save(session_key=key)
    return hmac.new(key.encode(), f"{expires}:{USERNAME}:{PASSWORD}".encode(), "sha256").hexdigest()


def signed_in(request: Request):
    expires, _, sig = request.cookies.get(COOKIE, "").partition(".")
    return (re.fullmatch(r"[0-9]{1,12}", expires) is not None and int(expires) > time.time()
            and hmac.compare_digest(sig.encode(), _sign(expires).encode()))


def same_site(request: Request):
    # other sites can't set this header, so they can't act through a signed-in browser
    if request.method != "GET" and request.headers.get("x-clipper") != "1":
        raise HTTPException(403, "Missing header")


def owner(request: Request):
    if not signed_in(request):
        if request.url.path.startswith("/api/"):
            raise HTTPException(401, "Please log in")
        raise HTTPException(303, headers={"Location": "/login"})
    same_site(request)


auth = [Depends(owner)]


@app.on_event("startup")
def _start():
    if os.environ.get("NO_WORKER") != "1":
        worker.start()


@app.get("/", dependencies=auth)
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/login")
def login_page(request: Request):
    if signed_in(request):
        return RedirectResponse("/", 303)
    return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-store"})


@app.post("/api/login", dependencies=[Depends(same_site)])
def login(response: Response, username: str = Body(), password: str = Body(), remember: bool = Body(False)):
    user_ok = hmac.compare_digest(username.strip().encode(), USERNAME.encode())
    if not hmac.compare_digest(password.encode(), PASSWORD.encode()) or not user_ok:
        time.sleep(1)
        raise HTTPException(401, "Wrong username or password")
    # without "remember me" the browser drops the cookie when it closes, and it ends after a day anyway
    expires = str(int(time.time()) + (REMEMBER if remember else SESSION))
    # Lax, not Strict: the cookie must survive the trip back from Google's sign-in
    response.set_cookie(COOKIE, f"{expires}.{_sign(expires)}", max_age=REMEMBER if remember else None, httponly=True,
                        samesite="lax", secure=publish.PUBLIC.startswith("https://"))
    return {"ok": True}


@app.post("/api/logout", dependencies=auth)
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><title>{t}</title>
<body style="font:17px/1.6 system-ui;max-width:640px;margin:60px auto;padding:0 20px"><h1>{t}</h1>{b}"""


# Google asks for a home page and a privacy policy before an app can leave "Testing".
@app.get("/about", response_class=HTMLResponse)
def about():
    return PAGE.format(t="StreamClipper", b="<p>A private tool that its owner uses to cut short clips from streams they "
                       "own or have permission to use, and to upload them to the owner's own YouTube and Instagram "
                       "accounts.</p><p><a href=/privacy>Privacy policy</a></p>")


@app.get("/privacy", response_class=HTMLResponse)
def privacy():
    return PAGE.format(t="Privacy policy", b="<p>This tool has one user: its owner. It stores that owner's YouTube and "
                       "Instagram access tokens on the owner's own server, and uses them only to upload the owner's "
                       "clips and to read their status. YouTube and Instagram account data is not sold, shared or used for "
                       "anything else. The owner can disconnect an account in the tool at any time, which deletes its "
                       "token, or revoke access at "
                       "<a href=https://myaccount.google.com/permissions>Google</a>.</p><p>It uses YouTube API Services: "
                       "<a href=https://www.youtube.com/t/terms>YouTube Terms</a>, "
                       "<a href=https://policies.google.com/privacy>Google Privacy Policy</a>.</p>")


@app.api_route("/media/{name}", methods=["GET", "HEAD"])
def media(name: str):
    """Public because Instagram fetches from here. Names are 192-bit random."""
    p = db.DATA / "clips" / name
    if not re.fullmatch(r"[\w-]{32}\.(mp4|jpg)", name) or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/state", dependencies=auth)
def state():
    s = db.settings()
    pub = {k: v for k, v in s.items() if k not in SECRET}
    pub.update({f"has_{k}": bool(s[k]) for k in SECRET})
    return dict(settings=pub, public_url=publish.PUBLIC, now=time.time(),
                jobs=db.q("SELECT * FROM jobs ORDER BY id DESC LIMIT 30"),
                clips=db.q("SELECT * FROM clips WHERE job_id IN (SELECT id FROM jobs ORDER BY id DESC LIMIT 30) "
                           "ORDER BY job_id DESC, score DESC"))


@app.post("/api/jobs", dependencies=auth)
def add(url: str = Body(embed=True)):
    url = url.strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise HTTPException(400, "Paste a full link that starts with https://")
    jid = db.insert("jobs", url=url, status="queued", step="Waiting its turn")
    worker.wake.set()
    return {"id": jid}


@app.post("/api/upload", dependencies=auth)
async def upload(request: Request, name: str):
    """The file is the raw request body, written straight to disk so its size never touches memory."""
    ext = Path(name).suffix.lower()
    if ext not in VIDEO:
        raise HTTPException(400, "Choose a video file: " + ", ".join(sorted(x[1:] for x in VIDEO)))
    await run_in_threadpool(worker.sweep_uploads)
    size = request.headers.get("content-length", "")
    if not size.isdigit() or size == "0":
        raise HTTPException(400, "The file is empty")
    folder = db.DATA / "uploads"
    if int(size) + 2 * 2**30 > shutil.disk_usage(folder).free:
        raise HTTPException(413, "Not enough free disk space on the server for this file")
    p = folder / (secrets.token_urlsafe(24) + ext)
    try:
        with p.open("wb") as f:
            async for chunk in request.stream():
                await run_in_threadpool(f.write, chunk)
        jid = db.insert("jobs", url=f"upload:{p.name}", title=Path(name).stem[:200], status="queued",
                        step="Waiting its turn")
    except BaseException:  # includes the browser going away half-way
        p.unlink(missing_ok=True)
        raise
    worker.wake.set()
    return {"id": jid}


def _job(jid):
    return db.one("SELECT * FROM jobs WHERE id=?", jid) or _404()


def _404():
    raise HTTPException(404)


@app.post("/api/jobs/{jid}/confirm", dependencies=auth)
def confirm(jid: int):
    """The owner states they have the rights to this stream."""
    if _job(jid)["status"] != "needs_ok":
        raise HTTPException(409, "This stream is not waiting for confirmation")
    db.update("jobs", jid, rights="confirmed", status="done")
    worker.schedule(jid)
    return {"ok": True}


@app.post("/api/jobs/{jid}/publish", dependencies=auth)
def publish_job(jid: int):
    if _job(jid)["rights"] not in ("own", "permitted", "cc", "confirmed"):
        raise HTTPException(409, "Confirm the rights first")
    worker.schedule(jid)
    return {"ok": True}


@app.post("/api/jobs/{jid}/retry", dependencies=auth)
def retry_job(jid: int):
    if _job(jid)["status"] != "failed":
        raise HTTPException(409, "Only failed streams can be retried")
    db.update("jobs", jid, status="queued", error=None, step="Waiting its turn")
    worker.wake.set()
    return {"ok": True}


@app.post("/api/clips/{cid}/retry", dependencies=auth)
def retry_clip(cid: int):
    c = db.one("SELECT * FROM clips WHERE id=?", cid) or _404()
    kw = dict(attempts=0, retry_at=0)
    if c["yt_state"] == "error":
        kw.update(yt_state="checking" if c["yt_id"] else "waiting", yt_error=None)
    if c["ig_state"] == "error":
        kw.update(ig_state="waiting", ig_error=None)
    db.update("clips", cid, **kw)
    return {"ok": True}


@app.delete("/api/clips/{cid}", dependencies=auth)
def delete_clip(cid: int):
    c = db.one("SELECT * FROM clips WHERE id=?", cid) or _404()
    if "uploading" in (c["yt_state"], c["ig_state"]):
        raise HTTPException(409, "It is uploading right now")
    db.run("DELETE FROM clips WHERE id=?", cid)
    p = worker.clip_path(c)
    p.unlink(missing_ok=True)
    p.with_suffix(".jpg").unlink(missing_ok=True)
    return {"ok": True}


@app.post("/api/settings", dependencies=auth)
def set_settings(body: dict = Body()):
    out = {}
    for k, v in body.items():
        rule = EDITABLE.get(k)
        if rule is None:
            raise HTTPException(400, f"Unknown setting {k}")
        if isinstance(rule, tuple):
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be a number")
            if not rule[0] <= v <= rule[1]:
                raise HTTPException(400, f"{k} must be between {rule[0]} and {rule[1]}")
            v = v if k == "hours_between_posts" else int(v)
        elif rule is list:
            v = [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []
        elif rule is bool:
            v = bool(v)
        else:
            v = str(v).strip()
            if v and hmac.compare_digest(v.encode(), PASSWORD.encode()):
                raise HTTPException(400, "Your browser filled in this panel's own password. Paste the real key instead.")
            if v and k in KEY_SHAPE and not KEY_SHAPE[k][0].fullmatch(v):
                raise HTTPException(400, KEY_SHAPE[k][1])
        out[k] = v
    s = {**db.settings(), **out}
    if s["min_len"] >= s["max_len"]:
        raise HTTPException(400, "Shortest clip must be below longest clip")
    db.save(**out)
    return {"ok": True}


def _problem(msg):
    return HTMLResponse(PAGE.format(t="Could not connect", b=f"<p>{html.escape(msg)}</p><p><a href=/>Back to the panel"
                                    "</a></p>"), 400)


def _start_oauth(auth_url):
    st = secrets.token_urlsafe(24)
    _states[st] = time.time()
    return RedirectResponse(auth_url(st))


def _finish_oauth(who, connect, state, code, error):
    if time.time() - _states.pop(state, 0) > 900:
        return _problem("This sign-in expired. Start again from the panel.")
    if error or not code:
        return _problem(f"{who} said: {error or 'no code'}")
    try:
        connect(code)
        worker.restagger()
    except (publish.ApiError, KeyError) as e:
        return _problem(f"{who} did not accept it: {e}")
    return RedirectResponse("/")


@app.get("/oauth/google/start", dependencies=auth)
def g_start():
    s = db.settings()
    if not (KEY_SHAPE["google_client_id"][0].fullmatch(s["google_client_id"]) and s["google_client_secret"]):
        return _problem("Save the Google client ID and secret first.")
    return _start_oauth(publish.google_auth_url)


@app.get("/oauth/google", dependencies=auth)
def g_done(state: str = "", code: str = "", error: str = ""):
    return _finish_oauth("Google", publish.google_connect, state, code, error)


@app.get("/oauth/instagram/start", dependencies=auth)
def ig_start():
    s = db.settings()
    if not (s["ig_app_id"] and s["ig_app_secret"]):
        return _problem("Save the Instagram app ID and secret first.")
    return _start_oauth(publish.ig_auth_url)


@app.get("/oauth/instagram", dependencies=auth)
def ig_done(state: str = "", code: str = "", error: str = "", error_description: str = ""):
    return _finish_oauth("Instagram", publish.ig_login, state, code, error_description or error)


@app.delete("/api/accounts/{which}", dependencies=auth)
def disconnect(which: str):
    if which == "youtube":
        db.save(yt_refresh="", yt_channel="", yt_channel_id="")
    elif which == "instagram":
        db.save(ig_token="", ig_user_id="", ig_username="")
    else:
        _404()
    return {"ok": True}
