"""사람 검수 한 곳 (pipeline/review.py): run_pipeline 이 work/review.json 에 두고, analyzer.json(드라마 · LoL)이 적용하고,
뒤 단계(highlights · voice)는 그 analyzer.json 을 읽는다."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import review, stages
from pipeline.drama import bundle, highlights
from pipeline.game import bundle as game_bundle
from tests.test_drama_bundle import META, make, stage

ASR = [{"id": 1, "start_sec": 2.0, "end_sec": 4.0, "text": "안녕", "language": "ko"},
       {"id": 2, "start_sec": 5.0, "end_sec": 6.0, "text": "반가워", "language": "ko"},
       {"id": 3, "start_sec": 7.0, "end_sec": 8.0, "text": "잘가", "language": "ko"}]


class LinesTest(unittest.TestCase):
    def test_fix_remove_add_stale(self):
        rv = {"lines": [{"line_id": 1, "asr_text": "안녕", "text": "안녕하세요", "start_sec": None, "end_sec": 6.0,
                         "removed": False, "speaker": "char-10"},
                        {"line_id": 2, "asr_text": "반가워", "removed": True, "merged_into": 1},
                        {"line_id": 3, "asr_text": "예전 원문", "text": "낡은 수정"}],  # asr 를 다시 돌려 원문이 바뀜 → 건너뜀
              "added": [{"added_id": 4, "start_sec": 6.5, "end_sec": 7.5, "text": "놓친 대사", "speaker": None}]}
        out, removed, info = review.lines(ASR, rv)
        self.assertEqual(info, {"fixed": 1, "removed": 1, "added": 1, "stale": 1})
        self.assertEqual([(x["id"], x["text"], x["start_sec"], x["end_sec"]) for x in out],
                         [(1, "안녕하세요", 2.0, 6.0), ("added-4", "놓친 대사", 6.5, 7.5), (3, "잘가", 7.0, 8.0)])
        self.assertEqual(out[0]["asr"], {"text": "안녕", "start_sec": 2.0, "end_sec": 4.0})
        self.assertEqual(out[0]["human_speaker"], "char-10")
        self.assertNotIn("asr", out[2])
        self.assertEqual((removed[0]["id"], removed[0]["merged_into"]), (2, 1))

    def test_merged_into_stale_front_is_kept(self):
        """앞 대사 검수가 낡으면(asr 다시 실행) 합쳐서 지운 대사도 살려 둔다: 안 그러면 그 말이 어디에도 없다."""
        rv = {"lines": [{"line_id": 1, "asr_text": "예전 원문", "text": "안녕 반가워"},
                        {"line_id": 2, "asr_text": "반가워", "removed": True, "merged_into": 1}]}
        out, removed, info = review.lines(ASR, rv)
        self.assertEqual([x["text"] for x in out], ["안녕", "반가워", "잘가"])
        self.assertEqual((removed, info["stale"]), ([], 2))

    def test_legacy_labels_and_cut_fixes(self):
        """review.json 이 없는 예전 결과: voice_labels.json · context.json params.cut_fixes 를 읽고 run_pipeline 이 옮긴다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            (work / "voice_labels.json").write_text(json.dumps([{"start_sec": 4.9, "end_sec": 6.0, "speaker": "char-7"}]))
            fixes = [{"transition_id": None, "start_sec": 3.0, "end_sec": 3.0, "kind": "cut"}]
            stage(work, "context", {})
            ctx = json.loads((work / "context.json").read_text())
            (work / "context.json").write_text(json.dumps({**ctx, "params": {"cut_fixes": fixes}}))
            rv = review.load(work)
            out, _, _ = review.lines(ASR, rv)
            moved = review.migrate(root)
            again = review.load(work)
        self.assertEqual(rv["cut_fixes"], fixes)
        self.assertEqual([x.get("human_speaker") for x in out], [None, "char-7", None])
        self.assertTrue(moved)
        self.assertEqual((again["cut_fixes"], again["labels"][0]["speaker"]), (fixes, "char-7"))

    def test_speaker_only_is_not_a_text_fix(self):
        out, _, info = review.lines(ASR[:1], {"lines": [{"line_id": 1, "asr_text": "안녕", "speaker": "char-10"}]})
        self.assertEqual(info["fixed"], 0)
        self.assertNotIn("asr", out[0])
        self.assertEqual(out[0]["human_speaker"], "char-10")


