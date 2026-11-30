"""Builds the planned edits as NEW timelines in the open DaVinci Resolve Studio project.

Never edits Adam's existing timelines. Each edit gets its own timeline with custom settings
(resolution, fps, Scale-to-Fill for reframing, colour per the grading rules), clips placed at
exact record frames, Zoom/Pan/Tilt reframe + punch-ins, dialogue audio settings, Whisper SRT on the
subtitle track, a prepared music WAV (fades baked in), a hook title, and grades copied from the hero clip.
Requires Resolve Preferences > System > General > External scripting using: Local.
"""
import os
import sys
import time
from pathlib import Path

from . import grading
from .config import CACHE_DIR, VOICE_ISOLATION_MAX, load_settings

MAC_API = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
MAC_LIB = "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so"


class ResolveError(RuntimeError):
    pass


def connect():
    os.environ.setdefault("RESOLVE_SCRIPT_API", MAC_API)
    os.environ.setdefault("RESOLVE_SCRIPT_LIB", MAC_LIB)
    mod = os.path.join(os.environ["RESOLVE_SCRIPT_API"], "Modules")
    if mod not in sys.path:
        sys.path.append(mod)
    try:
        import DaVinciResolveScript as dvr
    except ImportError as e:
        raise ResolveError(f"Resolve scripting module not found ({e}). Is DaVinci Resolve Studio installed?")
    r = dvr.scriptapp("Resolve")
    if not r:
        raise ResolveError("Can't reach Resolve. Open DaVinci Resolve Studio and set Preferences > System > "
                           "General > External scripting using: Local.")
    return r


def ensure_running(log=print, wait_s=150):
    """If Resolve is closed, open it and wait until scripting answers and a project is loaded."""
    st = status()
    if st.get("ok") and st.get("project"):
        return st
    import platform
    import subprocess
    if platform.system() != "Darwin":
        return st
    if not st.get("ok"):
        log("Resolve is closed — opening DaVinci Resolve…")
        subprocess.run(["open", "-a", "DaVinci Resolve"], capture_output=True)
    t0 = time.time()
    told = False
    while time.time() - t0 < wait_s:
        time.sleep(4)
        st = status()
        if st.get("ok") and st.get("project"):
            log(f"Resolve ready — project '{st['project']}'")
            return st
        if st.get("ok") and not st.get("project") and not told:
            log("Resolve is open — choose your project in the Project Manager and I'll carry on…")
            told = True
    return status()


def status():
    try:
        r = connect()
        pm = r.GetProjectManager()
        p = pm.GetCurrentProject()
        tls = []
        if p:
            for i in range(1, p.GetTimelineCount() + 1):
                tls.append(p.GetTimelineByIndex(i).GetName())
        return {"ok": True, "version": r.GetVersionString(), "project": p.GetName() if p else None, "timelines": tls}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def tl_get(tl, key, default=None):
    try:
        if hasattr(tl, "GetSettings"):
            v = (tl.GetSettings() or {}).get(key)
            if v not in (None, ""):
                return v
    except Exception:
        pass
    try:
        return tl.GetSetting(key) or default
    except Exception:
        return default


def tl_set(tl, settings, log=print):
    """Resolve 21 uses Timeline.SetSettings(dict); older builds SetSetting(k, v)."""
    ok = False
    try:
        if hasattr(tl, "SetSettings"):
            ok = bool(tl.SetSettings(settings))
    except Exception:
        ok = False
    if not ok:
        for k, v in settings.items():
            try:
                if not tl.SetSetting(k, v):
                    log(f"  note: Resolve refused timeline setting {k}={v}")
            except Exception as e:
                log(f"  note: couldn't set {k}: {e}")


def tc(frame, fps):
    f = int(round(fps))
    h, rem = divmod(int(frame), f * 3600)
    m, rem = divmod(rem, f * 60)
    s, fr = divmod(rem, f)
    return f"{h:02d}:{m:02d}:{s:02d}:{fr:02d}"


# ---------------------------------------------------------------- media pool helpers
def _walk(folder):
    for c in folder.GetClipList() or []:
        yield c
    for sub in folder.GetSubFolderList() or []:
        yield from _walk(sub)


