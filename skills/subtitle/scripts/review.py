#!/usr/bin/env python3
"""자막 검수 화면 서버. 프리미어 없이 브라우저에서 영상과 함께 의심 자막을 확인하고 고친다.

    python scripts/review.py <영상> <cues.json> [--port 8780] [--host 127.0.0.1] [--out 폴더]

서버가 뜨면 주소를 표준 출력에 한 줄로 쓴다. 표준 라이브러리만 쓴다.

- 영상은 Range 요청으로 스트리밍한다.
- 편집자가 자막을 확인할 때마다 `--out` 폴더(기본: cues.json이 있는 폴더)에 저장한다.
    X.corrected.cues.json   원본과 같은 구조 + 확인한 자막에 review
    X.corrected.srt         전체 자막
    edits.jsonl             글자가 바뀐 확정만 한 줄씩 덧붙임 (glossary.py learn의 입력)
  형식은 프리미어 패널(premiere-panel/src/core.js)과 같다.
- 다시 띄우면 X.corrected.cues.json에서 완료 표시를 이어받는다.
- 기본은 이 컴퓨터(127.0.0.1)에서만 열린다. `--host 0.0.0.0`이면 같은 네트워크의 다른 기기에서도 열린다.
- 내주는 것은 화면 파일 세 개, 지정한 영상 하나, 자막 데이터뿐이다. URL을 파일 경로로 바꾸지 않는다.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import mimetypes
import os
import re
import socket
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

REVIEW_DIR = Path(__file__).resolve().parent.parent / "review"

# 화면 파일. 여기 적힌 것만 내준다.
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

MAX_BODY = 64 * 1024
CHUNK = 256 * 1024


# --------------------------------------------------------------------------------------
# 순수 로직. premiere-panel/src/core.js를 그대로 옮긴 것이라 파일 형식이 같다.
# --------------------------------------------------------------------------------------

ARRAY_KEYS = ("cues", "items", "segments", "lines", "subtitles", "results")

# 자바스크립트 String.prototype.trim()이 지우는 문자와 같게 맞춘다.
_JS_WS = (
    " \t\n\r\v\f             "
    "    　﻿"
)


def js_trim(s: str) -> str:
    return s.strip(_JS_WS)


def to_number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else None
    if isinstance(v, str) and js_trim(v) != "":
        try:
            n = float(js_trim(v))
        except ValueError:
            return None
        return n if math.isfinite(n) else None
    return None


def normalize_flags(value) -> list:
    if isinstance(value, list):
        return [f for f in value if isinstance(f, str) and f]
    if isinstance(value, str) and value:
        return [value]
    return []


def normalize_confidence(value, flags) -> str:
    if isinstance(value, str):
        v = js_trim(value).lower()
        if v in ("low", "l", "red"):
            return "low"
        if v in ("medium", "med", "mid", "m", "yellow"):
            return "medium"
        if v in ("high", "h", "green"):
            return "high"
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        if value < 0.5:
            return "low"
        if value < 0.8:
            return "medium"
        return "high"
    # 등급이 없으면 사유가 붙은 자막만 검수 대상으로 본다.
    return "medium" if flags else "high"


def _candidate_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, dict) and isinstance(v.get("text"), str):
        return v["text"]
    return None


def normalize_candidates(value) -> list:
    """candidates를 [{source, text}]로 편다. dict와 배열(문자열 또는 {source,text})을 모두 받는다."""
    out = []
    if isinstance(value, list):
        for i, item in enumerate(value):
            text = _candidate_text(item)
            if text is None:
                continue
            source = None
            if isinstance(item, dict):
                source = item.get("source") or item.get("asr") or item.get("name")
            if not isinstance(source, str):
                source = "후보%d" % (i + 1)
            out.append({"source": source, "text": text})
    elif isinstance(value, dict):
        for key, item in value.items():
            text = _candidate_text(item)
            if text is None:
                continue
            out.append({"source": str(key), "text": text})
    return out


def group_candidates(candidates) -> list:
    """같은 글자의 후보를 하나로 묶는다. [{text, sources:[...]}]"""
    groups, by_text = [], {}
    for c in candidates:
        key = js_trim(c["text"])
        if not key:
            continue
        g = by_text.get(key)
        if g is None:
            g = {"text": key, "sources": []}
            by_text[key] = g
            groups.append(g)
        g["sources"].append(c["source"])
    return groups


class Session:
    def __init__(self, file_name, doc, shape, cues, skipped):
        self.file_name = file_name
        self.doc = doc
        self.shape = shape
        self.cues = cues
        self.skipped = skipped
        self.edits = []
        self._by_id = {c["id"]: c for c in cues}

    def find(self, cue_id):
        return self._by_id.get(cue_id)


def load_cues(text: str, file_name: str = "cues.json") -> Session:
    """파일 내용을 읽어 세션을 만든다. 모르는 필드는 건드리지 않고 그대로 보존한다.

    받는 형태: 자막 배열, {cues:[...]} 같은 객체, 자막 하나짜리 객체, JSONL.
    """
    if not isinstance(text, str):
        raise ValueError("파일 내용을 읽지 못했습니다.")
    src = text[1:] if text.startswith("﻿") else text
    shape = None
    try:
        doc = json.loads(src)
    except ValueError as json_error:
        lines = [l for l in re.split(r"\r?\n", src) if js_trim(l) != ""]
        try:
            doc = [json.loads(l) for l in lines]
            shape = {"kind": "jsonl"}
        except ValueError:
            raise ValueError("JSON 형식이 아닙니다: %s" % json_error)

    if shape and shape["kind"] == "jsonl":
        raw_cues = doc
    elif isinstance(doc, list):
        raw_cues = doc
        shape = {"kind": "array"}
    elif isinstance(doc, dict):
        key = next((k for k in ARRAY_KEYS if isinstance(doc.get(k), list)), None)
        if key:
            raw_cues = doc[key]
            shape = {"kind": "object", "key": key}
        elif to_number(doc.get("start")) is not None and isinstance(doc.get("text"), str):
            raw_cues = [doc]
            shape = {"kind": "single"}
        else:
            raise ValueError("자막 배열을 찾지 못했습니다. (cues 키 또는 최상위 배열이 필요합니다)")
    else:
        raise ValueError("자막 배열을 찾지 못했습니다.")

    cues, used, skipped = [], set(), 0
    for index, raw in enumerate(raw_cues):
        if not isinstance(raw, dict):
            skipped += 1
            continue
        start = to_number(raw.get("start"))
        if start is None:
            skipped += 1
            continue
        end = to_number(raw.get("end"))
        if end is None or end < start:
            end = start

        rid = raw.get("id")
        if isinstance(rid, float) and rid.is_integer():
            rid = int(rid)  # String(3.0) === "3"
        cid = "" if rid is None or rid == "" else str(rid)
        if not cid:
            cid = "c" + str(index + 1).rjust(4, "0")
        if cid in used:
            n = 2
            while "%s#%d" % (cid, n) in used:
                n += 1
            cid = "%s#%d" % (cid, n)
        used.add(cid)

        flags = normalize_flags(raw.get("flags"))
        text_value = raw["text"] if isinstance(raw.get("text"), str) else ""
        cue = {
            "id": cid,
            "index": index,
            "start": start,
            "end": end,
            "speaker": raw["speaker"] if isinstance(raw.get("speaker"), str) else "",
            "text": text_value,
            "confidence": normalize_confidence(raw.get("confidence"), flags),
            "flags": flags,
            "reason": raw["reason"] if isinstance(raw.get("reason"), str) else "",
            "candidates": normalize_candidates(raw.get("candidates")),
            # 검수 전 글자. 바뀌었는지(changed)는 항상 이 값과 비교한다.
            "baseline": text_value,
            "resolved": None,
            # 용어집 자동 교정 흔적 (finalize.py가 남긴다)
            "was": raw["_was"] if isinstance(raw.get("_was"), str) else "",
            "fixes": [
                {"from": str(f.get("from", "")), "to": str(f.get("to", "")), "term": str(f.get("term", ""))}
                for f in (raw.get("glossary_fixes") if isinstance(raw.get("glossary_fixes"), list) else [])
                if isinstance(f, dict)
            ],
        }
        review = raw.get("review")
        if isinstance(review, dict) and review.get("status") == "resolved":
            if isinstance(review.get("before"), str):
                cue["baseline"] = review["before"]
            cue["resolved"] = {
                "source": review["source"] if isinstance(review.get("source"), str) else "keep",
                "before": cue["baseline"],
                "at": review["at"] if isinstance(review.get("at"), str) else "",
                "changed": cue["text"] != cue["baseline"],
            }
        cues.append(cue)

    if not cues:
        raise ValueError("읽을 수 있는 자막이 없습니다. (start 값이 숫자인 항목이 필요합니다)")
    return Session(file_name or "cues.json", doc, shape, cues, skipped)


def is_suspect(cue) -> bool:
    """의심 자막: 확실하지 않은(낮음·중간) 자막. 검수 진행률의 기준이다.

    실제 영상 한 편(354줄)에서 이 기준은 76줄(21%)이고, 사유가 붙은 '확실함'까지 넣으면 195줄(55%)이라
    절반 넘게 봐야 한다. 그래서 기본은 낮음·중간만 보고, 넓게 보기는 화면에서 따로 고른다."""
    return cue["confidence"] in ("low", "medium")


def is_wide(cue) -> bool:
    """넓게 보기: 의심 자막에 더해, 확실함이지만 사유(인식기끼리 다름 등)가 붙은 자막까지."""
    return is_suspect(cue) or bool(cue["flags"])


def suspects(session: Session) -> list:
    """의심 자막을 시간순으로."""
    return sorted((c for c in session.cues if is_suspect(c)), key=lambda c: (c["start"], c["index"]))


def progress(session: Session) -> dict:
    s = suspects(session)
    return {"done": sum(1 for c in s if c["resolved"]), "total": len(s)}


_TAIL = re.compile(r"[\s.,]+$")


def plain_endings(cues) -> bool:
    """이 파일의 자막이 문장 끝 마침표·쉼표를 쓰지 않는 표기인지. (finalize.py가 만든 파일은 쓰지 않는다)"""
    return not any(re.search(r"[.,]$", js_trim(c["baseline"])) for c in cues)


def option_groups(cue, strip_tail: bool = False) -> list:
    """화면에 보여 줄 후보 묶음. strip_tail이면 인식기가 붙인 문장 끝 마침표·쉼표를 떼고 묶는다.

    인식기는 "깊은 미궁 속으로."처럼 마침표를 붙이는데 자막에는 붙이지 않는다. 떼지 않으면
    마침표만 다른 후보가 따로 보이고, 고를 때마다 편집자가 마침표를 지워야 한다.
    """
    if not strip_tail:
        return group_candidates(cue["candidates"])
    return group_candidates([{"source": c["source"], "text": _TAIL.sub("", c["text"])} for c in cue["candidates"]])


def source_for_text(cue, text, strip_tail: bool = False) -> str:
    """확정한 글자의 출처: keep(그대로), candidate:<이름>(후보 선택), manual(직접 수정)."""
    t = js_trim(str(text))
    if t == js_trim(cue["text"]):
        return "keep"
    hit = next((g for g in group_candidates(cue["candidates"]) if g["text"] == t), None)
    if hit is None and strip_tail:
        hit = next((g for g in option_groups(cue, True) if g["text"] == t), None)
    return "candidate:" + "+".join(hit["sources"]) if hit else "manual"


def iso_now(now=None) -> str:
    """자바스크립트 Date.toISOString()과 같은 꼴 (UTC, 밀리초, Z)."""
    d = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def resolve_cue(session: Session, cue_id, new_text, source=None, now=None) -> dict:
    """자막 하나를 확인 완료로 표시한다. 글자가 바뀌었으면 수정 기록에 한 줄을 더한다."""
    cue = session.find(cue_id)
    if cue is None:
        raise KeyError("자막을 찾지 못했습니다: %s" % cue_id)
    after = js_trim("" if new_text is None else str(new_text))
    if not after:
        raise ValueError("빈 자막으로는 확정할 수 없습니다.")
    before = cue["text"]
    at = iso_now(now)
    changed = after != before
    edit = None
    if changed:
        edit = {
            "id": cue["id"],
            "before": before,
            "after": after,
            "time": at,
            "source": source or "manual",
            "cue_start": cue["start"],
            "cue_end": cue["end"],
            "file": session.file_name,
            "written": False,
        }
        session.edits.append(edit)
        cue["text"] = after
    kept = cue["resolved"]["source"] if cue["resolved"] else "keep"
    cue["resolved"] = {
        "source": (source or "manual") if changed else kept,
        "before": cue["baseline"],
        "at": at,
        "changed": cue["text"] != cue["baseline"],
    }
    return {"cue": cue, "changed": changed, "edit": edit}


def _js_round(x: float) -> int:
    """Math.round와 같은 반올림(.5는 위로). 파이썬 round()는 짝수 쪽으로 간다."""
    return int(math.floor(x + 0.5))


def format_srt_time(seconds: float) -> str:
    ms = _js_round(max(0.0, seconds) * 1000)
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def render_srt(cues) -> str:
    """전체 자막을 시간순 SRT로 만든다. 빈 자막은 건너뛴다."""
    ordered = sorted((c for c in cues if c["text"] and js_trim(c["text"])), key=lambda c: (c["start"], c["index"]))
    blocks = []
    for i, cue in enumerate(ordered):
        start_ms = _js_round(cue["start"] * 1000)
        end_ms = _js_round(cue["end"] * 1000)
        if end_ms <= start_ms:
            end_ms = start_ms + 1
        body = "\n".join(l for l in (js_trim(x) for x in re.split(r"\r?\n", cue["text"])) if l)
        blocks.append(
            "%d\n%s --> %s\n%s\n" % (i + 1, format_srt_time(start_ms / 1000), format_srt_time(end_ms / 1000), body)
        )
    return "\n".join(blocks)


def edit_line(e: dict) -> str:
    return json.dumps(
        {k: e[k] for k in ("id", "before", "after", "time", "source", "cue_start", "cue_end", "file")},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def pending_edits_jsonl(session: Session):
    """아직 파일에 쓰지 않은 수정만 JSONL로 만든다."""
    pending = [e for e in session.edits if not e["written"]]
    text = "\n".join(edit_line(e) for e in pending)
    return (text + "\n" if text else ""), pending


def build_export_doc(session: Session):
    """원본 구조를 유지한 채 text와 review만 반영한 문서를 만든다."""
    doc = copy.deepcopy(session.doc)
    kind = session.shape["kind"]
    if kind == "object":
        raw_cues = doc[session.shape["key"]]
    elif kind == "single":
        raw_cues = [doc]
    else:
        raw_cues = doc
    for cue in session.cues:
        raw = raw_cues[cue["index"]]
        if not isinstance(raw, dict):
            continue
        raw["text"] = cue["text"]
        if cue["resolved"]:
            raw["review"] = {
                "status": "resolved",
                "source": cue["resolved"]["source"],
                "changed": cue["resolved"]["changed"],
                "before": cue["resolved"]["before"],
                "at": cue["resolved"]["at"],
            }
    return doc


def export_json_text(session: Session) -> str:
    doc = build_export_doc(session)
    if session.shape["kind"] == "jsonl":
        return "\n".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) for c in doc) + "\n"
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def export_names(file_name: str) -> dict:
    """불러온 파일 이름에서 저장할 파일 이름 세 개를 정한다."""
    base = re.sub(r"^.*[\\/]", "", str(file_name or "cues.json"))
    is_jsonl = bool(re.search(r"\.jsonl$", base, re.I))
    base = re.sub(r"\.(json|jsonl)$", "", base, flags=re.I)
    base = re.sub(r"\.cues$", "", base, flags=re.I)
    base = re.sub(r"\.corrected$", "", base, flags=re.I)
    if not base:
        base = "cues"
    return {
        "cues": base + ".corrected.cues." + ("jsonl" if is_jsonl else "json"),
        "srt": base + ".corrected.srt",
        "edits": "edits.jsonl",
    }


def carry_over(session: Session, previous: Session) -> dict:
    """전에 저장한 corrected 파일에서 완료 표시를 이어받는다.

    id가 같고, 그때의 검수 전 글자가 지금 글자와 같은 자막만 받는다. cues.json을 다시
    만들어 글자가 달라진 자막은 건너뛴다(편집자가 다시 봐야 한다).
    """
    applied = stale = 0
    for old in previous.cues:
        if not old["resolved"]:
            continue
        cue = session.find(old["id"])
        if cue is None or cue["resolved"] or old["baseline"] != cue["text"]:
            stale += 1
            continue
        cue["text"] = old["text"]
        cue["resolved"] = {
            "source": old["resolved"]["source"],
            "before": cue["baseline"],
            "at": old["resolved"]["at"],
            "changed": cue["text"] != cue["baseline"],
        }
        applied += 1
    return {"applied": applied, "stale": stale}


# --------------------------------------------------------------------------------------
# 저장
# --------------------------------------------------------------------------------------


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _append_text(path: Path, text: str) -> None:
    lead = ""
    if path.exists() and path.stat().st_size > 0:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                lead = "\n"
    with open(path, "a", encoding="utf-8", newline="") as f:
        f.write(lead + text)
        f.flush()
        os.fsync(f.fileno())


def save(session: Session, out_dir: Path) -> dict:
    """세 파일을 쓴다. edits.jsonl에는 아직 안 쓴 줄만 덧붙이므로 같은 줄이 두 번 들어가지 않는다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    names = export_names(session.file_name)
    _write_atomic(out_dir / names["cues"], export_json_text(session))
    _write_atomic(out_dir / names["srt"], render_srt(session.cues))
    text, pending = pending_edits_jsonl(session)
    if text:
        _append_text(out_dir / names["edits"], text)
        for e in pending:
            e["written"] = True
    return names


