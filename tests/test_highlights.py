"""드라마 추천 장면 (pipeline/drama/highlights.py): LLM 답 검사, 같은 입력 재사용, analyzer.json 에 넣기."""

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.drama import bundle, highlights
from tests.test_drama_bundle import META, make, stage


def data_with_lines():
    """컷 3개(0~10, 10~19.5, 20~30), 대사 4개, 인물 char-10."""
    cuts = [{"id": f"cut-{i}", "type": "cut", "fields": {"from_sec": a, "to_sec": b, "characters": [{"id": x, "name": None} for x in ch]},
             "children": [{"id": f"line-{n}", "type": "line",
                           "fields": {"from_sec": x, "to_sec": y, "text": t, "speaker": sp and {"id": sp, "source": "face", "score": 1.0}}}
                          for n, x, y, t, sp in lines]}
            for i, (a, b, ch, lines) in enumerate([
                (0, 10, ["char-10"], [(1, 2, 4, "안녕", "char-10"), (2, 5, 8, "왜 왔어", None)]),
                (10, 19.5, [], [(3, 12, 15, "비밀이야", None)]),
                (20, 30, ["char-10"], [(4, 22, 25, "끝", "char-10")])], 1)]
    return {"header": {"show": {"name": "작품", "episode": 1}}, "segments": cuts}


PEOPLE = [{"id": "char-10", "actor": "배우1", "role": "주인공"}]


class FakeClient:
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def generate_json(self, system, user, schema):
        self.calls += 1
        assert "<MIN_SEC>" not in system and "15~90초" in system
        return json.dumps(self.answer, ensure_ascii=False), {"promptTokenCount": 10}


class DecideTest(unittest.TestCase):
    def test_snap_overlap_titles(self):
        answers = [{"rank": 2, "start_line": 3, "end_line": 4, "titles": ["비밀 고백", "이모지 😀", "너무너무너무너무너무너무긴제목입니다"], "reason": "반전"},
                   {"rank": 1, "start_line": 1, "end_line": 2, "titles": ["주인공의 첫 인사"], "reason": "첫 만남"},
                   {"rank": 3, "start_line": 2, "end_line": 3, "titles": ["겹침"], "reason": ""},      # 1위와 겹침 → 버림
                   {"rank": 4, "start_line": 4, "end_line": 1, "titles": ["거꾸로"], "reason": ""},    # 순서 틀림 → 버림
                   {"rank": 5, "start_line": 99, "end_line": 99, "titles": ["없음"], "reason": ""}]    # 없는 대사 → 버림
        out = highlights.decide(data_with_lines(), PEOPLE, answers)
        self.assertEqual([(h["id"], h["rank"], h["title"]) for h in out], [("hl-1", 1, "주인공의 첫 인사"), ("hl-2", 2, "비밀 고백")])
        self.assertEqual(out[0]["line_ids"], ["line-1", "line-2"])  # analyzer.json 대사 id 그대로
        h1, h2 = out
        self.assertEqual((h1["start_sec"], h1["end_sec"], h1["cuts"], h1["characters"]), (0, 10, ["cut-1"], ["char-10"]))  # 컷 경계로
        self.assertEqual((h2["start_sec"], h2["end_sec"], h2["cuts"]), (10, 30, ["cut-2", "cut-3"]))
        self.assertEqual(h2["source"], "llm+fixed")  # 제목을 버림
        self.assertTrue(any("버린 제목" in w for w in h2["warnings"]))
        self.assertTrue(any("짧음" in w for w in h1["warnings"]))  # 10초 < 15초

    def test_auto_title_and_max(self):
        out = highlights.decide(data_with_lines(), PEOPLE, [{"rank": 1, "start_line": 1, "end_line": 1, "titles": ["#태그"], "reason": ""},
                                                     {"rank": 2, "start_line": 4, "end_line": 4, "titles": ["끝"], "reason": ""}],
                                {"max_scenes": 1})
        self.assertEqual([h["title"] for h in out], ["주인공 장면"])  # 말 많이 한 배역, 1개만


class RunTest(unittest.TestCase):
    def test_input_reuse_and_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            stage(root / "work", "header", {"show": {"query": "작품", "episode": 1, "tmdb_id": 9, "name": "작품"}, "cast": META["cast"]})
            inp = highlights.build_input(bundle.build(root), bundle.characters(root))
            self.assertEqual(inp["characters"], [{"role": "주인공", "actor": "배우1"}])
            self.assertEqual([x["id"] for x in inp["lines"]], [1, 2])
            client = FakeClient({"scenes": [{"rank": 1, "start_line": 1, "end_line": 2, "titles": ["첫 장면"], "reason": "r"}]})
            p = dict(highlights.DEFAULT_PARAMS)
            rec = highlights.call(inp, p, None, client)
            again = highlights.call(inp, p, rec, client)  # 같은 입력 → 다시 안 부름
            self.assertEqual((client.calls, again["reused"]), (1, True))
            (root / "work" / "highlights_llm.json").write_text(json.dumps(rec))
            highlights.run(Path("x.mp4"), root, {"use_llm": False})  # 부르지 않아도 지난 응답 재사용
            out = bundle.files(root)["highlights.json"]["highlights"]
        self.assertEqual([(h["id"], h["title"], h["cuts"]) for h in out], [("hl-1", "첫 장면", ["cut-001", "cut-002", "cut-003"])])

    def test_no_key_records_error(self):
        rec = highlights.call({"lines": [{"id": 1}]}, {**highlights.DEFAULT_PARAMS, "use_llm": False})
        self.assertIn("use_llm", rec["error"])


if __name__ == "__main__":
    unittest.main()