def _index_pool(mp):
    idx = {}
    for c in _walk(mp.GetRootFolder()):
        try:
            p = c.GetClipProperty("File Path")
        except Exception:
            p = None
        if p:
            idx.setdefault(p, c)
    return idx


def _folder(mp, parent, name):
    for f in parent.GetSubFolderList() or []:
        if f.GetName() == name:
            return f
    return mp.AddSubFolder(parent, name)


# ---------------------------------------------------------------- grade from hero
def export_hero_grades(project, hero_timeline_name, paths, log):
    """For each source path, find it on Adam's graded timeline and export a DRX of that grade (+ PNG)."""
    out = {}
    if not hero_timeline_name:
        return out
    hero = None
    for i in range(1, project.GetTimelineCount() + 1):
        t = project.GetTimelineByIndex(i)
        if t.GetName() == hero_timeline_name:
            hero = t
    if not hero:
        log(f"Grade source timeline '{hero_timeline_name}' not found: edits will be left ungraded.")
        return out
    prev = project.GetCurrentTimeline()
    project.SetCurrentTimeline(hero)
    fps = float(tl_get(hero, "timelineFrameRate", 25) or 25)
    album = project.GetGallery().GetCurrentStillAlbum()
    gdir = CACHE_DIR / "grades"
    gdir.mkdir(exist_ok=True)
    wanted = set(paths)
    for ti in range(1, hero.GetTrackCount("video") + 1):
        for it in hero.GetItemListInTrack("video", ti) or []:
            mpi = it.GetMediaPoolItem()
            p = mpi.GetClipProperty("File Path") if mpi else None
            if p in wanted and p not in out:
                hero.SetCurrentTimecode(tc(it.GetStart() + 2, fps))
                time.sleep(0.3)
                st = hero.GrabStill()
                if not st:
                    continue
                pref = f"hero_{abs(hash(p))}"
                album.ExportStills([st], str(gdir), pref, "drx")
                album.ExportStills([st], str(gdir), pref, "png")
                album.DeleteStills([st])
                drx = next(iter(sorted(gdir.glob(pref + "*.drx"))), None)
                if drx:
                    out[p] = str(drx)
                    log(f"Copied grade from '{hero_timeline_name}' for {Path(p).name}")
    if prev:
        project.SetCurrentTimeline(prev)
    return out


