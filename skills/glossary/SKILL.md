---
name: glossary
description: 작품별·채널별 용어집을 만들고, 자막 큐의 고유명사 오인식을 표준 표기로 자동 교정하는 스킬. 작품 제목으로 등장인물·배우·감독·지명·작중 용어의 표준 표기와 알려진 오표기, 일본 개봉명·읽는 법(선택)을 glossary/<작품>.json에 모으고, 음성 인식기 키텀 목록을 내보내고, cues.json을 보수적으로 고치며(원문은 _was, 표시는 glossary_fix, 시간은 그대로), 검수 패널의 edits.jsonl에서 반복된 사람 수정을 읽어 새 항목을 제안한다. 용어집, 고유명사 교정, 인명 표기 통일, key terms, glossary 요청이나 다른 스킬(자막·쇼츠·나레이션)이 표기 기준을 필요로 할 때 사용.
---

# glossary

용어집 하나를 세 곳에서 쓴다: 음성 인식기의 키텀, 판정 에이전트의 표기 기준, 판정 뒤 자동 교정.
표준 라이브러리만 쓰는 파일 하나(`scripts/glossary.py`)라서 다른 스킬이 명령으로 부르거나 `import glossary`로 가져다 쓴다. `subtitle`에는 같은 파일이 들어 있다.

검색은 이 스킬을 실행하는 에이전트(호스트 에이전트)가 한다. 스크립트는 인터넷에 나가지 않고, 에이전트가 모은 용어를 입력으로 받는다.

## 파일 두 종류

- `glossary/<작품-슬러그>.json`: 작품 용어집. 제목, 등장인물, 배우, 감독, 지명·기관, 작중 용어(기술·조직·아이템).
- `glossary/_channel.json`: 채널 용어집. 해설자가 자주 쓰는 말의 표기와 자막 표기 관례(숫자, 영어, 문장부호, 줄 길이).

```json
{
  "schema": "aieditor.glossary/1", "kind": "work", "slug": "liar",
  "title": {"ko": "라이어", "ja": null, "ja_reading": null},
  "terms": [
    {"term": "민준호", "type": "character", "short": ["준호"], "aliases": ["민준오"],
     "fuzzy": true, "ja": {"text": null, "reading": null},
     "sources": [{"kind": "web", "ref": "https://…"}], "note": "심장외과 전문의 (유연석)"}
  ],
  "stoplist": [], "suggested": []
}
```

- `term` 표준 표기. `short` 허용되는 줄임(이름만). `aliases` 알려진 오표기 → 항상 `term`으로 고친다.
- `fuzzy`: 근사 오인식 교정 허용 여부. 3음절 이상이면 기본 켜짐, 2음절 이름은 꺼짐(일반 단어와 겹친다: 지선/시선).
- `sources`: 용어의 출처. `kind`는 `title`, `description`, `script`, `web`, `review_edits`, `ground_truth_subtitles`, 확인 못 한 것은 `host_knowledge_unverified`.
- `ja`: 일본어 표기와 읽는 법(선택). 일본어 나레이션·자막을 만들 때 쓴다.
- `suggested`: 자동으로 넣지 않은 후보(설명란 해시태그, 대본에서 반복되는 이름 꼴 단어). 에이전트나 사람이 확인하고 `terms`로 옮긴다.

## 명령

스킬 폴더에서 실행한다. 설치할 패키지는 없다(Python 3.10 이상).

### 1. 작품 용어집 만들기

호스트 에이전트가 할 일: 영상 제목·설명, 대본, 공개 웹 페이지(방송사 인물 소개, 영화 DB, 위키)를 찾아 아래 형태의 JSON으로 모은다. 페이지에 실제로 적힌 것만 넣고 출처 주소를 남긴다. 확인하지 못한 이름은 `"fuzzy": false`와 `host_knowledge_unverified`로 표시한다.

```json
[{"term": "민준호", "type": "character", "short": ["준호"], "note": "심장외과 전문의 (유연석)",
  "source": {"kind": "web", "ref": "https://…"}},
 {"term": "無頼漢 渇いた罪", "type": "title", "ja": {"text": "無頼漢 渇いた罪", "reading": "ぶらいかん かわいたつみ"},
  "source": {"kind": "web", "ref": "https://…"}}]
```

```bash
python scripts/glossary.py build --title "라이어" --slug liar \
  --terms-json collected.json [--description 설명란.txt] [--script 대본.txt] \
  [--title-ja "…" --title-ja-reading "…"] --out-dir glossary
```

같은 파일에 다시 실행하면 기존 항목에 합친다. `--script`는 이름처럼 보이는 반복 단어를 `suggested`에만 넣는다.

### 2. 채널 용어집 만들기

