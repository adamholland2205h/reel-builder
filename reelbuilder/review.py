"""Review a Resolve timeline and suggest edits.

Local (free): read every clip on V1 (or A1), Whisper the parts actually used (cached), grab a frame from each
shot and lay them out on numbered contact sheets, measure pacing.
Claude (ONE call, Max plan): feedback + 2-4 different edit options as ordered shot lists with trims.
Any option can be built as a NEW timeline (original untouched), graded like the original.
"""
import json
import time
from pathlib import Path

import numpy as np

from . import brain, control, judge, media, resolve_bridge, transcribe
from .config import CACHE_DIR

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

PROMPT = """You are a senior editor reviewing a cut. Below is every shot on the main track of the timeline "{name}"
in order, with its timing, the source file and what's said in it (Whisper). The contact sheet images show one
frame per shot, labelled with the shot number.

Timeline: {duration:.1f}s, {n} shots, average shot {avg:.1f}s, format {w}x{h} at {fps:g}fps.
Adam's notes: {notes}
Target length for options: {length}

SHOTS:
{shots}

Give honest, specific feedback, then 2-4 genuinely different edit options (e.g. tighter cut, hook-first reorder,
story/arc version, punchy short version). Each option is an ordered list of shot numbers (reuse, drop and reorder
freely) with optional trims in seconds off the start/end of that shot. Keep sentences whole; never cut mid-word.
If a line is repeated across takes, use the LAST take.

Return JSON:
{{"summary": "2-3 sentences on the cut as it is",
  "strengths": ["..."], "problems": ["specific, with shot numbers"],
  "quick_fixes": ["small changes to this exact timeline, with shot numbers"],
  "options": [{{"name": "Short name", "idea": "one line", "est_seconds": 30,
               "shots": [{{"n": 3, "trim_start": 0.0, "trim_end": 0.5}}], "why": "one line"}}]}}"""


def _sheet(frames, key, cols=6, tile=300):
    tiles = []
    for n, img in frames:
        if img is None:
            img = np.zeros((int(tile * 9 / 16), tile, 3), np.uint8)
        h = int(img.shape[0] * tile / img.shape[1])
        im = cv2.resize(img, (tile, h))
        cv2.rectangle(im, (0, 0), (46, 26), (0, 0, 0), -1)
        cv2.putText(im, str(n), (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (55, 175, 212), 2, cv2.LINE_AA)
        tiles.append(im)
    h = max(t.shape[0] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 2, cv2.BORDER_CONSTANT) for t in tiles]
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    sheet = np.vstack([np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)])
    out = CACHE_DIR / f"review_{key}.jpg"
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return str(out)


def analyse(name=None, notes="", length=None, log=print):
    control.progress(3, "Reading the timeline")
    tl = resolve_bridge.timeline_dialogue(name, "video", 1)
    items = tl["items"]
    if not items:
        tl = resolve_bridge.timeline_dialogue(name, "audio", 1)
        items = tl["items"]
    if not items:
        raise RuntimeError("No clips on V1 or A1 of that timeline.")
    log(f"'{tl['timeline']}': {len(items)} shots, {tl['duration']:.0f}s")
    shots, frames = [], []
    for n, it in enumerate(items, 1):
        control.progress(5 + 70 * n / len(items), f"Shot {n}/{len(items)}: frame + Whisper")
        mid = (it["src_in"] + it["src_out"]) / 2
        fr = judge.grab(it["src"], mid, width=480)
        frames.append((n, fr[0] if fr else None))
        text = ""
        info = media.probe(it["src"])
        if info.get("audio_streams"):
            try:
                ws = transcribe.transcribe_range(it["src"], it["src_in"], it["src_out"])
                text = " ".join(w["w"] for w in ws if it["src_in"] - 0.1 <= (w["s"] + w["e"]) / 2 <= it["src_out"] + 0.1)
            except Exception as e:
                log(f"  Whisper skipped on shot {n}: {e}")
        shots.append({"n": n, **it, "text": text, "fps_src": info.get("fps"), "dur": round(it["rec_out"] - it["rec_in"], 2)})
    key = f"{abs(hash((tl['timeline'], len(items), time.time())))}"
    sheets = [_sheet(frames[i:i + 24], f"{key}_{i}") for i in range(0, len(frames), 24)] if cv2 is not None else []
    durs = [s["dur"] for s in shots]
    lines = [f"#{s['n']} [{s['rec_in']:.1f}-{s['rec_out']:.1f}s, {s['dur']:.1f}s{', speed ' + str(round(s['speed']*100)) + '%' if abs(s['speed']-1)>0.01 else ''}] "
             f"{Path(s['src']).name}: {s['text'] or '(no speech)'}" for s in shots]
    control.progress(78, "Claude is reviewing the cut")
    log("Claude is reviewing the cut (one call)…")
    ans = brain.ask(PROMPT.format(name=tl["timeline"], duration=tl["duration"], n=len(shots), avg=float(np.mean(durs)),
                                  w=tl["width"], h=tl["height"], fps=tl["fps"], notes=notes or "none",
                                  length=f"about {length}s" if length else "your call per option",
                                  shots="\n".join(lines)[:60000]), images=sheets)
    for op in ans.get("options", []):
        tot = 0.0
        for sh in op.get("shots", []):
            s = next((x for x in shots if x["n"] == int(sh.get("n", 0))), None)
            if s:
                tot += max(0.2, s["dur"] - float(sh.get("trim_start", 0) or 0) - float(sh.get("trim_end", 0) or 0))
        op["calc_seconds"] = round(tot, 1)
    control.progress(100, "Review ready")
    return {"timeline": tl["timeline"], "fps": tl["fps"], "width": tl["width"], "height": tl["height"],
            "duration": tl["duration"], "shots": shots, "sheets": sheets, "review": ans}


def build_option(result, k, log=print):
    """Build option k as a NEW timeline next to the original, graded like the original."""
    op = result["review"]["options"][k]
    shots = {s["n"]: s for s in result["shots"]}
    segs, t = [], 0.0
    for sh in op.get("shots", []):
        s = shots.get(int(sh.get("n", 0)))
        if not s:
            continue
        ts, te = float(sh.get("trim_start", 0) or 0), float(sh.get("trim_end", 0) or 0)
        cut_len = max(0.2, s["dur"] - ts - te)           # length on the original timeline
        src_in = s["src_in"] + ts * s["speed"]
        src_out = src_in + cut_len * s["speed"]
        rec_len = src_out - src_in                          # rebuilt at normal speed (speed ramps not carried over)
        segs.append({"src": s["src"], "src_in": round(src_in, 3), "src_out": round(src_out, 3),
                     "rec_in": round(t, 3), "rec_out": round(t + rec_len, 3), "speed": 1.0,
                     "src_fps": s.get("fps_src") or result["fps"], "zoom": 1.0, "pan": 0.0, "tilt": 0.0})
        t += rec_len
    if not segs:
        raise RuntimeError("That option has no shots.")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in op.get("name", f"Option{k + 1}"))[:30]
    reel = {"timeline_name": f"{result['timeline']}_{safe}", "fps": result["fps"], "width": result["width"],
            "height": result["height"], "segments": segs, "keep_audio": True, "copy_settings_from": result["timeline"]}
    return resolve_bridge.build([reel], {"name": f"Review of {result['timeline']}", "grade_from": result["timeline"]}, log)