# --------------------------------------------------------------------------------------
# 서버
# --------------------------------------------------------------------------------------


class App:
    """서버 한 개가 다루는 것: 영상 하나, 자막 파일 하나, 저장 폴더 하나."""

    def __init__(self, video: Path, cues_path: Path, out_dir: Path):
        self.video = Path(video)
        self.cues_path = Path(cues_path)
        self.out_dir = Path(out_dir)
        self.lock = threading.Lock()
        self.session = load_cues(self.cues_path.read_text(encoding="utf-8"), self.cues_path.name)
        self.names = export_names(self.session.file_name)
        self.strip_tail = plain_endings(self.session.cues)
        self.saved_at = ""
        self.resume = {"applied": 0, "stale": 0}
        prev = self.out_dir / self.names["cues"]
        if prev.is_file() and prev.resolve() != self.cues_path.resolve():
            try:
                self.resume = carry_over(self.session, load_cues(prev.read_text(encoding="utf-8"), prev.name))
            except (OSError, ValueError) as e:
                print("전에 저장한 %s을(를) 읽지 못해 처음부터 시작합니다: %s" % (prev.name, e), file=sys.stderr)

    def public_cue(self, c: dict) -> dict:
        return {
            "id": c["id"],
            "start": c["start"],
            "end": c["end"],
            "speaker": c["speaker"],
            "text": c["text"],
            "level": c["confidence"],
            "flags": c["flags"],
            "reason": c["reason"],
            "options": option_groups(c, self.strip_tail),
            "baseline": c["baseline"],
            "was": c["was"],
            "fixes": c["fixes"],
            "suspect": is_suspect(c),
            "wide": is_wide(c),
            "done": bool(c["resolved"]),
            "changed": bool(c["resolved"] and c["resolved"]["changed"]),
        }

    def session_json(self) -> dict:
        with self.lock:
            ordered = sorted(self.session.cues, key=lambda c: (c["start"], c["index"]))
            return {
                "title": self.video.name,
                "video": "/video",
                "cues": [self.public_cue(c) for c in ordered],
                "progress": progress(self.session),
                "files": self.names,
                "savedAt": self.saved_at,
            }

    def confirm(self, cue_id: str, text: str) -> dict:
        with self.lock:
            cue = self.session.find(cue_id)
            if cue is None:
                raise KeyError("자막을 찾지 못했습니다: %s" % cue_id)
            result = resolve_cue(self.session, cue_id, text, source_for_text(cue, text, self.strip_tail))
            save(self.session, self.out_dir)  # OSError는 호출한 쪽에서 500으로 답한다
            self.saved_at = result["cue"]["resolved"]["at"]
            return {
                "ok": True,
                "cue": self.public_cue(result["cue"]),
                "textChanged": result["changed"],
                "progress": progress(self.session),
                "savedAt": self.saved_at,
            }

    def srt(self) -> str:
        with self.lock:
            return render_srt(self.session.cues)


