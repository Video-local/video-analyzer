"""드라마 vlm 단계 (pipeline/drama/vlm.py): 프레임 시각, 응답 검사, 묶음 재사용, analyzer.json 에 붙이기. Gemini 는 가짜."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import review
from pipeline.drama import bundle, vlm
from tests.test_drama_bundle import META, make, stage


class FakeGemini:
    def __init__(self):
        self.calls = 0

    def generate_json_parts(self, system, parts, schema, **kw):
        self.calls += 1
        ids = [json.loads(p["text"])["cut_id"] for p in parts if "text" in p and p["text"].startswith("{")]
        keep = ids[:-1] if len(ids) > 1 else ids  # 여러 컷이면 마지막 컷을 일부러 빠뜨림 (다시 물으면 답함)
        cuts = [{"cut_id": i, "desc": "가경이 문을 연다" * 10, "action": "walk", "emotion": "odd", "intensity": 9,
                 "same_as_prev": i != ids[0]} for i in keep]
        return json.dumps({"cuts": cuts}), {"promptTokenCount": 100, "candidatesTokenCount": 10}


class VlmTest(unittest.TestCase):
    def _run(self, root, gem, **params):
        with mock.patch.object(vlm, "_jpeg", return_value={"inlineData": {"mimeType": "image/jpeg", "data": "x"}}), \
             mock.patch.object(vlm, "_frame_size", return_value=(448, 252)):
            return json.loads(vlm.run(Path("ep1.mp4"), root, {"chunk_size": 20, **params}, client=gem).read_text())["result"]

    def test_broken_answer_is_asked_again(self):
        """읽지 못한 응답은 답으로 두지 않는다 → 다음 실행에서 다시 묻는다."""
        class Broken(FakeGemini):
            def generate_json_parts(self, system, parts, schema, **kw):
                self.calls += 1
                return '{"cuts": [{"cut_id"', {}  # 잘린 응답
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            bad = Broken()
            first = self._run(root, bad)
            self.assertIn("실패", first["error"])
            good = FakeGemini()
            second = self._run(root, good)
        self.assertEqual(good.calls, 2)  # 다시 물음 (가짜는 첫 묶음의 마지막 컷을 빠뜨려 그 컷만 한 번 더)
        self.assertEqual(second["cuts_described"], 3)

    def test_only_changed_cuts_are_asked_again(self):
        """컷 단위로 다시 쓴다: 전환을 하나 더하면 나뉜 두 컷만 다시 묻는다 (컷 번호가 밀려도 나머지는 지난 답)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            self._run(root, FakeGemini())
            gem = FakeGemini()
            stage(root / "work", "segments", {
                "transitions": [{"id": 1, "kind": "cut", "start_sec": 10.0, "end_sec": 10.0},
                                {"id": 2, "kind": "dissolve", "start_sec": 19.5, "end_sec": 20.0}],
                "segments": [{"id": 1, "start_sec": 0, "end_sec": 10, "transition_in": None, "transition_out": 1},
                             {"id": 2, "start_sec": 10, "end_sec": 19.5, "transition_in": 1, "transition_out": 2},
                             {"id": 3, "start_sec": 20, "end_sec": 30, "transition_in": 2, "transition_out": None}]})
            chars = json.loads((root / "work" / "characters.json").read_text())
            chars["result"]["faces"][1]["times"] = [5.0, 27.0]  # 실제 결과처럼 얼굴 시각이 있음
            (root / "work" / "characters.json").write_text(json.dumps(chars))
            self._run(root, FakeGemini())  # 기준 (컷 3개)
            fixes = [{"transition_id": None, "start_sec": 25.0, "end_sec": 25.0, "kind": "cut"}]  # 마지막 컷 가운데에 전환 추가
            review.save(root, {"cut_fixes": fixes})  # api 가 넘긴 검수는 run_pipeline 이 한 곳에 둔다
            out = self._run(root, gem)
            self.assertEqual(out["usage"]["reused"], 2)       # 앞 두 컷은 지난 답
            self.assertEqual(len(out["cuts"]), 4)              # 20~25 · 25~30 두 컷만 새로 물음
            again = FakeGemini()
            self._run(root, again)  # 고친 컷 그대로 다시: 묻지 않음
            self.assertEqual(again.calls, 0)

    def test_frame_times(self):
        cut = lambda a, b: {"fields": {"from_sec": a, "to_sec": b}}
        p = vlm.DEFAULT_PARAMS
        self.assertEqual(vlm.frame_times(cut(0, 1.2), p), [0.6])            # 짧은 컷은 가운데 한 장
        self.assertEqual(vlm.frame_times(cut(10, 16), p), [11.0, 13.0, 15.0])  # 2초마다
        self.assertEqual(len(vlm.frame_times(cut(0, 60), p)), p["max_frames_per_cut"])

    def test_run_checks_reuses_and_bundles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            stage(root / "work", "header", {"show": {"name": "작품", "episode": 1, "overview": "줄거리"}, "cast": META["cast"]})
            gem = FakeGemini()
            with mock.patch.object(vlm, "_jpeg", return_value={"inlineData": {"mimeType": "image/jpeg", "data": "x"}}), \
                 mock.patch.object(vlm, "_frame_size", return_value=(448, 252)):
                out = json.loads(vlm.run(Path("ep1.mp4"), root, {"chunk_size": 2}, client=gem).read_text())["result"]
                self.assertEqual(gem.calls, 3)  # 컷 3개를 2개씩 + 빠진 컷 한 번 더
                vlm.run(Path("ep1.mp4"), root, {"chunk_size": 2}, client=gem)
                self.assertEqual(gem.calls, 3)  # 같은 묶음은 지난 응답
            d = bundle.build(root, META)
        c = out["cuts"]
        self.assertEqual(len(c[0]["desc"]), vlm.DESC_MAX)                # 40자로 자름
        self.assertEqual((c[0]["emotion"], c[0]["intensity"]), ("none", 3))  # 목록 밖 값 → none, 0~3
        self.assertEqual(c[1]["desc"][:3], "가경이")                       # 빠졌던 컷은 다시 물어 채움
        self.assertEqual(out["cuts_described"], 3)
        self.assertEqual(out["usage"]["calls"], 3)
        self.assertEqual(d["schema_version"], "3.6.0")
        self.assertEqual(d["segments"][0]["fields"]["vision"]["action"], "walk")
        self.assertNotIn("frames_sec", d["segments"][0]["fields"]["vision"])  # 보낸 프레임 시각은 work/vlm.json 에만
        self.assertIn("[줄거리] 줄거리", vlm.show_text({"name": "작품", "overview": "줄거리"}, [], {}))


if __name__ == "__main__":
    unittest.main()
