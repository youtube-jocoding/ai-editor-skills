---
name: narration
description: 나레이션 대본(텍스트)을 복제한 목소리로 읽어 문장별 wav, 이어 붙인 wav, 자막용 큐 JSON을 만든다. 대본을 문장으로 나누고, 문장마다 여러 번(기본 3번) 합성한 뒤 받아쓰기 대조(글자 오류율)·말 속도·화자 유사도로 자동 채점해 가장 좋은 것을 고르고, 점수가 낮은 문장만 사람이 듣도록 표시한다. MiniMax, ElevenLabs, Fish Audio 중에서 고를 수 있고, 줄마다 붙인 연기 지시([속삭이듯] 등)를 서비스별 감정 조절 기능으로 바꿔 보내며, 용어집 JSON으로 이름·숫자·영어 읽는 법을 맞춘다. "나레이션 만들어줘", "대본을 내 목소리로", "AI 나레이션", "TTS로 읽어줘", "이 문장만 다시 뽑아줘", narration, voice-over, voice clone TTS 요청에 쓴다.
---

# narration

대본을 넣으면 복제한 목소리의 나레이션과, 문장마다 시작·끝 시간이 적힌 큐 파일이 나옵니다.
사람이 할 일은 **표시된 문장만 듣는 것**입니다.

이 스킬은 특정 에이전트에 묶여 있지 않습니다. 셸에서 파이썬 스크립트를 실행하고 JSON 파일을 읽을 수 있는
에이전트(이하 "호스트")라면 그대로 쓸 수 있습니다. 판단을 모델에 맡기는 단계는 없고 전부 스크립트가 합니다.

## 준비

1. 파이썬 3.10 이상에 `requirements.txt`를 설치합니다. 꼭 필요한 것은 `requests`, `numpy`, `soundfile` 세 가지입니다.
   - `mlx-whisper`가 있으면(애플 실리콘) 받아쓰기 대조를 로컬에서 합니다. 없으면 `ELEVENLABS_API_KEY`로 Scribe API를 씁니다.
   - `speechbrain`과 `torch`가 있고 실제 나레이션 wav 폴더를 알려 주면 화자 유사도도 채점합니다. 없으면 그 항목만 빠집니다.
   - `ffmpeg`는 없어도 됩니다. 서비스가 돌려준 wav를 바로 읽지 못할 때만 씁니다.
2. 키와 음성 ID를 정합니다. **환경 변수로 주거나, 키 파일(기본 `~/.hermes/.env`)에 같은 이름으로 적어 둡니다.** 환경 변수가 우선합니다. 스크립트는 값을 출력하지도 결과 파일에 쓰지도 않습니다.

| 서비스 | 키 | 음성 ID | 모델 바꾸기(선택) |
|---|---|---|---|
| MiniMax | `MINIMAX_API_KEY` | `MINIMAX_VOICE_ID` | `AIEDITOR_MINIMAX_MODEL` (기본 `speech-2.8-hd`), `MINIMAX_API_HOST` (기본 `https://api.minimax.io`) |
| ElevenLabs | `ELEVENLABS_API_KEY` | `ELEVENLABS_VOICE_ID` | `AIEDITOR_ELEVENLABS_MODEL` (기본 `eleven_v4`) |
| Fish Audio | `FISH_AUDIO_API_KEY` | `FISH_VOICE_ID` | `AIEDITOR_FISH_MODEL` (기본 `s2.1-pro`, `drama-3` 가능) |

그 밖의 선택 변수:

- `NARRATION_PROVIDER`: `--provider`를 생략했을 때 쓸 서비스.
- `AIEDITOR_NARRATION_REF_DIR`: 실제 나레이션 wav가 3개 이상 든 폴더. 화자 유사도의 기준이 됩니다(10개 이상 권장).
- `AIEDITOR_GLOSSARY_DIR`: 용어집 폴더. `--glossary`와 같습니다.
- `AIEDITOR_WHISPER_MODEL`, `AIEDITOR_SCRIBE_MODEL`: 받아쓰기 모델 바꾸기.

MiniMax의 복제 음성은 7일 동안 쓰지 않으면 서비스가 지웁니다. 오래 쉰 뒤에는 음성이 남아 있는지 먼저 확인하세요.

## 대본 형식

일반 텍스트입니다. 한 줄에 한 문장이든 여러 문장이든 상관없습니다.

