"""Automatic scoring of TTS takes for narration.

  cer   ASR round trip: transcribe the take, compare with what was sent (character error rate, Hangul/letters/digits only)
  rate  speaking rate (syllables per second, edge silence removed) against the narrator's real pace
  sim   speaker similarity (ECAPA cosine to the centroid of real narrator clips), only if speechbrain + reference clips exist

ASR backends: "mlx" (mlx-whisper, Apple Silicon, local), "scribe" (ElevenLabs Scribe API, needs ELEVENLABS_API_KEY), "none".
"auto" picks mlx when importable, else scribe when the key is set, else none.
"""
from __future__ import annotations
import io, json, math, os, re, subprocess, unicodedata
from pathlib import Path
import numpy as np
import soundfile as sf

from textprep import Pron, count_units

_NUM = Pron(None, "ko")


def read_audio(data_or_path) -> tuple[np.ndarray, int]:
    """bytes or path -> mono float32. Falls back to ffmpeg for headers soundfile cannot read (e.g. streamed WAV)."""
    try:
        src = io.BytesIO(data_or_path) if isinstance(data_or_path, (bytes, bytearray)) else str(data_or_path)
        x, sr = sf.read(src, dtype="float32", always_2d=True)
        return x.mean(1), sr
    except Exception:
        inp = ["-i", "pipe:0"] if isinstance(data_or_path, (bytes, bytearray)) else ["-i", str(data_or_path)]
        p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", *inp, "-ac", "1", "-f", "wav", "-c:a", "pcm_s16le", "pipe:1"],
                           input=data_or_path if isinstance(data_or_path, (bytes, bytearray)) else None, capture_output=True, check=True)
        x, sr = sf.read(io.BytesIO(p.stdout), dtype="float32", always_2d=True)
        return x.mean(1), sr


def speech_bounds(x: np.ndarray, sr: int) -> tuple[int, int]:
    """first / last sample of speech (10 ms RMS above max(-52 dBFS, p95 - 40 dB))"""
    h = max(1, int(0.01 * sr)); n = len(x) // h
    if n < 3: return 0, len(x)
    db = 20 * np.log10(np.sqrt(np.mean(x[:n * h].reshape(n, h) ** 2, 1)) + 1e-9)
    on = np.flatnonzero(db > max(-52.0, np.percentile(db, 95) - 40))
    if len(on) == 0: return 0, len(x)
    return int(on[0] * h), int(min(len(x), (on[-1] + 1) * h))


def trim(x: np.ndarray, sr: int, lead: float = 0.04, tail: float = 0.10) -> np.ndarray:
    a, b = speech_bounds(x, sr)
    y = x[max(0, a - int(lead * sr)):min(len(x), b + int(tail * sr))].copy()
    f = max(1, int(0.006 * sr)); r = np.linspace(0, 1, f, dtype=np.float32)
    if len(y) > 2 * f: y[:f] *= r; y[-f:] *= r[::-1]
    return y


def speech_rms_db(x: np.ndarray, sr: int) -> float:
    h = max(1, int(0.02 * sr)); n = len(x) // h
    e = np.sqrt(np.mean(x[:n * h].reshape(n, h) ** 2, 1) + 1e-12); db = 20 * np.log10(e + 1e-9)
    act = e[db > np.percentile(db, 95) - 25]
    return float(20 * np.log10(np.sqrt(np.mean(act ** 2)) + 1e-9))


def norm_text(t: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣぀-ヿ一-鿿]", "", unicodedata.normalize("NFC", t)).lower()


def cer(ref: str, hyp: str) -> float:
    r, h = norm_text(ref), norm_text(hyp); d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]; d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1])); prev = cur
    return d[len(h)] / max(1, len(r))


def round_trip_cer(text: str, spoken: str, hyp: str, lang: str = "ko", pron: Pron | None = None) -> float:
    """min CER over the written and the spoken form; digits in the ASR output are read out first (3초 == 삼 초),
    and glossary aliases (known mis-hearings of a name) are mapped back to the canonical term."""
    if pron is not None: hyp = pron.unalias(hyp)
    hyps = [hyp] + ([_NUM.apply(hyp)[0]] if lang == "ko" else [])
    return min(cer(r, h) for r in {text, spoken} for h in hyps)


# ------------------------------------------------------------------ ASR
class ASR:
    def __init__(self, backend: str = "auto", lang: str = "ko"):
        self.lang, self.backend, self._mlx = lang, backend, None
        if backend in ("auto", "mlx"):
            try:
                import mlx_whisper  # noqa: F401
                self._mlx = mlx_whisper; self.backend = "mlx"
            except Exception:
                if backend == "mlx": raise SystemExit("mlx-whisper is not installed (pip install mlx-whisper) or this is not Apple Silicon")
        if self.backend == "auto":
            self.backend = "scribe" if os.environ.get("ELEVENLABS_API_KEY") else "none"
        if self.backend == "scribe" and not os.environ.get("ELEVENLABS_API_KEY"):
            raise SystemExit("ASR backend 'scribe' needs ELEVENLABS_API_KEY")

    def transcribe(self, path) -> dict | None:
        """-> {"text", "words": [{"w","s","e"}]} or None when ASR is off"""
        if self.backend == "none": return None
        if self.backend == "mlx":
            r = self._mlx.transcribe(str(path), path_or_hf_repo=os.environ.get("AIEDITOR_WHISPER_MODEL", "mlx-community/whisper-large-v3-mlx"),
                                     language=self.lang, condition_on_previous_text=False, temperature=0.0, word_timestamps=True)
            words = [{"w": w["word"].strip(), "s": round(float(w["start"]), 3), "e": round(float(w["end"]), 3)} for g in r.get("segments", []) for w in g.get("words", [])]
            return {"text": r["text"].strip(), "words": words}
        import requests
        key = os.environ["ELEVENLABS_API_KEY"]; last = ""
        for model in (os.environ.get("AIEDITOR_SCRIBE_MODEL", "scribe_v3"), "scribe_v2"):
            with open(path, "rb") as f:
                r = requests.post("https://api.elevenlabs.io/v1/speech-to-text", headers={"xi-api-key": key}, files={"file": (Path(path).name, f, "audio/wav")},
                                  data={"model_id": model, "language_code": self.lang, "timestamps_granularity": "word", "tag_audio_events": "false"}, timeout=300)
            if r.status_code == 200:
                j = r.json()
                words = [{"w": w["text"], "s": round(float(w["start"]), 3), "e": round(float(w["end"]), 3)} for w in j.get("words", []) if w.get("type", "word") == "word"]
                return {"text": (j.get("text") or "").strip(), "words": words}
            last = f"HTTP {r.status_code}"
        raise RuntimeError(f"[scribe] transcription failed: {last}")


