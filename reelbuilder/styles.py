"""Edit style library. Styles are JSON files in Application Support/Reel Builder/styles.

Built-in styles come from how Adam already edits (Inked PR talk reels, party highlights, etc).
Learned styles come from reference edits dropped into the Learn tab (see learn.py).
"""
import json
import re
import time

from .config import STYLES_DIR

BASE = {
    "kind": "talk",                       # talk | highlight | ad
    "description": "",
    "rules": [],
    "pacing": {"avg_shot_s": 3.0, "min_shot_s": 0.6, "max_shot_s": 6.0, "cut_on": "pause"},
    "framing": {"punch_in": 1.2, "alternate_punch": True, "eye_line": 0.36, "headroom": 0.08},
    "captions": {"enabled": True, "max_words": 3, "max_chars": 18, "caption_upper": True,
                 "caption_colour": "#FFFFFF", "accent_colour": "#D4AF37", "caption_y": 0.62,
                 "caption_font": "Montserrat ExtraBold", "caption_size": 0.045, "burn_in": False,
                 "keywords": []},
    "hook": {"enabled": True, "seconds": 2.5},
    "audio": {"music": False, "music_level_db": -18.0, "duck_under_speech": True},
    "slowmo": {"enabled": False, "factor": 0.5, "min_source_fps": 48},
    "grade": {"look": "clean709"},
    "learned_from": [],
}

BUILTIN = [
    {
        "id": "talk-reel", "name": "Talk reel (Inked PR style)", "kind": "talk",
        "description": "Value-only reels cut from a talk or talking head in open gate. Hook card first, "
                       "speaker reframed with ~120% punch-ins to hide jump cuts, captions at waist height.",
        "rules": [
            "Value only, no fluff. Every reel answers one clear question.",
            "Give a clear setup so viewers know what is being answered (e.g. the founder's problem before the advice).",
            "Cutting inside a clip to remove filler is fine, but never chop a sentence so it starts or ends mid-thought.",
            "Cut points sit in pauses in the audio.",
            "If a sentence is repeated across takes, always use the last take.",
            "Hook/title card at the start; no captions while the hook is on screen.",
            "Show the projector slide (split-screen, slide on top) when it shows what the speaker is saying.",
        ],
        "pacing": {"avg_shot_s": 4.0, "min_shot_s": 1.2, "max_shot_s": 8.0, "cut_on": "pause"},
        "audio": {"music": False, "music_level_db": -22.0, "duck_under_speech": True},
    },
    {
        "id": "party-highlight", "name": "Party / event highlight", "kind": "highlight",
        "description": "Busy cutting on the beat to show more of the night. 50p slowed to 50% on a 25fps timeline.",
        "rules": [
            "Busy cutting on the beat; no long shots.",
            "Show as much of the night as possible: people, reactions, dancing, details.",
            "Party edits end on dancing, not the cake.",
            "Reject boring shots, shots with nobody in them and shots of the floor.",
            "Use high-energy 50p clips slowed to 50% for moments that deserve it.",
            "Vlog-type edits run in shooting (time) order.",
        ],
        "pacing": {"avg_shot_s": 1.1, "min_shot_s": 0.4, "max_shot_s": 2.5, "cut_on": "beat"},
        "framing": {"punch_in": 1.0, "alternate_punch": False, "eye_line": 0.38, "headroom": 0.08},
        "captions": {"enabled": False},
        "hook": {"enabled": False, "seconds": 0},
        "audio": {"music": True, "music_level_db": 0.0, "duck_under_speech": False},
        "slowmo": {"enabled": True, "factor": 0.5, "min_source_fps": 48},
    },
    {
        "id": "fitness-promo", "name": "Fitness / brand promo", "kind": "highlight",
        "description": "Punchy promo for gyms, athletes and brands. Downbeat cuts, slow-mo hero moments, hook text.",
        "rules": [
            "Open on the strongest action shot within the first second.",
            "Cut on downbeats; speed ramps / 50% slow-mo on hero reps.",
            "Mix wides for context with tight detail shots (chalk, grip, faces).",
            "End on a strong hero frame that can hold a logo.",
        ],
        "pacing": {"avg_shot_s": 1.4, "min_shot_s": 0.5, "max_shot_s": 3.0, "cut_on": "downbeat"},
        "captions": {"enabled": False},
        "hook": {"enabled": True, "seconds": 1.5},
        "audio": {"music": True, "music_level_db": 0.0, "duck_under_speech": True},
        "slowmo": {"enabled": True, "factor": 0.5, "min_source_fps": 48},
    },
    {
        "id": "day-in-the-life", "name": "Day in the life", "kind": "highlight",
        "description": "A real day compressed into a short: flash-forward hook, then morning to night in shooting order, "
                       "time-of-day labels, natural sound moments, beat cuts that breathe, ending on a payoff.",
        "rules": [
            "Open on the most interesting moment of the day as a 1-2s flash-forward hook (the part of the day viewers never get to see), then go back to the start.",
            "After the hook, run strictly in shooting order, morning to night, so the day reads as one clear story.",
            "Break the day into chapters (morning / work / break / the big moment / evening) with short time-of-day labels like '6:12am'.",
            "Show the parts of the job or life people never see: process, behind the scenes, prep, details, hands at work.",
            "Mix wides for context, mediums for action and close-ups for detail inside every chapter; never three similar shots in a row.",
            "Let natural sound breathe: keep short moments of real audio (kettle click, door, laugh, a line to camera) and cut on those sounds as well as the beat.",
            "Pace: snappy through routine bits, slow down for the key moment of the day, then lift again.",
            "If someone talks to camera, use it as the narration spine and lay B-roll over it.",
            "End on a payoff or reflection (the finished result, the last light, a closing line), not a random clip.",
            "Reject boring shots, empty frames and floor shots; check about 10 frames per clip.",
        ],
        "pacing": {"avg_shot_s": 1.6, "min_shot_s": 0.6, "max_shot_s": 3.5, "cut_on": "beat"},
        "framing": {"punch_in": 1.0, "alternate_punch": False, "eye_line": 0.38, "headroom": 0.08},
        "captions": {"enabled": False},
        "hook": {"enabled": True, "seconds": 1.5},
        "audio": {"music": True, "music_level_db": -2.0, "duck_under_speech": True, "nat_sound": True, "nat_sound_db": -10.0},
        "slowmo": {"enabled": True, "factor": 0.5, "min_source_fps": 48},
        "day_in_life": {"flash_forward": True, "chronological": True, "time_labels": True, "label_format": "%-I:%M%p"},
    },
    {
        "id": "talking-head-ad", "name": "Talking-head ad", "kind": "ad",
        "description": "Direct-response ad from a talking head: hook in 2s, tight cuts, punch-ins every sentence.",
        "rules": [
            "Hook in the first 2 seconds.",
            "Remove every pause and filler; tight but natural.",
            "Punch in/out on alternate sentences.",
            "If a sentence is repeated across takes, always use the last take.",
            "End with a clear call to action.",
        ],
        "pacing": {"avg_shot_s": 2.5, "min_shot_s": 0.8, "max_shot_s": 5.0, "cut_on": "pause"},
    },
]


