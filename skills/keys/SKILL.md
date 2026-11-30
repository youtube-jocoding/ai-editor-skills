---
name: keys
description: 서비스 API 키와 복제 음성 ID를 이 맥에 넣거나 바꿀 때 쓴다. "키 입력창 띄워 줘", "Fish Audio 키 넣을게", "OpenRouter 키 바꿀래", "Sume 키 등록", "음성 ID 바꿔 줘", "지금 어떤 키가 들어 있어?" 같은 요청. 키 값은 대화로 받지 않고 맥 화면의 입력창으로만 받는다.
---

# 키 입력 (keys)

서비스 키와 복제 음성 ID를 `~/.hermes/.env`에 넣는다. **값은 대화(Slack, 터미널 출력)에 절대 나오면 안 된다.**

## 규칙

- 키 값을 대화로 보내 달라고 하지 않는다. 누가 대화에 키를 붙여 넣었으면 그 값을 쓰지 말고, 그 키는 노출됐으니 서비스에서 지우고 새로 발급하라고 알린 뒤 입력창을 띄운다.
- 키 파일을 `cat`, `grep` 등으로 읽어 값을 출력하지 않는다. 상태는 아래 `show`로만 본다.
- 입력창은 이 맥의 화면에 뜬다. 띄우기 전에 "맥 화면에 입력창이 뜹니다. 5분 안에 붙여 넣고 저장을 누르세요"라고 먼저 알린다.

## 실행

스크립트는 이 스킬 폴더의 `scripts/keys.py`이고 표준 라이브러리만 쓴다. 입력창은 최대 5분 기다리므로 **백그라운드 실행**으로 돌리고 끝나면 결과를 알린다.

```bash
# 지금 들어 있는 것 보기 (이름과 도구별 상태만. 값은 안 나온다)
/usr/bin/python3 scripts/keys.py ~/.hermes/.env show

# 입력창 띄우기 (이름을 하나 이상. 여러 개면 차례로 뜬다)
/usr/bin/python3 scripts/keys.py ~/.hermes/.env dialog FISH_AUDIO_API_KEY
/usr/bin/python3 scripts/keys.py ~/.hermes/.env dialog FISH_AUDIO_API_KEY FISH_VOICE_ID NARRATION_PROVIDER
```

Windows에서는 파이썬과 키 파일의 자리가 다르다. `python scripts\keys.py "$env:LOCALAPPDATA\hermes\.env" dialog 이름`처럼 실행하고, 창은 파이썬에 들어 있는 tkinter로 뜬다(Windows에서는 조코딩 측이 확인하지 않았다).

스크립트는 넣기 전에 그 서비스에 요금이 들지 않는 조회를 해서 맞는 값인지 확인한다. 틀리면 저장하지 않고 창을 다시 띄운다(세 번까지). 출력의 "넣었습니다 / 넣지 않았습니다"를 그대로 전한다.

## 이름

| 사람이 하는 말 | 이름 | 쓰는 곳 |
|---|---|---|
| Fish Audio 키 | `FISH_AUDIO_API_KEY` | 나레이션(Fish) |
| Fish 음성 ID | `FISH_VOICE_ID` | 나레이션(Fish). 음성 페이지 주소 끝의 32자 |
| 나레이션 기본 서비스 | `NARRATION_PROVIDER` | `fish`, `minimax`, `elevenlabs` 중 하나를 입력 |
| OpenRouter 키 | `OPENROUTER_API_KEY` | 자막의 두 번째 받아쓰기(MAI-Transcribe-2) |
| ElevenLabs 키 | `ELEVENLABS_API_KEY` | 자막·쇼츠의 받아쓰기(Scribe v3) |
| Sume 키 | `SUME_API_KEY` | 웹툰 컷 영상(Seedance) |
| Gemini 키 | `GEMINI_API_KEY` | 쇼츠 강조 자막의 예비(없어도 됨) |
| MiniMax 키, MiniMax 음성 ID | `MINIMAX_API_KEY`, `MINIMAX_VOICE_ID` | 나레이션(MiniMax) |
| ElevenLabs 음성 ID | `ELEVENLABS_VOICE_ID` | 나레이션(ElevenLabs) |

Fish Audio를 처음 넣을 때는 키, 음성 ID, 기본 서비스(`fish`) 세 개를 한 번에 띄운다.

## 끝난 뒤

- 스킬은 실행할 때마다 키 파일을 다시 읽으므로 에이전트를 다시 띄울 필요가 없다.
- `show`를 한 번 더 실행해 도구별 상태(자막, 쇼츠, 나레이션, 웹툰)를 알린다.
