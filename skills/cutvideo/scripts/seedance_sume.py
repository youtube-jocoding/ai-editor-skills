#!/usr/bin/env python3
"""Seedance 2.5 영상을 Sume CLI(sume)로 만든다. 요청에 'Seedance 2.5'가 명시됐을 때만 쓴다.

  python3 seedance_sume.py --check                          # 준비 상태만 본다(무료): 명령, 키, 견적
  python3 seedance_sume.py --prompt-file prompt.txt --estimate-only
  python3 seedance_sume.py --image cut.png --prompt-file prompt.txt --seconds 5 --resolution 720p --out out/

- 결과는 한 줄 JSON이다. say_start 는 시작할 때, say_done 은 끝났을 때 사람에게 그대로 전할 문장이다.
- 끝나면 처음·중간·끝 프레임을 한 장으로 붙인 sheet 그림을 만든다(ffmpeg가 있을 때). 이 그림을 보고 결과를 확인한다.

- 초당 요금이 나간다. 먼저 견적(무료)을 내고, 한도(--max-usd, 기본 3달러)를 넘으면 제출하지 않는다.
- 같은 명령을 다시 실행해도 요금이 두 번 나가지 않는다(같은 입력이면 같은 작업 번호를 쓴다).
  일부러 다시 뽑을 때만 --take 2, --take 3 을 준다.
- 키(SUME_API_KEY)는 환경변수, ~/.hermes/.env, `sume auth login`으로 저장한 것 순서로 찾는다. 값은 출력하지 않는다.
- 표준 라이브러리만 쓴다.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

MODEL = "seedance-2.5"
EXIT_HELP = {
    1: "네트워크나 서버 오류입니다. 잠시 뒤 같은 명령을 그대로 다시 실행하세요(요금은 두 번 나가지 않습니다).",
    2: "명령 옵션이 잘못됐습니다.",
    3: "Sume 키가 없거나 틀렸습니다. 관리자가 터미널에서 `sume auth login`을 실행하거나 ~/.hermes/.env에 SUME_API_KEY를 넣어야 합니다.",
    4: "입력이 거절됐습니다(이미지나 프롬프트). 위 메시지대로 고친 뒤 다시 실행하세요.",
    5: "생성이 실패했습니다. 요금은 환불됩니다.",
    6: "기다리는 시간이 끝났습니다. 작업은 계속 돌고 있습니다. 같은 명령을 그대로 다시 실행하면 같은 작업의 결과를 받습니다.",
    7: "잔액이 모자라거나 한도를 넘었습니다. 제출하지 않았습니다.",
    8: "요청이 너무 잦습니다. 1분 뒤 같은 명령을 다시 실행하세요.",
    130: "중간에 멈췄습니다. 작업은 계속 돌고 있습니다. 같은 명령을 그대로 다시 실행하면 같은 작업의 결과를 받습니다.",
}


def find_sume():
    for cand in (shutil.which("sume"), str(Path.home() / ".local/bin/sume"), str(Path.home() / ".sume/bin/sume")):
        if cand and os.path.exists(cand):
            return cand
    return None


def from_env_file(name):
    path = os.environ.get("HERMES_ENV") or str(Path.home() / ".hermes/.env")
    val = ""
    try:
        for line in open(path, encoding="utf-8", errors="ignore"):
            m = re.match(r"\s*(?:export\s+)?%s=(.*)$" % re.escape(name), line)
            if m:
                val = m.group(1).strip().strip("\"'")
    except OSError:
        pass
    return val


def key_from_env_file():
    return from_env_file("SUME_API_KEY")


def default_cap():
    for v in (os.environ.get("AIEDITOR_SEEDANCE_MAX_USD"), from_env_file("AIEDITOR_SEEDANCE_MAX_USD")):
        try:
            if v:
                return float(v)
        except ValueError:
            pass
    return 3.0


def run(cmd, env, timeout=None):
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def last_json(text):
    """출력에서 마지막 JSON 문서를 꺼낸다."""
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    for i in range(len(text) - 1, -1, -1):
        if text[i] == "{":
            try:
                return json.loads(text[i:])
            except ValueError:
                continue
    return None


def upload(sume, env, path):
    """로컬 파일을 Sume 저장소에 올리고 주소를 돌려준다(무료).
    `sume run --max-usd` 는 올리기 전에 값을 계산하므로, 로컬 경로를 그대로 주면 값을 못 매겨 거절된다."""
    if not path or path.startswith("http"):
        return path, None
    rc, out, err = run([sume, "upload", path, "--json"], env, timeout=300)
    doc = last_json(out)
    if rc == 0 and isinstance(doc, list) and doc and doc[0].get("url"):
        return doc[0]["url"], None
    if rc == 0 and isinstance(doc, dict) and doc.get("url"):
        return doc["url"], None
    e = (doc or {}).get("error", {}) if isinstance(doc, dict) else {}
    return None, {"exit": rc or 1, "message": (e.get("message") or err or out)[-400:], "hint": e.get("hint", "")}


def say_start(seconds, resolution, usd):
    return "Seedance 2.5, %d초, %s, 약 %.2f달러로 생성 중입니다. 3~4분 뒤 영상을 올리겠습니다." % (seconds, resolution, usd)


def find_ffmpeg():
    for cand in (shutil.which("ffmpeg"), str(Path.home() / ".local/bin/ffmpeg"), "/opt/homebrew/bin/ffmpeg"):
        if cand and os.path.exists(cand):
            return cand
    return None


def make_sheet(video, seconds):
    """처음·중간·끝 프레임을 한 장으로 붙인다. 못 만들면 None(생성 결과에는 영향 없음)."""
    ff = find_ffmpeg()
    if not ff or not video or not os.path.exists(video):
        return None
    sheet = str(Path(video).with_name(Path(video).stem + "_sheet.jpg"))
    times = ["0", "%.2f" % (seconds / 2.0), "%.2f" % max(seconds - 0.4, 0.1)]
    cmd = [ff, "-v", "error", "-y"]
    for ts in times:
        cmd += ["-ss", ts, "-i", video]
    cmd += ["-filter_complex", "[0:v][1:v][2:v]hstack=inputs=3,scale=1800:-2", "-frames:v", "1", sheet]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except Exception:
        return None
    return sheet if p.returncode == 0 and os.path.exists(sheet) else None


def check(sume, env):
    """준비 상태를 본다. 요금은 나가지 않는다. 키 값은 출력하지 않는다."""
    res = {"stage": "check", "sume": sume or "", "ffmpeg": bool(find_ffmpeg())}
    if not sume:
        res.update(ok=False, message="sume 명령이 없습니다. 묶음의 1_install.sh 를 다시 실행하거나 터미널에서 설치하세요: curl -fsSL https://raw.githubusercontent.com/sumelabs/cli/main/install.sh | sh")
        return res, 2
    if os.environ.get("SUME_API_KEY"):
        res["key_from"] = "환경변수"
    elif key_from_env_file():
        res["key_from"] = "~/.hermes/.env"
    else:
        res["key_from"] = "sume auth login 으로 저장한 키(있다면)"
    rc, out, err = run([sume, "auth", "status", "--json"], env, timeout=60)
    doc = last_json(out) or {}
    res["key_ok"] = bool(isinstance(doc, dict) and doc.get("valid"))
    rc2, out2, _ = run([sume, "estimate", MODEL, "x", "-d", "5", "-r", "720p", "--json"], env, timeout=60)
    usd = find_usd(last_json(out2)) if rc2 == 0 else None
    res["estimate_5s_720p_usd"] = usd
    res["max_usd"] = default_cap()
    if not res["key_ok"]:
        res.update(ok=False, message="Sume 키가 없거나 틀렸습니다. 키는 계정 주인이 넣습니다: 터미널에서 `sume auth login`, 또는 ~/.hermes/.env 에 SUME_API_KEY 줄. `sume doctor` 는 ~/.hermes/.env 의 키를 보지 못하므로 이 점검으로 확인하세요.")
        return res, 3
    if usd is None:
        res.update(ok=False, message="키는 맞지만 견적을 받지 못했습니다. 인터넷 연결(api.sume.com)을 확인하세요.")
        return res, 1
    res.update(ok=True, message="준비됨. 잔액은 여기서 볼 수 없습니다. sume.com 대시보드에서 확인하세요.")
    return res, 0


def find_usd(doc):
    if isinstance(doc, dict):
        for k in ("usd", "price_usd", "total_usd", "price", "cost_usd"):
            v = doc.get(k)
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, str):
                try:
                    return float(v.lstrip("$"))
                except ValueError:
                    pass
        for v in doc.values():
            r = find_usd(v)
            if r is not None:
                return r
    if isinstance(doc, list):
        for v in doc:
            r = find_usd(v)
            if r is not None:
                return r
    return None


def main():
    ap = argparse.ArgumentParser(description="Seedance 2.5 영상을 Sume CLI로 만든다")
    ap.add_argument("--image", help="첫 프레임 이미지(컷)")
    ap.add_argument("--end-image", help="마지막 프레임 이미지")
    ap.add_argument("--ref-image", action="append", default=[], help="참고 이미지(캐릭터 시트 등). 여러 번 줄 수 있다")
    ap.add_argument("--prompt", help="프롬프트")
    ap.add_argument("--prompt-file", help="프롬프트가 든 파일")
    ap.add_argument("--seconds", type=int, default=5, help="길이(4~30초, 기본 5)")
    ap.add_argument("--resolution", default="720p", choices=["480p", "720p", "1080p"])
    ap.add_argument("--aspect-ratio", help="예: 16:9, 9:16. 비우면 입력 이미지에 맞춘다")
    ap.add_argument("--audio", action="store_true", help="소리도 만든다(기본은 무음)")
    ap.add_argument("--max-usd", type=float, default=default_cap(),
                    help="이 금액을 넘으면 제출하지 않는다(기본 3달러, AIEDITOR_SEEDANCE_MAX_USD)")
    ap.add_argument("--take", type=int, default=1, help="같은 입력으로 다시 뽑을 때 2, 3 … 을 준다")
    ap.add_argument("--out", default="seedance_out", help="결과를 둘 폴더")
    ap.add_argument("--estimate-only", action="store_true", help="견적만 내고 끝낸다(무료)")
    ap.add_argument("--check", action="store_true", help="준비 상태만 본다(무료): sume 명령, 키, 견적")
    ap.add_argument("--timeout", default="25m")
    a = ap.parse_args()

    if a.check:
        sume = find_sume()
        env = dict(os.environ)
        if not env.get("SUME_API_KEY") and key_from_env_file():
            env["SUME_API_KEY"] = key_from_env_file()
        res, code = check(sume, env)
        print(json.dumps(res, ensure_ascii=False))
        sys.exit(code)

    prompt = a.prompt or ""
    if a.prompt_file:
        prompt = Path(a.prompt_file).read_text(encoding="utf-8").strip()
    if not prompt:
        if a.estimate_only:
            prompt = "견적"   # 값은 길이와 해상도로 정해지므로 견적만 낼 때는 프롬프트가 없어도 된다
        else:
            sys.exit("프롬프트가 없습니다. --prompt 나 --prompt-file 을 주세요.")
    if not 4 <= a.seconds <= 30:
        sys.exit("길이는 4~30초입니다.")
    for f in [a.image, a.end_image] + a.ref_image:
        if f and not f.startswith("http") and not os.path.exists(f):
            sys.exit("파일이 없습니다: %s" % f)

    sume = find_sume()
    if not sume:
        sys.exit("sume 명령이 없습니다. 관리자가 설치해야 합니다: curl -fsSL https://raw.githubusercontent.com/sumelabs/cli/main/install.sh | sh")

    env = dict(os.environ)
    if not env.get("SUME_API_KEY"):
        k = key_from_env_file()
        if k:
            env["SUME_API_KEY"] = k   # 없으면 sume 이 저장해 둔 키(sume auth login)를 쓴다

    # 1) 견적(무료). 길이와 해상도로 값이 정해지므로 이미지 없이 묻는다.
    est_cmd = [sume, "estimate", MODEL, "견적", "-d", str(a.seconds), "-r", a.resolution, "--json"]
    rc, out, err = run(est_cmd, env, timeout=60)
    usd = find_usd(last_json(out)) if rc == 0 else None
    if usd is None:
        rc2, out2, _ = run(est_cmd[:-1], env, timeout=60)
        m = re.search(r"\$([0-9]+(?:\.[0-9]+)?)", out2)
        usd = float(m.group(1)) if m else None
    if usd is None:
        print(json.dumps({"ok": False, "stage": "estimate", "message": (err or out)[-400:]}, ensure_ascii=False))
        sys.exit(rc or 1)
    info = {"model": MODEL, "seconds": a.seconds, "resolution": a.resolution, "estimate_usd": round(usd, 4),
            "max_usd": a.max_usd}
    if a.estimate_only:
        over = usd > a.max_usd
        print(json.dumps(dict(info, ok=True, stage="estimate", over_cap=over,
                              say_start=("견적 %.2f달러가 한도 %.2f달러를 넘습니다. 진행할지 알려 주세요." % (usd, a.max_usd)) if over
                              else say_start(a.seconds, a.resolution, usd)), ensure_ascii=False))
        return
    if usd > a.max_usd:
        print(json.dumps(dict(info, ok=False, stage="estimate",
                              message="견적 %.2f달러가 한도 %.2f달러를 넘습니다. 제출하지 않았습니다. 길이나 해상도를 줄이거나, 요청한 사람이 좋다고 하면 --max-usd 를 올리세요." % (usd, a.max_usd)),
                         ensure_ascii=False))
        sys.exit(7)

    # 2) 제출. 같은 입력이면 같은 작업 번호를 써서, 다시 실행해도 요금이 두 번 나가지 않게 한다.
    h = hashlib.sha256()
    for f in [a.image, a.end_image] + a.ref_image:
        if f and os.path.exists(f):
            h.update(hashlib.sha256(Path(f).read_bytes()).digest())
        elif f:
            h.update(f.encode())
    h.update(("|%s|%d|%s|%s|%s|take%d" % (prompt, a.seconds, a.resolution, a.aspect_ratio or "", a.audio, a.take)).encode("utf-8"))
    idem = str(uuid.uuid5(uuid.NAMESPACE_URL, "ai-editor-seedance/" + h.hexdigest()))
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 로컬 파일은 먼저 올리고(무료) 주소로 바꾼다.
    urls = {}
    for f in [a.image, a.end_image] + a.ref_image:
        if f and f not in urls:
            u, uerr = upload(sume, env, f)
            if uerr:
                print(json.dumps(dict(info, ok=False, stage="upload", file=f, what_to_do=EXIT_HELP.get(uerr["exit"], ""), **uerr),
                                 ensure_ascii=False))
                sys.exit(uerr["exit"])
            urls[f] = u
    common = [MODEL, "-p", prompt, "-d", str(a.seconds), "-r", a.resolution]
    if a.image:
        common += ["-i", urls[a.image]]
    if a.end_image:
        common += ["--end-image", urls[a.end_image]]
    for r in a.ref_image:
        common += ["--ref-image", urls[r]]
    if a.aspect_ratio:
        common += ["-a", a.aspect_ratio]
    common += ["--generate-audio" if a.audio else "--no-generate-audio"]
    cmd = [sume, "run"] + common + ["--max-usd", "%.4f" % a.max_usd, "--idempotency-key", idem,
                                    "-o", str(out_dir), "--timeout", a.timeout, "--json"]
    t0 = time.time()
    rc, out, err = run(cmd, env)
    dt = round(time.time() - t0, 1)
    doc = last_json(out) or last_json(err) or {}
    if rc != 0:
        e = doc.get("error", {}) if isinstance(doc, dict) else {}
        print(json.dumps(dict(info, ok=False, stage="run", exit=rc, elapsed_sec=dt,
                              message=(e.get("message") or err or out)[-400:], hint=e.get("hint", ""),
                              what_to_do=EXIT_HELP.get(rc, "")), ensure_ascii=False))
        sys.exit(rc)
    files = [x.get("path") for x in doc.get("artifacts", []) if isinstance(x, dict) and x.get("path")]
    video = next((f for f in files if str(f).lower().endswith((".mp4", ".mov", ".webm"))), files[0] if files else None)
    sheet = make_sheet(video, a.seconds)
    try:
        paid = float(str(doc.get("usd")).lstrip("$"))
    except (TypeError, ValueError):
        paid = usd
    job = doc.get("job")
    if isinstance(job, dict):
        job = job.get("id")
    print(json.dumps(dict(info, ok=True, stage="run", job=job, usd=doc.get("usd"), elapsed_sec=dt,
                          files=files, video=video, sheet=sheet, take=a.take,
                          say_done="Seedance 2.5, %d초, %s 영상을 만들었습니다. %.4f달러가 나갔고 %d초 걸렸습니다." % (a.seconds, a.resolution, paid, round(dt)),
                          next="sheet 그림(처음·중간·끝 프레임)을 직접 보고, 영상 파일을 올린 뒤 say_done 과 확인한 내용을 한 줄로 적는다." if sheet
                          else "영상에서 프레임을 뽑아 직접 보고, 영상 파일을 올린 뒤 say_done 과 확인한 내용을 한 줄로 적는다."),
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
