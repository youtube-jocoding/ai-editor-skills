"""Print judge_input.json compactly (one cue per line) for reading by the judging agent.

  python scripts/show_judge.py <dir> [--from 1] [--to 120]
"""
import argparse, json
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("dir", type=Path)
ap.add_argument("--from", dest="a", type=int, default=1)
ap.add_argument("--to", dest="b", type=int, default=10**9)
a = ap.parse_args()
j = json.loads((a.dir / "judge_input.json").read_text())
short = {"scribe": "S", "mai": "M", "whisper": "W", "qwen": "Q", "script": "SCRIPT"}
for i, c in enumerate(j["cues"], 1):
    if i < a.a or i > a.b:
        continue
    head = f"{c['id']} {c.get('spk', '-')}"
    if c.get("hint"):
        head += " [" + ",".join(c["hint"]) + "]"
    if "all" in c:
        print(f"{head} = {c['all']}")
    else:
        # group identical candidates
        groups = {}
        for k, v in c["cand"].items():
            groups.setdefault(v, []).append(short.get(k, k))
        print(head + " | " + " | ".join(f"{''.join(ks)}: {v}" for v, ks in groups.items()))