class DramaTest(unittest.TestCase):
    def _root(self, tmp):
        root = Path(tmp) / "ep1"
        make(root)
        stage(root / "work", "asr", {"lines": ASR + [
            {"id": 4, "start_sec": 21.0, "end_sec": 22.0, "text": "こんにちは", "language": "ja"}]})
        stage(root / "work", "subtitles", {"lines": [{"line_id": 4, "t": 21.5, "text": "안녕하세요", "score": 0.9}]})
        review.save(root, {"lines": [{"line_id": 1, "asr_text": "안녕", "text": "안녕하세요", "end_sec": 6.0, "speaker": "char-10"},
                                     {"line_id": 2, "asr_text": "반가워", "removed": True, "merged_into": 1},
                                     {"line_id": 4, "asr_text": "こんにちは", "start_sec": 20.5}],
                           "added": [{"added_id": 3, "start_sec": 6.5, "end_sec": 7.0, "text": "놓친 대사", "speaker": "char-10"}]})
        return root

    def test_bundle_is_reviewed(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = bundle.build(self._root(tmp), META)
        lines = {ln["id"]: ln["fields"] for c in d["segments"] for ln in c["children"]}
        self.assertEqual(list(lines), ["line-001", "added-003", "line-003", "line-004"])  # 지운 2번은 빠짐, 추가한 대사는 시간순
        self.assertEqual((lines["line-001"]["text"], lines["line-001"]["to_sec"]), ("안녕하세요", 6.0))
        self.assertEqual(lines["line-001"]["asr"], {"text": "안녕", "from_sec": 2.0, "to_sec": 4.0})
        self.assertEqual(lines["line-001"]["speaker"]["source"], "human")
        self.assertEqual((lines["added-003"]["source"], lines["added-003"]["added_id"]), ("human", 3))
        self.assertEqual(lines["added-003"]["speaker"]["id"], "char-10")
        self.assertEqual(lines["line-004"]["subtitle"]["text"], "안녕하세요")  # 자막은 ASR 시각으로 맞춤 (시작을 고쳐도)
        self.assertEqual(bundle.line_text(lines["line-004"]), "안녕하세요")      # 고친 건 시간뿐 → 자막
        self.assertEqual(bundle.line_text(lines["line-001"]), "안녕하세요")
        rv = d["header"]["review"]
        self.assertEqual(rv["lines"], {"fixed": 2, "removed": 1, "added": 1, "stale": 0})
        self.assertEqual(rv["removed_lines"], [{"id": "line-002", "from_sec": 5.0, "to_sec": 6.0, "language": "ko",
                                                "text": "반가워", "merged_into": "line-001"}])

    def test_highlights_read_reviewed_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            d = bundle.build(root, META)
            inp = highlights.build_input(d, bundle.characters(root, META))
            out = highlights.decide(d, [], [{"rank": 1, "start_line": 1, "end_line": 2, "titles": ["첫 인사"], "reason": ""}])
        self.assertEqual([(x["id"], x["text"]) for x in inp["lines"]],
                         [(1, "안녕하세요"), (2, "놓친 대사"), (3, "잘가"), (4, "안녕하세요")])  # 시간순 번호, 지운 대사 없음
        self.assertEqual(out[0]["line_ids"], ["line-001", "added-003"])


class TwoFilesTest(unittest.TestCase):
    """analyzer.json 은 분석 원본 그대로, 검수 적용본은 analyzer_fix.json (검수가 없어도 늘 만든다, 12-06)."""

    def test_drama_write_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = DramaTest()._root(tmp)
            stage(root / "work", "header", META)
            stages._save_job(root, "drama", {})
            stages.write_bundle(root, "drama")
            orig = json.loads((root / "analyzer.json").read_text())
            fix = json.loads((root / "analyzer_fix.json").read_text())
            index_src = review.bundle_file(root).name
            review.save(root, {})  # 검수를 다 지움
            stages.write_bundle(root, "drama")
            empty = json.loads((root / "analyzer_fix.json").read_text())
            orig2 = json.loads((root / "analyzer.json").read_text())
        ids = lambda d: [ln["id"] for c in d["segments"] for ln in c["children"]]
        self.assertEqual(ids(orig), ["line-001", "line-002", "line-003", "line-004"])  # 원본: ASR 그대로
        self.assertEqual([ln["fields"]["text"] for c in orig["segments"] for ln in c["children"]][0], "안녕")
        self.assertNotIn("review", orig["header"])
        self.assertEqual(ids(fix), ["line-001", "added-003", "line-003", "line-004"])  # 적용본
        self.assertIn("review", fix["header"])
        self.assertEqual(index_src, "analyzer_fix.json")
        drop = lambda d: {k: v for k, v in d.items() if k != "created_at"}
        self.assertEqual(drop(empty), drop(orig2))  # 검수가 없으면 원본과 같은 내용


class RebundleTest(unittest.TestCase):
    """단계 없이 검수만 다시 적용 (pipeline/rebundle.py, POST /bundles)."""

    def test_rebundle_only_fix(self):
        from pipeline import rebundle

        with tempfile.TemporaryDirectory() as tmp:
            root = DramaTest()._root(tmp)
            stage(root / "work", "header", META)
            stages._save_job(root, "drama", {})
            review.save(root, {})
            stages.write_bundle(root, "drama")
            orig_before = (root / "analyzer.json").read_text()
            rv = {"lines": [{"line_id": 1, "asr_text": "안녕", "text": "고친 인사"}]}
            with mock.patch.object(stages, "run_stage") as run_stage:
                out = rebundle.run(root, rv, publish=False)
            fix = json.loads((root / "analyzer_fix.json").read_text())
            saved = json.loads((root / "work" / "review.json").read_text())
            orig_after = (root / "analyzer.json").read_text()
            index = json.loads((root / "scene_index.json").read_text())
        run_stage.assert_not_called()  # 단계는 안 돌린다
        self.assertEqual(out, {"work_name": root.name, "genre": "drama", "fix_key": None, "scene_index": True})
        self.assertEqual(orig_before, orig_after)  # 원본은 그대로
        self.assertEqual([ln["fields"]["text"] for c in fix["segments"] for ln in c["children"]][0], "고친 인사")
        self.assertEqual(saved["lines"][0]["text"], "고친 인사")
        self.assertIn("scenes", index)

    def test_lol_cut_fix_rebuilds_context_fix(self):
        """LoL 고친 컷이 바뀌면 context_fix.json 을 다시 만든다 (영상 안 읽는 계산). 안 바뀌면 그대로."""
        from pipeline import rebundle
        from pipeline.game import context

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            stage(work, "preprocess", {"duration_sec": 30, "range_start_sec": 0})
            stage(work, "roi_ocr", {"runs": []})
            stage(work, "segments", {"transitions": [{"id": 1, "kind": "cut", "start_sec": 10.0, "end_sec": 10.0}],
                                     "segments": [{"id": 1, "start_sec": 0, "end_sec": 10, "transition_in": None},
                                                  {"id": 2, "start_sec": 10, "end_sec": 30, "transition_in": 1}]})
            stages._save_job(root, "lol", {})
            context.run(Path("v.mp4"), root)
            fix_rv = {"cut_fixes": [{"transition_id": None, "start_sec": 20.0, "end_sec": 20.0, "kind": "cut"}]}
            rebundle.run(root, fix_rv, publish=False)
            cuts = lambda: len([c for p in json.loads((root / "analyzer_fix.json").read_text())["segments"] for c in p["children"]])
            after_fix = cuts()
            has_ctx_fix = (work / "context_fix.json").exists()
            with mock.patch.object(context, "run") as again:
                rebundle.run(root, {**fix_rv, "lines": []}, publish=False)  # 컷은 그대로
            rebundle.run(root, {}, publish=False)
            after_clear = cuts()
            gone = not (work / "context_fix.json").exists()
        self.assertEqual((after_fix, has_ctx_fix), (3, True))
        again.assert_not_called()
        self.assertEqual((after_clear, gone), (2, True))


class LolTest(unittest.TestCase):
    def test_context_fix_kept_apart(self):
        """LoL context: context.json 은 원본 컷, 고친 컷은 context_fix.json (analyzer_fix.json 이 씀). 고친 컷이 없으면 지움."""
        from pipeline.game import context

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            stage(work, "preprocess", {"duration_sec": 30, "range_start_sec": 0})
            stage(work, "roi_ocr", {"runs": []})
            stage(work, "segments", {"transitions": [{"id": 1, "kind": "cut", "start_sec": 10.0, "end_sec": 10.0}],
                                     "segments": [{"id": 1, "start_sec": 0, "end_sec": 10, "transition_in": None},
                                                  {"id": 2, "start_sec": 10, "end_sec": 30, "transition_in": 1}]})
            review.save(root, {"cut_fixes": [{"transition_id": None, "start_sec": 20.0, "end_sec": 20.0, "kind": "cut"}]})
            context.run(Path("v.mp4"), root)
            seg = lambda name: len(json.loads((work / f"{name}.json").read_text())["result"]["segments"])
            counts = (seg("context"), seg("context_fix"))
            fix_cuts = len([c for p in game_bundle.build(root)["segments"] for c in p["children"]])
            orig_cuts = len([c for p in game_bundle.build(root, dict(review.EMPTY))["segments"] for c in p["children"]])
            review.save(root, {})
            context.run(Path("v.mp4"), root)
            gone = not (work / "context_fix.json").exists()
        self.assertEqual(counts, (2, 3))
        self.assertEqual((orig_cuts, fix_cuts), (2, 3))
        self.assertTrue(gone)

    def test_lines_reviewed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            stage(work, "preprocess", {"duration_sec": 20, "range_start_sec": 0})
            stage(work, "asr", {"lines": ASR})
            review.save(root, {"lines": [{"line_id": 1, "asr_text": "안녕", "text": "럼블"},
                                         {"line_id": 3, "asr_text": "잘가", "removed": True}],
                               "added": [{"added_id": 2, "start_sec": 9.0, "end_sec": 10.0, "text": "추가"}]})
            d = game_bundle.build(root)
            orig = game_bundle.build(root, dict(review.EMPTY))
        self.assertEqual([ln["text"] for p in orig["segments"] for c in p["children"] for ln in c["fields"]["lines"]],
                         ["안녕", "반가워", "잘가"])  # 원본은 ASR 그대로
        self.assertNotIn("review", orig["header"])
        lines = [ln for p in d["segments"] for c in p["children"] for ln in c["fields"]["lines"]]
        self.assertEqual([(x["id"], x["text"]) for x in lines], [(1, "럼블"), (2, "반가워"), (-2, "추가")])  # 추가한 대사 id 는 음수
        self.assertEqual(lines[0]["asr"]["text"], "안녕")
        self.assertEqual(lines[2]["source"], "human")
        self.assertEqual(d["header"]["review"]["removed_lines"][0]["id"], 3)


class PipelineTest(unittest.TestCase):
    def test_review_saved_once_not_in_job(self):
        rv = {"cut_fixes": [], "lines": [{"line_id": 1, "asr_text": "안녕", "text": "고침"}], "added": []}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(stages, "run_stage", return_value=None), \
             mock.patch.object(stages, "write_bundle", return_value=Path(tmp) / "x"):
            stages.run_pipeline(Path(tmp) / "ep1.mp4", tmp, stages=["preprocess"], genre="drama",
                                context={"tmdb_query": None, "episode": 1, "review": rv})
            work = Path(tmp) / "ep1" / "work"
            saved = json.loads((work / "review.json").read_text())
            job = json.loads((work / "job.json").read_text())
            stages.run_pipeline(Path(tmp) / "ep1.mp4", tmp, stages=["preprocess"], genre="drama",
                                context={"tmdb_query": None, "episode": 1, "review": None})  # null → 지난번 그대로
            again = json.loads((work / "review.json").read_text())
        self.assertEqual(saved["lines"], rv["lines"])
        self.assertNotIn("review", job["context"])
        self.assertEqual(again, saved)


if __name__ == "__main__":
    unittest.main()
