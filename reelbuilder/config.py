"""Paths and settings for Reel Builder."""
import json
import os
import platform
from pathlib import Path

APP_NAME = "Reel Builder"
try:
    VERSION = json.loads((Path(__file__).resolve().parent / "version.json").read_text())["version"]
except Exception:
    VERSION = "0.0.0"

if platform.system() == "Darwin":
    SUPPORT = Path.home() / "Library" / "Application Support" / APP_NAME
else:  # dev / test on Linux
    SUPPORT = Path(os.environ.get("REELBUILDER_HOME", Path.home() / ".reelbuilder"))

STYLES_DIR = SUPPORT / "styles"
REFS_DIR = SUPPORT / "reference-edits"
JOBS_DIR = SUPPORT / "jobs"
CACHE_DIR = SUPPORT / "cache"
SETTINGS_FILE = SUPPORT / "settings.json"

for d in (SUPPORT, STYLES_DIR, REFS_DIR, JOBS_DIR, CACHE_DIR):
    d.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    # AI brain: Claude Code CLI signed in with Adam's Max plan only.
    # No Anthropic API key is ever used (no extra billing).
    "claude_cli": "",            # auto-detected if blank
    "claude_model": "",          # blank = Claude Code's default model
    "whisper_model": "large-v3-turbo",
    "language": "en",
    "timeline_fps": 25,          # Adam: 25fps timeline so 50p can be slowed to 50%
    "voice_isolation": 20,       # never above 28 (Adam's rule) - enforced in code
    "dialogue_gain_db": 3.0,
    "music_lufs": -14.0,
    "output_folder": "",         # blank = <drive>/Reel Builder exports
    "clip_open": "quicktime",    # clicking a clip: quicktime | quicklook | player (in-app)
    "auto_render": False,        # start the H.265 render straight after building (it's always queued)
    "grade_mode": "copy-hero",   # copy-hero | drx | none
    "grade_drx": "",
}

VOICE_ISOLATION_MAX = 28


def load_settings():
    s = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text()))
        except Exception:
            pass
    s["voice_isolation"] = min(int(s.get("voice_isolation", 20)), VOICE_ISOLATION_MAX)
    return s


def save_settings(new):
    s = load_settings()
    s.update({k: v for k, v in new.items() if k in DEFAULTS})
    s["voice_isolation"] = min(int(s.get("voice_isolation", 20)), VOICE_ISOLATION_MAX)
    SETTINGS_FILE.write_text(json.dumps(s, indent=2))
    return s
