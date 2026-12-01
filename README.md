# AI 직원 스킬 묶음

조코딩 맥북가이버 2화(지무비 편)에서 AI 직원에게 넣은 스킬을 누구나 쓸 수 있게 정리한 묶음입니다. [Hermes Agent](https://hermes-agent.nousresearch.com)에 넣고 Slack에서 한 줄로 시킵니다.

지금 들어 있는 것은 영상 편집팀의 일(자막, 쇼츠, 내레이션, 컷 영상)입니다. AI 직원에게 맡길 수 있는 일은 편집만이 아닙니다. 스킬은 일하는 법을 적은 폴더(`SKILL.md` 한 장과 실행 프로그램)라서, 다른 일도 같은 모양으로 만들어 옆에 넣으면 됩니다. 내 일을 스킬로 만드는 방법은 아래 안내의 '내 일에 응용하기'에 있습니다.

처음부터 따라 하는 안내(설치, Slack 연결, 붙여 넣을 프롬프트)는 https://jocoding.net/macbookguyver/gmovie/ 에 있습니다.

영상에서 쓴 스킬과 구조는 같지만, 채널 전용 자료(쇼츠 예시, 강조 자막 모델, 작품 용어집, 색 보정 값)는 뺐습니다. 처음에는 기본값으로 돌고, 쓰면서 내 채널에 맞게 채웁니다.

## 들어 있는 스킬

| 스킬 | 하는 일 | 필요한 키 |
| --- | --- | --- |
| [`subtitle`](skills/subtitle) | 영상 자막 초벌. 받아쓰기 모델 두 개(Scribe v3, MAI-Transcribe-2)의 결과를 맞춰 보고, 갈린 곳만 에이전트가 판정합니다. 틀렸을 만한 자막부터 보여 주는 검수 화면과 SRT가 나옵니다 | `ELEVENLABS_API_KEY`, `OPENROUTER_API_KEY` |
| [`shorts`](skills/shorts) | 롱폼의 한 구간을 세로 쇼츠 초안으로. 장면마다 사람 쪽으로 구도를 잡고, 자막을 짧게 다시 나눕니다. 미리보기 mp4, 프리미어용 XML, SRT가 나옵니다 | `ELEVENLABS_API_KEY` |
| [`narration`](skills/narration) | 대본을 복제한 목소리로 읽습니다. 문장마다 후보를 여러 개 만들고 받아쓰기로 대조해 틀리게 읽은 것을 걸러 냅니다 | `FISH_AUDIO_API_KEY`, `FISH_VOICE_ID`, `ELEVENLABS_API_KEY`(대조용) |
| [`cutvideo`](skills/cutvideo) | 컷 이미지 한 장을 5~8초 영상으로. GPU가 없으면 Seedance 2.5(Sume, 유료)로 만들고, 값을 먼저 알립니다 | `SUME_API_KEY` |
| [`glossary`](skills/glossary) | 작품별 용어집(등장인물, 배우, 고유명사)을 만들고 고칩니다. `subtitle`이 함께 씁니다 | 없음 |
| [`keys`](skills/keys) | 서비스 키를 대화에 적지 않고 컴퓨터 화면의 입력창으로 받아 저장합니다 | 없음 |

## 준비물

- macOS (Apple 실리콘에서 확인했습니다). Windows는 아래 'Windows' 항목을 봅니다
- Hermes Agent와 Slack 연결. 방법은 따라하기 안내에 있습니다
- ffmpeg: `brew install ffmpeg`

## 설치

터미널에서 이 폴더로 들어가 실행합니다.

```bash
bash install.sh
```

기본 설치 위치는 `~/ai-employee`입니다. 스킬을 `~/ai-employee/skills`에 복사하고, 스킬별 실행 환경을 만들고, Hermes가 그 폴더의 스킬을 읽게 등록합니다. 이미 등록된 다른 스킬 폴더는 그대로 둡니다. 끝나면 에이전트를 다시 띄웁니다.

```bash
hermes gateway restart
```

Claude에게 맡기려면 Claude 데스크톱 앱의 Code 탭에서 이 폴더를 열고 이렇게 시킵니다.

```
이 폴더의 README.md 를 읽고 install.sh 로 스킬을 설치해 줘. 끝나면 Hermes 가 스킬 여섯 개를 알아보는지 확인하고, 내가 넣어야 할 키를 알려 줘. 키는 대화에 적게 하지 말고 keys 스킬의 입력창으로 받아 줘.
```

스킬을 골라서 설치하려면 이름을 적습니다. 스킬마다 폴더가 따로라서 하나만 가져가도 됩니다.

```bash
ONLY="subtitle glossary keys" bash install.sh
```

### Windows

`install.sh`는 macOS용입니다. Windows에서는 Claude 데스크톱 앱의 Code 탭에서 이 폴더를 열고 아래처럼 시킵니다.

```
이 폴더의 README.md 와 install.sh 를 읽고, 같은 일을 Windows 에 맞게 해 줘.
1. skills 폴더의 스킬을 내 작업 폴더(문서\ai-employee)의 skills 로 복사
2. subtitle, shorts, narration 폴더마다 파이썬 3.12 실행 환경(.venv)을 만들고 install.sh 에 적힌 requirements 파일을 설치
3. ffmpeg 가 없으면 winget 으로 설치할지 나에게 묻기
4. 각 SKILL.md 에서 .venv/bin/python 은 .venv\Scripts\python.exe 로, ~/.hermes/.env 는 %LOCALAPPDATA%\hermes\.env 로 고치기
5. Hermes 설정의 skills.external_dirs 에 그 skills 폴더를 더하기(이미 있는 값은 그대로 두기)
6. shorts 는 얼굴 검출 모델(YuNet) 파일이 필요해. skills\shorts\scripts\detect.py 에 적힌 주소에서 받아도 되는지 나에게 묻고 받아 줘
안 되는 부분은 건너뛰고, 무엇을 건너뛰었는지 알려 줘.
```

Windows에서 달라지는 점입니다.

- `shorts`는 얼굴만 찾아 구도를 잡습니다. macOS에서는 Apple Vision으로 얼굴, 사람, 화면 글자를 함께 봅니다.
- `keys`의 입력창은 파이썬에 들어 있는 tkinter 창으로 뜹니다.
- 쇼츠 자막의 기본 글꼴은 맑은 고딕(굵게)입니다.
- Windows에서는 조코딩 측이 이 묶음을 돌려 보지 않았습니다. 막히면 그 화면을 Claude에게 보여 주고 고치게 합니다.

## 키 넣기

키는 대화창에 붙여 넣지 않습니다. Slack에서 에이전트에게 입력창을 띄우게 하고, 에이전트가 돌고 있는 컴퓨터의 화면에 뜬 창에 넣습니다.

```
@Hermes ElevenLabs 키랑 OpenRouter 키 입력창 띄워 줘
```

| 이름 | 받는 곳 |
| --- | --- |
| `ELEVENLABS_API_KEY` | elevenlabs.io > 프로필 > API Keys |
| `OPENROUTER_API_KEY` | openrouter.ai/keys (Credits에서 충전) |
| `FISH_AUDIO_API_KEY` | fish.audio/app/api-keys (API Billing에서 충전) |
| `FISH_VOICE_ID` | fish.audio에서 만든 내 음성 페이지 주소 끝의 32자 |
| `SUME_API_KEY` | sume.com > Dashboard > API keys |

키는 Hermes의 키 파일(`~/.hermes/.env`, Windows는 `%LOCALAPPDATA%\hermes\.env`)에만 저장됩니다. 서비스마다 키에 지출 한도를 걸어 두는 것을 권합니다.

## Slack에서 쓰기

```
@Hermes (영상 경로) 이 영상 자막 만들어 줘. 작품은 (작품 제목)이야. 끝나면 검수 화면 주소도 알려 줘.
@Hermes (작품 제목) 20:36-21:36 쇼츠로 만들어 줘. 제목은 '(쇼츠 제목)' 영상은 (롱폼 경로)
@Hermes 아래 대본을 나레이션으로 만들어 줘.
(대본)
@Hermes 이 컷을 영상으로 만들어 줘. (컷 이미지를 같은 메시지에 올립니다)
```

결과가 마음에 들지 않으면 그 스레드에서 말로 고칩니다. "이번 결과만 고치지 말고, 다음부터도 그렇게 하도록 shorts 스킬의 설명서를 고쳐 줘"라고 하면 스킬 자체가 바뀝니다.

## 내 채널에 맞추기

- **쇼츠 모양**: `skills/shorts/style.json`에 글꼴, 색, 크기, 배치가 있습니다. 내 글꼴 파일을 글꼴 목록의 맨 앞에 적습니다.
- **쇼츠 예시**: `skills/shorts/data/`의 두 파일은 비어 있습니다. 내 채널의 쇼츠를 넣으면 후보 고르기와 강조 자막이 그 예시를 따라갑니다. 넣는 꼴은 각 파일의 `_comment`에 있습니다.
- **용어집**: 작품 제목을 주고 자막을 시키면 `skills/subtitle/glossary/`에 작품별 파일이 생깁니다. "○○를 용어집에 등록해 줘"로 쌓습니다.
- **발음**: "'Seedance'는 '시댄스'로 읽어. 발음 사전에 등록해 줘"라고 하면 `skills/narration/glossary/readings.json`에 쌓입니다.
- **목소리 모델**: 연기 지시가 중요하면 `~/.hermes/.env`에 `AIEDITOR_FISH_MODEL=drama-3`을 넣습니다. 값이 더 비쌉니다.

## 확인한 것과 확인하지 못한 것 (2026-11-30)

확인한 것은 이 묶음을 빈 폴더에 설치해 돌려 본 결과입니다.

- 설치 스크립트가 끝까지 돌고 실행 환경 세 개가 만들어집니다.
- 자막: 1분 구간을 Scribe v3와 MAI-Transcribe-2로 실제로 받아써 자막 42개와 SRT가 나왔습니다. 용어집과 검수 화면의 단위 시험 22개가 통과했습니다.
- 쇼츠: 30초 구간으로 세로 미리보기, 프리미어용 XML, SRT가 26초 만에 나왔습니다.
- 나레이션: 호출 없이 미리 보는 모드에서 숫자 읽기와 연기 지시 변환이 됩니다.
- 컷 영상: Sume 키 확인과 Seedance 2.5 견적이 나옵니다.

확인하지 못한 것입니다.

- 나레이션의 실제 합성과 컷 영상의 실제 생성은 이 묶음의 형태로는 돌려 보지 않았습니다(정리하기 전의 스킬로는 촬영 때 돌았습니다).
- Slack에서 에이전트가 이 묶음의 스킬로 일하는 것, 다른 맥에서의 설치는 확인하지 않았습니다.
- 내 GPU의 MiniMax H3로 만드는 길은 들어 있지만 이 묶음의 형태로는 확인하지 않았습니다.
- Windows에서는 설치부터 실행까지 확인하지 않았습니다. 쇼츠의 얼굴 검출 대체 경로(YuNet)는 돌려 보지 않았고, 키 입력창의 대체 창(tkinter)은 macOS에서 그 창만 따로 띄워 값이 들어오는지 확인했습니다.

## 지킬 것

- 받아쓰기, 목소리, 영상 생성은 쓴 만큼 요금이 나갑니다. 영상 생성은 에이전트가 값을 먼저 알립니다.
- 목소리는 본인이거나 본인이 동의한 것만 복제합니다. Fish Audio의 "음성 출시"를 누르면 다른 사람이 그 목소리를 쓸 수 있게 되니 누르지 않습니다.
- 쓸 권리가 있는 영상과 그림으로만 만듭니다.
- 키와 토큰을 대화창, 메신저, 화면 녹화에 남기지 않습니다.