```bash
python scripts/glossary.py channel --from-gt <자막 JSON …> --out glossary/_channel.json
```

입력은 `{"lines": [{"text", "speaker"}]}` 형태의 확정 자막(확정 자막 JSON, 또는 최종 SRT를 같은 형태로 바꾼 것). 두 편 이상에서 반복된 나레이션 접속어와, 관찰된 표기 관례(`conventions`)를 기록한다.

### 3. 인식기 키텀 내보내기

```bash
python scripts/glossary.py keyterms --glossary glossary/liar.json [--channel glossary/_channel.json] -o keyterms.txt
```

표준 표기와 줄임만 나간다. 오표기(`aliases`)는 절대 보내지 않는다. 최대 1,000개(Scribe v3 한도).

### 4. 큐 자동 교정

```bash
python scripts/glossary.py fix X.cues.json --glossary glossary/liar.json [--channel glossary/_channel.json] \
  [-o X.fixed.cues.json] [--report fixes.tsv] [--dry-run] [--no-fuzzy]
```

고치는 조건은 일부러 좁다.

| 단계 | 조건 |
|---|---|
| 1. 등록된 오표기 | `aliases`와 어절(조사 제외) 또는 구 전체가 정확히 일치 |
| 2. 근사 오인식 | `fuzzy: true`인 3음절 이상 용어, 음절 수 동일, 자모 편집 거리 1.0 이하(5음절부터 2.0), 발음이 가까운 자모(ㄴ/ㅇ 받침, ㅐ/ㅔ, 평음/격음 등)는 0.5로 계산 |
| 절대 안 고침 | 금지어(내장 목록 + `stoplist`), 이미 용어집에 있는 표기, 어절 일부만 겹치는 경우 |

- 조사는 바뀐 받침에 맞춘다(`박준기를` → `박준길을`).
- 큐의 `text`와 `words[].w`만 바뀐다. `start`, `end`, `words[].s/e`는 건드리지 않는다.
- 고친 큐에는 `_was`(원문), `flags`에 `glossary_fix`, `glossary_fixes`(치환 내역)가 남는다.
- 실행할 때마다 무엇을 바꿨는지 전부 출력한다. `--dry-run`은 출력만 한다.

### 5. 사람 수정에서 배우기

```bash
python scripts/glossary.py learn edits.jsonl --glossary glossary/liar.json [--min-count 2] [--apply]
```

프리미어 검수 패널이 쓰는 `edits.jsonl`(한 줄에 `{id, before, after, time, source, cue_start, cue_end, file}`)을 읽어 어절 단위 치환을 센다.

- 고친 결과가 이미 용어집에 있는 용어면 → 그 용어의 `aliases`에 추가 제안
- 같은 고침이 `--min-count`번 이상이면 → 새 용어 + 오표기 제안
- 말을 바꾼 수정(근사 오인식이 아닌 것)이나 한 번뿐인 수정은 무시
- `--apply`가 없으면 제안만 출력하고 파일은 그대로 둔다

`--min-count 1`은 권하지 않는다. 시험에서 일반 어미 수정(`거지`→`거죠`)까지 용어로 올라와 잘못된 치환이 생겼다.

### 그 밖에

```bash
python scripts/glossary.py show --glossary glossary/liar.json
python -m unittest discover -s tests        # 10개 단위 테스트
```

## 다른 스킬에서 쓰기

```python
import sys; sys.path.insert(0, "<…>/glossary/scripts")
import glossary as G
g = G.load("glossary/liar.json")
terms = G.keyterms(g)                 # 인식기용
view = G.judge_view(g)                # 판정자용: term / short / not
report = G.fix_cues(cues, g)          # 큐 목록을 제자리에서 교정, 치환 내역 반환
```

## 시험에서 확인된 것 (2026-11-12, 영화 리뷰 영상 3편)

- 공개 웹에서 확인되는 이름은 주연 몇 명뿐이었다. 조연·작중 용어는 대본에서 가져와야 한다.
- 키텀만으로는 고유명사 오류가 줄지 않았다(Scribe v3 단독 14/94 → 14/94).
- 자동 교정만 적용하면 14/94 → 13/94, 치환 2건 중 틀린 것 0건. 판정을 거친 큐에서는 치환 0건(판정자가 용어집을 보고 이미 고침, 4/94).
- 남은 오류 4건은 모두 용어집에 없던 이름이다. 용어집이 얇으면 이 스킬의 효과도 얇다.
- 학습 명령은 단위 테스트로만 확인했다. 9분 구간에서는 같은 수정이 두 번 나온 경우가 없어 제안이 0건이었다. 실제 `edits.jsonl`이 여러 편 쌓여야 평가할 수 있다.
