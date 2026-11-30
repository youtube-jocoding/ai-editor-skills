"""scripts/review.py 점검. 표준 라이브러리만 쓴다.

    python3 -m unittest discover -s tests -v        (스킬 폴더에서)

- 저장 형식(SRT, edits.jsonl, corrected.cues.json)과 의심 자막 세기
- 프리미어 패널의 core.js와 같은 결과가 나오는지 (node와 premiere-panel이 있을 때만)
- 서버: Range, 저장 왕복, 다시 띄웠을 때 이어받기, 경로 탈출 거부
"""
import http.client
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL / "scripts"))
import review  # noqa: E402

PROJECT = SKILL.parent.parent
CORE_JS = PROJECT / "premiere-panel" / "src" / "core.js"
PANEL_FIXTURE = PROJECT / "premiere-panel" / "fixtures" / "sample.cues.json"
REAL_CUES = PROJECT / "bench" / "results" / "1G3xkubH57A.cues.json"

WHEN = datetime(2026, 11, 12, 1, 2, 3, 456000, tzinfo=timezone.utc)


def sample_doc():
    """finalize.py가 만드는 것과 같은 꼴의 작은 파일."""
    return {
        "meta": {"source": "x.mp4", "policy": "balanced", "offset": 60.0},
        "cues": [
            {"id": "c0001", "start": 60.36, "end": 61.42, "speaker": "narration", "text": "깊은 미궁 속으로",
             "confidence": "high", "flags": [], "script_ref": None,
             "candidates": {"scribe": "깊은 미궁 속으로.", "mai": "깊은 미궁 속으로"},
             "words": [{"w": "깊은", "s": 60.36, "e": 60.64}]},
            {"id": "c0002", "start": 61.52, "end": 63.92, "speaker": "dialogue", "text": "어디서부터인지 모르겠어요",
             "confidence": "high", "flags": ["asr_disagree"],
             "candidates": {"scribe": "어디서부터인지 모르겠어요.", "qwen": "어디서 부터인지 모르겠어요."}},
            {"id": "c0003", "start": 64.04, "end": 64.9, "speaker": "narration", "text": "빠져들게 됩니다",
             "confidence": "medium", "flags": ["asr_disagree"],
             "candidates": {"scribe": "빠져들게 됩니다.", "mai": "빠져들게 됩니다. 즉,", "whisper": "빠져들게 됩니다.",
                            "qwen": "빠져들게 됩니다. 이제"}},
            {"id": "c0004", "start": 66.1, "end": 66.98, "speaker": "dialogue", "text": "전 강지선 씨가",
             "confidence": "low", "flags": ["asr_split", "proper_noun"],
             "candidates": {"scribe": "전 강지선 씨가", "mai": "전 강지성 씨가", "whisper": "전 강지성 씨가"}},
            {"id": "c0005", "start": 3723.4995, "end": 3725.0, "speaker": "narration", "text": "오펜하이머는 말했다",
             "confidence": "medium", "flags": ["glossary_fix"], "_was": "오픈하이머는 말했다",
             "glossary_fixes": [{"from": "오픈하이머는", "to": "오펜하이머는", "term": "오펜하이머", "rule": "fuzzy", "dist": 1}],
             "candidates": {"scribe": "오픈하이머는 말했다."}},
            {"id": "c0006", "start": 70.0, "end": 70.0, "speaker": "unknown", "text": "  첫 줄 \n\n 둘째 줄  ",
             "confidence": "high", "flags": [], "candidates": {}},
            {"id": "c0007", "start": 72.0, "end": 73.0, "speaker": "dialogue", "text": "   ",
             "confidence": "high", "flags": [], "candidates": {}},
        ],
    }


def load_sample():
    return review.load_cues(json.dumps(sample_doc(), ensure_ascii=False), "sample.cues.json")


