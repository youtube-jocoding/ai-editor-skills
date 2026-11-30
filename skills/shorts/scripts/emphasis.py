#!/usr/bin/env python3
"""Which subtitles become emphasis lines, and which word is the keyword: learned from the channel.

The choice is the editor's feel, so nothing here is a hand-written rule about content. Two selectors,
both derived from the labelled subtitles of a channel's real Shorts (empty in the public bundle):

  baseline  a small statistical model (data/emphasis_model.json). Used automatically by
            make_short.py when no selection file is given.
  LLM step  `prompt` writes a text file with real examples from the channel plus this job's numbered
            words; the host agent (or any LLM) answers with word indices only; `apply` validates the
            answer and writes emphasis.json for `make_short.py --emphasis-file`.

Neither path rewrites text or touches timing: the output is a list of {"word": index, "chars": n}.

    python emphasis.py prompt   <job_dir>                 # -> <job_dir>/emphasis_prompt.txt
    python emphasis.py apply    <job_dir> answer.json     # -> <job_dir>/emphasis.json
    python emphasis.py baseline <job_dir>                 # -> <job_dir>/emphasis.json (no LLM)
    python emphasis.py gemini   <job_dir> [--env-file .env]   # optional: ask Gemini (GEMINI_API_KEY) and apply
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from subs import SENT_END, core, display_word, split_stem  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
MODEL_PATH = SKILL_DIR / "data" / "emphasis_model.json"
EXAMPLES_PATH = SKILL_DIR / "data" / "emphasis_examples.json"

NARR_FINAL = ("습니다", "입니다", "합니다", "됩니다", "었죠", "였죠", "이죠", "하죠", "되죠", "는데요", "군요", "네요", "이었습니다")
CONNECT = ("는데", "지만", "면서", "으며", "다가", "려고", "어서", "아서", "해서", "하고", "더니", "자")


def stem_of(word: str) -> str:
    c = core(word)
    return c[: split_stem(c)]


# ---------------------------------------------------------------------------
# Features (shared by training in shorts/tools and by the baseline here)
# ---------------------------------------------------------------------------

def line_features(k: int, lines: list[list[dict]], roles: list[str], duration: float, title_all: set,
                  title_col: set, lex: dict, idf: dict) -> dict:
    ws = lines[k]
    n = len(lines)
    text = "".join(core(w["w"]) for w in ws)
    last = ws[-1]["w"]
    stems = [stem_of(w["w"]) for w in ws]
    start, end = ws[0]["s"], ws[-1]["e"]
    prev_end = lines[k - 1][-1]["e"] if k else 0.0
    next_start = lines[k + 1][0]["s"] if k + 1 < n else duration
    prev_final = bool(SENT_END.search(lines[k - 1][-1]["w"])) if k else True
    lcore = core(last)
    lx = [lex.get(s, 0.0) for s in stems]
    return {
        "bias": 1.0,
        "pos": start / max(duration, 1e-6),
        "pos2": (start / max(duration, 1e-6)) ** 2,
        "first3": 1.0 if k < 3 else 0.0,
        "last1": 1.0 if k == n - 1 else 0.0,
        "last3": 1.0 if k >= n - 3 else 0.0,
        "narr": 1.0 if roles[k] == "narration" else 0.0,
        "len": len(text) / 10.0,
        "len2": (len(text) / 10.0) ** 2,
        "nwords": len(ws) / 5.0,
        "end_sent": 1.0 if SENT_END.search(last) else 0.0,
        "q": 1.0 if "?" in last else 0.0,
        "ex": 1.0 if "!" in last else 0.0,
        "digit": 1.0 if re.search(r"\d", text) else 0.0,
        "title_any": 1.0 if any(s and any(s.startswith(t) or t.startswith(s) for t in title_all) for s in stems if len(s) >= 2) else 0.0,
        "title_col": 1.0 if any(s and any(s.startswith(t) or t.startswith(s) for t in title_col) for s in stems if len(s) >= 2) else 0.0,
        "gap_before": min(1.5, max(0.0, start - prev_end)),
        "gap_after": min(1.5, max(0.0, next_start - end)),
        "sent_first": 1.0 if prev_final else 0.0,
        "dur": min(4.0, end - start) / 2.0,
        "cps": min(15.0, len(text) / max(0.2, end - start)) / 10.0,
        "lex_max": max(lx) if lx else 0.0,
        "lex_min": min(lx) if lx else 0.0,
        "idf_max": max((idf.get(s, idf.get("__unk__", 3.0)) for s in stems), default=0.0) / 5.0,
        "narr_final": 1.0 if lcore.endswith(NARR_FINAL) else 0.0,
        "connect": 1.0 if lcore.endswith(CONNECT) else 0.0,
        "narr_x_final": 1.0 if (roles[k] == "narration" and lcore.endswith(NARR_FINAL)) else 0.0,
        "narr_x_sentend": 1.0 if (roles[k] == "narration" and SENT_END.search(last)) else 0.0,
    }


def word_features(j: int, ws: list[dict], title_all: set, title_col: set, lex_kw: dict, idf: dict) -> dict:
    w = ws[j]
    c = core(w["w"])
    s = stem_of(w["w"])
    lens = [len(core(x["w"])) for x in ws]
    return {
        "bias": 1.0,
        "first": 1.0 if j == 0 else 0.0,
        "last": 1.0 if j == len(ws) - 1 else 0.0,
        "only": 1.0 if len(ws) == 1 else 0.0,
        "rel_pos": j / max(1, len(ws) - 1),
        "len": len(c) / 5.0,
        "longest": 1.0 if len(c) == max(lens) else 0.0,
        "has_josa": 1.0 if len(s) < len(c) else 0.0,
        "verb_like": 1.0 if c.endswith(("다", "요", "죠", "까", "니다", "어", "아", "지")) else 0.0,
        "digit": 1.0 if re.search(r"\d", c) else 0.0,
        "title_any": 1.0 if len(s) >= 2 and any(s.startswith(t) or t.startswith(s) for t in title_all) else 0.0,
        "title_col": 1.0 if len(s) >= 2 and any(s.startswith(t) or t.startswith(s) for t in title_col) else 0.0,
        "lex": lex_kw.get(s, 0.0),
        "idf": idf.get(s, idf.get("__unk__", 3.0)) / 5.0,
        "short": 1.0 if len(c) <= 1 else 0.0,
    }


def _score(feats: dict, model: dict) -> float:
    z = 0.0
    for name, wgt in model["w"].items():
        x = feats.get(name, 0.0)
        if name != "bias":
            x = (x - model["mean"].get(name, 0.0)) / (model["std"].get(name, 1.0) or 1.0)
        z += wgt * x
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def title_stems(title_tokens: list[tuple[str, bool]]) -> tuple[set, set]:
    all_, col = set(), set()
    for t, coloured in title_tokens:
        s = stem_of(t)
        if len(s) >= 2:
            all_.add(s)
            if coloured:
                col.add(s)
    return all_, col


# ---------------------------------------------------------------------------
# Baseline selector
# ---------------------------------------------------------------------------

def load_model(path: Path | None = None) -> dict | None:
    p = Path(path or MODEL_PATH)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def baseline_select(words: list[dict], chunks: list[dict], title_tokens: list[tuple[str, bool]],
                    duration: float, model: dict) -> list[dict]:
    """Emphasis specs chosen by the statistical model. chunks: [{line_words|words, role}]"""
    usable = [c for c in chunks if _ids(c)]
    lines = [[words[i] for i in _ids(c)] for c in usable]
    roles = [c.get("role", "narration") for c in usable]
    t_all, t_col = title_stems(title_tokens)
    probs = []
    for k in range(len(lines)):
        f = line_features(k, lines, roles, duration, t_all, t_col, model["lex_line"], model["idf"])
        probs.append(_score(f, model["line"]))
    # how many: the channel's rate, never two in a row unless both are very confident
    target = max(1, round(model["rate_per_line"] * len(lines)))
    order = sorted(range(len(lines)), key=lambda k: -probs[k])
    chosen: list[int] = []
    for k in order:
        if len(chosen) >= target or probs[k] < model["min_prob"]:
            break
        if any(abs(k - c) == 1 for c in chosen) and probs[k] < model["adjacent_prob"]:
            continue
        chosen.append(k)
    out = []
    for k in sorted(chosen):
        ws = lines[k]
        sc = [_score(word_features(j, ws, t_all, t_col, model["lex_kw"], model["idf"]), model["word"]) for j in range(len(ws))]
        best = max(range(len(ws)), key=lambda j: sc[j])
        picked = [best]
        for j in (best - 1, best + 1):  # a neighbouring word joins the keyword when it scores nearly as high
            if 0 <= j < len(ws) and sc[j] >= model["span_ratio"] * sc[best] and sc[j] >= 0.5:
                picked.append(j)
        for j in sorted(picked):
            text = display_word(ws[j]["w"])
            out.append({"word": ws[j]["i"], "chars": max(1, split_stem(text)), "p": round(probs[k], 3)})
    return out


def _ids(chunk: dict) -> list[int]:
    if "line_words" in chunk:
        return [i for ln in chunk["line_words"] for i in ln]
    return list(chunk.get("words", []))


# ---------------------------------------------------------------------------
# LLM step: prompt with real examples, answer = word indices only
# ---------------------------------------------------------------------------

def format_example(ex: dict) -> str:
    """One real Short: its lines with the editor's emphasis lines and keywords marked."""
    rows = [f"제목: {ex['title']}"]
    for ln in ex["lines"]:
        tag = "나" if ln["role"] == "narration" else "대"
        if ln["emph"]:
            rows.append(f"★ [{tag}] {ln['marked']}")
        else:
            rows.append(f"   [{tag}] {ln['text']}")
    return "\n".join(rows)


