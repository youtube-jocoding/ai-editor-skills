"""subtitle step 1: audio -> multi-ASR -> judge worklist.

  python scripts/transcribe.py <video_or_audio> --out <dir>
         [--work "작품 제목"]                finds or creates the work glossary and uses it (the normal way)
         [--terms-json terms.json]          names/terms the host collected; merged into that glossary first
         [--description desc.txt]           video description; merged into that glossary
         [--glossary-dir DIR]               glossary folder (default $AIEDITOR_GLOSSARY_DIR, else <skill>/glossary)
         [--glossary work.json|terms.txt]   explicit per-work glossary instead of --work
         [--channel-glossary _channel.json] channel-wide glossary (default: _channel.json in the glossary folder)
         [--no-glossary]                    run without any glossary
         [--script script.txt]
         [--start S --end E]        only this excerpt (cue times stay on the full-file clock)
         [--separate]               run local vocal separation first (Demucs)
         [--local-only]             ONLY local ASR (mlx-whisper, + Qwen3-ASR if installed); no upload
         [--scribe-model scribe_v3|scribe_v2] [--numbers-format digits|words]
         [--legs scribe,mai,whisper,qwen] [--language ko] [--env-file .env]

Writes into <dir>:
  audio/<stem>.wav                 16 kHz mono working audio (mix or vocals)
  asr/<stem>.<leg>.json            one cached file per ASR leg (re-runs are free)
  keyterms.txt                     canonical spellings sent to the recognisers that take key terms
  cues.skeleton.json               cue ids + timing + candidates (code only)
  judge_input.json                 cue ids + candidate texts, no timestamps (for the judging agent)

Next: the host agent writes <dir>/judge_output.json, then run scripts/finalize.py <dir>.
"""
from __future__ import annotations
import argparse, contextlib, importlib.util, os, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import CLOUD_LEGS, LOCAL_LEGS, extract_audio, load_env, load_glossary, load_leg, text_sha, write_json
import glossary as glib
import judge_prep
from separate import separate

LEG_SCRIPT = {"scribe": "scribe.py", "mai": "mai.py", "whisper": "whisper_mlx.py", "qwen": "qwen.py"}
LEG_ENV = {"scribe": "ELEVENLABS_API_KEY", "mai": "OPENROUTER_API_KEY"}
LEG_MODULE = {"whisper": "mlx_whisper", "qwen": "mlx_audio"}
KEYTERM_LEGS = ("scribe", "whisper", "qwen")      # MAI-Transcribe-2 takes no vocabulary hint


def run_leg(leg: str, wav: Path, out: Path, language: str, keyterms: Path | None, env_file: str | None,
            extra: list[str]) -> tuple[str, bool, str]:
    if out.exists():
        return leg, True, "cached"
    cmd = [sys.executable, str(HERE / "asr" / LEG_SCRIPT[leg]), str(wav), "-o", str(out), "--language", language]
    if keyterms and leg in KEYTERM_LEGS:
        cmd += ["--keyterms-file", str(keyterms)]
    if env_file and leg in CLOUD_LEGS:
        cmd += ["--env-file", env_file]
    cmd += extra
    t0 = time.time()
    # Cloud legs fail now and then on a dropped connection (seen 2026-11-12: Scribe, SSL EOF during the
    # upload of a 31-minute file; the retry took 36 s). Without a retry the run silently goes on with one
    # recogniser fewer, so a cloud leg gets two more tries. Local legs fail for reasons a retry won't fix.
    tries = 3 if leg in CLOUD_LEGS else 1
    err = ""
    for attempt in range(tries):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and out.exists():
            note = f"{time.time() - t0:.0f}s"
            return leg, True, note + (f" (retry {attempt})" if attempt else "")
        err = (r.stderr or r.stdout)[-400:].strip()
        if attempt + 1 < tries:
            time.sleep(5 * (attempt + 1))
    return leg, False, err


def load_glossaries(work: str | None, channel: str | None) -> tuple[list[str], list[dict], dict]:
    """-> (key terms, judge view, files). A .txt glossary is a plain list (no aliases, no auto-fix)."""
    files, objs, terms = {}, [], []
    for role, p in (("work", work), ("channel", channel)):
        if not p:
            continue
        if str(p).lower().endswith(".json"):
            g = glib.load(p); objs.append(g); files[role] = str(Path(p).resolve())
        else:
            terms += load_glossary(p); files[role + "_txt"] = str(Path(p).resolve())
    terms = glib.keyterms(*objs) + [t for t in terms if t not in glib.keyterms(*objs)]
    view = glib.judge_view(*objs) + [{"term": t} for t in terms if not any(v["term"] == t for v in glib.judge_view(*objs))
                                    and not any(t in v.get("short", []) for v in glib.judge_view(*objs))]
    return terms, view, files


