"""Local Whisper transcription with word timestamps (free, runs on the Mac).

Engine order: mlx-whisper (Apple Silicon GPU, fastest on the M1 Max) -> faster-whisper (CPU).
Audio: embedded channel 1, mono, 16 kHz (matches Adam's ch1 mono dialogue setup).
"""
import json
import platform
import subprocess
import tempfile
from pathlib import Path

from .config import CACHE_DIR, load_settings
from .judge import cache_key
from .media import FFMPEG

MLX_MODELS = {
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "tiny": "mlx-community/whisper-tiny",
}


def extract_audio(src, out, channel=0, start=None, dur=None):
    cmd = [FFMPEG, "-v", "error", "-y"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", src]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-vn", "-af", f"pan=mono|c0=c{channel}", "-ar", "16000", "-c:a", "pcm_s16le", out]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:  # fall back to a plain downmix
        cmd = [FFMPEG, "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000", out]
        subprocess.run(cmd, check=True, capture_output=True)
    return out


def _engine():
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        try:
            import whispermlx  # noqa: F401  (WhisperX alignment on MLX: most accurate word timings)
            return "whispermlx"
        except ImportError:
            pass
        try:
            import mlx_whisper  # noqa: F401
            return "mlx"
        except ImportError:
            pass
    try:
        import faster_whisper  # noqa: F401
        return "faster"
    except ImportError:
        return None


def transcribe(src, progress=None, model=None, language=None):
    s = load_settings()
    model = model or s["whisper_model"]
    language = language or s.get("language") or None
    if language == "auto":
        language = None
    key = cache_key(src)
    cf = CACHE_DIR / f"words_{key}_{model}.json"
    if cf.exists():
        return json.loads(cf.read_text())
    eng = _engine()
    if eng is None:
        raise RuntimeError("No Whisper engine installed. Run Settings > Repair install.")
    with tempfile.TemporaryDirectory() as td:
        wav = extract_audio(src, str(Path(td) / "a.wav"))
        if progress:
            progress(f"Transcribing with Whisper ({eng}, {model})…")
        words, segs = [], []
        if eng == "whispermlx":
            import whispermlx
            m = whispermlx.load_model(MLX_MODELS.get(model, model), device="cpu")
            r = m.transcribe(wav, language=language)
            lang = r.get("language") or language or "en"
            ma, meta = whispermlx.load_align_model(language_code=lang, device="cpu")
            r = whispermlx.align(r["segments"], ma, meta, wav, device="cpu")
            for sg in r.get("segments", []):
                segs.append({"start": sg.get("start", 0), "end": sg.get("end", 0), "text": sg.get("text", "").strip()})
                for w in sg.get("words", []):
                    if "start" in w and "end" in w:
                        words.append({"w": w["word"].strip(), "s": round(w["start"], 3), "e": round(w["end"], 3),
                                      "p": round(float(w.get("score", 1)), 3)})
        elif eng == "mlx":
            import mlx_whisper
            r = mlx_whisper.transcribe(wav, path_or_hf_repo=MLX_MODELS.get(model, model),
                                       word_timestamps=True, language=language,
                                       condition_on_previous_text=False)
            for sg in r.get("segments", []):
                segs.append({"start": sg["start"], "end": sg["end"], "text": sg["text"].strip()})
                for w in sg.get("words", []):
                    words.append({"w": w["word"].strip(), "s": round(w["start"], 3), "e": round(w["end"], 3),
                                  "p": round(float(w.get("probability", 1)), 3)})
        else:
            from faster_whisper import WhisperModel
            fw_name = {"large-v3-turbo": "large-v3-turbo"}.get(model, model)
            m = WhisperModel(fw_name, device="cpu", compute_type="int8")
            it, _ = m.transcribe(wav, word_timestamps=True, language=language, vad_filter=True,
                                 condition_on_previous_text=False)
            for sg in it:
                segs.append({"start": sg.start, "end": sg.end, "text": sg.text.strip()})
                for w in sg.words or []:
                    words.append({"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3),
                                  "p": round(float(w.probability), 3)})
    out = {"src": src, "model": model, "engine": eng, "words": [w for w in words if w["w"]], "segments": segs}
    out["sentences"] = sentences(out["words"])
    cf.write_text(json.dumps(out))
    return out


