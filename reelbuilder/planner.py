"""Turns footage + notes + style into an edit plan (an EDL-like JSON the Resolve bridge builds).

TALK / AD mode: Whisper transcript -> Claude picks reel moments by sentence id (tiny prompt)
                -> local code snaps cuts to pauses, removes fillers, keeps last takes, reframes on faces.
HIGHLIGHT mode: local clip judge on every clip -> Claude reviews only the shortlisted contact sheets
                (batched) -> local beat-grid assembly to the music, slow-mo for 50p hero clips.
"""
import json
import math
import os
import tempfile
from pathlib import Path

import numpy as np

from . import brain, caption_styles, captions, control, judge, music, transcribe, vision_mac
from .config import CACHE_DIR, load_settings
from .media import probe

FORMATS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080), "4:5": (1080, 1350)}
FPS_CHOICES = [23.976, 24, 25, 29.97, 30, 50, 59.94, 60]


def job_fps(job):
    return float(job.get("fps") or load_settings()["timeline_fps"])


def _clock(info):
    """Camera clock time of a clip (naive local time as written by the camera)."""
    import datetime
    c = (info or {}).get("created")
    if not c:
        return None
    try:
        return datetime.datetime.fromisoformat(str(c).replace("Z", "").split("+")[0].split(".")[0])
    except Exception:
        return None


def _label(dt, fmt="%-I:%M%p"):
    try:
        return dt.strftime(fmt).lower()
    except ValueError:  # platforms without %-I
        return dt.strftime("%I:%M%p").lstrip("0").lower()


def job_res(job, fmt):
    """Per-job resolution, e.g. job["resolutions"] = {"9:16": [2160, 3840]}; falls back to 1080 base."""
    r = (job.get("resolutions") or {}).get(fmt)
    if r:
        return int(r[0]), int(r[1])
    return FORMATS[fmt]
FILLER = {"um", "uh", "erm", "er", "ah", "hmm", "mm"}


# ---------------------------------------------------------------- reframing
def face_at(path, t, info):
    """Normalised (x, y, size) of the main face at time t, or None."""
    fr = judge.grab(path, t, width=720)
    if not fr:
        return None
    img = fr[0]
    if vision_mac.AVAILABLE and judge.cv2 is not None:
        jp = CACHE_DIR / f"_face_{abs(hash((path, round(t, 2))))}.jpg"
        judge.cv2.imwrite(str(jp), img)
        a = vision_mac.analyse_image(str(jp)) or {}
        jp.unlink(missing_ok=True)
        if a.get("faces"):
            return max(a["faces"], key=lambda f: f[2])
        if a.get("salient"):
            return [a["salient"][0], a["salient"][1], 0.0]
        return None
    c = judge._face_centre(img)
    return c


def reframe(face, src_w, src_h, tl_w, tl_h, zoom, eye_line=0.36):
    """Resolve Zoom/Pan/Tilt (timeline set to Scale to Fill / crop) to put the face on the eye line."""
    fill = max(tl_w / src_w, tl_h / src_h)
    wd, hd = src_w * fill * zoom, src_h * fill * zoom
    if not face:
        return {"zoom": zoom, "pan": 0.0, "tilt": 0.0}
    fx, fy = face[0], face[1]
    pan = -(fx - 0.5) * wd
    lim_x = max(0.0, (wd - tl_w) / 2)
    pan = float(np.clip(pan, -lim_x, lim_x))
    target = (eye_line - 0.5) * tl_h
    shift = target - (fy - 0.5) * hd
    lim_y = max(0.0, (hd - tl_h) / 2)
    tilt = float(np.clip(-shift, -lim_y, lim_y))
    return {"zoom": round(zoom, 3), "pan": round(pan, 1), "tilt": round(tilt, 1)}


# ---------------------------------------------------------------- talk mode
TALK_PROMPT = """You are an elite short-form editor cutting {count} reel(s) from a talk/talking-head transcript.
Each line is [sentence_id mm:ss.s] text.

EDIT STYLE: {style_name}
{rules}

ADAM'S NOTES FOR THIS JOB: {notes}

TARGET LENGTH: about {length}s per reel (spoken words run ~2.6 words/sec). Never exceed {max_len}s.
Pick the strongest, self-contained moments. Each reel = ordered list of sentence-id ranges (inclusive),
which may come from different parts of the talk if it improves the story. Start with a setup so viewers know
what question is being answered. Never end or start mid-thought. If a line is repeated across takes, use the LAST take.
Also write a punchy hook card (max 7 words) and 3-6 caption keywords to highlight.

TRANSCRIPT:
{transcript}

Return JSON: {{"reels": [{{"title": "R01_Short_Name", "hook": "hook text", "ranges": [[a, b], [c, d]],
"keywords": ["word"], "why": "one line"}}]}}"""