def resolve_glossaries(a, notes: list[str]) -> None:
    """Make the glossary part of the one-shot run.

    --work "제목" finds the work glossary by title (or creates it), merges --terms-json / --description /
    --script into it, and picks up _channel.json from the same folder. Sets a.glossary and
    a.channel_glossary in place. An explicit --glossary still wins.
    """
    if a.no_glossary:
        a.glossary = a.channel_glossary = None
        notes.append("glossary: disabled (--no-glossary)")
        return
    gdir = Path(a.glossary_dir or os.environ.get("AIEDITOR_GLOSSARY_DIR") or HERE.parent / "glossary")
    if a.work and not a.glossary:
        path = None
        if gdir.is_dir():
            for p in sorted(gdir.glob("*.json")):
                if p.name.startswith("_"):
                    continue
                try:
                    g = glib.load(p)
                except Exception:
                    continue
                if glib.norm((g.get("title") or {}).get("ko") or "") == glib.norm(a.work):
                    path = p
                    break
        created = path is None
        slug = path.stem if path else glib.slugify(a.work)
        path = path or gdir / f"{slug}.json"
        if created or a.terms_json or a.description or a.script:
            ns = argparse.Namespace(title=a.work, slug=slug, out_dir=str(gdir), terms_json=a.terms_json,
                                    description=a.description, script=a.script, title_ja=None,
                                    title_ja_reading=None, title_ja_source=None, stop=None)
            with contextlib.redirect_stdout(sys.stderr):
                glib.cmd_build(ns)
        a.glossary = str(path)
        g = glib.load(path)
        names = [t for t in g["terms"] if t.get("type") != "title"]
        print(f"[glossary] {'created' if created else 'using'} {path} terms={len(g['terms'])}", file=sys.stderr)
        if not names:
            notes.append("glossary: 작품 용어집에 제목만 있습니다. 등장인물·배우·작중 용어를 --terms-json으로 넣으면 "
                         "고유명사 오류가 줄어듭니다 (SKILL.md 1단계)")
    elif (a.terms_json or a.description) and not a.work:
        notes.append("glossary: --terms-json/--description은 --work \"작품 제목\"과 함께 줄 때만 반영됩니다")
    if not a.channel_glossary and (gdir / "_channel.json").exists():
        a.channel_glossary = str(gdir / "_channel.json")
    if not a.glossary:
        notes.append("glossary: 작품 용어집 없이 실행했습니다. --work \"작품 제목\"을 주면 용어집을 만들어 함께 씁니다")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("media", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--work", default=None,
                    help="work title (film, drama, webtoon). Finds or creates <glossary-dir>/<slug>.json and uses it")
    ap.add_argument("--terms-json", default=None,
                    help="names and terms the host collected for this work; merged into the work glossary first")
    ap.add_argument("--description", default=None, help="video description text file; merged into the work glossary")
    ap.add_argument("--glossary-dir", default=None,
                    help="where work glossaries and _channel.json live (default: $AIEDITOR_GLOSSARY_DIR, else <skill>/glossary)")
    ap.add_argument("--no-glossary", action="store_true", help="run without any glossary")
    ap.add_argument("--glossary", default=None)
    ap.add_argument("--channel-glossary", default=None)
    ap.add_argument("--script", default=None)
    ap.add_argument("--start", type=float, default=None)
    ap.add_argument("--end", type=float, default=None)
    ap.add_argument("--separate", action="store_true")
    ap.add_argument("--local-only", action="store_true")
    ap.add_argument("--legs", default=None,
                    help="comma list; default: $AIEDITOR_SUBTITLE_LEGS (also read from --env-file) or scribe,mai,whisper,qwen")
    ap.add_argument("--scribe-model", default="scribe_v3", choices=["scribe_v3", "scribe_v2"])
    ap.add_argument("--numbers-format", default="digits", choices=["digits", "words"])
    ap.add_argument("--language", default="ko")
    ap.add_argument("--env-file", default=None)
    ap.add_argument("--max-chars", type=int, default=14)
    ap.add_argument("--max-dur", type=float, default=3.0)
    a = ap.parse_args()

    if not a.media.exists():
        sys.exit(f"not found: {a.media}")
    out = a.out; out.mkdir(parents=True, exist_ok=True)
    # A machine without the local recognisers installed (the shoot Mac mini) sets AIEDITOR_SUBTITLE_LEGS=scribe,mai
    # in its key file, so the default is read after that file is loaded.
    if a.env_file:
        load_env(a.env_file)
    legs_arg = a.legs or os.environ.get("AIEDITOR_SUBTITLE_LEGS") or "scribe,mai,whisper,qwen"
    legs = [l.strip() for l in legs_arg.split(",") if l.strip() in LEG_SCRIPT]
    notes = []
    if a.local_only:
        legs = [l for l in legs if l in LOCAL_LEGS]
        notes.append("local-only: cloud legs disabled, no audio leaves this machine")
    else:
        load_env(a.env_file)
        for l in list(legs):
            if l in LEG_ENV and not os.environ.get(LEG_ENV[l]):
                legs.remove(l); notes.append(f"{l}: skipped ({LEG_ENV[l]} not set)")
    for l in list(legs):
        if l in LEG_MODULE and importlib.util.find_spec(LEG_MODULE[l]) is None:
            legs.remove(l); notes.append(f"{l}: skipped (python module {LEG_MODULE[l]} not installed)")
    if not legs:
        sys.exit("no ASR leg can run: " + "; ".join(notes))

    # 1) working audio
    tag = "" if a.start is None and a.end is None else f".{int(a.start or 0)}-{int(a.end or 0)}"
    kind = "vocals" if a.separate else "mix"
    stem = f"{a.media.stem}{tag}.{kind}"
    wav = out / "audio" / f"{stem}.wav"
    t0 = time.time()
    if a.separate:
        separate(a.media, wav, a.start, a.end)
    else:
        extract_audio(a.media, wav, start=a.start, end=a.end)
    print(f"[audio] {wav.name} ({time.time() - t0:.0f}s)", file=sys.stderr)

    # 2) glossary -> key terms for the recognisers, authority list for the judge
    resolve_glossaries(a, notes)
    gl_terms, gl_view, gl_files = load_glossaries(a.glossary, a.channel_glossary)
    kt_path = None
    if gl_terms:
        kt_path = out / "keyterms.txt"
        kt_path.write_text("\n".join(gl_terms) + "\n")
    gtag = f".g{text_sha('|'.join(gl_terms))}" if gl_terms else ""

    # 3) ASR legs (cloud legs in parallel threads, local legs one after another)
    asr_dir = out / "asr"; asr_dir.mkdir(exist_ok=True)
    scribe_ext = "scribe" if a.scribe_model == "scribe_v2" else "scribe3" + ("" if a.numbers_format == "digits" else "w")
    paths = {l: asr_dir / f"{stem}{gtag if l in KEYTERM_LEGS else ''}.{scribe_ext if l == 'scribe' else l}.json"
             for l in legs}
    extra = {"scribe": ["--model", a.scribe_model] +
                       (["--numbers-format", a.numbers_format] if a.scribe_model == "scribe_v3" else [])}
    results = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(run_leg, l, wav, paths[l], a.language, kt_path, a.env_file, extra.get(l, []))
                for l in legs if l in CLOUD_LEGS]
        for l in legs:
            if l in LOCAL_LEGS:
                results[l] = run_leg(l, wav, paths[l], a.language, kt_path, None, [])
        for f in futs:
            r = f.result(); results[r[0]] = r
    loaded = {}
    for l in legs:
        _, ok, msg = results[l]
        print(f"[asr] {l}: {'ok' if ok else 'FAILED'} {msg}", file=sys.stderr)
        if ok:
            loaded[l] = load_leg(paths[l])
        else:
            notes.append(f"{l}: failed ({msg[:120]})")
    if not loaded:
        sys.exit("all ASR legs failed")

    # 4) judge worklist
    skeleton, judge = judge_prep.build(loaded, gl_terms, judge_prep.load_script(a.script),
                                       offset=a.start or 0.0, max_chars=a.max_chars, max_dur=a.max_dur)
    skeleton["source"] = str(a.media); skeleton["audio"] = str(wav)
    skeleton["mode"] = {"local_only": a.local_only, "separated": a.separate, "notes": notes,
                        "scribe_model": a.scribe_model if "scribe" in loaded else None,
                        "numbers_format": a.numbers_format if "scribe" in loaded and a.scribe_model == "scribe_v3" else None}
    skeleton["asr_files"] = {l: str(paths[l]) for l in loaded}
    skeleton["glossary_files"] = gl_files
    judge["glossary"] = gl_view
    write_json(out / "cues.skeleton.json", skeleton)
    write_json(out / "judge_input.json", judge)
    cs = skeleton["cues"]
    un = sum(1 for c in cs if "asr_disagree" not in c["hints"])
    print(f"spine={skeleton['spine']} legs={skeleton['legs']} cues={len(cs)} unanimous={un} keyterms={len(gl_terms)}")
    for n in notes:
        print(f"note: {n}")
    print(f"NEXT: judge {out / 'judge_input.json'} -> write {out / 'judge_output.json'} -> "
          f"python {HERE / 'finalize.py'} {out}")


if __name__ == "__main__":
    main()
