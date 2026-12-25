"""Getting the stream: probe, rights check, audio, and the chosen sections only."""
import os, re, shutil, subprocess
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from yt_dlp.utils import download_range_func

from . import db


def ff(*args):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                       capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError("ffmpeg: " + p.stderr.strip()[-400:])


def _ydl(**kw):
    o = dict(quiet=True, no_warnings=True, noprogress=True, noplaylist=True, playlist_items="1",
             retries=5, fragment_retries=10, socket_timeout=30,
             js_runtimes={"deno": {}, "node": {}})
    cookies = db.DATA / "cookies.txt"  # optional, for the owner's private or members-only streams
    if cookies.exists():
        o["cookiefile"] = str(cookies)
    o.update(kw)
    return yt_dlp.YoutubeDL(o)


def probe(url):
    with _ydl(format="bv*+ba/b") as y:
        info = y.extract_info(url, download=False)
    if info.get("entries") is not None:
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise RuntimeError("No video found at that link")
        info = entries[0]
    return info


# ---------- rights ----------
def norm_channel(u):
    """'https://www.youtube.com/@Name/videos' -> 'youtube.com/@name'"""
    u = u.strip()
    if not u:
        return ""
    p = urlparse(u if "://" in u else "https://" + u)
    host = re.sub(r"^(www|m)\.", "", (p.hostname or "").lower())
    parts = [x for x in p.path.split("/") if x]
    if not parts:
        return host
    if parts[0].lower() in ("channel", "c", "user") and len(parts) > 1:
        # channel IDs are case-sensitive, so keep their case
        return f"{host}/{parts[0].lower()}/{parts[1]}"
    return f"{host}/{parts[0].lower()}"


def channel_keys(info):
    """Stable identifiers only. Display names can be copied by anyone, so they never count."""
    page = info.get("webpage_url") or ""
    host = re.sub(r"^(www|m)\.", "", (urlparse(page).hostname or "").lower())
    host = "youtube.com" if host == "youtu.be" else host
    keys = {norm_channel(info[k]) for k in ("uploader_url", "channel_url") if info.get(k)}
    if host == "youtube.com":
        if info.get("channel_id"):
            keys.add(f"youtube.com/channel/{info['channel_id']}")
    elif host.endswith("twitch.tv") and info.get("uploader_id"):
        keys.add(f"twitch.tv/{info['uploader_id'].lower()}")
    elif host == "kick.com":
        keys.add(norm_channel(page))
    return keys


def rights(info, s):
    if s["yt_channel_id"] and info.get("channel_id") == s["yt_channel_id"]:
        return "own"
    allowed = {norm_channel(x) for x in s["permitted"] if x.strip()}
    if any("/" in k and k in allowed for k in channel_keys(info)):
        return "permitted"
    if "creative commons" in (info.get("license") or "").lower():
        return "cc"
    return "needs_ok"


# ---------- media ----------
def record_live(info, minutes, out: Path):
    with _ydl(format="b[protocol*=m3u8]/b") as y:
        i = y.process_ie_result(dict(info), download=False)
    hdr = "".join(f"{k}: {v}\r\n" for k, v in (i.get("http_headers") or {}).items())
    ff(*(["-headers", hdr] if hdr else []), "-i", i["url"], "-t", int(minutes * 60), "-c", "copy", out)
    return out


def get_video(url, info, work: Path):
    """Shorter videos are fetched once, because every extra visit is another chance to be blocked.
    Returns None for long ones, or when disk is tight: then only the chosen sections are fetched."""
    if not 0 < (info.get("duration") or 0) <= 2700 or shutil.disk_usage(work).free < 6 * 2**30:
        return None
    with _ydl(format="bv*[height<=1080]+ba/b[height<=1080]/b", merge_output_format="mkv",
              outtmpl=str(work / "video.%(ext)s")) as y:
        return Path(y.extract_info(url, download=True)["requested_downloads"][0]["filepath"])


def get_audio(url, work: Path, local=None):
    """16 kHz mono raw PCM on disk, so a ten-hour stream never has to fit in memory."""
    pcm = work / "audio.s16"
    src = local
    if not src:
        with _ydl(format="ba/b", outtmpl=str(work / "audio_src.%(ext)s")) as y:
            src = Path(y.extract_info(url, download=True)["requested_downloads"][0]["filepath"])
    ff("-i", src, "-vn", "-ac", 1, "-ar", 16000, "-f", "s16le", pcm)
    if not local:
        os.unlink(src)
    return pcm


def get_section(url, start, end, work: Path, name, local=None):
    """Fetch just this section of the video, cut exactly at start/end."""
    out = work / f"{name}.mp4"
    if local:  # a temporary file, encoded again by render(), so speed matters and size does not
        ff("-ss", f"{start:.3f}", "-i", local, "-t", f"{end - start:.3f}", "-c:v", "libx264",
           "-preset", "ultrafast", "-crf", 18, "-c:a", "aac", "-b:a", "192k", out)
        return out
    with _ydl(format="bv*[height<=1080]+ba/b[height<=1080]/b", merge_output_format="mp4",
              outtmpl=str(work / f"{name}.%(ext)s"), force_keyframes_at_cuts=True,
              download_ranges=download_range_func(None, [(start, end)])) as y:
        return Path(y.extract_info(url, download=True)["requested_downloads"][0]["filepath"])
