"""Local app server (127.0.0.1 only) + JSON API for the Reel Builder UI."""
import json
import mimetypes
import os
import platform
import subprocess
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import subs, updater, caption_styles, brain, config, jobs, judge, learn, media, music, resolve_bridge, styles, transcribe, vision_mac

UI = Path(__file__).resolve().parent.parent / "ui"
TASKS = {}


def task(fn, *a, **kw):
    tid = uuid.uuid4().hex[:8]
    TASKS[tid] = {"state": "running", "log": [], "result": None}

    def log(m):
        TASKS[tid]["log"].append(f"[{time.strftime('%H:%M:%S')}] {m}")

    def run():
        try:
            TASKS[tid]["result"] = fn(*a, log=log, **kw)
            TASKS[tid]["state"] = "done"
        except Exception as e:
            TASKS[tid]["state"] = "error"
            TASKS[tid]["error"] = str(e)
            log("ERROR: " + str(e))
            log(traceback.format_exc()[-800:])

    threading.Thread(target=run, daemon=True).start()
    return tid


def _judge_many(paths, log):
    out = []
    for i, p in enumerate(paths, 1):
        try:
            r = judge.analyse(p)
            out.append({k: r.get(k) for k in ("name", "path", "score", "verdict", "reasons", "aesthetic",
                                              "sharpness", "stability", "people", "sheet", "best_t", "info")})
        except Exception as e:
            out.append({"name": os.path.basename(p), "path": p, "verdict": "error", "reasons": [str(e)]})
        if i % 5 == 0 or i == len(paths):
            log(f"Judged {i}/{len(paths)}")
    return judge.rank(out)


def _learn(path, name, log):
    st, stats, sheets = learn.analyse(path, progress=log, use_claude=True, name=name or None)
    st = styles.save(st)
    return {"style": st, "stats": stats, "sheets": sheets}


def _scan(folder, log):
    files = media.scan_videos(folder)
    log(f"Found {len(files)} clips")
    out = []
    for i, f in enumerate(files, 1):
        out.append(media.probe(f))
        if i % 25 == 0:
            log(f"Read {i}/{len(files)}")
    return out


def pick(kind="file", prompt="Choose", types=None):
    """Native macOS picker via AppleScript (returns POSIX paths)."""
    if platform.system() != "Darwin":
        return []
    if kind == "folder":
        scr = f'POSIX path of (choose folder with prompt "{prompt}")'
    else:
        t = ""
        if types:
            t = " of type {" + ",".join(f'"{x}"' for x in types) + "}"
        scr = (f'set fs to choose file with prompt "{prompt}"{t} with multiple selections allowed\n'
               'set out to ""\nrepeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\nreturn out')
    r = subprocess.run(["osascript", "-e", scr], capture_output=True, text=True)
    return [x for x in r.stdout.strip().split("\n") if x]


def app_status():
    eng = transcribe._engine()
    return {"version": config.VERSION, "brain": brain.status(), "resolve": resolve_bridge.status(),
            "whisper": eng, "apple_vision": vision_mac.AVAILABLE, "ffmpeg": media.FFMPEG,
            "settings": config.load_settings()}


MEDIA_EXT = {".mov", ".mp4", ".m4v", ".mxf", ".mts", ".mkv", ".avi", ".wav", ".mp3", ".m4a", ".aif", ".aiff"}
_proxy_locks = {}


