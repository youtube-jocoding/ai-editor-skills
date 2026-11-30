#!/usr/bin/env python3
"""ComfyUI 서버에 MiniMax H3 워크플로우를 보내 웹툰 컷을 영상으로 만든다.

표준 라이브러리만 쓴다. 워크플로우는 ComfyUI 화면에서 "Export (API)"로 저장한
API 형식 JSON이어야 한다(템플릿 원본은 화면용 형식이라 /prompt에 바로 넣을 수 없다).

예:
  python3 h3_generate.py --server http://HOST:8188 \
      --workflow h3_i2v_api.json --image cut01.png \
      --prompt-file prompt.txt --seconds 5 --seeds 3 --out out/cut01

2026-11-13 에 RTX PRO 6000 PC 의 ComfyUI 0.45 로 검증했다(i2v, r2v 참조 1~4장, 터널 경유).
r2v 는 --image 를 <Picture 1>, <Picture 2> ... 순서로 1~9장 주고, 화면 비율은 --aspect 로 정한다.
그 밖의 값은 --set 노드.입력=값 으로 직접 지정한다(예: --set 105:126.value=false 는 i2v 의 가속 끄기).
"""
import argparse
import json
import mimetypes
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


UA = {"User-Agent": "cutvideo/1.0"}  # 터널(Cloudflare)이 기본 파이썬 UA를 막는 경우가 있어 붙인다


def server_from_env_file():
    """COMFYUI_URL 을 Hermes의 키 파일(~/.hermes/.env)에서 읽는다. 에이전트의 셸에는 환경변수가 안 넘어올 수 있다."""
    path = os.path.expanduser(os.environ.get("HERMES_ENV", "~/.hermes/.env"))
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line.startswith("export "):
                    line = line[7:].strip()
                if line.startswith("COMFYUI_URL="):
                    return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return None


def http_json(url, payload=None, timeout=60):
    data = None
    headers = dict(UA)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def upload_image(server, path):
    """POST /upload/image (multipart). 서버에 저장된 파일 이름을 돌려준다."""
    boundary = "----aieditor" + uuid.uuid4().hex
    name = os.path.basename(path)
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    with open(path, "rb") as f:
        blob = f.read()
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"),
        blob,
        f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'.encode("utf-8"),
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    req = urllib.request.Request(
        server.rstrip("/") + "/upload/image",
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", **UA},
    )
    with urllib.request.urlopen(req, timeout=300) as res:
        out = json.loads(res.read().decode("utf-8"))
    sub = out.get("subfolder") or ""
    return (sub + "/" if sub else "") + out["name"]


def nodes_of(wf, prefix):
    """class_type이 prefix로 시작하는 노드를 id 순으로."""
    def key(item):
        head = str(item[0]).split(":")[-1]
        return (int(head) if head.isdigit() else 10**9, str(item[0]))
    hits = [(nid, n) for nid, n in wf.items()
            if isinstance(n, dict) and str(n.get("class_type", "")).startswith(prefix)]
    return sorted(hits, key=key)


REF_PREFIX = "ref_images.ref_image_"  # MiniMaxH3ReferenceToVideo 의 참조 이미지 입력(0~8). <Picture N> 은 N-1 번 입력이다


def is_link(v):
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)


def links_to(wf, nid):
    """nid 노드의 출력을 입력으로 받는 (노드 id, 입력 이름) 목록."""
    return [(oid, k) for oid, node in wf.items() for k, v in (node.get("inputs") or {}).items()
            if is_link(v) and v[0] == nid]


def patch_images(wf, images):
    """LoadImage 노드에 이미지를 순서대로 넣는다.
    r2v(참조 이미지 입력이 있는 워크플로우)는 이미지 장수에 맞춰 LoadImage 를 늘리거나 줄인다.
    남는 LoadImage 를 그대로 두면 템플릿에 들어 있던 이미지나 앞 컷의 이미지가 참조로 섞여 들어간다."""
    if not images:
        if nodes_of(wf, "LoadImage"):
            # 그대로 보내면 워크플로우를 내보낼 때 들어 있던 다른 컷의 이미지로 영상이 만들어진다
            sys.exit("--image 가 없습니다. 이 워크플로우는 입력 이미지가 필요합니다(i2v 는 첫 프레임 1장, r2v 는 참조 이미지 1~9장).")
        return
    ref = next(((nid, n) for nid, n in wf.items()
                if any(k.startswith(REF_PREFIX) for k in n.get("inputs", {}))), None)
    loaders = nodes_of(wf, "LoadImage")
    if ref:
        # <Picture 1>, <Picture 2> ... 순서 = ref_image_0, ref_image_1 ... 에 꽂힌 순서
        slot = {v[0]: int(k[len(REF_PREFIX):]) for k, v in ref[1]["inputs"].items()
                if k.startswith(REF_PREFIX) and is_link(v)}
        loaders.sort(key=lambda item: slot.get(item[0], 10**6))
        if len(images) > 9:
            sys.exit(f"참조 이미지는 9장까지입니다({len(images)}장을 받았습니다).")
        nums = [int(str(k).split(":")[-1]) for k in wf if str(k).split(":")[-1].isdigit()]
        while len(loaders) < len(images):
            new_id = str(max(nums + [0]) + 1)
            nums.append(int(new_id))
            wf[new_id] = {"class_type": "LoadImage", "inputs": {"image": ""}, "_meta": {"title": "Load Image"}}
            ref[1]["inputs"][f"{REF_PREFIX}{len(loaders)}"] = [new_id, 0]
            loaders.append((new_id, wf[new_id]))
        for nid, _ in loaders[len(images):]:
            for oid, key in links_to(wf, nid):
                del wf[oid]["inputs"][key]
            del wf[nid]
        loaders = loaders[:len(images)]
    elif len(images) > len(loaders):
        sys.exit(f"이미지 {len(images)}장인데 워크플로우의 LoadImage 노드는 {len(loaders)}개입니다. "
                 f"캐릭터 시트 같은 참조 이미지를 함께 넣으려면 h3_r2v_api.json 을 쓰세요.")
    for (nid, node), name in zip(loaders, images):
        node["inputs"]["image"] = name


