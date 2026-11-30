#!/bin/bash
# AI 편집자 스킬 묶음 설치 (macOS).
#
#   bash install.sh                 ~/ai-employee 에 설치
#   bash install.sh ~/다른폴더        다른 폴더에 설치
#   FORCE=1 bash install.sh         이미 있는 스킬 폴더를 덮어쓴다(내가 고친 설명서와 용어집도 덮어쓴다)
#   SKIP_HERMES=1 bash install.sh   Hermes 설정은 건드리지 않는다
#   ONLY="subtitle keys" bash install.sh   고른 스킬만 설치한다
#
# 하는 일: 스킬 폴더 복사 -> 스킬별 실행 환경(.venv) 만들기 -> Hermes 가 이 폴더의 스킬을 읽게 등록.
# 키는 넣지 않는다. 설치 뒤 README.md 의 "키 넣기"를 따른다.

DEST="${1:-$HOME/ai-employee}"
HERE="$(cd "$(dirname "$0")" && pwd)"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
SKILLS="${ONLY:-subtitle shorts narration cutvideo glossary keys}"
has() { case " $SKILLS " in *" $1 "*) return 0;; *) return 1;; esac; }
rc=0

[ "$(uname -s)" = "Darwin" ] || { echo "이 스크립트는 macOS 용입니다. Windows 는 README.md 의 Windows 항목을 따릅니다."; exit 1; }
echo "설치할 곳: $DEST"
mkdir -p "$DEST/skills" "$DEST/work" || exit 1

echo "== 1. 스킬 복사"
for s in $SKILLS; do
  if [ -d "$DEST/skills/$s" ] && [ "${FORCE:-}" != "1" ]; then
    echo "   $s: 이미 있어 건너뜁니다(덮어쓰려면 FORCE=1)"; continue
  fi
  rsync -a --exclude '.venv' --exclude '__pycache__' "$HERE/skills/$s/" "$DEST/skills/$s/" && echo "   $s: 복사했습니다" || rc=1
done

echo "== 2. 실행 환경 만들기 (처음에는 몇 분 걸립니다)"
find_uv() {
  if command -v uv >/dev/null 2>&1; then command -v uv; return; fi
  ls "$HOME"/.hermes/tools/uv-*/uv 2>/dev/null | head -1
}
UV="$(find_uv)"
venv() { # venv <스킬> <requirements 파일> <확인용 import>
  local dir="$DEST/skills/$1" req="$2" check="$3"
  if [ -x "$dir/.venv/bin/python" ] && "$dir/.venv/bin/python" -c "$check" 2>/dev/null; then echo "   $1: 이미 준비됨"; return 0; fi
  if [ -n "$UV" ]; then
    ( cd "$dir" && "$UV" venv .venv --python 3.12 -q && "$UV" pip install -q --python .venv/bin/python -r "$req" ) || { echo "   $1: 만들지 못했습니다"; return 1; }
  else
    local py; py="$(command -v python3.12 || command -v python3)"
    ( cd "$dir" && "$py" -m venv .venv && .venv/bin/pip install -q --upgrade pip && .venv/bin/pip install -q -r "$req" ) || { echo "   $1: 만들지 못했습니다"; return 1; }
  fi
  "$dir/.venv/bin/python" -c "$check" && echo "   $1: 준비됨" || { echo "   $1: 설치는 됐지만 확인에 실패했습니다"; return 1; }
}
[ -n "$UV" ] || echo "   uv 를 찾지 못해 python3 의 venv 로 만듭니다(파이썬 3.10 이상이 필요합니다)."
has subtitle  && { venv subtitle  requirements-cloud.txt "import requests, rapidfuzz, soundfile" || rc=1; }
has shorts    && { venv shorts    requirements.txt       "import cv2, PIL, scenedetect, scipy, requests, Vision" || rc=1; }
has narration && { venv narration requirements-core.txt  "import requests, numpy, soundfile, scipy" || rc=1; }

echo "== 3. ffmpeg"
if command -v ffmpeg >/dev/null 2>&1; then echo "   있음: $(ffmpeg -version 2>/dev/null | head -1 | cut -c1-40)"
else echo "   없음. 영상 작업에 필요합니다: brew install ffmpeg"; rc=1; fi

echo "== 4. Hermes 에 등록"
if [ "${SKIP_HERMES:-}" = "1" ]; then
  echo "   건너뜁니다(SKIP_HERMES=1)."
elif ! command -v hermes >/dev/null 2>&1; then
  echo "   hermes 명령이 없습니다. Hermes 를 설치한 뒤 다시 실행하거나, 아래를 직접 실행하세요:"
  echo "   hermes config set skills.external_dirs '[\"$DEST/skills\"]'"
else
  CFG="$(hermes config path 2>/dev/null)"
  # 이미 등록된 다른 스킬 폴더는 그대로 두고 이 폴더만 더한다.
  LIST="$(/usr/bin/python3 - "$CFG" "$DEST/skills" <<'PY'
import json, os, re, sys
cfg, add = sys.argv[1], sys.argv[2]
dirs = []
if cfg and os.path.exists(cfg):
    lines = open(cfg, encoding="utf-8", errors="ignore").read().splitlines()
    for i, l in enumerate(lines):
        m = re.match(r"^(\s*)external_dirs:\s*(.*)$", l)
        if not m:
            continue
        rest = m.group(2).strip()
        if rest.startswith("["):
            try: dirs = [str(x) for x in json.loads(rest.replace("'", '"'))]
            except ValueError: dirs = []
        else:
            for k in lines[i + 1:]:
                mm = re.match(r"^\s*-\s*(.+?)\s*$", k)
                if not mm: break
                dirs.append(mm.group(1).strip("'\""))
        break
if add not in dirs:
    dirs.append(add)
print(json.dumps(dirs, ensure_ascii=False))
PY
)"
  if [ "${HERMES_DRY:-}" = "1" ]; then echo "   (시험) 등록할 목록: $LIST"
  else hermes config set skills.external_dirs "$LIST" >/dev/null && echo "   스킬 폴더를 등록했습니다: $LIST" || { echo "   등록하지 못했습니다"; rc=1; }
  fi
  # 받아쓰기는 클라우드 두 개(Scribe v3, MAI-Transcribe-2)만 쓰게 한다. 로컬 인식기는 따로 깔아야 한다.
  ENVF="$HOME/.hermes/.env"
  if [ "${HERMES_DRY:-}" != "1" ]; then
    mkdir -p "$HOME/.hermes"; touch "$ENVF"; chmod 600 "$ENVF"
    grep -q '^AIEDITOR_SUBTITLE_LEGS=' "$ENVF" || printf '\nAIEDITOR_SUBTITLE_LEGS=scribe,mai\n' >> "$ENVF"
    echo "   켜져 있는 에이전트가 새 스킬을 읽게 하려면: hermes gateway restart"
  fi
fi

echo
if [ $rc -eq 0 ]; then echo "설치가 끝났습니다. 다음은 README.md 의 '키 넣기'입니다."
else echo "일부가 되지 않았습니다. 위에서 '못했습니다', '없음'이 붙은 줄을 확인하세요."; fi
exit $rc