def transcribe_range(src, start, end, model=None, language=None, pad=0.4):
    """Whisper only the used part of a file (fast for long recordings). Word times are absolute in the source."""
    s = load_settings()
    model = model or s["whisper_model"]
    language = language or s.get("language") or None
    if language == "auto":
        language = None
    a, b = max(0.0, start - pad), end + pad
    key = cache_key(src)
    cf = CACHE_DIR / f"wordsr_{key}_{a:.2f}_{b:.2f}_{model}_{language}.json"
    if cf.exists():
        return json.loads(cf.read_text())
    eng = _engine()
    if eng is None:
        raise RuntimeError("No Whisper engine installed. Run Settings > Repair install.")
    words = []
    with tempfile.TemporaryDirectory() as td:
        wav = extract_audio(src, str(Path(td) / "a.wav"), start=a, dur=b - a)
        if eng == "whispermlx":
            import whispermlx
            m = whispermlx.load_model(MLX_MODELS.get(model, model), device="cpu")
            r = m.transcribe(wav, language=language)
            lang = r.get("language") or language or "en"
            ma, meta = whispermlx.load_align_model(language_code=lang, device="cpu")
            r = whispermlx.align(r["segments"], ma, meta, wav, device="cpu")
            for sg in r.get("segments", []):
                for w in sg.get("words", []):
                    if "start" in w and "end" in w:
                        words.append({"w": w["word"].strip(), "s": round(a + w["start"], 3), "e": round(a + w["end"], 3)})
        elif eng == "mlx":
            import mlx_whisper
            r = mlx_whisper.transcribe(wav, path_or_hf_repo=MLX_MODELS.get(model, model), word_timestamps=True,
                                       language=language, condition_on_previous_text=False)
            for sg in r.get("segments", []):
                for w in sg.get("words", []):
                    words.append({"w": w["word"].strip(), "s": round(a + w["start"], 3), "e": round(a + w["end"], 3)})
        else:
            from faster_whisper import WhisperModel
            m = WhisperModel(model, device="cpu", compute_type="int8")
            it, _ = m.transcribe(wav, word_timestamps=True, language=language, vad_filter=True,
                                 condition_on_previous_text=False)
            for sg in it:
                for w in sg.words or []:
                    words.append({"w": w.word.strip(), "s": round(a + w.start, 3), "e": round(a + w.end, 3)})
    words = [w for w in words if w["w"]]
    cf.write_text(json.dumps(words))
    return words


def sentences(words, gap=0.7):
    """Group words into sentences; each gets an id used by Claude (keeps prompts tiny)."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = w["w"].endswith((".", "?", "!"))
        long_gap = nxt is not None and nxt["s"] - w["e"] > gap
        if nxt is None or end_punct or long_gap:
            out.append({"id": len(out), "w0": cur[0], "w1": cur[-1], "s": words[cur[0]]["s"],
                        "e": words[cur[-1]]["e"], "text": " ".join(words[j]["w"] for j in cur)})
            cur = []
    return out


def pause_after(words, i):
    if i + 1 >= len(words):
        return 1.0
    return words[i + 1]["s"] - words[i]["e"]


def compact_transcript(tr, max_chars=60000):
    """Sentence-id transcript: '[12 03:41.2] text'. Minimal tokens for Claude."""
    lines = []
    for s in tr["sentences"]:
        m, sec = divmod(s["s"], 60)
        lines.append(f"[{s['id']} {int(m):02d}:{sec:04.1f}] {s['text']}")
    txt = "\n".join(lines)
    return txt[:max_chars]
