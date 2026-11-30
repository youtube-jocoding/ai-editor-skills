#!/usr/bin/env python3
"""Turn human range notes into jobs.

Two inputs are understood:

1. Memo lines (chat / text file), one Short per line:
       영상명 12:30-13:05 제목
       라이어 20:36~21:36 (주인공이 거짓말을 들키는 순간)
       좋은친구들 0:05-0:15 + 0:38-0:49 + 1:20-1:31 소재 자체가 패드립인 영화
   Several ranges joined with "+" or "," become one Short cut together in order.
   Times: M:SS, H:MM:SS, optional decimals. Separator: - ~ – —.

2. A Premiere marker export (Markers panel > export CSV; tab- or comma-separated,
   UTF-16 or UTF-8). Each marker with a duration becomes one job; the marker
   name (or description) is the title.

    python memo.py --memo "라이어 20:36-21:36 제목" --video-dir ./videos
    python memo.py --memo-file memos.txt --video-dir ./videos
    python memo.py --markers markers.csv --video master.mp4 --fps 30
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import unicodedata
from pathlib import Path

from common import fmt_time, parse_time

TIME = r"(?:\d{1,2}:)?\d{1,3}:\d{2}(?:[.,]\d+)?"
RANGE_RE = re.compile(rf"({TIME})\s*[-~–—]\s*({TIME})")
VIDEO_EXT = {".mp4", ".mov", ".mxf", ".mkv", ".m4v", ".webm"}


def _norm(s: str) -> str:
    return re.sub(r"[\s_\-\[\]()≪≫《》<>.,!?~'\"]+", "", unicodedata.normalize("NFC", s)).lower()


def parse_memo_line(line: str) -> dict | None:
    """'영상명 12:30-13:05 제목' -> {"name", "segments": [[s, e]], "title", "raw"}"""
    raw = line.strip()
    if not raw or raw.startswith("#"):
        return None
    ranges = list(RANGE_RE.finditer(raw))
    if not ranges:
        return None
    segments = []
    for m in ranges:
        s, e = parse_time(m.group(1)), parse_time(m.group(2))
        if e <= s:
            raise ValueError(f"range end must be after start: {m.group(0)!r} in {raw!r}")
        segments.append([round(s, 3), round(e, 3)])
    name = raw[: ranges[0].start()].strip(" \t:|-")
    title = raw[ranges[-1].end():].strip()
    title = re.sub(r"^[\s:|,+\-]+", "", title)
    if len(title) >= 2 and title[0] in "([（" and title[-1] in ")]）":
        title = title[1:-1].strip()
    return {"name": name, "segments": segments, "title": title, "raw": raw}


def resolve_video(name: str, video_dir: Path | None, explicit: Path | None = None) -> Path | None:
    """Find the file for a memo's 영상명. Exact path > stem contains name > sidecar title match."""
    if explicit:
        return explicit
    p = Path(name).expanduser()
    if p.is_file():
        return p
    if not video_dir or not name:
        return None
    key = _norm(name)
    cands = [f for f in sorted(video_dir.iterdir()) if f.suffix.lower() in VIDEO_EXT]
    hits = [f for f in cands if key and key in _norm(f.stem)]
    if not hits:  # yt-dlp style sidecar: <id>.info.json with "title"/"tags"
        for f in cands:
            info = f.with_suffix(".info.json")
            if info.is_file():
                try:
                    d = json.loads(info.read_text(encoding="utf-8"))
                except Exception:
                    continue
                hay = _norm(str(d.get("title", "")) + " ".join(map(str, d.get("tags") or [])))
                if key in hay:
                    hits.append(f)
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise ValueError(f"영상명 {name!r} matches several files: {[h.name for h in hits]}")
    return None


# ---------------------------------------------------------------------------
# Premiere marker CSV
# ---------------------------------------------------------------------------

HEADER_ALIASES = {
    "name": {"marker name", "name", "마커 이름", "이름"},
    "desc": {"description", "comments", "comment", "설명", "주석"},
    "in": {"in", "start", "시작"},
    "out": {"out", "end", "종료", "끝"},
    "dur": {"duration", "지속 시간", "길이"},
    "type": {"marker type", "type", "마커 유형", "유형"},
}


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-16", "utf-8-sig", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    return data.decode("utf-8", errors="replace")


