#!/usr/bin/env python3
"""Propose Shorts candidates from a whole long-form video (the step before make_short.py).

The agent proposes, a person picks by number, make_short.py builds the picked ones.
The model only ever sees the transcript and answers with cue IDs; every time value is
computed here from the word timestamps.

  1) transcribe   long-form video -> words.json + cues.json (sentence cues, word timestamps)
       python select_shorts.py transcribe long.mp4 --out sel/ --env-file .env
       (or: python select_shorts.py cues existing_cues.json --out sel/   to reuse a cue JSON)
  2) prompt       cues.json -> select_prompt.txt (channel examples + numbered transcript)
       python select_shorts.py prompt sel/
  3) the agent reads select_prompt.txt and writes answer.json itself, or an API model does:
       python select_shorts.py call sel/ --provider openrouter --model anthropic/claude-sonnet-5.5 --env-file .env
  4) apply        answer.json -> candidates.json + a numbered list on stdout
       python select_shorts.py apply sel/ sel/answer.json --name 영상명
  5) memo         numbers the person picked -> memo lines for make_short.py
       python select_shorts.py memo sel/ --pick 1,3,4 > picked.memo.txt
       python make_short.py --memo-file picked.memo.txt --video long.mp4 --cues sel/cues.json --out out/

Answer format (JSON only):
  {"candidates": [{"title": "...", "keep": ["c0012-c0019", "c0023"], "hook": "첫 문장",
                   "reason": "...", "score": 8}]}
`keep` items are cue IDs, cue ID ranges, or time ranges ("12:30-12:58"); they are played in the
order given.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import SKILL_DIR, fmt_time, load_env, parse_time, write_json  # noqa: E402

EXAMPLES = SKILL_DIR / "data" / "select_examples.json"
TEMPLATE = SKILL_DIR / "prompts" / "select_prompt.md"
SENT_END = re.compile(r"[.?!…][\"'”’)\]]*$")
TIME = r"(?:\d{1,2}:)?\d{1,3}:\d{2}(?:[.,]\d+)?"
TIME_RANGE = re.compile(rf"^\s*({TIME})\s*[-~–—]\s*({TIME})\s*$")
CUE_RANGE = re.compile(r"^\s*(c?\d+)\s*(?:[-~–—]\s*(c?\d+))?\s*$", re.I)


# ---------------------------------------------------------------------------
# 1) words -> sentence cues
# ---------------------------------------------------------------------------

def build_cues(words: list[dict], max_gap: float = 0.9, max_len: float = 14.0) -> list[dict]:
    """Sentence-sized cues: split on sentence punctuation, speaker change, a pause, or length."""
    talk: dict[str, float] = {}
    for w in words:
        talk[w.get("speaker", "")] = talk.get(w.get("speaker", ""), 0.0) + (w["e"] - w["s"])
    narrator = max(talk, key=talk.get) if talk else ""
    cues, cur = [], []

    def flush() -> None:
        if not cur:
            return
        sp = cur[0].get("speaker", "")
        cues.append({"id": f"c{len(cues) + 1:04d}", "start": round(cur[0]["s"], 3), "end": round(cur[-1]["e"], 3),
                     "speaker": "narration" if sp == narrator else (sp or "speaker"),
                     "text": " ".join(w["w"] for w in cur),
                     "words": [{"w": w["w"], "s": w["s"], "e": w["e"]} for w in cur]})
        cur.clear()

    for w in words:
        if cur and (w.get("speaker", "") != cur[-1].get("speaker", "") or w["s"] - cur[-1]["e"] > max_gap
                    or w["e"] - cur[0]["s"] > max_len):
            flush()
        cur.append(w)
        if SENT_END.search(w["w"]):
            flush()
    flush()
    return cues


def cmd_transcribe(args) -> None:
    import transcribe as tr

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    load_env(*args.env_file, ".env")
    wav = out / "longform_16k.wav"
    if not wav.is_file():
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(args.video), "-vn", "-ac", "1", "-ar", "16000",
                        "-c:a", "pcm_s16le", str(wav)], check=True)
    words, meta = tr.transcribe(wav, args.asr, Path(args.cache_dir or out / ".cache"))
    write_json(out / "words.json", words)
    cues = build_cues(words)
    write_json(out / "cues.json", {"source": str(Path(args.video).resolve()), "asr": meta, "cues": cues})
    if not args.keep_audio:
        wav.unlink(missing_ok=True)
    print(json.dumps({"words": len(words), "cues": len(cues), "duration": cues[-1]["end"] if cues else 0, **meta},
                     ensure_ascii=False))


def cmd_cues(args) -> None:
    """Reuse an existing cue JSON (PLAN.md 2장 format): re-number nothing, just copy next to the prompt."""
    src = json.loads(Path(args.cue_json).read_text(encoding="utf-8"))
    cues = src.get("cues", src) if isinstance(src, dict) else src
    for k, c in enumerate(cues):
        c.setdefault("id", f"c{k + 1:04d}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "cues.json", {"source": str(args.cue_json), "cues": cues})
    print(json.dumps({"cues": len(cues)}))


def load_cues(d: Path) -> list[dict]:
    doc = json.loads((d / "cues.json").read_text(encoding="utf-8"))
    return doc.get("cues", doc) if isinstance(doc, dict) else doc


# ---------------------------------------------------------------------------
# 2) prompt
# ---------------------------------------------------------------------------

def transcript_listing(cues: list[dict]) -> str:
    """One line per cue. The length shown runs to the next cue (pause capped at 1.5 s), so the sum over
    a kept run is close to what the cut will actually last."""
    rows = []
    for k, c in enumerate(cues):
        tag = "N" if str(c.get("speaker", "")).lower() in ("narration", "narrator", "나레이션") else "D"
        nxt = cues[k + 1]["start"] if k + 1 < len(cues) else c["end"]
        length = min(max(nxt, c["end"]), c["end"] + 1.5) - c["start"]
        rows.append(f"{c['id']} [{fmt_time(int(c['start']))} {length:.1f}s {tag}] {c['text']}")
    return "\n".join(rows)


def examples_block(n_examples: int, n_titles: int) -> tuple[str, str, dict]:
    ex = json.loads(EXAMPLES.read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in ex["shorts"]}
    blocks = []
    for sid in ex["prompt_examples"][:n_examples]:
        r = by_id[sid]
        blocks.append(f"### 제목: {r['title']}\n(길이 {r['duration']:.0f}초, 단어 {r['n_words']}개)\n{r['text']}")
    titles, seen = [], set()
    for r in sorted(ex["shorts"], key=lambda r: -r["views"]):
        if r["title"] not in seen:
            seen.add(r["title"])
            titles.append("- " + r["title"])
    return "\n\n".join(blocks), "\n".join(titles[:n_titles]), ex.get("stats")


def build_prompt(cues: list[dict], n_examples: int = 10, n_titles: int = 60,
                 min_s: float = 30.0, max_s: float = 110.0) -> str:
    examples, titles, st = examples_block(n_examples, n_titles)
    if not st:      # 공개 묶음: 채널 예시가 비어 있다
        stats = "채널 쇼츠 예시가 아직 없다. 한 편은 보통 40~110초다."
        examples = examples or "(예시 없음)"; titles = titles or "(예시 없음)"
    d = (st or {}).get("duration")
    if st: stats = (f"채널 쇼츠 {st['n']}편(작품 {st['works']}개) 길이: 중앙값 {d['median']:.0f}초, "
             f"절반이 {d['p25']:.0f}~{d['p75']:.0f}초, 10~90% 구간 {d['p10']:.0f}~{d['p90']:.0f}초. "
             f"한 편의 단어 수 중앙값 {st['words_median']:.0f}개. 한 작품에서 많게는 {st['per_work_max']}편이 나왔다.")
    total = cues[-1]["end"] if cues else 0
    tpl = TEMPLATE.read_text(encoding="utf-8")
    # Split on the marker line itself. The header above it also mentions the marker inline
    # (`<!-- PROMPT -->`), and splitting there put the header and a second copy of the examples
    # and transcript into the prompt.
    body = re.split(r"(?m)^<!-- PROMPT -->[ \t]*$", tpl, maxsplit=1)[-1]
    return (body.replace("{{STATS}}", stats).replace("{{TITLES}}", titles).replace("{{EXAMPLES}}", examples)
            .replace("{{MIN_S}}", f"{min_s:.0f}").replace("{{MAX_S}}", f"{max_s:.0f}")
            .replace("{{LONG_LEN}}", fmt_time(total)).replace("{{N_CUES}}", str(len(cues)))
            .replace("{{TRANSCRIPT}}", transcript_listing(cues))).strip() + "\n"


def cmd_prompt(args) -> None:
    d = Path(args.dir)
    cues = load_cues(d)
    text = build_prompt(cues, args.examples, args.titles, args.min_seconds, args.max_seconds)
    (d / "select_prompt.txt").write_text(text, encoding="utf-8")
    print(json.dumps({"prompt": str(d / "select_prompt.txt"), "chars": len(text), "cues": len(cues)}))


# ---------------------------------------------------------------------------
# 3) optional: ask an API model instead of the host agent
# ---------------------------------------------------------------------------

def call_model(prompt: str, provider: str, model: str, temperature: float = 0.0, max_tokens: int = 40000) -> tuple[str, dict]:
    import requests

    if provider == "openrouter":
        key = os.environ.get("OPENROUTER_API_KEY", "")
        if not key:
            raise SystemExit("OPENROUTER_API_KEY is not set (use --env-file)")
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": temperature,
                "max_tokens": max_tokens}
        for attempt in range(4):
            r = requests.post("https://openrouter.ai/api/v1/chat/completions",
                              headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                              data=json.dumps(body), timeout=600)
            if r.status_code == 200 and "choices" in r.json():
                d = r.json()
                text = d["choices"][0]["message"]["content"] or ""
                if not text.strip():  # the model spent the whole budget on reasoning
                    raise SystemExit(f"OpenRouter returned an empty answer (finish_reason="
                                     f"{d['choices'][0].get('finish_reason')}); raise max_tokens")
                return text, dict(d.get("usage", {}), finish_reason=d["choices"][0].get("finish_reason"))
            if r.status_code in (408, 429, 500, 502, 503, 529):
                time.sleep(5 * (attempt + 1))
                continue
            raise SystemExit(f"OpenRouter HTTP {r.status_code}: {r.text[:300]}")
        raise SystemExit(f"OpenRouter failed after retries: {r.status_code} {r.text[:200]}")
    if provider == "gemini":
        key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            raise SystemExit("GEMINI_API_KEY is not set (use --env-file)")
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"}}
        for attempt in range(4):
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                              data=json.dumps(body), timeout=600)
            if r.status_code == 200:
                d = r.json()
                text = "".join(p.get("text", "") for p in d["candidates"][0]["content"].get("parts", []))
                return text, d.get("usageMetadata", {})
            if r.status_code in (429, 500, 503):
                time.sleep(5 * (attempt + 1))
                continue
            raise SystemExit(f"Gemini HTTP {r.status_code}: {r.text[:300]}")
        raise SystemExit(f"Gemini failed after retries: {r.status_code} {r.text[:200]}")
    raise SystemExit(f"unknown provider {provider!r}")


def parse_json_answer(text: str) -> dict:
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    if not t.startswith("{"):
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            t = t[a:b + 1]
    return json.loads(t)


def cmd_call(args) -> None:
    d = Path(args.dir)
    load_env(*args.env_file, ".env")
    pf = d / "select_prompt.txt"
    if not pf.is_file():
        raise SystemExit(f"{pf} not found: run `select_shorts.py prompt {d}` first")
    tag = args.tag or re.sub(r"[^\w.-]+", "_", args.model.split("/")[-1])
    raw_f, ans_f = d / f"answer_{tag}.raw.txt", d / f"answer_{tag}.json"
    if raw_f.is_file() and raw_f.stat().st_size > 0 and not args.force:
        text = raw_f.read_text(encoding="utf-8")
        usage = {"cached": True}
    else:
        t0 = time.time()
        text, usage = call_model(pf.read_text(encoding="utf-8"), args.provider, args.model, args.temperature)
        usage = dict(usage, seconds=round(time.time() - t0, 1))
        raw_f.write_text(text, encoding="utf-8")
    ans = parse_json_answer(text)
    ans["_model"] = f"{args.provider}:{args.model}"
    ans["_usage"] = usage
    write_json(ans_f, ans)
    print(json.dumps({"answer": str(ans_f), "candidates": len(ans.get("candidates", [])), "usage": usage},
                     ensure_ascii=False))


# ---------------------------------------------------------------------------
# 4) answer -> candidates (all times computed here)
# ---------------------------------------------------------------------------

def _cue_index(token: str, index: dict[str, int], n: int) -> int | None:
    t = token.strip().lower()
    if t in index:
        return index[t]
    m = re.fullmatch(r"c?0*(\d+)", t)
    if m:
        k = f"c{int(m.group(1)):04d}"
        if k in index:
            return index[k]
    return None


def resolve_keep(keep, cues: list[dict]) -> tuple[list[int], list[str]]:
    """keep items -> ordered cue indices (duplicates removed), plus notes about what was ignored."""
    index = {str(c["id"]).lower(): k for k, c in enumerate(cues)}
    out, notes = [], []
    if isinstance(keep, str):
        keep = re.split(r"\s*[,+]\s*", keep)
    for item in keep or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            item = f"{item[0]}-{item[1]}"
        item = str(item)
        m = TIME_RANGE.match(item)
        if m:
            s, e = parse_time(m.group(1)), parse_time(m.group(2))
            got = [k for k, c in enumerate(cues) if s <= (c["start"] + c["end"]) / 2 < e]
            if not got:
                notes.append(f"no cue inside {item}")
            out += got
            continue
        m = CUE_RANGE.match(item)
        if not m:
            notes.append(f"cannot read {item!r}")
            continue
        a = _cue_index(m.group(1), index, len(cues))
        b = _cue_index(m.group(2), index, len(cues)) if m.group(2) else a
        if a is None or b is None:
            notes.append(f"unknown cue in {item!r}")
            continue
        if b < a:
            a, b = b, a
        out += list(range(a, b + 1))
    seen, uniq = set(), []
    for k in out:
        if k not in seen:
            seen.add(k)
            uniq.append(k)
    return uniq, notes


def segments_for(idx: list[int], cues: list[dict], head: float = 0.12, tail: float = 0.22,
                 join_gap: float = 0.45) -> list[list[float]]:
    """Runs of neighbouring cues -> [start, end] on the source timeline, padded into the surrounding silence."""
    segs: list[list[float]] = []
    run_start = None
    for pos, k in enumerate(idx):
        if run_start is None:
            run_start = k
        nxt = idx[pos + 1] if pos + 1 < len(idx) else None
        contiguous = nxt is not None and nxt == k + 1 and cues[nxt]["start"] - cues[k]["end"] <= 1.5
        if contiguous:
            continue
        a, b = cues[run_start], cues[k]
        gap_before = a["start"] - (cues[run_start - 1]["end"] if run_start > 0 else 0.0)
        gap_after = (cues[k + 1]["start"] if k + 1 < len(cues) else b["end"] + 2 * tail) - b["end"]
        s = a["start"] - min(head, max(0.0, gap_before) / 2)
        e = b["end"] + min(tail, max(0.0, gap_after) / 2)
        if segs and 0 <= s - segs[-1][1] <= join_gap:
            segs[-1][1] = round(e, 3)
        else:
            segs.append([round(max(0.0, s), 3), round(e, 3)])
        run_start = None
    return segs


def fmt_ms(t: float) -> str:
    m, s = divmod(round(max(0.0, t), 3), 60.0)
    return f"{int(m):02d}:{s:06.3f}"


def memo_line(name: str, cand: dict) -> str:
    ranges = " + ".join(f"{fmt_ms(s)}-{fmt_ms(e)}" for s, e in cand["segments"])
    title = re.sub(r"\s+", " ", cand["title"]).strip()
    return f"{name} {ranges} {title}".strip()


def build_candidates(answer: dict, cues: list[dict], min_s: float = 20.0, max_s: float = 180.0) -> list[dict]:
    raw = answer.get("candidates", answer if isinstance(answer, list) else [])
    cands = []
    for n, c in enumerate(raw):
        idx, notes = resolve_keep(c.get("keep") or c.get("ranges") or c.get("cues"), cues)
        if not idx:
            continue
        try:
            score = float(c.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0
        cands.append({"model_rank": n + 1, "title": str(c.get("title", "")).strip(), "score": score,
                      "reason": str(c.get("reason", "")).strip(), "hook_model": str(c.get("hook", "")).strip(),
                      "idx": idx, "notes": notes})
    # no two candidates may use the same cue: the higher score keeps it
    owner: dict[int, int] = {}
    for ci in sorted(range(len(cands)), key=lambda i: (-cands[i]["score"], i)):
        c = cands[ci]
        dup = [k for k in c["idx"] if k in owner]
        if dup:
            c["notes"].append(f"{len(dup)} cue(s) already used by another candidate were removed")
            c["idx"] = [k for k in c["idx"] if k not in owner]
        for k in c["idx"]:
            owner[k] = ci
    out = []
    for c in cands:
        idx = c.pop("idx")
        if not idx:
            continue
        segs = segments_for(idx, cues)
        dur = round(sum(e - s for s, e in segs), 2)
        flags = []
        if dur < min_s:
            flags.append("too_short")
        if dur > max_s:
            flags.append("too_long")
        if idx != sorted(idx):
            flags.append("reordered")
        span = [min(s for s, _ in segs), max(e for _, e in segs)]
        out.append({**c, "cue_ids": [cues[k]["id"] for k in idx], "segments": segs, "pieces": len(segs),
                    "duration": dur, "span": span, "span_seconds": round(span[1] - span[0], 2),
                    "hook": cues[idx[0]]["text"], "last_line": cues[idx[-1]]["text"],
                    "text": "\n".join(cues[k]["text"] for k in idx), "flags": flags})
    out.sort(key=lambda c: (-c["score"], c["model_rank"]))
    for n, c in enumerate(out):
        c["no"] = n + 1
    return out


def print_list(cands: list[dict]) -> None:
    for c in cands:
        flags = f" [{', '.join(c['flags'])}]" if c["flags"] else ""
        print(f"{c['no']:>2}. ({c['score']:g}점, {c['duration']:.0f}초, {c['pieces']}조각, "
              f"{fmt_time(int(c['span'][0]))}~{fmt_time(int(c['span'][1]))}){flags} {c['title']}")
        print(f"      첫 문장: {c['hook']}")
        if c["reason"]:
            print(f"      이유: {c['reason']}")


def cmd_apply(args) -> None:
    d = Path(args.dir)
    cues = load_cues(d)
    answer = json.loads(Path(args.answer).read_text(encoding="utf-8"))
    cands = build_candidates(answer, cues, args.min_seconds, args.max_seconds)
    name = args.name or "영상"
    for c in cands:
        c["memo"] = memo_line(name, c)
    out = Path(args.output) if args.output else d / "candidates.json"
    write_json(out, {"name": name, "model": answer.get("_model", "") if isinstance(answer, dict) else "",
                     "answer_file": str(args.answer), "n": len(cands), "candidates": cands})
    out.with_suffix(".memo.txt").write_text("\n".join(c["memo"] for c in cands) + "\n", encoding="utf-8")
    print_list(cands)
    print(f"\n{len(cands)}편 -> {out}  (고른 번호를 `select_shorts.py memo {d} --pick 1,3` 에 넘긴다)", file=sys.stderr)


def cmd_memo(args) -> None:
    d = Path(args.dir)
    doc = json.loads((Path(args.candidates) if args.candidates else d / "candidates.json").read_text(encoding="utf-8"))
    by_no = {c["no"]: c for c in doc["candidates"]}
    picks = [int(x) for x in re.split(r"[,\s]+", args.pick.strip()) if x] if args.pick else sorted(by_no)
    missing = [p for p in picks if p not in by_no]
    if missing:
        raise SystemExit(f"no such candidate number: {missing} (have 1..{len(by_no)})")
    for p in picks:
        c = by_no[p]
        print(memo_line(args.name or doc.get("name") or "영상", c))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("transcribe", help="long-form video -> words.json + cues.json")
    p.add_argument("video", type=Path)
    p.add_argument("--out", required=True)
    p.add_argument("--asr", default="scribe", choices=["scribe", "mlx"])
    p.add_argument("--cache-dir")
    p.add_argument("--env-file", action="append", default=[])
    p.add_argument("--keep-audio", action="store_true")
    p.set_defaults(fn=cmd_transcribe)
    p = sub.add_parser("cues", help="use an existing cue JSON instead of transcribing")
    p.add_argument("cue_json", type=Path)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_cues)
    p = sub.add_parser("prompt", help="write select_prompt.txt")
    p.add_argument("dir")
    p.add_argument("--examples", type=int, default=10, help="channel Shorts shown with their full text")
    p.add_argument("--titles", type=int, default=60, help="channel titles shown")
    p.add_argument("--min-seconds", type=float, default=30.0)
    p.add_argument("--max-seconds", type=float, default=110.0)
    p.set_defaults(fn=cmd_prompt)
    p = sub.add_parser("call", help="ask an API model (optional; the host agent can answer the prompt itself)")
    p.add_argument("dir")
    p.add_argument("--provider", default="openrouter", choices=["openrouter", "gemini"])
    p.add_argument("--model", default="anthropic/claude-sonnet-5.5")
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--tag")
    p.add_argument("--force", action="store_true")
    p.add_argument("--env-file", action="append", default=[])
    p.set_defaults(fn=cmd_call)
    p = sub.add_parser("apply", help="answer.json -> candidates.json + numbered list")
    p.add_argument("dir")
    p.add_argument("answer")
    p.add_argument("--name", help="영상명 used in the memo lines")
    p.add_argument("-o", "--output")
    p.add_argument("--min-seconds", type=float, default=20.0)
    p.add_argument("--max-seconds", type=float, default=180.0)
    p.set_defaults(fn=cmd_apply)
    p = sub.add_parser("memo", help="picked numbers -> memo lines for make_short.py")
    p.add_argument("dir")
    p.add_argument("--pick", help="e.g. 1,3,4 (default: all)")
    p.add_argument("--name")
    p.add_argument("--candidates")
    p.set_defaults(fn=cmd_memo)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
