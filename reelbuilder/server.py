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
                fr = judge.grab(q["path"], float(q.get("t", 1)), width=int(q.get("w", 360)))
                if fr and judge.cv2 is not None:
                    ok, buf = judge.cv2.imencode(".jpg", fr[0], [judge.cv2.IMWRITE_JPEG_QUALITY, 75])
                    return self._send(200, buf.tobytes(), "image/jpeg")
                return self._send(404, {"error": "no frame"})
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
