"""TTS providers for narration: MiniMax, ElevenLabs, Fish Audio.

Every provider exposes   synth(text, note, take, lang) -> (audio_bytes, file_ext, meta)
Keys and voice ids are read from environment variables only and are never printed or written to output files.

Director's notes ("[속삭이듯]", "[sarcastic]") are reduced to one canonical style and then expressed with the provider's own control:
    MiniMax     voice_setting.emotion          (speech-2.8-hd accepts happy / sad / angry / fearful / disgusted / surprised / calm)
    ElevenLabs  audio tag in front of the text  ([whispers], [sarcastic], [excited] ...; Eleven v4 / v3)
    Fish Audio  bracket cue in front of the text ([whispering], [sad] ...; s2.1-pro)  or a plain-language direction (drama-3)
"""
from __future__ import annotations
import binascii, os, re, time
import requests

ENV = {
    "minimax": {"key": "MINIMAX_API_KEY", "voice": "MINIMAX_VOICE_ID", "model": ("AIEDITOR_MINIMAX_MODEL", "speech-2.8-hd")},
    "elevenlabs": {"key": "ELEVENLABS_API_KEY", "voice": "ELEVENLABS_VOICE_ID", "model": ("AIEDITOR_ELEVENLABS_MODEL", "eleven_v4")},
    "fish": {"key": "FISH_AUDIO_API_KEY", "voice": "FISH_VOICE_ID", "model": ("AIEDITOR_FISH_MODEL", "s2.1-pro")},
}

# canonical style -> keywords found in a director's note (Korean or English)
STYLES = [
    ("whisper", ["속삭", "귓속말", "숨죽", "whisper", "hushed"]),
    ("sarcastic", ["비꼬", "빈정", "능청", "sarcas", "ironic", "mock"]),
    ("sad", ["슬프", "슬픔", "애도", "울먹", "침통", "먹먹", "쓸쓸", "sad", "mourn", "grief", "somber", "sombre"]),
    ("excited", ["신나", "하이프", "흥분", "텐션", "중계", "환호", "들뜬", "excite", "hype", "energetic"]),
    ("angry", ["화난", "화가", "분노", "격앙", "angry", "furious", "rage"]),
    ("tense", ["긴장", "서스펜스", "불안", "공포", "두려", "오싹", "소름", "tense", "tension", "suspens", "fear", "ominous", "menac"]),
    ("surprised", ["놀란", "놀라", "반전", "충격", "surpris", "shock", "reveal"]),
    ("curious", ["궁금", "의문", "질문", "curious", "question", "wonder"]),
    ("playful", ["유머", "장난", "익살", "웃기", "재치", "playful", "humor", "humour", "amused", "funny"]),
    ("calm", ["차분", "담담", "침착", "calm", "neutral", "plain"]),
]
MAP = {
    "minimax": {"whisper": "fearful", "sarcastic": "disgusted", "sad": "sad", "excited": "happy", "angry": "angry", "tense": "fearful",
                "surprised": "surprised", "curious": "surprised", "playful": "happy", "calm": "calm"},
    "elevenlabs": {"whisper": "[whispers]", "sarcastic": "[sarcastic]", "sad": "[sad, heavy voice]", "excited": "[excited]", "angry": "[angry]",
                   "tense": "[low, tense voice]", "surprised": "[surprised]", "curious": "[curious]", "playful": "[mischievously]", "calm": "[calm]"},
    "fish": {"whisper": "[whispering]", "sarcastic": "[sarcastic]", "sad": "[sad]", "excited": "[excited]", "angry": "[angry]",
             "tense": "[tense, suspenseful]", "surprised": "[surprised]", "curious": "[curious]", "playful": "[amused, playful]", "calm": "[calm]"},
}
INEXACT = {("minimax", "whisper"): "MiniMax speech-2.8-hd has no whisper emotion; sent 'fearful'",
           ("minimax", "sarcastic"): "MiniMax has no sarcasm emotion; sent 'disgusted'",
           ("minimax", "curious"): "MiniMax has no curious emotion; sent 'surprised'",
           ("minimax", "tense"): "MiniMax has no tension emotion; sent 'fearful'"}


def style_of(note: str | None) -> str | None:
    if not note: return None
    low = note.lower()
    for style, keys in STYLES:
        if any(k in low for k in keys): return style
    return None


def control_for(provider: str, note: str | None) -> dict:
    """What a director's note becomes for this provider: {"style", "control", "warning"} (control is a tag string or an emotion value)."""
    if not note: return {"style": None, "control": None, "warning": None}
    style = style_of(note)
    if style is None:
        # unknown note: bracket-cue providers take a short plain-language direction as-is; MiniMax has nothing to map it to
        if provider in ("elevenlabs", "fish") and re.fullmatch(r"[A-Za-z ,'\-]{2,60}", note):
            return {"style": "free", "control": f"[{note}]", "warning": None}
        return {"style": None, "control": None, "warning": f"director's note not mapped for {provider}: {note!r}"}
    return {"style": style, "control": MAP[provider][style], "warning": INEXACT.get((provider, style))}