def build_prompt(words: list[dict], chunks: list[dict], title: str, examples: list[dict], guide: dict,
                 n_examples: int = 16) -> str:
    usable = [c for c in chunks if _ids(c)]
    lines_txt = []
    for k, c in enumerate(usable):
        tag = "나" if c.get("role") == "narration" else "대"
        lines_txt.append(f"L{k + 1} [{tag}] " + "  ".join(f"{i}:{words[i]['w']}" for i in _ids(c)))
    lo, hi = guide.get("count_range_per_100_lines", [20, 35])
    n = len(usable)
    # 채널 예시(data/emphasis_examples.json)가 있을 때만 예시와 경향을 보여 준다. 공개 묶음에는 예시가 비어 있다.
    ex_block = ""
    if examples:
        ex_block = ("아래는 이 채널 편집자가 실제로 만든 쇼츠들입니다. ★ 표시가 강조 자막이고 «»로 감싼 부분이 핵심어입니다.\n\n"
                    f"=== 실제 예시 ({min(n_examples, len(examples))}편) ===\n\n"
                    + chr(10).join(chr(10) + format_example(e) for e in examples[:n_examples])
                    + "\n\n=== 이 채널의 경향(실제 쇼츠 통계) ===\n" + guide.get('summary_ko', '') + "\n")
    return f"""당신은 유튜브 채널의 쇼츠 편집자입니다. 쇼츠 자막 중 일부는 '강조 자막'으로 만듭니다.
강조 자막은 핵심어만 크고 빨갛게 쓰고 나머지는 흰색으로 쓰는 줄입니다. 어떤 줄을 강조하고 어떤 말을 핵심어로
삼을지는 편집자의 감각입니다. [나]는 나레이션, [대]는 영상 속 대사입니다.
{ex_block}
=== 지금 작업할 쇼츠 ===
제목: {title}
아래는 줄마다 `단어번호:단어`입니다. 줄은 이미 나뉘어 있고 글자는 고칠 수 없습니다.

{chr(10).join(lines_txt)}

=== 할 일 ===
이 쇼츠에서 강조 자막으로 만들 줄과 그 줄의 핵심어를 고르세요. 예시가 있으면 그 편집자처럼 고릅니다.
- 전체 {n}줄 중 대략 {max(1, round(n * lo / 100))}~{max(2, round(n * hi / 100))}줄을 고릅니다.
- 핵심어는 그 줄 안의 단어 번호로 지정합니다. 한 줄에서 이어진 여러 단어가 핵심어일 수 있습니다.
- "chars"는 그 단어의 앞에서 몇 글자가 핵심어인지입니다(조사·어미는 빼는 경우가 많습니다. 예: "악담을" → 2).
- 글자를 고치거나 새로 쓰지 않습니다. 시간도 다루지 않습니다. 단어 번호만 답합니다.

JSON만 출력하세요:
{{"emphasis": [{{"word": 단어번호, "chars": 글자수}}, ...]}}
"""