class LoadAndCount(unittest.TestCase):
    def test_suspect_is_unsure_and_wide_adds_reasons(self):
        s = load_sample()
        # 의심 = 낮음·중간만. 확실함인데 사유가 붙은 c0002는 '넓게 보기'에만 들어간다.
        self.assertEqual([c["id"] for c in review.suspects(s)], ["c0003", "c0004", "c0005"])
        self.assertEqual([c["id"] for c in s.cues if review.is_wide(c)], ["c0002", "c0003", "c0004", "c0005"])
        self.assertEqual(review.progress(s), {"done": 0, "total": 3})

    def test_shapes_and_fallbacks(self):
        cues = sample_doc()["cues"]
        as_array = review.load_cues(json.dumps(cues), "a.json")
        self.assertEqual(as_array.shape, {"kind": "array"})
        as_jsonl = review.load_cues("\n".join(json.dumps(c) for c in cues) + "\n", "a.jsonl")
        self.assertEqual(as_jsonl.shape, {"kind": "jsonl"})
        self.assertEqual(len(as_jsonl.cues), 7)
        odd = review.load_cues(json.dumps([
            {"start": "1.5", "end": 1.0, "text": "a", "flags": "number"},     # 등급 없음 + 사유 -> 중간
            {"start": 2, "text": "b", "confidence": 0.9, "id": 7},            # 숫자 등급
            {"start": 3, "text": "c", "id": 7},                               # 겹치는 id
            {"start": None, "text": "건너뜀"}, "문자열",
            {"start": 4, "text": "d", "candidates": [{"asr": "mai", "text": "디"}, "d"]},
        ]), "odd.json")
        self.assertEqual([c["id"] for c in odd.cues], ["c0001", "7", "7#2", "c0006"])
        self.assertEqual(odd.skipped, 2)
        self.assertEqual(odd.cues[0]["end"], 1.5)
        self.assertEqual([c["confidence"] for c in odd.cues], ["medium", "high", "high", "high"])
        self.assertEqual(odd.cues[3]["candidates"], [{"source": "mai", "text": "디"}, {"source": "후보2", "text": "d"}])
        with self.assertRaises(ValueError):
            review.load_cues("{\"meta\": 1}", "x.json")
        with self.assertRaises(ValueError):
            review.load_cues("[]", "x.json")

    def test_glossary_trace_is_kept_for_the_screen(self):
        c = load_sample().find("c0005")
        self.assertEqual(c["was"], "오픈하이머는 말했다")
        self.assertEqual(c["fixes"], [{"from": "오픈하이머는", "to": "오펜하이머는", "term": "오펜하이머"}])

    def test_options_drop_sentence_final_period_when_subtitles_have_none(self):
        s = load_sample()
        self.assertTrue(review.plain_endings(s.cues))
        self.assertEqual(review.option_groups(s.find("c0003"), True), [
            {"text": "빠져들게 됩니다", "sources": ["scribe", "whisper"]},
            {"text": "빠져들게 됩니다. 즉", "sources": ["mai"]},
            {"text": "빠져들게 됩니다. 이제", "sources": ["qwen"]},
        ])
        self.assertEqual(review.source_for_text(s.find("c0002"), "어디서 부터인지 모르겠어요", True), "candidate:qwen")
        self.assertEqual(review.source_for_text(s.find("c0002"), "어디서 부터인지 모르겠어요", False), "manual")
        with_period = review.load_cues(json.dumps([{"start": 1, "end": 2, "text": "끝."}]), "p.json")
        self.assertFalse(review.plain_endings(with_period.cues))


