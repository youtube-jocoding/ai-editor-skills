"""Microsoft MAI-Transcribe-2 via OpenRouter -> unified word JSON (timed leg).

  python asr/mai.py <audio.wav> -o out.json [--language ko]

Cloud leg: uploads audio (as 64 kbps mono MP3 chunks <= 600 s, cut at silences).
Never used in --local-only mode.
Output: {model, lang, text, segments, words:[{start,end,text}], usage_cost_usd}
"""
from __future__ import annotations
import argparse, base64, os, sys, tempfile, time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _chunking import probe_duration, detect_silences, plan_chunks, extract_chunk
from common import load_env, write_json

URL = "https://openrouter.ai/api/v1/audio/transcriptions"
DEFAULT_MODEL = "microsoft/mai-transcribe-2"


def call_mai(audio: Path, fmt: str, key: str, language: str | None, model: str) -> dict:
    body = {"model": model,
            "input_audio": {"data": base64.b64encode(audio.read_bytes()).decode("ascii"), "format": fmt},
            "response_format": "verbose_json", "timestamp_granularities": ["word", "segment"]}
    if language:
        body["language"] = language
    last = None
    for attempt in range(3):
        try:
            r = requests.post(URL, headers={"Authorization": f"Bearer {key}",
                                            "Content-Type": "application/json"}, json=body, timeout=600)
            if r.status_code == 200:
                return r.json()
            last = f"{r.status_code}: {r.text[:300]}"
            if r.status_code == 400:
                break
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"MAI-Transcribe ({model}) failed: {last}")


def transcribe(audio: Path, key: str, language: str | None, model: str, chunk_sec: float) -> dict:
    dur = probe_duration(audio)
    silences = detect_silences(audio) if dur > chunk_sec else []
    chunks = plan_chunks(dur, chunk_sec, silences)
    words, segments, texts, cost = [], [], [], 0.0
    with tempfile.TemporaryDirectory() as tmp:
        for i, (cs, ce) in enumerate(chunks):
            ch = extract_chunk(audio, cs, ce, Path(tmp) / f"c{i:03d}.mp3", codec="mp3", bitrate="64k")
            resp = call_mai(ch, "mp3", key, language, model)
            for w in resp.get("words") or []:
                t = (w.get("word") or w.get("text") or "").strip()
                if not t or w.get("start") is None:
                    continue
                s = float(w["start"]) + cs; e = float(w.get("end", w["start"])) + cs
                words.append({"start": round(s, 3), "end": round(max(e, s), 3), "text": t})
            for s in resp.get("segments") or []:
                if (s.get("text") or "").strip():
                    segments.append({"start": round(float(s.get("start", 0)) + cs, 3),
                                     "end": round(float(s.get("end", 0)) + cs, 3),
                                     "text": s["text"].strip()})
            texts.append((resp.get("text") or "").strip())
            cost += float((resp.get("usage") or {}).get("cost") or 0.0)
    words.sort(key=lambda w: w["start"])
    return {"model": model.split("/")[-1], "lang": language or "auto",
            "text": " ".join(t for t in texts if t), "segments": segments, "words": words,
            "usage_cost_usd": round(cost, 6)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--language", default="ko")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--chunk-sec", type=float, default=600.0)
    ap.add_argument("--env-file", default=None)
    a = ap.parse_args()
    if a.out.exists():
        print(f"cached: {a.out.name}"); return
    load_env(a.env_file)
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        sys.exit("OPENROUTER_API_KEY not set")
    t0 = time.time()
    out = transcribe(a.audio, key, a.language or None, a.model, a.chunk_sec)
    out["seconds"] = round(time.time() - t0, 1)
    write_json(a.out, out)
    print(f"wrote {a.out.name} ({len(out['words'])} words, ${out['usage_cost_usd']:.4f}, {out['seconds']}s)")


if __name__ == "__main__":
    main()
