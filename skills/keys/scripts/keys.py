#!/usr/bin/env python3
"""서비스 키와 복제 음성 ID를 ~/.hermes/.env 에 넣는다.

표준 라이브러리만 쓴다. 값은 화면에 찍지 않는다. 넣기 전에 그 서비스에 한 번 물어 맞는 값인지 본다
(모두 요금이 들지 않는 조회다). 끝낼 때 값이 하나라도 바뀌었으면 10, 아니면 0 을 돌려준다.
"""
import getpass
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

# (이름, 종류, 부르는 말, 받는 곳, 쓰는 곳)
ITEMS = [
    ("ELEVENLABS_API_KEY", "key", "ElevenLabs 키",
     "elevenlabs.io 로그인 > 왼쪽 아래 프로필 > API Keys > Create Key", "자막·쇼츠의 받아쓰기(Scribe v3), 나레이션 대조, ElevenLabs 목소리"),
    ("OPENROUTER_API_KEY", "key", "OpenRouter 키",
     "openrouter.ai/settings/keys > Create Key (Credits 에 금액을 충전해 둔다)", "자막의 두 번째 받아쓰기(MAI-Transcribe-2)"),
    ("GEMINI_API_KEY", "key", "Gemini 키",
     "aistudio.google.com/apikey > Create API key", "쇼츠 강조 자막 고르기의 예비(없어도 됨)"),
    ("MINIMAX_API_KEY", "key", "MiniMax 키",
     "platform.minimax.io 로그인 > API Keys > Create new secret key", "MiniMax 목소리"),
    ("MINIMAX_VOICE_ID", "id", "MiniMax 복제 음성 ID",
     "MiniMax 에서 목소리를 복제할 때 정한 voice_id", "MiniMax 목소리"),
    ("FISH_AUDIO_API_KEY", "key", "Fish Audio 키",
     "fish.audio 로그인 > API > API Keys > Create", "Fish 목소리"),
    ("FISH_VOICE_ID", "id", "Fish 복제 음성 ID",
     "fish.audio 에서 만든 내 음성의 페이지 주소 끝에 있는 32자", "Fish 목소리"),
    ("ELEVENLABS_VOICE_ID", "id", "ElevenLabs 복제 음성 ID",
     "elevenlabs.io > Voices > 내 음성의 점 세 개 > Copy voice ID", "ElevenLabs 목소리"),
    ("SUME_API_KEY", "key", "Sume 키",
     "sume.com 로그인 > Dashboard > API keys > 새 키 (전체 값은 한 번만 보인다)", "웹툰 컷 영상(Seedance)"),
    ("NARRATION_PROVIDER", "choice", "나레이션에 기본으로 쓸 서비스",
     "minimax, fish, elevenlabs 중 하나", "서비스를 말하지 않고 나레이션을 시켰을 때"),
]
NAMES = [i[0] for i in ITEMS]
PROVIDERS = {"minimax": ("MINIMAX_API_KEY", "MINIMAX_VOICE_ID"),
             "fish": ("FISH_AUDIO_API_KEY", "FISH_VOICE_ID"),
             "elevenlabs": ("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID")}
LINE = re.compile(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$")


def read_env(path):
    env = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8", errors="ignore"):
            m = LINE.match(line.rstrip("\n"))
            if m:
                env[m.group(1)] = m.group(2).strip().strip("\"'")
    return env


def put_env(path, key, val):
    lines = open(path, encoding="utf-8", errors="ignore").read().splitlines() if os.path.exists(path) else []
    lines = [l for l in lines if not re.match(r"\s*(?:export\s+)?" + re.escape(key) + r"=", l)]
    lines.append("%s=%s" % (key, val))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def http(url, headers, data=None):
    """(상태 코드, 본문). 연결하지 못하면 (None, 오류 이름)."""
    req = urllib.request.Request(url, headers=headers, data=json.dumps(data).encode() if data is not None else None)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        r = urllib.request.urlopen(req, timeout=20)
        return r.status, r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "ignore")
    except Exception as e:  # 네트워크 문제
        return None, type(e).__name__


def minimax_voices(key):
    code, body = http("https://api.minimax.io/v1/get_voice", {"Authorization": "Bearer " + key}, {"voice_type": "voice_cloning"})
    if code is None:
        return None, None
    try:
        d = json.loads(body)
    except ValueError:
        return None, None
    return (d.get("base_resp") or {}).get("status_code"), [v.get("voice_id") for v in (d.get("voice_cloning") or [])]


