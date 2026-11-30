"""Script parsing for narration: lines -> sentences, director's notes, pronunciation dictionary, number reading.

Standard library only.
  parse_script(text)            -> [{"id","line","note","text"}]
  Pron(glossary_dir, lang)      -> .apply(text) -> (spoken_text, [replacements])
"""
from __future__ import annotations
import json, re, unicodedata
from pathlib import Path

# ------------------------------------------------------------------ script -> sentences
_NOTE = re.compile(r"^\s*\[([^\]\n]{1,120})\]\s*")
_END = "。.?!？！…"
_CLOSE = "\"'”’」』)]"


def split_sentences(line: str) -> list[str]:
    """Split one script line into sentences at . ? ! … (and CJK forms). Decimals (3.5), ellipses inside a sentence
    ("그 남자가... 바로") and closing quotes are kept with their sentence."""
    out, cur, i, n = [], "", 0, len(line)
    while i < n:
        ch = line[i]; cur += ch
        if ch in _END:
            j = i + 1
            while j < n and line[j] in _END + _CLOSE:           # runs like ?! ... and closing quotes
                cur += line[j]; j += 1
            decimal = ch == "." and i > 0 and line[i - 1].isdigit() and j < n and line[j].isdigit()
            dots = cur.rstrip(_CLOSE).endswith(("...", "…")) and not cur.rstrip(_CLOSE).endswith(("?", "!", "？", "！"))
            nxt = line[j:].lstrip()
            # an ellipsis ends the sentence only when the line ends there; mid-line it is a pause inside the sentence
            if not decimal and not (dots and nxt) and (j >= n or line[j].isspace()):
                if cur.strip(): out.append(cur.strip())
                cur = ""
            i = j; continue
        i += 1
    if cur.strip(): out.append(cur.strip())
    return out


def parse_script(text: str, min_chars: int = 8) -> list[dict]:
    """One optional director's note per line, written in square brackets at the start of the line:
           [속삭이듯] 그 누구도 눈치채지 못했죠. 늘 조용하던 그 남자가...
       The note applies to every sentence of that line. Blank lines mark paragraph breaks (longer gap when joined).
       Lines starting with # are comments. Fragments shorter than `min_chars` are merged into the next sentence of the line."""
    sents, para = [], 0
    for ln, raw in enumerate(unicodedata.normalize("NFC", text).splitlines(), 1):
        line = raw.strip()
        if not line: para += 1; continue
        if line.startswith("#"): continue
        note = None
        m = _NOTE.match(line)
        if m: note, line = m.group(1).strip(), line[m.end():].strip()
        parts = split_sentences(line); merged = []
        for p in parts:
            if merged and len(re.sub(r"\W", "", merged[-1])) < min_chars: merged[-1] = merged[-1] + " " + p
            else: merged.append(p)
        if len(merged) > 1 and len(re.sub(r"\W", "", merged[-1])) < min_chars:
            last = merged.pop(); merged[-1] = merged[-1] + " " + last
        for p in merged:
            sents.append({"id": f"s{len(sents) + 1:03d}", "line": ln, "para": para, "note": note, "text": p})
    return sents


# ------------------------------------------------------------------ Korean number reading
_SINO = "영일이삼사오육칠팔구"
_NATIVE = {1: "한", 2: "두", 3: "세", 4: "네", 5: "다섯", 6: "여섯", 7: "일곱", 8: "여덟", 9: "아홉", 10: "열",
           20: "스무", 30: "서른", 40: "마흔", 50: "쉰", 60: "예순", 70: "일흔", 80: "여든", 90: "아흔"}
_NATIVE_TENS = {20: "스물"}
_COUNTERS = ("개", "명", "마리", "살", "시간", "시", "번째", "번", "가지", "잔", "권", "대", "척", "켤레", "달", "곳", "군데", "배", "편", "장", "채", "벌", "쌍", "줄", "방", "걸음", "바퀴", "사람")
_NOT_NATIVE = ("시즌", "번호", "대일", "대형", "장르", "편의", "배우", "방송", "방영", "줄거리", "개월", "개봉", "개국", "명작", "달러", "살인", "가지고")
_LETTERS = {"A": "에이", "B": "비", "C": "씨", "D": "디", "E": "이", "F": "에프", "G": "지", "H": "에이치", "I": "아이", "J": "제이", "K": "케이",
            "L": "엘", "M": "엠", "N": "엔", "O": "오", "P": "피", "Q": "큐", "R": "알", "S": "에스", "T": "티", "U": "유", "V": "브이",
            "W": "더블유", "X": "엑스", "Y": "와이", "Z": "지"}
_UNITS = {"%": "퍼센트", "km": "킬로미터", "kg": "킬로그램", "cm": "센티미터", "mm": "밀리미터", "m": "미터", "g": "그램", "GB": "기가바이트", "MB": "메가바이트"}


def _sino4(n: int) -> str:
    s = ""
    for v, name in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
        d = n // v; n %= v
        if d: s += ("" if d == 1 and name else _SINO[d]) + name
    return s


def sino(n: int) -> str:
    if n == 0: return "영"
    s = ""
    for v, name in ((10 ** 12, "조"), (10 ** 8, "억"), (10 ** 4, "만"), (1, "")):
        d = n // v; n %= v
        if d: s += ("" if d == 1 and name == "만" else _sino4(d)) + name
    return s


def native(n: int) -> str:
    t, o = n // 10 * 10, n % 10
    if o == 0: return _NATIVE[t]
    return (_NATIVE_TENS.get(t) or _NATIVE.get(t, "")) + _NATIVE[o] if t else _NATIVE[o]


