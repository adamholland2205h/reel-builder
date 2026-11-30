"""Claude, via the Claude Code CLI signed in with Adam's Max plan.

No Anthropic API key is ever used: ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN are stripped from the
environment so Claude Code always bills to the subscription login, never pay-as-you-go.

Usage is kept tiny: prompts are compact (sentence ids, scores), images are contact sheets
(10 frames in one small JPEG per clip), several clips per call, and every answer is cached.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .config import CACHE_DIR, load_settings
from . import control

CANDIDATES = [
    "~/.claude/local/claude", "~/.local/bin/claude", "/opt/homebrew/bin/claude",
    "/usr/local/bin/claude", "~/.npm-global/bin/claude", "~/.homebrew/bin/claude",
]
EXTRA_PATH = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".homebrew" / "bin"),
              str(Path.home() / ".local" / "bin"), str(Path.home() / ".npm-global" / "bin")]


class BrainError(RuntimeError):
    pass


STRIP = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
         "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
_MODE = {"login_shell": False}   # True once we learn Claude Code only works with the user's shell setup


def _login_shell_cmd(cmd):
    """Run through the user's own zsh login + profile (like Terminal does), but with API-key vars removed
    so Claude Code still bills the Max plan only."""
    shell = os.environ.get("SHELL", "/bin/zsh")
    if not os.path.exists(shell):
        shell = "/bin/zsh"
    script = "unset " + " ".join(STRIP) + '; exec "$@"'
    return [shell, "-lic", script, "reelbuilder", *cmd]


def _parse_envelope(stdout):
    """Claude Code's JSON is one line; shell profiles may print other lines, so take the last JSON line."""
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    try:
        return json.loads(stdout)
    except Exception:
        return None


def _not_logged_in(env, text):
    t = (text or "").lower()
    return "not logged in" in t or "/login" in t or "invalid api key" in t or "authentication" in t


def find_cli():
    s = load_settings()
    if s.get("claude_cli") and Path(os.path.expanduser(s["claude_cli"])).exists():
        return os.path.expanduser(s["claude_cli"])
    w = shutil.which("claude", path=os.pathsep.join(EXTRA_PATH + [os.environ.get("PATH", "")]))
    if w:
        return w
    for c in CANDIDATES:
        p = os.path.expanduser(c)
        if os.path.exists(p):
            return p
    return None


def _env():
    env = dict(os.environ)
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
              "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        env.pop(k, None)
    env["PATH"] = os.pathsep.join(EXTRA_PATH + [env.get("PATH", "/usr/bin:/bin")])
    return env


_VERIFIED = {"ok": None, "checking": False}


def background_check():
    """Prove the sign-in once at startup (tiny call), so the status light is real, not a guess."""
    import threading

    def run():
        _VERIFIED["checking"] = True
        try:
            if find_cli():
                test_login()
        finally:
            _VERIFIED["checking"] = False
    threading.Thread(target=run, daemon=True).start()


def test_login():
    """Tiny real call to prove Claude Code works from the app (uses a few tokens of the Max plan)."""
    _VERIFIED["ok"] = None
    try:
        ans = ask('Reply with exactly {"ok": true}', cache=False, timeout=120)
        return {"ok": True, "mode": "shell profile" if _MODE["login_shell"] else "direct", "answer": ans}
    except BrainError as e:
        return {"ok": False, "message": str(e)}


def open_login():
    """Open Terminal running `claude` so Adam can sign in (/login) with his Max account."""
    import platform
    cli = find_cli() or "claude"
    if platform.system() == "Darwin":
        subprocess.Popen(["osascript", "-e", f'tell application "Terminal" to do script "\'{cli}\'"',
                          "-e", 'tell application "Terminal" to activate'])
    return {"ok": True}


def status():
    """CLI found + (once a call has worked) verified signed in."""
    cli = find_cli()
    if not cli:
        return {"ok": False, "message": "Claude Code not found. Install it, then run `claude` once in Terminal and sign in with your Max account."}
    try:
        r = subprocess.run([cli, "--version"], capture_output=True, text=True, timeout=20, env=_env())
        ok = r.returncode == 0
        return {"ok": ok, "cli": cli, "version": r.stdout.strip() or r.stderr.strip(),
                "verified": _VERIFIED["ok"], "checking": _VERIFIED["checking"]}
    except Exception as e:
        return {"ok": False, "cli": cli, "message": str(e)}


def _extract_json(text):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        i = text.find(opener)
        j = text.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise BrainError("Claude didn't return valid JSON:\n" + text[:800])


def ask(prompt, images=(), model=None, timeout=900, cache=True, want_json=True):
    """Run one Claude Code turn. images = file paths Claude may Read (contact sheets)."""
    cli = find_cli()
    if not cli:
        raise BrainError(status()["message"])
    model = model or load_settings().get("claude_model") or None
    h = hashlib.sha1((prompt + "|".join(images) + str(model)).encode()).hexdigest()[:20]
    cf = CACHE_DIR / f"brain_{h}.json"
    if cache and cf.exists():
        return json.loads(cf.read_text())["answer"]
    full = prompt
    if images:
        full += "\n\nImages (open each with the Read tool):\n" + "\n".join(images)
    if want_json:
        full += "\n\nReply with ONLY the JSON, no other text."
    cmd = [cli, "-p", full, "--output-format", "json", "--max-turns", str(4 + len(images)),
           "--disallowedTools", "Bash,Edit,Write,WebFetch,WebSearch,NotebookEdit,Task"]
    if images:
        cmd += ["--allowedTools", "Read"]
        dirs = sorted({str(Path(i).parent) for i in images})
        for d in dirs:
            cmd += ["--add-dir", d]
    if model:
        cmd += ["--model", model]
    run_cmd = _login_shell_cmd(cmd) if _MODE["login_shell"] else cmd
    r = control.run(run_cmd, text=True, timeout=timeout, env=_env(), cwd=str(CACHE_DIR))
    env = _parse_envelope(r.stdout)
    if not _MODE["login_shell"] and _not_logged_in(env, (env or {}).get("result") or r.stdout + r.stderr):
        # Signed in for Terminal but not for apps: retry with the user's shell profile loaded.
        r2 = control.run(_login_shell_cmd(cmd), text=True, timeout=timeout, env=_env(), cwd=str(CACHE_DIR))
        env2 = _parse_envelope(r2.stdout)
        if env2 is not None and not env2.get("is_error"):
            _MODE["login_shell"] = True
            r, env = r2, env2
    if env is None:
        if r.returncode != 0:
            raise BrainError((r.stderr or r.stdout)[-800:])
        text = r.stdout
    else:
        text = env.get("result", "")
        if env.get("is_error") or r.returncode != 0:
            msg = text or "Claude Code returned an error"
            _VERIFIED["ok"] = False
            if "auth" in msg.lower() or "log in" in msg.lower() or "login" in msg.lower():
                msg += " — open Terminal, run `claude`, and sign in with your Max account (/login)."
            elif "limit" in msg.lower():
                msg += " — you've hit your Max plan usage limit; try again when it resets."
            raise BrainError(msg)
    _VERIFIED["ok"] = True
    answer = _extract_json(text) if want_json else text
    if cache:
        cf.write_text(json.dumps({"answer": answer}))
    return answer