def check(name, val, env):
    """('ok' | 'bad' | 'unknown', 설명). 요금이 들지 않는 조회만 한다."""
    if name == "ELEVENLABS_API_KEY":
        code, body = http("https://api.elevenlabs.io/v1/user", {"xi-api-key": val})
        if code == 200: return "ok", "ElevenLabs가 받아들였습니다"
        if code == 401 and "missing_permissions" in body: return "unknown", "권한을 제한한 키라 계정 조회는 막혀 있습니다"
        if code == 401: return "bad", "ElevenLabs가 이 키를 받아들이지 않았습니다"
    elif name == "OPENROUTER_API_KEY":
        code, body = http("https://openrouter.ai/api/v1/key", {"Authorization": "Bearer " + val})
        if code == 200: return "ok", "OpenRouter가 받아들였습니다"
        if code == 401: return "bad", "OpenRouter가 이 키를 받아들이지 않았습니다"
    elif name == "GEMINI_API_KEY":
        code, body = http("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", {"x-goog-api-key": val})
        if code == 200: return "ok", "Google이 받아들였습니다"
        if code in (400, 401, 403): return "bad", "Google이 이 키를 받아들이지 않았습니다"
    elif name == "FISH_AUDIO_API_KEY":
        code, body = http("https://api.fish.audio/wallet/self/api-credit", {"Authorization": "Bearer " + val})
        if code == 200: return "ok", "Fish Audio가 받아들였습니다"
        if code == 401: return "bad", "Fish Audio가 이 키를 받아들이지 않았습니다"
    elif name == "SUME_API_KEY":
        code, body = http("https://api.sume.com/v1/open/balance", {"Authorization": "Bearer " + val})
        if code == 200: return "ok", "Sume가 받아들였습니다"
        if code in (401, 403): return "bad", "Sume가 이 키를 받아들이지 않았습니다"
    elif name == "MINIMAX_API_KEY":
        st, _ = minimax_voices(val)
        if st == 0: return "ok", "MiniMax가 받아들였습니다"
        if st == 1004: return "bad", "MiniMax가 이 키를 받아들이지 않았습니다"
        code = st
    elif name == "MINIMAX_VOICE_ID":
        key = env.get("MINIMAX_API_KEY")
        if not key: return "unknown", "MiniMax 키가 아직 없어 확인하지 못했습니다"
        st, ids = minimax_voices(key)
        if st == 0 and val in (ids or []): return "ok", "이 계정의 복제 음성 목록에 있습니다"
        if st == 0: return "bad", "이 계정의 복제 음성 목록에 없습니다(있는 것: %s)" % (", ".join(ids) or "없음")
        code = st
    elif name == "FISH_VOICE_ID":
        key = env.get("FISH_AUDIO_API_KEY")
        if not key: return "unknown", "Fish Audio 키가 아직 없어 확인하지 못했습니다"
        code, body = http("https://api.fish.audio/model/" + val, {"Authorization": "Bearer " + key})
        if code == 200: return "ok", "Fish Audio에 이 음성이 있습니다"
        if code in (400, 404, 422): return "bad", "Fish Audio에 이 ID의 음성이 없습니다"
    elif name == "ELEVENLABS_VOICE_ID":
        key = env.get("ELEVENLABS_API_KEY")
        if not key: return "unknown", "ElevenLabs 키가 아직 없어 확인하지 못했습니다"
        code, body = http("https://api.elevenlabs.io/v1/voices/" + val, {"xi-api-key": key})
        if code == 200: return "ok", "ElevenLabs에 이 음성이 있습니다"
        if code in (400, 404, 422): return "bad", "ElevenLabs에 이 ID의 음성이 없습니다"
    elif name == "NARRATION_PROVIDER":
        if val not in PROVIDERS: return "bad", "minimax, fish, elevenlabs 중 하나여야 합니다"
        k, v = PROVIDERS[val]
        miss = [n for n in (k, v) if not env.get(n)]
        if miss: return "unknown", "이 서비스에 필요한 값이 아직 없습니다: " + ", ".join(miss)
        return "ok", "이 서비스의 키와 음성 ID가 들어 있습니다"
    else:
        return "unknown", "확인 방법이 없는 이름입니다"
    return "unknown", "서비스에 묻지 못했습니다(%s). 인터넷 연결을 확인하세요" % code


