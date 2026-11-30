#!/usr/bin/env python3
"""Word-timestamp transcription of one short clip (the chosen range only).

Backends
  scribe : ElevenLabs Scribe v3 with the glossary terms (needs ELEVENLABS_API_KEY in the environment). Response is
           cached by audio hash, so re-runs cost nothing.
  mlx    : mlx-whisper large-v3 locally (Apple Silicon; `pip install mlx-whisper`).

Output word list (times are seconds on the clip timeline):
    [{"i": 0, "w": "민준호가", "s": 1.23, "e": 1.71, "speaker": "speaker_0"}]

    python transcribe.py clip.wav -o words.json [--backend scribe|mlx] [--cache-dir DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

SCRIBE_URL = "https://api.elevenlabs.io/v1/speech-to-text"
SCRIBE_USD_PER_HOUR = 0.40  # list price used only for the cost estimate in the log
# Same default as the subtitle skill. AIEDITOR_SCRIBE_MODEL=scribe_v2 goes back.
# 2026-11-13: v3 without keyterms misheard a character name on the shoot clip (민준호 -> 민주노) and got it
# right with the glossary, so the glossary terms are always sent.
SCRIBE_MODEL = os.environ.get("AIEDITOR_SCRIBE_MODEL", "scribe_v3")


def glossary_terms(limit: int) -> list[str]:
    """Terms from the subtitle skill's glossaries (best effort; an unreadable file is skipped)."""
    d = os.environ.get("AIEDITOR_GLOSSARY_DIR") or str(Path(__file__).resolve().parents[2] / "subtitle" / "glossary")
    out: list[str] = []
    try:
        files = sorted(Path(d).glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            terms = json.loads(f.read_text(encoding="utf-8")).get("terms") or []
        except Exception:
            continue
        for t in terms:
            for x in [t.get("term")] + list(t.get("aliases") or []) if isinstance(t, dict) else [t]:
                x = (x or "").strip() if isinstance(x, str) else ""
                if x and len(x) <= 50 and len(x.split()) <= 5 and x not in out:
                    out.append(x)
    return out[:limit]


def _hash(path: Path, extra: str) -> str:
    h = hashlib.sha1(extra.encode())
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:20]


def scribe(audio: Path, cache_dir: Path, language: str = "ko") -> dict:
    import requests

    cache_dir.mkdir(parents=True, exist_ok=True)
    params = {"model_id": SCRIBE_MODEL, "diarize": "true", "tag_audio_events": "false",
              "timestamps_granularity": "word", "language_code": language}
    terms = glossary_terms(1000 if SCRIBE_MODEL == "scribe_v3" else 100)
    cache = cache_dir / f"scribe_{_hash(audio, json.dumps([params, terms], sort_keys=True, ensure_ascii=False))}.json"
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        d["_cached"] = True
        return d
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY is not set (use --asr mlx for local transcription)")
    with open(audio, "rb") as f:
        r = requests.post(SCRIBE_URL, headers={"xi-api-key": key},
                          files={"file": (audio.name, f, "audio/wav")},
                          data=list(params.items()) + [("keyterms", t) for t in terms], timeout=600)
    if r.status_code != 200:
        raise RuntimeError(f"Scribe HTTP {r.status_code}: {r.text[:300]}")
    d = r.json()
    cache.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    d["_cached"] = False
    return d


def scribe_words(resp: dict) -> list[dict]:
    words = []
    for w in resp.get("words", []):
        if w.get("type", "word") != "word":
            continue
        t = (w.get("text") or "").strip()
        if not t or w.get("start") is None or w.get("end") is None:
            continue
        words.append({"w": t, "s": round(float(w["start"]), 3), "e": round(float(w["end"]), 3),
                      "speaker": w.get("speaker_id") or ""})
    return words


def mlx(audio: Path, model: str = "mlx-community/whisper-large-v3-mlx", language: str = "ko") -> list[dict]:
    import mlx_whisper  # type: ignore

    res = mlx_whisper.transcribe(str(audio), path_or_hf_repo=model, language=language,
                                 word_timestamps=True, verbose=False,
                                 condition_on_previous_text=False)
    words = []
    for seg in res.get("segments", []):
        for w in seg.get("words", []):
            t = (w.get("word") or "").strip()
            if not t or w.get("start") is None or w.get("end") is None:
                continue
            words.append({"w": t, "s": round(float(w["start"]), 3), "e": round(float(w["end"]), 3),
                          "speaker": ""})
    return words


def transcribe(audio: Path, backend: str, cache_dir: Path) -> tuple[list[dict], dict]:
    meta: dict = {"backend": backend}
    if backend == "scribe":
        resp = scribe(audio, cache_dir)
        words = scribe_words(resp)
        meta["cached"] = bool(resp.get("_cached"))
        dur = max((w["e"] for w in words), default=0.0)
        meta["est_cost_usd"] = 0.0 if meta["cached"] else round(dur / 3600 * SCRIBE_USD_PER_HOUR, 4)
    elif backend == "mlx":
        words = mlx(audio)
    else:
        raise ValueError(f"unknown ASR backend {backend!r}")
    for i, w in enumerate(words):
        w["i"] = i
    return words, meta


def words_from_cues(cues: list[dict], segments: list[dict]) -> list[dict]:
    """Map cue-JSON words (source timeline) onto the clip timeline.

    `segments`: [{"src_start", "src_end", "clip_start"}]. Cues without `words`
    get evenly spread pseudo-words (flagged `approx`).
    """
    out = []
    for cue in cues:
        cw = cue.get("words") or []
        approx = False
        if not cw:
            toks = str(cue.get("text", "")).split()
            if not toks:
                continue
            total = sum(len(t) for t in toks) or 1
            t0, t1 = float(cue["start"]), float(cue["end"])
            acc = 0
            for t in toks:
                s = t0 + (t1 - t0) * acc / total
                acc += len(t)
                cw.append({"w": t, "s": s, "e": t0 + (t1 - t0) * acc / total})
            approx = True
        for k, w in enumerate(cw):
            mid = (float(w["s"]) + float(w["e"])) / 2
            for seg in segments:
                if seg["src_start"] <= mid < seg["src_end"]:
                    off = seg["clip_start"] - seg["src_start"]
                    item = {"w": str(w["w"]).strip(),
                            "s": round(max(float(w["s"]), seg["src_start"]) + off, 3),
                            "e": round(min(float(w["e"]), seg["src_end"]) + off, 3),
                            "speaker": cue.get("speaker", ""), "cue": cue.get("id", ""),
                            "cue_end": k == len(cw) - 1}
                    if approx:
                        item["approx"] = True
                    if item["w"]:
                        out.append(item)
                    break
    out.sort(key=lambda w: w["s"])
    for i, w in enumerate(out):
        w["i"] = i
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--backend", default="scribe", choices=["scribe", "mlx"])
    ap.add_argument("--cache-dir", type=Path, default=Path(".cache/asr"))
    args = ap.parse_args()
    words, meta = transcribe(args.audio, args.backend, args.cache_dir)
    args.output.write_text(json.dumps(words, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"words": len(words), **meta}), file=sys.stderr)


if __name__ == "__main__":
    main()
