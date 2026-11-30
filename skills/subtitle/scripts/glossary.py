#!/usr/bin/env python3
"""glossary: per-work and channel glossaries with guarded automatic term correction.

Single file, standard library only. Other skills import it or call it as a command.

  glossary.py build    --title "라이어" [--slug liar] [--terms-json collected.json]
                       [--description desc.txt] [--script script.txt] [--out-dir glossary]
  glossary.py channel  --from-gt gt1.json gt2.json ... [--out glossary/_channel.json]
  glossary.py keyterms --glossary glossary/liar.json [--channel glossary/_channel.json] [-o terms.txt]
  glossary.py fix      cues.json --glossary glossary/liar.json [--channel glossary/_channel.json]
                       [-o fixed.cues.json] [--report fixes.tsv] [--dry-run]
  glossary.py learn    edits.jsonl --glossary glossary/liar.json [--min-count 2] [--apply]
  glossary.py show     --glossary glossary/liar.json

Glossary file (JSON):
  {"schema": "aieditor.glossary/1", "kind": "work" | "channel", "slug": "...",
   "title": {"ko": "...", "ja": null, "ja_reading": null},
   "terms": [{"term": "민준호", "type": "character", "aliases": ["민준오"], "short": ["준호"],
              "fuzzy": true, "ja": {"text": null, "reading": null},
              "sources": [{"kind": "web", "ref": "https://…"}]}],
   "stoplist": ["시선"], "conventions": {...}}

Automatic correction (`fix`) is deliberately narrow:
  tier 1  exact match of a listed alias (whole token or whole phrase, particles kept)
  tier 2  near-miss of a canonical term with `fuzzy: true`: same syllable count, >= 3 syllables,
          phonetically weighted jamo edit distance <= 1.0 (<= 2.0 from 5 syllables),
          never a stop-listed word, never another glossary term
It never changes timestamps. The original text is kept in `_was`, the cue gets the flag
`glossary_fix`, and every replacement is listed in `glossary_fixes` and in the printed report.
"""
from __future__ import annotations
import argparse, datetime, json, re, sys, unicodedata
from collections import Counter
from pathlib import Path

SCHEMA = "aieditor.glossary/1"
TYPES = ("title", "character", "actor", "director", "place", "org", "item", "skill", "term", "brand", "phrase")

# ----------------------------------------------------------------------------- Hangul helpers
CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONG = [""] + list("ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ")
# pairs that recognisers confuse: substitution cost 0.5 instead of 1
_CLOSE = [("ㄱ", "ㅋ"), ("ㄱ", "ㄲ"), ("ㅋ", "ㄲ"), ("ㄷ", "ㅌ"), ("ㄷ", "ㄸ"), ("ㅌ", "ㄸ"), ("ㅂ", "ㅍ"), ("ㅂ", "ㅃ"),
          ("ㅍ", "ㅃ"), ("ㅈ", "ㅊ"), ("ㅈ", "ㅉ"), ("ㅊ", "ㅉ"), ("ㅅ", "ㅆ"), ("ㅐ", "ㅔ"), ("ㅒ", "ㅖ"), ("ㅙ", "ㅞ"),
          ("ㅙ", "ㅚ"), ("ㅚ", "ㅞ"), ("ㅓ", "ㅗ"), ("ㅕ", "ㅛ"), ("ㅡ", "ㅜ"), ("ㅢ", "ㅣ"), ("ㅢ", "ㅔ"),
          ("ㄴ", "ㅇ"), ("ㄴ", "ㅁ"), ("ㅁ", "ㅇ"), ("ㄹ", "ㄴ")]
CLOSE = {frozenset(p) for p in _CLOSE}

# particles / endings that may follow a name inside one token (longest first when matching)
JOSA = sorted(["은", "는", "이", "가", "을", "를", "의", "에", "에게", "에게서", "에게도", "에게선", "한테", "한테는", "한테도",
               "한텐", "께", "께서", "와", "과", "랑", "이랑", "도", "만", "로", "으로", "야", "아", "여", "이여", "씨", "님",
               "이가", "이는", "이를", "이의", "이도", "이야", "이와", "에서", "에선", "에는", "엔", "까지", "부터", "처럼", "보다",
               "이라고", "라고", "이라는", "라는", "이란", "란", "이었", "였", "이죠", "죠", "입니다", "이다", "이고", "고",
               "이며", "며", "이네", "네", "이지", "지", "인", "일", "이니", "니", "마저", "조차", "밖에", "뿐", "들", "들이",
               "들은", "들을", "들의", "이요", "요", "이에요", "예요", "이었습니다", "였습니다", "이었죠", "였죠", "인데", "은요", "는요"],
              key=len, reverse=True)

