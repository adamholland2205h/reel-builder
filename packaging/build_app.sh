#!/bin/bash
# Builds "Reel Builder.app" + Install.command into dist/
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="$ROOT/dist/Reel Builder"
APP="$DIST/Reel Builder.app"
rm -rf "$DIST"; mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp -R "$ROOT/reelbuilder" "$ROOT/ui" "$APP/Contents/Resources/"
cp "$ROOT/packaging/requirements.txt" "$ROOT/packaging/setup.sh" "$APP/Contents/Resources/"
find "$APP" -name "__pycache__" -prune -exec rm -rf {} +
cp "$ROOT/packaging/icon.icns" "$APP/Contents/Resources/AppIcon.icns"
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Reel Builder</string>
<key>CFBundleDisplayName</key><string>Reel Builder</string>
<key>CFBundleIdentifier</key><string>com.adamtemedia.reelbuilder</string>
<key>CFBundleVersion</key><string>1.0.0</string>
<key>CFBundleShortVersionString</key><string>1.0.0</string>
<key>CFBundleExecutable</key><string>Reel Builder</string>
<key>CFBundleIconFile</key><string>AppIcon</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSMinimumSystemVersion</key><string>13.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSAppleEventsUsageDescription</key><string>Reel Builder uses file pickers.</string>
</dict></plist>
PL
cat > "$APP/Contents/MacOS/Reel Builder" <<'SH'
#!/bin/bash
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
APPDIR="$(cd "$(dirname "$0")/../.." && pwd)"
APPSUP="$HOME/Library/Application Support/Reel Builder"
CODE="$APPSUP/app"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.homebrew/bin:$HOME/.local/bin:$PATH"
export REELBUILDER_APP="$APPDIR"
if [ ! -x "$APPSUP/venv/bin/python" ] || [ ! -f "$APPSUP/.installed" ]; then
  osascript -e "tell application \"Terminal\" to do script \"bash '$RES/setup.sh' '$RES' && open -a 'Reel Builder'\"" -e 'tell application "Terminal" to activate'
  exit 0
fi
# Seed/refresh the updatable code copy when the bundle is newer than what's in Application Support
"$APPSUP/venv/bin/python" - "$RES" "$CODE" <<'PY'
import json, shutil, sys
from pathlib import Path
res, code = Path(sys.argv[1]), Path(sys.argv[2])
def ver(d):
    try: return tuple(int(x) for x in json.loads((d / "reelbuilder" / "version.json").read_text())["version"].split("."))
    except Exception: return (0,)
if ver(res) > ver(code) or not (code / "reelbuilder" / "__init__.py").exists():
    code.mkdir(parents=True, exist_ok=True)
    for p in ("reelbuilder", "ui"):
        if (code / p).exists(): shutil.rmtree(code / p)
        shutil.copytree(res / p, code / p)
    for f in ("requirements.txt", "setup.sh"):
        if (res / f).exists(): shutil.copy2(res / f, code / f)
PY
cd "$CODE"
exec "$APPSUP/venv/bin/python" -m reelbuilder >> "$APPSUP/app.log" 2>&1
SH
chmod +x "$APP/Contents/MacOS/Reel Builder" "$APP/Contents/Resources/setup.sh"
cat > "$DIST/Install Reel Builder.command" <<'SH'
#!/bin/bash
# Double-click to install Reel Builder into ~/Applications and set it up.
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/Applications"
rm -rf "$HOME/Applications/Reel Builder.app"
cp -R "$HERE/Reel Builder.app" "$HOME/Applications/"
xattr -dr com.apple.quarantine "$HOME/Applications/Reel Builder.app" 2>/dev/null
bash "$HOME/Applications/Reel Builder.app/Contents/Resources/setup.sh" "$HOME/Applications/Reel Builder.app/Contents/Resources"
echo ""; echo "Opening Reel Builder…"; open "$HOME/Applications/Reel Builder.app"
SH
chmod +x "$DIST/Install Reel Builder.command"
cp "$ROOT/README.md" "$DIST/READ ME FIRST.md"
echo "Built: $DIST"
