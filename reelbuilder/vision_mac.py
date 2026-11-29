"""Apple Vision (on-device, free) frame analysis via PyObjC.

Per frame: face boxes, human (body) count, Apple aesthetics score (-1..1) and the
'isUtility' flag (screenshots, documents, floors/walls style shots), plus the
attention-saliency centre (where a viewer looks), used for smart reframing.
Falls back gracefully when not on macOS / PyObjC missing.
"""
import platform

AVAILABLE = False
if platform.system() == "Darwin":
    try:
        import Vision  # noqa: F401
        from Foundation import NSURL  # noqa: F401
        AVAILABLE = True
    except Exception:
        AVAILABLE = False


def analyse_image(path):
    if not AVAILABLE:
        return None
    import Vision
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(path)
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    faces_req = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    human_req = Vision.VNDetectHumanRectanglesRequest.alloc().init()
    sal_req = Vision.VNGenerateAttentionBasedSaliencyImageRequest.alloc().init()
    reqs = [faces_req, human_req, sal_req]
    aes_req = None
    if hasattr(Vision, "VNCalculateImageAestheticsScoresRequest"):  # macOS 15+
        aes_req = Vision.VNCalculateImageAestheticsScoresRequest.alloc().init()
        reqs.append(aes_req)
    ok, err = handler.performRequests_error_(reqs, None)
    out = {"faces": [], "humans": 0, "aesthetic": None, "utility": None, "salient": None}
    if not ok:
        return out
    for f in faces_req.results() or []:
        b = f.boundingBox()  # normalised, origin bottom-left
        out["faces"].append([round(b.origin.x + b.size.width / 2, 4),
                             round(1 - (b.origin.y + b.size.height / 2), 4),
                             round(b.size.width, 4)])
    out["humans"] = len(human_req.results() or [])
    sal = sal_req.results() or []
    if sal:
        objs = sal[0].salientObjects() or []
        if objs:
            b = objs[0].boundingBox()
            out["salient"] = [round(b.origin.x + b.size.width / 2, 4), round(1 - (b.origin.y + b.size.height / 2), 4)]
    if aes_req is not None:
        res = aes_req.results() or []
        if res:
            out["aesthetic"] = round(float(res[0].overallScore()), 3)
            out["utility"] = bool(res[0].isUtility())
    return out


def read_text(path):
    """On-screen text (captions/titles) with normalised boxes: [{text, x, y, w, h, conf}]."""
    if not AVAILABLE:
        return []
    import Vision
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(path)
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(0)  # accurate
    req.setUsesLanguageCorrection_(False)
    ok, _ = handler.performRequests_error_([req], None)
    out = []
    if not ok:
        return out
    for obs in req.results() or []:
        cands = obs.topCandidates_(1)
        if not cands:
            continue
        b = obs.boundingBox()
        out.append({"text": str(cands[0].string()), "conf": float(cands[0].confidence()),
                    "x": float(b.origin.x), "y": float(1 - b.origin.y - b.size.height),
                    "w": float(b.size.width), "h": float(b.size.height)})
    return out
