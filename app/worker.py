"""Two loops: one turns links into clips, the other publishes them on schedule."""
import secrets, shutil, threading, time, traceback

from . import db, pick, publish, render, source

wake = threading.Event()


def clip_path(clip):
    return db.DATA / "clips" / f"{clip['token']}.mp4"


def upload_path(url):
    """Uploaded files are jobs whose link is 'upload:<random name>'."""
    return db.DATA / "uploads" / url.removeprefix("upload:") if url.startswith("upload:") else None


def sweep_uploads():
    """Delete uploads nobody needs. Failed ones stay two days so they can be tried again."""
    keep = {j["url"] for j in db.q("SELECT url FROM jobs WHERE status IN ('queued','running') OR "
                                   "(status='failed' AND created>?)", time.time() - 2 * 86400)}
    for p in (db.DATA / "uploads").iterdir():
        if f"upload:{p.name}" not in keep and time.time() - p.stat().st_mtime > 3600:
            p.unlink(missing_ok=True)


def schedule(job_id):
    """Spread a stream's clips out instead of dumping them all at once."""
    s = db.settings()
    gap = float(s["hours_between_posts"]) * 3600
    last = db.one("SELECT MAX(publish_at) t FROM clips")["t"]
    t = max(time.time(), (last or 0) + gap)
    for c in db.q("SELECT id FROM clips WHERE job_id=? AND publish_at IS NULL ORDER BY score DESC", job_id):
        db.update("clips", c["id"], publish_at=t)
        t += gap


def restagger():
    """After connecting an account, overdue clips go out one by one instead of all together."""
    gap, t = float(db.settings()["hours_between_posts"]) * 3600, time.time()
    for c in db.q("SELECT id, publish_at FROM clips WHERE publish_at IS NOT NULL AND yt_state='waiting' "
                  "AND ig_state='waiting' ORDER BY publish_at"):
        t = max(t, c["publish_at"])
        db.update("clips", c["id"], publish_at=t)
        t += gap


def process(job):
    jid, url, s = job["id"], job["url"], db.settings()
    work = db.DATA / "work" / str(jid)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    for c in db.q("SELECT * FROM clips WHERE job_id=?", jid):  # leftovers of an interrupted run
        clip_path(c).unlink(missing_ok=True)
        clip_path(c).with_suffix(".jpg").unlink(missing_ok=True)
    db.run("DELETE FROM clips WHERE job_id=?", jid)

    def step(text, p):
        db.update("jobs", jid, step=text, progress=int(p))

    try:
        step("Reading the link", 2)
        upload = upload_path(url)
        if upload and not upload.exists():
            raise RuntimeError("The uploaded file is gone. Please upload it again.")
        info = dict(title=job["title"]) if upload else source.probe(url)
        r = job["rights"] if job["rights"] == "confirmed" else source.rights(info, s)
        channel = info.get("channel") or info.get("uploader") or ""
        credit = "" if upload else f"Source: {channel or info.get('title')} {info.get('webpage_url') or url}"
        if r == "cc":
            credit += f"\nLicence: {info['license']}. Edited: shortened, reframed and captioned."
        db.update("jobs", jid, title=info.get("title"), channel=channel, rights=r, credit=credit)

        local = upload
        if info.get("is_live"):
            step(f"Recording the live stream for {s['live_minutes']} minutes", 5)
            local = source.record_live(info, s["live_minutes"], work / "live.mkv")
        elif not upload:
            step("Downloading the video", 5)
            local = source.get_video(url, info, work)
        step("Reading the audio" if local else "Downloading the audio", 8)
        pcm = source.get_audio(url, work, local)
        step("Finding the loudest and most replayed parts", 25)
        ex = pick.loudness(pcm)
        heat = pick.heat_curve(info, len(ex))
        regs = pick.regions(ex, heat)
        step("Transcribing", 30)
        words, _ = pick.transcribe(pcm, regs, s["language"], lambda f: step("Transcribing", 30 + 30 * min(f, 1)))
        step("Choosing the clips", 61)
        chosen = pick.choose(pcm, words, ex, heat, info, s)
        if not chosen:
            raise RuntimeError("No usable moments were found in this stream")
        for i, c in enumerate(chosen):
            step(f"Making clip {i + 1} of {len(chosen)}", 63 + 36 * i / len(chosen))
            end = min(c["end"], len(ex))
            token = secrets.token_urlsafe(24)
            out = db.DATA / "clips" / f"{token}.mp4"
            sec = source.get_section(url, c["start"], end, work, f"s{i}", local)
            layout = render.render(sec, words, c["start"], end, c["title"], out)
            sec.unlink(missing_ok=True)
            db.insert("clips", job_id=jid, token=token, start=c["start"], end=end, score=round(c["score"], 2),
                      title=c["title"], description=credit, music=int(c["music"] > .5), layout=layout)
        ok = r != "needs_ok"
        if ok and s["auto_publish"]:
            schedule(jid)
        db.update("jobs", jid, status="done" if ok else "needs_ok", step="", progress=100)
        if upload:
            upload.unlink(missing_ok=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def job_loop():
    db.run("UPDATE jobs SET status='queued' WHERE status='running'")
    sweep_uploads()
    while True:
        job = db.one("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")
        if not job:
            wake.wait(5)
            wake.clear()
            continue
        db.update("jobs", job["id"], status="running", error=None, progress=0)
        try:
            process(job)
        except Exception as e:
            traceback.print_exc()
            db.update("jobs", job["id"], status="failed", step="", error=str(e)[-500:] or type(e).__name__)


def publish_loop():
    # An upload cut off by a restart may or may not have gone through, so never repeat it blindly.
    msg = "Interrupted by a restart. Check the account before retrying, or it could post twice."
    db.run("UPDATE clips SET yt_state='error', yt_error=? WHERE yt_state='uploading'", msg)
    db.run("UPDATE clips SET ig_state='error', ig_error=? WHERE ig_state='uploading'", msg)
    while True:
        try:
            publish.tick(clip_path)
        except Exception:
            traceback.print_exc()
        time.sleep(30)


def start():
    for f in (job_loop, publish_loop):
        threading.Thread(target=f, daemon=True).start()