# common words that sit one jamo away from frequent Korean given names; never auto-corrected
BUILTIN_STOP = set("""시선 지성 지식 지원 지금 지난 지점 지선상 준비 준수 존재 주인 수사 수술 선생 선수 선택 사실 사람 사랑 사건 사고
소리 소식 소문 소녀 소년 시간 시작 시절 시점 신고 신호 인사 인생 인정 이상 이해 이유 이후 이전 우연 우선 우리 운명 원인 원래
현실 현장 현재 현수막 형사 형님 회사 화면 화제 확인 환영 결과 결국 경찰 경고 계획 고민 고통 관계 관심 기억 기분 기회 마음 마지막
만남 문제 모습 목소리 반전 방법 병원 부분 분위기 상황 상태 생각 생활 정말 정도 정체 정신 조사 주장 증거 진술 진실 진짜 처음 최고
하루 한편 한번 함께 허나 하나 누구 무엇 어디 언제 그녀 그들 그날 그때 여자 남자 아들 아빠 엄마 언니 오빠 친구 선배 후배""".split())

_KEEP = re.compile(r"[^0-9a-z가-힣]")
_EDGE = re.compile(r"^([^0-9A-Za-z가-힣]*)(.*?)([^0-9A-Za-z가-힣]*)$", re.S)


def norm(text: str) -> str:
    return _KEEP.sub("", unicodedata.normalize("NFKC", text or "").lower())