def parse_selection(answer, words: list[dict], chunks: list[dict]) -> list[dict]:
    """Validate an LLM answer: indices must exist, chars are clipped, nothing else is accepted."""
    if isinstance(answer, str):
        m = re.search(r"\{.*\}", answer, re.S)
        answer = json.loads(m.group(0) if m else answer)
    items = answer.get("emphasis", answer) if isinstance(answer, dict) else answer
    valid = {i for c in chunks for i in _ids(c)}
    out, seen = [], set()
    for it in items or []:
        try:
            i = int(it["word"]) if isinstance(it, dict) else int(it)
        except (KeyError, TypeError, ValueError):
            continue
        if i not in valid or i in seen:
            continue
        text = display_word(words[i]["w"])
        chars = it.get("chars") if isinstance(it, dict) else None
        try:
            chars = int(chars) if chars else split_stem(text)
        except (TypeError, ValueError):
            chars = split_stem(text)
        spec = {"word": i, "chars": max(1, min(len(text), chars))}
        if isinstance(it, dict) and it.get("scale"):
            spec["scale"] = float(min(2.0, max(1.0, float(it["scale"]))))
        out.append(spec)
        seen.add(i)
    return sorted(out, key=lambda s: s["word"])


def load_examples(path: Path | None = None) -> tuple[list[dict], dict]:
    d = json.loads(Path(path or EXAMPLES_PATH).read_text(encoding="utf-8"))
    return d["examples"], d.get("guide", {})


