#!/usr/bin/env python3
"""Find where a finished Short came from inside a long-form video.

Matches short audio windows against the long-form audio with normalised
cross-correlation, then merges windows that share the same time offset into
segments. Use it to rebuild "source + range" pairs from past hand-made Shorts
(for evaluation), not for range selection.

    python find_source.py --short short.mp4 --long longform.mp4 -o match.json

Output: {"segments": [{"short_start", "short_end", "long_start", "long_end",
"offset", "score"}], "coverage": 0..1, "memo_range": "MM:SS-MM:SS"}
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from scipy import fft as sfft

SR = 8000


def load_audio(path: Path, sr: int = SR) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr),
           "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def fmt(t: float) -> str:
    t = max(0.0, t)
    m, s = divmod(round(t, 3), 60.0)
    return f"{int(m):02d}:{s:06.3f}"


def match(short: np.ndarray, long: np.ndarray, win_s: float = 3.0, hop_s: float = 1.0,
          min_score: float = 0.35) -> list[dict]:
    win = int(win_s * SR)
    hop = int(hop_s * SR)
    n = sfft.next_fast_len(len(long) + win, real=True)
    f_long = sfft.rfft(long, n)
    # sliding energy of the long signal for normalisation
    csum = np.concatenate([[0.0], np.cumsum(long.astype(np.float64) ** 2)])
    energy = np.sqrt(np.maximum(csum[win:] - csum[:-win], 1e-9))
    hits = []
    for a in range(0, max(1, len(short) - win + 1), hop):
        chunk = short[a:a + win]
        ce = float(np.sqrt(np.sum(chunk.astype(np.float64) ** 2)))
        if ce < 1e-3:  # silence
            continue
        corr = sfft.irfft(f_long * np.conj(sfft.rfft(chunk, n)), n)[: len(long) - win + 1]
        ncc = corr / (energy[: len(corr)] * ce)
        k = int(np.argmax(ncc))
        hits.append({"short_t": a / SR, "long_t": k / SR, "score": float(ncc[k])})
    good = [h for h in hits if h["score"] >= min_score]
    segs: list[dict] = []
    for h in good:
        off = h["long_t"] - h["short_t"]
        if segs and abs(segs[-1]["offset"] - off) < 0.08 and h["short_t"] - segs[-1]["short_end"] < 2.5 * hop_s + win_s:
            s = segs[-1]
            s["short_end"] = h["short_t"] + win_s
            s["scores"].append(h["score"])
        else:
            segs.append({"short_start": h["short_t"], "short_end": h["short_t"] + win_s,
                         "offset": off, "scores": [h["score"]]})
    out = []
    for s in segs:
        out.append({
            "short_start": round(s["short_start"], 2), "short_end": round(s["short_end"], 2),
            "long_start": round(s["short_start"] + s["offset"], 2),
            "long_end": round(s["short_end"] + s["offset"], 2),
            "offset": round(s["offset"], 3), "score": round(float(np.mean(s["scores"])), 3),
            "windows": len(s["scores"]),
        })
    return out, hits


def _ncc_track(short: np.ndarray, region: np.ndarray, win: int, hop: int) -> list[tuple[int, int, float]]:
    """Best region offset (samples) and score for every short window start."""
    n = sfft.next_fast_len(len(region) + win, real=True)
    f_reg = sfft.rfft(region, n)
    csum = np.concatenate([[0.0], np.cumsum(region.astype(np.float64) ** 2)])
    energy = np.sqrt(np.maximum(csum[win:] - csum[:-win], 1e-9))
    out = []
    for a in range(0, max(1, len(short) - win + 1), hop):
        chunk = short[a:a + win]
        ce = float(np.sqrt(np.sum(chunk.astype(np.float64) ** 2)))
        if ce < 5e-3 * np.sqrt(win):
            out.append((a, -1, 0.0))
            continue
        corr = sfft.irfft(f_reg * np.conj(sfft.rfft(chunk, n)), n)[: len(region) - win + 1]
        ncc = corr / (energy[: len(corr)] * ce)
        k = int(np.argmax(ncc))
        out.append((a, k, float(ncc[k])))
    return out


def refine(short: np.ndarray, long: np.ndarray, coarse: list[dict], fps: float = 30.0,
           win_s: float = 0.75, hop_s: float = 0.1, min_score: float = 0.45) -> list[dict]:
    """Splice-accurate segments: fine windows inside the coarse span, then exact cut points
    between neighbouring runs by comparing the residual against each run's offset."""
    if not coarse:
        return []
    lo = max(0, int((min(c["long_start"] for c in coarse) - 4.0) * SR))
    hi = min(len(long), int((max(c["long_end"] for c in coarse) + 4.0) * SR))
    region = long[lo:hi]
    win, hop = int(win_s * SR), int(hop_s * SR)
    track = _ncc_track(short, region, win, hop)
    # runs of windows that agree on the offset (long sample - short sample)
    runs: list[dict] = []
    for a, k, sc in track:
        if k < 0 or sc < min_score:
            continue
        off = lo + k - a
        if runs and abs(runs[-1]["off"] - off) <= int(0.012 * SR) and a - runs[-1]["last"] <= 4 * hop:
            runs[-1]["last"] = a
            runs[-1]["scores"].append(sc)
        else:
            runs.append({"off": off, "first": a, "last": a, "scores": [sc]})
    runs = [r for r in runs if len(r["scores"]) >= 3
            and not (len(r["scores"]) < 5 and float(np.mean(r["scores"])) < 0.7)]
    merged: list[dict] = []
    for r in runs:  # same offset interrupted by a few weak windows
        if merged and abs(merged[-1]["off"] - r["off"]) <= int(0.012 * SR):
            merged[-1]["last"] = r["last"]
            merged[-1]["scores"] += r["scores"]
        else:
            merged.append(r)
    runs = merged
    if not runs:
        return []
    # exact boundaries
    bounds = [0]
    for ra, rb in zip(runs[:-1], runs[1:]):
        z0, z1 = ra["last"], min(len(short), rb["first"] + win)
        t = np.arange(z0, z1)

        def resid(off: int) -> np.ndarray:
            idx = np.clip(t + off, 0, len(long) - 1)
            ref = long[idx].astype(np.float64)
            sig = short[z0:z1].astype(np.float64)
            g = float(np.dot(sig, ref) / max(np.dot(ref, ref), 1e-9))
            return (sig - g * ref) ** 2

        ea, eb = resid(ra["off"]), resid(rb["off"])
        cost = np.concatenate([[0.0], np.cumsum(ea)]) + (np.sum(eb) - np.concatenate([[0.0], np.cumsum(eb)]))
        bounds.append(z0 + int(np.argmin(cost)))
    bounds.append(len(short))
    frame = SR / fps
    snapped = [int(round(round(b / frame) * frame)) for b in bounds[:-1]] + [len(short)]
    out = []
    for r, b0, b1 in zip(runs, snapped[:-1], snapped[1:]):
        if b1 - b0 < frame:
            continue
        out.append({"short_start": round(b0 / SR, 3), "short_end": round(b1 / SR, 3),
                    "long_start": round((b0 + r["off"]) / SR, 3), "long_end": round((b1 + r["off"]) / SR, 3),
                    "offset": round(r["off"] / SR, 4), "score": round(float(np.mean(r["scores"])), 3)})
    return out


