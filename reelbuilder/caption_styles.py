"""Subtitle style presets + rendering them as a transparent captions layer (ProRes 4444 with alpha).

The layer goes on V2 in Resolve above the edit, so captions are styled and animated exactly as previewed,
and can still be switched off in Resolve. The plain SRT also goes on a (disabled) subtitle track for edits.
Fonts are macOS system fonts, so nothing needs installing.
"""
import subprocess
from pathlib import Path

from .media import FFMPEG

PRESETS = {
    "gold-pop": {
        "name": "Gold pop (adamtemedia)", "font": "Avenir Next", "bold": True, "size": 0.050, "upper": True,
        "colour": "#FFFFFF", "accent": "#D4AF37", "outline": 0.10, "shadow": 2, "box": False,
        "y": 0.62, "max_words": 3, "max_chars": 18, "animation": "pop",
        "about": "Bold white captions, active word in gold, small pop on each line. Waist height.",
    },
    "pink-keyword": {
        "name": "Pink keyword (Inked PR)", "font": "Avenir Next", "bold": True, "size": 0.048, "upper": True,
        "colour": "#FFFFFF", "accent": "#FF009C", "outline": 0.10, "shadow": 2, "box": False,
        "y": 0.62, "max_words": 3, "max_chars": 18, "animation": "pop",
        "about": "White captions with hot-pink keywords, waist height, like the Inked PR reels.",
    },
    "karaoke": {
        "name": "Karaoke fill", "font": "Avenir Next", "bold": True, "size": 0.050, "upper": True,
        "colour": "#FFFFFF", "accent": "#D4AF37", "outline": 0.10, "shadow": 2, "box": False,
        "y": 0.62, "max_words": 4, "max_chars": 22, "animation": "karaoke",
        "about": "The line appears whole and each word fills gold as it is spoken.",
    },
    "one-word": {
        "name": "One word, big", "font": "Avenir Next", "bold": True, "size": 0.085, "upper": True,
        "colour": "#FFFFFF", "accent": "#D4AF37", "outline": 0.08, "shadow": 3, "box": False,
        "y": 0.52, "max_words": 1, "max_chars": 14, "animation": "pop",
        "about": "One big word at a time in the centre. High energy, good for hooks and ads.",
    },
    "boxed": {
        "name": "Boxed", "font": "Helvetica Neue", "bold": True, "size": 0.040, "upper": False,
        "colour": "#FFFFFF", "accent": "#D4AF37", "outline": 0.0, "shadow": 0, "box": True, "box_colour": "#000000",
        "box_alpha": 0.25, "y": 0.70, "max_words": 5, "max_chars": 26, "animation": "none",
        "about": "Sentence case white text on a black box. Clean, readable on busy footage.",
    },
    "clean-lower": {
        "name": "Clean lower third", "font": "Helvetica Neue", "bold": True, "size": 0.034, "upper": False,
        "colour": "#FFFFFF", "accent": "#FFFFFF", "outline": 0.06, "shadow": 1, "box": False,
        "y": 0.80, "max_words": 7, "max_chars": 34, "animation": "none",
        "about": "Understated sentence-case captions low in frame. Corporate, talks, 16:9.",
    },
}

POSITIONS = {"top": 0.22, "middle": 0.50, "waist": 0.62, "lower": 0.72, "bottom": 0.82}


def resolve_style(job, style):
    """Merge: preset <- style's caption settings <- this job's overrides. Returns (enabled, cfg)."""
    cap = dict(style.get("captions", {}))
    mode = (job.get("subs") or "style").lower()        # style | on | off
    enabled = cap.get("enabled", False) if mode == "style" else mode == "on"
    pid = job.get("subs_preset") or cap.get("preset") or "gold-pop"
    cfg = dict(PRESETS.get(pid, PRESETS["gold-pop"]))
    cfg["id"] = pid
    if job.get("subs_position") in POSITIONS:
        cfg["y"] = POSITIONS[job["subs_position"]]
    if job.get("subs_words"):
        cfg["max_words"] = int(job["subs_words"])
    if job.get("subs_size"):
        cfg["size"] = cfg["size"] * float(job["subs_size"])
    if "subs_upper" in job and job["subs_upper"] is not None:
        cfg["upper"] = bool(job["subs_upper"])
    if job.get("subs_accent"):
        cfg["accent"] = job["subs_accent"]
    cfg["burn"] = job.get("subs_burn", True)
    return enabled, cfg