# ---------------------------------------------------------------------------
# CLI on a make_short job folder
# ---------------------------------------------------------------------------

def _job(job_dir: Path):
    words = json.loads((job_dir / "words.json").read_text(encoding="utf-8"))
    lines = json.loads((job_dir / "lines.json").read_text(encoding="utf-8"))
    plan = json.loads((job_dir / "plan.json").read_text(encoding="utf-8"))
    title = plan["job"].get("title", "")
    duration = plan["segments"][-1]["f1"] / plan["source_info"]["fps"]
    return words, lines["chunks"], title, duration


def _title_tokens(title: str) -> list[tuple[str, bool]]:
    import render

    return [(t["text"], t["color"] != "base") for ln in render.parse_title(title) for t in ln["tokens"]]


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("prompt", "apply", "baseline", "gemini"):
        raise SystemExit(__doc__)
    cmd, job_dir = sys.argv[1], Path(sys.argv[2])
    if "--env-file" in sys.argv:  # KEY=VALUE file holding GEMINI_API_KEY (values are never printed)
        from common import load_env

        k = sys.argv.index("--env-file")
        load_env(sys.argv[k + 1])
        del sys.argv[k:k + 2]
    words, chunks, title, duration = _job(job_dir)
    import render

    plain_title = render.title_plain(title)
    if cmd == "baseline":
        model = load_model()
        if not model:
            raise SystemExit(f"no model at {MODEL_PATH}")
        specs = baseline_select(words, chunks, _title_tokens(title), duration, model)
        source = "baseline"
    else:
        examples, guide = load_examples()
        prompt = build_prompt(words, chunks, plain_title, examples, guide)
        if cmd == "prompt":
            out = job_dir / "emphasis_prompt.txt"
            out.write_text(prompt, encoding="utf-8")
            print(f"wrote {out} ({len(prompt)} chars). Answer it with JSON, save the answer, then run:\n"
                  f"  python {Path(__file__).name} apply {job_dir} <answer.json>")
            return
        if cmd == "apply":
            specs = parse_selection(Path(sys.argv[3]).read_text(encoding="utf-8"), words, chunks)
            source = "llm"
        else:  # gemini
            import os
            import requests

            key = os.environ.get("GEMINI_API_KEY")
            if not key:
                raise SystemExit("GEMINI_API_KEY is not set; use `prompt` and answer it yourself")
            model_name = os.environ.get("AIEDITOR_EMPHASIS_MODEL", "gemini-3.1-pro-preview")
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
                              headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                              data=json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                                               "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}),
                              timeout=300)
            r.raise_for_status()
            text = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
            (job_dir / "emphasis_llm_raw.json").write_text(text, encoding="utf-8")
            specs = parse_selection(text, words, chunks)
            source = f"llm:{model_name}"
    for s in specs:
        s.pop("p", None)
    out = job_dir / "emphasis.json"
    out.write_text(json.dumps({"source": source, "emphasis": specs}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {out}: {len(specs)} keyword words from {source}. Re-run make_short.py with --reuse --emphasis-file {out}")


if __name__ == "__main__":
    main()
