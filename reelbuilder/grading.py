"""Colour, following Adam's adamtemedia-grading rules.

- New timelines get custom colour settings: DaVinci YRGB node-based, timeline DaVinci WG/Intermediate,
  output Rec.709 (Scene). His existing timelines are never touched.
- Grades: copied from his graded hero clip (exported as a DRX still from his own timeline) so the
  node tree CST IN -> EXPOSURE -> BALANCE -> CONTRAST -> SAT -> SKIN -> (NR slot) -> FILMBOX (last) is kept.
  The scripting API can't add nodes/OFX, so the app never invents a grade; no auto white balance ever.
- Render tags Rec.709 / Rec.709 (Scene) (1-1-1) so QuickTime/iPhone/Instagram match the viewer.
- Scope check: a graded still from each new timeline is measured with the skill's scope checker and
  turned into plain-English notes (exposure, balance, clipping, skin line).
"""
import math

import numpy as np

TIMELINE_COLOUR = {
    "useCustomSettings": "1",
    "separateColorSpaceAndGamma": "0",
    "colorSpaceTimeline": "DaVinci WG/Intermediate",
    "colorSpaceOutput": "Rec.709 (Scene)",
}
RENDER_TAGS = {"ColorSpaceTag": "Rec.709", "GammaTag": "Rec.709 (Scene)"}

SKIN_LINE_DEG = 123.0


def _load(path):
    from PIL import Image
    a = np.asarray(Image.open(path).convert("RGB")).astype(np.float64)
    return a / (65535.0 if a.max() > 255 else 255.0)


def _ycbcr(rgb):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return y, (b - y) / 1.8556, (r - y) / 1.5748


_, _cb, _cr = _ycbcr(np.array([1.0, 0.0, 0.0]))
RED_CHROMA = math.hypot(_cb, _cr)


def scope_check(path, skin_box=None, night=False):
    """Returns numbers + plain-English notes, using the targets in the grading skill §5."""
    a = _load(path)
    y, cb, cr = _ycbcr(a)
    chroma = np.hypot(cb, cr) / RED_CHROMA
    p1, med, p99 = (float(np.percentile(y, q)) for q in (1, 50, 99))
    crushed, clipped = float((y < 0.01).mean()), float((y > 0.99).mean())
    res = {"darkest": round(p1 * 100, 1), "median": round(med * 100, 1), "brightest": round(p99 * 100, 1),
           "crushed_pct": round(crushed * 100, 1), "clipped_pct": round(clipped * 100, 1),
           "sat_avg": round(float(chroma.mean()) * 100, 1), "sat_95": round(float(np.percentile(chroma, 95)) * 100, 1)}
    notes = []
    if crushed > 0.08:
        notes.append(f"{res['crushed_pct']}% of the frame is crushed to black: lift the shadows a touch (HDR Dark zone).")
    if clipped > 0.05:
        notes.append(f"{res['clipped_pct']}% is clipped at 100%: check the raw V-Log parade (~900-911 = clipped in camera); "
                     "otherwise pull HDR Highlight -0.3 / Specular -0.8.")
    if not night and med < 0.25:
        notes.append("Looks underexposed for a normal scene (median under 25%): raise node 02 EXPOSURE.")
    if p99 < 0.80 and clipped < 0.01:
        notes.append("Nothing reaches the top: image may look dull; lift highlights / gain slightly.")
    sh, hi = y < 0.2, y > 0.7
    for name, sel in (("shadows", sh), ("highlights", hi)):
        if sel.sum() > 500:
            m = a[sel].mean(0)
            rb = (m[0] - m[2]) * 100
            gm = (m[1] - (m[0] + m[2]) / 2) * 100
            res[f"{name}_R_minus_B"] = round(rb, 1)
            res[f"{name}_G_cast"] = round(gm, 1)
            if abs(gm) > 2.5:
                notes.append(f"{name.capitalize()} lean {'green - add magenta' if gm > 0 else 'magenta - add green'} (tint).")
    if res["sat_95"] > 75:
        notes.append("Saturation pushes past the 75% boxes: ease node 05 SAT, it may block up on phones.")
    if skin_box:
        H, W = a.shape[:2]
        x, yy, w, h = skin_box
        s = a[int(yy * H):int((yy + h) * H), int(x * W):int((x + w) * W)].reshape(-1, 3)
        if len(s) > 50:
            sy, scb, scr = _ycbcr(s)
            ang = math.degrees(math.atan2(scr.mean(), scb.mean())) % 360
            off = ang - SKIN_LINE_DEG
            res["skin_luma"] = round(float(sy.mean()) * 100, 1)
            res["skin_hue_off"] = round(off, 1)
            if abs(off) > 8:
                notes.append(f"Skin is {abs(off):.0f}° {'toward red/magenta' if off < 0 else 'toward yellow/green'} of the skin line: "
                             "correct with a skin qualifier on node 06, not the whole frame.")
            if not 0.35 <= sy.mean() <= 0.72:
                notes.append(f"Skin sits at {res['skin_luma']}% (aim ~45-70%, darker skin ~40-55%).")
    if not notes:
        notes.append("Scopes look healthy: exposure, clipping, saturation within the targets.")
    res["notes"] = notes
    return res