def make_proxy(path):
    """Low-res H.264 preview for files the built-in player can't decode (cached)."""
    import hashlib
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]
    d = config.CACHE_DIR / "proxies"
    d.mkdir(exist_ok=True)
    out = d / f"{key}.mp4"
    lock = _proxy_locks.setdefault(key, threading.Lock())
    with lock:
        if out.exists() and out.stat().st_size > 0:
            return str(out)
        tmp = d / f"{key}.part.mp4"
        base = [media.FFMPEG, "-v", "error", "-y", "-i", path, "-vf", "scale=-2:720", "-map", "0:v:0", "-map", "0:a:0?",
                "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart"]
        hw = ["-c:v", "h264_videotoolbox", "-b:v", "6M"]
        sw = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p"]
        r = subprocess.run(base + (hw if platform.system() == "Darwin" else sw) + [str(tmp)], capture_output=True)
        if r.returncode != 0 and platform.system() == "Darwin":
            r = subprocess.run(base + sw + [str(tmp)], capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode(errors="ignore")[-300:])
        tmp.replace(out)
    return str(out)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, default=str).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, ctype):
        """Serve a file with HTTP Range support so the video player can scrub."""
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b2 = rng[6:].partition("-")
            if a:
                start = int(a)
                end = int(b2) if b2 else min(size - 1, start + 8 * 1024 * 1024 - 1)
            else:
                start = max(0, size - int(b2))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        length = end - start + 1
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(1024 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/" or not u.path.startswith("/api/"):
                f = UI / ("index.html" if u.path == "/" else u.path.lstrip("/"))
                if f.is_file() and UI in f.resolve().parents or f == UI / "index.html":
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(str(f))[0] or "text/plain")
                return self._send(404, {"error": "not found"})
            p = u.path[5:]
            if p == "status":
                return self._send(200, app_status())
            if p == "drives":
                return self._send(200, media.list_drives())
            if p == "ls":
                return self._send(200, media.list_dir(q["path"]))
            if p == "styles":
                return self._send(200, styles.list_styles())
            if p == "jobs":
                return self._send(200, jobs.list_jobs())
            if p.startswith("jobs/"):
                return self._send(200, jobs.get(p.split("/", 1)[1]))
            if p.startswith("task/"):
                return self._send(200, TASKS.get(p.split("/", 1)[1], {"state": "missing"}))
            if p == "settings":
                return self._send(200, config.load_settings())
            if p == "caption_presets":
                return self._send(200, [{"id": k, **v} for k, v in caption_styles.PRESETS.items()])
            if p == "caption_preview":
                cfg = dict(caption_styles.PRESETS.get(q.get("id", "gold-pop"), caption_styles.PRESETS["gold-pop"]))
                if q.get("pos") in caption_styles.POSITIONS:
                    cfg["y"] = caption_styles.POSITIONS[q["pos"]]
                if q.get("accent"):
                    cfg["accent"] = "#" + q["accent"].lstrip("#")
                if q.get("upper") in ("0", "1"):
                    cfg["upper"] = q["upper"] == "1"
                if q.get("size"):
                    cfg["size"] *= float(q["size"])
                if q.get("words"):
                    cfg["max_words"] = int(q["words"])
                w, h = (540, 960) if q.get("fmt", "9:16") == "9:16" else (960, 540)
                out = config.CACHE_DIR / f"capprev_{abs(hash(json.dumps([cfg, w, q.get('bg')], sort_keys=True)))}.png"
                if not out.exists():
                    caption_styles.preview_png(cfg, w, h, "THIS IS HOW YOUR CAPTIONS WILL LOOK", str(out), q.get("bg"))
                if out.exists():
                    return self._send(200, out.read_bytes(), "image/png")
                return self._send(404, {"error": "preview failed"})
            if p == "lastjob":
                f = config.SUPPORT / "last_job.json"
                return self._send(200, json.loads(f.read_text()) if f.exists() else {})
            if p == "update/check":
                return self._send(200, updater.check())
            if p == "image":  # contact sheets / thumbs from the cache only
                f = Path(q["path"]).resolve()
                if config.CACHE_DIR.resolve() in f.parents and f.exists():
                    return self._send(200, f.read_bytes(), "image/jpeg")
                return self._send(403, {"error": "forbidden"})
            if p == "thumb":
                import hashlib
                w = int(q.get("w", 360))
                t = float(q.get("t", 1))
                st = os.stat(q["path"])
                key = hashlib.sha1(f"{q['path']}|{st.st_size}|{int(st.st_mtime)}|{t:.2f}|{w}".encode()).hexdigest()[:18]
                tf = config.CACHE_DIR / "thumbs" / f"{key}.jpg"
                if not tf.exists():
                    tf.parent.mkdir(exist_ok=True)
                    fr = judge.grab(q["path"], t, width=w)
                    if not fr or judge.cv2 is None:
                        return self._send(404, {"error": "no frame"})
                    judge.cv2.imwrite(str(tf), fr[0], [judge.cv2.IMWRITE_JPEG_QUALITY, 75])
                return self._send(200, tf.read_bytes(), "image/jpeg")
            if p == "media":
                f = q["path"]
                if Path(f).suffix.lower() not in MEDIA_EXT or not os.path.isfile(f):
                    return self._send(403, {"error": "not a media file"})
                ext = Path(f).suffix.lower()
                ctype = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".wav": "audio/wav",
                         ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}.get(ext, "application/octet-stream")
                return self._file(f, ctype)
            if p == "proxy":
                f = q["path"]
                if Path(f).suffix.lower() not in MEDIA_EXT or not os.path.isfile(f):
                    return self._send(403, {"error": "not a media file"})
                return self._file(make_proxy(f), "video/mp4")
            if p == "probe":
                return self._send(200, media.probe(q["path"]))
            return self._send(404, {"error": "unknown"})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path[5:]
        try:
            b = self._json()
            if p == "pick":
                return self._send(200, pick(b.get("kind", "file"), b.get("prompt", "Choose"), b.get("types")))
            if p == "probe_many":
                return self._send(200, [media.probe(x) for x in b["paths"][:2000]])
            if p == "scan":
                return self._send(200, {"task": task(_scan, b["folder"])})
            if p == "judge":
                return self._send(200, {"task": task(_judge_many, b["paths"])})
            if p == "learn":
                return self._send(200, {"task": task(_learn, b["path"], b.get("name"))})
            if p == "music":
                a = music.analyse(b["path"])
                L = float(b.get("length", 30))
                return self._send(200, {"tempo": a["tempo"], "duration": a["duration"], "energy": a["energy"],
                                        "downbeats": a["downbeats"][:400], "suggested_start": music.best_start(a, L)})
            if p == "styles":
                return self._send(200, styles.save(b))
            if p == "styles/delete":
                styles.delete(b["id"])
                return self._send(200, {"ok": True})
            if p == "jobs":
                (config.SUPPORT / "last_job.json").write_text(json.dumps(
                    {k: v for k, v in b.items() if k not in ("quick", "sources", "brief_file", "name", "notes")}))
                return self._send(200, {"id": jobs.start(b)})
            if p == "quick":
                paths = b.get("paths") or media.scan_videos(b["folder"])
                return self._send(200, {"id": jobs.start_quick(paths, b.get("notes", ""), b.get("length", 45),
                                                               b.get("formats", ["9:16"]))})
            if p == "subs":
                paths = b.get("paths") or media.scan_videos(b["folder"])
                return self._send(200, {"id": jobs.start_subs(paths, b.get("style", "standard"),
                                                              b.get("summarise", True), b.get("language") or None)})
            if p == "review":
                return self._send(200, {"id": jobs.start_review(b.get("timeline") or None, b.get("notes", ""),
                                                                b.get("length") or None)})
            if p == "review/build":
                return self._send(200, {"id": jobs.start_build_option(b["job"], int(b["option"]))})
            if p == "subs/timeline":
                return self._send(200, {"id": jobs.start_timeline_subs(b.get("timeline") or None, int(b.get("track", 1)),
                                                                       b.get("style", "standard"), b.get("preset"),
                                                                       bool(b.get("copy")))})
            if p == "subs/timeline/save":
                jd = jobs.get(b["job"])
                src = jd.get("result", {}).get("srt")
                got = pick("folder", "Save the SRT to…")
                if not src or not got:
                    return self._send(200, {"written": []})
                import shutil as _sh
                dst = os.path.join(got[0], os.path.basename(src))
                _sh.copy2(src, dst)
                return self._send(200, {"written": [dst]})
            if p == "subs/save":
                jd = jobs.get(b["job"])
                clips = jd.get("result", {}).get("clips", [])
                if b.get("paths"):
                    clips = [c for c in clips if c["path"] in set(b["paths"])]
                dest = b.get("dest")
                if dest == "pick":
                    got = pick("folder", "Save the SRT files to…")
                    if not got:
                        return self._send(200, {"written": [], "cancelled": True})
                    dest = got[0]
                return self._send(200, {"written": subs.save(clips, dest)})
            if p.startswith("jobs/") and p.endswith("/cancel"):
                return self._send(200, {"ok": jobs.cancel(p.split("/")[1])})
            if p.startswith("jobs/") and p.endswith("/delete"):
                return self._send(200, {"ok": jobs.delete(p.split("/")[1])})
            if p == "claude/test":
                return self._send(200, brain.test_login())
            if p == "claude/login":
                return self._send(200, brain.open_login())
            if p == "open":   # play with macOS itself: QuickTime, Quick Look or Finder
                f = b["path"]
                if platform.system() == "Darwin" and os.path.isfile(f):
                    how = b.get("how", "quicktime")
                    if how == "quicklook":
                        subprocess.Popen(["qlmanage", "-p", f], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    elif how == "finder":
                        subprocess.Popen(["open", "-R", f])
                    else:
                        subprocess.Popen(["open", "-a", "QuickTime Player", f])
                return self._send(200, {"ok": True})
            if p == "reveal":
                if platform.system() == "Darwin" and os.path.exists(b["path"]):
                    subprocess.Popen(["open", "-R" if os.path.isfile(b["path"]) else "", b["path"]] if os.path.isfile(b["path"]) else ["open", b["path"]])
                return self._send(200, {"ok": True})
            if p.startswith("jobs/") and p.endswith("/revise"):
                jid = p.split("/")[1]
                return self._send(200, {"id": jobs.revise(jid, b["edit"], b["notes"], b.get("add_to_style", False))})
            if p.startswith("jobs/") and p.endswith("/build"):
                return self._send(200, {"id": jobs.build_in_resolve(p.split("/")[1])})
            if p.startswith("jobs/") and p.endswith("/render"):
                jd = jobs.get(p.split("/")[1])
                names = jd.get("result", {}).get("timelines", [])
                out = jd.get("result", {}).get("out_dir") or str(config.SUPPORT / "renders")
                return self._send(200, {"jobs": resolve_bridge.queue_renders(names, out, b.get("codec", "H265"),
                                                                             start=bool(b.get("start")))})
            if p == "settings":
                return self._send(200, config.save_settings(b))
            if p == "update/install":
                return self._send(200, {"task": task(lambda log: updater.install(log=log))})
            if p == "update/rollback":
                return self._send(200, {"task": task(lambda log: updater.rollback(b.get("name"), log=log))})
            return self._send(404, {"error": "unknown"})
        except Exception as e:
            return self._send(500, {"error": str(e), "trace": traceback.format_exc()[-800:]})


def serve(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    return srv


if __name__ == "__main__":
    s = serve(int(os.environ.get("PORT", 8765)))
    print(f"Reel Builder on http://127.0.0.1:{s.server_address[1]}")
    s.serve_forever()