def jamo(text: str) -> list[str]:
    out = []
    for ch in text:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [CHO[c // 588], JUNG[(c % 588) // 28]]
            if JONG[c % 28]:
                out.append(JONG[c % 28])
            else:
                out.append("_")          # explicit empty coda keeps syllables aligned
        else:
            out.append(ch.lower())
    return out


def jamo_distance(a: str, b: str) -> float:
    """Edit distance over jamo, phonetically close substitutions cost 0.5."""
    x, y = jamo(a), jamo(b)
    prev = [float(j) for j in range(len(y) + 1)]
    for i in range(1, len(x) + 1):
        cur = [float(i)] + [0.0] * len(y)
        for j in range(1, len(y) + 1):
            if x[i - 1] == y[j - 1]:
                sub = 0.0
            elif frozenset((x[i - 1], y[j - 1])) in CLOSE:
                sub = 0.5
            else:
                sub = 1.0
            cur[j] = min(prev[j] + 1.0, cur[j - 1] + 1.0, prev[j - 1] + sub)
        prev = cur
    return prev[-1]


def syllables(s: str) -> int:
    return len(norm(s))


_JOSA_PAIRS = [("은", "는"), ("이", "가"), ("을", "를"), ("과", "와"), ("으로", "로"), ("아", "야"), ("이랑", "랑"),
               ("이라고", "라고"), ("이라는", "라는"), ("이란", "란"), ("이었", "였"), ("이죠", "죠"), ("이야", "야"),
               ("이에요", "예요"), ("이요", "요"), ("이었습니다", "였습니다"), ("이었죠", "였죠"), ("이며", "며"),
               ("이고", "고"), ("이네", "네"), ("이지", "지"), ("이니", "니"), ("이여", "여")]


def has_batchim(s: str) -> bool | None:
    n = norm(s)
    if not n or not ("가" <= n[-1] <= "힣"):
        return None
    return (ord(n[-1]) - 0xAC00) % 28 != 0


def agree_josa(term: str, josa: str) -> str:
    """Pick the particle form that agrees with the final sound of `term`
    (박준기를 -> 박준길을). Unknown particles are returned unchanged."""
    b = has_batchim(term)
    if b is None or not josa:
        return josa
    n = norm(term)
    rieul = (ord(n[-1]) - 0xAC00) % 28 == 8
    for with_b, without_b in _JOSA_PAIRS:
        if josa in (with_b, without_b):
            if with_b == "으로":
                return "으로" if (b and not rieul) else "로"
            return with_b if b else without_b
    return josa


def split_josa(core: str) -> list[tuple[str, str]]:
    """All (stem, particle) readings of a token core, the bare token first."""
    out = [(core, "")]
    for j in JOSA:
        if core.endswith(j) and len(core) - len(j) >= 2:
            out.append((core[: -len(j)], j))
    return out


# ----------------------------------------------------------------------------- glossary I/O
def empty(kind: str, slug: str, title: str | None = None) -> dict:
    return {"schema": SCHEMA, "kind": kind, "slug": slug,
            "title": {"ko": title, "ja": None, "ja_reading": None},
            "updated": datetime.date.today().isoformat(), "terms": [], "stoplist": [],
            "conventions": {}, "suggested": []}


def load(path) -> dict:
    g = json.loads(Path(path).read_text())
    g.setdefault("terms", []); g.setdefault("stoplist", [])
    for t in g["terms"]:
        t.setdefault("aliases", []); t.setdefault("short", []); t.setdefault("sources", [])
        t.setdefault("type", "term")
        if "fuzzy" not in t:
            t["fuzzy"] = syllables(t["term"]) >= 3 and t["type"] != "phrase"
    return g


def save(g: dict, path) -> None:
    g["updated"] = datetime.date.today().isoformat()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(g, ensure_ascii=False, indent=1) + "\n")


def slugify(title: str) -> str:
    s = re.sub(r"[^0-9A-Za-z가-힣]+", "-", title.strip()).strip("-").lower()
    return s or "work"


def add_term(g: dict, term: str, type_: str = "term", *, aliases=(), short=(), source=None,
             ja=None, fuzzy=None, note=None) -> dict:
    term = term.strip()
    cur = next((t for t in g["terms"] if t["term"] == term), None)
    if cur is None:
        cur = {"term": term, "type": type_ if type_ in TYPES else "term", "aliases": [], "short": [],
               "fuzzy": (syllables(term) >= 3 and type_ != "phrase") if fuzzy is None else bool(fuzzy),
               "ja": {"text": None, "reading": None}, "sources": []}
        g["terms"].append(cur)
    elif fuzzy is not None:
        cur["fuzzy"] = bool(fuzzy)
    for a in aliases or ():
        a = a.strip()
        if a and a != term and a not in cur["aliases"]:
            cur["aliases"].append(a)
    for s in short or ():
        s = s.strip()
        if s and s != term and s not in cur["short"]:
            cur["short"].append(s)
    if ja:
        cur.setdefault("ja", {}).update({k: v for k, v in ja.items() if v})
    if note:
        cur["note"] = note
    if source and source not in cur["sources"]:
        cur["sources"].append(source)
    return cur


def keyterms(*glossaries: dict, limit: int = 1000) -> list[str]:
    """Canonical spellings (and short forms) to bias the recognisers with. Aliases are never sent."""
    out = []
    for g in glossaries:
        if not g:
            continue
        if g.get("title", {}).get("ko"):
            out.append(g["title"]["ko"])
        for t in g["terms"]:
            if t.get("type") == "phrase" and g.get("kind") == "channel":
                continue                      # everyday narrator words do not need biasing
            out.append(t["term"]); out += t.get("short", [])
    seen, res = set(), []
    for t in out:
        t = re.sub(r"[<>{}\[\]\\]", "", t).strip()
        if t and len(t) <= 50 and len(t.split()) <= 5 and t not in seen:
            seen.add(t); res.append(t)
    return res[:limit]


def judge_view(*glossaries: dict) -> list[dict]:
    """Compact authority list for the judging agent: canonical spelling + known wrong forms."""
    out = []
    for g in glossaries:
        if not g:
            continue
        for t in g["terms"]:
            item = {"term": t["term"], "type": t.get("type", "term")}
            if t.get("short"):
                item["short"] = t["short"]
            if t.get("aliases"):
                item["not"] = t["aliases"]
            out.append(item)
    return out


# ----------------------------------------------------------------------------- correction
class Fixer:
    def __init__(self, *glossaries: dict, fuzzy: bool = True):
        self.fuzzy = fuzzy
        self.alias: dict[str, str] = {}        # normalised wrong form -> canonical (single token)
        self.phrase: list[tuple[list[str], str]] = []   # multi-token wrong form -> canonical
        self.canon: set[str] = set()
        self.fuzzy_terms: list[str] = []
        self.multi: list[tuple[list[str], str]] = []    # multi-token canonical terms for fuzzy phrase match
        self.stop = set(BUILTIN_STOP)
        for g in glossaries:
            if not g:
                continue
            self.stop |= {norm(s) for s in g.get("stoplist", [])}
            for t in g["terms"]:
                term = t["term"]
                self.canon.add(norm(term))
                for s in t.get("short", []):
                    self.canon.add(norm(s))
                for a in t.get("aliases", []):
                    if len(a.split()) > 1:
                        self.phrase.append(([norm(x) for x in a.split()], term))
                    elif norm(a):
                        self.alias[norm(a)] = term
                if t.get("fuzzy"):
                    if len(term.split()) > 1:
                        self.multi.append(([norm(x) for x in term.split()], term))
                    elif syllables(term) >= 3:
                        self.fuzzy_terms.append(term)
        self.phrase.sort(key=lambda p: -len(p[0]))

    # -- one token -----------------------------------------------------------
    def _token(self, core: str):
        """Return (replacement_core, canonical, rule, distance) or None."""
        for stem, josa in split_josa(core):
            n = norm(stem)
            if not n or n in self.canon:
                if n in self.canon:
                    return None                       # already a known correct form
                continue
            if n in self.alias:
                return self.alias[n] + agree_josa(self.alias[n], josa), self.alias[n], "alias", 0.0
        if not self.fuzzy:
            return None
        best = None
        for stem, josa in split_josa(core):
            n = norm(stem)
            if len(n) < 3 or n in self.stop or n in self.canon or not re.fullmatch(r"[가-힣]+", n):
                continue
            for term in self.fuzzy_terms:
                tn = norm(term)
                if len(tn) != len(n):
                    continue
                limit = 1.0 if len(tn) < 5 else 2.0
                d = jamo_distance(n, tn)
                if 0 < d <= limit and (best is None or d < best[3]):
                    best = (term + agree_josa(term, josa), term, "fuzzy", d)
        return best

    # -- one text ------------------------------------------------------------
    def fix_text(self, text: str) -> tuple[str, list[dict]]:
        toks = text.split()
        parts = [_EDGE.match(t).groups() for t in toks]        # (lead punct, core, trail punct)
        fixes = []
        i = 0
        out = list(toks)
        while i < len(toks):
            done = False
            # whole-phrase alias (last token may carry a particle)
            for wrong, term in self.phrase:
                k = len(wrong)
                if i + k > len(toks):
                    continue
                cores = [norm(parts[i + j][1]) for j in range(k)]
                last_opts = [(norm(s), j) for s, j in split_josa(parts[i + k - 1][1])]
                for last, josa in last_opts:
                    if cores[:-1] == wrong[:-1] and last == wrong[-1]:
                        new = parts[i][0] + term + agree_josa(term, josa) + parts[i + k - 1][2]
                        fixes.append({"from": " ".join(toks[i:i + k]), "to": new, "term": term,
                                      "rule": "alias_phrase", "dist": 0.0, "tokens": [i, i + k - 1]})
                        out[i] = new
                        for j in range(1, k):
                            out[i + j] = None
                        i += k; done = True
                        break
                if done:
                    break
            if done:
                continue
            lead, core, trail = parts[i]
            r = self._token(core) if core else None
            if r:
                new_core, term, rule, d = r
                if new_core != core:
                    fixes.append({"from": toks[i], "to": lead + new_core + trail, "term": term,
                                  "rule": rule, "dist": round(d, 2), "tokens": [i, i]})
                    out[i] = lead + new_core + trail
            i += 1
        return " ".join(t for t in out if t is not None), fixes

    # -- one cue (PLAN.md cue shape) ------------------------------------------
    def fix_cue(self, cue: dict) -> list[dict]:
        new, fixes = self.fix_text(cue.get("text", ""))
        if not fixes:
            return []
        if "_was" not in cue:
            cue["_was"] = cue["text"]
        cue["text"] = new
        flags = cue.setdefault("flags", [])
        if "glossary_fix" not in flags:
            flags.append("glossary_fix"); flags.sort()
        cue["glossary_fixes"] = cue.get("glossary_fixes", []) + [
            {k: f[k] for k in ("from", "to", "term", "rule", "dist")} for f in fixes]
        # word-level text follows the fix; s/e are never touched
        words = cue.get("words")
        if words and len(words) == len(cue["_was"].split()):
            for f in fixes:
                a, b = f["tokens"]
                words[a]["w"] = f["to"]
                for k in range(a + 1, b + 1):
                    words[k]["w"] = ""
            if any(w["w"] == "" for w in words):          # merged phrase: keep first start, last end
                merged = []
                for w in words:
                    if w["w"] == "" and merged:
                        merged[-1]["e"] = w["e"]
                    else:
                        merged.append(w)
                cue["words"] = merged
        return fixes


def fix_cues(cues: list[dict], *glossaries: dict, fuzzy: bool = True) -> list[dict]:
    """Apply the post-pass in place. Returns the report rows."""
    fx = Fixer(*glossaries, fuzzy=fuzzy)
    report = []
    for c in cues:
        for f in fx.fix_cue(c):
            report.append({"id": c.get("id"), "start": c.get("start"), "rule": f["rule"], "dist": f["dist"],
                           "from": f["from"], "to": f["to"], "term": f["term"], "text_before": c.get("_was"),
                           "text_after": c.get("text")})
    return report


def print_report(report: list[dict], stream=sys.stdout) -> None:
    print(f"glossary post-pass: {len(report)} replacement(s)", file=stream)
    for r in report:
        print(f"  {r['id']}  [{r['rule']} d={r['dist']}]  {r['from']} -> {r['to']}   | {r['text_before']}", file=stream)


# ----------------------------------------------------------------------------- build
def _from_description(text: str) -> list[tuple[str, str]]:
    out = []
    for m in re.findall(r"[≪《<「『]\s*([^≫》>」』\n]{1,40})\s*[≫》>」』]", text):
        out.append((m.strip(), "title"))
    for m in re.findall(r"#([0-9A-Za-z가-힣_]{2,30})", text):
        out.append((m.strip(), "term"))
    return out


def _script_candidates(text: str, known: set[str], min_count: int = 3) -> list[dict]:
    """Name-like tokens that repeat in a script. Suggestions only, never auto-added."""
    cnt = Counter()
    for tok in re.findall(r"[가-힣]{2,6}", text):
        for stem, josa in split_josa(tok):
            if josa in ("씨", "님", "이가", "이는", "이를", "은", "는", "이", "가", "을", "를", "의", "에게", "한테", "아", "야") \
                    and 2 <= len(stem) <= 4:
                cnt[stem] += 1
    return [{"term": s, "count": c, "why": "repeats in script with a name-like particle"}
            for s, c in cnt.most_common(60) if c >= min_count and norm(s) not in known and s not in BUILTIN_STOP]


def cmd_build(a):
    slug = a.slug or slugify(a.title)
    path = Path(a.out_dir) / f"{slug}.json"
    g = load(path) if path.exists() else empty("work", slug, a.title)
    g["title"]["ko"] = a.title
    if a.title_ja:
        g["title"]["ja"] = a.title_ja
    if a.title_ja_reading:
        g["title"]["ja_reading"] = a.title_ja_reading
    if a.title_ja_source:
        g["title"]["ja_source"] = a.title_ja_source
    add_term(g, a.title, "title", source={"kind": "title", "ref": "given title"})
    if a.description:
        text = Path(a.description).read_text()
        for term, typ in _from_description(text):
            if typ == "title" or norm(term) == norm(a.title):
                add_term(g, term, "title", source={"kind": "description", "ref": str(a.description)})
            elif term not in [s_.get("term") for s_ in g.get("suggested", [])]:
                # hashtags are mostly generic (#드라마, #영화): suggest, never activate automatically
                g.setdefault("suggested", []).append({"term": term, "why": "hashtag in description"})
    if a.terms_json:
        for it in json.loads(Path(a.terms_json).read_text()):
            src = it.get("source") or {"kind": "collected", "ref": str(a.terms_json)}
            add_term(g, it["term"], it.get("type", "term"), aliases=it.get("aliases"), short=it.get("short"),
                     source=src, ja=it.get("ja"), fuzzy=it.get("fuzzy"), note=it.get("note"))
    if a.script:
        known = {norm(t["term"]) for t in g["terms"]} | {norm(s) for t in g["terms"] for s in t.get("short", [])}
        g["suggested"] = _script_candidates(Path(a.script).read_text(), known)
    for s in a.stop or []:
        if s not in g["stoplist"]:
            g["stoplist"].append(s)
    save(g, path)
    print(f"wrote {path}  terms={len(g['terms'])} aliases={sum(len(t['aliases']) for t in g['terms'])} "
          f"suggested={len(g.get('suggested', []))}")
    for t in g["terms"]:
        src = ",".join(sorted({s.get('kind', '?') for s in t["sources"]}))
        print(f"  {t['type']:9s} {t['term']}  short={t['short']} aliases={t['aliases']} fuzzy={t['fuzzy']} [{src}]")


# ----------------------------------------------------------------------------- channel
def cmd_channel(a):
    path = Path(a.out)
    g = load(path) if path.exists() else empty("channel", "_channel", None)
    g["kind"] = "channel"
    narr, allines, files = [], [], []
    first = Counter(); whole = Counter(); seen_in: dict[str, set] = {}
    for p in a.from_gt:
        d = json.loads(Path(p).read_text())
        files.append(Path(p).name)
        for l in d.get("lines", []):
            if l.get("speaker") == "caption":
                continue
            allines.append(l["text"])
            if l.get("speaker") != "narration":
                continue
            narr.append(l["text"])
            # frequent narrator words: first token of a narration line (connectives) and whole short lines
            clean = re.sub(r"[.!?…,]+$", "", l["text"]).strip()
            toks = clean.split()
            keys = set()
            if toks:
                first[toks[0]] += 1; keys.add(toks[0])
            if 1 <= len(toks) <= 2 and len(norm(clean)) <= 6:
                whole[clean] += 1; keys.add(clean)
            for k in keys:
                seen_in.setdefault(k, set()).add(Path(p).name)
    src = {"kind": "ground_truth_subtitles", "ref": ", ".join(files)}
    pron = {"그", "그녀", "그들", "이", "저", "나", "너", "우리"}
    g["terms"] = [t for t in g["terms"] if t.get("type") != "phrase" or
                  not any(s_.get("kind") == "ground_truth_subtitles" for s_ in t.get("sources", []))]
    for w, c in (first + whole).most_common(120):
        if c < a.min_count or not re.fullmatch(r"[가-힣 ]{2,8}", w):
            continue
        if len(files) > 1 and len(seen_in.get(w, ())) < 2:
            continue                           # only habits that show up in more than one video
        if any(st in pron for st, j in split_josa(w) if j):
            continue
        add_term(g, w, "phrase", source=src, fuzzy=False,
                 note=f"narrator connective, seen {c}x in {len(seen_in.get(w, ()))} videos")
    # formatting conventions actually observed
    text = "\n".join(allines)
    digits = re.findall(r"\d[\d,.]*\s?[가-힣%]{0,3}", text)
    sino = re.findall(r"(?<![가-힣])(?:[일이삼사오육칠팔구십백천만]+)\s?(?:년|월|일|시|분|초|명|개|번|화|회|위|살|세|원|배|절|층)(?![가-힣])", text)
    latin = Counter(re.findall(r"[A-Za-z][A-Za-z0-9+\-]*", text))
    tails = Counter()
    for t in narr:
        m = re.search(r"([.!?…,]+)$", t)
        tails[m.group(1) if m else "(none)"] += 1
    dtails = Counter()
    for t in allines:
        if t not in narr:
            m = re.search(r"([.!?…,]+)$", t)
            dtails[m.group(1) if m else "(none)"] += 1
    g["conventions"] = {
        "observed_in": files,
        "numbers": {"digit_tokens": len(digits), "sino_korean_number_words": len(sino),
                    "examples": sorted(set(d.strip() for d in digits))[:20],
                    "rule": "숫자는 아라비아 숫자 + 단위를 붙여 쓴다 (예: 30년, 1분에, 3절까지)" if len(digits) >= len(sino) else
                            "숫자를 한글로 쓰는 경우가 더 많다"},
        "latin_words": {"count": sum(latin.values()), "examples": [w for w, _ in latin.most_common(15)],
                        "rule": "영어 단어는 대부분 한글로 음차해 쓴다" if sum(latin.values()) < 0.01 * len(text.split()) + 3 else
                                "영어 표기가 섞여 있다"},
        "narration_line_endings": dict(tails.most_common(6)),
        "dialogue_line_endings": dict(dtails.most_common(6)),
        "punctuation_rule": "나레이션 줄은 '..' 또는 '..!'로 끝나는 경우가 많고 마침표 하나로 끝내지 않는다. 대사는 문장부호 없이 끝내거나 ?/!만 쓴다",
        "line_length": {"median_chars": sorted(len(norm(t)) for t in allines)[len(allines) // 2] if allines else None,
                        "p90_chars": sorted(len(norm(t)) for t in allines)[int(len(allines) * 0.9)] if allines else None},
    }
    save(g, path)
    print(f"wrote {path}  phrases={sum(1 for t in g['terms'] if t['type'] == 'phrase')}")
    print(json.dumps(g["conventions"], ensure_ascii=False, indent=1))


# ----------------------------------------------------------------------------- keyterms / show / fix
def cmd_keyterms(a):
    terms = keyterms(load(a.glossary), load(a.channel) if a.channel else None, limit=a.limit)
    text = "\n".join(terms) + "\n"
    if a.out:
        Path(a.out).write_text(text); print(f"wrote {a.out} ({len(terms)} key terms)")
    else:
        sys.stdout.write(text)


def cmd_show(a):
    g = load(a.glossary)
    print(f"{g.get('kind')} glossary '{g.get('slug')}' title={g.get('title')} terms={len(g['terms'])}")
    for t in g["terms"]:
        print(f"  {t.get('type', 'term'):9s} {t['term']}  short={t.get('short')} aliases={t.get('aliases')} "
              f"fuzzy={t.get('fuzzy')} sources={[s.get('kind') for s in t.get('sources', [])]}")


def cmd_fix(a):
    doc = json.loads(Path(a.cues).read_text())
    cues = doc["cues"] if isinstance(doc, dict) else doc
    gl = [load(a.glossary)] + ([load(a.channel)] if a.channel else [])
    report = fix_cues(cues, *gl, fuzzy=not a.no_fuzzy)
    print_report(report)
    if a.report:
        rows = ["id\tstart\trule\tdist\tfrom\tto\ttext_before\ttext_after"]
        rows += [f"{r['id']}\t{r['start']}\t{r['rule']}\t{r['dist']}\t{r['from']}\t{r['to']}\t{r['text_before']}\t{r['text_after']}"
                 for r in report]
        Path(a.report).write_text("\n".join(rows) + "\n")
    if a.dry_run:
        print("dry run: nothing written"); return
    out = Path(a.out) if a.out else Path(a.cues)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    print(f"wrote {out}")


# ----------------------------------------------------------------------------- learn
def token_diffs(before: str, after: str) -> list[tuple[str, str]]:
    """Token-level replacements between two versions of a cue (particles stripped when shared)."""
    import difflib
    b, a = before.split(), after.split()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, b, a, autojunk=False).get_opcodes():
        if tag != "replace":
            continue
        if (i2 - i1) == (j2 - j1):
            pairs = zip(b[i1:i2], a[j1:j2])
        else:
            pairs = [(" ".join(b[i1:i2]), " ".join(a[j1:j2]))]
        for x, y in pairs:
            x = _EDGE.match(x).group(2); y = _EDGE.match(y).group(2)
            for j in JOSA:                         # drop a particle both sides share
                if x.endswith(j) and y.endswith(j) and len(x) - len(j) >= 2 and len(y) - len(j) >= 2:
                    x, y = x[: -len(j)], y[: -len(j)]
                    break
            if norm(x) and norm(y) and norm(x) != norm(y):
                out.append((x, y))
    return out


def propose(edits: list[dict], g: dict, min_count: int = 2) -> list[dict]:
    pairs = Counter(); cue_ids: dict = {}
    for e in edits:
        for x, y in token_diffs(e.get("before", ""), e.get("after", "")):
            pairs[(x, y)] += 1
            cue_ids.setdefault((x, y), []).append(e.get("id"))
    canon = {norm(t["term"]): t["term"] for t in g["terms"]}
    for t in g["terms"]:
        for s in t.get("short", []):
            canon[norm(s)] = t["term"]
    known_alias = {norm(al) for t in g["terms"] for al in t.get("aliases", [])}
    after_count = Counter()
    for (x, y), c in pairs.items():
        after_count[y] += c
    props = []
    for (x, y), c in pairs.most_common():
        if norm(x) in known_alias or norm(x) in BUILTIN_STOP:
            continue
        d = jamo_distance(norm(x), norm(y))
        near = d <= max(2.0, 0.34 * len(jamo(norm(y))))
        if norm(y) in canon and near:
            props.append({"action": "add_alias", "term": canon[norm(y)], "alias": x, "count": c, "dist": round(d, 2),
                          "cues": cue_ids[(x, y)][:5], "ok": True, "why": "human changed it to an existing glossary term"})
        elif near and (c >= min_count or after_count[y] >= min_count) and 2 <= len(norm(y)) <= 12:
            props.append({"action": "add_term", "term": y, "alias": x, "count": c, "dist": round(d, 2),
                          "cues": cue_ids[(x, y)][:5], "ok": True,
                          "why": f"same correction made {max(c, after_count[y])} times"})
        else:
            props.append({"action": "ignore", "term": y, "alias": x, "count": c, "dist": round(d, 2),
                          "cues": cue_ids[(x, y)][:5], "ok": False,
                          "why": "seen once" if near else "not a near-miss (rewording, not a spelling fix)"})
    return props


def cmd_learn(a):
    edits = [json.loads(l) for l in Path(a.edits).read_text().splitlines() if l.strip()]
    g = load(a.glossary)
    props = propose(edits, g, a.min_count)
    todo = [p for p in props if p["ok"]]
    print(f"{len(edits)} edit(s) read, {len(todo)} proposal(s), {len(props) - len(todo)} ignored")
    for p in props:
        mark = "+" if p["ok"] else "-"
        print(f" {mark} {p['action']:9s} {p['alias']} -> {p['term']}  x{p['count']} d={p['dist']}  ({p['why']}) cues={p['cues']}")
    if not a.apply:
        print("nothing written (pass --apply to add the '+' lines to the glossary)")
        return
    src = {"kind": "review_edits", "ref": str(a.edits)}
    for p in todo:
        if p["action"] == "add_alias":
            add_term(g, p["term"], aliases=[p["alias"]], source=src)
        else:
            add_term(g, p["term"], "term", aliases=[p["alias"]], source=src,
                     fuzzy=syllables(p["term"]) >= 3)
    save(g, a.glossary)
    print(f"applied {len(todo)} proposal(s) to {a.glossary}")


# ----------------------------------------------------------------------------- cli
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.set_defaults(fn=cmd_build)
    b.add_argument("--title", required=True); b.add_argument("--slug"); b.add_argument("--out-dir", default="glossary")
    b.add_argument("--terms-json"); b.add_argument("--description"); b.add_argument("--script")
    b.add_argument("--title-ja"); b.add_argument("--title-ja-reading"); b.add_argument("--title-ja-source")
    b.add_argument("--stop", nargs="*")
    c = sub.add_parser("channel"); c.set_defaults(fn=cmd_channel)
    c.add_argument("--from-gt", nargs="+", required=True); c.add_argument("--out", default="glossary/_channel.json")
    c.add_argument("--min-count", type=int, default=3)
    k = sub.add_parser("keyterms"); k.set_defaults(fn=cmd_keyterms)
    k.add_argument("--glossary", required=True); k.add_argument("--channel"); k.add_argument("-o", "--out")
    k.add_argument("--limit", type=int, default=1000)
    s = sub.add_parser("show"); s.set_defaults(fn=cmd_show); s.add_argument("--glossary", required=True)
    f = sub.add_parser("fix"); f.set_defaults(fn=cmd_fix)
    f.add_argument("cues"); f.add_argument("--glossary", required=True); f.add_argument("--channel")
    f.add_argument("-o", "--out"); f.add_argument("--report"); f.add_argument("--dry-run", action="store_true")
    f.add_argument("--no-fuzzy", action="store_true", help="tier 1 only (listed aliases)")
    l = sub.add_parser("learn"); l.set_defaults(fn=cmd_learn)
    l.add_argument("edits"); l.add_argument("--glossary", required=True)
    l.add_argument("--min-count", type=int, default=2); l.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
