"""Learn an edit style from someone else's finished edit.

Measured locally (free): cut points, shot-length stats and pace curve, aspect/format,
whether cuts land on the music beat, loudness, on-screen text/captions (Apple Vision OCR:
position, case, words per caption, colours), face size/eye line (framing), and colour/contrast.
Then ONE Claude call (stats + two contact sheets) turns it into a named style with rules.
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from . import brain, music, styles, vision_mac
from .config import REFS_DIR
from .judge import cache_key, contact_sheet, grab
from .media import FFMPEG, probe

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None


def detect_cuts(path, threshold=9.0):
    cmd = [FFMPEG, "-v", "error", "-i", path, "-vf",
           f"scale=320:-2,scdet=threshold={threshold},metadata=print:file=-", "-an", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    cuts = [float(m) for m in re.findall(r"lavfi\.scd\.time=([\d.]+)", r.stdout)]
    # de-bounce (flashes / fast whips can trigger twice)
    out = []
    for c in cuts:
        if not out or c - out[-1] > 0.12:
            out.append(c)
    return out


def loudness(path):
    r = subprocess.run([FFMPEG, "-v", "info", "-i", path, "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    return float(m[-1]) if m else None


def _dominant_text_colour(img, box):
    H, W = img.shape[:2]
    x0, y0 = int(box["x"] * W), int(box["y"] * H)
    x1, y1 = int((box["x"] + box["w"]) * W), int((box["y"] + box["h"]) * H)
    crop = img[max(y0, 0):max(y1, 1), max(x0, 0):max(x1, 1)].reshape(-1, 3)
    if len(crop) < 10:
        return None
    lum = crop.mean(axis=1)
    bright = crop[lum > np.percentile(lum, 80)]
    b, g, r = np.median(bright, axis=0)
    return "#%02X%02X%02X" % (int(r), int(g), int(b))


def analyse(path, progress=None, use_claude=True, name=None):
    p = progress or (lambda m: None)
    info = probe(path)
    dur = info.get("duration", 0)
    p("Finding cuts…")
    cuts = detect_cuts(path)
    bounds = [0.0] + cuts + [dur]
    shots = np.diff(bounds)
    shots = shots[shots > 0.05]
    thirds = [float(np.mean(shots[int(len(shots) * a):max(int(len(shots) * b), int(len(shots) * a) + 1)]))
              if len(shots) else 0 for a, b in ((0, 1 / 3), (1 / 3, 2 / 3), (2 / 3, 1))]

    p("Checking music and beat sync…")
    beat_sync, tempo, lufs = None, None, loudness(path)
    try:
        with tempfile.TemporaryDirectory() as td:
            wav = str(Path(td) / "a.wav")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", path, "-vn", "-ac", "1", "-ar", "22050", wav],
                           check=True, capture_output=True)
            b = music.analyse(wav)
            tempo = b["tempo"]
            if cuts and b["beats"]:
                bt = np.array(b["beats"])
                near = [np.min(np.abs(bt - c)) < 0.07 for c in cuts]
                beat_sync = float(np.mean(near))
    except Exception:
        pass

    p("Reading framing, captions and colour…")
    n = 15
    ts = [dur * (i + 0.5) / n for i in range(n)]
    frames, texts, face_sizes, eye_lines, sats, contrasts = [], [], [], [], [], []
    tmpdir = Path(tempfile.mkdtemp())
    for t in ts:
        fr = grab(path, t, width=720)
        if not fr:
            continue
        img = fr[0]
        frames.append((t, img))
        if cv2 is not None:
            hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
            sats.append(float(hsv[..., 1].mean() / 255))
            contrasts.append(float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).std() / 255))
        if vision_mac.AVAILABLE:
            jp = tmpdir / f"{t:.2f}.jpg"
            cv2.imwrite(str(jp), img)
            a = vision_mac.analyse_image(str(jp)) or {}
            for f in a.get("faces", []):
                face_sizes.append(f[2])
                eye_lines.append(f[1] - f[2] * 0.15)
            for tx in vision_mac.read_text(str(jp)):
                if tx["conf"] > 0.4 and len(tx["text"].strip()) > 1:
                    tx["t"] = t
                    tx["colour"] = _dominant_text_colour(img, tx)
                    texts.append(tx)
    shutil.rmtree(tmpdir, ignore_errors=True)

    cap = None
    if texts:
        words = [len(t["text"].split()) for t in texts]
        upper = np.mean([t["text"].upper() == t["text"] for t in texts])
        ys = [t["y"] + t["h"] / 2 for t in texts]
        cols = [t["colour"] for t in texts if t["colour"]]
        cap = {"frames_with_text": round(len({t["t"] for t in texts}) / max(len(frames), 1), 2),
               "words_per_caption": round(float(np.median(words)), 1),
               "upper_case": round(float(upper), 2), "y_centre": round(float(np.median(ys)), 3),
               "colours": sorted(set(cols))[:6], "samples": [t["text"] for t in texts[:12]]}

    stats = {
        "file": Path(path).name, "duration": round(dur, 2), "width": info.get("width"), "height": info.get("height"),
        "fps": info.get("fps"), "format": "9:16" if info.get("height", 0) > info.get("width", 1) else "16:9",
        "cuts": len(cuts), "cuts_per_min": round(len(cuts) / max(dur / 60, 1e-6), 1),
        "shot_avg": round(float(np.mean(shots)), 2) if len(shots) else None,
        "shot_median": round(float(np.median(shots)), 2) if len(shots) else None,
        "shot_min": round(float(np.min(shots)), 2) if len(shots) else None,
        "shot_max": round(float(np.max(shots)), 2) if len(shots) else None,
        "pace_thirds": [round(x, 2) for x in thirds],
        "tempo": tempo, "cuts_on_beat": None if beat_sync is None else round(beat_sync, 2),
        "loudness_lufs": lufs, "captions": cap,
        "face_size_avg": round(float(np.mean(face_sizes)), 3) if face_sizes else None,
        "eye_line": round(float(np.median(eye_lines)), 3) if eye_lines else None,
        "saturation": round(float(np.mean(sats)), 3) if sats else None,
        "contrast": round(float(np.mean(contrasts)), 3) if contrasts else None,
    }
    key = cache_key(path)
    sheets = []
    if frames and cv2 is not None:
        sheets.append(contact_sheet(frames[:10], key + "_a"))
        if len(frames) > 10:
            sheets.append(contact_sheet(frames[5:], key + "_b"))

    style = style_from_stats(stats, name)
    if use_claude:
        p("Asking Claude to describe the style…")
        try:
            extra = brain.ask(LEARN_PROMPT.format(stats=json.dumps(stats)), images=sheets)
            style = merge_claude(style, extra)
        except Exception as e:
            style["description"] = (style.get("description", "") + f" (Claude summary skipped: {e})").strip()
    style["learned_from"] = [stats]
    # keep a copy of the reference with the style so the library is self-contained
    ref_dir = REFS_DIR / style["id"]
    ref_dir.mkdir(parents=True, exist_ok=True)
    (ref_dir / "stats.json").write_text(json.dumps(stats, indent=2))
    return style, stats, sheets


def style_from_stats(st, name=None):
    avg = st.get("shot_avg") or 2.5
    beat = (st.get("cuts_on_beat") or 0) > 0.45
    cap = st.get("captions") or {}
    kind = "highlight" if (beat or avg < 1.6) and not (cap and cap.get("frames_with_text", 0) > 0.5) else "talk"
    nm = name or f"Learned: {Path(st['file']).stem}"
    s = {
        "id": styles.slug(nm), "name": nm, "kind": kind,
        "description": f"Learned from {st['file']}: {st['cuts_per_min']} cuts/min, avg shot {avg}s"
                       + (", cuts on the beat" if beat else ""),
        "rules": [],
        "pacing": {"avg_shot_s": avg, "min_shot_s": max(0.3, st.get("shot_min") or 0.4),
                   "max_shot_s": min(12, st.get("shot_max") or 6), "cut_on": "beat" if beat else "pause",
                   "pace_thirds": st.get("pace_thirds")},
        "captions": {"enabled": bool(cap and cap.get("frames_with_text", 0) > 0.4)},
        "audio": {"music": st.get("tempo") is not None and beat},
    }
    if cap:
        s["captions"].update({"max_words": max(1, int(round(cap["words_per_caption"]))),
                              "caption_upper": cap["upper_case"] > 0.6, "caption_y": cap["y_centre"]})
        cols = [c for c in cap.get("colours", []) if c]
        if cols:
            s["captions"]["caption_colour"] = cols[0]
            if len(cols) > 1:
                s["captions"]["accent_colour"] = cols[1]
    if st.get("eye_line"):
        s["framing"] = {"eye_line": st["eye_line"], "face_size": st.get("face_size_avg")}
    return s


LEARN_PROMPT = """You are a senior short-form video editor. Below are measurements of a finished edit and
contact sheets of frames from it (timestamps top-left). Describe its editing style so it can be reproduced.

Measurements: {stats}

Return JSON:
{{"name": "short style name", "description": "1-2 sentences",
  "kind": "talk|highlight|ad",
  "rules": ["6-10 concrete, reproducible editing rules: hook, pacing, shot choice, framing, transitions, text/captions, ending"],
  "hook": {{"enabled": true, "seconds": 2}},
  "slowmo": {{"enabled": false}},
  "transitions": ["e.g. hard cuts, whip pans, flash frames, zoom punches"],
  "caption_look": "font weight/case/colour/position if any",
  "grade_notes": "contrast/saturation/look"}}"""


def merge_claude(style, extra):
    if not isinstance(extra, dict):
        return style
    for k in ("description", "kind", "rules"):
        if extra.get(k):
            style[k] = extra[k]
    if extra.get("name") and style["name"].startswith("Learned:"):
        style["name"] = extra["name"]
    for k in ("hook", "slowmo"):
        if isinstance(extra.get(k), dict):
            style[k] = {**style.get(k, {}), **extra[k]}
    style["notes"] = {k: extra.get(k) for k in ("transitions", "caption_look", "grade_notes") if extra.get(k)}
    return style
