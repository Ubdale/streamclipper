"""Run: DATA_DIR=$(mktemp -d) APP_PASSWORD=test-password-1 NO_WORKER=1 python -m pytest tests"""
import time

import pytest

from app import db, pick, publish, render, source, worker

YT_INFO = dict(webpage_url="https://www.youtube.com/watch?v=x", channel_id="UCabc", uploader_url="https://www.youtube.com/@Real",
               channel="Real")


def S(**k):
    return {**db.DEFAULTS, **k}


def test_rights():
    assert source.rights(YT_INFO, S()) == "needs_ok"
    assert source.rights(YT_INFO, S(yt_channel_id="UCabc")) == "own"
    assert source.rights(YT_INFO, S(permitted=["youtube.com/@real/videos"])) == "permitted"
    assert source.rights(YT_INFO, S(permitted=["https://www.youtube.com/channel/UCabc"])) == "permitted"
    # someone copying the display name gets nowhere, and neither does a whole site
    fake = {**YT_INFO, "uploader_url": "https://www.youtube.com/@fake", "channel_id": "UCzzz"}
    assert source.rights(fake, S(permitted=["youtube.com/@real", "youtube.com", ""])) == "needs_ok"
    assert source.rights({**YT_INFO, "license": "Creative Commons Attribution license (reuse allowed)"}, S()) == "cc"
    tw = dict(webpage_url="https://www.twitch.tv/videos/1", uploader_id="me", uploader="Me")
    assert source.rights(tw, S(permitted=["https://twitch.tv/Me"])) == "permitted"
    assert source.rights(tw, S(permitted=["https://twitch.tv/videos"])) == "needs_ok"


def test_verdict():
    ok = dict(status=dict(uploadStatus="processed"), contentDetails={})
    assert publish.yt_verdict(ok)[0] == "ok"
    assert publish.yt_verdict(dict(status=dict(uploadStatus="uploaded")))[0] == "wait"
    assert publish.yt_verdict(dict(status=dict(uploadStatus="rejected", rejectionReason="copyright")))[0] == "blocked"
    assert publish.yt_verdict({**ok, "contentDetails": dict(regionRestriction=dict(blocked=["US"]))})[0] == "blocked"
    assert publish.yt_verdict(None)[0] == "blocked"


class R:
    status_code, headers, text = 200, {"Location": "https://up/1"}, ""

    def __init__(self, j, code=200):
        self.j, self.status_code = j, code

    def json(self):
        return self.j


@pytest.fixture
def world(monkeypatch):
    calls, w = [], dict(yt="processed", restrict=None, ig="FINISHED", fail=None)
    db.run("DELETE FROM clips"), db.run("DELETE FROM jobs")
    db.save(yt_refresh="r", ig_token="t", ig_user_id="9", ig_refreshed=time.time(), google_client_id="c",
            google_client_secret="s", check_minutes=20)

    def fake(m, url, **k):
        calls.append((m, url, k.get("json")))
        if w["fail"] and w["fail"] in url:
            return R({"error": {"message": "boom"}}, 500)
        if "oauth2" in url: return R(dict(access_token="a", expires_in=3600))
        if "/upload/" in url: return R({})
        if url == "https://up/1": return R(dict(id="VID"))
        if m == "GET" and "/videos" in url:
            cd = dict(regionRestriction=w["restrict"]) if w["restrict"] else {}
            return R(dict(items=[dict(status=dict(uploadStatus=w["yt"]), contentDetails=cd)]))
        if m == "GET" and "graph.instagram" in url: return R(dict(status_code=w["ig"]))
        return R(dict(id="IGID"))
    monkeypatch.setattr(publish.requests, "request", fake)
    publish._tok["exp"] = 0

    def clip(rights="own"):
        j = db.insert("jobs", url="u", status="done", rights=rights)
        c = db.insert("clips", job_id=j, token="t" * 32, title="Hi <b>", description="d", publish_at=1)
        worker.clip_path(dict(token="t" * 32)).write_bytes(b"x")
        return c
    w.update(calls=calls, clip=clip, get=lambda c: db.one("SELECT * FROM clips WHERE id=?", c))
    return w


def ticks(now, n=1):
    for _ in range(n):
        publish.tick(worker.clip_path, now)


def test_happy_path(world):
    c, t = world["clip"](), time.time()
    ticks(t, 3)
    assert world["get"](c)["yt_state"] == "checking" and world["get"](c)["ig_state"] == "waiting"
    up = next(j for m, u, j in world["calls"] if "/upload/" in u)
    assert up["status"]["privacyStatus"] == "private" and "<" not in up["snippet"]["title"]
    ticks(t + 1300)
    assert world["get"](c)["yt_state"] == "public"
    ticks(t + 1300, 2)
    assert world["get"](c)["ig_state"] == "public"
    n = len(world["calls"])
    ticks(t + 9999, 3)
    assert len(world["calls"]) == n  # nothing is ever posted twice


