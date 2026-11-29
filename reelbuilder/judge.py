"""Clip judge: local technical scoring (free, fast) + contact sheets for Claude content review.

Adam's rules baked in:
  - check ~10 frames from different parts of each clip before choosing it
  - reject: boring shots, nobody in shot, shots of the floor
  - V-Log aware exposure (black 7.3 IRE, 18% grey 42 IRE, clip ~900/1023)
Only clips that pass the local checks get a contact sheet sent to Claude, to keep usage tiny.
"""
import hashlib
import json
import os
import platform
import subprocess
from pathlib import Path

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from .config import CACHE_DIR
from .media import FFMPEG, probe
from . import vision_mac

N_FRAMES = 10
W = 480
HWACCEL = ["-hwaccel", "videotoolbox"] if platform.system() == "Darwin" else []

_hog = None
_face = None


def _detectors():
    global _hog, _face
    if cv2 is None:
        return None, None
    if _hog is None:
        _hog = cv2.HOGDescriptor()
        _hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        try:
            _face = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
            if _face.empty():
                _face = False
        except Exception:
            _face = False
    return _hog, (_face or None)


def cache_key(path):
    st = os.stat(path)
    return hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]


_aspect_cache = {}


def _height(path, width):
    a = _aspect_cache.get(path)
    if a is None:
        info = probe(path)
        a = info.get("aspect") or 16 / 9
        _aspect_cache[path] = a
    return max(2, int(round(width / a / 2)) * 2)


