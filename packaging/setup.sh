#!/bin/bash
# Reel Builder setup: private Python environment + local AI models. Safe to re-run ("Repair install").
set -u
APPSUP="$HOME/Library/Application Support/Reel Builder"
VENV="$APPSUP/venv"
RES="${1:-$(cd "$(dirname "$0")" && pwd)}"
mkdir -p "$APPSUP"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.homebrew/bin:$HOME/.local/bin:$PATH"

gold() { printf "\033[38;5;178m%s\033[0m\n" "$*"; }
gold "━━━ Reel Builder setup ━━━"

# ffmpeg
if ! command -v ffmpeg >/dev/null; then
  if command -v brew >/dev/null; then gold "Installing ffmpeg (Homebrew)…"; brew install ffmpeg
  else echo "⚠️  ffmpeg not found and Homebrew isn't installed. Install Homebrew (brew.sh) then re-run."; fi
fi

# Python 3.10+ (prefer Homebrew)
PY=""
for c in /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3 "$HOME/.homebrew/bin/python3" /usr/local/bin/python3 /usr/bin/python3; do
  if [ -x "$c" ] && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  if command -v brew >/dev/null; then gold "Installing Python 3.12…"; brew install python@3.12; PY=/opt/homebrew/bin/python3.12
  else echo "⚠️  Need Python 3.10+. Install Homebrew (brew.sh) then re-run."; exit 1; fi
fi
gold "Python: $PY ($($PY --version))"

[ -d "$VENV" ] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install -q --upgrade pip wheel
gold "Installing core packages…"
"$VENV/bin/pip" install -q -r "$RES/requirements.txt" || { echo "⚠️  Core install failed"; exit 1; }

gold "Installing pro extras (WhisperX-accurate word timings, Beat This! beat tracker)…"
"$VENV/bin/pip" install -q whispermlx || echo "  (whispermlx skipped — mlx-whisper will be used)"
"$VENV/bin/pip" install -q "https://github.com/CPJKU/beat_this/archive/main.zip" || echo "  (Beat This! skipped — built-in beat tracker will be used)"

gold "Downloading the Whisper model (first time only, ~1.6 GB)…"
"$VENV/bin/python" - <<'PYEOF' || echo "  (model will download on first transcription)"
try:
    from huggingface_hub import snapshot_download
    snapshot_download("mlx-community/whisper-large-v3-turbo")
    print("  Whisper large-v3-turbo ready")
except Exception as e:
    print("  skipped:", e)
PYEOF

# Claude Code (Max plan) check
CLAUDE=""
for c in "$HOME/.claude/local/claude" "$HOME/.local/bin/claude" /opt/homebrew/bin/claude /usr/local/bin/claude "$HOME/.npm-global/bin/claude"; do
  [ -x "$c" ] && CLAUDE="$c" && break
done
[ -z "$CLAUDE" ] && command -v claude >/dev/null && CLAUDE="$(command -v claude)"
if [ -z "$CLAUDE" ]; then
  echo ""
  echo "⚠️  Claude Code isn't installed. Install it with:"
  echo "      curl -fsSL https://claude.ai/install.sh | bash"
  echo "   then run  claude  once and sign in with your Max account."
else
  gold "Claude Code: $CLAUDE ($("$CLAUDE" --version 2>/dev/null))"
  echo "   Reel Builder uses it with your Max plan login only (no API key, no extra billing)."
fi

echo "$(date)" > "$APPSUP/.installed"
gold "━━━ Setup complete ━━━"
echo "In Resolve: Preferences › System › General › External scripting using: Local"