def ask(label, hidden):
    try:
        if hidden:
            v = getpass.getpass("   %s (붙여 넣어도 보이지 않습니다. Enter = 건너뛰기): " % label)
        else:
            v = input("   %s (Enter = 건너뛰기): " % label)
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    return v.strip().strip("\"'").strip()


def dialog_tk(msg, hidden, wait):
    """macOS 가 아닌 곳(Windows, Linux)의 입력창. tkinter 는 파이썬에 들어 있다. (값 | None)"""
    try:
        import tkinter as tk
    except Exception:
        return None
    out = {"v": None}
    try:
        root = tk.Tk()
    except Exception:
        return None
    root.title("키 입력")
    root.attributes("-topmost", True)
    tk.Label(root, text=msg, justify="left", wraplength=460, padx=16, pady=12).pack()
    ent = tk.Entry(root, width=56, show="*" if hidden else "")
    ent.pack(padx=16); ent.focus_set()
    def save(*_):
        out["v"] = ent.get(); root.destroy()
    row = tk.Frame(root); row.pack(pady=12)
    tk.Button(row, text="취소", width=10, command=root.destroy).pack(side="left", padx=6)
    tk.Button(row, text="저장", width=10, command=save).pack(side="left", padx=6)
    root.bind("<Return>", save)
    root.after(wait * 1000, lambda: root.winfo_exists() and root.destroy())
    root.mainloop()
    v = (out["v"] or "").strip().strip("\"'").strip()
    return v or None


def dialog(label, where, hidden, note=""):
    """이 컴퓨터 화면에 입력창을 띄운다. (값 | None=취소·시간 초과). 값은 어디에도 찍지 않는다."""
    wait = int(os.environ.get("TEAM_KEYS_DIALOG_TIMEOUT", "300"))
    msg = "%s\n\n받는 곳: %s%s\n\n이 창에 붙여 넣고 저장을 누르세요. 값은 이 컴퓨터의 Hermes 키 파일(.env)에만 적힙니다." % (label, where, ("\n\n" + note) if note else "")
    if sys.platform != "darwin" or os.environ.get("KEYS_DIALOG") == "tk":
        return dialog_tk(msg, hidden, wait)
    script = [
        "on run argv",
        "  set r to display dialog (item 1 of argv) default answer \"\" %sbuttons {\"취소\", \"저장\"} default button \"저장\" cancel button \"취소\" with title \"키 입력\" giving up after %d" % ("with hidden answer " if hidden else "", wait),
        "  if gave up of r then return \"__GAVE_UP__\"",
        "  return text returned of r",
        "end run",
    ]
    args = ["/usr/bin/osascript"]
    for line in script:
        args += ["-e", line]
    try:
        r = subprocess.run(args + [msg], capture_output=True, text=True, timeout=wait + 30)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    v = r.stdout.strip().strip("\"'").strip()
    return None if v in ("", "__GAVE_UP__") else v


def run_dialog(path, env, only):
    """에이전트가 부르는 방식: 이름마다 입력창을 띄우고, 맞는 값이면 적는다. 결과만 찍는다."""
    if not only:
        print("이름을 하나 이상 적습니다. 쓸 수 있는 이름: " + ", ".join(NAMES)); return 2
    changed = 0
    for name, kind, label, where, used in ITEMS:
        if name not in only:
            continue
        note = ""
        for attempt in range(3):
            val = dialog(label, where, hidden=(kind == "key"), note=note)
            if not val:
                print("%s: 입력창이 취소되었거나 시간이 지나 넣지 않았습니다." % name); break
            if kind == "key" and not re.fullmatch(r"[A-Za-z0-9_\-.]{16,}", val):
                note = "방금 넣은 값은 키의 모양이 아닙니다(%d자). 다시 복사해 붙여 넣으세요." % len(val); continue
            if kind == "id" and not re.fullmatch(r"[A-Za-z0-9_\-]{4,}", val):
                note = "방금 넣은 값은 ID의 모양이 아닙니다."; continue
            if kind == "choice":
                val = val.lower()
            state, msg = check(name, val, env)
            if state == "bad":
                note = "넣지 않았습니다: %s." % msg; continue
            put_env(path, name, val); env[name] = val; changed += 1
            print("%s: 넣었습니다(%s)." % (name, msg) if state == "ok" else "%s: 넣었습니다. 다만 %s." % (name, msg))
            break
        else:
            print("%s: 세 번 맞지 않아 넣지 않았습니다." % name)
    print("스킬은 실행할 때마다 키 파일을 다시 읽으므로 에이전트를 다시 띄울 필요는 없습니다.")
    return 0