@pytest.mark.parametrize("k", [dict(yt="rejected"), dict(restrict=dict(blocked=["PK"]))])
def test_claimed_clip_goes_nowhere(world, k):
    world.update(k)
    c, t = world["clip"](), time.time()
    ticks(t); ticks(t + 1300, 4)
    r = world["get"](c)
    assert (r["yt_state"], r["ig_state"]) == ("blocked", "blocked")
    assert not any(j and j.get("status", {}).get("privacyStatus") == "public" for _, _, j in world["calls"])
    assert not any("instagram" in u for _, u, _ in world["calls"])


def test_unconfirmed_never_leaves(world):
    world["clip"]("needs_ok")
    ticks(time.time(), 3)
    assert world["calls"] == []


def test_ambiguous_upload_not_repeated(world):
    world["fail"] = "up/1"
    c = world["clip"]()
    ticks(time.time() + 5); world["fail"] = None; ticks(time.time() + 99999, 3)
    assert world["get"](c)["yt_state"] == "error"
    assert sum("/upload/" in u for _, u, _ in world["calls"]) == 1


def test_signin_failure_retries(world):
    world["fail"] = "oauth2"
    c = world["clip"]()
    ticks(time.time())
    assert world["get"](c)["yt_state"] == "waiting"
    world["fail"] = None
    ticks(time.time() + 700)
    assert world["get"](c)["yt_state"] == "checking"


def test_layouts():
    assert render.plan([], 1080, 1920)[0] == "fill"
    assert render.plan([[]] * 20, 1920, 1080)[0] == "blur"
    assert render.plan([[(1700, 150, 120)]] * 20, 1920, 1080)[0] == "split"
    k, d = render.plan([[(500, 400, 300)]] * 20 + [[(1500, 400, 300)]] * 20, 1920, 1080)
    assert k == "follow" and len(d) == 2


def test_clip_edges():
    import numpy as np
    words, t = [], 0.0
    for s in range(30):
        for i in range(12):
            words.append((t, t + .3, f"word{i}" + ("." if i == 11 else ""))); t += .33
        t += .3
    ex = np.zeros(int(t) + 1, np.float32); ex[60:63] = 5
    c = pick.distinct(pick.candidates(words, ex, ex * 0, 20, 58), 5)
    assert c and all(20 <= x["end"] - x["start"] <= 59 for x in c)
    assert c[0]["start"] <= 60 <= c[0]["end"]
    assert all(a["end"] <= b["start"] + 1 or b["end"] <= a["start"] + 1 for a in c for b in c if a is not b)


def test_login(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main.time, "sleep", lambda _: None)
    c, h = TestClient(main.app, follow_redirects=False), {"X-Clipper": "1"}
    r = c.get("/")
    assert (r.status_code, r.headers["location"]) == (303, "/login")
    assert c.get("/login").status_code == 200
    assert c.get("/api/state").status_code == 401
    assert c.post("/api/login", json=dict(username=main.USERNAME, password="wrong"), headers=h).status_code == 401
    assert c.post("/api/login", json=dict(username="other", password=main.PASSWORD), headers=h).status_code == 401
    assert c.post("/api/login", json=dict(username=main.USERNAME, password=main.PASSWORD)).status_code == 403
    r = c.post("/api/login", json=dict(username=main.USERNAME, password=main.PASSWORD), headers=h)
    assert r.status_code == 200 and "HttpOnly" in r.headers["set-cookie"]
    assert "Max-Age" not in r.headers["set-cookie"]  # ends with the browser
    assert int(c.cookies[main.COOKIE].split(".")[0]) <= time.time() + 86400
    r = c.post("/api/login", json=dict(username=main.USERNAME, password=main.PASSWORD, remember=True), headers=h)
    assert "Max-Age=2592000" in r.headers["set-cookie"]
    assert c.get("/").status_code == 200 and c.get("/login").status_code == 303
    r = c.get("/api/state")
    assert r.status_code == 200 and "session_key" not in r.json()["settings"]
    good = c.cookies[main.COOKIE]
    assert c.post("/api/logout").status_code == 403
    assert c.post("/api/logout", headers=h).status_code == 200
    assert c.get("/api/state").status_code == 401
    # forged, expired and old-password cookies are refused
    expired = f"1.{main._sign('1')}"
    for bad in ("9999999999.abc", "x", "9" + good, expired):
        assert c.get("/api/state", headers={"Cookie": f"{main.COOKIE}={bad}"}).status_code == 401
    assert c.get("/api/state", headers={"Cookie": f"{main.COOKIE}={good}"}).status_code == 200
    monkeypatch.setattr(main, "PASSWORD", "another-password")
    assert c.get("/api/state", headers={"Cookie": f"{main.COOKIE}={good}"}).status_code == 401