def _segments_from_ranges(tr, ranges, lead=0.10, tail=0.18):
    """Sentence ranges -> word-accurate source segments, cut in pauses, fillers removed."""
    words = tr["words"]
    sents = tr["sentences"]
    segs = []
    for a, b in ranges:
        a, b = max(0, int(a)), min(len(sents) - 1, int(b))
        if a > b:
            continue
        w0, w1 = sents[a]["w0"], sents[b]["w1"]
        run = []
        for i in range(w0, w1 + 1):
            tok = words[i]["w"].lower().strip(".,!?")
            if tok in FILLER:
                if run:
                    segs.append(run)
                run = []
                continue
            run.append(i)
        if run:
            segs.append(run)
    out = []
    for run in segs:
        i0, i1 = run[0], run[-1]
        gap_before = words[i0]["s"] - (words[i0 - 1]["e"] if i0 > 0 else 0)
        gap_after = transcribe.pause_after(words, i1)
        s = words[i0]["s"] - min(lead, max(gap_before / 2, 0.02))
        e = words[i1]["e"] + min(tail, max(gap_after / 2, 0.04))
        if out and s - out[-1]["src_out"] < 0.05:      # contiguous: merge
            out[-1]["src_out"] = e
        else:
            out.append({"src_in": round(max(s, 0), 3), "src_out": round(e, 3)})
    return out


def plan_talk(job, style, log):
    src = job["sources"][0]
    info = probe(src)
    log(f"Source: {info['name']} {info.get('width')}x{info.get('height')} {info.get('fps')}fps {info['duration']:.0f}s")
    control.progress(10, "Transcribing (Whisper)")
    tr = transcribe.transcribe(src, progress=log)
    control.progress(40, "Picking moments (Claude)")
    log(f"Transcript: {len(tr['words'])} words, {len(tr['sentences'])} sentences")
    length = float(job.get("length", 45))
    prompt = TALK_PROMPT.format(
        count=job.get("count", 1), style_name=style["name"],
        rules="\n".join(f"- {r}" for r in style.get("rules", [])),
        notes=job.get("notes") or "none", length=int(length), max_len=int(length * 1.2),
        transcript=transcribe.compact_transcript(tr))
    log("Asking Claude to pick the moments (one call)…")
    ans = brain.ask(prompt)
    reels = []
    for k, r in enumerate(ans.get("reels", [])[: int(job.get("count", 1))]):
        segs = _segments_from_ranges(tr, r.get("ranges", []))
        if not segs:
            continue
        reels.append({"name": r.get("title") or f"R{k + 1:02d}", "hook": r.get("hook", ""),
                      "keywords": r.get("keywords", []), "why": r.get("why", ""), "src": src, "segments": segs})
    return {"mode": "talk", "info": info, "transcript": tr, "reels": reels}


# ---------------------------------------------------------------- highlight mode
REVIEW_PROMPT = """You are judging raw event/promo footage for a {style_name} edit. Each image is a contact sheet of
10 frames from ONE clip (timestamps top-left). Notes from Adam: {notes}
Reject: boring shots, nobody in shot, shots of the floor, accidental recordings, heavy shake, missed focus.
For each clip return: keep (bool), score 1-10 (content + energy + composition), label (one of: dancing, crowd,
speech, reaction, detail, venue, food, cake, performer, sport, hero, other), best_t (seconds, best moment),
hero (bool, worth slow-mo / opening shot).
Clips in order: {names}
Return JSON: {{"clips": [{{"name": "...", "keep": true, "score": 7, "label": "dancing", "best_t": 3.2, "hero": false}}]}}"""


def review_clips(cands, style, notes, log, batch=8):
    out = {}
    for i in range(0, len(cands), batch):
        grp = [c for c in cands[i:i + batch] if c.get("sheet")]
        if not grp:
            continue
        control.progress(42 + 18 * i / max(len(cands), 1), "Claude reviewing clips")
        log(f"Claude reviewing clips {i + 1}-{i + len(grp)} of {len(cands)}…")
        try:
            ans = brain.ask(REVIEW_PROMPT.format(style_name=style["name"], notes=notes or "none",
                                                 names=", ".join(c["name"] for c in grp)),
                            images=[c["sheet"] for c in grp])
            for r in ans.get("clips", []):
                out[r.get("name")] = r
        except brain.BrainError as e:
            log(f"Claude review skipped for this batch: {e}")
    return out


