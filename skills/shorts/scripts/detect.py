"""Face / person / saliency / on-screen-text detection.

Primary backend: Apple Vision through pyobjc (no model download, runs on the
Neural Engine on Apple Silicon). Fallback for faces on other platforms:
OpenCV YuNet (needs the small ONNX model, see `yunet_model_path`).

All boxes are returned normalised to the image, origin top-left:
    {"x": left, "y": top, "w": width, "h": height, "conf": 0..1}
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import cv2
import numpy as np

try:  # Apple Vision
    import Quartz
    import Vision

    HAVE_VISION = True
except Exception:  # pragma: no cover - non-mac
    HAVE_VISION = False


# --------------------------------------------------------------------------
# Apple Vision helpers
# --------------------------------------------------------------------------

def _cgimage(bgr: np.ndarray):
    h, w = bgr.shape[:2]
    rgba = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGBA)
    data = rgba.tobytes()
    provider = Quartz.CGDataProviderCreateWithData(None, data, len(data), None)
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    img = Quartz.CGImageCreate(
        w, h, 8, 32, w * 4, cs,
        Quartz.kCGImageAlphaNoneSkipLast | Quartz.kCGBitmapByteOrderDefault,
        provider, None, False, Quartz.kCGRenderingIntentDefault,
    )
    return img, data  # caller keeps `data` alive while the image is used


def _box(obs) -> dict:
    bb = obs.boundingBox()
    x, y, w, h = bb.origin.x, bb.origin.y, bb.size.width, bb.size.height
    return {"x": float(x), "y": float(1.0 - y - h), "w": float(w), "h": float(h),
            "conf": float(obs.confidence())}


def _perform(bgr: np.ndarray, requests: list) -> None:
    img, keep = _cgimage(bgr)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, {})
    ok, err = handler.performRequests_error_(requests, None)
    del keep
    if not ok:
        raise RuntimeError(f"Vision request failed: {err}")


def vision_people(bgr: np.ndarray, want_saliency: bool = False) -> dict:
    """Faces + human rectangles (+ attention saliency boxes) in one pass."""
    face_req = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    body_req = Vision.VNDetectHumanRectanglesRequest.alloc().init()
    try:
        body_req.setUpperBodyOnly_(True)
    except Exception:
        pass
    reqs = [face_req, body_req]
    sal_req = None
    if want_saliency:
        sal_req = Vision.VNGenerateAttentionBasedSaliencyImageRequest.alloc().init()
        reqs.append(sal_req)
    _perform(bgr, reqs)
    out = {
        "faces": [_box(o) for o in (face_req.results() or [])],
        "bodies": [_box(o) for o in (body_req.results() or [])],
        "salient": [],
    }
    if sal_req is not None:
        for o in (sal_req.results() or []):
            for so in (o.salientObjects() or []):
                out["salient"].append(_box(so))
    return out


def vision_text(bgr: np.ndarray, languages=("ko-KR", "en-US"), fast: bool = False) -> list[dict]:
    """On-screen text lines: [{"text", "x", "y", "w", "h", "conf"}]."""
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(1 if fast else 0)
    req.setUsesLanguageCorrection_(False)
    try:
        req.setRecognitionLanguages_(list(languages))
    except Exception:
        pass
    _perform(bgr, [req])
    out = []
    for o in (req.results() or []):
        cands = o.topCandidates_(1)
        if not cands:
            continue
        b = _box(o)
        b["text"] = str(cands[0].string())
        b["conf"] = float(cands[0].confidence())
        out.append(b)
    return out


# --------------------------------------------------------------------------
# OpenCV YuNet fallback (faces only)
# --------------------------------------------------------------------------

YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
_yunet = None


def yunet_model_path() -> Path:
    base = Path(os.environ.get("AIEDITOR_SHORTS_CACHE", Path.home() / ".cache" / "ai-editor-shorts"))
    return base / "face_detection_yunet_2023mar.onnx"


def yunet_faces(bgr: np.ndarray, score: float = 0.6) -> list[dict]:
    global _yunet
    mp = yunet_model_path()
    if not mp.exists():
        raise RuntimeError(
            f"YuNet model missing: download {YUNET_URL} to {mp} (or run on macOS with pyobjc Vision)")
    h, w = bgr.shape[:2]
    if _yunet is None:
        _yunet = cv2.FaceDetectorYN.create(str(mp), "", (w, h), score, 0.3, 5000)
    _yunet.setInputSize((w, h))
    _, faces = _yunet.detect(bgr)
    out = []
    for f in (faces if faces is not None else []):
        x, y, fw, fh = f[:4]
        out.append({"x": float(x / w), "y": float(y / h), "w": float(fw / w), "h": float(fh / h),
                    "conf": float(f[-1])})
    return out


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

def backend_name(prefer: str = "auto") -> str:
    if prefer in ("vision", "auto") and HAVE_VISION:
        return "vision"
    if prefer == "vision":
        raise RuntimeError("Apple Vision (pyobjc-framework-Vision) is not available")
    return "yunet"


def detect_people(bgr: np.ndarray, backend: str = "auto", want_saliency: bool = False) -> dict:
    b = backend_name(backend)
    if b == "vision":
        return vision_people(bgr, want_saliency=want_saliency)
    return {"faces": yunet_faces(bgr), "bodies": [], "salient": []}


def detect_text(bgr: np.ndarray, fast: bool = False) -> list[dict]:
    if not HAVE_VISION:
        return []
    return vision_text(bgr, fast=fast)


def detect_text_region(bgr: np.ndarray, y0: float, y1: float = 1.0) -> list[dict]:
    """OCR only rows y0..y1 (fractions of height); boxes are returned in full-frame fractions."""
    h = bgr.shape[0]
    a, b = int(h * y0), int(h * y1)
    out = []
    for t in detect_text(bgr[a:b]):
        t["y"] = y0 + t["y"] * (y1 - y0)
        t["h"] = t["h"] * (y1 - y0)
        out.append(t)
    return out


if __name__ == "__main__":  # quick manual check: python detect.py image.jpg
    img = cv2.imread(sys.argv[1])
    print(backend_name())
    print(detect_people(img, want_saliency=True))
    for t in detect_text(img):
        print(t)
