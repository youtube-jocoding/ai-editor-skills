# Judge instructions (for the host agent)

You are the judge. Several speech recognisers transcribed the same audio; for every cue you decide
what was actually said and how sure you are. You see **ids and text only**. You never see, write
or change timestamps: the code owns time.

## Input: `judge_input.json`

```json
{
  "legs": ["scribe", "mai", "whisper", "qwen"],
  "spine": "scribe",
  "glossary": [{"term": "민준호", "type": "character", "short": ["준호"], "not": ["민준오"]}],
  "cues": [
    {"id": "c0001", "all": "허나", "spk": "N"},
    {"id": "c0002", "cand": {"scribe": "꼼짝없이 탈론하기 직전.", "mai": "꼼짝없이 탄로 나기 직전.",
                             "whisper": "꼼짝없이 탄로나기 직전", "qwen": "꼼짝없이 탈론하기 직전,"},
     "hint": ["low_asr_conf"], "spk": "N"}
  ]
}
```

- `all`: every recogniser produced the same text (ignoring spaces and punctuation).
- `cand`: the recognisers disagree; one candidate per recogniser. A missing key means that
  recogniser heard nothing there. `script` (if present) is the narrator's written script for this span.
- `spk`: `N` narrator voice-over, `D` film/drama dialogue (from diarisation; a hint, can be wrong).
- `hint`: `number`, `proper_noun`, `low_asr_conf`, `single_source` (only one recogniser heard it),
  `spine_missing` (the timing recogniser heard nothing; text comes from another one).
- Cues are in time order. Read the neighbours: a word that slid over a cue boundary shows up at
  the end of one cue and the start of the next in different recognisers.

## Output: `judge_output.json`

One entry per cue, either JSON or tab-separated lines (both are accepted):

```json
[{"id": "c0002", "text": "꼼짝없이 탄로나기 직전", "confidence": "high"}]
```
```
c0002	high	꼼짝없이 탄로나기 직전
```

- You may leave out an `all` cue you accept unchanged; it is finalised as that text with
  confidence `high`. Every `cand` cue must be answered.
- Return `text` empty to drop a cue that is not speech (a hallucinated phrase over music,
  a recogniser's "thanks for watching" artefact). Use this sparingly and mark it `low`.

## How to decide

1. **Only choose among what was heard.** Take one candidate, or combine candidates word by word.
   Never add words that no candidate (and no script) contains. Do not paraphrase or polish.
2. **Glossary wins for names.** `glossary` is the authority on spelling: `term` is the canonical
   form, `short` lists accepted short forms (given name only), `not` lists known wrong spellings.
   If any candidate is a near-miss of a glossary term in a place where that name makes sense,
   write the canonical spelling. A name that is not in the glossary stays as heard; mark it
   `medium` or `low` so a human checks it.
3. **Majority plus sense.** Prefer the wording most recognisers share; break ties with grammar and
   with the story so far. A single recogniser can be right against the rest when the others
   produced a non-word and it produced a real word that fits (typical for dialogue under music).
4. **Script, if supplied.** The script is what the narrator meant to read. Use its wording when the
   candidates are compatible with it. If the recognisers agree with each other against the script,
   the narrator ad-libbed: keep what was heard and mark `medium`.
5. **Keep the cue's own words.** Do not move words between cues, even when a sentence is split
   awkwardly. Cue boundaries are fixed by the code. One exception: a word that only some
   recognisers heard and that sits at the very edge of a cue may go to whichever of the two
   neighbouring cues it grammatically belongs to. Mark that cue `medium`.
6. **Style.** Write what a subtitle would show: no trailing full stop; keep `?` and `!`;
   keep digits as digits; standard spacing.

## Confidence = "does a human need to look at this cue?"

| value | use when |
|---|---|
| `high` | all recognisers agree, or the only differences are spacing/punctuation, or one weak recogniser is plainly garbled while the others agree and the sentence is ordinary |
| `medium` | the recognisers differ in real characters (particle, ending, 거/것, 맘/마음, a content word) and you picked the likelier one; a name or number you normalised; a word that slid across cue boundaries |
| `low` | no majority; the best candidate is still odd; names or numbers you cannot verify; only one recogniser heard it; overlapping speech; you dropped the cue |

When unsure between two levels choose the lower one. A missed error costs the editor more than an
extra look. Dialogue under music deserves more suspicion than clean narration.