# ---------------------------------------------------------------- build
def build(reels, job, log):
    s = load_settings()
    r = connect()
    project = r.GetProjectManager().GetCurrentProject()
    if not project:
        raise ResolveError("No project open in Resolve.")
    mp = project.GetMediaPool()
    root = mp.GetRootFolder()
    bin_rb = _folder(mp, root, "Reel Builder")
    jbin = _folder(mp, bin_rb, job.get("name") or time.strftime("Job %Y-%m-%d %H%M"))
    mp.SetCurrentFolder(jbin)

    idx = _index_pool(mp)
    srcs = sorted({sg["src"] for rl in reels for sg in rl["segments"]})
    need = [p for p in srcs if p not in idx]
    if need:
        log(f"Importing {len(need)} clip(s) into the Media Pool…")
        for it in mp.ImportMedia(need) or []:
            idx[it.GetClipProperty("File Path")] = it
    # slow-mo: separate conformed copies so originals stay untouched
    slow_items = {}
    slow = [(sg["src"], sg["speed"]) for rl in reels for sg in rl["segments"] if sg.get("speed", 1) < 0.99]
    if slow:
        sbin = _folder(mp, jbin, "Slow-mo (conformed)")
        mp.SetCurrentFolder(sbin)
        fps_tl = float(reels[0]["fps"])
        for p in sorted({x[0] for x in slow}):
            items = mp.ImportMedia([p]) or []
            if items:
                items[0].SetClipProperty("FPS", f"{fps_tl:g}")
                slow_items[p] = items[0]
        mp.SetCurrentFolder(jbin)

    grade_drx = {}
    if s.get("grade_mode") == "copy-hero" and job.get("grade_from"):
        grade_drx = export_hero_grades(project, job["grade_from"], srcs, log)

    built = []
    for rl in reels:
        name = rl["timeline_name"]
        existing = {project.GetTimelineByIndex(i).GetName() for i in range(1, project.GetTimelineCount() + 1)}
        n, base = 2, name
        while name in existing:
            name = f"{base}_v{n}"
            n += 1
        tl = mp.CreateEmptyTimeline(name)
        if not tl:
            raise ResolveError(f"Couldn't create timeline {name}")
        project.SetCurrentTimeline(tl)
        fps = float(rl["fps"])
        settings = {"useCustomSettings": "1",
                    "timelineFrameRate": f"{fps:g}",
                    "timelineResolutionWidth": str(rl["width"]),
                    "timelineResolutionHeight": str(rl["height"]),
                    "timelineInputResMismatchBehavior": "scaleToFill",
                    **grading.TIMELINE_COLOUR}
        if rl.get("copy_settings_from"):   # rebuilt options match the original timeline exactly
            orig = _find_timeline(project, rl["copy_settings_from"])
            try:
                ost = (orig.GetSettings() or {}) if orig else {}
                keep = {k: v for k, v in ost.items() if k.startswith(("timeline", "colorSpace", "separateColorSpace",
                                                                       "useColorSpaceAware", "superScale"))}
                if keep:
                    settings = {"useCustomSettings": "1", **keep}
            except Exception as e:
                log(f"  couldn't copy timeline settings: {e}")
        tl_set(tl, settings, log)
        start = tl.GetStartFrame()
        highlight = bool(rl.get("music_wav")) and not rl.get("srt")
        nat = rl.get("nat_sound_db") is not None
        if tl.GetTrackCount("audio") < 2:
            tl.AddTrack("audio", "stereo")
        infos = []
        for sg in rl["segments"]:
            mpi = slow_items.get(sg["src"]) if sg.get("speed", 1) < 0.99 else idx.get(sg["src"])
            if not mpi:
                log(f"  missing media {sg['src']}")
                continue
            orig_fps = float(sg.get("src_fps") or fps)  # source frame numbering (unchanged by conform)
            rec0 = int(round(sg["rec_in"] * fps))
            n_tl = max(1, int(round(sg["rec_out"] * fps)) - rec0)       # exact timeline length, no gaps
            conformed = sg.get("speed", 1) < 0.99                         # conformed clip plays 1 src frame per tl frame
            n_src = n_tl if conformed else max(1, int(round(n_tl * orig_fps / fps)))
            s0 = int(round(sg["src_in"] * orig_fps))
            info = {"mediaPoolItem": mpi, "startFrame": s0, "endFrame": s0 + n_src - 1,
                    "recordFrame": start + rec0, "trackIndex": 1}
            if highlight and not nat:
                info["mediaType"] = 1
            infos.append((info, sg))
        items = []
        for info, sg in infos:  # one by one so record frames are exact
            got = mp.AppendToTimeline([info]) or []
            vids = [g for g in got if g and g.GetTrackTypeAndIndex()[0] == "video"] if got else []
            items.append((vids[0] if vids else (got[0] if got else None), got, sg))
        # reframe + audio
        for vid, got, sg in items:
            if vid:
                vid.SetProperty("ZoomGang", True)
                vid.SetProperty("ZoomX", float(sg.get("zoom", 1.0)))
                vid.SetProperty("ZoomY", float(sg.get("zoom", 1.0)))
                vid.SetProperty("Pan", float(sg.get("pan", 0.0)))
                vid.SetProperty("Tilt", float(sg.get("tilt", 0.0)))
            for g in got or []:
                if g and g.GetTrackTypeAndIndex()[0] == "audio" and nat:
                    g.SetProperty("AudioVolumeEnabled", True)          # natural sound under the music
                    g.SetProperty("AudioVolume", float(rl["nat_sound_db"]))
                    continue
                if g and g.GetTrackTypeAndIndex()[0] == "audio" and not highlight and not rl.get("keep_audio"):
                    g.SetProperty("AudioVolumeEnabled", True)
                    g.SetProperty("AudioVolume", float(s.get("dialogue_gain_db", 3.0)))
                    amt = min(int(s.get("voice_isolation", 20)), VOICE_ISOLATION_MAX)
                    g.SetProperty("AudioVoiceIsolationEnabled", amt > 0)
                    g.SetProperty("AudioVoiceIsolationAmount", amt)
        # grades
        if grade_drx:
            for vid, _, sg in items:
                d = grade_drx.get(sg["src"])
                if vid and d:
                    try:
                        vid.GetNodeGraph().ApplyGradeFromDRX(d, 0)
                    except Exception as e:
                        log(f"  grade not applied to a clip: {e}")
        # music
        if rl.get("music_wav"):
            m = mp.ImportMedia([rl["music_wav"]]) or []
            if m:
                tr = 2 if (not highlight or nat) else 1
                mp.AppendToTimeline([{"mediaPoolItem": m[0], "recordFrame": start, "trackIndex": tr, "mediaType": 2}])
        # B-roll cutaways on V2
        ovs = rl.get("overlays_planned") or []
        if ovs:
            need_o = [o["src"] for o in ovs if o["src"] not in idx]
            if need_o:
                for it in mp.ImportMedia(sorted(set(need_o))) or []:
                    idx[it.GetClipProperty("File Path")] = it
            if tl.GetTrackCount("video") < 2:
                tl.AddTrack("video")
            for o in ovs:
                m = idx.get(o["src"])
                if not m:
                    continue
                ofps = float(o.get("src_fps") or fps)
                r0 = int(round(o["rec_in"] * fps))
                n = max(1, int(round(o["rec_out"] * fps)) - r0)
                s0 = int(round(o["src_in"] * ofps))
                mp.AppendToTimeline([{"mediaPoolItem": m, "startFrame": s0, "endFrame": s0 + max(1, int(round(n * ofps / fps))) - 1,
                                      "recordFrame": start + r0, "trackIndex": 2, "mediaType": 1}])
        # styled captions layer on the top video track (transparent ProRes 4444)
        if rl.get("captions_layer"):
            cl = mp.ImportMedia([rl["captions_layer"]]) or []
            if cl:
                ctrack = 3 if ovs else 2
                while tl.GetTrackCount("video") < ctrack:
                    tl.AddTrack("video")
                mp.AppendToTimeline([{"mediaPoolItem": cl[0], "recordFrame": start, "trackIndex": ctrack, "mediaType": 1}])
        # subtitles (Whisper SRT)
        if rl.get("srt"):
            sub = mp.ImportMedia([rl["srt"]]) or []
            if sub:
                if tl.GetTrackCount("subtitle") < 1:
                    tl.AddTrack("subtitle")
                tl.SetCurrentTimecode(tc(start, fps))
                if not mp.AppendToTimeline([{"mediaPoolItem": sub[0], "recordFrame": start}]):
                    mp.AppendToTimeline([sub[0]])
                if rl.get("captions_layer"):   # burned layer is the visible one; keep SRT for editing, track off
                    try:
                        tl.SetTrackEnable("subtitle", 1, False)
                    except Exception:
                        pass
        # time-of-day labels (day in the life) on their own subtitle track
        if rl.get("labels_srt"):
            lab = mp.ImportMedia([rl["labels_srt"]]) or []
            if lab:
                while tl.GetTrackCount("subtitle") < (2 if rl.get("srt") else 1):
                    tl.AddTrack("subtitle")
                mp.AppendToTimeline([{"mediaPoolItem": lab[0], "recordFrame": start,
                                      "trackIndex": 2 if rl.get("srt") else 1}])
        # hook title (Text+), no captions underneath (captions start after the hook)
        if rl.get("hook_card") and rl["hook_card"].get("text"):
            try:
                tl.SetCurrentTimecode(tc(start, fps))
                t_item = tl.InsertFusionTitleIntoTimeline("Text+")
                if t_item:
                    comp = t_item.GetFusionCompByIndex(1)
                    tool = comp.FindToolByID("TextPlus") if comp else None
                    if tool:
                        tool.SetInput("StyledText", rl["hook_card"]["text"])
                    t_item.SetProperty("CropRight", 0.0)
            except Exception as e:
                log(f"  hook title skipped: {e}")
        built.append(name)
        log(f"Built timeline '{name}' in Resolve")
    return built