```text
# 으로 시작하는 줄은 무시합니다.
고작 반나절 만에 100억이 사라졌습니다.
[긴장감 있게] 그리고 그날 밤, 깊게 잠든 그녀의 집에 도어락 소리가 울려 퍼지기 시작하죠.
[비꼬듯] 네, 그야말로 완벽한 계획이었습니다. 단 3초 만에 들통났다는 것만 빼면요.

빈 줄은 문단 경계입니다. 이어 붙일 때 간격이 더 깁니다.
```

- **연기 지시**는 줄 맨 앞에 대괄호로 하나만 씁니다. 그 줄의 모든 문장에 적용됩니다.
- 문장은 `. ? ! …`에서 나눕니다. 소수점(3.5)과 문장 중간의 말줄임표("그 남자가... 바로")에서는 나누지 않습니다.
- 8글자보다 짧은 조각("그리고 마침내!")은 옆 문장에 붙입니다(`--min-chars`).
- 문장 ID는 `s001`부터 순서대로 붙습니다. 대본을 고치면 ID가 밀릴 수 있으니, 다시 뽑을 문장은 고친 뒤의 ID로 지정하세요.

## 실행

스킬 폴더(이 SKILL.md가 있는 폴더)로 `cd`한 뒤 그 안의 `.venv/bin/python`으로 실행합니다(설치 스크립트가 만든 것. macOS에는 `python` 명령이 없고 시스템 `python3`에는 필요한 패키지가 없습니다). `.venv`가 없으면 `uv venv .venv --python 3.12` 뒤 `uv pip install --python .venv/bin/python -r requirements-core.txt`로 만듭니다. `OUT`은 스킬 폴더 밖의 작업 폴더를 절대 경로로 줍니다.

에이전트가 셸 도구로 실행할 때(Hermes 등) 지킬 것:

- **키**: 셸에는 키와 음성 ID가 환경 변수로 넘어오지 않습니다. 스크립트가 Hermes의 키 파일(`~/.hermes/.env`)을 스스로 읽으므로 따로 할 일은 없습니다. 다른 파일을 쓰려면 `--env-file`을 붙입니다. 키 파일을 열어 보거나 값을 출력하지 않습니다.
- **대본**: 요청에 들어 있는 대본을 `OUT/script.txt`로 저장해 넘깁니다. 대본은 고치지 않습니다.
- **서비스**: 요청이 서비스를 말하면(`MiniMax로`, `Fish로`, `ElevenLabs로`) `--provider`로 넘기고, 말하지 않으면 생략합니다(키 파일의 `NARRATION_PROVIDER`, 없으면 MiniMax).
- **읽는 법 등록**: 사람이 "'○○'은 '△△'로 읽어", "용어집에 읽는 법을 등록해 줘"라고 하면 스킬 폴더의 `glossary/readings.json`에 `"○○": "△△"` 한 줄을 더합니다(`{"표기": "읽는 법"}` 형태의 JSON. 이미 있으면 값을 바꿉니다). `--glossary`를 생략하면 이 폴더를 읽으므로 다음 작업부터 자동으로 적용됩니다. 등록한 뒤 그 표기가 든 문장은 `--regen`으로 다시 뽑고, 무엇을 등록했는지 알립니다. 다른 폴더를 쓰려면 `AIEDITOR_GLOSSARY_DIR`나 `--glossary`로 줍니다.
- **시간**: 한두 문장은 바로 실행해 결과를 기다립니다(10초 안팎). 긴 대본은 아래처럼 백그라운드로 돌립니다.
- **보고**: 끝나면 문장 수, 전체 길이, 쓴 서비스, 다시 들어 볼 문장을 알리고 `OUT/narration.wav`를 대화에 올립니다. 올릴 수 없으면 경로를 알립니다. `[서비스] environment variable(s) not set`으로 끝나면 빠진 이름을 그대로 전하고 멈춥니다.

```bash
# 1) 먼저 무엇을 보낼지 확인 (API를 부르지 않음)
.venv/bin/python scripts/narrate.py 대본.txt --out OUT --glossary 용어집폴더 --dry-run

# 2) 합성 + 채점 + 선택 + 이어 붙이기
.venv/bin/python scripts/narrate.py 대본.txt --out OUT --glossary 용어집폴더 [--provider minimax|elevenlabs|fish] [--takes 3]

# 3) 표시된 문장만 다시 뽑기 / 사람이 고른 후보로 바꾸기
.venv/bin/python scripts/narrate.py 대본.txt --out OUT --glossary 용어집폴더 --regen s003,s011
.venv/bin/python scripts/narrate.py 대본.txt --out OUT --glossary 용어집폴더 --pick s003=2
```

