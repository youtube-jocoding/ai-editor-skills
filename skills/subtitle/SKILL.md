---
name: subtitle
description: 리뷰 영상 자막 초벌 스킬. 영화·드라마 리뷰 영상(해설자 나레이션 + 작품 속 대사 + 음악·효과음)의 자막을 한 번에 만든다. 작품 제목을 주면 작품 용어집(등장인물·배우·작중 용어)을 찾거나 새로 만들어, 여러 음성 인식기(Scribe v3, MAI-Transcribe-2, mlx-whisper, Qwen3-ASR)의 입력·호스트 에이전트의 큐별 판정 기준·판정 뒤 자동 용어 교정에 모두 쓴다. 코드가 단어 타임스탬프에 맞춰 cues.json·SRT·검수 대상 목록을 만든다. 끝나면 브라우저 검수 화면(영상과 함께 의심 자막만 확인·수정, scripts/review.py)을 띄워 주소를 알려 줄 수 있다. 외부 반출 없는 --local-only 모드 포함. 자막 초벌, 자막 검수 줄이기, 자막 검수 화면, 받아쓰기, 영화 리뷰 자막, movie recap subtitles, multi-ASR subtitle draft 요청에 사용.
---

# subtitle

영상이나 오디오 파일을 넣으면 **큐마다 신뢰도가 붙은 자막 초벌**이 나온다. 편집자는 전체를 다 보지 않고 표시된 큐부터 본다.

여러 받아쓰기 → 에이전트 판정 → 단어 경계 스냅 방식을, 나레이션에 작품 대사와 음악이 섞인 리뷰 영상에 맞춘 스킬이다. 한 사람이 말하는 강의 영상용 방식과 다른 점:

| | 강의 영상용 방식 | 이 스킬 |
|---|---|---|
| 대상 소리 | 한 사람이 말하는 강의·브이로그 | 나레이션 + 영화 대사 + 음악이 섞인 믹스 |
| 뼈대 인식기 | Scribe | Scribe v3 (`numbers_format=digits`, 용어집 키텀). v2는 `--scribe-model scribe_v2` |
| 보컬 분리 | 없음 | 선택 (`--separate`, 기본 꺼짐) |
| 용어집 | 판정 프롬프트에만 | 인식기 키텀 + 판정 기준 + 판정 뒤 자동 교정(표시 남김) |
| 출력 | 단어 JSON | `cues.json` + SRT + 검수 대상 목록 |
| 보안 | 클라우드 전제 | `--local-only` (로컬 인식기만) |

원칙 두 가지.

1. **글자와 시간을 분리한다.** 판정하는 에이전트는 큐 ID와 후보 글자만 받고, 큐 ID와 고른 글자만 돌려준다. 타임스탬프는 보지도 쓰지도 않는다. 시간은 스크립트만 다룬다.
2. **작업 파일은 `cues.json`이다.** SRT와 검수 목록은 여기서 뽑는 출력물이다.

판정자는 이 스킬을 실행하는 에이전트(호스트 에이전트)다. 특정 모델이나 회사에 묶여 있지 않다. JSON 파일을 읽고 쓸 수 있는 에이전트면 된다.

## 입력

| 입력 | 필수 | 설명 |
|---|---|---|
| 영상 또는 오디오 파일 | 예 | ffmpeg가 읽는 형식 |
| 작품 제목 `--work "제목"` | 사실상 예 | 이 제목의 작품 용어집을 찾거나 만들어 쓴다. 채널 용어집(`_channel.json`)도 같은 폴더에서 자동으로 읽는다 |
| 모은 용어 `--terms-json` | 아니오 | 1단계에서 호스트가 모은 등장인물·배우·작중 용어. 작품 용어집에 합친다 |
| 영상 설명 `--description` | 아니오 | 설명란 텍스트 파일. 작품 용어집에 합친다 |
| 대본 `--script` | 아니오 | 나레이션 대본 텍스트. 내용으로 정렬해 `script` 후보와 `script_ref`로 붙이고, 반복되는 이름 꼴 단어를 용어집 후보로 올린다 |
| 구간 `--start S --end E` | 아니오 | 초 단위. 큐 시간은 원본 파일 기준으로 유지 |
| 용어집 폴더 `--glossary-dir` | 아니오 | 기본은 `$AIEDITOR_GLOSSARY_DIR`, 없으면 스킬 폴더의 `glossary/`. 팀이 함께 쓰는 폴더(NAS)를 가리키게 하면 용어집이 쌓인다 |