def grab(path, t, width=W, n=1, fps=None):
    """Decode n frames starting at t seconds, scaled to width. Returns list of BGR arrays."""
    h = _height(path, width)
    vf = f"scale={width}:{h}"
    if fps:
        vf = f"fps={fps}," + vf
    base = ["-v", "error", "-ss", f"{max(t, 0):.3f}", "-i", path,
            "-frames:v", str(n), "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    r = subprocess.run([FFMPEG, *HWACCEL, *base], capture_output=True)
    if (r.returncode != 0 or not r.stdout) and HWACCEL:
        r = subprocess.run([FFMPEG, *base], capture_output=True)
    raw = r.stdout
    fsz = width * h * 3
    k = len(raw) // fsz
    if k < 1:
        return []
    return list(np.frombuffer(raw[:k * fsz], np.uint8).reshape(k, h, width, 3))


def _luma(img):
    f = img.astype(np.float32) / 255.0
    return 0.0722 * f[..., 0] + 0.7152 * f[..., 1] + 0.2126 * f[..., 2]


def _sharp(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def _people(img):
    hog, face = _detectors()
    if hog is None:
        return 0, 0
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    faces = face.detectMultiScale(g, 1.1, 5, minSize=(24, 24)) if face is not None else []
    bodies, w = hog.detectMultiScale(img, winStride=(8, 8), padding=(8, 8), scale=1.06)
    nb = int(sum(1 for x in (w.ravel() if len(w) else []) if x > 0.6))
    return int(len(faces)), nb


def _face_centre(img):
    if cv2 is None:
        return None
    _, face = _detectors()
    if face is None:
        return None
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    faces = face.detectMultiScale(g, 1.1, 5, minSize=(24, 24))
    if not len(faces):
        return None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    H, Wd = g.shape
    return [round((x + w / 2) / Wd, 4), round((y + h / 2) / H, 4), round(w / Wd, 4)]


def _shake(path, t, fps):
    """Camera motion over a 1s burst (10 fps): tracks background features and fits a similarity
    transform with RANSAC, so people/objects moving in frame are ignored. Returns (motion, jerk) in px
    per step at 320px width. Smooth pans = high motion, low jerk; handheld shake = high jerk."""
    frames = grab(path, t, width=320, n=10, fps=10)
    if len(frames) < 4:
        return 0.0, 0.0
    g = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    shifts = []
    for a, b in zip(g, g[1:]):
        p0 = cv2.goodFeaturesToTrack(a, maxCorners=300, qualityLevel=0.01, minDistance=7)
        if p0 is None or len(p0) < 12:
            shifts.append((0.0, 0.0))
            continue
        p1, st, _ = cv2.calcOpticalFlowPyrLK(a, b, p0, None, winSize=(21, 21), maxLevel=3)
        ok = st.ravel() == 1
        if ok.sum() < 10:
            shifts.append((0.0, 0.0))
            continue
        M, inl = cv2.estimateAffinePartial2D(p0[ok], p1[ok], method=cv2.RANSAC, ransacReprojThreshold=2.0)
        if M is None:
            shifts.append((0.0, 0.0))
            continue
        shifts.append((float(M[0, 2]), float(M[1, 2])))
    s = np.array(shifts)
    motion = float(np.mean(np.hypot(s[:, 0], s[:, 1])))
    jerk = float(np.mean(np.hypot(*np.diff(s, axis=0).T))) if len(s) > 2 else 0.0
    return motion, jerk


def analyse(path, info=None, make_sheet=True):
    key = cache_key(path)
    cf = CACHE_DIR / f"judge_{key}.json"
    if cf.exists():
        return json.loads(cf.read_text())
    info = info or probe(path)
    if info.get("aspect"):
        _aspect_cache[path] = info["aspect"]
    dur = info.get("duration", 0) or 0
    fps = info.get("fps", 25) or 25
    is_log = info.get("log", False)
    if dur <= 0 or cv2 is None:
        return {"path": path, "score": 0, "reasons": ["unreadable"], "info": info}

    ts = [dur * (i + 0.5) / N_FRAMES for i in range(N_FRAMES)]
    frames, per = [], []
    for t in ts:
        fr = grab(path, t)
        if not fr:
            continue
        img = fr[0]
        frames.append((t, img))
        y = _luma(img)
        av = None
        if vision_mac.AVAILABLE:
            tmp = CACHE_DIR / f"_f_{key}_{len(frames)}.jpg"
            cv2.imwrite(str(tmp), img, [cv2.IMWRITE_JPEG_QUALITY, 85])
            av = vision_mac.analyse_image(str(tmp))
            tmp.unlink(missing_ok=True)
        if av is not None:
            faces, bodies = len(av["faces"]), av["humans"]
        else:
            faces, bodies = _people(img)
        per.append({
            "aesthetic": av.get("aesthetic") if av else None,
            "utility": av.get("utility") if av else None,
            "face_boxes": av["faces"] if av else [],
            "salient": av.get("salient") if av else None,
            "t": round(t, 2), "sharp": _sharp(img), "median": float(np.median(y)),
            "p99": float(np.percentile(y, 99)), "p1": float(np.percentile(y, 1)),
            "faces": faces, "bodies": bodies,
            "colour": float(np.std(img.astype(np.float32), axis=2).mean()),
            "texture": float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).std()),
        })
    if not per:
        return {"path": path, "score": 0, "reasons": ["could not decode"], "info": info}

    sharp = np.array([p["sharp"] for p in per])
    med = np.array([p["median"] for p in per])
    people = np.array([1 if (p["faces"] or p["bodies"]) else 0 for p in per])
    shakes = [_shake(path, t, fps) for t in (ts[2], ts[5], ts[8]) if t + 1 < dur]
    motion = float(np.mean([s[0] for s in shakes])) if shakes else 0.0
    jerk = float(np.mean([s[1] for s in shakes])) if shakes else 0.0

    # V-Log: 18% grey sits ~0.42, black ~0.07, so ungraded log looks flat/bright. Shift targets.
    lo, hi = (0.20, 0.62) if is_log else (0.12, 0.70)
    clip_level = 0.86 if is_log else 0.985   # S1II V-Log tops out ~900/1023
    exp_ok = float(np.mean((med > lo) & (med < hi)))
    clipped = float(np.mean([p["p99"] > clip_level for p in per]))

    # sharpness normalised against resolution of the analysis frame (480w)
    sharp_n = float(np.clip(np.log10(np.percentile(sharp, 75) + 1) / 3.0, 0, 1))
    people_ratio = float(people.mean())
    texture = float(np.mean([p["texture"] for p in per]))
    colour = float(np.mean([p["colour"] for p in per]))
    variety = float(np.std(med) + np.std([p["colour"] for p in per]) / 50)

    reasons = []
    if sharp_n < 0.35:
        reasons.append("soft / out of focus")
    if jerk > 2.5:
        reasons.append("shaky")
    if exp_ok < 0.5:
        reasons.append("under/over exposed")
    if clipped > 0.5:
        reasons.append("highlights clipped")
    if people_ratio == 0:
        reasons.append("nobody in shot (check)")
    aes = [p["aesthetic"] for p in per if p.get("aesthetic") is not None]
    aesthetic = float(np.mean(aes)) if aes else None
    utility = float(np.mean([1 if p.get("utility") else 0 for p in per])) if aes else 0.0
    if texture < 18 and colour < 6:
        reasons.append("flat / maybe floor or wall")
    if utility > 0.5:
        reasons.append("utility shot (floor/wall/screen-like)")
    if aesthetic is not None and aesthetic < -0.3:
        reasons.append("low aesthetic score")
    if motion < 0.3 and variety < 0.02 and people_ratio < 0.3:
        reasons.append("static / possibly boring")
    if dur < 1.0:
        reasons.append("too short")

    stab = float(np.clip(1 - jerk / 4.0, 0, 1))
    if aesthetic is not None:   # Apple aesthetics available: give it real weight
        score = (24 * sharp_n + 18 * stab + 14 * exp_ok + 16 * min(1.0, people_ratio * 1.5)
                 + 22 * (aesthetic + 1) / 2 + 6 * float(np.clip(texture / 50, 0, 1))) - 15 * clipped - 12 * utility
    else:
        score = (32 * sharp_n + 22 * stab + 18 * exp_ok + 18 * min(1.0, people_ratio * 1.5)
                 + 10 * float(np.clip(texture / 50, 0, 1))) - 15 * clipped
    if dur < 1.0:
        score *= 0.5
    best = max(per, key=lambda p: p["sharp"] * (1.5 if (p["faces"] or p["bodies"]) else 1.0))

    # face position over time for reframing (talking heads)
    if any(p.get("face_boxes") for p in per):
        centres = [max(p["face_boxes"], key=lambda f: f[2]) for p in per if p.get("face_boxes")]
    else:
        centres = [c for c in (_face_centre(img) for _, img in frames) if c]

    res = {
        "path": path, "name": os.path.basename(path), "key": key, "info": info,
        "score": round(float(np.clip(score, 0, 100)), 1),
        "sharpness": round(sharp_n, 3), "stability": round(stab, 3), "motion": round(motion, 2),
        "exposure_ok": round(exp_ok, 2), "clipped": round(clipped, 2),
        "people": round(people_ratio, 2), "reasons": reasons,
        "aesthetic": None if aesthetic is None else round(aesthetic, 3), "utility": round(utility, 2),
        "best_t": best["t"], "face_track": centres,
        "frames": [{k: (round(v, 3) if isinstance(v, float) else v) for k, v in p.items()} for p in per],
        "verdict": "reject" if any(r in reasons for r in ("soft / out of focus", "shaky", "too short")) else
                   ("check" if reasons else "good"),
    }
    if make_sheet and frames:
        res["sheet"] = contact_sheet(frames, key)
    cf.write_text(json.dumps(res))
    return res


def contact_sheet(frames, key, cols=5, tile=320):
    """One JPEG with the 10 sampled frames: the only image Claude ever sees per clip."""
    tiles = []
    for t, img in frames[:10]:
        h = int(img.shape[0] * tile / img.shape[1])
        im = cv2.resize(img, (tile, h))
        cv2.putText(im, f"{t:.1f}s", (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 215, 255), 1, cv2.LINE_AA)
        tiles.append(im)
    h = max(t.shape[0] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 0, cv2.BORDER_CONSTANT) for t in tiles]
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
    sheet = np.vstack(rows)
    out = CACHE_DIR / f"sheet_{key}.jpg"
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return str(out)


def rank(results):
    order = {"good": 0, "check": 1, "reject": 2}
    return sorted(results, key=lambda r: (order.get(r.get("verdict"), 3), -r.get("score", 0)))