class ConfirmAndFormats(unittest.TestCase):
    def test_keep_makes_no_edit_line(self):
        s = load_sample()
        cue = s.find("c0003")
        r = review.resolve_cue(s, "c0003", "빠져들게 됩니다", review.source_for_text(cue, "빠져들게 됩니다"), WHEN)
        self.assertFalse(r["changed"])
        self.assertEqual(s.edits, [])
        self.assertEqual(cue["resolved"], {"source": "keep", "before": "빠져들게 됩니다", "at": "2026-11-12T01:02:03.456Z", "changed": False})

    def test_candidate_and_manual_edit_lines(self):
        s = load_sample()
        cue = s.find("c0004")
        src = review.source_for_text(cue, " 전 강지성 씨가 ")
        self.assertEqual(src, "candidate:mai+whisper")
        review.resolve_cue(s, "c0004", " 전 강지성 씨가 ", src, WHEN)
        review.resolve_cue(s, "c0003", "빠져들게 되죠", review.source_for_text(s.find("c0003"), "빠져들게 되죠"), WHEN)
        text, pending = review.pending_edits_jsonl(s)
        lines = text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(text.endswith("\n"))
        first = json.loads(lines[0])
        self.assertEqual(list(first.keys()), ["id", "before", "after", "time", "source", "cue_start", "cue_end", "file"])
        self.assertEqual(first, {"id": "c0004", "before": "전 강지선 씨가", "after": "전 강지성 씨가",
                                 "time": "2026-11-12T01:02:03.456Z", "source": "candidate:mai+whisper",
                                 "cue_start": 66.1, "cue_end": 66.98, "file": "sample.cues.json"})
        self.assertEqual(json.loads(lines[1])["source"], "manual")
        self.assertIn("전 강지성 씨가", lines[0])  # 한글은 \u로 바꾸지 않는다
        self.assertNotIn(", ", lines[0].replace("전 강지성 씨가", ""))  # 자바스크립트 JSON.stringify처럼 빈칸 없이

    def test_same_confirmation_twice_is_not_logged_twice(self):
        s = load_sample()
        for _ in range(3):
            review.resolve_cue(s, "c0004", "전 강지성 씨가", "manual", WHEN)
        self.assertEqual(len(s.edits), 1)
        self.assertTrue(s.find("c0004")["resolved"]["changed"])
        # 원래 글자로 되돌리면 한 줄 더 남고, changed는 false가 된다
        review.resolve_cue(s, "c0004", "전 강지선 씨가", "manual", WHEN)
        self.assertEqual(len(s.edits), 2)
        self.assertFalse(s.find("c0004")["resolved"]["changed"])

    def test_rejects_empty_text_and_unknown_id(self):
        s = load_sample()
        with self.assertRaises(ValueError):
            review.resolve_cue(s, "c0004", "   ", "manual", WHEN)
        with self.assertRaises(KeyError):
            review.resolve_cue(s, "없는id", "x", "manual", WHEN)
        self.assertEqual(s.edits, [])

    def test_srt(self):
        s = load_sample()
        review.resolve_cue(s, "c0004", "전 강지성 씨가", "manual", WHEN)
        srt = review.render_srt(s.cues)
        self.assertEqual(srt, (
            "1\n00:01:00,360 --> 00:01:01,420\n깊은 미궁 속으로\n\n"
            "2\n00:01:01,520 --> 00:01:03,920\n어디서부터인지 모르겠어요\n\n"
            "3\n00:01:04,040 --> 00:01:04,900\n빠져들게 됩니다\n\n"
            "4\n00:01:06,100 --> 00:01:06,980\n전 강지성 씨가\n\n"
            "5\n00:01:10,000 --> 00:01:10,001\n첫 줄\n둘째 줄\n\n"       # 길이 0인 자막은 1ms, 빈 줄 제거
            "6\n01:02:03,500 --> 01:02:05,000\n오펜하이머는 말했다\n"    # .4995는 올림, 빈 자막(c0007)은 빠짐
        ))
        self.assertEqual(review.format_srt_time(0.0005), "00:00:00,001")
        self.assertEqual(review.format_srt_time(-3), "00:00:00,000")

    def test_export_doc_keeps_everything_else(self):
        s = load_sample()
        review.resolve_cue(s, "c0004", "전 강지성 씨가", "candidate:mai+whisper", WHEN)
        review.resolve_cue(s, "c0002", "어디서부터인지 모르겠어요", "keep", WHEN)
        out = json.loads(review.export_json_text(s))
        src = sample_doc()
        self.assertEqual(out["meta"], src["meta"])
        self.assertEqual(len(out["cues"]), len(src["cues"]))
        for a, b in zip(out["cues"], src["cues"]):
            a = dict(a)
            a.pop("review", None)
            if b["id"] == "c0004":
                self.assertEqual(a.pop("text"), "전 강지성 씨가")
                b = {k: v for k, v in b.items() if k != "text"}
            self.assertEqual(a, b)  # words, _was, glossary_fixes, script_ref 그대로
        self.assertEqual(out["cues"][3]["review"], {"status": "resolved", "source": "candidate:mai+whisper", "changed": True,
                                                    "before": "전 강지선 씨가", "at": "2026-11-12T01:02:03.456Z"})
        self.assertEqual(out["cues"][1]["review"]["changed"], False)
        self.assertNotIn("review", out["cues"][0])
        self.assertTrue(review.export_json_text(s).endswith("}\n"))
        # 내보낸 파일을 다시 읽으면 완료 표시가 이어진다
        again = review.load_cues(review.export_json_text(s), "sample.corrected.cues.json")
        self.assertEqual(review.progress(again), {"done": 1, "total": 3})  # 확인한 둘 중 c0002는 의심 자막이 아니다
        self.assertEqual(again.find("c0004")["baseline"], "전 강지선 씨가")

    def test_export_names(self):
        self.assertEqual(review.export_names("1G3xkubH57A.cues.json"),
                         {"cues": "1G3xkubH57A.corrected.cues.json", "srt": "1G3xkubH57A.corrected.srt", "edits": "edits.jsonl"})
        self.assertEqual(review.export_names("/a/b/X.corrected.cues.json")["cues"], "X.corrected.cues.json")
        self.assertEqual(review.export_names("x.jsonl")["cues"], "x.corrected.cues.jsonl")
        self.assertEqual(review.export_names(".json")["srt"], "cues.corrected.srt")