용어집 파일을 직접 지정하려면 `--glossary`, `--channel-glossary`를 쓰고, 용어집 없이 돌리려면 `--no-glossary`를 준다.

## 절차

스킬 폴더(이 SKILL.md가 있는 폴더)로 `cd`한 뒤, 그 안의 `.venv/bin/python`으로 실행한다(아래 "설치"에서 만든 것. macOS에는 `python` 명령이 없고 시스템 `python3`에는 필요한 패키지가 없다). `OUT`은 스킬 폴더 밖의 작업 폴더를 절대 경로로 준다. 사용자가 정하지 않으면 처음 작업 폴더(셸이 처음 열린 폴더. `cd`하기 전에 `pwd`로 확인) 아래 `<영상 이름>_subtitle/`. 자막 한 편은 아래 네 단계를 이어서 한 번에 한다.

에이전트가 셸 도구로 실행할 때(Hermes 등) 지킬 것:

- **키**: 셸에는 API 키가 환경변수로 넘어오지 않는다. 2단계 명령에 `--env-file ~/.hermes/.env`(Hermes의 키 파일)를 붙인다. 키가 안 읽히면 클라우드 인식기를 건너뛰고 로컬 인식기만으로 끝나 정확도가 떨어지므로, 출력의 `[asr] scribe: ok`, `[asr] mai: ok`를 확인한다. 키 값은 출력하지 않는다.
- **긴 명령은 백그라운드로**: 2단계 받아쓰기는 5분 영상에 1분 남짓 걸리고(2026-11-12, 이 스킬을 시험한 맥에서 잰 값) 영상이 길수록 늘어나 셸 명령 제한 시간(Hermes 기본 180초)을 넘는다. 처음부터 에이전트 도구의 백그라운드 실행으로 돌리고(Hermes: `terminal(command=…, background=true, notify=true)`. Hermes는 명령 안에 `nohup`이나 `&`를 쓰면 거부한다. 그런 기능이 없는 환경에서만 `nohup … > OUT/transcribe.log 2>&1 &`) 끝날 때까지 기다린다. 마지막 줄이 `NEXT: judge …`이면 끝난 것이다. 중간에 끊겼으면 같은 명령을 다시 실행한다. 받아 둔 인식기 결과(`OUT/asr/*.json`)는 다시 받지 않는다.

### 1단계: 용어 모으기 (호스트 에이전트)

받아쓰기 전에 이 작품의 고유명사를 모아 `OUT/terms.json`으로 저장한다. 이미 용어집이 있는 작품이면 빠진 이름만 보탠다.

- 대본이 있으면 대본에서 등장인물 이름과 작중 용어를 뽑는다. **가장 효과가 큰 출처다.** 시험에서 남은 고유명사 오류는 전부 용어집에 없던 조연 이름이었다.
- 영상 제목과 설명란.
- 공개 웹 페이지(방송사 인물 소개, 영화 DB, 위키)에서 등장인물, 배우, 감독, 지명, 조직, 작중 용어.
- 페이지에 실제로 적힌 것만 넣고 출처를 남긴다. 확인하지 못한 이름은 `"fuzzy": false`로 둔다.

```json
[{"term": "민준호", "type": "character", "short": ["준호"], "source": {"kind": "script", "ref": "대본.txt"}},
 {"term": "강지선", "type": "character", "short": ["지선"], "source": {"kind": "web", "ref": "https://…"}}]
```

### 2단계: 받아쓰기 (스크립트)

```bash
.venv/bin/python scripts/transcribe.py <영상> --out OUT --work "작품 제목" [--env-file ~/.hermes/.env] [--terms-json OUT/terms.json] [--description 설명란.txt] [--script 대본.txt] [--start S --end E]
```

