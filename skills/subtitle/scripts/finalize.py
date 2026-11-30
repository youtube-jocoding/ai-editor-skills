"""subtitle step 3: judge output + skeleton -> cues.json, SRT, flagged list.

  python scripts/finalize.py <dir> [--judge <dir>/judge_output.json] [--policy balanced]
                                   [--name <basename>] [--srt-mark]

The judge only supplied {id, text, confidence}. Everything about TIME is done here, by code:
each word of the chosen text is aligned (character-level) to the word timestamps of the timing
spine inside the same cue and inherits those timestamps; cue start/end = first/last word.

Flag policy (which cues a human should look at = confidence medium/low):
  judge     confidence exactly as the judge said
  balanced  judge confidence, but capped at medium when: only one ASR heard the cue, the spine
            missed it, the judge wrote text that matches no ASR candidate, fewer than half of
            the legs support the chosen text, or it differs from the supplied script   (default)
  strict    balanced + cap at medium for every cue with a number, a glossary term,
            any ASR disagreement, or low ASR confidence
After the judge, a glossary post-pass corrects near-misses of canonical terms (flag
`glossary_fix`, original kept in `_was`, timing untouched). Near-miss ("fuzzy") fixes are capped
at medium so a reviewer sees them; fixes from a listed alias keep their confidence.
Cues the judge did not return fall back to the spine text with a mechanical confidence.
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import norm, write_json
from judge_prep import opcodes
import glossary as glib

STYLE_TAIL = re.compile(r"(?<![.])[.,，]$")       # drop one trailing "." or "," (keeps "..", "?", "!")
RANK = {"low": 0, "medium": 1, "high": 2}
NAME = {v: k for k, v in RANK.items()}


def load_judge(path: Path) -> dict[str, dict]:
    """Judge output -> id -> {text, confidence, note}. Accepted formats:
      * JSON list / {"cues": [...]} of {"id", "text", "confidence"[, "note"]}
      * JSON-lines of the same objects
      * TSV lines: id<TAB>confidence<TAB>text[<TAB>note]   (confidence: high|medium|low or h|m|l)
    """
    if not path.exists():
        return {}
    raw = path.read_text().strip()
    items = []
    try:
        d = json.loads(raw)
        items = d["cues"] if isinstance(d, dict) else d
    except json.JSONDecodeError:
        for line in raw.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            if line.lstrip().startswith("{"):
                items.append(json.loads(line))
            else:
                parts = line.split("\t")
                if len(parts) >= 2:
                    items.append({"id": parts[0].strip(), "confidence": parts[1].strip(),
                                  "text": parts[2] if len(parts) > 2 else "",
                                  "note": parts[3] if len(parts) > 3 else ""})
    out = {}
    for it in items:
        conf = str(it.get("confidence", it.get("conf", "medium"))).lower()
        conf = {"h": "high", "m": "medium", "l": "low", "uncertain": "low"}.get(conf, conf)
        if conf not in RANK:
            conf = "medium"
        out[it["id"]] = {"text": (it.get("text") or "").strip(), "confidence": conf,
                         "note": it.get("note") or it.get("reasoning") or ""}
    return out


def time_words(text: str, ref: list[dict], alts: list[list[dict]], start: float, end: float) -> list[dict]:
    """Give every whitespace token of `text` a start/end taken from timed ASR words."""
    toks = text.split()
    if not toks:
        return []

    def char_times(words):
        chars, spans = [], []
        for w in words:
            n = norm(w["w"])
            if not n:
                continue
            step = (w["e"] - w["s"]) / len(n)
            for k, ch in enumerate(n):
                chars.append(ch)
                # exact word edges at the first/last character of each ASR word
                spans.append((w["s"] + k * step, w["s"] + (k + 1) * step))
        return "".join(chars), spans

    tok_chars, owner = [], []
    for i, t in enumerate(toks):
        n = norm(t)
        tok_chars.append(n); owner += [i] * len(n)
    tchars = "".join(tok_chars)
    got: list[list[float] | None] = [None] * len(toks)
    for words in [ref] + alts:
        if all(g is not None for g in got) or not words:
            continue
        rchars, spans = char_times(words)
        if not rchars or not tchars:
            continue
        for tag, i1, i2, j1, j2 in opcodes(rchars, tchars):
            if tag not in ("equal", "replace") or i2 == i1:
                continue
            for j in range(j1, j2):
                i = i1 + min(i2 - i1 - 1, (j - j1) * (i2 - i1) // max(1, j2 - j1))
                ti = owner[j]
                s, e = spans[i]
                if got[ti] is None:
                    got[ti] = [s, e, words is ref]
                elif got[ti][2] == (words is ref):
                    got[ti][0] = min(got[ti][0], s); got[ti][1] = max(got[ti][1], e)
    # interpolate tokens that matched nothing
    n = len(toks)
    for i in range(n):
        if got[i] is None:
            prev_e = next((got[k][1] for k in range(i - 1, -1, -1) if got[k] is not None), start)
            nxt = next((k for k in range(i + 1, n) if got[k] is not None), None)
            next_s = got[nxt][0] if nxt is not None else end
            span = max(0.0, next_s - prev_e)
            holes = (nxt if nxt is not None else n) - i
            got[i] = [prev_e, prev_e + span / max(1, holes), False]
    out, last = [], None
    for t, g in zip(toks, got):
        s = max(g[0], last if last is not None else g[0]); e = max(g[1], s)
        out.append({"w": t, "s": round(s, 3), "e": round(e, 3)}); last = e
    return out


def load_style_rules(path: Path | None) -> list[tuple[re.Pattern, str]]:
    """TSV: regex<TAB>replacement[<TAB>comment]. Deterministic channel-style spelling rules."""
    rules = []
    if path and Path(path).exists():
        for line in Path(path).read_text().splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 2:
                rules.append((re.compile(parts[0]), parts[1]))
    return rules


def apply_style(text: str, rules) -> str:
    for pat, rep in rules or []:
        text = pat.sub(rep, text)
    return text


def decide(sk: dict, j: dict | None, policy: str) -> tuple[str, str, list[str], str | None]:
    cand = sk["candidates"]
    ref_text = cand.get(sk["ref_leg"], "")
    flags = list(sk["hints"])
    asr_legs = [k for k in cand if k != "script"]
    if j is None:
        text = ref_text
        jc = None
        if "asr_disagree" not in flags and sk["n_legs"] >= 2 and "script" not in cand:
            conf = "high"                      # every leg agrees; judge accepted it by omission
        else:
            conf = "medium" if len(sk["agree"]) * 2 > sk["n_legs"] else "low"
            flags.append("not_judged")
    else:
        text, conf, jc = j["text"], j["confidence"], j["confidence"]
    text = STYLE_TAIL.sub("", text.strip())
    tn = norm(text)
    support = [k for k in asr_legs if norm(cand[k]) == tn]
    if tn and not support:
        flags.append("judge_edit")
    if "script" in cand and norm(cand["script"]) != tn:
        flags.append("script_mismatch")
    cap = 2
    if policy in ("balanced", "strict"):
        weak = {"single_source", "spine_missing", "judge_edit", "script_mismatch"} & set(flags)
        if weak or (sk["n_legs"] >= 3 and len(support) * 2 < sk["n_legs"]):
            cap = 1
            if "judge_edit" not in flags and not weak:
                flags.append("asr_split")
    if policy == "strict":
        if {"number", "proper_noun", "asr_disagree", "low_asr_conf"} & set(flags):
            cap = 1
    conf = NAME[min(RANK[conf], cap)]
    return text, conf, sorted(set(flags)), jc


def srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def render_srt(cues: list[dict], mark: bool = False) -> str:
    out = []
    for i, c in enumerate(cues, 1):
        text = c["text"]
        if mark and c["confidence"] != "high":
            text = ("[??] " if c["confidence"] == "low" else "[?] ") + text
        out.append(f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{text}\n")
    return "\n".join(out)


def finalize(skeleton: dict, judge: dict[str, dict], policy: str = "balanced",
             style_rules=None, glossaries=None, fuzzy: bool = True) -> tuple[list[dict], list[dict]]:
    cues, dropped = [], []
    for sk in skeleton["cues"]:
        text, conf, flags, jc = decide(sk, judge.get(sk["id"]), policy)
        styled = apply_style(text, style_rules)
        if styled != text:
            text = styled; flags = sorted(set(flags) | {"style_rule"})
        if not norm(text):
            dropped.append({"id": sk["id"], "start": sk["start"], "end": sk["end"],
                            "candidates": sk["candidates"], "reason": "judge returned empty text"})
            continue
        words = time_words(text, sk["ref_words"], list(sk.get("alt_words", {}).values()),
                           sk["start"], sk["end"])
        cue = {"id": sk["id"], "start": words[0]["s"], "end": max(words[-1]["e"], words[0]["s"] + 0.2),
               "speaker": sk["speaker"], "text": text, "confidence": conf, "flags": flags,
               "candidates": sk["candidates"], "script_ref": sk.get("script_ref"), "words": words}
        if jc is not None:
            cue["judge_confidence"] = jc
        if judge.get(sk["id"], {}).get("note"):
            cue["judge_note"] = judge[sk["id"]]["note"]
        cues.append(cue)
    cues.sort(key=lambda c: (c["start"], c["end"]))
    # glossary post-pass: near-misses of canonical terms -> canonical spelling.
    # Text only: `words[].s/e` and the cue times are left exactly as they are.
    fix_report = []
    if glossaries:
        fix_report = glib.fix_cues(cues, *glossaries, fuzzy=fuzzy)
        if policy != "judge":
            hit = {r["id"] for r in fix_report if r["rule"] == "fuzzy"}
            for c in cues:                         # a guessed replacement must be looked at
                if c["id"] in hit and c["confidence"] == "high":
                    c["confidence"] = "medium"
    finalize.last_fix_report = fix_report
    for a, b in zip(cues, cues[1:]):               # no overlaps: time is owned by code
        if a["end"] > b["start"]:
            a["end"] = max(a["start"] + 0.05, b["start"])
            for w in a["words"]:
                w["e"] = min(w["e"], a["end"]); w["s"] = min(w["s"], w["e"])
    for c in cues:
        c["start"] = round(c["start"], 3); c["end"] = round(c["end"], 3)
    return cues, dropped


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", type=Path)
    ap.add_argument("--judge", type=Path, default=None)
    ap.add_argument("--policy", choices=["judge", "balanced", "strict"], default="balanced")
    ap.add_argument("--name", default=None, help="output basename (default: source file stem)")
    ap.add_argument("--style-rules", type=Path, default=Path(__file__).resolve().parent.parent / "assets" / "style_rules.tsv",
                    help="TSV of regex -> replacement spelling rules (default: assets/style_rules.tsv)")
    ap.add_argument("--no-style-rules", action="store_true")
    ap.add_argument("--glossary", default=None, help="per-work glossary JSON (default: the one used by transcribe.py)")
    ap.add_argument("--channel-glossary", default=None)
    ap.add_argument("--no-glossary-fix", action="store_true", help="skip the automatic term correction")
    ap.add_argument("--no-fuzzy", action="store_true", help="glossary fix: listed aliases only, no near-miss matching")
    ap.add_argument("--srt-mark", action="store_true", help="prefix flagged cues with [?] / [??] in the SRT")
    a = ap.parse_args()
    skeleton = json.loads((a.dir / "cues.skeleton.json").read_text())
    jpath = a.judge or next((p for p in (a.dir / "judge_output.json", a.dir / "judge_output.tsv") if p.exists()),
                            a.dir / "judge_output.json")
    judge = load_judge(jpath)
    if not judge:
        print(f"warning: no judge output at {jpath}; using mechanical fallback for every cue", file=sys.stderr)
    rules = [] if a.no_style_rules else load_style_rules(a.style_rules)
    gls = []
    if not a.no_glossary_fix:
        files = dict(skeleton.get("glossary_files") or {})
        if a.glossary:
            files["work"] = a.glossary
        if a.channel_glossary:
            files["channel"] = a.channel_glossary
        gls = [glib.load(p) for k, p in files.items() if k in ("work", "channel") and Path(p).exists()]
    cues, dropped = finalize(skeleton, judge, a.policy, rules, gls, fuzzy=not a.no_fuzzy)
    fix_report = finalize.last_fix_report
    name = a.name or Path(skeleton.get("source", "output")).stem
    meta = {"source": skeleton.get("source"), "spine": skeleton["spine"], "legs": skeleton["legs"],
            "mode": skeleton.get("mode"), "policy": a.policy, "offset": skeleton.get("offset", 0),
            "judged": sum(1 for c in cues if "not_judged" not in c["flags"]), "dropped": dropped}
    write_json(a.dir / f"{name}.cues.json", {"meta": meta, "cues": cues})
    (a.dir / f"{name}.srt").write_text(render_srt(cues, a.srt_mark))
    flagged = [{k: c[k] for k in ("id", "start", "end", "speaker", "text", "confidence", "flags", "candidates")} | ({"_was": c["_was"]} if "_was" in c else {})
               for c in cues if c["confidence"] != "high"]
    write_json(a.dir / f"{name}.flagged.json", flagged)
    lines = ["id\tstart\tend\tconfidence\tflags\ttext\tcandidates"]
    for c in flagged:
        cand = " | ".join(f"{k}: {v}" for k, v in c["candidates"].items())
        lines.append(f"{c['id']}\t{srt_time(c['start'])}\t{srt_time(c['end'])}\t{c['confidence']}\t"
                     f"{','.join(c['flags'])}\t{c['text']}\t{cand}")
    (a.dir / f"{name}.flagged.tsv").write_text("\n".join(lines) + "\n")
    if gls:
        glib.print_report(fix_report)
        rows = ["id\tstart\trule\tdist\tfrom\tto\ttext_before\ttext_after"]
        rows += [f"{r['id']}\t{r['start']}\t{r['rule']}\t{r['dist']}\t{r['from']}\t{r['to']}\t{r['text_before']}\t{r['text_after']}"
                 for r in fix_report]
        (a.dir / f"{name}.glossary_fixes.tsv").write_text("\n".join(rows) + "\n")
    n = len(cues)
    print(f"cues={n} flagged={len(flagged)} ({100 * len(flagged) / max(1, n):.0f}%) "
          f"low={sum(1 for c in cues if c['confidence'] == 'low')} dropped={len(dropped)}")
    print(f"wrote {a.dir / (name + '.cues.json')}, .srt, .flagged.json, .flagged.tsv")


if __name__ == "__main__":
    main()