def timecode_to_seconds(tc: str, fps: float) -> float:
    """HH:MM:SS:FF / HH;MM;SS;FF (drop-frame treated as wall-clock approx) or M:SS(.ms)."""
    tc = tc.strip()
    parts = re.split(r"[:;]", tc)
    if len(parts) == 4:
        h, m, s, f = (int(x) for x in parts)
        nominal = round(fps)
        frames = ((h * 60 + m) * 60 + s) * nominal + f
        if ";" in tc and nominal in (30, 60):  # drop-frame
            drop = 2 * (nominal // 30)
            total_min = h * 60 + m
            frames -= drop * (total_min - total_min // 10)
        return frames / fps
    return parse_time(tc)


def parse_marker_csv(path: Path, fps: float, name_filter: str | None = None) -> list[dict]:
    text = _read_text(path)
    first = text.splitlines()[0] if text.strip() else ""
    delim = "\t" if first.count("\t") >= first.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    col = {}
    for key, names in HEADER_ALIASES.items():
        for i, h in enumerate(header):
            if h in names:
                col[key] = i
                break
    if "in" not in col:
        raise ValueError(f"marker CSV needs an In/Start column, got header {rows[0]}")
    jobs = []
    for r in rows[1:]:
        if not r or len(r) <= col["in"] or not r[col["in"]].strip():
            continue
        get = lambda k: (r[col[k]].strip() if k in col and col[k] < len(r) else "")
        start = timecode_to_seconds(get("in"), fps)
        end = timecode_to_seconds(get("out"), fps) if get("out") else start
        if end <= start and get("dur"):
            end = start + timecode_to_seconds(get("dur"), fps)
        if end - start < 1.0:  # point markers are not ranges
            continue
        label = " ".join(x for x in (get("name"), get("desc")) if x)
        if name_filter and name_filter.lower() not in (label + " " + get("type")).lower():
            continue
        title = re.sub(r"^\s*(쇼츠|shorts?)\s*[:\-|]?\s*", "", get("name") or get("desc"), flags=re.I)
        jobs.append({"name": "", "segments": [[round(start, 3), round(end, 3)]],
                     "title": title or get("desc"),
                     "raw": f"{fmt_time(start)}-{fmt_time(end)} {label}".strip()})
    return jobs


def collect_jobs(args) -> list[dict]:
    jobs: list[dict] = []
    for line in (args.memo or []):
        j = parse_memo_line(line)
        if j:
            jobs.append(j)
    if getattr(args, "memo_file", None):
        for line in Path(args.memo_file).read_text(encoding="utf-8").splitlines():
            j = parse_memo_line(line)
            if j:
                jobs.append(j)
    if getattr(args, "markers", None):
        fps = args.fps
        if not fps and args.video:
            from common import ffprobe
            fps = ffprobe(Path(args.video))["fps"]
        jobs += parse_marker_csv(Path(args.markers), fps or 30.0, getattr(args, "marker_filter", None))
    video_dir = Path(args.video_dir) if getattr(args, "video_dir", None) else None
    explicit = Path(args.video) if getattr(args, "video", None) else None
    for j in jobs:
        v = resolve_video(j["name"], video_dir, explicit)
        j["source"] = str(v.resolve()) if v else None
    return jobs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--memo", action="append", help="memo line (repeatable)")
    ap.add_argument("--memo-file")
    ap.add_argument("--markers", help="Premiere marker CSV export")
    ap.add_argument("--marker-filter", help="keep only markers whose name/description/type contains this text")
    ap.add_argument("--video", help="video file (required for --markers; optional override for memos)")
    ap.add_argument("--video-dir", help="folder searched for the memo's 영상명")
    ap.add_argument("--fps", type=float, help="timecode fps for marker CSV (default: probe --video)")
    args = ap.parse_args()
    print(json.dumps(collect_jobs(args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