- 작품 용어집을 제목으로 찾고, 없으면 만든다. `--terms-json`, `--description`, `--script`를 주면 거기에 합친다. 같은 작품의 다음 편에서는 `--work`만 주면 된다.
- `OUT/asr/*.json`: 인식기별 결과. 한 번 받은 결과는 다시 과금되지 않는다.
- `OUT/keyterms.txt`: 인식기에 보낸 표준 표기 목록.
- `OUT/cues.skeleton.json`: 시간이 들어 있는 큐 뼈대. **손대지 않는다.**
- `OUT/judge_input.json`: 큐 ID + 후보 글자 + 힌트 + 용어집. 타임스탬프 없음.

키가 없는 인식기는 건너뛰고 그 사실을 출력한다. 실행은 계속된다. 용어집에 제목밖에 없으면 그 사실도 출력한다.

### 3단계: 판정 (호스트 에이전트)

`references/judge.md`를 읽고, `OUT/judge_input.json`을 읽어 `OUT/judge_output.json`(또는 `.tsv`)을 쓴다. 큐마다 고른 `text`와 `confidence`(`high` / `medium` / `low`).

- 큐는 시간순이다. 앞뒤 큐가 문맥이다.
- `cand`가 있는 큐는 전부 답한다. 모든 인식기가 일치한 `all` 큐는 그대로 받아들일 때 생략할 수 있다.
- 어느 후보에도 없는 말을 지어내지 않는다. 이름은 `glossary`의 표기를 따른다(`not`에 적힌 표기는 틀린 표기다).
- 긴 영상은 150큐 안팎으로 나눠 판정하고 같은 파일에 이어 쓴다. 하위 에이전트를 쓸 수 있는 환경이면 묶음마다 하나씩 맡겨도 된다. 규칙은 같은 `references/judge.md`.

`.venv/bin/python scripts/show_judge.py OUT --from 1 --to 150`으로 한 줄에 큐 하나씩 볼 수 있다.

### 4단계: 마무리 (스크립트)

```bash
.venv/bin/python scripts/finalize.py OUT [--policy judge|balanced|strict] [--srt-mark] [--no-glossary-fix]
```

2단계에서 쓴 용어집을 그대로 읽어, 판정 뒤에 남은 근사 오인식을 표준 표기로 고친다.

`OUT/`에 생기는 것:

- `<이름>.cues.json`: 큐 목록(아래 형태)과 `meta`
- `<이름>.srt`: 큐에서 뽑은 SRT (`--srt-mark`를 주면 표시된 큐 앞에 `[?]` / `[??]`)
- `<이름>.flagged.json`, `<이름>.flagged.tsv`: 신뢰도가 `medium`·`low`인 큐만, 후보를 나란히
- `<이름>.glossary_fixes.tsv`: 용어집 자동 교정 내역 전부

끝나면 사용자에게 큐 수, 표시된 큐 수, 실행된 인식기, 건너뛴 것, 쓴 용어집과 용어 수, 자동 교정 건수를 알린다.

### 검수 화면 띄우기 (스크립트)

4단계가 끝나면 편집자가 브라우저에서 영상과 함께 의심 자막만 넘겨 보며 고칠 수 있게 검수 서버를 띄운다. 프리미어도 설치도 필요 없고, 파이썬 표준 라이브러리만 쓴다(`requirements.txt` 없이도 돈다).

```bash
.venv/bin/python scripts/review.py <영상> OUT/<이름>.cues.json [--port 8780] [--host 127.0.0.1] [--out 폴더]
```

