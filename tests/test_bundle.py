"""analyzer.json 시간순 트리 (pipeline/game/bundle.py)."""

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.game import bundle


def stage(work, name, result):
    (work / f"{name}.json").write_text(json.dumps({"stage": name, "result": result}, ensure_ascii=False), encoding="utf-8")


class BundleTest(unittest.TestCase):
    def test_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            stage(work, "preprocess", {"duration_sec": 100, "range_start_sec": 0})
            stage(work, "header", {"match": {"league": "LCK"}})
            stage(work, "context", {
                "game": {"start_sec": 20, "end_sec": 90},
                "clock": [{"start_sec": 20, "end_sec": 60, "game_start_sec": 0}],
                "segments": [{"id": 1, "start_sec": 0, "end_sec": 20, "kind": "draft"},
                             {"id": 2, "start_sec": 20, "end_sec": 50, "kind": "live", "transition_in": "cut", "game_time": ["00:00", "00:30"]},
                             {"id": 3, "start_sec": 50.5, "end_sec": 70, "kind": "replay", "transition_in": "wipe"},
                             {"id": 4, "start_sec": 95, "end_sec": 100, "kind": "countdown"}],
                "events": [{"id": 1, "t": 30, "type": "kill", "team": "red", "source": ["opgg kill 00:10"],
                            "position": {"x": 7400, "y": 7400}},
                           {"id": 2, "t": 50.2, "type": "tower", "team": "blue"}],
                "signals": {"step_sec": 1.0, "start_sec": 0.0, "gold_diff": [None] * 40 + [500.0] * 61}})
            stage(work, "asr", {"lines": [{"id": 1, "start_sec": 25, "end_sec": 27, "text": "럼블", "raw": "런블", "fixes": [{}]}]})
            stage(work, "timeline", {"source": "opgg", "sync": {"checked": 1, "matched": 1, "lag_median_sec": 1.5}})
            stage(work, "opgg_timeline", {"kills": [{"t": 10.0, "side": "red"}, {"t": 70.0, "side": "red"}],
                                           "gold": {"blue": [[0.0, 2500], [60.0, 3700]], "red": [[0.0, 2500], [60.0, 3100]]}})
            d = bundle.build(root)
        self.assertEqual([(p["fields"]["kind"], len(p["children"])) for p in d["segments"]],
                         [("draft", 1), ("game", 2), ("countdown", 1)])
        live, replay = d["segments"][1]["children"]
        self.assertEqual([e["id"] for e in live["fields"]["events"]], [1, 2])  # 전환 구간(50~50.5)의 타워는 앞 컷
        self.assertEqual(live["fields"]["events"][0]["area"], "mid_lane")
        self.assertEqual(live["fields"]["lines"], [{"id": 1, "from_sec": 25, "to_sec": 27, "text": "럼블", "language": None, "raw": "런블", "fixes": [{}]}])
        # 컷 끝 50초 = 경기 30초: op.gg 킬 누적(경기 10초 1개), 골드는 화면 값 먼저
        self.assertEqual(live["fields"]["state"], {"kills": {"blue": 0, "red": 1}, "gold_diff": 500.0, "gold_source": "screen"})
        # 첫 컷 끝 20초: 화면 골드 없음 → op.gg 보간. 경기 0초 전이라 op.gg 범위 밖 → None
        self.assertEqual(d["segments"][0]["children"][0]["fields"]["state"]["gold_source"], "opgg")
        self.assertNotIn("reference", live["fields"])
        self.assertEqual((d["header"]["event_source"], d["header"]["sync"]["matched"]), ("opgg", 1))
        self.assertNotIn("reference_outside", d)
        self.assertNotIn("ocr", live["fields"])
        self.assertEqual(live["fields"]["signals"]["gold_diff"][-1], 500.0)
        self.assertEqual(d["header"]["context"], {"match": {"league": "LCK"}})
        self.assertNotIn("run_log", d)
        self.assertEqual(d["schema_version"], "2.3.0")
        h = d["header"]  # api 가 analyzer.json 만 읽으므로 넣는 것
        self.assertEqual(h["stages"], [{"stage": s, "elapsed_sec": None} for s in ("header", "preprocess", "asr", "timeline", "context")])
        self.assertEqual((h["transitions"], h["screen"], h["shorts"], h["timeline_events"]), ([], {}, {}, []))

    def test_api_parts_and_segments_fallback(self):
        """context 가 없으면 segments 단계 구간이 컷. 화면 OCR · 숏폼 · timeline 이벤트 · 단계 시간을 헤더에 넣는다."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            stage(work, "preprocess", {"duration_sec": 30, "range_start_sec": 0})
            stage(work, "segments", {
                "transitions": [{"id": 1, "start_sec": 10, "end_sec": 10.5, "kind": "wipe", "black": False, "extra": 1}],
                "segments": [{"id": 1, "start_sec": 0, "end_sec": 10, "transition_in": None, "transition_out": 1, "kind": "live",
                              "game_start": "01:00", "game_end": "01:10"},
                             {"id": 2, "start_sec": 10.5, "end_sec": 30, "transition_in": 1, "kind": "replay"}]})
            stage(work, "roi_ocr", {"layout": "x.json", "sample_fps": 2.0, "runs": [{"tag": "gold"}], "frames": 9})
            stage(work, "shorts", {"clips": [{"event_id": 1}], "candidates": [], "scenes": [1]})
            stage(work, "timeline", {"events": [{"id": 1, "t": 5}]})
            (work / "run_log.json").write_text(json.dumps([{"stage": "segments", "elapsed_sec": 3.5}]))
            d = bundle.build(root)
        h = d["header"]
        self.assertEqual(h["stages"], [{"stage": "preprocess", "elapsed_sec": None}, {"stage": "segments", "elapsed_sec": 3.5},
                                       {"stage": "roi_ocr", "elapsed_sec": None}, {"stage": "timeline", "elapsed_sec": None},
                                       {"stage": "shorts", "elapsed_sec": None}])
        self.assertEqual(h["transitions"], [{"id": 1, "start_sec": 10, "end_sec": 10.5, "kind": "wipe", "black": False,
                                             "before": {"start_sec": 0, "end_sec": 10, "kind": "live", "game_start": "01:00", "game_end": "01:10"},
                                             "after": {"start_sec": 10.5, "end_sec": 30, "kind": "replay", "game_start": None, "game_end": None}}])
        self.assertEqual(h["screen"], {"layout": "x.json", "sample_fps": 2.0, "runs": [{"tag": "gold"}]})
        self.assertEqual(h["shorts"], {"clips": [{"event_id": 1}], "candidates": []})
        self.assertEqual(h["timeline_events"], [{"id": 1, "t": 5}])
        cuts = [c for p in d["segments"] for c in p["children"]]
        self.assertEqual([(c["fields"]["from_sec"], c["fields"]["kind"], c["fields"]["transition_in"], c["fields"]["game_time"])
                          for c in cuts], [(0, "live", None, ["01:00", "01:10"]), (10.5, "replay", "wipe", None)])


class FailedStageTest(unittest.TestCase):
    def test_error_result_is_failed_not_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "v"
            work = root / "work"
            work.mkdir(parents=True)
            stage(work, "preprocess", {"duration_sec": 30})
            stage(work, "header", {"error": "ConnectError: op.gg"})
            h = bundle.build(root)["header"]
        self.assertEqual([x["stage"] for x in h["stages"]], ["preprocess"])  # 실패한 header 는 완료가 아님
        self.assertEqual(h["stages_failed"], [{"stage": "header", "error": "ConnectError: op.gg"}])

    def test_bundle_written_when_a_stage_fails(self):
        """중간 단계가 실패해도 앞에서 끝난 단계는 analyzer.json 에 들어간다 (api 는 analyzer.json 만 읽음)."""
        from unittest import mock
        from pipeline import stages as st

        def fake(name, video, work_dir, params, genre):
            if name == "segments":
                raise RuntimeError("TransNetV2 실패")
            (Path(work_dir) / "work").mkdir(parents=True, exist_ok=True)
            stage(Path(work_dir) / "work", name, {"duration_sec": 30})
            return Path(work_dir) / "work" / f"{name}.json"

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(st, "run_stage", side_effect=fake), \
                mock.patch("pipeline.store.enabled", return_value=False):  # 진짜 MinIO 에 올리지 않게
            with self.assertRaises(RuntimeError):
                st.run_pipeline(Path(tmp) / "g.mp4", out_root=tmp, stages=["preprocess", "segments"])
            d = json.loads((Path(tmp) / "g" / "analyzer.json").read_text())
        self.assertEqual([x["stage"] for x in d["header"]["stages"]], ["preprocess"])

    def test_stage_error_not_hidden_by_publish_error(self):
        """단계가 실패한 뒤 묶기·올리기가 또 실패해도 작업의 실패 이유는 단계 에러 (코드 리뷰 12-04)."""
        from unittest import mock
        from pipeline import stages as st

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(st, "run_stage", side_effect=RuntimeError("TransNetV2 실패")), \
                mock.patch("pipeline.store.enabled", return_value=True), \
                mock.patch("pipeline.store.publish", side_effect=ConnectionError("minio 꺼짐")), \
                self.assertLogs(st.log, "ERROR") as logs:
            with self.assertRaisesRegex(RuntimeError, "TransNetV2"):
                st.run_pipeline(Path(tmp) / "g.mp4", out_root=tmp, stages=["preprocess"])
        self.assertTrue(any("[preprocess] 실패" in m for m in logs.output))  # 이유가 job.log 에 먼저 남음
        # 단계가 성공했으면 올리기 실패가 작업 실패
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(st, "run_stage", return_value=None), \
                mock.patch("pipeline.store.enabled", return_value=True), \
                mock.patch("pipeline.store.publish", side_effect=ConnectionError("minio 꺼짐")):
            with self.assertRaises(ConnectionError):
                st.run_pipeline(Path(tmp) / "g.mp4", out_root=tmp, stages=["preprocess"])


class GoldTest(unittest.TestCase):
    def test_opgg_gold_interpolated_when_no_screen(self):
        ref = {"gold": {"blue": [[0.0, 2500], [60.0, 3700]], "red": [[0.0, 2500], [60.0, 3100]]}}
        clock = [{"start_sec": 20, "end_sec": 60, "game_start_sec": 0}]
        st = bundle._state([], ref, clock, {"gold_diff": [], "start_sec": 0.0, "step_sec": 1.0}, 70.0)  # 리플레이: 경기 50초
        self.assertEqual((st["gold_diff"], st["gold_source"]), (500, "opgg"))
