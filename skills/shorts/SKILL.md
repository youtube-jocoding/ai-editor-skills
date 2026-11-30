---
name: shorts
description: Turn a time range of a long-form video into a vertical YouTube Shorts draft. The range is either given by a person or picked by number from candidates this skill proposes from the whole long-form transcript (select_shorts.py). Parses memo lines like "영상명 12:30-13:05 제목" or a Premiere marker CSV, detects shots, frames each shot on the main face/person inside a 1080x1920 canvas, re-cuts subtitles into short Shorts-style lines from word timestamps, and writes a preview mp4, a Premiere-importable FCP7 XML (one clip per shot with scale/position), an SRT and a flags.json listing shots a person should check. Use when asked to make a Short / 쇼츠 / 세로 영상 / 9:16 draft from a range, a memo, or Premiere markers, or to suggest which parts of a long-form video would make Shorts (쇼츠 후보 / 쇼츠 뽑아줘). Candidates are proposals: a person chooses which ones get built.
---

# shorts: 후보 제안에서 세로 쇼츠 초안까지

기본 흐름은 **에이전트가 후보를 제안하고, 사람이 번호로 고르면, 고른 것만 만든다**이다. 구간을 이미 알고 있으면 후보 제안을 건너뛰고 메모 한 줄로 바로 만든다. 어느 쪽이든 그 뒤의 반복 작업(샷 분할, 세로 구도, 자막 재분할, 프리미어용 XML)은 자동이고, 사람이 봐야 할 샷만 표시한다.

스크립트는 모두 `scripts/` 아래에 있고 어떤 에이전트 하네스에서도 셸 명령으로 실행한다. 아래 경로는 이 스킬 폴더 기준이다.

에이전트가 셸 도구로 실행할 때(Hermes 등) 지킬 것:

- **위치**: 스킬 폴더(이 SKILL.md가 있는 폴더)로 `cd`한 뒤 `.venv/bin/python`으로 실행한다. 영상과 결과 경로는 절대 경로로 준다. 결과 폴더(`--out`)는 스킬 폴더 밖에 둔다. 사용자가 정하지 않으면 처음 작업 폴더(셸이 처음 열린 폴더. `cd`하기 전에 `pwd`로 확인) 아래 `shorts_out/`.
- **키**: 셸에는 API 키가 환경변수로 넘어오지 않는다. 받아쓰기가 들어가는 명령(`make_short.py`, `select_shorts.py transcribe`)에 `--env-file ~/.hermes/.env`(Hermes의 키 파일)를 붙인다. 키 값은 출력하지 않는다.
- **긴 명령은 백그라운드로**: `make_short.py`와 `select_shorts.py transcribe`는 셸 명령 제한 시간(Hermes 기본 180초)을 넘을 수 있다. 처음부터 에이전트 도구의 백그라운드 실행으로 돌리고(Hermes: `terminal(command=…, background=true, notify=true)`. Hermes는 명령 안에 `nohup`이나 `&`를 쓰면 거부한다. 그런 기능이 없는 환경에서만 `nohup … > <out>/run.log 2>&1 &`) 끝날 때까지 기다린다. 중간에 끊겼으면 같은 명령을 다시 실행한다(받아쓰기 응답은 캐시돼 다시 과금되지 않는다).