def patch(wf, images, prompt, seconds, seed, overrides, aspect=None):
    # 1) 입력 이미지
    patch_images(wf, images)

    # 2) 프롬프트: H3 노드의 prompt 입력. 다른 노드(여러 줄 문자열)에 연결돼 있으면 그 노드의 값을 바꾼다
    if prompt is not None:
        target = None
        for nid, node in nodes_of(wf, "MiniMaxH3"):
            v = node.get("inputs", {}).get("prompt")
            if isinstance(v, str):
                target = (nid, "prompt")
            elif is_link(v) and v[0] in wf:
                src = wf[v[0]].get("inputs", {})
                key = "value" if isinstance(src.get("value"), str) else next((k for k, x in src.items() if isinstance(x, str)), None)
                if key:
                    target = (v[0], key)
            if target:
                break
        if target is None:  # 못 찾으면 가장 긴 문자열 입력 하나
            best = None
            for nid, node in wf.items():
                ctype = str(node.get("class_type", ""))
                if not (ctype.startswith("MiniMaxH3") or ctype == "PrimitiveStringMultiline"):
                    continue
                for k, v in node.get("inputs", {}).items():
                    if isinstance(v, str) and (best is None or len(v) > best[2]):
                        best = (nid, k, len(v))
            if best is None:
                sys.exit("프롬프트를 넣을 문자열 입력을 찾지 못했습니다. --set NODE.input=값 으로 지정하세요.")
            target = best[:2]
        wf[target[0]]["inputs"][target[1]] = prompt

    # 2-1) 화면 비율: ResolutionSelector 가 크기를 정하는 워크플로우(r2v)에서만 먹는다.
    #      i2v 는 입력 이미지의 비율을 그대로 따르도록 배선돼 있어 지정할 필요가 없다
    if aspect:
        hit = False
        for nid, node in nodes_of(wf, "ResolutionSelector"):
            if not links_to(wf, nid):
                continue  # 어디에도 연결되지 않은 선택기는 결과에 영향이 없다
            opts = ["1:1 (Square)", "2:3 (Portrait Photo)", "3:2 (Photo)", "3:4 (Portrait Standard)", "4:3 (Standard)",
                    "9:16 (Portrait Widescreen)", "16:9 (Widescreen)", "21:9 (Ultrawide)"]
            full = next((o for o in opts if o.split(" ")[0] == aspect), None)
            if not full:
                sys.exit(f"--aspect 는 {', '.join(o.split(' ')[0] for o in opts)} 중 하나여야 합니다.")
            node["inputs"]["aspect_ratio"] = full
            hit = True
        if not hit:
            print("참고: 이 워크플로우는 입력 이미지의 비율을 따르므로 --aspect 를 쓰지 않았습니다.", file=sys.stderr)

    # 3) 길이(초): PrimitiveFloat 하나
    if seconds is not None:
        floats = nodes_of(wf, "PrimitiveFloat")
        if len(floats) == 1:
            floats[0][1]["inputs"]["value"] = float(seconds)
        else:
            print(f"경고: PrimitiveFloat 노드가 {len(floats)}개라 길이를 바꾸지 않았습니다. --set 을 쓰세요.", file=sys.stderr)

    # 4) 시드
    for nid, node in nodes_of(wf, "RandomNoise"):
        node["inputs"]["noise_seed"] = seed

    # 5) 직접 지정
    for item in overrides:
        target, _, value = item.partition("=")
        nid, _, key = target.rpartition(".")
        if nid not in wf:
            sys.exit(f"--set: 노드 {nid} 가 워크플로우에 없습니다.")
        try:
            value = json.loads(value)
        except ValueError:
            pass
        wf[nid]["inputs"][key] = value
    return wf