def plan_highlight(job, style, log):
    files = job["sources"]
    log(f"Judging {len(files)} clips locally…")
    results = []
    for n, f in enumerate(files, 1):
        control.progress(5 + 35 * n / max(len(files), 1), f"Judging clip {n}/{len(files)}")
        try:
            r = judge.analyse(f)
            results.append(r)
            if n % 10 == 0 or n == len(files):
                log(f"  judged {n}/{len(files)}")
        except Exception as e:
            log(f"  skip {os.path.basename(f)}: {e}")
    usable = [r for r in judge.rank(results) if r["verdict"] != "reject"]
    log(f"{len(usable)} usable after local checks ({len(results) - len(usable)} rejected)")

    length = float(job.get("length", 30))
    pace = style.get("pacing", {})
    avg = float(pace.get("avg_shot_s", 1.2))
    need = int(math.ceil(length / avg))
    shortlist = usable[: max(need * 2, 12)]
    reviews = {}
    if job.get("use_claude", True) and shortlist:
        reviews = review_clips(shortlist, style, job.get("notes"), log)
    for r in shortlist:
        rv = reviews.get(r["name"])
        if rv:
            r["ai"] = rv
            r["final"] = 0.45 * r["score"] + 5.5 * float(rv.get("score", 5)) * (1 if rv.get("keep", True) else 0)
            if rv.get("best_t") is not None:
                r["best_t"] = float(rv["best_t"])
        else:
            r["final"] = r["score"]
    pool = [r for r in shortlist if r.get("ai", {}).get("keep", True)]
    pool.sort(key=lambda r: -r["final"])

    # music + beat grid
    mus = job.get("music") or {}
    grid, start = None, float(mus.get("start", -1))
    if mus.get("path"):
        b = music.analyse(mus["path"])
        if start < 0:
            start = music.best_start(b, length)
        beats = music.beats_in_window(b, start, length)
        interval = 60.0 / max(b["tempo"], 1)
        step = max(1, int(round(avg / interval)))
        if pace.get("cut_on") == "downbeat":
            step = max(4, int(round(step / 4)) * 4)
        grid = [0.0] + beats[step::step]
        grid = [g for g in grid if g < length - 0.2] + [length]
        log(f"Music {b['tempo']:.0f} BPM, starting at {start:.2f}s, cutting every {step} beat(s)")
        mus = {**mus, "start": round(start, 3), "tempo": b["tempo"]}
    if not grid:
        grid = list(np.arange(0, length, avg)) + [length]
    slots = [(a, b) for a, b in zip(grid, grid[1:]) if b - a > 0.15]

    if not pool:
        return {"mode": "highlight", "reels": [], "judged": []}
    # fill every slot; when clips run out, reuse clips at different good moments
    order = list(pool)
    heroes = [p for p in order if p.get("ai", {}).get("hero")]
    if heroes:
        order.remove(heroes[0])
        order.insert(0, heroes[0])
    chrono = job.get("chronological") or any("time order" in r.lower() or "shooting order" in r.lower()
                                             for r in style.get("rules", []) if job.get("chronological") is not False and "vlog" in (job.get("notes") or "").lower())
    picks, uses = [], {}
    i = 0
    while len(picks) < len(slots):
        c = order[i % len(order)]
        if len(order) > 1 and picks and picks[-1] is c:
            i += 1
            continue
        picks.append(c)
        uses[id(c)] = uses.get(id(c), 0) + 1
        i += 1
    dl = style.get("day_in_life") or {}
    if dl.get("chronological") or chrono:
        key = lambda r: (_clock(r["info"]) or __import__("datetime").datetime.fromtimestamp(os.path.getmtime(r["path"])))
        if dl.get("flash_forward") and len(picks) > 2:
            hero = max(pool, key=lambda r: (1 if r.get("ai", {}).get("hero") else 0, r.get("final", 0)))
            rest = picks[1:] if picks[0] is hero else [x for x in picks if x is not hero][: len(picks) - 1]
            rest.sort(key=key)
            picks = [hero] + rest
        else:
            picks.sort(key=key)
    # party rule: end on dancing, never the cake
    dancing = [p for p in pool if p.get("ai", {}).get("label") == "dancing"]
    if picks and dancing and picks[-1].get("ai", {}).get("label") != "dancing":
        picks[-1] = dancing[0]
    if len(picks) > 1 and picks[-1].get("ai", {}).get("label") == "cake":
        picks[-1], picks[-2] = picks[-2], picks[-1]

    def moments(r):
        """Good moments in a clip, best first (sharp frames, people in shot)."""
        fr = sorted(r.get("frames", []), key=lambda f: -(f.get("sharp", 0) * (1.5 if f.get("faces") or f.get("bodies") else 1)))
        ts = [float(r.get("best_t", r["info"]["duration"] / 2))] + [f["t"] for f in fr]
        out = []
        for t in ts:
            if all(abs(t - o) > 0.8 for o in out):
                out.append(t)
        return out or [r["info"]["duration"] / 2]

    segs = []
    tl_fps = job_fps(job)
    slow = style.get("slowmo", {})
    used_n = {}
    for (a, b), p in zip(slots, picks):
        d = b - a
        info = p["info"]
        speed = 1.0
        if slow.get("enabled") and info.get("fps", 0) >= slow.get("min_source_fps", 48) and \
                (p.get("ai", {}).get("hero") or p.get("motion", 0) > 2):
            speed = tl_fps / info["fps"]  # 50p conformed to 25 = 50%
        src_len = min(d * speed, info["duration"])
        k = used_n.get(p["path"], 0)
        used_n[p["path"]] = k + 1
        mm = moments(p)
        centre = mm[k % len(mm)]
        s_in = float(np.clip(centre - src_len / 2, 0, max(info["duration"] - src_len, 0)))
        segs.append({"src": p["path"], "src_in": round(s_in, 3), "src_out": round(s_in + src_len, 3),
                     "rec_in": round(a, 3), "rec_out": round(a + src_len / speed, 3), "speed": round(speed, 3),
                     "label": p.get("ai", {}).get("label"), "score": round(p.get("final", 0), 1),
                     "face": (p.get("face_track") or [None])[0]})
    if dl.get("time_labels"):
        last = None
        start_i = 1 if dl.get("flash_forward") and len(segs) > 2 else 0
        for sg in segs[start_i:]:
            dt = _clock(probe(sg["src"])) if sg.get("src") else None
            if dt is None:
                continue
            if last is None or (dt - last).total_seconds() >= 40 * 60:
                sg["time_label"] = _label(dt + __import__("datetime").timedelta(seconds=sg["src_in"]),
                                          dl.get("label_format", "%-I:%M%p"))
                last = dt
    reel = {"name": job.get("name") or "Highlight_01", "hook": "", "segments": segs, "music": mus}
    return {"mode": "highlight", "reels": [reel], "judged": [
        {k: r.get(k) for k in ("name", "path", "score", "verdict", "reasons", "aesthetic", "sheet")} |
        {"ai": r.get("ai")} for r in judge.rank(results)]}