class Provider:
    name = ""

    def __init__(self):
        e = ENV[self.name]
        self.key, self.voice = os.environ.get(e["key"], ""), os.environ.get(e["voice"], "")
        self.model = os.environ.get(e["model"][0], e["model"][1])
        missing = [n for n, v in ((e["key"], self.key), (e["voice"], self.voice)) if not v]
        if missing:
            raise SystemExit(f"[{self.name}] environment variable(s) not set: {', '.join(missing)}")

    def describe(self) -> dict:
        e = ENV[self.name]
        return {"provider": self.name, "model": self.model, "voice_env": e["voice"], "key_env": e["key"]}   # names only, never values

    def _redact(self, s: str) -> str:
        for secret in (self.key, self.voice):
            if secret: s = s.replace(secret, "***")
        return s

    def _post(self, url, **kw):
        last = None
        for attempt in range(4):
            try:
                r = requests.post(url, timeout=kw.pop("timeout", 300), **kw)
            except requests.exceptions.RequestException as ex:
                last = type(ex).__name__; time.sleep(4 * (attempt + 1)); continue
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code}"; time.sleep(6 * (attempt + 1)); continue
            return r
        raise RuntimeError(f"[{self.name}] request failed after retries: {last}")


class MiniMax(Provider):
    name = "minimax"

    def synth(self, text, note=None, take=1, lang="ko"):
        c = control_for(self.name, note)
        vs = {"voice_id": self.voice, "speed": 1, "vol": 1, "pitch": 0}
        if c["control"]: vs["emotion"] = c["control"]
        body = {"model": self.model, "text": text, "stream": False, "language_boost": {"ko": "Korean", "ja": "Japanese", "en": "English"}.get(lang, "auto"),
                "output_format": "hex", "voice_setting": vs, "audio_setting": {"sample_rate": 44100, "format": "wav", "channel": 1}}
        host = os.environ.get("MINIMAX_API_HOST", "https://api.minimax.io")
        for attempt in range(3):
            r = self._post(f"{host}/v1/t2a_v2", headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"}, json=body)
            j = r.json(); br = j.get("base_resp", {})
            if br.get("status_code") == 0:
                ex = j.get("extra_info", {})
                return binascii.unhexlify(j["data"]["audio"]), "wav", {"control": c, "usage_characters": ex.get("usage_characters"), "sent_text": text}
            if br.get("status_code") in (1002, 1039):          # rate limited
                time.sleep(8 * (attempt + 1)); continue
            break
        raise RuntimeError(self._redact(f"[minimax] {br}"))


class ElevenLabs(Provider):
    name = "elevenlabs"

    def synth(self, text, note=None, take=1, lang="ko"):
        c = control_for(self.name, note)
        sent = f"{c['control']} {text}" if c["control"] else text
        body = {"text": sent, "model_id": self.model, "seed": 1000 + take}          # a different seed per take gives a different reading
        if self.model != "eleven_multilingual_v2": body["language_code"] = lang
        r = self._post(f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice}", headers={"xi-api-key": self.key},
                       params={"output_format": os.environ.get("AIEDITOR_ELEVENLABS_FORMAT", "wav_48000")}, json=body)
        if r.status_code != 200: raise RuntimeError(self._redact(f"[elevenlabs] HTTP {r.status_code} {r.text[:200]}"))
        return r.content, "wav", {"control": c, "character_cost": r.headers.get("character-cost"), "sent_text": sent}


class Fish(Provider):
    name = "fish"

    def synth(self, text, note=None, take=1, lang="ko"):
        c = control_for(self.name, note)
        if c["control"] and self.model.startswith("drama") and note and c["style"] != "free":
            c = dict(c, control=f"[{DRAMA.get(c['style'], c['control'].strip('[]'))}]")
        sent = f"{c['control']} {text}" if c["control"] else text
        body = {"text": sent, "reference_id": self.voice, "format": "wav", "sample_rate": 44100, "latency": "normal", "normalize": True, "language": lang}
        r = self._post("https://api.fish.audio/v1/tts", headers={"Authorization": "Bearer " + self.key, "model": self.model, "Content-Type": "application/json"},
                       json=body, timeout=600)
        if r.status_code != 200: raise RuntimeError(self._redact(f"[fish] HTTP {r.status_code} {r.text[:200]}"))
        return r.content, "wav", {"control": c, "bytes": len(sent.encode()), "sent_text": sent}


DRAMA = {"whisper": "hushed, barely above a whisper", "sarcastic": "dripping with sarcasm, mock admiration", "sad": "somber, heavy-hearted, slow",
         "excited": "excited announcer, big energy", "angry": "furious, biting", "tense": "hushed, suspenseful, slowly building tension",
         "surprised": "stunned, dramatic reveal", "curious": "intrigued, teasing a cliffhanger", "playful": "deadpan, then amused", "calm": "calm, even, unhurried"}
PROVIDERS = {"minimax": MiniMax, "elevenlabs": ElevenLabs, "fish": Fish}


def get(name: str) -> Provider:
    if name not in PROVIDERS: raise SystemExit(f"unknown provider {name!r}; choose one of {', '.join(PROVIDERS)}")
    return PROVIDERS[name]()
