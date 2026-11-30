"""Shared audio-chunking helpers for the cloud ASR legs (MAI-Transcribe, Muse).

Cloud transcription endpoints cap request size / duration, so long audio is
sent in chunks. Cutting at an arbitrary second splits a word across two
requests; instead we look for a silence near each target boundary (ffmpeg
silencedetect) and cut in the middle of it. Word timestamps returned per chunk
are then offset by the chunk start, so the merged stream is on source time.
"""
from __future__ import annotations
import re, subprocess
from pathlib import Path


def probe_duration(audio: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(audio)],
        capture_output=True, text=True,
    )
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def detect_silences(audio: Path, *, noise_db: float = -35.0,
                    min_dur: float = 0.35) -> list[tuple[float, float]]:
    """Return [(silence_start, silence_end), ...] via ffmpeg silencedetect."""
    res = subprocess.run(
        ["ffmpeg", "-nostats", "-i", str(audio), "-vn", "-af",
         f"silencedetect=noise={noise_db}dB:d={min_dur}", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    starts = [float(m) for m in re.findall(r"silence_start:\s*([0-9.]+)", res.stderr)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([0-9.]+)", res.stderr)]
    return list(zip(starts, ends))


def plan_chunks(duration: float, chunk_sec: float,
                silences: list[tuple[float, float]] | None = None,
                *, search: float = 20.0) -> list[tuple[float, float]]:
    """Split [0, duration) into chunks of ~chunk_sec, snapping each boundary to
    the middle of the closest silence within ±search seconds (never later than
    the target + search, so a chunk can't exceed chunk_sec + search)."""
    if duration <= 0 or duration <= chunk_sec:
        return [(0.0, max(duration, 0.0))]
    silences = silences or []
    bounds = [0.0]
    while duration - bounds[-1] > chunk_sec:
        target = bounds[-1] + chunk_sec
        best = None
        for s, e in silences:
            mid = (s + e) / 2.0
            if mid <= bounds[-1] + 1.0:
                continue
            if abs(mid - target) <= search and (best is None or abs(mid - target) < abs(best - target)):
                best = mid
        cut = best if best is not None else target
        if duration - cut < 5.0:      # avoid a tiny tail chunk
            break
        bounds.append(round(cut, 3))
    bounds.append(round(duration, 3))
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]


def extract_chunk(src: Path, start: float, end: float, dst: Path,
                  *, codec: str = "wav", bitrate: str = "64k") -> Path:
    """Slice [start, end) of src into a 16 kHz mono file (wav or mp3)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.3f}",
           "-t", f"{end - start:.3f}", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000"]
    if codec == "mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", bitrate]
    else:
        cmd += ["-acodec", "pcm_s16le"]
    cmd.append(str(dst))
    subprocess.run(cmd, check=True)
    return dst


def to_16k_mono(src: Path, dst: Path) -> Path:
    if dst.exists():
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
         "-ar", "16000", "-acodec", "pcm_s16le", str(dst)],
        check=True,
    )
    return dst


def load_env_key(*names: str, env_paths: list[Path] | None = None) -> str | None:
    """First non-empty value among `names`, from .env files then the environment."""
    import os
    env_paths = env_paths or []
    for p in env_paths:
        if not p.exists():
            continue
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in names:
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    return None