**대본 전체는 3분 넘게 걸립니다. 백그라운드로 실행하세요.** 시험에서 6문장×3번에 1분 15초가 걸렸고(합성 21초, 나머지는
채점과 모델 불러오기), 시간은 문장 수에 비례합니다. 150문장이면 30분 안팎으로 보세요. 호스트는 이렇게 합니다.

1. 명령을 백그라운드 프로세스로 시작하고 표준 출력을 로그 파일로 보냅니다.
   예: `nohup .venv/bin/python scripts/narrate.py 대본.txt --out OUT > OUT/run.log 2>&1 &`
2. 기다리는 동안 `OUT/status.json`을 읽어 진행 상황을 봅니다(`state`: `synthesizing` → `scoring` → `done`, `done`/`total`).
3. 로그 마지막 줄이 `DONE …`이거나 `status.json`의 `state`가 `done`이면 끝난 것입니다. 그때 사용자에게 문장 수, 전체 길이,
   표시된 문장 ID를 알립니다. 오류로 끝나면 로그의 마지막 줄을 그대로 전합니다.

같은 명령을 다시 실행해도 이미 만든 후보는 다시 만들지 않습니다(비용이 다시 들지 않음). 대본의 문장, 읽는 법, 연기 지시가
바뀐 문장만 새로 만듭니다.

주요 옵션:

| 옵션 | 기본 | 뜻 |
|---|---|---|
| `--takes N` | 3 | 문장마다 만들 후보 수 |
| `--gap`, `--para-gap` | 0.35, 0.7 | 문장 사이, 문단(빈 줄) 사이 무음 길이(초) |
| `--target-rate` | 한국어 5.0 | 실제 나레이션 속도(초당 음절). 이 값에서 멀수록 감점 |
| `--asr` | auto | `mlx`(로컬), `scribe`(API), `none`(받아쓰기 대조 끔) |
| `--ref-dir` | 환경 변수 | 화자 유사도 기준이 될 실제 녹음 폴더 |
| `--flag-cer`, `--flag-rate`, `--flag-score` | 0.05, 0.25, 0.70 | 사람에게 넘기는 기준 |
| `--lang` | ko | `ja`는 아래 "일본어" 참고 |

## 출력물

```text
OUT/
  sentences/s001.wav …     문장별 최종본(앞뒤 무음을 다듬고 음량을 맞춤)
  takes/s001.t1.wav …      모든 후보. 사람이 들어 볼 때 씁니다
  narration.wav            전체를 이어 붙인 파일
  narration.cues.json      문장별 큐. narration.wav 안의 정확한 시작·끝 시간
  flagged.json / .txt      사람이 들어야 할 문장과 이유
  manifest.json            전체 상태(문장, 읽는 법, 후보별 점수, 선택). 키와 음성 ID는 들어가지 않습니다
  status.json              진행 상황
```

`narration.cues.json`은 자막 트랙과 같은 큐 형태입니다. 받아쓰기 없이 이 파일로 나레이션 자막의 시간을 맞출 수 있습니다.

```json
{
  "id": "n0002",
  "start": 4.58,
  "end": 10.46,
  "speaker": "narration",
  "text": "그리고 그날 밤, 깊게 잠든 그녀의 집에 도어락 소리가 울려 퍼지기 시작하죠.",
  "confidence": "medium",
  "flags": ["note_inexact"],
  "candidates": {"tts_asr": "그리고 그날 밤 깊게 잠든 그녀의 집에 도어락 소리가 울려 퍼지기 시작하죠."},
  "script_ref": "s002",
  "clip": {"file": "sentences/s002.wav", "start": 4.54, "end": 10.58, "take": 3},
  "words": [{"w": "그리고", "s": 4.58, "e": 4.72}],
  "words_source": "asr"
}
```

- `start`/`end`는 소리가 실제로 나는 구간이고 표본 단위로 계산한 값입니다. `clip`은 무음 여백까지 포함한 문장 파일의 자리입니다.
- `text`는 대본 그대로입니다(읽는 법으로 바꾸기 전). 자막에는 이 값을 씁니다.
- `words`는 채점할 때 돌린 받아쓰기의 단어 시간이라 대략적인 값입니다(`words_source: "asr"`). 받아쓰기를 끄면 없습니다.
- `confidence`: 사람이 들어야 하는 표시(`tts_`로 시작)가 있으면 `low`, 다른 표시만 있으면 `medium`, 없으면 `high`.

