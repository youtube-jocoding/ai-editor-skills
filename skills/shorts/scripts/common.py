"""Shared helpers: time parsing, ffprobe, env loading, style defaults."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_STYLE = SKILL_DIR / "style.json"


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], check=True, capture_output=True, **kw)


def parse_time(text: str) -> float:
    """'12:30', '1:02:03.5', '750', '00:12:30:15' (needs fps elsewhere) -> seconds."""
    t = text.strip().replace(",", ".")
    parts = t.split(":")
    if not parts or len(parts) > 3:
        raise ValueError(f"cannot parse time: {text!r}")
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    return sec


def fmt_time(sec: float, decimals: int = 0) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    body = f"{s:0{2 + (decimals + 1 if decimals else 0)}.{decimals}f}"
    return f"{h}:{m:02d}:{body}" if h else f"{m:02d}:{body}"


def srt_time(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def slugify(text: str, fallback: str = "short") -> str:
    s = re.sub(r"[\\/:*?\"<>|\s]+", "_", text.strip())
    s = re.sub(r"[^\w가-힣\-]+", "", s).strip("_")
    return s[:48] or fallback


def ffprobe(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=codec_name,width,height,r_frame_rate,avg_frame_rate:format=duration", "-of", "json", path]).stdout
    d = json.loads(out)
    st = d["streams"][0]
    rate = Fraction(st.get("r_frame_rate") or st.get("avg_frame_rate") or "30/1")
    return {"width": int(st["width"]), "height": int(st["height"]), "fps": float(rate),
            "fps_num": rate.numerator, "fps_den": rate.denominator,
            "duration": float(d["format"]["duration"]), "codec": st.get("codec_name") or ""}


# Codecs Premiere Pro 26.2 showed as "Media offline" when the XML referenced them (checked 2026-11-12 with a
# YouTube AV1 download). VP9 downloads come from the same source and are treated the same way.
PREMIERE_UNREADABLE_CODECS = {"av1", "vp9", "vp8"}


def premiere_codec_warning(info: dict, src: Path) -> str | None:
    codec = (info.get("codec") or "").lower()
    if codec not in PREMIERE_UNREADABLE_CODECS:
        return None
    return (f"원본 영상의 코덱이 {codec.upper()}입니다. 프리미어가 이 코덱을 읽지 못해 XML을 열면 영상 클립이 "
            f"'미디어 오프라인'으로 뜹니다(제목과 자막은 정상). H.264로 바꾼 파일로 다시 만드세요: "
            f"ffmpeg -i \"{src.name}\" -c:v h264_videotoolbox -b:v 8M -c:a copy \"{src.stem}_h264.mp4\"")


def load_env(*paths: str | os.PathLike) -> list[str]:
    """Load KEY=VALUE lines into os.environ without printing values. Returns loaded key names."""
    loaded = []
    for p in paths:
        p = Path(p).expanduser()
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            if k and k not in os.environ:
                os.environ[k] = v.strip().strip('"').strip("'")
                loaded.append(k)
    return loaded


def load_style(path: str | os.PathLike | None = None, layout: str | None = None) -> dict:
    style = json.loads(Path(path or DEFAULT_STYLE).read_text(encoding="utf-8"))
    if layout:
        style["layout"] = layout
    lay = style["layouts"][style["layout"]]
    style["window"] = lay["window"]  # [x, y, w, h] on the canvas
    return style


class Timer:
    def __init__(self) -> None:
        self.steps: dict[str, float] = {}

    @contextmanager
    def step(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.steps[name] = round(self.steps.get(name, 0.0) + time.perf_counter() - t0, 2)
            print(f"  [{name}] {self.steps[name]:.2f}s", flush=True)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
