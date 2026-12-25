"""Turning a section into a finished 1080x1920 clip: framing, captions, sound."""
import json, re, subprocess
from pathlib import Path

import cv2
import numpy as np

from .source import ff

FONTS = Path(__file__).resolve().parent.parent / "fonts"
W, H = 1080, 1920
_face = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")


def size(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True, check=True)
    j = json.loads(r.stdout)
    v = next((x for x in j["streams"] if x["codec_type"] == "video"), None)
    if not v:
        raise RuntimeError("This link has no video track")
    return v["width"], v["height"], float(j["format"]["duration"]), any(x["codec_type"] == "audio" for x in j["streams"])


def faces(path, w, h, fps=4):
    """Faces at 4 frames a second: list per sample of (cx, cy, width) in source pixels."""
    sw = 960
    sh = int(round(h * sw / w / 2) * 2)
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vf", f"fps={fps},scale={sw}:{sh}",
                          "-pix_fmt", "gray", "-f", "rawvideo", "-"], stdout=subprocess.PIPE)
    out, k = [], w / sw
    while len(b := p.stdout.read(sw * sh)) == sw * sh:
        g = np.frombuffer(b, np.uint8).reshape(sh, sw)
        out.append([((x + fw / 2) * k, (y + fh / 2) * k, fw * k)
                    for x, y, fw, fh in _face.detectMultiScale(g, 1.1, 7, minSize=(26, 26))])
    p.wait()
    return out


def plan(samples, w, h, fps=4):
    """Pick a layout. Returns ('fill'|'follow'|'split'|'blur', data)."""
    if w / h <= 0.75:
        return "fill", None
    big = [max(s, key=lambda f: f[2]) if s else None for s in samples]
    seen = [f for f in big if f]
    if not samples or len(seen) < .4 * len(samples):
        return "blur", None
    a = np.array(seen)
    mx, my, mw = np.median(a, 0)
    if mw < .065 * w:
        near = (np.hypot(a[:, 0] - mx, a[:, 1] - my) < .06 * w).mean()
        corner = (mx < .35 * w or mx > .65 * w)
        return ("split", (mx, my, mw)) if near > .7 and corner else ("blur", None)
    # follow: hold still, and only move once the face has really moved for a second
    cw, cur, moved, cuts = h * 9 / 16, None, 0, []
    for i, f in enumerate(big):
        if f is None:
            continue
        if cur is None:
            cur, moved = f[0], 0
            cuts.append((0.0, cur))
        elif abs(f[0] - cur) > .28 * cw:
            moved += 1
            if moved >= fps:
                # ffmpeg's sampler looks up to half a step ahead, so shift the cut to match
                cuts.append(((i - moved + 1.4) / fps, f[0]))
                cur, moved = f[0], 0
        else:
            moved = 0
    return "follow", [(t, float(np.clip(c - cw / 2, 0, w - cw))) for t, c in cuts]


def graph(kind, data, w, h):
    if kind == "fill":
        return f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}[v]"
    if kind == "follow":
        cw = int(h * 9 / 16 / 2) * 2
        x = f"{data[-1][1]:.0f}"
        for (_, px), (t, _) in reversed(list(zip(data, data[1:]))):
            x = f"if(lt(t,{t:.2f}),{px:.0f},{x})"
        return f"[0:v]crop={cw}:{h}:'{x}':0,scale={W}:{H}:flags=lanczos[v]"
    if kind == "split":
        fx, fy, fw = data
        top = 760
        cw = min(max(fw * 3.0, w * .16), w * .5)
        ch = min(cw * top / W, h)
        cx, cy = np.clip(fx - cw / 2, 0, w - cw), np.clip(fy - ch * .45, 0, h - ch)
        bh = H - top
        gw = min(h * W / bh, w)
        gx = (w - gw) / 2
        return (f"[0:v]split[a][b];[a]crop={cw:.0f}:{ch:.0f}:{cx:.0f}:{cy:.0f},scale={W}:{top}:flags=lanczos,setsar=1[t];"
                f"[b]crop={gw:.0f}:{h}:{gx:.0f}:0,scale={W}:{bh},setsar=1[g];[t][g]vstack[v]")
    return (f"[0:v]split[a][b];[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=12:2,"
            f"eq=brightness=-0.12,scale={W}:{H},setsar=1[bg];[b]scale={W}:-2,setsar=1[fg];[bg][fg]overlay=0:(H-h)/2[v]")