def _merge(base, over):
    out = json.loads(json.dumps(base))
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or f"style-{int(time.time())}"


def ensure_builtins():
    for b in BUILTIN:
        f = STYLES_DIR / f"{b['id']}.json"
        if not f.exists() or (json.loads(f.read_text()).get("builtin") and json.loads(f.read_text()).get("rules") != b["rules"]
                              and not json.loads(f.read_text()).get("edited")):
            st = _merge(BASE, b)
            st["builtin"] = True
            f.write_text(json.dumps(st, indent=2))


def list_styles():
    ensure_builtins()
    out = []
    for f in sorted(STYLES_DIR.glob("*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except Exception:
            continue
    return out


def get(style_id):
    ensure_builtins()
    f = STYLES_DIR / f"{style_id}.json"
    if not f.exists():
        raise KeyError(style_id)
    return _merge(BASE, json.loads(f.read_text()))


def save(style):
    style = _merge(BASE, style)
    style["id"] = style.get("id") or slug(style.get("name", "style"))
    if style.get("builtin"):
        style["edited"] = True   # your edits to a built-in style are never overwritten by app updates
    style["updated"] = time.strftime("%Y-%m-%d %H:%M")
    (STYLES_DIR / f"{style['id']}.json").write_text(json.dumps(style, indent=2))
    return style


def delete(style_id):
    f = STYLES_DIR / f"{style_id}.json"
    if f.exists():
        f.unlink()
