"""ElevenLabs Scribe leg (v3 or v2) -> unified word JSON (word timing, speaker ids, logprob).

  python asr/scribe.py <audio.wav> -o out.json [--model scribe_v3|scribe_v2] [--language ko]
         [--keyterms-file terms.txt] [--numbers-format digits|words] [--transcript-edit "..."]

Cloud leg: uploads audio. Never used in --local-only mode.
Parameter names follow the ElevenLabs speech-to-text API reference (checked 2026-11-12):
  model_id         scribe_v3 | scribe_v2
  keyterms         list of strings, <=1000 terms, each <=50 chars and <=5 words, none of <>{}[]\\
                   (+20% surcharge; >100 terms => 20 s minimum billable duration)
  numbers_format   digits | words            (scribe_v3 only)
  transcript_edit  plain-language instruction, <=2000 chars, returns `edited_transcript`
                   (+30% surcharge; text only, the word timestamps are those of the raw transcript)
Output: {model, lang, text, words:[{start,end,text,speaker,logprob}], events:[...]}
The raw API response is kept next to the output as <out>.raw.json (cache of the paid call).
"""
from __future__ import annotations
import argparse, json, os, re, sys, time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common import load_env, load_glossary, write_json

URL = "https://api.elevenlabs.io/v1/speech-to-text"
DEFAULT_MODEL = "scribe_v3"
MODELS = ("scribe_v3", "scribe_v2")
_BAD = re.compile(r"[<>{}\[\]\\]")


def clean_keyterms(terms: list[str], limit: int = 1000) -> list[str]:
    out = []
    for t in terms:
        t = _BAD.sub("", t).strip()
        if t and len(t) <= 50 and len(t.split()) <= 5 and t not in out:
            out.append(t)
    return out[:limit]


def call_scribe(audio: Path, key: str, *, model: str, language: str | None, keyterms: list[str],
                numbers_format: str | None = None, transcript_edit: str | None = None) -> dict:
    data: list[tuple[str, str]] = [
        ("model_id", model), ("diarize", "true"), ("tag_audio_events", "true"),
        ("timestamps_granularity", "word"),
    ]
    if language:
        data.append(("language_code", language))
    if numbers_format and model == "scribe_v3":
        data.append(("numbers_format", numbers_format))
    if transcript_edit:
        data.append(("transcript_edit", transcript_edit[:2000]))
    for t in keyterms:
        data.append(("keyterms", t))
    last = None
    for attempt in range(3):
        with open(audio, "rb") as f:
            r = requests.post(URL, headers={"xi-api-key": key}, data=data,
                              files={"file": (audio.name, f, "audio/wav")}, timeout=1800)
        if r.status_code == 200:
            return r.json()
        last = f"{r.status_code}: {r.text[:400]}"
        if r.status_code in (400, 422):
            break                                  # a rejected parameter will not fix itself
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Scribe ({model}) failed: {last}")


def unify(resp: dict, model: str, language: str | None) -> dict:
    words, events = [], []
    for w in resp.get("words") or []:
        typ = w.get("type", "word")
        t = (w.get("text") or "").strip()
        if not t or w.get("start") is None:
            continue
        if typ == "audio_event":
            events.append({"start": w["start"], "end": w.get("end", w["start"]), "text": t})
        elif typ == "word":
            item = {"start": round(float(w["start"]), 3),
                    "end": round(float(w.get("end", w["start"])), 3), "text": t}
            if w.get("speaker_id") is not None:
                item["speaker"] = w["speaker_id"]
            if w.get("logprob") is not None:
                item["logprob"] = round(float(w["logprob"]), 4)
            words.append(item)
    out = {"model": model, "lang": resp.get("language_code") or language or "auto",
           "text": resp.get("text", ""), "words": words, "events": events}
    if resp.get("edited_transcript"):
        out["edited_transcript"] = resp["edited_transcript"]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--model", default=DEFAULT_MODEL, choices=MODELS)
    ap.add_argument("--language", default="ko")
    ap.add_argument("--keyterms-file", default=None)
    ap.add_argument("--numbers-format", default=None, choices=["digits", "words"])
    ap.add_argument("--transcript-edit", default=None)
    ap.add_argument("--env-file", default=None)
    a = ap.parse_args()
    if a.out.exists():
        print(f"cached: {a.out.name}"); return
    load_env(a.env_file)
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        sys.exit("ELEVENLABS_API_KEY not set")
    terms = clean_keyterms(load_glossary(a.keyterms_file), 1000 if a.model == "scribe_v3" else 100)
    t0 = time.time()
    raw_path = a.out.with_suffix(".raw.json")
    if raw_path.exists():
        resp = json.loads(raw_path.read_text())
    else:
        resp = call_scribe(a.audio, key, model=a.model, language=a.language or None, keyterms=terms,
                           numbers_format=a.numbers_format, transcript_edit=a.transcript_edit)
        write_json(raw_path, resp)
    out = unify(resp, a.model, a.language)
    out["keyterms"] = len(terms)
    out["numbers_format"] = a.numbers_format if a.model == "scribe_v3" else None
    out["seconds"] = round(time.time() - t0, 1)
    write_json(a.out, out)
    print(f"wrote {a.out.name} ({a.model}, {len(out['words'])} words, {len(terms)} keyterms, {out['seconds']}s)")


if __name__ == "__main__":
    main()
