#!/usr/bin/env python3
"""Re-cut word-timestamped speech into short Shorts-style subtitle lines.

Break positions come from rules (dynamic programming over a cost built from
line length, pauses, punctuation and Korean endings). A host LLM may override
them, but only by word INDEX: it never sees or returns a timestamp. Every
start/end below is computed from the word timestamps in code.

    python subs.py words.json -o lines.json --srt out.srt
    python subs.py words.json --list                  # numbered words for an LLM
    python subs.py words.json -o lines.json --overrides overrides.json

overrides.json (all keys optional, indices refer to words.json "i"):
    {"breaks": [0, 3, 5, 9],      # word indices that START a new subtitle
     "emphasis": [10, {"word": 43, "chars": 2, "scale": 1.35}],
                                  # keyword of an emphasis-style line. A bare index means "this word
                                  # minus its particle"; "chars" = how many leading characters are the
                                  # keyword; "scale" = keyword size relative to the rest of the line
     "drop": [8, 9],              # words NOT drawn (deletions only; nothing is rewritten and the
                                  # subtitle keeps the timing of all its words)
     "newlines": [7],             # word indices that start the 2nd line inside a subtitle
     "narrator": "speaker_0"}     # which diarised speaker is the narrator
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from common import load_style, srt_time

SENT_END = re.compile(r"[.?!…]+[\"'”’)\]]*$")
COMMA_END = re.compile(r"[,，、;:]$")
PUNCT = re.compile(r"[\s.,!?…~\"'“”‘’()\[\]<>《》≪≫·:;\-]+")

CONNECTIVE = ("는데", "은데", "지만", "니까", "면서", "다가", "려고", "도록", "어서", "아서", "해서",
              "라서", "으며", "더니", "길래", "자마자", "다면", "라면", "거나", "든지")
PARTICLE2 = ("에서", "에게", "으로", "까지", "부터", "처럼", "보다", "한테", "이나", "라고", "하고",
             "이랑", "에는", "에도", "께서", "마다", "조차", "밖에")
PARTICLE1 = "은는이가을를도만에로와과께"
BOUND_NOUN_HEAD = "것수때줄뿐적듯데바채건걸거게"
AUX_HEAD = ("있", "없", "않", "못", "싶", "버렸", "버리", "놨", "놓", "줬", "주", "봤", "보", "했", "하",
            "됐", "되", "같", "말", "갔", "가", "왔", "오")


def core(w: str) -> str:
    return PUNCT.sub("", w)


def display_word(w: str) -> str:
    """Text as drawn: the channel drops sentence periods and commas but keeps '..', '?', '!'."""
    if w.endswith("..") or w.endswith("…"):
        return w
    return w.rstrip(".,") or w


def clen(w: str) -> int:
    return len(core(w))


JOSA = sorted(["이라고요", "라고요", "이라고", "라고", "으로써", "으로서", "에게서", "한테서", "에서는", "에서도",
               "으로는", "이라는", "이란", "라는", "에서", "에게", "한테", "으로", "까지", "부터", "처럼", "보다",
               "이나", "이랑", "하고", "마저", "조차", "밖에", "에는", "에도", "이에요", "예요", "입니다", "이다",
               "인데", "이죠", "이야", "인", "은", "는", "이", "가", "을", "를", "의", "도", "만", "에", "로", "와", "과",
               "랑", "요", "죠", "야"], key=len, reverse=True)
TITLE_STOP = {"가장", "이유", "진짜", "정말", "너무", "그냥", "시작부터", "자체가", "하면", "벌어지는", "되는",
              "있는", "없는", "이런", "저런", "그런", "어떤", "모든", "때문에", "대한민국에서"}


def split_stem(text: str) -> int:
    """How many leading characters of a word are its stem (word minus a trailing particle)."""
    body = text.rstrip(".,!?…~\"'")
    for j in JOSA:
        if body.endswith(j) and len(body) - len(j) >= 2:
            return len(body) - len(j)
    return len(body)


def keywords_from_title(tokens: list[tuple[str, bool]], glossary: list[str] | None = None) -> list[str]:
    """tokens: [(word, is_coloured)] from the title. Coloured words win; glossary terms are added."""
    marked = [t for t, c in tokens if c]
    pool = marked or [t for t, _c in tokens]
    out = []
    for t in pool + list(glossary or []):
        c = core(t)
        stem = c[: split_stem(c)]
        if len(stem) >= 2 and stem not in TITLE_STOP and c not in TITLE_STOP and stem not in out:
            out.append(stem)
    return sorted(out, key=len, reverse=True)


def rule_emphasis(chunks: list[dict], words: list[dict], keywords: list[str], cfg: dict) -> None:
    """Default choice of emphasis lines: a subtitle whose word starts with a title/glossary keyword."""
    if not keywords:
        return
    budget = int(cfg.get("max_ratio", 0.3) * len(chunks))
    used: Counter = Counter()
    for ch in chunks:
        if budget <= 0:
            break
        for ids in ch["line_words"]:
            for i in ids:
                c = core(words[i]["w"])
                kw = next((k for k in keywords if c.startswith(k) and used[k] < cfg.get("max_per_keyword", 2)), None)
                if kw:
                    ch["emphasis"] = [{"word": i, "chars": len(kw)}]
                    used[kw] += 1
                    budget -= 1
                    break
            if ch.get("emphasis"):
                break


# ---------------------------------------------------------------------------
# Break scoring
# ---------------------------------------------------------------------------

def is_hard_break(a: dict, b: dict, cfg: dict) -> bool:
    if b["s"] - a["e"] >= cfg["hard_gap"]:
        return True
    if (a.get("speaker") or "") != (b.get("speaker") or ""):
        return True
    if a.get("cue_end"):
        return True
    return bool(SENT_END.search(a["w"]))


def break_cost(a: dict, b: dict, cfg: dict | None = None) -> float:
    """Negative = good place to break between word a and the following word b."""
    cfg = cfg or {}
    ca, cb = core(a["w"]), core(b["w"])
    ling = 0.0
    if COMMA_END.search(a["w"]) or a["w"].endswith(".."):
        ling -= 3.0
    if ca.endswith(CONNECTIVE):
        ling -= 2.5
    elif ca.endswith(PARTICLE2):
        ling -= 1.2
    elif ca.endswith(("고", "며", "면", "서")) and len(ca) >= 2:
        ling -= 1.8  # clause-final connective
    elif ca[-1:] and ca[-1] in PARTICLE1 and len(ca) >= 2:
        ling -= 0.6
    if ca.endswith("의") and len(ca) >= 2:
        ling += 4.0  # possessive belongs with its head noun
    if len(ca) <= 1:
        ling += 2.5  # determiners like 그/이/저/한/두
    if cb and len(cb) <= 3 and cb[0] in BOUND_NOUN_HEAD:
        ling += 4.0  # 할 / 수, 먹은 / 것 ...
    if ca.endswith(("어", "아", "여", "해", "야", "지", "게")) and cb.startswith(AUX_HEAD):
        ling += 3.0  # 씻어 / 놨어요
    cost = ling * cfg.get("ling_w", 1.0)
    gap = b["s"] - a["e"]
    if gap >= cfg.get("gap_min", 0.12):
        cost -= min(4.0, gap / 0.08) * cfg.get("gap_w", 1.0)
    return cost


def chunk_cost(words: list[dict], i: int, j: int, cfg: dict) -> float:
    """Cost of one subtitle made of words[i..j] inclusive."""
    n = j - i + 1
    length = sum(clen(w["w"]) for w in words[i:j + 1])
    dur = words[j]["e"] - words[i]["s"]
    cost = cfg.get("chunk_const", 1.0)
    under = max(0, cfg.get("lo_chars", 5) - length)
    over = max(0, length - cfg.get("hi_chars", 10))
    cost += cfg.get("under_w", 0.3) * under * under + cfg.get("over_w", 0.6) * over * over
    if length > cfg["max_chars"] and n > 1:
        cost += 6.0 * (length - cfg["max_chars"])
    if length > cfg["hard_max_chars"] and n > 1:
        cost += 40.0 * (length - cfg["hard_max_chars"])
    if dur > cfg["max_dur"]:
        cost += 8.0 * (dur - cfg["max_dur"])
    if length <= 2:
        cost += cfg.get("tiny_pen", 2.5)
    if n == 1 and length <= 4 and SENT_END.search(words[j]["w"]) and i > 0 \
            and not SENT_END.search(words[i - 1]["w"]):
        cost += cfg.get("orphan_pen", 2.0)  # lone short predicate split off its sentence
    return cost


def rule_breaks(words: list[dict], cfg: dict) -> list[int]:
    """Indices of words that start a new subtitle (always includes 0)."""
    n = len(words)
    if n == 0:
        return []
    starts = [0]
    span_start = 0
    for k in range(n):
        last = k == n - 1
        if last or is_hard_break(words[k], words[k + 1], cfg):
            starts += _dp_span(words, span_start, k, cfg)
            if not last:
                starts.append(k + 1)
            span_start = k + 1
    return sorted(set(starts))


def _dp_span(words: list[dict], a: int, b: int, cfg: dict) -> list[int]:
    """Optimal interior chunk starts for words[a..b]; returns starts > a."""
    m = b - a + 1
    best = [float("inf")] * (m + 1)
    prev = [0] * (m + 1)
    best[0] = 0.0
    for end in range(1, m + 1):  # chunk covers a+start .. a+end-1
        for start in range(max(0, end - cfg["max_words"]), end):
            c = best[start] + chunk_cost(words, a + start, a + end - 1, cfg)
            if start > 0:
                c += break_cost(words[a + start - 1], words[a + start], cfg)
            if c < best[end]:
                best[end], prev[end] = c, start
    out = []
    k = m
    while k > 0:
        k = prev[k]
        if k > 0:
            out.append(a + k)
    return out


# ---------------------------------------------------------------------------
# Lines, roles, timing
# ---------------------------------------------------------------------------

def wrap_lines(words: list[dict], cfg: dict, forced_newline: set[int], wrap_chars: int | None = None) -> list[list[dict]]:
    if not words:
        return []
    idx = [w["i"] for w in words]
    forced = [k for k, i in enumerate(idx) if i in forced_newline and k > 0]
    if forced:
        k = forced[0]
        return [words[:k], words[k:]]
    total = sum(clen(w["w"]) for w in words)
    if total <= (wrap_chars or cfg["wrap_chars"]) or len(words) < 2:
        return [words]
    best_k, best_c = 1, float("inf")
    for k in range(1, len(words)):
        left = sum(clen(w["w"]) for w in words[:k])
        c = abs(left - (total - left)) + 0.5 * break_cost(words[k - 1], words[k])
        if c < best_c:
            best_k, best_c = k, c
    return [words[:best_k], words[best_k:]]


FIRST_SECOND_PERSON = re.compile(r"^(나|내가|나는|나를|나한테|나도|저|제가|저는|저를|저한테|저도|당신|당신들|당신도|당신이|"
                                 r"당신부터|너|네가|니가|너는|너도|우리|우리가|저희)$")
NARRATION_WORDS = re.compile(r"^(그녀는|그녀가|그는|그가|그들은|결국|그렇게|그리고|하지만|과연|바로|그때|그런데|이때|"
                             r"한편|그러자|이윽고|그러던)$")


def narrator_scores(words: list[dict]) -> dict[str, float]:
    """Dialogue-likeness per speaker (lower = more narrator-like). Text-only heuristic."""
    acc: dict[str, list[float]] = {}
    for w in words:
        spk = w.get("speaker") or ""
        c = core(w["w"])
        v = 0.0
        if "?" in w["w"] or "!" in w["w"]:
            v += 2.0
        if SENT_END.search(w["w"]) and c.endswith(("요", "야", "어", "아", "냐", "니", "래", "네")):
            v += 1.5
        if FIRST_SECOND_PERSON.match(c):
            v += 1.5
        if NARRATION_WORDS.match(c):
            v -= 1.5
        if c.endswith(("는데", "지만", "하고", "으며")) or w["w"].endswith(".."):
            v -= 0.8
        acc.setdefault(spk, []).append(v)
    return {k: sum(v) / len(v) for k, v in acc.items() if len(v) >= 4}


def guess_narrator(words: list[dict]) -> str:
    """Which diarised speaker is the narrator. '' = nobody (all dialogue)."""
    speakers = Counter(w.get("speaker") or "" for w in words)
    for name in speakers:
        if str(name).lower() in ("narration", "narrator", "나레이션", "내레이션"):
            return name
    if len(speakers) <= 1:
        return next(iter(speakers), "")
    scores = narrator_scores(words)
    if not scores:
        return speakers.most_common(1)[0][0]
    best = min(scores, key=scores.get)
    return best if scores[best] < 0.2 else "__none__"


def _norm_emphasis(specs, words: list[dict]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for e in specs or []:
        if isinstance(e, dict):
            i = int(e.get("word", -1))
            if not 0 <= i < len(words):
                continue
            text = display_word(words[i]["w"])
            chars = e.get("chars")
            if e.get("whole"):
                chars = len(text)
            chars = int(chars) if chars else split_stem(text)
            item = {"word": i, "chars": max(1, min(len(text), chars))}
            if e.get("scale"):
                item["scale"] = float(min(2.0, max(1.0, float(e["scale"]))))
            out[i] = item
        else:
            i = int(e)
            if 0 <= i < len(words):
                out[i] = {"word": i, "chars": split_stem(display_word(words[i]["w"]))}
    return out


def build_chunks(words: list[dict], cfg: dict, overrides: dict | None = None,
                 max_end: float | None = None, keywords: list[str] | None = None,
                 emphasis_cfg: dict | None = None, narration_suffix: str = "") -> dict:
    overrides = overrides or {}
    emphasis_cfg = emphasis_cfg or {}
    n = len(words)
    for i, w in enumerate(words):
        w.setdefault("i", i)
    if overrides.get("breaks"):
        starts = sorted({0, *[int(b) for b in overrides["breaks"] if 0 < int(b) < n]})
        # speaker changes always break, whatever the override says
        starts = sorted(set(starts) | {k + 1 for k in range(n - 1)
                                       if (words[k].get("speaker") or "") != (words[k + 1].get("speaker") or "")})
        source = "override"
    else:
        starts = rule_breaks(words, cfg)
        source = "rules"
    dropped = {int(i) for i in overrides.get("drop", []) if 0 <= int(i) < n}
    emph_override = _norm_emphasis(overrides["emphasis"], words) if "emphasis" in overrides else None
    newlines = {int(i) for i in overrides.get("newlines", []) if 0 <= int(i) < n}
    narrator = overrides.get("narrator") or guess_narrator(words)
    multi_speaker = len({w.get("speaker") or "" for w in words}) > 1

    chunks = []
    bounds = starts + [n]
    for c, (a, b) in enumerate(zip(bounds[:-1], bounds[1:])):
        ws = words[a:b]
        shown = [w for w in ws if w["i"] not in dropped]
        emph = [emph_override[w["i"]] for w in shown if emph_override and w["i"] in emph_override]
        lines = wrap_lines(shown, cfg, newlines, emphasis_cfg.get("wrap_chars") if emph else None)
        speaker = ws[0].get("speaker") or ""
        role = "narration" if (speaker == narrator or not multi_speaker) else "dialogue"
        chunks.append({
            "id": f"s{c + 1:03d}", "word_range": [a, b - 1],
            "start": ws[0]["s"], "end": ws[-1]["e"],  # all words, dropped or not; refined below
            "lines": [" ".join(display_word(w["w"]) for w in ln) for ln in lines],
            "line_words": [[w["i"] for w in ln] for ln in lines],
            "emphasis": emph, "dropped": sorted(w["i"] for w in ws if w["i"] in dropped),
            "speaker": speaker, "role": role,
            "chars": sum(clen(w["w"]) for w in shown),
        })
    emphasis_source = "override" if emph_override is not None else "none"
    if emph_override is None and emphasis_cfg.get("rule", "title") == "title" and keywords:
        rule_emphasis(chunks, words, keywords, emphasis_cfg)
        emphasis_source = "rule:title"
        for ch in chunks:  # emphasis lines are larger, so they wrap earlier
            if ch["emphasis"] and len(ch["line_words"]) == 1 and ch["chars"] > emphasis_cfg.get("wrap_chars", 10):
                shown = [words[i] for i in ch["line_words"][0]]
                lines = wrap_lines(shown, cfg, newlines, emphasis_cfg.get("wrap_chars", 10))
                ch["lines"] = [" ".join(display_word(w["w"]) for w in ln) for ln in lines]
                ch["line_words"] = [[w["i"] for w in ln] for ln in lines]
    for ch in chunks:
        ch["style"] = "emphasis" if ch["emphasis"] else "regular"
        ch["suffix"] = ""
        # channel habit: plain narration lines trail off with ".." (51% of real narration lines)
        if narration_suffix and ch["role"] == "narration" and not ch["emphasis"] and ch["lines"] \
                and multi_speaker and not ch["lines"][-1].endswith(("?", "!", "..", "…")):
            ch["suffix"] = narration_suffix
            ch["lines"][-1] += narration_suffix
    # timing: strictly from word timestamps (plus a fixed lead measured on the real Shorts)
    lead = float(cfg.get("lead", 0.0))
    for k, ch in enumerate(chunks):
        floor = chunks[k - 1]["end"] if k else 0.0  # still the raw last-word end of the previous line
        ch["start"] = max(floor, ch["start"] - lead, 0.0)
    for k, ch in enumerate(chunks):
        nxt = chunks[k + 1]["start"] if k + 1 < len(chunks) else None
        end = ch["end"] + cfg["hold"]
        if nxt is not None:
            if nxt - ch["end"] <= cfg["close_gap"]:
                end = nxt  # keep the text up until the next one pops
            end = min(end, nxt)
        if end - ch["start"] < cfg["min_dur"]:
            end = ch["start"] + cfg["min_dur"] if nxt is None else min(nxt, ch["start"] + cfg["min_dur"])
        if max_end is not None:  # never run past the end of the clip
            end = min(end, max_end)
            ch["start"] = min(ch["start"], max(0.0, max_end - 0.2))
        ch["start"] = round(ch["start"], 3)
        ch["end"] = round(max(end, ch["start"] + 0.05), 3)
    return {"source": source, "emphasis_source": emphasis_source, "narrator": narrator, "breaks": starts,
            "keywords": keywords or [], "chunks": chunks, "stats": chunk_stats(chunks)}


def chunk_stats(chunks: list[dict]) -> dict:
    chunks = [c for c in chunks if c["lines"]]
    if not chunks:
        return {}
    chars = sorted(len(core(ln)) for c in chunks for ln in c["lines"])
    durs = sorted(c["end"] - c["start"] for c in chunks)
    return {"count": len(chunks),
            "emphasis_lines": sum(1 for c in chunks if c.get("emphasis")),
            "two_line_ratio": round(sum(1 for c in chunks if len(c["lines"]) > 1) / len(chunks), 3),
            "chars_per_line_median": chars[len(chars) // 2], "chars_per_line_max": chars[-1],
            "dur_median": round(durs[len(durs) // 2], 2), "dur_max": round(durs[-1], 2)}


def to_srt(chunks: list[dict]) -> str:
    out = []
    for k, c in enumerate((c for c in chunks if c["lines"]), 1):
        out.append(f"{k}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n" + "\n".join(c["lines"]) + "\n")
    return "\n".join(out)


def listing(words: list[dict], starts: list[int]) -> str:
    """Numbered words grouped by the current breaks; no timestamps (safe to show an LLM)."""
    rows = []
    bounds = list(starts) + [len(words)]
    for a, b in zip(bounds[:-1], bounds[1:]):
        spk = words[a].get("speaker") or "-"
        rows.append(f"[{spk}] " + "  ".join(f"{w['i']}:{w['w']}" for w in words[a:b]))
    return "\n".join(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("words", type=Path)
    ap.add_argument("-o", "--output", type=Path)
    ap.add_argument("--srt", type=Path)
    ap.add_argument("--style", type=Path)
    ap.add_argument("--overrides", type=Path)
    ap.add_argument("--list", action="store_true", help="print numbered words grouped by rule breaks")
    args = ap.parse_args()
    words = json.loads(args.words.read_text(encoding="utf-8"))
    cfg = load_style(args.style)["subtitle_chunking"]
    overrides = json.loads(args.overrides.read_text(encoding="utf-8")) if args.overrides else None
    result = build_chunks(words, cfg, overrides)
    if args.list:
        print(listing(words, result["breaks"]))
        return
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.srt:
        args.srt.write_text(to_srt(result["chunks"]), encoding="utf-8")
    print(json.dumps(result["stats"], ensure_ascii=False), file=sys.stderr)


if __name__ == "__main__":
    main()