## 준비 (한 번만)

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
```

- `ffmpeg`, `ffprobe`가 PATH에 있어야 한다.
- 받아쓰기를 이 스킬이 직접 할 때만 `ELEVENLABS_API_KEY` 환경변수가 필요하다(`--env-file 경로/.env`로 읽을 수 있다. 값은 출력하지 않는다). 큐 JSON을 넘기거나 `--asr mlx`를 쓰면 필요 없다.
- 얼굴·인물·화면 글자 검출은 macOS의 Apple Vision을 쓴다(모델 다운로드 없음). 다른 OS에서는 OpenCV YuNet 얼굴 검출로만 동작한다.

## 후보 제안: 롱폼 한 편에서 쇼츠 후보 뽑기 (기본 흐름)

롱폼 대본만 보고 쇼츠가 될 대목을 고른다. 모델은 큐 ID만 답하고, 시간은 전부 `select_shorts.py`가 단어 타임스탬프에서 계산한다. 조회수나 다시 보기 그래프는 쓰지 않는다.

```bash
S=scripts/select_shorts.py
# 1) 롱폼 받아쓰기 -> <작업폴더>/words.json, cues.json (문장 단위 큐, 30분에 약 0.2달러)
.venv/bin/python $S transcribe /영상/롱폼.mp4 --out sel --env-file /경로/.env
#    이미 큐 JSON이 있으면: .venv/bin/python $S cues cues.json --out sel
# 2) 프롬프트 만들기 -> sel/select_prompt.txt (채널 쇼츠 예시 + 번호 붙은 대본)
.venv/bin/python $S prompt sel
# 3) 에이전트가 sel/select_prompt.txt 를 읽고 아래 JSON을 sel/answer.json 으로 저장한다
#    (API 모델에 맡기려면: .venv/bin/python $S call sel --provider openrouter --model anthropic/claude-sonnet-5.5 --env-file /경로/.env)
# 4) 답 검증 + 시간 계산 -> sel/candidates.json, 번호 붙은 목록 출력
.venv/bin/python $S apply sel sel/answer.json --name 영상명
# 5) 사람이 고른 번호 -> 메모 줄 -> 쇼츠 만들기
.venv/bin/python $S memo sel --pick 1,3,4 > picked.memo.txt
.venv/bin/python scripts/make_short.py --memo-file picked.memo.txt --video /영상/롱폼.mp4 --cues sel/cues.json --out /결과/폴더
```

에이전트가 쓰는 답(3단계). `keep`은 남길 큐 ID 또는 범위이고, 적은 순서대로 이어 붙는다. 건너뛸 문장이 있으면 범위를 여러 개 적는다.

```json
{"candidates": [
  {"title": "제목(채널 말투, 꾸밈 기호 없이)", "keep": ["c0012-c0019", "c0023-c0025"],
   "hook": "첫 큐의 문장", "reason": "왜 쇼츠가 되는지", "score": 8}
]}
```

- **4단계의 목록을 사람에게 그대로 보여 주고 번호를 받는다.** 번호를 받기 전에는 만들지 않는다. "전부 만들어"라고 하면 `memo`에서 `--pick`을 뺀다.
- `apply`가 하는 일: 없는 큐 ID를 버리고, 두 후보가 같은 큐를 쓰면 점수가 높은 쪽에 남기고, 이어진 큐를 한 구간으로 묶어 앞뒤 쉼의 절반까지 여유를 둔다. 20초 미만·180초 초과·순서 바꿈은 `flags`에 적는다.
- `--cues sel/cues.json`을 같이 넘기면 쇼츠마다 받아쓰기를 다시 하지 않고, 롱폼 전체에서 정한 나레이터를 그대로 쓴다.
- 프롬프트 글은 `prompts/select_prompt.md`에 있고, 채널 예시는 `data/select_examples.json`에 넣는다(처음에는 비어 있다. 내 채널 쇼츠의 제목·대본·길이를 넣으면 프롬프트에 들어간다). 예시에는 고르려는 롱폼에서 나온 쇼츠를 넣지 않는다.
- 스크립트 이름이 `select.py`가 아닌 이유: 같은 폴더에서 `select.py`는 파이썬 표준 모듈 `select`를 가려 `make_short.py`가 죽는다.

알아둘 점(롱폼 2편으로 잰 값, 맨 아래 "후보 제안의 한계" 참고): 모델의 자체 점수는 실제 조회수와 맞지 않았다. 점수 순서는 참고만 하고 고르는 것은 사람이 한다.

## 구간을 이미 알 때: 메모 한 줄

```bash
.venv/bin/python scripts/make_short.py \
  --memo "라이어 20:36-21:36 주인공이 거짓말을 들키는 순간" \
  --video-dir /영상/폴더 --out /결과/폴더 --env-file /경로/.env
```

- `영상명`은 `--video-dir` 안에서 파일 이름(또는 yt-dlp `.info.json`의 제목·태그)에 그 글자가 들어 있는 영상을 찾는다. 하나로 정해지지 않으면 멈추고 알려준다. `--video 파일`로 직접 지정할 수 있다.
- 구간 여러 개를 `+` 나 `,` 로 이으면 순서대로 이어 붙인 한 편이 된다: `좋은친구들 0:06-0:08 + 0:11-0:14 + 0:40-0:43 제목`
- 제목 표기: `*단어*` 노랑, `**단어**` 빨강, `***단어***` 분홍, ` / ` 줄바꿈. 색을 준 단어가 있는 줄에서는 색 없는 단어가 자동으로 작게(0.74배) 그려진다. `~단어~`는 강제로 작게, `^단어^`는 강제로 크게, 줄 맨 앞의 `!`는 그 줄을 1.2배 크게 한다. 예: `!**물뽕**이 / 가장 *소름끼치는* / !**범죄 약물인 이유..**`
- 메모 여러 줄은 `--memo-file memos.txt`.

프리미어 마커로 줄 때: 마커 패널에서 CSV로 내보낸 파일을 그대로 넘긴다. 길이가 있는 마커 하나가 쇼츠 하나가 된다.

```bash
.venv/bin/python scripts/make_short.py --markers markers.csv --video master.mp4 \
  --marker-filter 쇼츠 --out /결과/폴더