- 서버가 뜨면 표준 출력에 주소 한 줄(`http://127.0.0.1:8780/`)을 쓴다. 자막 수와 저장 폴더 같은 안내는 표준 오류로 나간다. 포트가 이미 쓰이고 있으면 오류를 내고 끝나므로 `--port`로 다른 번호를 준다.
- **메신저에서 요청받았을 때**: 서버는 스스로 끝나지 않는다. 포트는 `--port 0`으로 준다. 빈 포트를 골라 띄우므로 다른 검수 서버와 부딪히지 않는다(기본 8780은 이미 쓰이고 있을 수 있고, 그때 백그라운드로 띄운 서버는 조용히 죽는다). 에이전트 도구의 백그라운드 실행으로 띄운다(Hermes: `terminal(command="… --port 0 > OUT/review.url 2> OUT/review.err", background=true, persist_on_release=true)`. 대화가 정리돼도 서버가 남게 하는 옵션이다. 명령 안에 `nohup`이나 `&`를 쓰면 거부된다. 그런 기능이 없는 환경에서만 `nohup … > OUT/review.url 2> OUT/review.err &`). 띄운 뒤 `OUT/review.url`의 첫 줄(주소)을 읽고, `curl -s <주소>api/session`의 `title`이 이 영상의 파일 이름인지 확인한 다음 그 주소를 답한다. 검수가 끝나기를 기다리지 말고 바로 답한다.
- 이 컴퓨터가 아닌 다른 기기에서 열어야 하면 `--host 0.0.0.0`으로 띄운다. 그러면 주소가 이 컴퓨터의 네트워크 주소로 나온다. 같은 네트워크의 누구나 영상을 보고 자막을 고칠 수 있게 되므로 검수가 끝나면 반드시 서버를 내린다. 기본값(`127.0.0.1`)은 이 컴퓨터에서만 열린다.
- 화면은 의심 자막(`confidence`가 `low`·`medium`인 큐)을 시간순으로 먼저 보여 준다. 실제 영상 한 편에서 354줄 중 76줄(21%)이었다. "넓게 보기"는 확실함이지만 `flags`가 붙은 큐까지(같은 영상에서 195줄), "전체 보기"는 모든 큐를 보여 준다. 자막을 고르면 시작 0.5초 전부터 끝까지 들려주고, 후보를 누르거나 숫자 키 1~9로 고르거나 직접 고친 뒤 Enter로 확인하면 다음 의심 자막으로 넘어간다. 용어집이 고친 큐는 무엇이 무엇으로 바뀌었는지 보인다.
- 확인할 때마다 `--out` 폴더(기본은 cues.json이 있는 폴더)에 저장한다. 원본 `cues.json`은 고치지 않는다. 한 번도 확인하지 않으면 파일이 생기지 않는다.
  - `<이름>.corrected.cues.json`: 원본과 같은 구조. 확인한 큐에 `review: {status, source, changed, before, at}`
  - `<이름>.corrected.srt`: 전체 자막. 화면의 "SRT 받기"로도 받는다
  - `edits.jsonl`: 글자가 바뀐 확정만 한 줄씩 덧붙인다 (`{id, before, after, time, source, cue_start, cue_end, file}`)
- 창을 닫거나 서버를 내렸다가 같은 명령으로 다시 띄워도 완료 표시가 이어진다. 진행 상황은 `curl -s http://127.0.0.1:8780/api/session`의 `progress`(`done` / `total`)로 볼 수 있다.
- 영상은 브라우저가 재생할 수 있는 형식이어야 한다. 재생이 안 되면 화면에 안내가 뜨고, 자막을 고치고 저장하는 것은 그대로 된다.

편집자가 검수를 끝냈다고 하면:

1. 서버를 내린다(띄운 프로세스를 종료).
2. `edits.jsonl`을 아래 "용어집에 반영"대로 `glossary.py learn`에 넣는다.
3. `<이름>.corrected.srt`를 넘긴다. 프리미어에서는 파일 > 가져오기로 불러와 타임라인에 끌어다 놓는다. 고친 것이 하나도 없어 corrected 파일이 없으면 4단계의 `<이름>.srt`를 넘긴다.

### 검수가 끝난 뒤: 용어집에 반영

편집자가 검수 화면(또는 프리미어 패널)에서 고친 기록(`edits.jsonl`)이 있으면 용어집에 새 이름과 오표기를 제안받는다. 확인한 뒤 `--apply`로 반영하면 같은 작품의 다음 편부터 쓰인다.

