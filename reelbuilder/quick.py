"""Quick suggest: every clip -> skip silent ones -> Whisper subs -> ONE Claude call reads all the subs
and suggests an edit (order, in/out by sentence, hook, B-roll cutaways). Fast and cheap:
local speech check, cached transcripts, compact numbered transcript, single call.
"""
import json
import re
import subprocess

from . import brain, control, media, transcribe
from .media import FFMPEG

PROMPT = """You are a fast, decisive video editor. Below are Whisper subtitles from every clip with speech
(numbered C<clip>.<sentence>) plus a list of clips with no speech (B-roll). Suggest ONE strong edit.

Adam's notes: {notes}
Target length: about {length}s (speech runs ~2.6 words/sec). Format: {formats}.
Rules: open with a hook, give a clear setup, keep the best lines only, cut filler and false starts,
if a line is repeated across takes use the LAST take, never end mid-thought, end on a strong line.
Use B-roll clips as cutaways over speech where they fit (2-4s each).

SPEECH CLIPS:
{transcript}

B-ROLL (no speech):
{broll}

Return JSON:
{{"title": "Short_Name", "hook": "hook card text (max 7 words)", "summary": "one line on the edit",
 "segments": [{{"clip": 1, "from": 0, "to": 3, "why": "short reason"}}],
 "broll": [{{"over_segment": 0, "clip": 5, "seconds": 3}}],
 "keywords": ["word"], "alternatives": ["another edit idea in one line", "another"]}}"""


def has_speech(path, info):
    """Cheap local check: audio present and loud enough over a fair share of the clip."""
    if not info.get("audio_streams"):
        return False
    r = subprocess.run([FFMPEG, "-v", "info", "-i", path, "-vn", "-af",
                        "silencedetect=noise=-38dB:d=0.6", "-f", "null", "-"], capture_output=True, text=True)
    sil = sum(float(x) for x in re.findall(r"silence_duration: ([\d.]+)", r.stderr))
    dur = info.get("duration") or 1
    return (dur - sil) / dur > 0.25 and dur > 1.5


def analyse(paths, notes="", length=45, formats=("9:16",), log=print):
    infos = []
    for i, p in enumerate(paths, 1):
        control.progress(2 + 18 * i / len(paths), f"Reading clip {i}/{len(paths)}")
        infos.append(media.probe(p))
    speech, broll = [], []
    for inf in infos:
        (speech if has_speech(inf["path"], inf) else broll).append(inf)
    log(f"{len(speech)} clip(s) with speech, {len(broll)} B-roll clip(s)")
    clips, lines = [], []
    for n, inf in enumerate(speech, 1):
        control.progress(20 + 60 * n / max(len(speech), 1), f"Subtitles {n}/{len(speech)}")
        log(f"Subtitles: {inf['name']}")
        tr = transcribe.transcribe(inf["path"], progress=None)
        cid = len(clips) + 1
        clips.append({"id": cid, "path": inf["path"], "name": inf["name"], "duration": inf["duration"],
                      "created": inf.get("created"), "sentences": tr["sentences"]})
        lines.append(f"C{cid} {inf['name']} ({inf['duration']:.0f}s)")
        for s in tr["sentences"]:
            lines.append(f"  [C{cid}.{s['id']} {s['s']:.1f}s] {s['text']}")
    b_list = []
    for inf in broll:
        cid = len(clips) + len(b_list) + 1
        b_list.append({"id": cid, "path": inf["path"], "name": inf["name"], "duration": inf["duration"]})
    if not clips:
        raise RuntimeError("No speech found in these clips. Use New edit with a highlight style instead.")
    control.progress(82, "Claude is suggesting an edit")
    log("Claude is reading the subtitles (one call)…")
    ans = brain.ask(PROMPT.format(notes=notes or "none", length=int(length), formats=", ".join(formats),
                                  transcript="\n".join(lines)[:70000],
                                  broll="\n".join(f"C{b['id']} {b['name']} ({b['duration']:.0f}s)" for b in b_list) or "none"))
    # attach readable text to each suggested segment
    by_id = {c["id"]: c for c in clips}
    total = 0.0
    for sg in ans.get("segments", []):
        c = by_id.get(int(sg.get("clip", 0)))
        if not c:
            continue
        ss = [s for s in c["sentences"] if int(sg["from"]) <= s["id"] <= int(sg["to"])]
        sg["text"] = " ".join(s["text"] for s in ss)
        sg["name"] = c["name"]
        sg["seconds"] = round(sum(s["e"] - s["s"] for s in ss), 1)
        total += sg["seconds"]
    ans["est_seconds"] = round(total, 1)
    control.progress(100, "Suggestion ready")
    return {"suggestion": ans, "clips": [{k: v for k, v in c.items() if k != "sentences"} for c in clips],
            "broll": b_list}


def to_plan(result, log=print):
    """Turn an (edited) suggestion into a planner 'talk' plan across many clips, with B-roll cutaways."""
    from .planner import _segments_from_ranges
    sug = result["suggestion"]
    clips = {c["id"]: c for c in result["clips"]}
    brolls = {b["id"]: b for b in result.get("broll", [])}
    words, segs, seg_index = [], [], []
    trs = {}
    for k, sg in enumerate(sug.get("segments", [])):
        c = clips.get(int(sg.get("clip", 0)))
        if not c:
            continue
        tr = trs.setdefault(c["path"], transcribe.transcribe(c["path"]))
        parts = _segments_from_ranges(tr, [[int(sg["from"]), int(sg["to"])]])
        for p in parts:
            p["src"] = c["path"]
            segs.append(p)
            seg_index.append(k)
    for path, tr in trs.items():
        words += [{**w, "src": path} for w in tr["words"]]
    overlays = []
    for b in sug.get("broll", []) or []:
        bc = brolls.get(int(b.get("clip", 0))) or clips.get(int(b.get("clip", 0)))
        if bc is None:
            continue
        overlays.append({"src": bc["path"], "over": int(b.get("over_segment", 0)),
                         "seconds": float(b.get("seconds", 3)), "duration": bc.get("duration", 5)})
    reel = {"name": sug.get("title") or "Quick_Edit", "hook": sug.get("hook", ""), "keywords": sug.get("keywords", []),
            "why": sug.get("summary"), "src": segs[0]["src"] if segs else None, "segments": segs,
            "overlays": overlays, "seg_index": seg_index}
    return {"mode": "talk", "transcript": {"words": words}, "reels": [reel]}
