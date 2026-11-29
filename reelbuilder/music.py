"""Music: beat/downbeat detection + preparing the track (trim to length, fades, level).

Beat tracking is local (numpy onset envelope + tempo autocorrelation + DP beat tracker),
so it costs nothing. librosa is used if installed (slightly better), else the built-in tracker.
Fades are baked into a prepared WAV with ffmpeg, then that WAV goes on the music track in Resolve,
because Resolve's scripting API can't set audio fades.
"""
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .config import CACHE_DIR
from .judge import cache_key
from .media import FFMPEG

SR = 22050
HOP = 512


def _load(path, sr=SR):
    cmd = [FFMPEG, "-v", "error", "-i", path, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def _onset_env(y):
    n_fft = 2048
    frames = 1 + (len(y) - n_fft) // HOP
    if frames < 8:
        return np.zeros(8)
    idx = np.arange(n_fft)[None, :] + HOP * np.arange(frames)[:, None]
    win = np.hanning(n_fft).astype(np.float32)
    S = np.abs(np.fft.rfft(y[idx] * win, axis=1))
    # log-mel-ish compression on linear bins (good enough for onsets)
    S = np.log1p(10 * S)
    flux = np.maximum(0, np.diff(S, axis=0)).sum(axis=1)
    flux = np.concatenate([[0], flux])
    flux -= np.convolve(flux, np.ones(16) / 16, mode="same")
    return np.maximum(flux, 0)


def _tempo(env, lo=70, hi=180):
    fps = SR / HOP
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    lags = np.arange(len(ac))
    bpm = 60 * fps / np.maximum(lags, 1)
    mask = (bpm >= lo) & (bpm <= hi)
    # prefer ~120 (log-gaussian weighting, as in common beat trackers)
    w = np.exp(-0.5 * (np.log2(np.maximum(bpm, 1) / 120) / 1.0) ** 2)
    score = ac * w * mask
    lag = int(np.argmax(score))
    return 60 * fps / max(lag, 1), lag


def _track(env, lag, tightness=100):
    n = len(env)
    score = env.copy().astype(np.float64)
    back = np.full(n, -1)
    for i in range(n):
        lo, hi = i - 2 * lag, i - lag // 2
        if hi <= 0:
            continue
        prev = np.arange(max(lo, 0), hi)
        pen = -tightness * (np.log((i - prev) / lag)) ** 2
        cand = score[prev] + pen
        j = int(np.argmax(cand))
        score[i] += cand[j]
        back[i] = prev[j]
    i = int(np.argmax(score[-2 * lag:])) + n - 2 * lag if n > 2 * lag else int(np.argmax(score))
    beats = []
    while i >= 0:
        beats.append(i)
        i = back[i]
    return np.array(beats[::-1])


def analyse(path):
    key = cache_key(path)
    cf = CACHE_DIR / f"beats_{key}.json"
    if cf.exists():
        return json.loads(cf.read_text())
    times = None
    try:  # Beat This! (ISMIR 2024, state-of-the-art beats + downbeats), if installed
        from beat_this.inference import File2Beats
        f2b = File2Beats(checkpoint_path="final0", device="cpu", dbn=False)
        bt, dbt = f2b(path)
        times = [float(t) for t in bt]
        bt_down = [float(t) for t in dbt]
        env = _onset_env(_load(path))
        tempo = 60.0 / float(np.median(np.diff(times))) if len(times) > 4 else 120.0
    except Exception:
        bt_down = None
    if times is None:
      try:
        import librosa
        y, sr = librosa.load(path, sr=SR, mono=True)
        tempo, beats = librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP)
        times = librosa.frames_to_time(beats, sr=sr, hop_length=HOP).tolist()
        env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP)
        tempo = float(np.atleast_1d(tempo)[0])
      except Exception:
        y = _load(path)
        env = _onset_env(y)
        tempo, lag = _tempo(env)
        beats = _track(env, lag)
        times = (beats * HOP / SR).tolist()
    env = np.asarray(env, dtype=np.float64)
    if len(times) > 4:
        tempo = 60.0 / float(np.median(np.diff(times)))
    fps = SR / HOP
    # energy curve per second (drops / builds) for picking where to start the track
    rms_y = _load(path, 8000)
    sec = 8000
    energy = [float(np.sqrt(np.mean(rms_y[i:i + sec] ** 2))) for i in range(0, len(rms_y) - sec + 1, sec)]
    strength = [float(env[min(int(t * fps), len(env) - 1)]) for t in times]
    # downbeats: assume 4/4, choose phase with strongest accents
    if bt_down:
        downbeats = bt_down
    else:
        phase = int(np.argmax([sum(strength[p::4]) for p in range(4)])) if len(strength) >= 8 else 0
        downbeats = times[phase::4]
    out = {"path": path, "tempo": round(float(tempo), 2), "beats": [round(t, 3) for t in times],
           "downbeats": [round(t, 3) for t in downbeats], "strength": [round(s, 3) for s in strength],
           "energy": [round(e, 4) for e in energy], "duration": round(len(rms_y) / 8000, 3)}
    cf.write_text(json.dumps(out))
    return out


def best_start(beats, length):
    """Start on the downbeat that gives the most energetic window of `length` seconds."""
    e = np.array(beats["energy"]) if beats["energy"] else np.ones(1)
    best, best_s = 0.0, -1
    for d in beats["downbeats"]:
        a, b = int(d), int(d + length)
        if b > len(e):
            break
        s = e[a:b].mean()
        if s > best_s:
            best, best_s = d, s
    return best


def prepare(path, out_wav, start, length, fade_in=0.0, fade_out=1.5, gain_db=0.0, lufs=None):
    """Trim + fade + level into a WAV ready for the Resolve music track."""
    af = []
    if fade_in > 0:
        af.append(f"afade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0:
        af.append(f"afade=t=out:st={max(length - fade_out, 0):.3f}:d={fade_out:.3f}")
    if lufs is not None:
        af.append(f"loudnorm=I={lufs}:TP=-1.5:LRA=11")
    if gain_db:
        af.append(f"volume={gain_db}dB")
    cmd = [FFMPEG, "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", path]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", out_wav]
    subprocess.run(cmd, check=True, capture_output=True)
    return out_wav


def beats_in_window(beats, start, length):
    return [round(t - start, 3) for t in beats["beats"] if start <= t < start + length]
