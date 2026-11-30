"""Shared helpers for the subtitle skill (no third-party imports here)."""
from __future__ import annotations
import hashlib, json, os, re, subprocess, unicodedata
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CLOUD_LEGS = ("scribe", "mai")
LOCAL_LEGS = ("whisper", "qwen")
# order = timing trust (first available timed leg becomes the timing spine)
SPINE_ORDER = ("scribe", "mai", "whisper")


def load_env(env_file: str | os.PathLike | None = None) -> None:
    """Load KEY=VALUE lines into os.environ. Existing variables win. Values are never printed."""
    cands = []
    if env_file:
        cands.append(Path(env_file).expanduser())
    if os.environ.get("AIEDITOR_ENV_FILE"):
        cands.append(Path(os.environ["AIEDITOR_ENV_FILE"]).expanduser())
    cands += [Path.cwd() / ".env", SKILL_DIR / ".env"]
    for p in cands:
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            v = v.strip().strip('"').strip("'")
            if k and v and k not in os.environ:
                os.environ[k] = v


_KEEP = re.compile(r"[^0-9a-z가-힣]")


def norm(text: str) -> str:
    """Comparison key: NFKC + lowercase, keep Hangul syllables / digits / Latin only."""
    return _KEEP.sub("", unicodedata.normalize("NFKC", text or "").lower())


def file_sha(path: Path, n: int = 12) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()[:n]


def text_sha(text: str, n: int = 8) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:n]


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def extract_audio(src: Path, dst: Path, *, sr: int = 16000, channels: int = 1,
                  start: float | None = None, end: float | None = None) -> Path:
    """Cut [start, end) of src into a PCM wav. Cached by destination path."""
    if dst.exists() and dst.stat().st_size > 1000:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    if end is not None:
        cmd += ["-t", f"{end - (start or 0.0):.3f}"]
    cmd += ["-i", str(src), "-vn", "-ac", str(channels), "-ar", str(sr), "-c:a", "pcm_s16le", str(dst)]
    subprocess.run(cmd, check=True)
    return dst


def load_glossary(path: str | os.PathLike | None) -> list[str]:
    """Glossary file: one term per line; '#' comments; optional 'wrong => right' lines are
    kept whole for the judge but only the right-hand side is used for ASR biasing."""
    if not path:
        return []
    terms = []
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "=>" in line:
            line = line.split("=>", 1)[1].strip()
        if line and line not in terms:
            terms.append(line)
    return terms


def load_leg(path: Path) -> dict:
    d = json.loads(Path(path).read_text())
    words = []
    for w in d.get("words") or []:
        t = (w.get("text") or w.get("word") or "").strip()
        if not t or w.get("start") is None:
            continue
        if w.get("type") and w["type"] != "word":
            continue
        s = float(w["start"]); e = float(w.get("end", s))
        item = {"start": s, "end": max(e, s), "text": t}
        for k in ("speaker", "logprob", "prob"):
            if w.get(k) is not None:
                item[k] = w[k]
        words.append(item)
    words.sort(key=lambda w: w["start"])
    d["words"] = words
    return d


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    tmp.replace(path)
