"""Subtitle maker: Whisper SRTs for one, several or all clips + a short summary of what's said in each.

SRT styles:
  standard - broadcast style: up to 2 lines of ~42 characters, 1-6 s each, broken at punctuation/pauses
  reel     - short punchy lines (2-4 words) for vertical video
Summaries: ONE Claude call for every clip together (cheap); optional.
"""
import json
from pathlib import Path

from . import brain, captions, control, media, transcribe


def _ts(t):
    return captions._ts_srt(t)


def standard_cues(words, max_chars=42, max_lines=2, max_dur=6.0, min_dur=1.0, gap_break=0.6):
    cues, cur = [], []

    def text_of(ws):
        return " ".join(w["w"] for w in ws)

    def flush():
        if cur:
            cues.append(list(cur))
            cur.clear()

    for i, w in enumerate(words):
        if cur:
            long_gap = w["s"] - cur[-1]["e"] > gap_break
            too_long = len(text_of(cur + [w])) > max_chars * max_lines
            too_slow = w["e"] - cur[0]["s"] > max_dur
            if long_gap or too_long or too_slow:
                flush()
        cur.append(w)
        if w["w"].endswith((".", "?", "!")) and len(text_of(cur)) > max_chars * 0.6:
            flush()
    flush()
    out = []
    for k, ws in enumerate(cues):
        s, e = ws[0]["s"], ws[-1]["e"]
        nxt = cues[k + 1][0]["s"] if k + 1 < len(cues) else e + min_dur
        e = min(max(e, s + min_dur), max(nxt - 0.04, e))
        txt = text_of(ws)
        if len(txt) > max_chars:  # split into two balanced lines at a space
            mid = len(txt) // 2
            cut = min((i for i, c in enumerate(txt) if c == " "), key=lambda i: abs(i - mid), default=None)
            if cut:
                txt = txt[:cut] + "\n" + txt[cut + 1:]
        out.append({"s": s, "e": e, "text": txt})
    return out


def to_srt(cues):
    lines = []
    for i, c in enumerate(cues, 1):
        lines += [str(i), f"{_ts(c['s'])} --> {_ts(c['e'])}", c["text"], ""]
    return "\n".join(lines)


FILLERS = {"um", "uh", "erm", "er", "ah", "hmm", "mm", "uhm"}


def make_srt(words, style="standard"):
    words = [w for w in words if w["w"].lower().strip(".,!?") not in FILLERS]
    if style == "reel":
        ch = captions.chunk(words, 3, 18)
        return captions.to_srt(ch, upper=False)
    return to_srt(standard_cues(words))


SUM_PROMPT = """Below are transcripts of video clips. For EACH clip write a 1-2 sentence summary of what is said
(who/what it's about, the key point), plus up to 4 topic tags. If a clip is just chatter or unusable, say so.
{clips}
Return JSON: {{"clips": [{{"name": "file name", "summary": "...", "tags": ["..."]}}]}}"""


def run(paths, style="standard", summarise=True, language=None, log=print):
    out = []
    for n, p in enumerate(paths, 1):
        control.progress(5 + 80 * (n - 1) / max(len(paths), 1), f"Subtitles {n}/{len(paths)}")
        info = media.probe(p)
        if not info.get("audio_streams"):
            out.append({"path": p, "name": info["name"], "duration": info.get("duration", 0),
                        "text": "", "srt": "", "summary": "No audio in this clip.", "words": 0})
            log(f"{info['name']}: no audio")
            continue
        log(f"Subtitling {info['name']}…")
        tr = transcribe.transcribe(p, language=language)
        text = " ".join(s["text"] for s in tr["sentences"])
        out.append({"path": p, "name": info["name"], "duration": info.get("duration", 0), "text": text,
                    "srt": make_srt(tr["words"], style), "words": len(tr["words"]), "summary": ""})
    control.progress(86, "Summarising")
    if summarise and any(c["text"] for c in out):
        blocks = "\n\n".join(f"### {c['name']}\n{c['text'][:4000]}" for c in out if c["text"])
        log("Claude is summarising every clip (one call)…")
        try:
            ans = brain.ask(SUM_PROMPT.format(clips=blocks[:80000]))
            by = {x.get("name"): x for x in ans.get("clips", [])}
            for c in out:
                if c["name"] in by:
                    c["summary"] = by[c["name"]].get("summary", "")
                    c["tags"] = by[c["name"]].get("tags", [])
        except brain.BrainError as e:
            log(f"Summaries skipped: {e}")
    for c in out:
        if c["text"] and not c["summary"]:
            c["summary"] = (c["text"][:160] + "…") if len(c["text"]) > 160 else c["text"]
        if not c["text"] and not c["summary"]:
            c["summary"] = "No speech found."
    control.progress(100, "Done")
    return {"clips": out, "style": style}


def save(clips, dest=None):
    """Write SRTs next to each clip (dest=None) or into one folder. Returns written paths."""
    written = []
    for c in clips:
        if not c.get("srt"):
            continue
        folder = Path(dest) if dest else Path(c["path"]).parent
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / (Path(c["path"]).stem + ".srt")
        f.write_text(c["srt"], encoding="utf-8")
        written.append(str(f))
    return written
