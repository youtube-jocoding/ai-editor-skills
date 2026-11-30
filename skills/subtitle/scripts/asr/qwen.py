"""Qwen3-ASR-1.7B leg via mlx-audio (local, Apple Silicon) -> unified word JSON.

  python asr/qwen.py <audio.wav> -o out.json [--language Korean] [--keyterms-file glossary.txt]

Qwen3-ASR returns text per chunk only, so the audio is decoded in ~30 s chunks and words get
coarse pseudo-timing inside each chunk. Downstream treats this leg as TEXT-ONLY (timed=false):
it is aligned to the timing spine by content, never by its own clock.
"""
from __future__ import annotations
import argparse, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common import load_glossary, write_json

DEFAULT_MODEL = "mlx-community/Qwen3-ASR-1.7B-8bit"
LANG = {"ko": "Korean", "en": "English", "ja": "Japanese", "zh": "Chinese"}


def transcribe(audio: Path, language: str, hotwords: list[str], model_id: str, chunk: float) -> dict:
    from mlx_audio.stt import load
    model = load(model_id)
    kw = {"language": LANG.get(language, language), "chunk_duration": chunk}
    if hotwords:
        kw["hotwords"] = hotwords[:60]
    res = model.generate(str(audio), **kw)
    segs = getattr(res, "segments", None) or []
    if not segs and getattr(res, "text", None):
        segs = [{"start": 0.0, "end": 0.0, "text": res.text}]
    words = []
    for seg in segs:
        s = float(seg.get("start", 0.0)); e = float(seg.get("end", s))
        toks = (seg.get("text") or "").split()
        if not toks:
            continue
        per = max(0.001, e - s) / len(toks)
        for i, tok in enumerate(toks):
            words.append({"start": round(s + i * per, 3), "end": round(s + (i + 1) * per, 3), "text": tok})
    return {"model": model_id.split("/")[-1], "lang": language, "timed": False,
            "text": " ".join(w["text"] for w in words), "words": words}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--language", default="ko")
    ap.add_argument("--keyterms-file", default=None)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--chunk-sec", type=float, default=30.0)
    a = ap.parse_args()
    if a.out.exists():
        print(f"cached: {a.out.name}"); return
    t0 = time.time()
    out = transcribe(a.audio, a.language, load_glossary(a.keyterms_file), a.model, a.chunk_sec)
    out["seconds"] = round(time.time() - t0, 1)
    write_json(a.out, out)
    print(f"wrote {a.out.name} ({len(out['words'])} words, {out['seconds']}s)")


if __name__ == "__main__":
    main()