class Handler(BaseHTTPRequestHandler):
    server_version = "subtitle-review/1"
    protocol_version = "HTTP/1.1"
    app = None  # make_server에서 채운다

    # -- 공통 ---------------------------------------------------------------------------
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: bytes, ctype: str, head: bool = False, extra=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _json(self, status: int, obj, head: bool = False) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", head)

    def _not_found(self, head: bool = False) -> None:
        self._json(404, {"error": "없는 주소입니다."}, head)

    # -- GET / HEAD -----------------------------------------------------------------------
    def do_GET(self):
        self._get(False)

    def do_HEAD(self):
        self._get(True)

    def _get(self, head: bool) -> None:
        # 경로는 글자 그대로만 비교한다. 정규화하지도, 파일 경로로 바꾸지도 않는다.
        path = urlsplit(self.path).path
        if path in STATIC:
            name, ctype = STATIC[path]
            try:
                body = (REVIEW_DIR / name).read_bytes()
            except OSError:
                return self._json(500, {"error": "화면 파일이 없습니다: " + name}, head)
            return self._send(200, body, ctype, head)
        if path == "/video":
            return self._video(head)
        if path == "/api/session":
            return self._json(200, self.app.session_json(), head)
        if path == "/srt":
            name = self.app.names["srt"]
            ascii_name = re.sub(r'[^A-Za-z0-9._-]', "_", name)
            disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, quote(name, safe=""))
            return self._send(
                200, self.app.srt().encode("utf-8"), "application/x-subrip; charset=utf-8", head,
                {"Content-Disposition": disp},
            )
        return self._not_found(head)

    def _video(self, head: bool) -> None:
        try:
            f = open(self.app.video, "rb")
        except OSError:
            return self._json(404, {"error": "영상을 열 수 없습니다."}, head)
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, status = 0, size - 1, 200
            m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", self.headers.get("Range") or "")
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:  # 끝에서 n바이트
                    n = int(m.group(2))
                    start = max(0, size - n) if n > 0 else size
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    return
                status = 206
            length = max(0, end - start + 1)
            ctype = mimetypes.guess_type(self.app.video.name)[0] or "video/mp4"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if head:
                return
            f.seek(start)
            left = length
            try:
                while left > 0:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                pass  # 브라우저가 탐색하면서 연결을 끊는 것은 정상이다
            if left > 0:
                self.close_connection = True

    # -- POST -----------------------------------------------------------------------------
    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self.close_connection = True
            return self._json(411, {"error": "Content-Length가 필요합니다."})
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self._json(413, {"error": "요청이 너무 큽니다."})
        raw = self.rfile.read(length)
        if path != "/api/confirm":
            return self._not_found()
        # 다른 사이트의 페이지가 이 서버로 몰래 저장 요청을 보내지 못하게 한다.
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != (self.headers.get("Host") or ""):
            return self._json(403, {"error": "이 화면에서 보낸 요청만 받습니다."})
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self._json(415, {"error": "application/json만 받습니다."})
        try:
            data = json.loads(raw.decode("utf-8"))
            cue_id, text = data["id"], data["text"]
            if not isinstance(cue_id, str) or not isinstance(text, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            return self._json(400, {"error": "id와 text가 필요합니다."})
        try:
            return self._json(200, self.app.confirm(cue_id, text))
        except KeyError as e:
            return self._json(404, {"error": e.args[0] if e.args else "자막을 찾지 못했습니다."})
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except OSError as e:
            return self._json(500, {"error": "저장하지 못했습니다: %s" % (e.strerror or e)})


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("ReviewHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def public_url(host: str, port: int) -> str:
    """편집자에게 알려 줄 주소. 0.0.0.0으로 열었으면 같은 네트워크에서 보이는 이 컴퓨터의 주소를 찾는다."""
    shown = host
    if host in ("0.0.0.0", ""):
        shown = ""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("192.0.2.1", 9))  # 패킷은 나가지 않는다. 바깥으로 나가는 쪽 주소만 알아낸다
                shown = s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            pass
        if not shown or shown.startswith("127.") or shown == "0.0.0.0":
            shown = socket.gethostname() or "127.0.0.1"
    return "http://%s:%d/" % (shown, port)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="자막 검수 화면 서버 (브라우저에서 영상과 함께 의심 자막을 확인하고 고친다)")
    ap.add_argument("video", help="영상 파일")
    ap.add_argument("cues", help="cues.json (finalize.py가 만든 파일, 또는 전에 저장한 X.corrected.cues.json)")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--host", default="127.0.0.1", help="기본은 이 컴퓨터에서만. 0.0.0.0이면 같은 네트워크의 다른 기기에서도 열린다")
    ap.add_argument("--out", help="저장 폴더 (기본: cues.json이 있는 폴더)")
    a = ap.parse_args(argv)

    video, cues_path = Path(a.video).expanduser(), Path(a.cues).expanduser()
    if not video.is_file():
        print("영상 파일이 없습니다: %s" % video, file=sys.stderr)
        return 2
    if not cues_path.is_file():
        print("자막 파일이 없습니다: %s" % cues_path, file=sys.stderr)
        return 2
    for name, _ in STATIC.values():
        if not (REVIEW_DIR / name).is_file():
            print("화면 파일이 없습니다: %s" % (REVIEW_DIR / name), file=sys.stderr)
            return 2
    out_dir = Path(a.out).expanduser() if a.out else cues_path.resolve().parent
    try:
        app = App(video.resolve(), cues_path.resolve(), out_dir.resolve())
    except (OSError, ValueError) as e:
        print("자막 파일을 읽지 못했습니다: %s" % e, file=sys.stderr)
        return 2
    try:
        server = make_server(app, a.host, a.port)
    except OSError as e:
        print("포트 %d을(를) 열지 못했습니다(%s). --port로 다른 번호를 주세요." % (a.port, e.strerror or e), file=sys.stderr)
        return 1

    print(public_url(a.host, server.server_address[1]), flush=True)
    p = progress(app.session)
    print(
        "자막 %d개, 의심 자막 %d개(확인 끝 %d개). 저장 폴더: %s (%s, %s, %s)"
        % (len(app.session.cues), p["total"], p["done"], app.out_dir, app.names["cues"], app.names["srt"], app.names["edits"]),
        file=sys.stderr,
    )
    if app.resume["applied"] or app.resume["stale"]:
        print(
            "전에 저장한 검수 %d개를 이어받았습니다. 글자가 달라져 건너뛴 것 %d개." % (app.resume["applied"], app.resume["stale"]),
            file=sys.stderr,
        )
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("같은 네트워크의 누구나 이 주소로 영상을 보고 자막을 고칠 수 있습니다. 검수가 끝나면 서버를 내리세요.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
