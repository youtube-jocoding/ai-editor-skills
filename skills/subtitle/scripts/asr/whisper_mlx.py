"""mlx-whisper large-v3 leg (local, Apple Silicon) -> unified word JSON.

  python asr/whisper_mlx.py <audio.wav> -o out.json [--language ko] [--keyterms-file glossary.txt]

Output: {model, lang, words:[{start,end,text,prob}]}
"""
from __future__ import annotations
import argparse, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common import load_glossary, write_json

DEFAULT_MODEL = "mlx-community/whisper-large-v3-mlx"


def transcribe(audio: Path, language: str, prompt: str | None, model: str, condition: bool = True) -> dict:
    import mlx_whisper
    # condition_on_previous_text=True on purpose: on film mixes (voice-over + dialogue under
    # music) the unconditioned decoder skipped whole dialogue passages (CER 18.5% -> 11.5% on the
    # bench excerpt). The price is occasional repeated phrases, which the cross-check exposes.
    res = mlx_whisper.transcribe(
        str(audio), path_or_hf_repo=model, language=language, word_timestamps=True,
        fp16=True, verbose=False, condition_on_previous_text=condition, initial_prompt=prompt or None,
    )
    words = []
    for seg in res.get("segments", []):
        for w in seg.get("words", []):
            t = (w.get("word") or "").strip()
            if not t or w.get("start") is None or w.get("end") is None:
                continue
            item = {"start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3), "text": t}
            if w.get("probability") is not None:
                item["prob"] = round(float(w["probability"]), 4)
            words.append(item)
    return {"model": "mlx-whisper-large-v3", "lang": language, "text": res.get("text", "").strip(),
            "words": words}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--language", default="ko")
    ap.add_argument("--keyterms-file", default=None)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--no-condition", action="store_true",
                    help="decode each 30 s window independently (fewer repeats, more dropped speech)")
    a = ap.parse_args()
    if a.out.exists():
        print(f"cached: {a.out.name}"); return
    terms = load_glossary(a.keyterms_file)
    prompt = (", ".join(terms)[:400] + ".") if terms else None
    t0 = time.time()
    out = transcribe(a.audio, a.language, prompt, a.model, condition=not a.no_condition)
    out["seconds"] = round(time.time() - t0, 1)
    write_json(a.out, out)
    print(f"wrote {a.out.name} ({len(out['words'])} words, {out['seconds']}s)")


if __name__ == "__main__":
    main()
