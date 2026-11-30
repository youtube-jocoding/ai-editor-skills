#!/usr/bin/env python3
"""Compare a hand-made Short with the automatic draft of the same cut.

Needs both videos on the same timeline (run make_short.py with the splice list
from `find_source.py --refine`). Produces:
  side_by_side.mp4   real (left) | auto (right)
  compare_sheet.jpg  paired stills, one column per sampled shot
  crop_eval.json     where the human placed the crop vs. where the pipeline did,
                     recovered by template-matching the real Short's picture
                     window against the source frame

    python compare.py --real real_short.mp4 --auto out/slug/preview.mp4 \
        --job-dir out/slug -o out/slug/compare
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import cv2
import numpy as np


def side_by_side(real: Path, auto: Path, out: Path, h: int = 960) -> None:
    w = h * 9 // 16
    w -= w % 2
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(real), "-i", str(auto), "-filter_complex",
           f"[0:v]scale={w}:{h},setsar=1[a];[1:v]scale={w}:{h},setsar=1[b];[a][b]hstack=inputs=2[v]",
           "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)


def grab(cap: cv2.VideoCapture, t: float):
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, fr = cap.read()
    return fr if ok else None


def human_crop(real_win: np.ndarray, src: np.ndarray, expect_scale: float) -> dict | None:
    """Find the source rectangle shown in the real Short's picture window (multi-scale match)."""
    ds = 4
    src_g = cv2.cvtColor(cv2.resize(src, None, fx=1 / ds, fy=1 / ds, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    src_g = cv2.createCLAHE(2.0, (8, 8)).apply(src_g)
    wh, ww = real_win.shape[:2]
    keep = int(wh * 0.68)  # ignore the subtitle zone of the real Short
    best = None
    for s in np.arange(expect_scale * 0.82, expect_scale * 1.3, expect_scale * 0.02):
        tw, th = int(ww / s / ds), int(keep / s / ds)
        if tw < 24 or th < 24 or tw > src_g.shape[1] or th > src_g.shape[0]:
            continue
        tpl = cv2.cvtColor(cv2.resize(real_win[:keep], (tw, th), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        tpl = cv2.createCLAHE(2.0, (8, 8)).apply(tpl)
        if tpl.std() < 6:
            continue
        res = cv2.matchTemplate(src_g, tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if best is None or score > best["score"]:
            best = {"score": float(score), "scale": float(s), "x": loc[0] * ds, "y": loc[1] * ds,
                    "w": ww / s, "h": wh / s}
    return best


def crop_eval(real: Path, job_dir: Path, real_window=(0, 392, 1080, 1136)) -> dict:
    plan = json.loads((job_dir / "plan.json").read_text(encoding="utf-8"))
    clip = job_dir / "work" / "clip.mp4"
    cap_r, cap_s = cv2.VideoCapture(str(real)), cv2.VideoCapture(str(clip))
    wx, wy, ww, wh = real_window
    rows = []
    for p in plan["shots"]:
        t = (p["start"] + p["end"]) / 2
        fr, fs = grab(cap_r, t), grab(cap_s, t)
        if fr is None or fs is None:
            continue
        h = human_crop(fr[wy:wy + wh, wx:wx + ww], fs, expect_scale=wh / (plan["picture"]["letterbox"][1] - plan["picture"]["letterbox"][0]))
        if not h or h["score"] < 0.7:
            rows.append({"shot": p["index"] + 1, "t": round(t, 2), "matched": False,
                         "score": round(h["score"], 2) if h else None})
            continue
        human_cx = h["x"] + h["w"] / 2
        auto_cx = p["cx"] if not p.get("pan_cx") else sum(p["pan_cx"]) / 2
        a0, a1 = auto_cx - p["crop"]["w"] / 2, auto_cx + p["crop"]["w"] / 2
        h0, h1 = h["x"], h["x"] + h["w"]
        inter = max(0.0, min(a1, h1) - max(a0, h0))
        rows.append({"shot": p["index"] + 1, "t": round(t, 2), "matched": True, "score": round(h["score"], 2),
                     "human_cx": round(human_cx, 1), "human_w": round(h["w"], 1), "human_scale": round(h["scale"], 3),
                     "auto_cx": round(auto_cx, 1), "auto_w": p["crop"]["w"], "auto_scale": p["scale"],
                     "auto_layout": p["layout"],
                     "dx_pct_of_human_w": round(100 * (auto_cx - human_cx) / h["w"], 1),
                     "overlap_of_human": round(inter / h["w"], 3), "flags": p["flags"]})
    cap_r.release()
    cap_s.release()
    ok = [r for r in rows if r.get("matched") and r["auto_layout"] == "crop"]
    dx = sorted(abs(r["dx_pct_of_human_w"]) for r in ok)
    summary = {"shots": len(plan["shots"]), "matched": len(ok)}
    if dx:
        summary.update({
            "median_abs_dx_pct": dx[len(dx) // 2],
            "within_10pct": round(sum(d <= 10 for d in dx) / len(dx), 3),
            "within_20pct": round(sum(d <= 20 for d in dx) / len(dx), 3),
            "worse_than_35pct": [r["shot"] for r in ok if abs(r["dx_pct_of_human_w"]) > 35],
            "human_scale_median": float(np.median([r["human_scale"] for r in ok])),
            "auto_scale": ok[0]["auto_scale"],
        })
    return {"summary": summary, "shots": rows}


def sheet(real: Path, auto: Path, times: list[float], out: Path, tile_w: int = 300) -> None:
    cap_r, cap_a = cv2.VideoCapture(str(real)), cv2.VideoCapture(str(auto))
    cols = []
    for t in times:
        fr, fa = grab(cap_r, t), grab(cap_a, t)
        if fr is None or fa is None:
            continue
        th = int(tile_w * 16 / 9)
        col = np.vstack([cv2.resize(fr, (tile_w, th), interpolation=cv2.INTER_AREA),
                         np.full((10, tile_w, 3), 255, np.uint8),
                         cv2.resize(fa, (tile_w, th), interpolation=cv2.INTER_AREA)])
        cv2.putText(col, f"{t:.1f}s REAL", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        cv2.putText(col, "AUTO", (8, th + 34), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        cols.append(col)
        cols.append(np.full((col.shape[0], 6, 3), 255, np.uint8))
    cap_r.release()
    cap_a.release()
    if cols:
        cv2.imwrite(str(out), np.hstack(cols[:-1]), [cv2.IMWRITE_JPEG_QUALITY, 85])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--real", type=Path, required=True)
    ap.add_argument("--auto", type=Path, required=True)
    ap.add_argument("--job-dir", type=Path, help="make_short output folder (plan.json + work/clip.mp4) for crop_eval")
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--stills", type=int, default=8)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    side_by_side(args.real, args.auto, args.out / "side_by_side.mp4")
    cap = cv2.VideoCapture(str(args.auto))
    dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / max(cap.get(cv2.CAP_PROP_FPS), 1)
    cap.release()
    times = [float(t) for t in np.linspace(1.0, dur - 1.0, args.stills)]
    if args.job_dir:
        ev = crop_eval(args.real, args.job_dir)
        (args.out / "crop_eval.json").write_text(json.dumps(ev, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(ev["summary"], ensure_ascii=False))
    for k in range(0, len(times), 8):
        sheet(args.real, args.auto, times[k:k + 8], args.out / f"compare_sheet_{k // 8 + 1}.jpg")


if __name__ == "__main__":
    main()
