"""Run: python -m unittest discover -s tests   (from the skill folder; standard library only)"""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import glossary as G


def sample():
    g = G.empty("work", "liar", "라이어")
    G.add_term(g, "민준호", "character", short=["준호"], source={"kind": "web", "ref": "x"})
    G.add_term(g, "강지선", "character", short=["지선"], source={"kind": "web", "ref": "x"})
    G.add_term(g, "박중현", "character", aliases=["박준현"], short=["중현"], source={"kind": "review_edits", "ref": "x"})
    G.add_term(g, "카스텔로 디 몬산토", "item", aliases=["카스텔로 디몬 산토"], source={"kind": "script", "ref": "x"})
    return g


class FixTests(unittest.TestCase):
    def setUp(self):
        self.fx = G.Fixer(sample())

    def test_near_miss_is_fixed_and_particle_kept(self):
        self.assertEqual(self.fx.fix_text("문준호한테는 알리지 말아 주세요")[0], "민준호한테는 알리지 말아 주세요")
        self.assertEqual(self.fx.fix_text("빈준호 씨.")[0], "민준호 씨.")

    def test_particle_agrees_with_new_final_sound(self):
        g = sample(); G.add_term(g, "박준길", "character")
        self.assertEqual(G.Fixer(g).fix_text("박준기를 잡기 위한")[0], "박준길을 잡기 위한")

    def test_common_words_and_two_syllable_names_are_left_alone(self):
        for t in ("차갑디 차가운 시선을", "타인의 시선을 견디고 있던 준호는", "지성을 겸비한", "민중 자기가"):
            self.assertEqual(self.fx.fix_text(t), (t, []))

    def test_far_misses_are_left_alone(self):
        for t in ("강준호 선생님", "한지석 선생님 어떻게 된 거예요?"):
            self.assertEqual(self.fx.fix_text(t)[1], [])

    def test_alias_and_phrase_alias(self):
        self.assertEqual(self.fx.fix_text("박준현 선생님")[0], "박중현 선생님")
        new, fixes = self.fx.fix_text("이건 카스텔로 디몬 산토입니다")
        self.assertEqual(new, "이건 카스텔로 디 몬산토입니다"); self.assertEqual(fixes[0]["rule"], "alias_phrase")

    def test_cue_keeps_timing_and_records_original(self):
        cue = {"id": "c1", "start": 1.0, "end": 2.0, "text": "문준호가 나한테", "flags": [],
               "words": [{"w": "문준호가", "s": 1.0, "e": 1.5}, {"w": "나한테", "s": 1.5, "e": 2.0}]}
        report = G.fix_cues([cue], sample())
        self.assertEqual(cue["text"], "민준호가 나한테"); self.assertEqual(cue["_was"], "문준호가 나한테")
        self.assertIn("glossary_fix", cue["flags"])
        self.assertEqual([(w["s"], w["e"]) for w in cue["words"]], [(1.0, 1.5), (1.5, 2.0)])
        self.assertEqual(cue["words"][0]["w"], "민준호가"); self.assertEqual((cue["start"], cue["end"]), (1.0, 2.0))
        self.assertEqual(len(report), 1)

    def test_no_fuzzy_mode_only_uses_aliases(self):
        fx = G.Fixer(sample(), fuzzy=False)
        self.assertEqual(fx.fix_text("문준호가")[1], [])
        self.assertEqual(fx.fix_text("박준현이")[0], "박중현이")


class LearnTests(unittest.TestCase):
    def test_repeated_fix_becomes_alias_only_with_apply(self):
        g = sample()
        edits = [{"id": "c1", "before": "하선호 선생님이", "after": "하선우 선생님이"},
                 {"id": "c9", "before": "하선호 작가님은", "after": "하선우 작가님은"},
                 {"id": "c5", "before": "강지성 씨는", "after": "강지선 씨는"},
                 {"id": "c7", "before": "그럼 어떡해", "after": "그럼 어떻게 해"}]
        props = G.propose(edits, g, 2)
        ok = {(p["action"], p["alias"], p["term"]) for p in props if p["ok"]}
        self.assertIn(("add_term", "하선호", "하선우"), ok)
        self.assertIn(("add_alias", "강지성", "강지선"), ok)
        self.assertFalse(any(p["ok"] and "어떡해" in p["alias"] for p in props))
        with tempfile.TemporaryDirectory() as tmp:
            gp = Path(tmp) / "liar.json"; G.save(g, gp)
            ep = Path(tmp) / "edits.jsonl"; ep.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in edits))
            G.main(["learn", str(ep), "--glossary", str(gp)])
            self.assertEqual(json.loads(gp.read_text())["terms"], G.load(gp)["terms"])
            self.assertFalse(any(t["term"] == "하선우" for t in G.load(gp)["terms"]))
            G.main(["learn", str(ep), "--glossary", str(gp), "--apply"])
            self.assertTrue(any(t["term"] == "하선우" and "하선호" in t["aliases"] for t in G.load(gp)["terms"]))


class MiscTests(unittest.TestCase):
    def test_jamo_distance(self):
        self.assertEqual(G.jamo_distance("준현", "중현"), 0.5)
        self.assertEqual(G.jamo_distance("시선", "지선"), 1.0)

    def test_keyterms_never_contain_aliases(self):
        kt = G.keyterms(sample())
        self.assertIn("민준호", kt); self.assertIn("준호", kt); self.assertNotIn("박준현", kt)


if __name__ == "__main__":
    unittest.main()