# ------------------------------------------------------------------ speaker similarity (optional)
class Speaker:
    """ECAPA (speechbrain/spkrec-ecapa-voxceleb) cosine to the centroid of real narrator clips in `ref_dir` (wav files)."""

    def __init__(self, ref_dir: str | None, cache_dir: Path):
        self.ok, self.why = False, ""
        if not ref_dir or not Path(ref_dir).is_dir():
            self.why = "no reference folder (set AIEDITOR_NARRATION_REF_DIR or --ref-dir to a folder of real narrator wav clips)"; return
        refs = sorted(Path(ref_dir).glob("*.wav"))
        if len(refs) < 3:
            self.why = f"need at least 3 wav clips in {ref_dir}"; return
        try:
            import torch
            from speechbrain.inference.speaker import EncoderClassifier
        except Exception as e:
            self.why = f"speechbrain/torch not available ({type(e).__name__})"; return
        self.torch = torch
        self.model = EncoderClassifier.from_hparams(source="speechbrain/spkrec-ecapa-voxceleb", savedir=os.path.expanduser("~/.cache/speechbrain/ecapa"), run_opts={"device": "cpu"})
        cp = cache_dir / "ref_embeddings.json"; cache = json.loads(cp.read_text()) if cp.exists() else {}
        embs = []
        for r in refs:
            k = f"{r}:{r.stat().st_size}"
            if k not in cache: cache[k] = self._emb(*read_audio(r)).tolist()
            embs.append(cache[k])
        cache_dir.mkdir(parents=True, exist_ok=True); cp.write_text(json.dumps(cache))
        c = np.mean(np.array(embs), 0); self.cent = c / np.linalg.norm(c); self.n = len(refs); self.ok = True
        # how similar the real clips are to their own centroid (leave-one-out): the realistic ceiling for a clone
        E = np.array(embs); loo = [(E.sum(0) - e) / (len(E) - 1) for e in E]
        self.ceiling = float(np.mean([np.dot(e, l / np.linalg.norm(l)) for e, l in zip(E, loo)]))

    def _emb(self, x, sr):
        if sr != 16000:
            n = int(len(x) * 16000 / sr); x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
        with self.torch.no_grad():
            e = self.model.encode_batch(self.torch.from_numpy(x).unsqueeze(0)).squeeze().numpy()
        return e / np.linalg.norm(e)

    def score(self, x, sr) -> float | None:
        return float(np.dot(self._emb(x, sr), self.cent)) if self.ok else None


# ------------------------------------------------------------------ composite
def composite(cer_v, rate, sim, target_rate, sim_ceiling=None, cer_full=0.10, rate_full=1.35, sim_span=0.12) -> tuple[float, dict]:
    """0..1, higher is better. Weights: pronunciation 0.6, pace 0.2, speaker 0.2 (re-normalised over the parts that exist)."""
    parts, w = {}, {}
    if cer_v is not None: parts["cer"] = min(1.0, cer_v / cer_full); w["cer"] = 0.6
    if rate is not None and target_rate: parts["rate"] = min(1.0, abs(math.log(max(rate, 1e-6) / target_rate)) / math.log(rate_full)); w["rate"] = 0.2
    if sim is not None and sim_ceiling: parts["sim"] = float(np.clip((sim_ceiling - 0.03 - sim) / sim_span, 0, 1)); w["sim"] = 0.2
    if not w: return 0.5, parts
    return round(1.0 - sum(parts[k] * w[k] for k in w) / sum(w.values()), 4), {k: round(v, 3) for k, v in parts.items()}


def score_take(path, text, spoken, lang, asr: ASR, spk: Speaker | None, target_rate, pron: Pron | None = None) -> dict:
    x, sr = read_audio(path); a, b = speech_bounds(x, sr); core = max(1e-3, (b - a) / sr)
    units = count_units(spoken, lang)
    out = {"dur": round(len(x) / sr, 3), "speech_dur": round(core, 3), "rate": round(units / core, 2) if units else None, "lead": round(a / sr, 3)}
    tr = asr.transcribe(path)
    if tr is not None:
        out["asr"] = tr["text"]; out["cer"] = round(round_trip_cer(text, spoken, tr["text"], lang, pron), 4); out["words"] = tr["words"]
    else:
        out["cer"] = None
    out["sim"] = None if spk is None or not spk.ok else round(spk.score(x, sr), 4)
    out["score"], out["penalties"] = composite(out["cer"], out["rate"], out["sim"], target_rate, getattr(spk, "ceiling", None))
    if np.abs(x).max() < 1e-3 or core < 0.25: out["score"] = 0.0; out["silent"] = True
    return out