def test_upload():
    from fastapi.testclient import TestClient
    from app import main
    db.run("DELETE FROM jobs")
    c, h, folder = TestClient(main.app), {"X-Clipper": "1"}, db.DATA / "uploads"
    assert c.post("/api/upload?name=a.mp4", content=b"x", headers=h).status_code == 401
    c.post("/api/login", json=dict(username=main.USERNAME, password=main.PASSWORD), headers=h)
    assert c.post("/api/upload?name=a.mp4", content=b"x").status_code == 403
    assert c.post("/api/upload?name=a.exe", content=b"x", headers=h).status_code == 400
    assert c.post("/api/upload?name=a.mp4", content=b"", headers=h).status_code == 400
    assert list(folder.iterdir()) == []
    r = c.post("/api/upload?name=../../My stream.MP4", content=b"video", headers=h)
    job = db.one("SELECT * FROM jobs WHERE id=?", r.json()["id"])
    p = worker.upload_path(job["url"])
    assert job["title"] == "My stream" and p.parent == folder and p.read_bytes() == b"video"
    import os
    os.utime(p, (1, 1))
    worker.sweep_uploads()
    assert p.exists()  # still queued
    db.update("jobs", job["id"], status="done")
    worker.sweep_uploads()
    assert not p.exists()


def test_link_cannot_name_an_upload():
    """Only the upload route may create upload: jobs."""
    from fastapi import HTTPException
    from app import main
    with pytest.raises(HTTPException):
        main.add("upload:../clipper.db")


def test_public_url():
    f, r = publish.public_url, "https://clipper-ab1c.onrender.com"
    assert f({}) == "http://localhost:8080"
    assert f(dict(PUBLIC_URL="https://clips.me.com/")) == "https://clips.me.com"
    assert f(dict(RENDER_EXTERNAL_URL=r)) == r
    assert f(dict(PUBLIC_URL="https://clipper.onrender.com", RENDER_EXTERNAL_URL=r)) == r
    assert f(dict(PUBLIC_URL="https://clips.me.com", RENDER_EXTERNAL_URL=r)) == "https://clips.me.com"


def test_connecting(monkeypatch):
    from urllib.parse import parse_qs, urlparse
    from fastapi.testclient import TestClient
    from app import main
    db.save(google_client_id="admin", google_client_secret="x", ig_token="", ig_app_id="", ig_app_secret="")
    c, h, sent = TestClient(main.app, follow_redirects=False), {"X-Clipper": "1"}, []
    assert c.get("/oauth/instagram/start").headers["location"] == "/login"
    c.post("/api/login", json=dict(username=main.USERNAME, password=main.PASSWORD), headers=h)
    save = lambda **k: c.post("/api/settings", json=k, headers=h).status_code
    # what a browser's autofill puts in is refused
    assert save(google_client_id="admin") == save(ig_app_id="admin") == save(ig_app_secret=main.PASSWORD) == 400
    assert c.get("/oauth/google/start").status_code == c.get("/oauth/instagram/start").status_code == 400
    assert save(google_client_id="1-a.apps.googleusercontent.com", google_client_secret="s") == 200
    assert c.get("/oauth/google/start").headers["location"].startswith("https://accounts.google.com/")
    assert save(ig_app_id="990602627938098", ig_app_secret="appsecret") == 200
    assert "appsecret" not in c.get("/api/state").text
    q = parse_qs(urlparse(c.get("/oauth/instagram/start").headers["location"]).query)
    assert q["redirect_uri"] == [publish.PUBLIC + "/oauth/instagram"]

    def fake(m, url, **k):
        sent.append((m, url))
        if "api.instagram.com" in url: return R(dict(data=[dict(access_token="short", user_id="9")]))
        if url.endswith("/access_token"):
            assert k["params"]["access_token"] == "short"
            return R(dict(access_token="long", expires_in=5183944))
        return R(dict(user_id="9", username="me"))
    monkeypatch.setattr(publish.requests, "request", fake)
    assert c.get("/oauth/instagram?state=forged&code=c").status_code == 400 and sent == []
    r = c.get(f"/oauth/instagram?state={q['state'][0]}&code=c")
    assert r.headers["location"] == "/" and len(sent) == 3
    assert (db.settings()["ig_token"], db.settings()["ig_username"]) == ("long", "me")
    assert c.get(f"/oauth/instagram?state={q['state'][0]}&code=c").status_code == 400  # single use
    st = parse_qs(urlparse(c.get("/oauth/instagram/start").headers["location"]).query)["state"][0]
    r = c.get("/oauth/instagram", params=dict(state=st, error="access_denied", error_description="<script>no"))
    assert r.status_code == 400 and "<script>" not in r.text