def _c(hex_rgb, alpha=0.0):
    h = hex_rgb.lstrip("#")
    return f"&H{int(alpha * 255):02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _t(t):
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def to_ass(chunks, width, height, cfg, keywords=()):
    size = int(height * cfg["size"]) if height >= width else int(height * cfg["size"] * 1.3)
    outline = max(0, round(size * cfg.get("outline", 0.1)))
    base, acc = _c(cfg["colour"]), _c(cfg["accent"])
    border = 3 if cfg.get("box") else 1
    back = _c(cfg.get("box_colour", "#000000"), cfg.get("box_alpha", 0.3)) if cfg.get("box") else "&H64000000"
    if cfg.get("box"):
        outline = max(6, size // 5)
    margin_v = int(height * (1 - cfg["y"])) - size // 2
    bold = -1 if cfg.get("bold") else 0
    font = cfg["font"] + (" Heavy" if cfg["font"] == "Avenir Next" and cfg.get("bold") else "")
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{base},{acc},{back if cfg.get('box') else '&H00000000'},&H80000000,{bold},0,0,0,100,100,0,0,{border},{outline},{cfg.get('shadow', 2)},2,{int(width*0.07)},{int(width*0.07)},{max(margin_v, 10)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    kws = {k.lower() for k in keywords}
    ev = []
    anim = cfg.get("animation", "pop")
    up = cfg.get("upper", True)
    word = lambda w: w.upper() if up else w
    for c in chunks:
        ws = c["words"]
        if anim == "karaoke":
            parts = []
            for j, w in enumerate(ws):
                end = ws[j + 1]["s"] if j + 1 < len(ws) else c["e"]
                cs = max(1, int(round((end - w["s"]) * 100)))
                parts.append(r"{\kf" + str(cs) + "}" + word(w["w"]))
            ev.append(f"Dialogue: 0,{_t(c['s'])},{_t(c['e'])},Cap,,0,0,0,,{{\\1c{acc}\\2c{base}}}" + " ".join(parts))
            continue
        if anim == "none":
            txt = " ".join(
                (r"{\c" + acc + "}" + word(w["w"]) + r"{\c" + base + "}") if w["w"].lower().strip(".,!?") in kws
                else word(w["w"]) for w in ws)
            ev.append(f"Dialogue: 0,{_t(c['s'])},{_t(c['e'])},Cap,,0,0,0,,{txt}")
            continue
        for j, w in enumerate(ws):           # pop: active word highlighted
            s = w["s"] if j else c["s"]
            e = ws[j + 1]["s"] if j + 1 < len(ws) else c["e"]
            parts = []
            for k, x in enumerate(ws):
                hl = k == j or x["w"].lower().strip(".,!?") in kws
                parts.append((r"{\c" + acc + "}" + word(x["w"]) + r"{\c" + base + "}") if hl else word(x["w"]))
            pop = r"{\fscx112\fscy112\t(0,90,\fscx100\fscy100)}" if j == 0 else ""
            ev.append(f"Dialogue: 0,{_t(s)},{_t(e)},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    return head + "\n".join(ev) + "\n"


def render_layer(ass_path, out_mov, width, height, fps, duration, fontsdir=None):
    """Transparent ProRes 4444 captions layer for V2 in Resolve."""
    vf = f"ass='{ass_path}':alpha=1"
    if fontsdir:
        vf += f":fontsdir='{fontsdir}'"
    src = ["-f", "lavfi", "-i", f"color=c=black@0.0:s={width}x{height}:r={fps:g}:d={duration + 0.2:.3f},format=yuva444p10le"]
    hw = ["-c:v", "prores_videotoolbox", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"]          # Apple silicon
    sw = ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0", "-alpha_bits", "8",
          "-threads", "0"]
    import platform
    r = None
    if platform.system() == "Darwin":
        r = subprocess.run([FFMPEG, "-v", "error", "-y", *src, "-vf", vf, *hw, out_mov], capture_output=True, text=True)
    if r is None or r.returncode != 0:
        r = subprocess.run([FFMPEG, "-v", "error", "-y", *src, "-vf", vf, *sw, out_mov], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("Caption render failed: " + r.stderr[-400:])
    return out_mov


def preview_png(cfg, width=540, height=960, text="THIS IS HOW YOUR CAPTIONS LOOK", out=None, bg=None):
    """Still preview of a preset over a frame (or grey) for the style picker."""
    import tempfile
    words, t = [], 0.0
    for w in text.split():
        words.append({"w": w, "s": t, "e": t + 0.3})
        t += 0.35
    from .captions import chunk
    ch = chunk(words, cfg.get("max_words", 3), cfg.get("max_chars", 18))
    if not ch:
        return None
    first = {"s": 0, "e": 2, "words": ch[0]["words"]}
    td = tempfile.mkdtemp()
    ass = Path(td) / "p.ass"
    ass.write_text(to_ass([first], width, height, cfg))
    src = ["-f", "lavfi", "-i", f"color=c=0x3a3a3a:s={width}x{height}:d=1"] if not bg else \
        ["-i", bg]
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}," if bg else "") + f"ass='{ass}'"
    out = out or str(Path(td) / "p.png")
    subprocess.run([FFMPEG, "-v", "error", "-y", *src, "-vf", vf, "-frames:v", "1", "-ss", "0.05", out],
                   capture_output=True)
    return out if Path(out).exists() else None