```

이미 단어 타임스탬프가 있는 큐 JSON(PLAN.md 2장 형식, 원본 타임라인 기준)이 있으면 받아쓰기를 건너뛴다.

```bash
.venv/bin/python scripts/make_short.py --video master.mp4 --start 12:30 --end 13:05 \
  --title "제목" --cues cues.json --burned-subs off --out /결과/폴더
```

## 결과물 (`<out>/<slug>/`)

| 파일 | 내용 |
|---|---|
| `preview.mp4` | 1080x1920 미리보기. 자막이 박혀 있다. 화질 확인용이고 60초에 40MB쯤이라 메신저에는 올리지 않는다 |
| `preview_chat.mp4` | 같은 미리보기를 720x1280으로 줄인 것. **메신저(Slack 등)에는 이 파일을 올린다** |
| `<slug>.xml` | 프리미어용 FCP7 XML. 1080x1920 시퀀스, V1에 샷마다 클립 하나(원본 파일 참조, 크기·위치 값 포함), V2에 제목 바 PNG, V3에 자막마다 투명 PNG 한 장(미리보기와 같은 모양), 확인이 필요한 샷에 시퀀스 마커 |
| `subs_png/`, `overlay.png` | XML이 참조하는 자막 PNG와 제목 바 PNG. XML과 같은 폴더에 둔 채로 가져온다 |
| `<slug>.srt` | 쇼츠용으로 다시 나눈 자막 |
| `flags.json` | 사람이 봐야 할 샷 목록과 이유 |
| `premiere_values.csv` | 샷별 프리미어 수치(Scale %, Position x/y). XML 위치 해석이 어긋날 때 이 값을 쓴다 |
| `preview_sheet.jpg`, `stills/` | 샷마다 한 장씩 뽑은 결과 프레임 |
| `debug_shots.jpg` | 원본 프레임 위에 검출 상자(초록=얼굴, 파랑=인물)와 선택된 크롭(노랑), 박힌 자막 띠(빨강 선) |
| `plan.json`, `lines.json`, `words.json`, `words.txt`, `timing.json` | 중간 데이터. 다시 돌리거나 고칠 때 쓴다 |
| `emphasis_prompt.txt`, `emphasis.json` | 강조 자막 선택 단계의 프롬프트와 결과(단어 번호) |

`make_short.py`가 끝나면 에이전트는 묻지 않고 아래 "강조 자막 고르기"의 2번(프롬프트 → 답 → `apply` → `--reuse`로 다시 실행)까지 이어서 한다. 그다음 **`preview_sheet.jpg`와 `flags.json`을 직접 열어 보고** 얼굴이 화면 안에 있는지, 자막이 읽히는지 확인한 뒤 보고한다. `needs_review`에 있는 샷은 `stills/shot_NNN.jpg`로 본다.

메신저에서 요청받았으면 보고와 함께 `preview_chat.mp4`를 스레드에 올린다. `preview.mp4`는 올리지 않는다(Slack 업로드가 시간 초과로 실패했다). 올린 뒤에도 결과 폴더 경로는 적는다.

## 처리 순서

1. **구간 추출**: 구간(들)을 잘라 작업용 클립 하나로 만든다. 이후 모든 시간은 이 클립 기준이고, XML을 쓸 때만 원본 시간으로 되돌린다.
2. **샷 분할**: PySceneDetect AdaptiveDetector. 구간을 이어 붙인 지점은 항상 샷 경계다.
3. **검출**: 샷마다 0.3초 간격으로 3~14장을 뽑아 얼굴, 인물, 주목 영역, 화면 글자를 찾는다.
4. **구도 결정** (샷마다 고정 크롭 하나):
   - 얼굴이 있으면 가장 비중 큰 얼굴(크기 x 등장 비율 x 신뢰도) 중심.
   - 비중이 비슷한 얼굴이 둘 이상이고 크롭 폭 안에 들어오면 둘의 가운데(`multi_face`).
   - 두 얼굴이 크롭 폭보다 멀면 `faces_far_apart`: 한쪽이 뚜렷이 크면 그쪽, 아니면 두 얼굴이 들어가는 폭까지만 줄여 넣고 남는 위아래를 블러 배경으로 채운다(`--wide-policy fit|main|center`로 고정 가능).
   - 인물이 샷 안에서 크롭 폭의 20% 넘게 이동하고, 느린 직선 이동으로 계속 화면 안에 둘 수 있을 때만 완만한 팬(`pan`). 아니면 고정 크롭 + `subject_moves`.
   - 얼굴이 없으면 인물 상자 → 주목 영역 → 중앙 순으로 대체하고 `no_face`를 붙인다.
5. **자막**: 큐 JSON의 단어 또는 Scribe v3(용어집의 이름을 함께 보냄) / mlx-whisper 받아쓰기(해당 구간만, 응답 캐시).
6. **자막 재분할**: 규칙(줄 길이, 쉼, 문장부호, 어미·조사)으로 끊을 위치를 정한다. 시간은 항상 단어 타임스탬프에서 코드가 계산한다.
7. **미리보기 렌더**와 8. **XML/SRT/flags 내보내기**.

## 자막 모양과 강조 자막

자막은 채널 쇼츠에서 잰 값으로 그린다(굵은 고딕, 오른쪽 10° 기울임, 검은 외곽선, 나레이션 흰색·대사 노랑). 수치와 글꼴은 `style.json`에 있다. **강조 자막**은 핵심어만 크고 빨갛게, 나머지는 흰색으로 그리는 줄이다.

## 강조 자막 고르기: 기본으로 실행하는 단계

어떤 줄을 강조하고 어떤 말을 핵심어로 삼을지는 편집자의 감각이다. 규칙으로 적는 대신 내 채널의 실제 쇼츠를 예시로 넣어 그 예시를 따르게 한다(`data/`의 예시 파일. 이 묶음에서는 비어 있다).

1. `data/emphasis_model.json`(채널 쇼츠에서 배운 통계 모델)이 있으면 처음 실행 때 그 모델이 강조 줄과 핵심어를 고른다. 이 묶음에는 모델이 들어 있지 않아 처음에는 강조 없이 나온다.
2. **이어서 선택 단계를 실행한다(기본).** 에이전트가 직접 답한다.
   ```bash
   .venv/bin/python scripts/emphasis.py prompt <out>/<slug>     # <out>/<slug>/emphasis_prompt.txt 를 만든다
   ```
   프롬프트에는 `data/`에 넣어 둔 예시 쇼츠의 자막(★ = 강조 줄, «» = 핵심어)과 채널 통계 요약이 있으면 들어가고, 이 작업의 `단어번호:단어` 목록이 들어 있다. 에이전트는 이 파일을 읽고 아래 JSON만 만들어 저장한다. **단어 번호와 글자 수만 답한다. 글자를 고치거나 시간을 쓰지 않는다.**
   ```json
   {"emphasis": [{"word": 10, "chars": 3}, {"word": 118, "chars": 2}]}
   ```
   ```bash
   .venv/bin/python scripts/emphasis.py apply <out>/<slug> answer.json      # 검증 후 emphasis.json 으로 저장
   .venv/bin/python scripts/make_short.py <처음과 같은 인자> --reuse --emphasis-file <out>/<slug>/emphasis.json
   ```
   `apply`는 없는 번호를 버리고 글자 수를 단어 길이 안으로 자른다. `--reuse`라 구도 검출과 받아쓰기는 다시 하지 않는다.
3. LLM 단계를 돌릴 수 없으면 1의 결과를 그대로 쓴다. `GEMINI_API_KEY`가 있으면 2를 `scripts/emphasis.py gemini <out>/<slug> --env-file 경로/.env` 한 줄로 대신할 수 있다.

알아둘 점: 예시를 넣어도 편집자가 고르는 줄과 똑같이 고르지는 못한다. 같은 사람도 볼 때마다 조금씩 다르게 고르는 영역이다. 초안으로 쓰고 사람이 고친다.

- 강조를 줄이거나 늘리려면 프롬프트의 "대략 N~M줄" 범위에 맞춰 답의 개수를 조절하거나, `data/emphasis_model.json`의 `rate_per_line`(기본 0.31, 채널 평균)을 바꾼다.
- 예전 방식(제목에 나온 말만 강조)은 `--emphasis-rule title`, 강조 없이 만들려면 `--emphasis-rule none`.

## 자막을 LLM이 다듬을 때 (선택)

LLM은 시간을 보지도 돌려주지도 않는다. 단어 번호만 고른다.

1. `words.txt`를 읽는다. 한 줄이 현재 자막 한 개이고 `번호:단어` 형태다.
2. 아래 형식의 JSON을 만든다. 모든 키는 선택이다.
   ```json
   {"breaks": [0, 4, 6, 8],
    "emphasis": [10, {"word": 43, "chars": 2, "scale": 1.35}],
    "drop": [53, 54],
    "newlines": [7],
    "narrator": "speaker_1"}
   ```
   - `breaks`: 새 자막이 시작되는 단어 번호.
   - `emphasis`: 강조 자막의 핵심어를 직접 정한다. 번호만 쓰면 그 단어에서 조사를 뺀 부분이 핵심어가 된다. `chars`는 앞에서 몇 글자가 핵심어인지, `scale`은 핵심어 크기(나머지 대비, 기본 1.2). 이 키가 있으면 위 선택 단계의 결과 대신 이 값을 쓴다(`[]`면 강조 없음).
   - `drop`: 화면에 그리지 않을 단어 번호. 지우기만 한다. 글자를 고치거나 바꾸지 않고, 그 자막의 시간은 지운 단어까지 포함해 그대로다.
   - `newlines`: 자막 안에서 둘째 줄이 시작되는 단어 번호.
3. `--sub-overrides overrides.json --reuse`를 붙여 같은 명령을 다시 실행한다. 구도 검출과 받아쓰기는 건너뛰고 렌더만 다시 한다(60초 구간에 13~35초). 화자가 바뀌는 지점은 override와 상관없이 항상 끊긴다.

나레이터 색(흰색)과 대사 색(노랑)은 화자 분리 결과에서 글자만 보고 추정한다. 틀리면 `--narrator speaker_N`으로 지정한다. 큐 JSON의 `speaker`가 `narration`이면 그대로 따른다.

## 글꼴 바꾸기

`style.json`의 `fonts`에서 용도별 목록의 맨 앞에 글꼴 파일 경로를 넣는다(없는 경로는 건너뛰고 다음 것을 쓴다). 크기는 글자 높이(px)로 적혀 있어 글꼴이 바뀌어도 유지된다. 글꼴마다 폭이 다르므로 `scale_x`(가로 비율)와 `char_gap_ratio`(자간)는 다시 맞춘다. 팀 자막 템플릿의 글꼴 파일을 받으면 여기에 넣는다.

## 자주 쓰는 옵션

| 옵션 | 뜻 |
|---|---|
| `--layout titled` (기본) / `full` | 채널 템플릿(위 제목 바 + 1080x1136 영상 창 + 아래 작품명) / 화면 전체 9:16 크롭 |
| `--burned-subs auto` (기본) / `avoid` / `mask` / `off` | 원본에 박힌 자막 처리. 자막 없는 마스터는 `off` |
| `--work-title "작품명"` | 아래 바의 작품명(기본은 메모의 영상명) |
| `--asr scribe` (기본) / `mlx` / `none` | 큐 JSON이 없을 때의 받아쓰기 |
| `--no-preview` | mp4 렌더를 건너뛰고 XML/SRT/flags만 |
| `--reuse` | 같은 작업을 다시 돌릴 때(자막 override, 제목 수정) 이전 구도와 받아쓰기를 그대로 쓰고 자막·렌더·내보내기만 다시 한다 |
| `--work-logo logo.png` | 아래 바에 작품 로고 이미지를 넣는다(없으면 글자) |
| `--narrator speaker_N` | 나레이터 화자를 직접 지정 |
| `--emphasis-file emphasis.json` | 선택 단계(`emphasis.py`)가 만든 강조 줄·핵심어 |
| `--emphasis-rule learned` (기본) / `title` / `none` | 선택 파일이 없을 때의 예비 선택: 채널에서 배운 통계 모델 / 제목 단어 / 없음. `--glossary 파일`은 `title`에서만 쓰인다 |
| `--grade 이름` | `style.json`의 `grades`에 있는 색보정 프리셋을 영상에 적용(기본은 적용 안 함). 프리셋은 특정 쇼츠 한 편에서 잰 값이다 |
| `--no-xml-subtitles`, `--no-xml-overlay` | XML에서 자막 PNG(V3)나 제목 바 PNG(V2)를 뺀다 |
| `--xml-center-mode clip` (기본) / `seq` | XML 위치 값 정규화 방식(아래 참고) |
| `--style style.json` | 줄 길이, 글꼴, 색, 창 위치 등 스타일 값 |

스타일 값은 `style.json`에 있다(영화 리뷰 채널의 쇼츠 10편에서 잰 값이다. 내 채널에 맞게 고친다). 코드가 아니라 이 파일을 고친다.

## 프리미어로 가져오기

1. 파일 > 가져오기에서 `<slug>.xml`을 고른다. 1080x1920 시퀀스가 생기고 V1에 샷별 클립, V2에 제목 바가 놓인다.
2. 자막은 V3에 PNG로 이미 놓여 있다(글자 수정은 안 된다). 글자를 고칠 자막은 `<slug>.srt`를 가져와 팀 자막 템플릿으로 다시 만든다.
3. 시퀀스 마커 `CHECK shotNN`이 붙은 샷만 구도를 확인한다.

**위치 값은 프리미어 26.2.2에서 확인했다(2026-11-12).** 프리미어는 FCP7 XML의 Center 값을 원본 클립 크기에 대한 비율로 읽는다. 그래서 기본값이 `clip`이다. 다른 프로그램이나 버전에서 가져온 뒤 클립의 Position/Scale이 `premiere_values.csv`의 같은 샷 값과 다르면 `--xml-center-mode seq`로 다시 내보낸다. 원본 영상이 AV1·VP9(유튜브에서 받은 파일에 흔함)이면 프리미어가 읽지 못해 영상 클립이 '미디어 오프라인'으로 뜬다. 이때는 실행 중에 경고가 나오고 `flags.json`의 `source_warning`에도 남는다. H.264로 바꾼 파일로 다시 만든다. 블러 배경 레이아웃은 XML에서 크기만 줄인 클립으로 들어가고 블러 레이어는 만들어지지 않는다.

## 손으로 만든 쇼츠와 비교 (평가용)

과거 쇼츠가 롱폼의 어느 구간들로 만들어졌는지 오디오로 찾아내고, 같은 구간을 자동으로 만들어 나란히 본다.

```bash
.venv/bin/python scripts/find_source.py --short real_short.mp4 --long longform.mp4 --refine -o match.json
# match.json 의 memo_ranges 를 메모 줄의 구간으로 그대로 쓴다
.venv/bin/python scripts/make_short.py --memo "영상명 <memo_ranges> 제목" --video-dir ... --out out --slug repro --keep-work
.venv/bin/python scripts/compare.py --real real_short.mp4 --auto out/repro/preview.mp4 --job-dir out/repro -o out/repro/compare
```

`compare/side_by_side.mp4`(왼쪽 사람, 오른쪽 자동), `compare_sheet_*.jpg`, `crop_eval.json`(사람이 잡은 크롭 위치와 자동 크롭의 차이)이 나온다.

## 한계 (보고할 때 숨기지 말 것)

- 효과음, 줌 연출, 자막 등장 모션, 장식 글꼴을 쓴 효과 자막은 만들지 않는다. 색보정은 잰 프리셋을 고를 수 있을 뿐이다.
- **후보 제안의 한계.** 롱폼 2편으로만 재 봤다. 한 편에서는 후보가 사람이 실제로 만든 쇼츠와 무작위 구간보다 뚜렷이 많이 겹쳤고, 다른 한 편에서는 무작위와 구별되지 않았다. 모델이 매긴 자체 점수는 실제 조회수와 맞지 않았다. 후보는 참고로만 쓰고 고르는 것은 사람이 한다.
- 후보 제안은 대본만 본다. 화면(액션, 표정, 볼거리)으로 뜨는 대목은 대본에 드러나지 않으면 놓치고, 대사가 적은 장면은 저평가한다. 모델에 따라 자르는 방식이 크게 다르다(같은 프롬프트에 claude-sonnet-5.5는 18편을 거의 연속 구간으로, gemini-3.1-pro는 4편을 5~9분에 걸친 11~20조각으로 골랐다).
- 복면·뒷모습·어두운 액션 샷은 얼굴이 검출되지 않아 대체 구도가 되고 `no_face`가 붙는다.
- 자막이 박힌 완성본(유튜브 다운로드 등)에서는 자막 띠를 피해 더 좁게 자른다. 띠보다 위로 올라온 큰 효과 자막은 남을 수 있다(`burned_text_in_frame`). 실제 작업은 자막 없는 마스터 + `--burned-subs off`가 전제다.
- 받아쓰기 오류는 고치지 않는다. 정확한 글자는 자막 트랙의 큐 JSON을 `--cues`로 넘겨 받는다.