```bash
.venv/bin/python scripts/glossary.py learn edits.jsonl --glossary glossary/<작품>.json [--apply]
```

## 큐 형태

```json
{
  "id": "c0142",
  "start": 723.48,
  "end": 726.10,
  "speaker": "narration",
  "text": "놀란 감독의 오펜하이머는",
  "confidence": "low",
  "flags": ["asr_disagree", "proper_noun"],
  "candidates": {"scribe": "…", "mai": "…", "whisper": "…", "qwen": "…"},
  "script_ref": "S041",
  "words": [{"w": "놀란", "s": 723.48, "e": 723.81}]
}
```

- `speaker`: `narration`(화자 분리에서 가장 많이 말한 목소리), `dialogue`, `unknown`(화자 분리 없음). 참고값이다.
- `flags`: `asr_disagree`, `asr_split`(고른 글자를 지지하는 인식기가 절반 미만), `single_source`, `spine_missing`, `judge_edit`, `proper_noun`, `number`, `low_asr_conf`, `script_mismatch`, `glossary_fix`, `style_rule`, `not_judged`.
- `glossary_fix`가 붙은 큐에는 고치기 전 글자가 `_was`에, 치환 내역이 `glossary_fixes`에 남는다. 시간(`start`, `end`, `words[].s/e`)은 바뀌지 않는다.
- 검수 화면의 색: `low` 빨강, `medium` 노랑, `high`인데 `asr_disagree`가 있으면 선택적 3단계, 나머지는 통과.

## 표시 정책 (`--policy`)

- `judge`: 판정자가 말한 그대로.
- `balanced`(기본): 판정 신뢰도를 쓰되, 인식기 하나만 들은 큐·뼈대 인식기가 놓친 큐·후보에 없는 글자·지지 부족·대본 불일치·용어집 근사 교정은 `medium` 이하로.
- `strict`: `balanced`에 더해 인식기끼리 한 글자라도 다르거나 숫자·용어집 용어·낮은 인식 확신이 있으면 `medium`. 표시 비율이 두 배 이상 늘어난다.

## 용어집

용어집은 이 스킬 안에서 만들고 쓴다. 별도 스킬을 먼저 부를 필요가 없다. `glossary/`에는 채널 용어집(`_channel.json`, 처음에는 비어 있다)이 있고, `--work`로 돌릴 때마다 작품별 파일이 여기에 쌓인다. `scripts/glossary.py`는 독립 스킬 `glossary`와 같은 코드라서, 나레이션이나 일본어 작업에서도 같은 파일을 쓸 수 있다.

용어집은 세 군데에 쓰인다.

1. **키텀**: 표준 표기와 줄임 이름을 Scribe(`keyterms`), whisper(프롬프트), Qwen(핫워드)에 보낸다. MAI-Transcribe-2는 받지 않는다.
2. **판정 기준**: `judge_input.json`의 `glossary`로 판정자에게 준다.
3. **자동 교정**: 판정 뒤 `finalize.py`가 표준 표기의 근사 오인식을 고친다. 통째 어절(조사 제외)만, 3음절 이상만, 자모 거리 1 이하만, 금지어 제외. 고친 큐는 `glossary_fix` 표시와 `_was`가 남고 `balanced`에서는 `medium`이 된다. 끄려면 `--no-glossary-fix`, 등록된 오표기만 고치려면 `--no-fuzzy`.

## 로컬 전용 모드

```bash
.venv/bin/python scripts/transcribe.py <영상> --out OUT --work "작품 제목" --local-only
```

- mlx-whisper large-v3와, `mlx-audio`가 있으면 Qwen3-ASR만 돌린다. 클라우드 인식기는 시작하지 않고 API 키도 읽지 않는다. `--separate`(보컬 분리)도 로컬이다.
- 3단계 판정은 호스트 에이전트가 쓰는 모델로 큐 **글자**가 나간다. 글자도 나가면 안 되면 호스트를 로컬 모델로 돌리거나 3단계를 건너뛴다. 그러면 `finalize.py`가 뼈대 인식기 글자를 쓰고 불일치를 전부 표시한다.
- 정확도가 낮고 화자 구분(`speaker`)이 없다. 아래 수치 참고.