# ---------------------------------------------------------------- finishing
def finish(plan, job, style, log):
    """Record times, reframe, punch-ins, captions, music prep for each format."""
    fmts = job.get("formats") or ["9:16"]
    tl_fps = job_fps(job)
    outdir = Path(job["out_dir"])
    outdir.mkdir(parents=True, exist_ok=True)
    fr = style.get("framing", {})
    cap = style.get("captions", {})
    hook = style.get("hook", {})
    built = []
    control.progress(70, "Captions, reframe and music")
    for reel in plan["reels"]:
        # record times for talk reels (highlight already has them)
        t = 0.0
        hook_s = float(hook.get("seconds", 0)) if hook.get("enabled") and reel.get("hook") else 0.0
        for k, sg in enumerate(reel["segments"]):
            sg.setdefault("src", reel.get("src"))
            sg.setdefault("speed", 1.0)
            if "rec_in" not in sg or plan["mode"] != "highlight":
                sg["rec_in"] = round(t, 3)
                sg["rec_out"] = round(t + (sg["src_out"] - sg["src_in"]) / sg["speed"], 3)
            t = sg["rec_out"]
        total = reel["segments"][-1]["rec_out"] if reel["segments"] else 0
        reel["duration"] = round(total, 3)
        # B-roll cutaways (Quick suggest): placed over the start of their segment on V2
        ovs = []
        for ov in reel.get("overlays", []) or []:
            idx = [i for i, k in enumerate(reel.get("seg_index", [])) if k == ov["over"]]
            if not idx:
                continue
            a = reel["segments"][idx[0]]["rec_in"]
            b = reel["segments"][idx[-1]]["rec_out"]
            d = max(0.5, min(ov["seconds"], b - a, ov["duration"]))
            s_in = max(0.0, ov["duration"] / 2 - d / 2)
            ovs.append({"src": ov["src"], "src_in": round(s_in, 3), "src_out": round(s_in + d, 3),
                        "rec_in": round(a + 0.4 if b - a > d + 0.4 else a, 3), "speed": 1.0})
        for o in ovs:
            o["rec_out"] = round(o["rec_in"] + (o["src_out"] - o["src_in"]), 3)
        reel["overlays_planned"] = ovs
        info_cache = {}
        for fmt in fmts:
            tw, th = job_res(job, fmt)
            r2 = json.loads(json.dumps(reel))
            r2["format"], r2["width"], r2["height"], r2["fps"] = fmt, tw, th, tl_fps
            for o in r2.get("overlays_planned", []):
                o["src_fps"] = info_cache.setdefault(o["src"], probe(o["src"])).get("fps") or tl_fps
            r2["timeline_name"] = f"{reel['name']}_{fmt.replace(':', 'x')}"
            for k, sg in enumerate(r2["segments"]):
                info = info_cache.setdefault(sg["src"], probe(sg["src"]))
                sg["src_fps"] = info.get("fps") or tl_fps
                zoom = 1.0
                if fr.get("alternate_punch") and k % 2 == 1:
                    zoom = float(fr.get("punch_in", 1.2))
                elif fmt == "9:16" and plan["mode"] != "highlight":
                    zoom = 1.0
                face = sg.get("face")
                if plan["mode"] != "highlight" or face is None:
                    face = face_at(sg["src"], (sg["src_in"] + sg["src_out"]) / 2, info) if fmt != "16:9" or zoom > 1 else None
                sg["face"] = face
                sg.update(reframe(face, info.get("width", tw), info.get("height", th), tw, th, zoom,
                                  fr.get("eye_line", 0.36)))
            # captions (Whisper words re-timed onto the edit) -> SRT + styled transparent layer
            subs_on, ccfg = caption_styles.resolve_style(job, style)
            if subs_on and plan.get("transcript"):
                words = captions.retime(plan["transcript"]["words"],
                                        [{"src": s["src"], "src_in": s["src_in"], "src_out": s["src_out"],
                                          "rec_in": s["rec_in"]} for s in r2["segments"]])
                blocked = [(0, hook_s)] if hook_s else []
                ch = captions.chunk(words, ccfg.get("max_words", 3), ccfg.get("max_chars", 18), blocked=blocked)
                srt = outdir / f"{r2['timeline_name']}.srt"
                srt.write_text(captions.to_srt(ch, ccfg.get("upper", True)))
                r2["srt"] = str(srt)
                if ccfg.get("burn", True) and ch:
                    ass = outdir / f"{r2['timeline_name']}.ass"
                    ass.write_text(caption_styles.to_ass(ch, tw, th, ccfg, reel.get("keywords", [])))
                    r2["ass"] = str(ass)
                    control.progress(75, "Rendering captions layer")
                    try:
                        r2["captions_layer"] = caption_styles.render_layer(
                            str(ass), str(outdir / f"{r2['timeline_name']}_captions.mov"), tw, th, tl_fps, total)
                        log(f"Captions: {ccfg['name']} ({len(ch)} lines)")
                    except Exception as e:
                        log(f"Captions layer skipped ({e}); the SRT is still on the subtitle track")
            if hook_s:
                r2["hook_card"] = {"text": reel["hook"], "s": 0, "e": hook_s}
            labels = [(sg["rec_in"], min(sg["rec_in"] + 1.6, sg["rec_out"] + 1.0, total), sg["time_label"])
                      for sg in r2["segments"] if sg.get("time_label")]
            if labels:
                from .captions import _ts_srt
                lines = []
                for i, (a, b, t) in enumerate(labels, 1):
                    lines += [str(i), f"{_ts_srt(a)} --> {_ts_srt(b)}", t, ""]
                lp = outdir / f"{r2['timeline_name']}_times.srt"
                lp.write_text("\n".join(lines))
                r2["labels_srt"] = str(lp)
            aud = style.get("audio", {})
            if aud.get("nat_sound"):
                r2["nat_sound_db"] = float(aud.get("nat_sound_db", -10))
            # music
            mus = reel.get("music") or job.get("music") or {}
            if mus.get("path"):
                wav = outdir / f"{r2['timeline_name']}_music.wav"
                start = float(mus.get("start", 0) if float(mus.get("start", 0)) >= 0 else 0)
                level = float(mus.get("level_db", style.get("audio", {}).get("music_level_db", 0)))
                music.prepare(mus["path"], str(wav), start, total, float(mus.get("fade_in", 0)),
                              float(mus.get("fade_out", 1.5)), gain_db=level,
                              lufs=None if plan["mode"] == "talk" else load_settings()["music_lufs"])
                r2["music_wav"] = str(wav)
            (outdir / f"{r2['timeline_name']}.plan.json").write_text(json.dumps(r2, indent=2))
            built.append(r2)
            log(f"Planned {r2['timeline_name']}: {len(r2['segments'])} cuts, {total:.1f}s")
    return built