def _ts(t):
    cs = max(0, int(round(t * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def _clean(t):
    return t.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def captions(words, start, end, title, kind, out: Path):
    y = {"split": 800, "blur": 1420}.get(kind, 1330)
    hook_y = {"split": 900, "blur": 470}.get(kind, 1070)  # never over the face
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cap,Anton,88,&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,1,0,1,7,2,5,90,90,0,-1
Style: Hook,Anton,62,&H00101010,&H00101010,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,18,0,8,110,110,{hook_y},-1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    ev = []
    if title:
        ev.append(f"Dialogue: 1,{_ts(0)},{_ts(3.2)},Hook,,0,0,0,,{{\\fad(0,200)}}{_clean(title)}")
    ws = [(a - start, b - start, _clean(t)) for a, b, t in words if a >= start - .05 and b <= end + .05]
    groups, cur = [], []
    for w in ws:
        if cur and (len(cur) >= 4 or w[0] - cur[-1][1] > .6 or sum(len(x[2]) for x in cur) + len(w[2]) > 20
                    or cur[-1][2][-1:] in ".!?۔؟"):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    for gi, g in enumerate(groups):
        limit = groups[gi + 1][0][0] if gi + 1 < len(groups) else end - start
        rtl = any(re.search(r"[\u0590-\u08ff]", w[2]) for w in g)
        if rtl:  # colouring single words would break the joining and order of Urdu or Arabic
            ev.append(f"Dialogue: 0,{_ts(g[0][0])},{_ts(min(g[-1][1] + .25, limit))},Cap,,0,0,0,,"
                      f"{{\\pos({W // 2},{y})}}{' '.join(w[2] for w in g)}")
            continue
        for i, w in enumerate(g):
            t1 = g[i + 1][0] if i + 1 < len(g) else min(w[1] + .25, limit)
            if t1 <= w[0]:
                continue
            txt = " ".join((r"{\c&H00E5FF&}" + x[2].upper() + r"{\c&HFFFFFF&}") if m == i else x[2].upper()
                           for m, x in enumerate(g))
            ev.append(f"Dialogue: 0,{_ts(w[0])},{_ts(t1)},Cap,,0,0,0,,{{\\pos({W // 2},{y})}}{txt}")
    out.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


def render(section, words, start, end, title, out: Path):
    w, h, dur, has_audio = size(section)
    kind, data = plan(faces(section, w, h), w, h) if w / h > .75 else ("fill", None)
    ass = section.with_suffix(".ass")
    captions(words, start, end, title, kind, ass)
    esc = lambda p: str(p).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    g = graph(kind, data, w, h) + f";[v]ass='{esc(ass)}':fontsdir='{esc(FONTS)}',fps=30,format=yuv420p[o]"
    audio = ["-map", "0:a:0", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", 48000,
             "-ac", 2] if has_audio else []
    tmp = out.with_suffix(".part.mp4")
    ff("-i", section, "-filter_complex", g, "-map", "[o]", *audio, "-t", f"{end - start:.3f}", "-c:v", "libx264",
       "-preset", "veryfast", "-crf", 20, "-maxrate", "12M", "-bufsize", "24M", "-g", 60,
       "-movflags", "+faststart", tmp)
    tmp.replace(out)
    ff("-ss", min(1, dur / 2), "-i", out, "-frames:v", 1, "-vf", "scale=360:-2", out.with_suffix(".jpg"))
    return kind
