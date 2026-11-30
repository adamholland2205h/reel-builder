"""Captions from Whisper words, re-timed onto the edit (record timeline).

Outputs:
  - SRT  -> imported into Resolve as a subtitle track (editable there)
  - ASS  -> styled word-highlight captions (white, keyword in accent colour, waist height)
            for burn-in on the finished render if the style asks for it.
Rule: no captions while a hook/title card is on screen (Adam).
"""
import re

FILLERS = {"um", "uh", "erm", "er", "ah", "like,", "you know,"}


def _ts_srt(t):
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s - int(s)) * 1000)):03d}".replace(",1000", ",999")


def _ts_ass(t):
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def retime(words, segments):
    """Map source-time words into record time for an edit.
    segments: [{"src_in": s, "src_out": s, "rec_in": s}]  -> list of words in record time."""
    out = []
    for sg in segments:
        for w in words:
            if w.get("src") and sg.get("src") and w["src"] != sg["src"]:
                continue
            mid = (w["s"] + w["e"]) / 2
            if sg["src_in"] <= mid < sg["src_out"]:
                s = sg["rec_in"] + max(w["s"], sg["src_in"]) - sg["src_in"]
                e = sg["rec_in"] + min(w["e"], sg["src_out"]) - sg["src_in"]
                out.append({**w, "s": round(s, 3), "e": round(e, 3)})
    return out


def chunk(words, max_words=3, max_chars=18, max_gap=0.45, blocked=()):
    """Short punchy caption chunks for reels. blocked = [(start,end)] e.g. hook card times."""
    chunks, cur = [], []

    def flush():
        if cur:
            chunks.append({"s": cur[0]["s"], "e": cur[-1]["e"], "words": list(cur)})
            cur.clear()

    for i, w in enumerate(words):
        if w["w"].lower().strip(".,!?") in FILLERS:
            continue
        if any(a <= w["s"] < b for a, b in blocked):
            flush()
            continue
        text_len = sum(len(x["w"]) + 1 for x in cur) + len(w["w"])
        if cur and (len(cur) >= max_words or text_len > max_chars or w["s"] - cur[-1]["e"] > max_gap
                    or (w.get("clip") is not None and w.get("clip") != cur[-1].get("clip"))):
            flush()
        cur.append(w)
        if w["w"].endswith((".", "?", "!", ",")):
            flush()
    flush()
    # close tiny gaps so captions don't flicker
    for a, b in zip(chunks, chunks[1:]):
        if 0 < b["s"] - a["e"] < 0.25:
            a["e"] = b["s"]
    return chunks


def clean(t):
    return re.sub(r"\s+", " ", t).strip()


def to_srt(chunks, upper=False):
    lines = []
    for i, c in enumerate(chunks, 1):
        txt = clean(" ".join(w["w"] for w in c["words"]))
        txt = txt.upper() if upper else txt
        lines += [str(i), f"{_ts_srt(c['s'])} --> {_ts_srt(c['e'])}", txt, ""]
    return "\n".join(lines)


def _ass_colour(hex_rgb, alpha=0):
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def to_ass(chunks, width, height, style):
    """Word-by-word highlight (active word in accent colour)."""
    font = style.get("caption_font", "Montserrat ExtraBold")
    size = int(height * style.get("caption_size", 0.045))
    y_pos = style.get("caption_y", 0.62)  # waist height in 9:16
    base = _ass_colour(style.get("caption_colour", "#FFFFFF"))
    accent = _ass_colour(style.get("accent_colour", "#D4AF37"))
    outline = max(2, size // 14)
    margin_v = int(height * (1 - y_pos))
    keywords = {k.lower() for k in style.get("keywords", [])}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{base},{accent},&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{outline},2,2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    upper = style.get("caption_upper", True)
    for c in chunks:
        ws = c["words"]
        for j, w in enumerate(ws):
            s = w["s"] if j else c["s"]
            e = ws[j + 1]["s"] if j + 1 < len(ws) else c["e"]
            parts = []
            for k, x in enumerate(ws):
                t = x["w"].upper() if upper else x["w"]
                is_kw = x["w"].lower().strip(".,!?") in keywords
                if k == j or is_kw:
                    parts.append(r"{\c" + accent + r"}" + t + r"{\c" + base + r"}")
                else:
                    parts.append(t)
            pop = r"{\fscx104\fscy104\t(0,80,\fscx100\fscy100)}" if j == 0 else ""
            ev.append(f"Dialogue: 0,{_ts_ass(s)},{_ts_ass(e)},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    return head + "\n".join(ev) + "\n"