def wait_for(server, prompt_id, timeout):
    start = time.time()
    while time.time() - start < timeout:
        hist = http_json(f"{server}/history/{prompt_id}")
        entry = hist.get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                sys.exit("생성 실패: " + json.dumps(status.get("messages", []), ensure_ascii=False)[:800])
            if entry.get("outputs"):
                return entry["outputs"]
            if status.get("completed"):
                # 끝났다고 표시됐는데 결과가 비어 있으면 timeout 까지 기다리지 않고 바로 알린다.
                # (ComfyUI 0.45 는 같은 시드를 다시 보내도 결과 파일을 돌려주는 것을 2026-11-13 에 확인했다. 만일을 위한 안전장치다)
                sys.exit("작업은 끝났는데 결과 파일이 없습니다. 워크플로우에 저장 노드(SaveVideo)가 있는지 확인하고, 시드를 바꿔 다시 실행해 보세요.")
        time.sleep(3)
    sys.exit(f"{timeout}초 안에 끝나지 않았습니다.")


def download_outputs(server, outputs, out_dir, tag):
    saved = []
    for node_id, out in outputs.items():
        for group in out.values():
            if not isinstance(group, list):
                continue
            for item in group:
                if not (isinstance(item, dict) and item.get("filename")):
                    continue
                q = urllib.parse.urlencode({
                    "filename": item["filename"],
                    "subfolder": item.get("subfolder", ""),
                    "type": item.get("type", "output"),
                })
                ext = os.path.splitext(item["filename"])[1] or ".mp4"
                dest = os.path.join(out_dir, f"{tag}{ext}")
                req = urllib.request.Request(f"{server}/view?{q}", headers=UA)
                with urllib.request.urlopen(req, timeout=600) as res, open(dest, "wb") as f:
                    f.write(res.read())
                saved.append(dest)
    return saved


def main():
    ap = argparse.ArgumentParser(description="H3 워크플로우 실행")
    ap.add_argument("--server", default=None,
                    help="ComfyUI 주소. 생략하면 환경변수 COMFYUI_URL, 그다음 ~/.hermes/.env 의 COMFYUI_URL, 그다음 http://127.0.0.1:8188")
    ap.add_argument("--workflow", required=True, help="API 형식 워크플로우 JSON")
    ap.add_argument("--image", action="append", default=[], help="입력 이미지 (여러 번 지정 가능, LoadImage 순서대로)")
    ap.add_argument("--prompt")
    ap.add_argument("--prompt-file")
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--seeds", type=int, default=1, help="시드를 바꿔 몇 개 뽑을지")
    ap.add_argument("--seed", type=int, help="첫 시드 고정")
    ap.add_argument("--aspect", help="r2v 의 화면 비율: 16:9, 9:16, 1:1, 3:4, 4:3, 2:3, 3:2, 21:9 (i2v 는 입력 이미지를 따른다)")
    ap.add_argument("--set", action="append", default=[], metavar="NODE.input=값")
    ap.add_argument("--out", default="out")
    ap.add_argument("--timeout", type=int, default=1800)
    args = ap.parse_args()

    server = (args.server or os.environ.get("COMFYUI_URL") or server_from_env_file() or "http://127.0.0.1:8188").rstrip("/")
    try:
        stats = http_json(f"{server}/system_stats", timeout=20)
        dev = (stats.get("devices") or [{}])[0]
        print(f"서버 확인: {dev.get('name', '?')}", file=sys.stderr)
    except Exception as e:
        sys.exit(f"ComfyUI 서버에 연결하지 못했습니다({type(e).__name__}). COMFYUI_URL 과 GPU PC의 serve 가 켜져 있는지 확인하세요.")
    prompt = args.prompt
    if args.prompt_file:
        with open(args.prompt_file, encoding="utf-8") as f:
            prompt = f.read().strip()
    with open(args.workflow, encoding="utf-8") as f:
        base = json.load(f)
    if "nodes" in base and "links" in base:
        sys.exit("화면용 워크플로우입니다. ComfyUI에서 Export (API)로 저장한 파일을 넣으세요.")

    os.makedirs(args.out, exist_ok=True)
    names = [upload_image(server, p) for p in args.image]
    results = []
    for i in range(args.seeds):
        seed = (args.seed + i) if args.seed is not None else random.randint(1, 2**48)
        wf = patch(json.loads(json.dumps(base)), names, prompt, args.seconds, seed, args.set, args.aspect)
        t0 = time.time()
        try:
            sent = http_json(f"{server}/prompt", {"prompt": wf, "client_id": uuid.uuid4().hex})
        except urllib.error.HTTPError as e:
            sys.exit("서버가 워크플로우를 거절했습니다: " + e.read().decode("utf-8", "replace")[:1200])
        outputs = wait_for(server, sent["prompt_id"], args.timeout)
        files = download_outputs(server, outputs, args.out, f"seed{seed}")
        results.append({"seed": seed, "seconds": round(time.time() - t0, 1), "files": files})
        print(json.dumps(results[-1], ensure_ascii=False))
    with open(os.path.join(args.out, "runs.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
