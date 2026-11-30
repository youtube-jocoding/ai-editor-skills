"""Vocal separation (local, Demucs htdemucs) -> 16 kHz mono vocals wav.

  python separate.py <video_or_audio> -o vocals.16k.wav [--start S --end E] [--model htdemucs]

Runs fully on this machine (no upload). "Vocals" = every voice (narrator + film dialogue);
music and effects are removed. Cached by output path.
"""
from __future__ import annotations
import argparse, shutil, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import extract_audio


def separate(src: Path, out: Path, start: float | None, end: float | None,
             model: str = "htdemucs", device: str | None = None) -> Path:
    if out.exists() and out.stat().st_size > 1000:
        return out
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        stereo = extract_audio(src, tmp / "mix.wav", sr=44100, channels=2, start=start, end=end)
        cmd = [sys.executable, "-m", "demucs", "--two-stems", "vocals", "-n", model,
               "-o", str(tmp / "sep"), str(stereo)]
        if device:
            cmd += ["-d", device]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"demucs failed: {r.stderr[-800:]}")
        voc = tmp / "sep" / model / "mix" / "vocals.wav"
        if not voc.exists():
            raise RuntimeError("demucs produced no vocals.wav")
        extract_audio(voc, out, sr=16000, channels=1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--start", type=float, default=None)
    ap.add_argument("--end", type=float, default=None)
    ap.add_argument("--model", default="htdemucs")
    ap.add_argument("--device", default=None, help="cpu | mps | cuda (default: demucs auto)")
    a = ap.parse_args()
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg not found")
    t0 = time.time()
    separate(a.src, a.out, a.start, a.end, a.model, a.device)
    print(f"wrote {a.out} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