## 자동 채점과 표시

후보마다 세 가지를 재고 0~1 점수로 합칩니다(발음 0.6, 속도 0.2, 화자 0.2. 잴 수 없는 항목은 빼고 다시 나눔).

| 항목 | 재는 법 | 감점이 최대가 되는 지점 |
|---|---|---|
| 발음 | 후보를 받아쓴 글과 보낸 글의 글자 오류율. 숫자는 읽는 법으로 바꿔 비교 | 오류율 10% |
| 속도 | 초당 음절 수(앞뒤 무음 제외)를 실제 속도와 비교 | 1.35배 빠르거나 느림 |
| 화자 | ECAPA 화자 임베딩을 실제 녹음들의 평균과 비교 | 실제 녹음끼리의 값보다 0.15 낮음 |

가장 점수가 높은 후보가 `sentences/`에 들어갑니다. 그 후보가 아래에 걸리면 `flagged`에 올라갑니다.

| 표시 | 뜻 |
|---|---|
| `tts_cer_high` | 글자 오류율이 5%를 넘음. 받아쓴 글이 `heard`에 있습니다 |
| `tts_rate_off` | 속도가 실제와 25% 넘게 다름 |
| `tts_speaker_low` | 화자 유사도가 실제 녹음끼리의 값보다 0.15 넘게 낮음 |
| `tts_score_low`, `tts_silent`, `tts_failed` | 종합 점수 0.7 미만, 소리 없음, 합성 실패 |
| `note_inexact`, `note_unmapped` | 연기 지시가 그 서비스에 딱 맞는 기능이 없어 가까운 것으로 보냈거나 보내지 못함. 듣기 대상은 아님 |
| `no_reading` | 읽는 법이 정해지지 않은 영어·숫자가 남음. 용어집에 추가할 후보 |

표시된 문장을 처리하는 순서:

1. `flagged.txt`의 "들린 말"을 봅니다. 이름이 다르게 적혔을 뿐이면 받아쓰기가 틀린 것일 수 있습니다
   (시험에서 Whisper는 "라이어는"을 "라이언은"으로 적었고 Scribe는 맞게 적었습니다). 용어집의 `aliases`에 넣어 두면 다음부터 감점하지 않습니다.
2. 실제로 잘못 읽었으면 용어집에 `reading`을 넣거나 대본을 풀어 쓴 뒤 `--regen`합니다.
3. 발음은 맞는데 연기가 아쉬우면 `takes/`의 후보를 듣고 `--pick s003=2`로 고릅니다.

`--regen`은 새 후보를 N개 더 만들고 **새 후보끼리만** 다시 고릅니다. 이전 후보는 `takes/`에 남습니다.

## 연기 지시를 서비스별 기능으로 바꾸기

지시문의 낱말(한국어·영어)을 보고 열 가지 유형 중 하나로 분류한 뒤, 서비스가 가진 기능으로 보냅니다.

| 유형 (지시문 예) | MiniMax `emotion` | ElevenLabs 오디오 태그 | Fish 대괄호 지시 |
|---|---|---|---|
| 속삭임 (속삭이듯, whisper) | `fearful` ※ | `[whispers]` | `[whispering]` |
| 긴장 (긴장감 있게, 오싹하게) | `fearful` ※ | `[low, tense voice]` | `[tense, suspenseful]` |
| 놀람·반전 (놀란 듯, 반전) | `surprised` | `[surprised]` | `[surprised]` |
| 궁금증 (궁금한 듯, 질문) | `surprised` ※ | `[curious]` | `[curious]` |
| 신남 (신나게, 하이프, 중계하듯) | `happy` | `[excited]` | `[excited]` |
| 유머 (장난스럽게, 유머) | `happy` | `[mischievously]` | `[amused, playful]` |
| 비꼼 (비꼬듯, 능청스럽게) | `disgusted` ※ | `[sarcastic]` | `[sarcastic]` |
| 슬픔 (슬프게, 애도하듯) | `sad` | `[sad, heavy voice]` | `[sad]` |
| 분노 (화난 듯) | `angry` | `[angry]` | `[angry]` |
| 차분 (담담하게) | `calm` | `[calm]` | `[calm]` |

