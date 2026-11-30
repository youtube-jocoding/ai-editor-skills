#!/usr/bin/env python3
"""narration: script -> sentences -> N takes each with the cloned voice -> automatic scoring -> best take kept.

  python scripts/narrate.py SCRIPT.txt --out OUT [--provider minimax|elevenlabs|fish] [--takes 3]
                            [--glossary DIR] [--gap 0.35] [--para-gap 0.7] [--lang ko|ja]
                            [--ref-dir DIR] [--target-rate 5.0] [--asr auto|mlx|scribe|none]
  python scripts/narrate.py SCRIPT.txt --out OUT --regen s003,s011        # new takes for those sentences only, then rebuild
  python scripts/narrate.py SCRIPT.txt --out OUT --pick s003=2            # a human chose take 2 of s003, rebuild
  python scripts/narrate.py SCRIPT.txt --out OUT --dry-run                # show sentences / spoken text / controls, call nothing

Outputs in OUT:
  sentences/s001.wav ...     best take per sentence (edge silence trimmed, level matched)
  takes/s001.t1.wav ...      every take, for a human to audition
  narration.wav              all sentences joined with --gap (and --para-gap at blank lines)
  narration.cues.json        one cue per sentence with exact start/end in narration.wav (same cue shape as the subtitle track)
  flagged.json, flagged.txt  sentences whose best take still scores poorly, with the reason
  manifest.json              full state (texts, takes, scores, choices). Never contains keys or voice ids.
  status.json                progress, for a host that runs this in the background
Keys and voice ids come from environment variables, or from a key file (--env-file, default ~/.hermes/.env). See SKILL.md.
"""
from __future__ import annotations
import argparse, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import providers, scoring, textprep  # noqa: E402

DEFAULT_PROVIDER = "fish"             # see SKILL.md "기본 서비스"
TARGET_RATE = {"ko": 5.0, "ja": None}  # narrator's real story-narration pace in syllables/s (measured); ja needs --target-rate


def jdump(p: Path, obj):
    tmp = p.with_suffix(p.suffix + ".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8"); tmp.replace(p)


def status(out: Path, **kw):
    kw["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S"); jdump(out / "status.json", kw)