## 시험에서 확인된 것 (2026-11-12, 영화 리뷰 영상 3편 각 9분, 정답지는 화면 자막 OCR)

- 인식기 하나만 쓸 때 글자 오류율: MAI-Transcribe-2 3.5%, Scribe v3 4.4%, Scribe v2 5.1~5.2%, Qwen3-ASR 10.7%, whisper large-v3 15.6%. 판정 후 2.2~2.8%.
- Scribe v3는 v2보다 대사에서 낫고, 숫자를 아라비아 숫자로 돌려주며, 단어 시각은 v2와 거의 같다. 그래서 뼈대로 쓴다.
- 보컬 분리(Demucs)는 일관된 이득이 없었다. 기본은 끈다.
- whisper는 이전 문맥 조건을 끄면 음악 밑 대사를 통째로 빠뜨린다. 그래서 켜 두었고, 가끔 생기는 반복 문구는 교차 확인에서 드러난다.
- 표시 재현율: `balanced`로 큐의 22~24%를 표시하면 정답지와 다른 큐의 60~74%가 걸린다. `strict`로 46~58%를 표시하면 81~92%. **아직 "표시 안 된 큐는 안 봐도 된다"고 할 수준이 아니다.**
- 모든 인식기가 똑같이 틀리는 큐(구어체 표기 `것 같아`/`거 같아`, 짧은 감탄사 누락, 용어집에 없는 이름)는 표시로 잡히지 않는다. 대본과 용어집이 있어야 줄어든다.
- 용어집 키텀은 12~24개 규모에서 측정 가능한 효과가 없었다. 이름을 바로잡은 것은 판정 단계였다(고유명사 오류 14/94 → 4/94).

## 설치

```bash
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env    # 쓸 클라우드 인식기의 키만. --local-only에는 필요 없음
```

- `ffmpeg`, `ffprobe`가 PATH에 있어야 한다.
- 키는 환경변수 → `--env-file` → `$AIEDITOR_ENV_FILE` → `./.env` → 스킬 폴더 `.env` 순으로 찾는다.
- 로컬 인식기 두 개는 Apple Silicon(MLX)이 필요하다. 클라우드 인식기는 어디서나 돈다.
- 첫 로컬 실행 때 `mlx-community/whisper-large-v3-mlx`(약 3GB)와 `mlx-community/Qwen3-ASR-1.7B-8bit`를 내려받는다.

## 파일

- `scripts/transcribe.py`: 오디오 준비, 인식기 실행, 판정 작업 목록
- `scripts/judge_prep.py`: 큐 자르기, 인식기 결과의 내용 정렬, 힌트. 단독 실행하면 ASR을 다시 돌리지 않고 작업 목록만 다시 만든다(`.venv/bin/python scripts/judge_prep.py OUT --max-chars 12`)
- `scripts/finalize.py`: 신뢰도 정책, 단어 시각 스냅, 용어집 교정, cues.json / SRT / 검수 목록
- `scripts/glossary.py`: 용어집 만들기, 키텀 내보내기, 자동 교정, 수정 기록에서 배우기 (`glossary`와 같은 코드)
- `glossary/`: 채널 용어집 `_channel.json`과 작품 용어집. `--work`로 만든 파일이 여기에 쌓인다
- `scripts/separate.py`: 로컬 보컬 분리(선택)
- `scripts/show_judge.py`: 판정 작업 목록 보기
- `scripts/review.py`, `review/`: 브라우저 검수 화면 서버와 화면 파일(`index.html`, `app.js`, `style.css`). 표준 라이브러리만 사용, 외부 자원 없음
- `tests/test_review.py`: 검수 서버 점검 (`python3 -m unittest discover -s tests`)
- `scripts/asr/`: 인식기별 래퍼 (`scribe.py`는 `--model scribe_v3|scribe_v2`)
- `references/judge.md`: 판정 규칙
- `assets/style_rules.tsv`(기본 비어 있음), `assets/glossary_template.txt`