- ※ 표시는 MiniMax에 맞는 값이 없어 가장 가까운 것으로 보낸 경우이고 `note_inexact`가 붙습니다.
  MiniMax `speech-2.8-hd`에는 속삭임 값이 없고, 한 문장 안에서 감정을 바꿀 수도 없습니다.
- 분류되지 않는 지시는 보내지 않고 `note_unmapped`를 붙입니다. ElevenLabs와 Fish는 영어로 짧게 쓴 지시(`[low, gravelly voice]`)를
  그대로 태그로 보냅니다.
- Fish 모델을 `drama-3`으로 바꾸면 같은 유형을 풀어 쓴 문장형 지시로 보냅니다.
- 어떤 값을 보냈는지는 `manifest.json`의 후보마다 `control`과 `sent_text`에 남습니다.

**지시를 붙이면 목소리가 덜 닮을 수 있습니다.** 비교 시험에서 감정 지시를 넣은 버전은 화자 유사도가 ElevenLabs에서 평균 0.06,
Fish drama-3의 새 문장에서 0.09 낮아졌고, 이 스킬 시험에서도 ElevenLabs에 `[sarcastic]`·`[excited]`를 붙인 문장이 `tts_speaker_low`로 걸렸습니다.
지시는 꼭 필요한 줄에만 쓰고, 걸린 문장은 지시를 빼고 다시 뽑아 비교하세요.

## 발음 사전 (용어집)

`--glossary`로 준 폴더의 모든 `*.json`을 읽습니다. 형식은 glossary 스킬의 용어집(`aieditor.glossary/1`)과 같고,
읽는 법이 필요한 용어에 `reading`만 더하면 됩니다. 예시는 `assets/glossary/_example.json`에 있습니다.

```json
{"schema": "aieditor.glossary/1", "kind": "work", "slug": "liar",
 "terms": [
   {"term": "민준호", "type": "character", "aliases": ["민주노"]},
   {"term": "Netflix", "type": "brand", "reading": "넷플릭스"},
   {"term": "금토", "type": "term", "reading": "금 토"},
   {"term": "라이어", "type": "title", "aliases": ["라이언"], "ja": {"text": "ライアー", "reading": "らいあー"}}
 ]}
```

- `term`: 대본에 적힌 표기. `reading`: 소리 나는 대로 적은 것. `reading`이 있는 용어만 바꿔서 보냅니다.
- `aliases`: 받아쓰기가 자주 잘못 적는 표기. 채점할 때 원래 용어로 되돌려서 억울한 감점을 막습니다.
- `{"Netflix": "넷플릭스"}`처럼 단순한 사전 파일이나 `[{"term": …, "reading": …}]` 목록도 읽습니다.
- 용어집을 적용한 뒤 한국어 숫자와 대문자 약어는 규칙으로 읽습니다.
  `3명`→세명, `25살`→스물다섯살, `100억`→백억, `9시 50분`→아홉시 오십분, `3.5%`→삼점오퍼센트, `10월`→시월, `MBC`→엠비씨.
  규칙이 틀리게 읽는 표현(전화번호, 연도 줄임, "2:1" 등)은 용어집에 통째로 넣으세요. 용어집이 규칙보다 먼저 적용됩니다.
- 영어 낱말은 규칙으로 바꾸지 않습니다. 남은 것은 `--dry-run`의 `no reading yet`과 `no_reading` 표시로 알려 줍니다.

## 기본 서비스

기본값은 **Fish Audio `s2.1-pro`**입니다. 한 사람의 나레이션으로 여러 서비스를 블라인드로 비교했을 때 진짜 녹음과 가장 헷갈린 것이 이 모델이었습니다. 한 사람, 적은 문장으로 본 결과이니 내 목소리로 직접 들어 보고 정하세요.

- 연기 지시(예: 놀란 듯이)는 `drama-3`가 더 잘 따랐습니다. 대신 응답이 느리고 요금이 높습니다. 바꾸려면 `~/.hermes/.env`에 `AIEDITOR_FISH_MODEL=drama-3`을 넣습니다.
- 다른 서비스를 쓰려면 `--provider minimax|elevenlabs` 또는 `NARRATION_PROVIDER`를 바꿉니다. 서비스마다 키와 복제 음성 ID가 따로 필요합니다.
- 기본값을 바꿀 곳은 `scripts/narrate.py`의 `DEFAULT_PROVIDER` 한 줄 또는 `NARRATION_PROVIDER`입니다.
- 아주 빠르게 읽는 구간은 어떤 서비스도 실제 속도를 내지 못했습니다. `--target-rate`를 올려도 느린 후보만 표시될 뿐 빨라지지는 않습니다.

