"""Shot detection and per-shot vertical framing decisions.

One static crop per shot, centred on the main subject. A slow pan is used
only when the subject drifts further than a threshold. Shots without a face,
or with two faces too far apart for the crop, fall back to person / saliency
/ centre crop or to a fit-with-blurred-background layout, and are flagged.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

import detect


# ---------------------------------------------------------------------------
# Shots
# ---------------------------------------------------------------------------

def detect_shots(clip: Path, n_frames: int, fps: float, forced: list[int], cfg: dict) -> list[list[int]]:
    """Frame ranges [f0, f1) covering the clip. `forced` are splice frames that must cut."""
    from scenedetect import AdaptiveDetector, detect as sd_detect

    min_len = max(2, int(round(cfg["min_shot"] * fps)))
    # AdaptiveDetector compares each frame with its neighbourhood, so dark, low-contrast
    # cuts (which a fixed ContentDetector threshold of 27 missed in tests) are still found.
    scenes = sd_detect(str(clip), AdaptiveDetector(adaptive_threshold=cfg["scene_threshold"],
                                                   min_scene_len=min_len))
    cuts = set()
    for start, _end in scenes:
        f = getattr(start, "frame_num", None)
        if f is None:
            f = start.get_frames()
        cuts.add(int(f))
    cuts |= {int(f) for f in forced}
    cuts = sorted(c for c in cuts if 0 < c < n_frames)
    # drop detector cuts that sit within min_len of a forced splice (keep the splice)
    forced_set = set(forced)
    kept: list[int] = []
    for c in cuts:
        if c not in forced_set and any(abs(c - f) < min_len for f in forced_set):
            continue
        kept.append(c)
    bounds = [0] + kept + [n_frames]
    return [[a, b] for a, b in zip(bounds[:-1], bounds[1:]) if b > a]


# ---------------------------------------------------------------------------
# Frame sampling + detection
# ---------------------------------------------------------------------------

def sample_frames(shots: list[list[int]], fps: float, cfg: dict) -> list[list[int]]:
    out = []
    for f0, f1 in shots:
        n = f1 - f0
        k = int(np.clip(round(n / fps / cfg["sample_interval"]), cfg["min_samples"], cfg["max_samples"]))
        k = min(k, n)
        margin = 1 if n > 4 else 0
        idx = np.linspace(f0 + margin, f1 - 1 - margin, k).round().astype(int)
        out.append(sorted(set(int(i) for i in idx)))
    return out


def analyse(clip: Path, shots: list[list[int]], fps: float, cfg: dict, backend: str = "auto",
            ocr: bool = True) -> tuple[list[list[dict]], np.ndarray]:
    """Run detection on sampled frames. Returns (per-shot samples, row brightness profile)."""
    samples_idx = sample_frames(shots, fps, cfg)
    want = {}
    for s, idxs in enumerate(samples_idx):
        for f in idxs:
            want[f] = s
    cap = cv2.VideoCapture(str(clip))
    per_shot: list[list[dict]] = [[] for _ in shots]
    row_profiles = []
    f = 0
    last = max(want) if want else -1
    while f <= last:
        if not cap.grab():
            break
        if f in want:
            ok, frame = cap.retrieve()
            if ok:
                h, w = frame.shape[:2]
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                rows = np.median(gray, axis=1)
                row_profiles.append(rows)
                dw = cfg["detect_width"]
                small = cv2.resize(frame, (dw, int(round(h * dw / w)))) if w > dw else frame
                d = detect.detect_people(small, backend=backend, want_saliency=True)
                d["frame"] = f
                d["t"] = f / fps
                d["rows"] = rows
                d["text"] = detect.detect_text_region(frame, 0.5) if ocr else []
                per_shot[want[f]].append(d)
        f += 1
    cap.release()
    return per_shot, np.array(row_profiles)


# ---------------------------------------------------------------------------
# Picture area: letterbox bars and burned-in subtitle band
# ---------------------------------------------------------------------------

def letterbox(row_profiles: np.ndarray, height: int, thresh: float = 18.0) -> tuple[int, int]:
    """Rows [top, bottom) that hold picture in at least some frames."""
    if len(row_profiles) == 0:
        return 0, height
    peak = np.percentile(row_profiles, 92, axis=0)
    lit = np.where(peak > thresh)[0]
    if len(lit) == 0:
        return 0, height
    top, bottom = int(lit[0]), int(lit[-1]) + 1
    if bottom - top < 0.45 * height:  # too dark to trust
        return 0, height
    if top < 0.02 * height:
        top = 0
    if bottom > 0.98 * height:
        bottom = height
    return top, bottom


def subtitle_band(per_shot: list[list[dict]], cfg: dict | None = None) -> dict | None:
    """Find a bottom-centred text band that keeps re-appearing = burned-in subtitles."""
    tops, bottoms, frames, hits = [], [], 0, 0
    for samples in per_shot:
        for s in samples:
            frames += 1
            found = False
            for t in s.get("text", []):
                cx, cy = t["x"] + t["w"] / 2, t["y"] + t["h"] / 2
                if abs(cx - 0.5) > 0.14 or cy < 0.66 or not (0.028 <= t["h"] <= 0.16):
                    continue
                if t["conf"] < 0.3 or len(t["text"].strip()) < 2:
                    continue
                tops.append(t["y"])
                bottoms.append(t["y"] + t["h"])
                found = True
            hits += found
    if frames == 0 or hits / frames < 0.15 or len(tops) < 4:
        return None
    top = float(np.percentile(tops, 2)) - 0.012
    return {"top": max(0.68, top), "bottom": min(1.0, float(np.percentile(bottoms, 97)) + 0.012),
            "presence": round(hits / frames, 3), "raw_top": round(top, 4)}


# ---------------------------------------------------------------------------
# Tracks
# ---------------------------------------------------------------------------

def _tracks(samples: list[dict], key: str, min_conf: float, min_h: float) -> list[dict]:
    tracks: list[dict] = []
    for si, s in enumerate(samples):
        used = set()
        boxes = [b for b in s.get(key, []) if b["conf"] >= min_conf and b["h"] >= min_h]
        boxes.sort(key=lambda b: -b["w"] * b["h"])
        for b in boxes:
            cx = b["x"] + b["w"] / 2
            best, best_d = None, 1e9
            for ti, tr in enumerate(tracks):
                if ti in used:
                    continue
                last = tr["boxes"][-1]
                d = abs(cx - (last["x"] + last["w"] / 2)) / max(last["w"], b["w"], 0.06)
                gap = si - tr["idx"][-1]
                if d < 0.9 + 0.25 * gap and d < best_d:
                    best, best_d = ti, d
            if best is None:
                tracks.append({"boxes": [b], "idx": [si], "t": [s["t"]]})
                used.add(len(tracks) - 1)
            else:
                tracks[best]["boxes"].append(b)
                tracks[best]["idx"].append(si)
                tracks[best]["t"].append(s["t"])
                used.add(best)
    n = max(1, len(samples))
    for tr in tracks:
        bx = tr["boxes"]
        tr["presence"] = len(bx) / n
        tr["conf"] = float(np.mean([b["conf"] for b in bx]))
        tr["cx"] = float(np.median([b["x"] + b["w"] / 2 for b in bx]))
        tr["cy"] = float(np.median([b["y"] + b["h"] / 2 for b in bx]))
        tr["w"] = float(np.median([b["w"] for b in bx]))
        tr["h"] = float(np.median([b["h"] for b in bx]))
        tr["left"] = float(np.median([b["x"] for b in bx]))
        tr["right"] = float(np.median([b["x"] + b["w"] for b in bx]))
        central = 1.0 - 0.3 * min(1.0, abs(tr["cx"] - 0.5) * 2)
        tr["score"] = tr["presence"] * tr["conf"] * (tr["w"] * tr["h"]) ** 0.5 * central
    tracks.sort(key=lambda t: -t["score"])
    return tracks


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def plan(per_shot: list[list[dict]], shots: list[list[int]], fps: float, src_w: int, src_h: int,
         window: list[int], cfg: dict, picture: dict, wide_policy: str = "auto",
         segment_of_frame=None) -> list[dict]:
    """Decide the crop of every shot. Coordinates are source pixels."""
    win_w, win_h = window[2], window[3]
    pt, pb = picture["top"], picture["bottom"]
    crop_h = float(pb - pt)
    crop_w = crop_h * win_w / win_h
    y0 = float(pt)
    if crop_w > src_w:  # window wider than the picture allows: fit width instead
        crop_w = float(src_w)
        crop_h = crop_w * win_h / win_w
        y0 = pt + (pb - pt - crop_h) / 2
    scale = win_h / crop_h
    half = crop_w / 2
    lo, hi = half, src_w - half

    plans = []
    for i, ((f0, f1), samples) in enumerate(zip(shots, per_shot)):
        dur = (f1 - f0) / fps
        faces = _tracks(samples, "faces", cfg["min_face_conf"], cfg["min_face_height"])
        if not faces:  # allow small faces if nothing else was found
            faces = _tracks(samples, "faces", cfg["min_face_conf"], 0.03)
        flags: list[str] = []
        layout = "crop"
        fit_span = None
        pan = None
        subject = "face"
        focus_boxes: list[dict] = []
        conf = 0.0

        if faces:
            main = faces[0]
            sig = [t for t in faces if t["score"] >= cfg["second_face_ratio"] * main["score"]
                   and t["presence"] >= 0.4]
            if main not in sig:
                sig.insert(0, main)
            conf = main["presence"] * main["conf"]
            cx = main["cx"] * src_w
            focus_boxes = sig
            if len(sig) >= 2:
                left = min(t["left"] for t in sig) * src_w
                right = max(t["right"] for t in sig) * src_w
                if right - left <= cfg["group_fit_ratio"] * crop_w:
                    cx = (left + right) / 2
                    flags.append("multi_face")
                else:
                    flags.append("faces_far_apart")
                    second = sig[1]
                    policy = wide_policy
                    if policy == "auto":
                        policy = "main" if main["score"] >= 1.6 * second["score"] else "fit"
                    if policy == "fit":
                        layout = "fit_blur"
                        fit_span = (left, right)
                    elif policy == "center":
                        cx = src_w / 2
            # slow pan only when the main subject really travels
            if layout == "crop" and "multi_face" not in flags and len(main["boxes"]) >= 4 \
                    and dur >= cfg["pan_min_shot"]:
                xs = np.array([(b["x"] + b["w"] / 2) * src_w for b in main["boxes"]])
                ts = np.array(main["t"])
                if np.percentile(xs, 90) - np.percentile(xs, 10) > cfg["pan_threshold"] * crop_w:
                    k, c = np.polyfit(ts, xs, 1)
                    resid = np.abs(xs - (k * ts + c))
                    room = max(0.1 * crop_w, half - 0.5 * main["w"] * src_w)
                    # pan only if a straight, slow move really keeps the face inside the crop
                    if np.mean(resid <= room) >= 0.9 and main["presence"] >= 0.6 \
                            and abs(k) <= cfg["pan_max_speed"] * crop_w:
                        pan = [float(k * (f0 / fps) + c), float(k * ((f1 - 1) / fps) + c)]
                        flags.append("pan")
                    else:
                        flags.append("subject_moves")
            if main["presence"] < cfg["low_conf_presence"] or main["conf"] < cfg["low_conf_score"]:
                flags.append("low_confidence")
        else:
            flags.append("no_face")
            bodies = _tracks(samples, "bodies", 0.3, 0.15)
            if bodies:
                subject = "body"
                main = bodies[0]
                cx = main["cx"] * src_w
                conf = 0.6 * main["presence"] * main["conf"]
                focus_boxes = [main]
            else:
                sal = []
                for s in samples:
                    if s.get("salient"):
                        b = max(s["salient"], key=lambda b: b["conf"])
                        if b["w"] < 0.75:
                            sal.append(b["x"] + b["w"] / 2)
                if len(sal) >= max(1, len(samples) // 2):
                    subject = "salient"
                    cx = float(np.median(sal)) * src_w
                    conf = 0.25
                else:
                    subject = "center"
                    cx = src_w / 2
                    conf = 0.0
                flags.append("no_person")

        cx_clamped = float(np.clip(cx, lo, hi))
        if pan:
            pan = [float(np.clip(p, lo, hi)) for p in pan]
            if abs(pan[1] - pan[0]) < 0.08 * crop_w:  # clamping removed the travel
                pan = None
                flags.remove("pan")
            else:
                cx_clamped = pan[0]
        # is the main face fully inside the static crop, and does it stay there?
        if layout == "crop" and subject == "face" and not pan:
            m = focus_boxes[0]
            if m["left"] * src_w < cx_clamped - half - 2 or m["right"] * src_w > cx_clamped + half + 2:
                flags.append("face_cut")
            centres = np.array([(b["x"] + b["w"] / 2) * src_w for b in m["boxes"]])
            if np.mean(np.abs(centres - cx_clamped) > half) > 0.25 and "subject_moves" not in flags:
                flags.append("subject_moves")

        shot_crop = {"x": round(cx_clamped - half, 1), "y": round(y0, 1), "w": round(crop_w, 1), "h": round(crop_h, 1)}
        shot_scale = scale
        if layout == "fit_blur":
            # just wide enough to hold both faces with margin; the rest of the window is blurred fill
            fw = float(np.clip((fit_span[1] - fit_span[0]) * 1.3, crop_w, src_w))
            fcx = float(np.clip((fit_span[0] + fit_span[1]) / 2, fw / 2, src_w - fw / 2))
            shot_crop = {"x": round(fcx - fw / 2, 1), "y": float(pt), "w": round(fw, 1), "h": float(pb - pt)}
            shot_scale = win_w / fw
            cx_clamped = fcx
        plans.append({
            "index": i, "f0": f0, "f1": f1, "start": round(f0 / fps, 3), "end": round(f1 / fps, 3),
            "layout": layout, "subject": subject, "cx": round(cx_clamped, 1),
            "pan_cx": [round(p, 1) for p in pan] if pan else None,
            "crop": shot_crop,
            "scale": round(shot_scale, 5),
            "faces": [{"cx": round(t["cx"], 4), "cy": round(t["cy"], 4), "w": round(t["w"], 4),
                       "h": round(t["h"], 4), "presence": round(t["presence"], 2),
                       "conf": round(t["conf"], 2)} for t in (focus_boxes if subject == "face" else [])],
            "n_faces": len(focus_boxes) if subject == "face" else 0,
            "confidence": round(float(conf), 3), "flags": flags,
            "segment": segment_of_frame(f0) if segment_of_frame else 0,
        })

    # avoid tiny jumps between neighbouring shots
    for a, b in zip(plans[:-1], plans[1:]):
        if a["layout"] == b["layout"] == "crop" and not a["pan_cx"] and not b["pan_cx"] \
                and a["segment"] == b["segment"] and abs(a["cx"] - b["cx"]) < cfg["snap_ratio"] * crop_w:
            b["cx"] = a["cx"]
            b["crop"]["x"] = a["crop"]["x"]
    return plans


def crop_x_at(p: dict, frame: int) -> float:
    """Left edge of the crop (source px) for a frame of shot plan `p` (linear pan, as in the XML)."""
    if not p.get("pan_cx"):
        return p["crop"]["x"]
    n = max(1, p["f1"] - 1 - p["f0"])
    u = min(1.0, max(0.0, (frame - p["f0"]) / n))
    cx = p["pan_cx"][0] + (p["pan_cx"][1] - p["pan_cx"][0]) * u
    return cx - p["crop"]["w"] / 2


def debug_sheet(clip: Path, plans: list[dict], per_shot: list[list[dict]], picture: dict,
                out_path: Path, cols: int = 6) -> None:
    """Contact sheet: middle sample of each shot with detections and the chosen crop."""
    cap = cv2.VideoCapture(str(clip))
    tiles = []
    for p, samples in zip(plans, per_shot):
        if not samples:
            continue
        s = samples[len(samples) // 2]
        cap.set(cv2.CAP_PROP_POS_FRAMES, s["frame"])
        ok, fr = cap.read()
        if not ok:
            continue
        h, w = fr.shape[:2]
        for b in s.get("bodies", []):
            cv2.rectangle(fr, (int(b["x"] * w), int(b["y"] * h)), (int((b["x"] + b["w"]) * w), int((b["y"] + b["h"]) * h)), (255, 120, 0), 3)
        for b in s.get("faces", []):
            cv2.rectangle(fr, (int(b["x"] * w), int(b["y"] * h)), (int((b["x"] + b["w"]) * w), int((b["y"] + b["h"]) * h)), (0, 255, 0), 4)
        c = p["crop"]
        x = crop_x_at(p, s["frame"])
        col = (0, 220, 255) if p["layout"] == "crop" else (255, 0, 255)
        cv2.rectangle(fr, (int(x), int(c["y"])), (int(x + c["w"]), int(c["y"] + c["h"])), col, 6)
        if picture.get("band"):
            y = int(picture["band"]["top"] * h)
            cv2.line(fr, (0, y), (w, y), (0, 0, 255), 3)
        label = f"#{p['index']} {p['start']:.1f}s {p['layout']} {','.join(p['flags'])}"
        cv2.rectangle(fr, (0, 0), (w, 64), (0, 0, 0), -1)
        cv2.putText(fr, label, (12, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3)
        tiles.append(cv2.resize(fr, (480, 270)))
    cap.release()
    if not tiles:
        return
    rows = []
    for r in range(0, len(tiles), cols):
        row = tiles[r:r + cols]
        while len(row) < cols:
            row.append(np.zeros_like(tiles[0]))
        rows.append(np.hstack(row))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 82])