def read_numbers_ko(text: str) -> str:
    """Digits -> Hangul. Native Korean (한/두/세) before counters for 1-99, Sino-Korean otherwise; decimals, %, a few units.
    Anything this gets wrong for a given script belongs in the glossary (term + reading), which is applied first."""
    def rep(m):
        raw, frac, unit, after = m.group(1).replace(",", ""), m.group(2), m.group(3) or "", m.group(4) or ""
        n = int(raw)
        if unit:
            s = sino(n) + ("점" + "".join(_SINO[int(c)] for c in frac) if frac else "")
            return s + " " * 0 + _UNITS[unit] + after
        if not frac and 0 < n < 100 and after.startswith(_COUNTERS) and not after.startswith(_NOT_NATIVE):
            return native(n) + after
        if not frac and after.startswith("월") and n in (6, 10):
            return {6: "유", 10: "시"}[n] + after
        s = sino(n)
        if frac: s += "점" + "".join(_SINO[int(c)] for c in frac)
        return s + after
    units = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
    return re.sub(rf"(\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.(\d+))?({units})?(?![A-Za-z])([가-힣]{{0,3}})", rep, text)


def read_acronyms_ko(text: str) -> str:
    """Upper-case acronyms (2-6 letters) -> Hangul letter names: MBC -> 엠비씨. Other English words are left for the glossary."""
    return re.sub(r"(?<![A-Za-z])([A-Z]{2,6})(?![A-Za-z])", lambda m: "".join(_LETTERS[c] for c in m.group(1)), text)


# ------------------------------------------------------------------ pronunciation dictionary
class Pron:
    """Pronunciation dictionary built from every *.json in a glossary folder.

    Accepted file shapes (all may be mixed in one folder):
      {"schema": "aieditor.glossary/1", "terms": [{"term": "JTBC", "reading": "제이티비씨", "aliases": [...],
                                                 "ja": {"text": "…", "reading": "…"}}]}        (glossary files; `reading` is optional)
      {"terms": [{"term": "...", "reading": "..."}]}      or      [{"term": "...", "reading": "..."}]      or      {"JTBC": "제이티비씨"}
    Only terms that carry a reading change what is spoken. Canonical terms without one are passed through unchanged
    (they still matter: they are reported so a human can add a reading if a take mispronounces them).
    For lang="ja" the reading is `ja.reading` and the written form matched in the script is `ja.text` (or `term`)."""

    def __init__(self, glossary_dir: str | Path | None, lang: str = "ko"):
        self.lang, self.map, self.terms, self.files, self.alias = lang, {}, set(), [], {}
        if not glossary_dir: return
        d = Path(glossary_dir)
        for f in sorted(d.glob("*.json")) if d.is_dir() else ([d] if d.is_file() else []):
            try: j = json.loads(f.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[glossary] skipped {f.name}: {e}"); continue
            self.files.append(f.name)
            items = j.get("terms", None) if isinstance(j, dict) else j
            if items is None and isinstance(j, dict):
                items = [{"term": k, "reading": v} for k, v in j.items() if isinstance(v, str)]
            for t in items or []:
                if isinstance(t, str): self.terms.add(t); continue
                term = t.get("term"); ja = t.get("ja") or {}
                if not term: continue
                if lang == "ja":
                    written, reading = ja.get("text") or term, ja.get("reading")
                else:
                    written, reading = term, t.get("reading") or (t.get("readings") or {}).get("ko")
                self.terms.add(written)
                if reading and reading != written: self.map[written] = reading
                for al in (t.get("aliases") or []) if lang != "ja" else []:
                    if al and al != written: self.alias[al] = written

    def apply(self, text: str) -> tuple[str, list[dict]]:
        used, out = [], text
        for term in sorted(self.map, key=len, reverse=True):          # longest first so "시즌 2" wins over "2"
            pat = re.escape(term)
            if re.fullmatch(r"[A-Za-z0-9 .\-']+", term): pat = rf"(?<![A-Za-z0-9]){pat}(?![A-Za-z0-9])"
            new, k = re.subn(pat, chr(0xE000 + len(used)), out)          # private-use placeholder, so number reading cannot touch it
            if k:
                used.append({"term": term, "reading": self.map[term], "count": k}); out = new
        if self.lang == "ko":
            out = read_acronyms_ko(read_numbers_ko(out))
        for i, u in enumerate(used): out = out.replace(chr(0xE000 + i), u["reading"])
        return out, used


    def unalias(self, heard: str) -> str:
        """Known mis-hearings of a glossary term (its `aliases`) -> the canonical term, so the ASR round trip does not
        punish a take for a name the recogniser habitually misspells."""
        for al in sorted(self.alias, key=len, reverse=True):
            heard = heard.replace(al, self.alias[al])
        return heard


def leftover_latin(text: str) -> list[str]:
    """English words / digits still present after the dictionary step (candidates for a glossary reading)."""
    return sorted(set(re.findall(r"[A-Za-z][A-Za-z0-9\-']*|\d[\d,.]*", text)))


def count_units(text: str, lang: str = "ko") -> int:
    """Units for speaking rate: Hangul syllables (ko) or kana/kanji characters (ja, a rough mora proxy)."""
    if lang == "ja": return len(re.findall(r"[぀-ヿ一-鿿]", text))
    return len(re.findall(r"[가-힣]", text))


if __name__ == "__main__":
    import sys
    p = Pron(sys.argv[2] if len(sys.argv) > 2 else None)
    for s in parse_script(Path(sys.argv[1]).read_text(encoding="utf-8")):
        sp, used = p.apply(s["text"]); print(s["id"], s["note"], "|", s["text"], "=>", sp, used or "")