def show(env):
    print("== 지금 들어 있는 것 (값은 보이지 않습니다)")
    for name, kind, label, where, used in ITEMS:
        mark = "있음" if env.get(name) else "없음"
        extra = " = %s" % env[name] if kind == "choice" and env.get(name) else ""
        print("   [%s] %-27s %s%s" % (mark, name, used, extra))
    has = lambda *ns: all(env.get(n) for n in ns)
    prov = [p for p, (k, v) in PROVIDERS.items() if has(k, v)]
    print("== 도구별 상태")
    print("   자막     :", "준비됨" if has("ELEVENLABS_API_KEY", "OPENROUTER_API_KEY") else "ELEVENLABS_API_KEY 와 OPENROUTER_API_KEY 가 필요합니다")
    print("   쇼츠     :", "준비됨" if has("ELEVENLABS_API_KEY") else "ELEVENLABS_API_KEY 가 필요합니다")
    print("   나레이션 :", ("준비됨(%s)" % ", ".join(prov)) if prov else "서비스 하나의 키와 그 서비스의 복제 음성 ID가 필요합니다")
    print("   웹툰     : GPU PC 주소는 %s. Seedance 는 SUME_API_KEY %s" % ("들어 있음" if env.get("COMFYUI_URL") else "없음(~/.hermes/.env 에 COMFYUI_URL)", "있음" if env.get("SUME_API_KEY") else "없음"))
    print("   넣으려면: keys.py <env 파일> dialog 이름   (터미널에서 직접 치려면: set 이름)")


def main():
    if len(sys.argv) < 2:
        print("사용법: keys.py <env 파일> [set [이름]]"); return 2
    path, args = sys.argv[1], sys.argv[2:]
    env = read_env(path)
    if not args or args[0] == "show":
        show(env); return 0
    if args[0] == "dialog":
        only = [a.upper() for a in args[1:]]
        unknown = [a for a in only if a not in NAMES]
        if unknown:
            print("모르는 이름입니다: %s. 쓸 수 있는 이름: %s" % (", ".join(unknown), ", ".join(NAMES))); return 2
        return run_dialog(path, env, only)
    if args[0] != "set":
        print("사용법: keys.py <env 파일> [show | set [이름] | dialog 이름 ...]"); return 2
    only = [a.upper() for a in args[1:]]
    unknown = [a for a in only if a not in NAMES]
    if unknown:
        print("   모르는 이름입니다: %s" % ", ".join(unknown)); print("   쓸 수 있는 이름: " + ", ".join(NAMES)); return 2
    changed = []
    print("== 키 넣기. 쓰지 않을 서비스는 Enter 로 건너뜁니다.")
    for name, kind, label, where, used in ITEMS:
        if only and name not in only:
            continue
        print()
        print("%s  (%s)" % (label, "지금: 있음" if env.get(name) else "지금: 없음"))
        print("   쓰는 곳: %s" % used)
        print("   받는 곳: %s" % where)
        for attempt in range(3):
            val = ask(name, hidden=(kind == "key"))
            if not val:
                print("   건너뜁니다."); break
            if kind == "key" and not re.fullmatch(r"[A-Za-z0-9_\-.]{16,}", val):
                print("   키의 모양이 아닙니다(%d자). 다시 복사해 붙여 넣으세요." % len(val)); continue
            if kind == "id" and not re.fullmatch(r"[A-Za-z0-9_\-]{4,}", val):
                print("   ID의 모양이 아닙니다. 다시 넣으세요."); continue
            if kind == "choice":
                val = val.lower()
            state, msg = check(name, val, env)
            if state == "bad":
                print("   넣지 않았습니다: %s." % msg); continue
            put_env(path, name, val); env[name] = val; changed.append(name)
            print("   넣었습니다(%s)." % msg if state == "ok" else "   넣었습니다. 다만 %s." % msg)
            break
        else:
            print("   세 번 맞지 않아 건너뜁니다.")
    print()
    if changed:
        print("   넣은 이름: " + ", ".join(changed))
    else:
        print("   바뀐 것이 없습니다.")
    show(read_env(path))
    return 10 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
