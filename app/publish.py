"""Official YouTube Data API and Instagram API publishing.

Order: upload to YouTube as private -> wait for YouTube's own checks -> make public -> post to Instagram.
A clip YouTube blocks or rejects is never made public and never goes to Instagram.
"""
import os, time
from urllib.parse import urlencode, urlparse

import requests

from . import db

IG = "https://graph.instagram.com"
IGV = f"{IG}/v25.0"
YT = "https://www.googleapis.com/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"


def public_url(env):
    """Render tells the app its real address, which often has a suffix nobody can guess beforehand.
    That beats a missing PUBLIC_URL or a different onrender.com one, but never a custom domain."""
    mine, render = env.get("PUBLIC_URL", "").strip().rstrip("/"), env.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if render and (not mine or (urlparse(mine).hostname or "").endswith(".onrender.com")):
        return render
    return mine or "http://localhost:8080"


PUBLIC = public_url(os.environ)
_tok = {"v": None, "exp": 0, "for": None}


class ApiError(RuntimeError):
    pass


def api(method, url, **kw):
    kw.setdefault("timeout", 60)
    try:
        r = requests.request(method, url, **kw)
    except requests.RequestException as e:
        raise ApiError(f"Network problem: {type(e).__name__}")  # the full text could contain a token
    if r.status_code >= 400:
        try:
            e = r.json().get("error")
            msg = (e.get("message") if isinstance(e, dict) else r.json().get("error_description")
                   or r.json().get("error_message") or e) or r.text
        except ValueError:
            msg = r.text
        raise ApiError(f"{r.status_code}: {str(msg)[:300]}")
    return r


# ---------- YouTube ----------
def google_auth_url(state):
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(dict(
        client_id=db.settings()["google_client_id"], redirect_uri=f"{PUBLIC}/oauth/google", response_type="code",
        scope=SCOPE, access_type="offline", prompt="consent", state=state))


def google_connect(code):
    s = db.settings()
    t = api("POST", "https://oauth2.googleapis.com/token", data=dict(
        code=code, client_id=s["google_client_id"], client_secret=s["google_client_secret"],
        redirect_uri=f"{PUBLIC}/oauth/google", grant_type="authorization_code")).json()
    ch = api("GET", f"{YT}/channels", params=dict(part="snippet", mine="true"),
             headers={"Authorization": f"Bearer {t['access_token']}"}).json().get("items")
    if not ch:
        raise ApiError("That Google account has no YouTube channel")
    if not t.get("refresh_token"):
        raise ApiError("Google sent no long-term token. Remove the app at myaccount.google.com/permissions, then retry")
    db.save(yt_refresh=t["refresh_token"], yt_channel_id=ch[0]["id"], yt_channel=ch[0]["snippet"]["title"])


def yt_headers(s):
    if _tok["exp"] < time.time() + 120 or _tok["for"] != s["yt_refresh"]:
        t = api("POST", "https://oauth2.googleapis.com/token", data=dict(
            client_id=s["google_client_id"], client_secret=s["google_client_secret"],
            refresh_token=s["yt_refresh"], grant_type="refresh_token")).json()
        _tok.update(v=t["access_token"], exp=time.time() + t["expires_in"], **{"for": s["yt_refresh"]})
    return {"Authorization": f"Bearer {_tok['v']}"}


def text(clip, s, limit):
    t = "\n\n".join(x for x in (clip["title"], clip["description"], s["hashtags"]) if x)
    return t.replace("<", "").replace(">", "")[:limit]


