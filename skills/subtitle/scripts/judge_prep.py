"""Build the judge worklist from the ASR legs.

Text and time are separated here:
  * cues.skeleton.json  - cue ids WITH timing, reference words, candidates, mechanical signals
                          (only code reads this)
  * judge_input.json    - cue ids + candidate texts + hints, NO timestamps
                          (this is all the judging agent sees)

Cues are cut on the timing spine (most accurate timed leg available: scribe > mai > whisper).
Every other leg is attached to the spine by CONTENT alignment (character-level edit alignment),
not by its own clock, so a leg with drifting or missing timestamps still lands in the right cue.
Speech that the spine missed but another timed leg heard becomes an extra "gap cue".

Normally called by transcribe.py. Stand-alone use rebuilds the worklist of an existing run
without re-running ASR (e.g. to add a script or change the cue length):
  python judge_prep.py OUT [--glossary g.txt] [--script script.txt] [--max-chars 14] [--max-dur 3.0]
"""
from __future__ import annotations
import argparse, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import SPINE_ORDER, load_glossary, load_leg, norm, write_json

try:
    from rapidfuzz.distance import Levenshtein

    def opcodes(a: str, b: str):
        return [(o.tag, o.src_start, o.src_end, o.dest_start, o.dest_end)
                for o in Levenshtein.opcodes(a, b)]
except Exception:  # pragma: no cover - pure-python fallback
    import difflib

    def opcodes(a: str, b: str):
        return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()

LEG_ORDER = ("scribe", "mai", "whisper", "qwen")
SENT_END = re.compile(r"[.?!…]+[\"')\]]?$")
NUM_RE = re.compile(r"\d|(?<![가-힣])[일이삼사오육칠팔구십백천]+(?:만|억|조)\s?(?:원|명|달러|관객)")


# ------------------------------------------------------------------ cue cutting
def cut_cues(words: list[dict], max_chars: int, max_dur: float, hard_gap: float) -> list[list[int]]:
    """Group spine word indexes into cues.
    Hard breaks: sentence punctuation, pause >= hard_gap, speaker change.
    Overflow (too many characters / too long): split at the most natural inner boundary =
    the longest inter-word pause, with a bonus after a comma and for balanced halves."""
    runs, cur = [], []
    for i, w in enumerate(words):
        prev = words[i - 1] if i else None
        if cur and prev is not None:
            gap = w["start"] - prev["end"]
            spk_change = (w.get("speaker") is not None and prev.get("speaker") is not None
                          and w["speaker"] != prev["speaker"])
            if gap >= hard_gap or spk_change or SENT_END.search(prev["text"]):
                runs.append(cur); cur = []
        cur.append(i)
    if cur:
        runs.append(cur)

    def chars(ix):
        return sum(len(norm(words[i]["text"])) for i in ix)

    def split(ix: list[int]) -> list[list[int]]:
        if len(ix) < 2 or (chars(ix) <= max_chars and words[ix[-1]]["end"] - words[ix[0]]["start"] <= max_dur):
            return [ix]
        total = chars(ix)
        best, best_score = 1, -1e9
        for k in range(1, len(ix)):
            prev, nxt = words[ix[k - 1]], words[ix[k]]
            gap = max(0.0, nxt["start"] - prev["end"])
            left = chars(ix[:k])
            balance = 1.0 - abs(left - total / 2) / (total / 2 + 1e-6)
            score = gap * 4.0 + (0.5 if prev["text"].rstrip().endswith((",", "，")) else 0.0) + 0.35 * balance
            if score > best_score:
                best, best_score = k, score
        return split(ix[:best]) + split(ix[best:])

    cues = []
    for r in runs:
        cues += split(r)
    return cues


# ------------------------------------------------------------------ content alignment
def char_stream(words: list[dict]) -> tuple[str, list[int]]:
    s, owner = [], []
    for i, w in enumerate(words):
        n = norm(w["text"])
        s.append(n); owner += [i] * len(n)
    return "".join(s), owner