def memo_ranges(segs: list[dict]) -> str:
    return " + ".join(f"{fmt(s['long_start'])}-{fmt(s['long_end'])}" for s in segs)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--short", type=Path, required=True)
    ap.add_argument("--long", type=Path, required=True)
    ap.add_argument("-o", "--output", type=Path)
    ap.add_argument("--min-score", type=float, default=0.35)
    ap.add_argument("--refine", action="store_true",
                    help="also recover the exact splice list (the Short as a list of long-form ranges)")
    ap.add_argument("--fps", type=float, default=30.0)
    args = ap.parse_args()

    short = load_audio(args.short)
    long = load_audio(args.long)
    segs, hits = match(short, long, min_score=args.min_score)
    dur = len(short) / SR
    covered = sum(s["short_end"] - s["short_start"] for s in segs)
    result = {
        "short": str(args.short), "long": str(args.long),
        "short_duration": round(dur, 2), "coverage": round(min(1.0, covered / max(dur, 1e-6)), 3),
        "segments": segs,
    }
    if segs:
        lo = min(s["long_start"] for s in segs)
        hi = max(s["long_end"] for s in segs)
        result["long_span"] = [round(lo, 2), round(hi, 2)]
        result["memo_range"] = f"{fmt(lo)}-{fmt(hi)}"
        result["contiguous"] = len(segs) == 1
        if args.refine:
            fine = refine(short, long, segs, fps=args.fps)
            result["splices"] = fine
            result["splice_count"] = len(fine)
            result["splice_coverage"] = round(sum(f["short_end"] - f["short_start"] for f in fine) / max(dur, 1e-6), 3)
            result["source_seconds_used"] = round(sum(f["long_end"] - f["long_start"] for f in fine), 2)
            result["memo_ranges"] = memo_ranges(fine)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text)
    if not segs:
        print("no match above threshold; best raw scores:",
              sorted((round(h["score"], 3) for h in hits), reverse=True)[:5], file=sys.stderr)


if __name__ == "__main__":
    main()