def scope_check_timelines(names, log, night=False):
    """Grab a still from the middle of each built timeline and run the grading scope check."""
    r = connect()
    project = r.GetProjectManager().GetCurrentProject()
    album = project.GetGallery().GetCurrentStillAlbum()
    out = {}
    d = CACHE_DIR / "stills"
    d.mkdir(exist_ok=True)
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl.GetName() not in names:
            continue
        project.SetCurrentTimeline(tl)
        fps = float(tl_get(tl, "timelineFrameRate", 25) or 25)
        mid = (tl.GetStartFrame() + tl.GetEndFrame()) // 2
        tl.SetCurrentTimecode(tc(mid, fps))
        time.sleep(0.4)
        st = tl.GrabStill()
        if not st:
            continue
        pref = f"chk_{abs(hash(tl.GetName()))}"
        album.ExportStills([st], str(d), pref, "png")
        album.DeleteStills([st])
        png = next(iter(sorted(d.glob(pref + "*.png"))), None)
        if png:
            out[tl.GetName()] = grading.scope_check(str(png), night=night)
            log(f"Scope check {tl.GetName()}: " + " ".join(out[tl.GetName()]["notes"]))
    return out


def _pick_codec(project, want):
    """Find Resolve's codec name for H.265 / H.264 / ProRes on this Mac."""
    fmt = "mov" if want.startswith("ProRes") else "mp4"
    try:
        codecs = project.GetRenderCodecs(fmt) or {}
    except Exception:
        codecs = {}
    names = list(codecs.values())
    if want == "H265":
        for n in names:
            if "265" in n or "hevc" in n.lower():
                return fmt, n
        return fmt, "H265"
    if want == "H264":
        for n in names:
            if "264" in n:
                return fmt, n
        return fmt, "H264"
    return fmt, want