def yt_upload(clip, path, s):
    h = yt_headers(s)
    body = dict(snippet=dict(title=clip["title"].replace("<", "").replace(">", "")[:100],
                             description=text(clip, s, 4500), categoryId="24"),
                status=dict(privacyStatus="private", selfDeclaredMadeForKids=bool(s["made_for_kids"])))
    r = api("POST", "https://www.googleapis.com/upload/youtube/v3/videos",
            params=dict(uploadType="resumable", part="snippet,status"), json=body,
            headers={**h, "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(path.stat().st_size)})
    with open(path, "rb") as f:
        return api("PUT", r.headers["Location"], data=f, headers={**h, "Content-Type": "video/mp4"},
                   timeout=1800).json()["id"]


def yt_verdict(v):
    """('ok'|'wait'|'blocked', reason) from a videos.list item."""
    if v is None:
        return "blocked", "YouTube no longer has this video"
    st = v.get("status", {})
    if st.get("uploadStatus") in ("rejected", "failed", "deleted"):
        return "blocked", f"YouTube {st['uploadStatus']} it: {st.get('rejectionReason') or st.get('failureReason') or 'no reason given'}"
    rr = v.get("contentDetails", {}).get("regionRestriction")
    if rr and (rr.get("blocked") or "allowed" in rr):
        return "blocked", "A rights holder has blocked it in some countries"
    return ("ok", "") if st.get("uploadStatus") == "processed" else ("wait", "")


def yt_check(clip, s):
    h = yt_headers(s)
    items = api("GET", f"{YT}/videos", params=dict(part="status,contentDetails", id=clip["yt_id"]),
                headers=h).json().get("items")
    verdict, why = yt_verdict(items[0] if items else None)
    if verdict == "blocked":
        db.update("clips", clip["id"], yt_state="blocked", yt_error=why, ig_state="blocked",
                  ig_error="Not posted because YouTube blocked it")
    elif verdict == "ok":
        api("PUT", f"{YT}/videos", params=dict(part="status"), headers=h, json=dict(
            id=clip["yt_id"], status=dict(privacyStatus="public", selfDeclaredMadeForKids=bool(s["made_for_kids"]))))
        db.update("clips", clip["id"], yt_state="public", yt_error=None)


# ---------- Instagram ----------
def ig_auth_url(state):
    return "https://www.instagram.com/oauth/authorize?" + urlencode(dict(
        client_id=db.settings()["ig_app_id"], redirect_uri=f"{PUBLIC}/oauth/instagram", response_type="code",
        scope="instagram_business_basic,instagram_business_content_publish", state=state))


def ig_login(code):
    """Login code -> one-hour token -> 60-day token, which ig_refresh keeps renewing."""
    s = db.settings()
    t = api("POST", "https://api.instagram.com/oauth/access_token", data=dict(
        client_id=s["ig_app_id"], client_secret=s["ig_app_secret"], grant_type="authorization_code",
        redirect_uri=f"{PUBLIC}/oauth/instagram", code=code)).json()
    t = t["data"][0] if "data" in t else t
    ig_connect(api("GET", f"{IG}/access_token", params=dict(
        grant_type="ig_exchange_token", client_secret=s["ig_app_secret"],
        access_token=t["access_token"])).json()["access_token"])


def ig_connect(token):
    me = api("GET", f"{IGV}/me", params=dict(fields="user_id,username", access_token=token)).json()
    me = me["data"][0] if "data" in me else me
    db.save(ig_token=token, ig_user_id=str(me["user_id"]), ig_username=me["username"], ig_refreshed=time.time())


def ig_refresh(s):
    if s["ig_token"] and time.time() - s["ig_refreshed"] > 7 * 86400:
        db.save(ig_refreshed=time.time() - 6 * 86400)  # on failure, try again tomorrow
        t = api("GET", f"{IG}/refresh_access_token",
                params=dict(grant_type="ig_refresh_token", access_token=s["ig_token"])).json()
        db.save(ig_token=t["access_token"], ig_refreshed=time.time())


def ig_create(clip, s):
    return api("POST", f"{IGV}/{s['ig_user_id']}/media", data=dict(
        media_type="REELS", video_url=f"{PUBLIC}/media/{clip['token']}.mp4", caption=text(clip, s, 2100),
        access_token=s["ig_token"])).json()["id"]


def ig_finish(clip, s):
    """The container ID lives in ig_id until the reel is published."""
    st = api("GET", f"{IGV}/{clip['ig_id']}", params=dict(fields="status_code,status", access_token=s["ig_token"])).json()
    code = st.get("status_code")
    if code == "PUBLISHED":
        db.update("clips", clip["id"], ig_state="public", ig_error=None)
    elif code == "FINISHED":
        db.update("clips", clip["id"], ig_state="uploading")
        mid = api("POST", f"{IGV}/{s['ig_user_id']}/media_publish",
                  data=dict(creation_id=clip["ig_id"], access_token=s["ig_token"])).json()["id"]
        db.update("clips", clip["id"], ig_state="public", ig_id=mid, ig_error=None)
    elif code in ("ERROR", "EXPIRED"):
        db.update("clips", clip["id"], ig_state="error", ig_error=f"Instagram could not process it: {st.get('status', code)}")


# ---------- scheduler ----------
def _fail(clip, kind, e, retry_state):
    """retry_state None means it may have gone through, so a person must look before it is sent again."""
    n = clip["attempts"] + 1
    db.update("clips", clip["id"], **{f"{kind}_state": retry_state if retry_state and n < 4 else "error",
                                      f"{kind}_error": str(e)[:400], "attempts": n,
                                      "retry_at": time.time() + 600 * n})
    print(f"clip {clip['id']} {kind}: {e}", flush=True)


def tick(clip_path, now=None):
    now, s = now or time.time(), db.settings()
    yt, ig = bool(s["yt_refresh"]), bool(s["ig_token"])
    try:
        ig_refresh(s)
    except ApiError as e:
        print("instagram token refresh failed:", e, flush=True)
    s = db.settings()
    if not (yt or ig):
        return
    # Second lock on rights: nothing is sent unless the job itself is cleared.
    due = db.q("""SELECT c.* FROM clips c JOIN jobs j ON j.id=c.job_id
                  WHERE c.publish_at<=? AND c.retry_at<=? AND j.rights IN('own','permitted','cc','confirmed')
                  ORDER BY c.publish_at""", now, now)
    for c in due:
        cid = c["id"]
        if yt and c["yt_state"] == "waiting":
            sent = []

            def up():
                yt_headers(s)  # sign-in problems surface before anything is sent
                db.update("clips", cid, yt_state="uploading", yt_error=None)
                sent.append(1)
                vid = yt_upload(c, clip_path(c), s)
                db.update("clips", cid, yt_state="checking", yt_id=vid, yt_at=now, attempts=0)
            try:
                up()
            except Exception as e:
                _fail(c, "yt", e, None if sent else "waiting")
        elif yt and c["yt_state"] == "checking":
            if now - (c["yt_at"] or 0) >= float(s["check_minutes"]) * 60:
                try:
                    yt_check(c, s)
                except Exception as e:
                    _fail(c, "yt", e, "checking")
        elif ig and (c["yt_state"] == "public" or not yt):
            if c["ig_state"] == "waiting":
                try:  # an unpublished container is invisible, so retrying is safe
                    db.update("clips", cid, ig_id=ig_create(c, s), ig_state="processing", ig_error=None, attempts=0)
                except Exception as e:
                    _fail(c, "ig", e, "waiting")
            elif c["ig_state"] == "processing":
                try:
                    ig_finish(c, s)
                except Exception as e:
                    sent = db.one("SELECT ig_state FROM clips WHERE id=?", cid)["ig_state"] == "uploading"
                    _fail(c, "ig", e, None if sent else "processing")
