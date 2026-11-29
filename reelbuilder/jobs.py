"""Job runner: brief -> plan -> Resolve timelines -> scope check, with a live log the UI polls.
Also handles revision notes on an edit ("tighten the start", "end on the crowd") -> new _v2 timelines.
"""
import json
import threading
import time
import traceback
import uuid
import zipfile
import re
from pathlib import Path

from . import brain, judge, media, planner, resolve_bridge, styles, transcribe
from .config import JOBS_DIR

RUNNING = {}


def brief_text(path):
    """Text from an attached brief (txt/md/rtf/docx/pdf)."""
    p = Path(path)
    ext = p.suffix.lower()
    try:
        if ext in (".txt", ".md"):
            return p.read_text(errors="ignore")
        if ext == ".docx":
            with zipfile.ZipFile(p) as z:
                xml = z.read("word/document.xml").decode("utf8", "ignore")
            return re.sub(r"<[^>]+>", " ", xml.replace("</w:p>", "\n"))
        if ext == ".pdf":
            from pypdf import PdfReader
            return "\n".join((pg.extract_text() or "") for pg in PdfReader(str(p)).pages)
        if ext == ".rtf":
            return re.sub(r"\\[a-z]+\d* ?|[{}]", "", p.read_text(errors="ignore"))
    except Exception as e:
        return f"(couldn't read brief: {e})"
    return ""


class Job:
    def __init__(self, spec):
        self.id = spec.get("id") or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.spec = spec
        self.dir = JOBS_DIR / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.logf = self.dir / "log.txt"
        self.state = "queued"
        self.result = {}

    def log(self, msg):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with open(self.logf, "a") as f:
            f.write(line + "\n")

    def save(self):
        tmp = self.dir / "job.json.tmp"
        tmp.write_text(json.dumps(
            {"id": self.id, "spec": self.spec, "state": self.state, "result": self.result}, indent=2, default=str))
        tmp.replace(self.dir / "job.json")

    # ------------------------------------------------------------------
    def run(self):
        sp = self.spec
        try:
            self.state = "running"
            self.save()
            style = styles.get(sp["style"])
            if sp.get("brief_file"):
                sp["notes"] = (sp.get("notes", "") + "\n\nCLIENT BRIEF:\n" + brief_text(sp["brief_file"])[:6000]).strip()
            # sources: selected files, or every video in the chosen folder
            srcs = sp.get("sources") or []
            if not srcs and sp.get("folder"):
                srcs = media.scan_videos(sp["folder"])
            if not srcs:
                raise RuntimeError("No footage selected.")
            sp["sources"] = srcs
            sp.setdefault("out_dir", str(Path(sp.get("folder") or Path(srcs[0]).parent) / "Reel Builder exports" / self.id))
            mode = sp.get("mode") or ("highlight" if style["kind"] == "highlight" else "talk")
            self.log(f"Style: {style['name']}  |  mode: {mode}  |  formats: {', '.join(sp.get('formats', ['9:16']))}"
                     f"  |  {sp.get('fps', 25)} fps  |  {sp.get('length', 30)}s")
            if mode == "talk":
                if len(srcs) > 1:  # pick the longest clip with audio as the talk
                    infos = [media.probe(s) for s in srcs]
                    infos = [i for i in infos if i.get("audio_streams")]
                    srcs = [max(infos, key=lambda i: i.get("duration", 0))["path"]] if infos else srcs[:1]
                    sp["sources"] = srcs
                plan = planner.plan_talk(sp, style, self.log)
            else:
                plan = planner.plan_highlight(sp, style, self.log)
            if not plan["reels"]:
                raise RuntimeError("Nothing usable was picked. Try different notes or a longer length.")
            built = planner.finish(plan, sp, style, self.log)
            (self.dir / "plan.json").write_text(json.dumps({"mode": plan["mode"], "reels": built,
                                                            "judged": plan.get("judged")}, indent=2, default=str))
            self.result = {"mode": plan["mode"], "edits": [
                {"name": b["timeline_name"], "duration": b["segments"][-1]["rec_out"] if b["segments"] else 0,
                 "cuts": len(b["segments"]),
                 "format": b["format"], "hook": b.get("hook"), "why": b.get("why")} for b in built],
                "judged": plan.get("judged"), "out_dir": sp["out_dir"]}
            if sp.get("build_in_resolve", True):
                st = resolve_bridge.ensure_running(self.log)
                if st.get("ok") and st.get("project"):
                    self.log(f"Resolve {st['version']} — project '{st['project']}'")
                    names = resolve_bridge.build(built, sp, self.log)
                    self.result["timelines"] = names
                    if sp.get("scope_check", True):
                        try:
                            self.result["scopes"] = resolve_bridge.scope_check_timelines(
                                names, self.log, night=bool(sp.get("night")))
                        except Exception as e:
                            self.log(f"Scope check skipped: {e}")
                else:
                    self.log("Resolve not reachable — plans saved; open Resolve and press 'Build in Resolve'. "
                             + st.get("message", ""))
            self.state = "done"
            self.log("Done ✓")
        except Exception as e:
            self.state = "error"
            self.result["error"] = str(e)
            self.log("ERROR: " + str(e))
            self.log(traceback.format_exc()[-1500:])
        self.save()


def start(spec):
    j = Job(spec)
    RUNNING[j.id] = j
    j.save()
    threading.Thread(target=j.run, daemon=True).start()
    return j.id