def resample(x: np.ndarray, sr: int, to: int) -> np.ndarray:
    if sr == to: return x
    try:
        from scipy.signal import resample_poly
        from math import gcd
        g = gcd(sr, to); return resample_poly(x, to // g, sr // g).astype(np.float32)
    except Exception:
        n = int(round(len(x) * to / sr)); return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


ENV_NAMES = ("ELEVENLABS_API_KEY", "MINIMAX_API_KEY", "MINIMAX_API_HOST", "FISH_AUDIO_API_KEY")


def load_env(env_file=None):
    """키 파일의 KEY=VALUE 줄을 환경 변수로 읽는다(위 이름과 AIEDITOR_ 로 시작하는 것만). 이미 있는 변수가 우선한다. 값은 출력하지 않는다.

    에이전트(Hermes 등)가 셸 도구로 실행하면 키가 환경 변수로 넘어오지 않으므로 Hermes의 키 파일(~/.hermes/.env)을 기본으로 본다.
    순서: --env-file, $AIEDITOR_ENV_FILE, $HERMES_ENV 또는 ~/.hermes/.env, 현재 폴더의 .env, 스킬 폴더의 .env
    """
    cands = [env_file, os.environ.get("AIEDITOR_ENV_FILE"), os.environ.get("HERMES_ENV") or "~/.hermes/.env",
             Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"]
    for c in cands:
        p = Path(c).expanduser() if c else None
        if not p or not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            v = v.strip().strip('"').strip("'")
            if k and v and k not in os.environ and (k in ENV_NAMES or k.startswith("AIEDITOR_")):
                os.environ[k] = v


def main():
    pre = argparse.ArgumentParser(add_help=False); pre.add_argument("--env-file", default=None)
    load_env(pre.parse_known_args()[0].env_file)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env-file", default=None, help="KEY=VALUE 키 파일. 생략하면 ~/.hermes/.env 등을 본다")
    ap.add_argument("script"); ap.add_argument("--out", required=True)
    ap.add_argument("--provider", default=os.environ.get("NARRATION_PROVIDER", DEFAULT_PROVIDER), choices=sorted(providers.PROVIDERS))
    ap.add_argument("--takes", type=int, default=3)
    own_gloss = Path(__file__).resolve().parent.parent / "glossary"   # 스킬 안의 발음 사전 폴더(readings.json). 환경 변수가 없으면 이것을 쓴다
    ap.add_argument("--glossary", default=os.environ.get("AIEDITOR_GLOSSARY_DIR") or (str(own_gloss) if own_gloss.is_dir() else None),
                    help="folder of glossary *.json (term + optional reading). default: $AIEDITOR_GLOSSARY_DIR, else the skill's glossary/ folder")
    ap.add_argument("--lang", default="ko", choices=["ko", "ja", "en"])
    ap.add_argument("--gap", type=float, default=0.35, help="silence between sentences in narration.wav (s)")
    ap.add_argument("--para-gap", type=float, default=0.7, help="silence at a blank line in the script (s)")
    ap.add_argument("--ref-dir", default=os.environ.get("AIEDITOR_NARRATION_REF_DIR"), help="real narrator wav clips for speaker similarity (optional)")
    ap.add_argument("--target-rate", type=float, default=None, help="narrator's real pace, syllables/s (default 5.0 for ko)")
    ap.add_argument("--asr", default="auto", choices=["auto", "mlx", "scribe", "none"])
    ap.add_argument("--flag-cer", type=float, default=0.05, help="flag a sentence when its best take's CER is above this")
    ap.add_argument("--flag-rate", type=float, default=0.25, help="flag when pace differs from the target by more than this fraction")
    ap.add_argument("--flag-score", type=float, default=0.70)
    ap.add_argument("--regen", default="", help="comma-separated sentence ids to regenerate")
    ap.add_argument("--pick", default="", help="force takes, e.g. s003=2,s010=1")
    ap.add_argument("--only", default="", help="limit a first run to these sentence ids (testing)")
    ap.add_argument("--min-chars", type=int, default=8, help="merge sentence fragments shorter than this into their neighbour")
    ap.add_argument("--workers", type=int, default=2, help="parallel synthesis requests")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    out = Path(a.out); (out / "takes").mkdir(parents=True, exist_ok=True); (out / "sentences").mkdir(exist_ok=True)
    target = a.target_rate if a.target_rate is not None else TARGET_RATE.get(a.lang)
    sents = textprep.parse_script(Path(a.script).read_text(encoding="utf-8"), a.min_chars)
    if not sents: raise SystemExit("no sentences found in the script")
    pron = textprep.Pron(a.glossary, a.lang)
    mpath = out / "manifest.json"; old = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {"sentences": {}}
    M = {"script": str(Path(a.script).resolve()), "lang": a.lang, "target_rate": target, "glossary_files": pron.files, "sentences": {}}
    for s in sents:
        spoken, used = pron.apply(s["text"])
        prev = old["sentences"].get(s["id"], {})
        keep = prev if prev.get("text") == s["text"] and prev.get("spoken") == spoken and prev.get("note") == s["note"] else {}
        if prev and not keep: print(f"[{s['id']}] text, reading or note changed since the last run: old takes are ignored")
        M["sentences"][s["id"]] = {**s, "spoken": spoken, "pron": used, "leftover": textprep.leftover_latin(spoken),
                                   "takes": keep.get("takes", {}), "chosen": keep.get("chosen"), "picked_by": keep.get("picked_by"), "regens": keep.get("regens", 0),
                                   "regen_from": keep.get("regen_from", 1)}
    ids = list(M["sentences"])
    for bad in [i for i in (a.regen + "," + a.only).split(",") if i and i not in M["sentences"]]:
        raise SystemExit(f"unknown sentence id {bad!r}; ids run from {ids[0]} to {ids[-1]}")

    if a.dry_run:
        for i in ids:
            s = M["sentences"][i]; c = providers.control_for(a.provider, s["note"])
            print(f"{i} L{s['line']} note={s['note']!r} -> {a.provider}: {c['control']!r}{'  (' + c['warning'] + ')' if c['warning'] else ''}\n     text  : {s['text']}\n     spoken: {s['spoken']}"
                  + (f"\n     glossary: {[(u['term'], u['reading']) for u in s['pron']]}" if s["pron"] else "") + (f"\n     no reading yet: {s['leftover']}" if s["leftover"] else ""))
        print(f"{len(ids)} sentences; glossary files: {pron.files or 'none'}"); return

    prov = providers.get(a.provider); M["provider"] = prov.describe()
    asr = scoring.ASR(a.asr, a.lang)
    spk = scoring.Speaker(a.ref_dir, out / ".cache")
    M["scoring"] = {"asr": asr.backend, "speaker_similarity": "ecapa" if spk.ok else f"off: {spk.why}", "speaker_ceiling": round(spk.ceiling, 3) if spk.ok else None}
    print(f"provider={a.provider} model={prov.model} takes={a.takes} asr={asr.backend} speaker_similarity={'on' if spk.ok else 'off (' + spk.why + ')'} target_rate={target}", flush=True)

    regen = [i for i in a.regen.split(",") if i]
    only = [i for i in a.only.split(",") if i]
    jobs = []                                   # (sid, take_no)
    for i in ids:
        s = M["sentences"][i]
        if only and i not in only and not s["takes"]: continue
        if i in regen:
            start = max([int(k) for k in s["takes"]] or [0]); s["regens"] += 1; s["regen_from"] = start + 1; s["picked_by"] = None
            jobs += [(i, start + k) for k in range(1, a.takes + 1)]
        else:
            jobs += [(i, k) for k in range(1, a.takes + 1) if str(k) not in s["takes"]]
    t0 = time.time(); done = 0
    status(out, state="synthesizing", done=0, total=len(jobs))

    def synth(job):
        sid, k = job; s = M["sentences"][sid]
        try:
            audio, ext, meta = prov.synth(s["spoken"], s["note"], take=k, lang=a.lang)
            x, sr = scoring.read_audio(audio)
            p = out / "takes" / f"{sid}.t{k}.wav"; sf.write(p, x, sr, subtype="PCM_16")
            return sid, k, {"file": f"takes/{p.name}", "control": meta.get("control"), "sent_text": meta.get("sent_text"), "provider": a.provider, "model": prov.model}, None
        except Exception as e:
            return sid, k, None, str(e)[:300]

    with ThreadPoolExecutor(max(1, a.workers)) as ex:
        for sid, k, take, err in ex.map(synth, jobs):
            done += 1
            if err: print(f"[{sid}.t{k}] synthesis failed: {err}", flush=True); M["sentences"][sid].setdefault("errors", []).append(err)
            else: M["sentences"][sid]["takes"][str(k)] = take
            if done % 5 == 0 or done == len(jobs):
                status(out, state="synthesizing", done=done, total=len(jobs)); jdump(mpath, M)
                print(f"  synthesized {done}/{len(jobs)} takes ({time.time() - t0:.0f}s)", flush=True)

    # ---- score every unscored take, choose the best
    todo = [(i, k) for i in ids for k, t in M["sentences"][i]["takes"].items() if "score" not in t]
    for n, (i, k) in enumerate(todo, 1):
        s = M["sentences"][i]; t = s["takes"][k]
        t.update(scoring.score_take(out / t["file"], s["text"], s["spoken"], a.lang, asr, spk, target, pron))
        if n % 5 == 0 or n == len(todo):
            status(out, state="scoring", done=n, total=len(todo)); jdump(mpath, M)
            print(f"  scored {n}/{len(todo)} takes", flush=True)
    picks = dict(p.split("=") for p in a.pick.split(",") if "=" in p)
    for i in ids:
        s = M["sentences"][i]
        if not s["takes"]: continue
        if i in picks:
            if picks[i].lstrip("t") not in s["takes"]: raise SystemExit(f"{i} has no take {picks[i]}; takes: {sorted(s['takes'])}")
            s["chosen"], s["picked_by"] = picks[i].lstrip("t"), "human"
        elif s.get("picked_by") != "human":
            pool = {k: t for k, t in s["takes"].items() if int(k) >= s.get("regen_from", 1)} or s["takes"]   # after --regen only the new takes compete
            s["chosen"] = max(pool, key=lambda k: (pool[k].get("score", 0), -int(k))); s["picked_by"] = "auto"

    # ---- flags
    flagged = []
    for i in ids:
        s = M["sentences"][i]; fl = []
        if not s["takes"]:
            if only and i not in only: continue
            fl.append("tts_failed")
        else:
            t = s["takes"][s["chosen"]]
            if t.get("silent"): fl.append("tts_silent")
            if t.get("cer") is not None and t["cer"] > a.flag_cer: fl.append("tts_cer_high")
            if target and t.get("rate") and abs(t["rate"] / target - 1) > a.flag_rate: fl.append("tts_rate_off")
            if t.get("sim") is not None and spk.ok and t["sim"] < spk.ceiling - 0.15: fl.append("tts_speaker_low")
            if t.get("score", 1) < a.flag_score and not fl: fl.append("tts_score_low")
            c = t.get("control") or {}
            if c.get("warning"): fl.append("note_inexact" if c.get("control") else "note_unmapped")
        if s["leftover"]: fl.append("no_reading")
        s["flags"] = fl
        listen = [f for f in fl if f.startswith("tts_")]
        if listen:
            t = s["takes"].get(s["chosen"] or "", {})
            flagged.append({"id": i, "line": s["line"], "text": s["text"], "flags": fl, "chosen_take": s.get("chosen"), "cer": t.get("cer"), "rate": t.get("rate"),
                            "sim": t.get("sim"), "score": t.get("score"), "heard": t.get("asr"), "takes": [v["file"] for v in s["takes"].values()]})

    # ---- best takes -> sentences/, joined file, cues
    have = [i for i in ids if M["sentences"][i]["takes"]]
    if not have: raise SystemExit("nothing was synthesized")
    clips = {}
    for i in have:
        t = M["sentences"][i]["takes"][M["sentences"][i]["chosen"]]
        x, sr = scoring.read_audio(out / t["file"]); clips[i] = (scoring.trim(x, sr), sr)
    SR = max(sr for _, sr in clips.values())
    level = float(np.median([scoring.speech_rms_db(x, sr) for x, sr in clips.values()]))        # match every sentence to the median speech level
    parts, cues, pos, prev_para = [], [], 0, None
    for n, i in enumerate(have):
        s = M["sentences"][i]; x, sr = clips[i]; x = resample(x, sr, SR)
        g = 10 ** ((level - scoring.speech_rms_db(x, SR)) / 20); g = min(g, 0.89 / (np.abs(x).max() + 1e-9)); x = (x * g).astype(np.float32)
        sf.write(out / "sentences" / f"{i}.wav", x, SR, subtype="PCM_16")
        if n:
            gap = int((a.para_gap if s["para"] != prev_para else a.gap) * SR); parts.append(np.zeros(gap, np.float32)); pos += gap
        prev_para = s["para"]
        t = s["takes"][s["chosen"]]; a0, b0 = scoring.speech_bounds(x, SR)
        # word times from the scoring ASR pass, shifted onto the joined clock (take time -> trimmed clip time -> narration time)
        shift = pos / SR - max(0.0, t.get("lead", 0.0) - 0.04)
        cue = {"id": f"n{n + 1:04d}", "start": round((pos + a0) / SR, 3), "end": round((pos + b0) / SR, 3), "speaker": "narration", "text": s["text"],
               "confidence": "low" if any(f.startswith("tts_") for f in s["flags"]) else ("medium" if s["flags"] else "high"), "flags": s["flags"],
               "candidates": {"tts_asr": t["asr"]} if t.get("asr") else {}, "script_ref": i,
               "clip": {"file": f"sentences/{i}.wav", "start": round(pos / SR, 3), "end": round((pos + len(x)) / SR, 3), "take": int(s["chosen"])}}
        if t.get("words"):
            clamp = lambda v: round(min(max(v + shift, cue["start"]), cue["end"]), 3)       # ASR word times are approximate; keep them inside the cue
            cue["words"] = [{"w": w["w"], "s": clamp(w["s"]), "e": clamp(w["e"])} for w in t["words"]]
            cue["words_source"] = "asr"
        cues.append(cue); parts.append(x); pos += len(x)
    sf.write(out / "narration.wav", np.concatenate(parts), SR, subtype="PCM_16")
    jdump(out / "narration.cues.json", cues); jdump(out / "flagged.json", flagged); jdump(mpath, M)
    (out / "flagged.txt").write_text("".join(
        f"{f['id']} (대본 {f['line']}행) {', '.join(f['flags'])} | 발음 오류율 {f['cer']} 속도 {f['rate']} 점수 {f['score']}\n  대본: {f['text']}\n  들린 말: {f['heard']}\n  후보: {' '.join(f['takes'])}\n"
        for f in flagged) or "표시된 문장이 없습니다.\n", encoding="utf-8")
    dur = pos / SR
    status(out, state="done", sentences=len(have), flagged=[f["id"] for f in flagged], duration=round(dur, 2), elapsed=round(time.time() - t0, 1))
    for i in have:
        s = M["sentences"][i]; t = s["takes"][s["chosen"]]
        print(f"{i} take {s['chosen']}/{len(s['takes'])} score {t.get('score')} cer {t.get('cer')} rate {t.get('rate')} sim {t.get('sim')} {' '.join(s['flags'])}")
    print(f"DONE {len(have)} sentences, {dur:.1f}s -> {out / 'narration.wav'}; flagged for listening: {[f['id'] for f in flagged] or 'none'}"
          + (f"; regenerate with: --regen {','.join(f['id'] for f in flagged)}" if flagged else ""), flush=True)


if __name__ == "__main__":
    main()
