"""Drive discovery and clip metadata (ffprobe)."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

VIDEO_EXT = {".mov", ".mp4", ".mxf", ".mts", ".m4v", ".avi", ".mkv", ".braw", ".r3d"}
AUDIO_EXT = {".wav", ".mp3", ".aif", ".aiff", ".m4a", ".flac"}
SKIP_DIRS = {".Spotlight-V100", ".Trashes", ".fseventsd", ".TemporaryItems",
             "CacheClip", ".gallery", "Resolve Project Backups", "OptimizedMedia",
             "ProxyMedia", ".DocumentRevisions-V100", "Reel Builder exports"}


def find_tool(name):
    for p in (shutil.which(name), f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}",
              str(Path.home() / ".homebrew" / "bin" / name)):
        if p and os.path.exists(p):
            return p
    return name


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


def list_drives():
    """External drives under /Volumes (Mac). Falls back to REELBUILDER_DRIVES for tests."""
    roots = []
    env = os.environ.get("REELBUILDER_DRIVES")
    if env:
        roots = [Path(p) for p in env.split(os.pathsep)]
    elif Path("/Volumes").exists():
        roots = [p for p in Path("/Volumes").iterdir()
                 if p.is_dir() and p.name not in ("Macintosh HD", "Recovery", "Preboot")]
    out = []
    for r in roots:
        try:
            du = shutil.disk_usage(r)
            out.append({"name": r.name, "path": str(r),
                        "total_gb": round(du.total / 1e9, 1), "free_gb": round(du.free / 1e9, 1)})
        except OSError:
            continue
    return out


def list_dir(path):
    p = Path(path)
    items = []
    for c in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        if c.name.startswith(".") or c.name in SKIP_DIRS:
            continue
        if c.is_dir():
            items.append({"name": c.name, "path": str(c), "type": "dir"})
        elif c.suffix.lower() in VIDEO_EXT | AUDIO_EXT:
            items.append({"name": c.name, "path": str(c), "type": "video" if c.suffix.lower() in VIDEO_EXT else "audio",
                          "size_mb": round(c.stat().st_size / 1e6, 1)})
    return items


def scan_videos(folder, limit=2000):
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        for f in sorted(files):
            if f.startswith("._") or f.endswith("_captions.mov"):
                continue
            if Path(f).suffix.lower() in VIDEO_EXT:
                found.append(os.path.join(root, f))
                if len(found) >= limit:
                    return found
    return found


def camera_from_name(name):
    n = name.upper()
    if re.match(r"^P\d{7}", n):
        return "Lumix S1II"
    if n.startswith("DJI_") or n.startswith("DJI"):
        return "Mavic 4 Pro"
    if n.startswith("DSCF"):
        return "Fujifilm"
    if n.startswith("IMG_"):
        return "iPhone"
    return "Other"


def _rate(s):
    try:
        a, b = s.split("/")
        return round(float(a) / float(b), 3) if float(b) else 0.0
    except Exception:
        return 0.0


def probe(path):
    cmd = [FFPROBE, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return {"path": path, "error": r.stderr.strip()[:300]}
    j = json.loads(r.stdout)
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = [s for s in j.get("streams", []) if s.get("codec_type") == "audio"]
    dur = float(j.get("format", {}).get("duration", 0) or 0)
    tags = j.get("format", {}).get("tags", {}) or {}
    created = tags.get("creation_time") or (v or {}).get("tags", {}).get("creation_time") if v else tags.get("creation_time")
    if not created:
        try:
            import datetime
            created = datetime.datetime.fromtimestamp(os.path.getmtime(path)).isoformat()
        except Exception:
            created = None
    info = {
        "path": path, "name": os.path.basename(path), "duration": round(dur, 3), "created": created,
        "camera": camera_from_name(os.path.basename(path)),
        "audio_streams": len(a),
        "audio_channels": a[0].get("channels", 0) if a else 0,
    }
    if v:
        w, h = int(v.get("width", 0)), int(v.get("height", 0))
        # rotation (phone clips)
        rot = 0
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = abs(int(sd["rotation"]))
        if rot in (90, 270):
            w, h = h, w
        fps = _rate(v.get("avg_frame_rate", "0/1")) or _rate(v.get("r_frame_rate", "0/1"))
        info.update({
            "width": w, "height": h, "fps": fps, "codec": v.get("codec_name"),
            "pix_fmt": v.get("pix_fmt"), "bit_depth": int(v.get("bits_per_raw_sample") or 0) or (10 if "10" in (v.get("pix_fmt") or "") else 8),
            "open_gate": bool(w and h and abs(w / h - 1.5) < 0.02),
            "aspect": round(w / h, 3) if h else 0,
            "frames": int(round(dur * fps)) if fps else 0,
            "color_transfer": v.get("color_transfer"),
        })
        # S1II V-Log clips carry no colour tags (normal per grading notes); flag log for 10-bit Lumix/DJI
        info["log"] = info["camera"] in ("Lumix S1II", "Mavic 4 Pro") and info["bit_depth"] >= 10
    return info