## 일본어

한국어에서 좋았던 서비스가 일본어에서도 좋다는 보장이 없습니다. 직접 들어 보고 고르세요.

- `--lang ja`를 주면 서비스에 일본어로 요청하고, 받아쓰기도 일본어로 합니다.
- 읽는 법은 용어집의 `ja.text`(대본 표기)와 `ja.reading`(가나)을 씁니다. 한자 이름은 여기에 넣으세요.
- 한국어 숫자 규칙은 적용하지 않습니다. 속도 기준도 없으므로 `--target-rate`(초당 가나·한자 글자 수)를 직접 주지 않으면 속도는 채점하지 않습니다.
- 일본어 경로는 스크립트가 끝까지 도는 것만 확인했습니다(2문장). 품질은 직접 들어 확인하세요.

## 한계

- 자동 점수는 "틀리게 읽었는가, 속도가 맞는가, 목소리가 닮았는가"만 봅니다. 연기가 좋은지는 재지 못합니다. 중요한 줄은 사람이 들으세요.
- 문장을 따로 합성하므로 문장 사이의 억양 흐름이 끊길 수 있습니다. 한 호흡으로 읽어야 하는 두 문장은 대본에서 쉼표로 이어 쓰세요.
- 받아쓰기는 이름을 자주 틀립니다. `aliases`를 채우거나 `--asr scribe`를 쓰면 줄어듭니다.
- 후보 수만큼 요금이 듭니다(문자 수 × 후보 수). MiniMax는 같은 글에도 매번 다르게 읽고, ElevenLabs는 후보마다 seed를 바꿔 보냅니다.

## 시험 기록 (2026-11-12)

`assets/sample_script.txt`(5줄, 6문장, 연기 지시 3줄)와 `assets/glossary/`로 아래 순서대로 실행했습니다. 파이썬은 `mlx-whisper`와
`speechbrain`이 이미 깔린 환경을 썼고, 화자 기준은 실제 나레이션 클립 52개가 든 폴더였습니다.

| # | 명령 (공통: `python scripts/narrate.py assets/sample_script.txt --glossary assets/glossary --out …`) | 결과 |
|---|---|---|
| 1 | `--dry-run` | 6문장, 지시 3줄이 `fearful`/`disgusted`/`happy`로 바뀌는 것 확인. API 호출 없음 |
| 2 | 옵션 없음 (기본 MiniMax, 3번씩) | 18개 합성 21초, 전체 75초. 6문장 30.8초 분량, 글자 오류율 0~3.1%, `s006`만 속도(3.44)로 표시 |
| 3 | `--regen s006` | 새 후보 3개(t4~t6)만 합성, t4 선택, 표시 없음 |
| 4 | `--pick s001=2` | `s001`이 사람이 고른 2번으로 바뀌고 다시 이어 붙임 |
| 5 | 2번 명령 다시 실행 | 새 합성 0건, 후보 파일 21개 그대로, 사람이 고른 것 유지 |
| 6 | `--provider elevenlabs --takes 1` | 6문장 완료. 지시를 붙인 3문장 등 4문장이 `tts_speaker_low`로 표시 |
| 7 | `--provider fish --takes 1` | 6문장 완료. `s006`이 `tts_speaker_low`로 표시 |
| 8 | `--provider fish --takes 1 --asr scribe`, 화자 기준 폴더 없이 | Scribe로 채점, 화자 항목 없이 완료, 표시 없음 |
| 9 | 일본어 2문장 `--lang ja --takes 1` | 끝까지 실행됨. 두 문장 모두 표시(품질 평가는 하지 않음) |

2·6·8번 결과의 `narration.wav`에서 큐가 가리키는 자리에 문장 파일이 그대로 들어 있는지(1ms 이내), 단어 시간이 큐 안에 있는지,
출력물과 로그에 음성 ID가 없는지를 스크립트로 확인했습니다. **사람이 귀로 들어 본 것은 아닙니다.**
확인하지 못한 것: 꼭 필요한 패키지 세 개만 깔린 새 환경에서의 실행, 수십 문장 이상 긴 대본, Hermes Agent에서의 실행.