def _bitrate(w, h):
    """kbps: high enough that Instagram/TikTok's own re-encode starts from a clean file."""
    px = w * h
    if px <= 1080 * 1920:
        return 30000
    if px <= 1440 * 2560:
        return 50000
    return 80000


def queue_renders(names, out_dir, codec="H265", log=print, start=False):
    """H.265 (10-bit Main10, Rec.709 tags) is the standard delivery; ProRes 422 HQ for masters."""
    r = connect()
    project = r.GetProjectManager().GetCurrentProject()
    jobs = []
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl.GetName() not in names:
            continue
        project.SetCurrentTimeline(tl)
        fmt, cname = _pick_codec(project, codec)
        project.SetCurrentRenderFormatAndCodec(fmt, cname)
        w = int(tl_get(tl, "timelineResolutionWidth", 1080))
        h = int(tl_get(tl, "timelineResolutionHeight", 1920))
        st = {"SelectAllFrames": True, "TargetDir": out_dir, "CustomName": tl.GetName(),
              "FormatWidth": w, "FormatHeight": h, "ExportVideo": True, "ExportAudio": True,
              "ExportSubtitle": False, **grading.RENDER_TAGS}
        if codec == "H265":
            st.update({"EncodingProfile": "Main10", "VideoQuality": _bitrate(w, h), "NetworkOptimization": True,
                       "AudioCodec": "aac", "AudioSampleRate": 48000})
        elif codec == "H264":
            st.update({"VideoQuality": _bitrate(w, h), "NetworkOptimization": True, "AudioCodec": "aac"})
        project.SetRenderSettings(st)
        jid = project.AddRenderJob()
        if jid:
            jobs.append(jid)
            log(f"Queued {codec} render: {tl.GetName()} ({w}x{h})")
    if start and jobs:
        project.StartRendering(jobs, False)
        log(f"Rendering {len(jobs)} file(s) to {out_dir}")
    return jobs


# ---------------------------------------------------------------- subtitles for an existing timeline
def _find_timeline(project, name):
    if not name:
        return project.GetCurrentTimeline()
    for i in range(1, project.GetTimelineCount() + 1):
        t = project.GetTimelineByIndex(i)
        if t.GetName() == name:
            return t
    return None