class SaveToDisk(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="subtitle-review-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_three_files_and_no_duplicate_edit_lines(self):
        s = load_sample()
        out = self.dir / "out"
        review.resolve_cue(s, "c0004", "전 강지성 씨가", "manual", WHEN)
        names = review.save(s, out)
        review.save(s, out)  # 한 번 더 저장해도 edits.jsonl 줄 수는 그대로
        review.resolve_cue(s, "c0002", "어디서부터인지 모르겠어요", "keep", WHEN)
        review.save(s, out)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["edits.jsonl", "sample.corrected.cues.json", "sample.corrected.srt"])
        edits = (out / names["edits"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(edits), 1)
        self.assertEqual((out / names["srt"]).read_text(encoding="utf-8"), review.render_srt(s.cues))
        self.assertEqual(json.loads((out / names["cues"]).read_text(encoding="utf-8")), review.build_export_doc(s))

    def test_appends_to_an_existing_log_without_touching_it(self):
        out = self.dir
        (out / "edits.jsonl").write_text('{"id":"old"}', encoding="utf-8")  # 줄 끝 개행이 없는 기존 파일
        s = load_sample()
        review.resolve_cue(s, "c0004", "전 강지성 씨가", "manual", WHEN)
        review.save(s, out)
        lines = (out / "edits.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], '{"id":"old"}')
        self.assertEqual(json.loads(lines[1])["id"], "c0004")
        self.assertEqual(len(lines), 2)

    def test_carry_over_skips_cues_whose_text_changed_since(self):
        first = load_sample()
        review.resolve_cue(first, "c0004", "전 강지성 씨가", "manual", WHEN)
        review.resolve_cue(first, "c0003", "빠져들게 됩니다", "keep", WHEN)
        saved = review.load_cues(review.export_json_text(first), "sample.corrected.cues.json")
        doc = sample_doc()
        doc["cues"][2]["text"] = "빠져들게 되었습니다"  # cues.json을 다시 만들어 글자가 달라진 자막
        fresh = review.load_cues(json.dumps(doc, ensure_ascii=False), "sample.cues.json")
        self.assertEqual(review.carry_over(fresh, saved), {"applied": 1, "stale": 1})
        self.assertEqual(fresh.find("c0004")["text"], "전 강지성 씨가")
        self.assertTrue(fresh.find("c0004")["resolved"]["changed"])
        self.assertIsNone(fresh.find("c0003")["resolved"])
        self.assertEqual(fresh.edits, [])  # 이어받기는 수정 기록을 다시 만들지 않는다


NODE_SCRIPT = r"""
const core = require(process.argv[1]);
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const s = core.loadCues(input.text, input.fileName);
for (const st of input.steps) {
  const cue = core.findCue(s, st.id);
  core.resolveCue(s, st.id, st.text, core.sourceForText(cue, st.text), new Date(st.at));
}
process.stdout.write(JSON.stringify({
  srt: core.renderSrt(s.cues), json: core.exportJsonText(s), edits: core.pendingEditsJsonl(s).text,
  names: core.exportNames(input.fileName), counts: core.countByConfidence(s.cues),
  ids: s.cues.map((c) => c.id),
}));
"""


@unittest.skipUnless(shutil.which("node") and CORE_JS.is_file(), "node 또는 premiere-panel/src/core.js가 없음")
class SameAsPremierePanel(unittest.TestCase):
    """같은 입력과 같은 확정 순서를 core.js와 review.py에 넣어 저장 결과를 맞춰 본다."""

    def compare(self, text, file_name):
        py = review.load_cues(text, file_name)
        low = next((c for c in py.cues if c["confidence"] == "low"), py.cues[0])
        mid = next((c for c in py.cues if c["confidence"] == "medium"), py.cues[-1])
        high = next((c for c in py.cues if c["confidence"] == "high"), py.cues[0])
        other = next((g["text"] for g in review.group_candidates(low["candidates"]) if g["text"] != low["text"]), "다른 글자")
        steps = [
            {"id": low["id"], "text": other, "at": "2026-11-12T00:00:00.000Z"},
            {"id": mid["id"], "text": "  직접 고친 글\n둘째 줄 ", "at": "2026-11-12T00:00:01.250Z"},
            {"id": high["id"], "text": high["text"], "at": "2026-11-12T00:00:02.000Z"},
            {"id": low["id"], "text": "다시 고친 글", "at": "2026-11-12T00:00:03.000Z"},
            {"id": low["id"], "text": "다시 고친 글", "at": "2026-11-12T00:00:04.000Z"},
        ]
        done = subprocess.run(["node", "-e", NODE_SCRIPT, str(CORE_JS)], capture_output=True, text=True, check=True,
                              input=json.dumps({"text": text, "fileName": file_name, "steps": steps}))
        js = json.loads(done.stdout)
        for st in steps:
            at = datetime.fromisoformat(st["at"].replace("Z", "+00:00"))
            review.resolve_cue(py, st["id"], st["text"], review.source_for_text(py.find(st["id"]), st["text"]), at)
        self.assertEqual([c["id"] for c in py.cues], js["ids"])
        self.assertEqual(review.render_srt(py.cues), js["srt"])                      # 글자 하나까지 같아야 한다
        self.assertEqual(json.loads(review.export_json_text(py)), json.loads(js["json"]))
        py_edits = [json.loads(l) for l in review.pending_edits_jsonl(py)[0].splitlines()]
        self.assertEqual(py_edits, [json.loads(l) for l in js["edits"].splitlines()])
        self.assertGreaterEqual(len(py_edits), 3)
        self.assertEqual(review.export_names(file_name), js["names"])
        for level in ("low", "medium", "high"):
            self.assertEqual(sum(1 for c in py.cues if c["confidence"] == level), js["counts"][level])

    def test_sample_shape(self):
        self.compare(json.dumps(sample_doc(), ensure_ascii=False), "sample.cues.json")

    @unittest.skipUnless(PANEL_FIXTURE.is_file(), "패널 예시 데이터 없음")
    def test_panel_fixture(self):
        self.compare(PANEL_FIXTURE.read_text(encoding="utf-8"), PANEL_FIXTURE.name)

    @unittest.skipUnless(REAL_CUES.is_file(), "벤치 결과 없음")
    def test_real_bench_file(self):
        self.compare(REAL_CUES.read_text(encoding="utf-8"), REAL_CUES.name)


class Server(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="subtitle-review-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.video = self.dir / "in" / "영상.mp4"
        self.video.parent.mkdir()
        self.bytes = bytes(range(256)) * 40  # 10240바이트
        self.video.write_bytes(self.bytes)
        self.cues = self.dir / "in" / "sample.cues.json"
        self.cues.write_text(json.dumps(sample_doc(), ensure_ascii=False), encoding="utf-8")
        (self.dir / "in" / "secret.txt").write_text("내주면 안 되는 파일", encoding="utf-8")
        self.out = self.dir / "out"
        self.start()

    def start(self):
        self.app = review.App(self.video, self.cues, self.out)
        self.server = review.make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.stop)

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})  # 경로를 고치지 않고 그대로 보낸다
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def confirm(self, cue_id, text, headers=None):
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        status, _, body = self.request("POST", "/api/confirm", json.dumps({"id": cue_id, "text": text}).encode("utf-8"), h)
        return status, json.loads(body)

    def test_screen_files_and_session(self):
        for path, kind in (("/", "text/html"), ("/index.html", "text/html"), ("/app.js", "text/javascript"), ("/style.css", "text/css")):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith(kind))
            self.assertGreater(len(body), 500)
        status, _, body = self.request("GET", "/api/session")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(data["progress"], {"done": 0, "total": 3})
        self.assertEqual(sum(1 for c in data["cues"] if c["suspect"]), 3)
        self.assertEqual(sum(1 for c in data["cues"] if c["wide"]), 4)
        self.assertEqual([c["id"] for c in data["cues"]][:3], ["c0001", "c0002", "c0003"])
        self.assertEqual(data["cues"][-1]["id"], "c0005")  # 시간순
        self.assertNotIn("words", data["cues"][0])
        self.assertNotIn(str(self.dir), body.decode("utf-8"))  # 서버 쪽 폴더 경로는 알려 주지 않는다

    def test_range(self):
        n = len(self.bytes)
        status, h, body = self.request("GET", "/video", headers={"Range": "bytes=0-99"})
        self.assertEqual((status, h["Content-Range"], h["Content-Length"]), (206, "bytes 0-99/%d" % n, "100"))
        self.assertEqual(body, self.bytes[:100])
        status, h, body = self.request("GET", "/video", headers={"Range": "bytes=10000-"})
        self.assertEqual((status, h["Content-Range"]), (206, "bytes 10000-%d/%d" % (n - 1, n)))
        self.assertEqual(body, self.bytes[10000:])
        status, h, body = self.request("GET", "/video", headers={"Range": "bytes=-50"})
        self.assertEqual((status, body), (206, self.bytes[-50:]))
        status, h, body = self.request("GET", "/video", headers={"Range": "bytes=5-999999"})
        self.assertEqual((status, h["Content-Range"]), (206, "bytes 5-%d/%d" % (n - 1, n)))
        status, h, body = self.request("GET", "/video", headers={"Range": "bytes=%d-" % n})
        self.assertEqual((status, h["Content-Range"], body), (416, "bytes */%d" % n, b""))
        status, h, body = self.request("GET", "/video")
        self.assertEqual((status, h["Accept-Ranges"], body), (200, "bytes", self.bytes))
        self.assertEqual(h["Content-Type"], "video/mp4")
        status, h, body = self.request("HEAD", "/video")
        self.assertEqual((status, h["Content-Length"], body), (200, str(n), b""))

    def test_path_escape_is_refused(self):
        for path in (
            "/../in/secret.txt", "/..%2f..%2fin%2fsecret.txt", "/%2e%2e/%2e%2e/etc/passwd", "/video/../secret.txt",
            "/video/..%2fsecret.txt", "/app.js/../../scripts/review.py", "/static/../../SKILL.md", "//etc/passwd",
            "/secret.txt", "/sample.cues.json", "/review.py", "/scripts/review.py", "/video.mp4", "/api/session/../../secret.txt",
            "/..", "/.", "/index.html/", "/app.js%00.css", "/api", "/edits.jsonl", "/C:%5cWindows%5cwin.ini",
        ):
            for method in ("GET", "HEAD"):
                status, _, body = self.request(method, path)
                self.assertEqual(status, 404, "%s %s" % (method, path))
                self.assertNotIn("내주면 안 되는".encode("utf-8"), body)
        status, _, _ = self.request("POST", "/../api/confirm", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 404)
        status, _, _ = self.request("PUT", "/video", b"x")
        self.assertIn(status, (405, 501))
        self.assertEqual(self.video.read_bytes(), self.bytes)

    def test_save_round_trip_and_resume(self):
        status, r = self.confirm("c0004", "전 강지성 씨가")
        self.assertEqual(status, 200)
        self.assertEqual((r["cue"]["done"], r["cue"]["changed"], r["textChanged"]), (True, True, True))
        self.assertEqual(r["progress"], {"done": 1, "total": 3})
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["edits.jsonl", "sample.corrected.cues.json", "sample.corrected.srt"])
        self.confirm("c0004", "전 강지성 씨가")           # 같은 확정을 다시 보내도(재전송) 줄이 늘지 않는다
        status, r = self.confirm("c0003", "빠져들게 됩니다")  # 그대로 확인
        self.assertEqual((r["cue"]["done"], r["cue"]["changed"], r["textChanged"]), (True, False, False))
        status, r = self.confirm("c0002", "어디서 부터인지 모르겠어요")  # 마침표를 뗀 후보
        edits = [json.loads(l) for l in (self.out / "edits.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["id"], e["source"]) for e in edits], [("c0004", "candidate:mai+whisper"), ("c0002", "candidate:qwen")])
        self.assertEqual(edits[0]["file"], "sample.cues.json")
        saved = json.loads((self.out / "sample.corrected.cues.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["cues"][3]["review"]["source"], "candidate:mai+whisper")
        self.assertEqual(saved["cues"][2]["review"]["changed"], False)
        self.assertIn("전 강지성 씨가", (self.out / "sample.corrected.srt").read_text(encoding="utf-8"))
        status, h, body = self.request("GET", "/srt")
        self.assertEqual(body.decode("utf-8"), (self.out / "sample.corrected.srt").read_text(encoding="utf-8"))
        self.assertIn("attachment", h["Content-Disposition"])
        self.assertIn("sample.corrected.srt", h["Content-Disposition"])
        self.assertEqual(json.loads(self.cues.read_text(encoding="utf-8")), sample_doc())  # 원본은 그대로

        # 서버를 내렸다가 다시 띄우면 완료 표시가 남아 있다
        self.stop()
        self.start()
        data = json.loads(self.request("GET", "/api/session")[2])
        self.assertEqual(data["progress"], {"done": 2, "total": 3})  # 확인한 셋 중 c0002는 의심 자막이 아니다
        by_id = {c["id"]: c for c in data["cues"]}
        self.assertEqual((by_id["c0004"]["text"], by_id["c0004"]["done"], by_id["c0004"]["changed"]), ("전 강지성 씨가", True, True))
        self.assertEqual((by_id["c0003"]["done"], by_id["c0003"]["changed"]), (True, False))
        self.assertEqual(by_id["c0004"]["baseline"], "전 강지선 씨가")
        self.confirm("c0005", "오펜하이머는 말했다")
        self.assertEqual(len((self.out / "edits.jsonl").read_text(encoding="utf-8").splitlines()), 2)  # 다시 띄워도 중복 없음
        saved = json.loads((self.out / "sample.corrected.cues.json").read_text(encoding="utf-8"))
        self.assertEqual(sum(1 for c in saved["cues"] if "review" in c), 4)

    def test_bad_requests(self):
        self.assertEqual(self.confirm("없는id", "x")[0], 404)
        self.assertEqual(self.confirm("c0004", "   ")[0], 400)
        self.assertEqual(self.confirm("c0004", "x", {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.confirm("c0004", "x", {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.confirm("c0004", "x", {"Origin": "http://127.0.0.1:%d" % self.port, "Host": "127.0.0.1:%d" % self.port})[0], 200)
        json_h = {"Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/api/confirm", b"{not json", json_h)[0], 400)
        self.assertEqual(self.request("POST", "/api/confirm", b'{"id": 3, "text": "x"}', json_h)[0], 400)
        self.assertEqual(self.request("POST", "/api/confirm", b"x" * (review.MAX_BODY + 1), json_h)[0], 413)
        self.assertEqual(self.request("POST", "/api/other", b"{}", json_h)[0], 404)
        self.assertEqual(json.loads(self.request("GET", "/api/session")[2])["progress"]["done"], 1)


if __name__ == "__main__":
    unittest.main()