def align_to_spine(spine_chars: str, spine_owner_cue: list[int], leg_words: list[dict]) -> list[dict]:
    """For each leg word decide which spine cue it belongs to (by aligned characters).
    Returns [{cue: int|None, anchor: int, matched: int}] parallel to leg_words."""
    leg_chars, leg_owner = char_stream(leg_words)
    info = [{"votes": {}, "anchor": None, "matched": 0} for _ in leg_words]
    n_sp = len(spine_chars)
    for tag, i1, i2, j1, j2 in opcodes(spine_chars, leg_chars):
        if tag == "delete":
            continue
        for j in range(j1, j2):
            wi = leg_owner[j]
            if tag == "insert" or i2 == i1:
                pos = min(max(i1 - 1, 0), n_sp - 1) if n_sp else None
                if info[wi]["anchor"] is None:
                    info[wi]["anchor"] = pos
                continue
            # equal / replace: proportional mapping inside the block
            i = i1 + min(i2 - i1 - 1, (j - j1) * (i2 - i1) // max(1, j2 - j1))
            c = spine_owner_cue[i]
            info[wi]["votes"][c] = info[wi]["votes"].get(c, 0) + (2 if tag == "equal" else 1)
            info[wi]["matched"] += 1 if tag == "equal" else 0
            if info[wi]["anchor"] is None:
                info[wi]["anchor"] = i
    out = []
    for inf in info:
        cue = max(inf["votes"], key=inf["votes"].get) if inf["votes"] else None
        out.append({"cue": cue, "anchor": inf["anchor"], "matched": inf["matched"]})
    return out


# ------------------------------------------------------------------ script (optional)
def load_script(path: str | None) -> list[dict]:
    """Plain-text script -> sentences [{ref:'S001', text}] (one per line or sentence)."""
    if not path:
        return []
    raw = Path(path).read_text()
    sents = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        for s in re.split(r"(?<=[.?!…])\s+", line):
            s = s.strip()
            if norm(s):
                sents.append(s)
    return [{"ref": f"S{i + 1:03d}", "text": s} for i, s in enumerate(sents)]


# ------------------------------------------------------------------ main build
def build(legs: dict[str, dict], glossary: list[str], script: list[dict], *, offset: float = 0.0,
          max_chars: int = 14, max_dur: float = 3.0, hard_gap: float = 0.35) -> tuple[dict, dict]:
    timed = [k for k in SPINE_ORDER if k in legs and legs[k]["words"] and legs[k].get("timed", True)]
    if not timed:
        raise SystemExit("no timed ASR leg available (need scribe, mai or whisper)")
    spine_name = timed[0]
    spine = legs[spine_name]["words"]
    groups = cut_cues(spine, max_chars, max_dur, hard_gap)
    word_cue = {}
    for ci, g in enumerate(groups):
        for wi in g:
            word_cue[wi] = ci
    sp_chars, sp_owner = char_stream(spine)
    sp_owner_cue = [word_cue[w] for w in sp_owner]

    cues = []
    for ci, g in enumerate(groups):
        ws = [spine[i] for i in g]
        cues.append({"kind": "spine", "start": ws[0]["start"], "end": ws[-1]["end"],
                     "cand_words": {spine_name: ws}, "ref_leg": spine_name})

    # attach the other legs by content; collect words that fall into spine silences
    gap_words: list[dict] = []
    for name in LEG_ORDER:
        if name == spine_name or name not in legs or not legs[name]["words"]:
            continue
        lw = legs[name]["words"]
        is_timed = legs[name].get("timed", True)
        al = align_to_spine(sp_chars, sp_owner_cue, lw)
        last_cue = 0
        for w, a in zip(lw, al):
            cue = a["cue"]
            if cue is None:
                # unmatched: does a timed leg hear something where the spine is silent?
                if is_timed:
                    mid = (w["start"] + w["end"]) / 2
                    near = min((max(c["start"] - mid, mid - c["end"], 0.0) for c in cues[max(0, last_cue - 3): last_cue + 6]),
                               default=9.9)
                    if near > 0.3:
                        gap_words.append({**w, "leg": name})
                        continue
                cue = sp_owner_cue[a["anchor"]] if a["anchor"] is not None else last_cue
            last_cue = cue
            cues[cue]["cand_words"].setdefault(name, []).append(w)

    # gap cues: cluster gap words by time
    gap_words.sort(key=lambda w: w["start"])
    clusters, cur = [], []
    for w in gap_words:
        if cur and w["start"] - max(x["end"] for x in cur) > 0.6:
            clusters.append(cur); cur = []
        cur.append(w)
    if cur:
        clusters.append(cur)
    for cl in clusters:
        by_leg: dict[str, list[dict]] = {}
        for w in cl:
            by_leg.setdefault(w["leg"], []).append(w)
        best = max(by_leg, key=lambda k: (len("".join(norm(x["text"]) for x in by_leg[k])), -LEG_ORDER.index(k)))
        if len("".join(norm(x["text"]) for x in by_leg[best])) < 2:
            continue
        # split long gap runs with the same cue cutter
        ref = by_leg[best]
        for g in cut_cues(ref, max_chars, max_dur, hard_gap):
            ws = [ref[i] for i in g]
            s, e = ws[0]["start"], ws[-1]["end"]
            cw = {best: ws}
            for k, lst in by_leg.items():
                if k != best:
                    sub = [x for x in lst if s - 0.25 <= (x["start"] + x["end"]) / 2 <= e + 0.25]
                    if sub:
                        cw[k] = sub
            cues.append({"kind": "gap", "start": s, "end": e, "cand_words": cw, "ref_leg": best})
    cues.sort(key=lambda c: (c["start"], c["end"]))

    # narrator = dominant diarised speaker of the spine (if the spine has speaker ids)
    spk_count: dict = {}
    for w in spine:
        if w.get("speaker") is not None:
            spk_count[w["speaker"]] = spk_count.get(w["speaker"], 0) + len(norm(w["text"]))
    narrator = max(spk_count, key=spk_count.get) if spk_count else None

    # optional script column (text-only leg aligned by content)
    script_by_cue: dict[int, list[tuple[str, str]]] = {}
    if script:
        sw = []
        for s in script:
            for tok in s["text"].split():
                sw.append({"text": tok, "start": 0.0, "end": 0.0, "ref": s["ref"]})
        idx_of = {id(c): i for i, c in enumerate(cues)}
        spine_cues = [c for c in cues if c["kind"] == "spine"]   # same order as groups
        al = align_to_spine(sp_chars, sp_owner_cue, sw)
        ok = [a["cue"] is not None and a["matched"] > 0 for a in al]
        for i, a in enumerate(al):          # keep a mis-heard script word if its neighbours are anchored
            if ok[i] or a["cue"] is None:
                continue
            near = [k for k in (i - 2, i - 1, i + 1, i + 2) if 0 <= k < len(al) and al[k]["matched"] > 0
                    and abs(al[k]["cue"] - a["cue"]) <= 1]
            if any(k < i for k in near) and any(k > i for k in near):
                ok[i] = True
        # known limit: a short script word at a narration/dialogue boundary can land one cue off
        for w, a, keep in zip(sw, al, ok):
            if not keep:
                continue
            script_by_cue.setdefault(idx_of[id(spine_cues[a["cue"]])], []).append((w["text"], w["ref"]))

    gl_norm = [(t, norm(t)) for t in glossary if len(norm(t)) >= 2]
    skeleton_cues, judge_cues = [], []
    for i, c in enumerate(cues):
        cid = f"c{i + 1:04d}"
        cand = {k: " ".join(w["text"] for w in v).strip() for k, v in c["cand_words"].items()}
        cand = {k: cand[k] for k in LEG_ORDER if cand.get(k)}
        ref_words = c["cand_words"][c["ref_leg"]]
        n = {k: norm(v) for k, v in cand.items()}
        ref_n = n[c["ref_leg"]]
        present = [k for k in LEG_ORDER if k in legs and legs[k]["words"]]
        agree = [k for k in present if n.get(k, "") == ref_n]
        hints = []
        if c["kind"] == "gap":
            hints.append("spine_missing")
        if len(cand) == 1 and len(present) > 1:
            hints.append("single_source")
        if len(agree) < len(present):
            hints.append("asr_disagree")
        joined = " ".join(cand.values())
        if NUM_RE.search(joined):
            hints.append("number")
        allc = "".join(n.values())
        if any(g in allc for _, g in gl_norm):
            hints.append("proper_noun")
        lps = [w["logprob"] for w in ref_words if w.get("logprob") is not None]
        prs = [w["prob"] for w in ref_words if w.get("prob") is not None]
        if (lps and min(lps) < -0.7) or (prs and min(prs) < 0.45):
            hints.append("low_asr_conf")
        spks = [w.get("speaker") for w in ref_words if w.get("speaker") is not None]
        if spks and narrator is not None:
            dom = max(set(spks), key=spks.count)
            speaker = "narration" if dom == narrator else "dialogue"
        else:
            speaker = "unknown"
        sk = {"id": cid, "kind": c["kind"], "start": round(c["start"] + offset, 3),
              "end": round(c["end"] + offset, 3), "speaker": speaker, "ref_leg": c["ref_leg"],
              "candidates": cand, "agree": agree, "n_legs": len(present), "hints": hints,
              "ref_words": [{"w": w["text"], "s": round(w["start"] + offset, 3),
                             "e": round(w["end"] + offset, 3)} for w in ref_words],
              "alt_words": {k: [{"w": w["text"], "s": round(w["start"] + offset, 3),
                                 "e": round(w["end"] + offset, 3)} for w in v]
                            for k, v in c["cand_words"].items()
                            if k != c["ref_leg"] and legs[k].get("timed", True)}}
        j = {"id": cid}
        if i in script_by_cue:
            sk["candidates"]["script"] = " ".join(t for t, _ in script_by_cue[i])
            refs = [r for _, r in script_by_cue[i]]
            sk["script_ref"] = max(set(refs), key=refs.count)
        if len(set(n.values())) == 1 and len(cand) == len(present) and "script" not in sk["candidates"]:
            j["all"] = cand[c["ref_leg"]]           # every leg agrees (after normalisation)
        else:
            j["cand"] = dict(sk["candidates"])
        extra = [h for h in hints if h != "asr_disagree"]
        if extra:
            j["hint"] = extra
        if speaker != "unknown":
            j["spk"] = "N" if speaker == "narration" else "D"
        skeleton_cues.append(sk); judge_cues.append(j)

    skeleton = {"spine": spine_name, "legs": [k for k in LEG_ORDER if k in legs and legs[k]["words"]],
                "offset": offset, "params": {"max_chars": max_chars, "max_dur": max_dur, "hard_gap": hard_gap},
                "glossary": glossary, "has_script": bool(script), "cues": skeleton_cues}
    judge = {"task": "For each cue choose the text that was actually spoken. See references/judge.md.",
             "legs": skeleton["legs"], "spine": spine_name, "glossary": glossary,
             "output_format": [{"id": "c0001", "text": "…", "confidence": "high|medium|low"}],
             "cues": judge_cues}
    return skeleton, judge


def main():
    """Rebuild the worklist of an existing run (ASR is not re-run):
         python judge_prep.py OUT [--glossary g.txt] [--script s.txt] [--max-chars 14] [--max-dur 3.0]"""
    import json
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("out", type=Path, help="directory created by transcribe.py")
    ap.add_argument("--glossary", default=None)
    ap.add_argument("--script", default=None)
    ap.add_argument("--max-chars", type=int, default=14)
    ap.add_argument("--max-dur", type=float, default=3.0)
    ap.add_argument("--hard-gap", type=float, default=0.35)
    ap.add_argument("--write-to", type=Path, default=None, help="write here instead of OUT")
    a = ap.parse_args()
    old = json.loads((a.out / "cues.skeleton.json").read_text())
    legs = {k: load_leg(Path(p)) for k, p in old["asr_files"].items() if Path(p).exists()}
    gl = load_glossary(a.glossary) if a.glossary else old.get("glossary", [])
    skeleton, judge = build(legs, gl, load_script(a.script), offset=old.get("offset", 0.0),
                            max_chars=a.max_chars, max_dur=a.max_dur, hard_gap=a.hard_gap)
    for k in ("source", "audio", "mode", "asr_files", "glossary_files"):
        skeleton[k] = old.get(k)
    old_judge = (a.out / "judge_input.json")
    if old_judge.exists() and not a.glossary:
        judge["glossary"] = json.loads(old_judge.read_text()).get("glossary", judge["glossary"])
    dst = a.write_to or a.out
    write_json(dst / "cues.skeleton.json", skeleton)
    write_json(dst / "judge_input.json", judge)
    cs = skeleton["cues"]
    un = sum(1 for c in cs if "asr_disagree" not in c["hints"])
    print(f"spine={skeleton['spine']} legs={skeleton['legs']} cues={len(cs)} "
          f"(gap={sum(1 for c in cs if c['kind'] == 'gap')}) unanimous={un} ({100 * un / max(1, len(cs)):.0f}%)")
    print(f"wrote {dst / 'judge_input.json'}  <- judge this (ids + text only)")


if __name__ == "__main__":
    main()