def _speed(item):
    try:
        sp = item.GetSpeed() or {}
        for k, v in (sp.items() if isinstance(sp, dict) else []):
            if "speed" in k.lower() and isinstance(v, (int, float)) and v:
                return float(v) / 100.0 if abs(v) > 5 else float(v)
    except Exception:
        pass
    return 1.0


def timeline_dialogue(name=None, track_type="audio", track=1):
    """What's on one track of a timeline: [{src, src_in, src_out, rec_in, rec_out, speed}] in seconds,
    record times relative to the timeline start."""
    r = connect()
    project = r.GetProjectManager().GetCurrentProject()
    tl = _find_timeline(project, name)
    if not tl:
        raise ResolveError(f"Timeline '{name}' not found")
    fps = float(tl_get(tl, "timelineFrameRate", 25) or 25)
    t0 = tl.GetStartFrame()
    out = []
    for it in tl.GetItemListInTrack(track_type, int(track)) or []:
        mpi = it.GetMediaPoolItem()
        path = mpi.GetClipProperty("File Path") if mpi else None
        if not path:
            continue
        sp = _speed(it)
        rec_in = (it.GetStart() - t0) / fps
        rec_out = (it.GetEnd() - t0) / fps
        try:
            src_in = float(it.GetSourceStartTime())
        except Exception:
            src_in = float(it.GetLeftOffset()) / fps
        out.append({"src": path, "src_in": src_in, "src_out": src_in + (rec_out - rec_in) * sp,
                    "rec_in": rec_in, "rec_out": rec_out, "speed": sp, "name": it.GetName()})
    return {"timeline": tl.GetName(), "fps": fps, "width": int(tl_get(tl, "timelineResolutionWidth", 1920)),
            "height": int(tl_get(tl, "timelineResolutionHeight", 1080)),
            "duration": (tl.GetEndFrame() - t0) / fps, "items": out}


def add_subtitles_to_timeline(name, srt_path, layer_path=None, copy=False, log=print):
    """Put the Whisper SRT on a NEW subtitle track (and optional styled layer on a new top video track).
    Nothing already on the timeline is moved or changed."""
    r = connect()
    project = r.GetProjectManager().GetCurrentProject()
    tl = _find_timeline(project, name)
    if not tl:
        raise ResolveError(f"Timeline '{name}' not found")
    if copy:
        tl = tl.DuplicateTimeline(f"{tl.GetName()}_subs") or tl
        log(f"Working on a copy: {tl.GetName()}")
    project.SetCurrentTimeline(tl)
    mp = project.GetMediaPool()
    bin_rb = _folder(mp, mp.GetRootFolder(), "Reel Builder")
    sbin = _folder(mp, bin_rb, "Subtitles")
    mp.SetCurrentFolder(sbin)
    start = tl.GetStartFrame()
    fps = float(tl_get(tl, "timelineFrameRate", 25) or 25)
    item = (mp.ImportMedia([srt_path]) or [None])[0]
    if not item:
        raise ResolveError("Resolve wouldn't import the SRT")
    tl.AddTrack("subtitle")
    sidx = tl.GetTrackCount("subtitle")
    tl.SetCurrentTimecode(tc(start, fps))
    ok = mp.AppendToTimeline([{"mediaPoolItem": item, "recordFrame": start, "trackIndex": sidx}])
    if not ok:
        mp.AppendToTimeline([item])
    log(f"Subtitles added on subtitle track {sidx} of '{tl.GetName()}'")
    if layer_path:
        lay = (mp.ImportMedia([layer_path]) or [None])[0]
        if lay:
            tl.AddTrack("video")
            vidx = tl.GetTrackCount("video")
            mp.AppendToTimeline([{"mediaPoolItem": lay, "recordFrame": start, "trackIndex": vidx, "mediaType": 1}])
            try:
                tl.SetTrackEnable("subtitle", sidx, False)
            except Exception:
                pass
            log(f"Styled captions layer added on V{vidx} (plain subtitle track kept for edits, switched off)")
    return tl.GetName()