def get(job_id):
    j = RUNNING.get(job_id)
    d = JOBS_DIR / job_id
    try:
        data = json.loads((d / "job.json").read_text()) if (d / "job.json").exists() else {}
    except json.JSONDecodeError:
        data = {"id": job_id}
    log = (d / "log.txt").read_text() if (d / "log.txt").exists() else ""
    if j:
        data["state"] = j.state
        data["result"] = j.result
    data["log"] = log[-20000:]
    return data


def list_jobs(n=30):
    out = []
    for d in sorted(JOBS_DIR.iterdir(), reverse=True)[:n]:
        f = d / "job.json"
        if f.exists():
            try:
                j = json.loads(f.read_text())
            except json.JSONDecodeError:
                continue
            if j["state"] in ("running", "queued") and j["id"] not in RUNNING:
                j["state"] = "interrupted"
            out.append({"id": j["id"], "state": j["state"], "style": j["spec"].get("style"),
                        "name": j["spec"].get("name"), "edits": len(j.get("result", {}).get("edits", []))})
    return out


# ---------------------------------------------------------------- revisions
REVISE_PROMPT = """You are revising a reel edit. Current edit "{name}" uses these transcript sentence ranges: {ranges}
Adam's notes on this edit: {notes}
Style rules: {rules}
Transcript:
{transcript}
Return JSON: {{"hook": "...", "ranges": [[a, b]], "keywords": ["..."], "changes": "one line summary"}}"""


def revise(job_id, edit_name, notes, add_to_style=False):
    d = JOBS_DIR / job_id
    jd = json.loads((d / "job.json").read_text())
    plan = json.loads((d / "plan.json").read_text())
    sp = dict(jd["spec"])
    style = styles.get(sp["style"])
    if add_to_style:
        style["rules"] = list(style.get("rules", [])) + [notes.strip()]
        styles.save(style)
    j = Job({**sp, "id": job_id + "-rev-" + uuid.uuid4().hex[:3], "revision_of": job_id})
    RUNNING[j.id] = j

    def work():
        try:
            j.state = "running"
            target = next(r for r in plan["reels"] if r["timeline_name"] == edit_name)
            base = re.sub(r"_(9x16|16x9|1x1|4x5)$", "", target["timeline_name"])
            if plan["mode"] == "talk":
                tr = transcribe.transcribe(target["segments"][0]["src"], progress=j.log)
                # map current segments back to sentence ids
                ids = [s["id"] for s in tr["sentences"]
                       if any(sg["src_in"] - 0.2 <= s["s"] < sg["src_out"] for sg in target["segments"])]
                ranges = _ids_to_ranges(ids)
                j.log("Asking Claude to apply your notes…")
                ans = brain.ask(REVISE_PROMPT.format(name=base, ranges=ranges, notes=notes,
                                                     rules="; ".join(style.get("rules", [])),
                                                     transcript=transcribe.compact_transcript(tr)), cache=False)
                segs = planner._segments_from_ranges(tr, ans.get("ranges", ranges))
                newplan = {"mode": "talk", "transcript": tr, "reels": [{
                    "name": base + "_v2", "hook": ans.get("hook", target.get("hook", "")),
                    "keywords": ans.get("keywords", []), "src": segs[0] and target["segments"][0]["src"],
                    "segments": segs, "why": ans.get("changes")}]}
                j.log("Changes: " + str(ans.get("changes")))
            else:
                sp2 = {**sp, "notes": (sp.get("notes") or "") + "\nREVISION NOTES: " + notes, "name": base + "_v2"}
                newplan = planner.plan_highlight(sp2, style, j.log)
            built = planner.finish(newplan, sp, style, j.log)
            if resolve_bridge.ensure_running(j.log).get("project"):
                j.result["timelines"] = resolve_bridge.build(built, sp, j.log)
            j.result["edits"] = [{"name": b["timeline_name"], "cuts": len(b["segments"]), "format": b["format"]} for b in built]
            (j.dir / "plan.json").write_text(json.dumps({"mode": newplan["mode"], "reels": built}, indent=2, default=str))
            j.state = "done"
            j.log("Revision done ✓")
        except Exception as e:
            j.state = "error"
            j.log("ERROR: " + str(e))
            j.log(traceback.format_exc()[-1200:])
        j.save()

    j.save()
    threading.Thread(target=work, daemon=True).start()
    return j.id


def _ids_to_ranges(ids):
    out = []
    for i in sorted(set(ids)):
        if out and i == out[-1][1] + 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def build_in_resolve(job_id):
    d = JOBS_DIR / job_id
    jd = json.loads((d / "job.json").read_text())
    plan = json.loads((d / "plan.json").read_text())
    j = Job({**jd["spec"], "id": job_id + "-build-" + uuid.uuid4().hex[:3]})
    RUNNING[j.id] = j

    def work():
        try:
            j.state = "running"
            st = resolve_bridge.ensure_running(j.log)
            if not (st.get("ok") and st.get("project")):
                raise RuntimeError("Resolve isn't ready: " + st.get("message", "open a project in Resolve"))
            j.result["timelines"] = resolve_bridge.build(plan["reels"], jd["spec"], j.log)
            j.state = "done"
            j.log("Done ✓")
        except Exception as e:
            j.state = "error"
            j.log("ERROR: " + str(e))
        j.save()

    threading.Thread(target=work, daemon=True).start()
    return j.id
