"""드라마 analyzer.json (pipeline/drama/bundle.py) 과 장르별 묶음 고르기 (stages.write_bundle)."""

import json
import tempfile
import unittest
from pathlib import Path

from pipeline.drama import bundle
from pipeline.stages import _save_job, write_bundle


def stage(work, name, result):
    (work / f"{name}.json").write_text(json.dumps({"stage": name, "result": result}, ensure_ascii=False), encoding="utf-8")


META = {"show": {"tmdb_id": 9, "name": "작품", "episode": 1},
        "cast": [{"tmdb_person_id": 10, "actor": "배우1", "role": "주인공", "order": 0, "photo_url": "x"}]}


def make(root: Path):
    work = root / "work"
    work.mkdir(parents=True)
    stage(work, "preprocess", {"duration_sec": 30, "range_start_sec": 0})
    stage(work, "segments", {
        "transitions": [{"id": 1, "kind": "cut"}, {"id": 2, "kind": "dissolve"}],
        "segments": [{"id": 1, "start_sec": 0, "end_sec": 10, "transition_in": None},
                     {"id": 2, "start_sec": 10, "end_sec": 19.5, "transition_in": 1},
                     {"id": 3, "start_sec": 20, "end_sec": 30, "transition_in": 2}]})
    stage(work, "asr", {"lines": [
        {"id": 1, "start_sec": 2, "end_sec": 4, "text": "안녕", "language": "ko", "raw": None, "fixes": []},
        {"id": 2, "start_sec": 19.7, "end_sec": 21, "text": "こんにちは", "language": "ja"}]})  # 전환 구간 → 앞 장면
    stage(work, "characters", {"faces": [
        {"id": "F1", "tmdb_person_id": None, "score": 0.1, "scene_count": 3, "segment_ids": [1, 2, 3]},  # 단역
        {"id": "F2", "tmdb_person_id": 10, "score": 0.6, "scene_count": 2, "segment_ids": [1, 3],
         "best_time_sec": 5.0, "thumb_url": "data:x", "count": 9}]})


class DramaBundleTest(unittest.TestCase):
    def test_header_and_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            d = bundle.build(root, META)
            files = bundle.files(root, META)
        self.assertEqual(d["schema_version"], "3.6.0")
        h = d["header"]
        self.assertEqual(list(h), ["video", "show", "segment_types"])  # 영상 · 작품 기본 정보 · 필드 설명서만 (검수 집계는 analyzer_fix.json 에만)
        self.assertEqual(h["video"], {"id": "ep1", "genre": "drama", "range": {"from_sec": 0, "to_sec": 30}})
        self.assertEqual(h["show"], {"tmdb_id": 9, "name": "작품", "episode": 1, "episode_title": None})
        self.assertEqual(set(h["segment_types"]), {"cut", "line"})
        cuts = d["segments"]
        self.assertEqual([c["id"] for c in cuts], ["cut-001", "cut-002", "cut-003"])
        self.assertEqual([c["fields"]["transition_in"] for c in cuts],
                         [None, {"id": "tr-001", "kind": "cut", "black": False, "source": "auto"},
                          {"id": "tr-002", "kind": "dissolve", "black": False, "source": "auto"}])
        hero = {"id": "char-10", "name": "주인공"}  # 마지막에 id 옆에 배역 이름
        self.assertEqual([c["fields"]["characters"] for c in cuts], [[hero], [], [hero]])
        self.assertEqual([c["fields"]["vision"] for c in cuts], [None, None, None])
        self.assertEqual([[ln["id"] for ln in c["children"]] for c in cuts], [["line-001"], ["line-002"], []])  # 전환 구간 → 앞 장면
        ln = cuts[1]["children"][0]
        self.assertEqual(ln["type"], "line")
        self.assertEqual(ln["fields"], {"from_sec": 19.7, "to_sec": 21, "language": "ja", "text": "こんにちは",
                                        "subtitle": None, "speaker": None, "on_screen": [], "voice_group": None})
        # 옆 파일: 출연진 · 얼굴 · 원래 전환 · 추천 장면 · 단계 상태
        self.assertEqual(set(files), {"analyzer.json", "analyzer_fix.json", "show.json", "faces.json", "cuts.json", "highlights.json", "run.json"})
        fix = files["analyzer_fix.json"]  # 검수가 없어도 적용본은 늘 만든다 (원본과 같은 내용, 12-06)
        self.assertEqual({k: v for k, v in fix.items() if k != "created_at"}, {k: v for k, v in files["analyzer.json"].items() if k != "created_at"})
        self.assertEqual(files["show.json"]["cast"], [{"tmdb_person_id": 10, "actor": "배우1", "role": "주인공", "order": 0, "photo_url": "x"}])
        self.assertEqual(files["faces.json"]["faces"], [{"id": "char-10", "tmdb_person_id": 10, "score": 0.6, "scene_count": 2,
                                                         "thumb_url": "data:x", "samples": []}])  # 못 맞춘 F1 은 빠짐
        self.assertEqual([t["id"] for t in files["cuts.json"]["transitions"]], ["tr-001", "tr-002"])
        self.assertEqual(files["highlights.json"], {"highlights": []})
        self.assertEqual(files["run.json"]["stages"], [{"stage": s, "status": "done", "elapsed_sec": None, "error": None}
                                                       for s in ("preprocess", "segments", "asr", "characters")])

    def test_cut_fixes(self):
        """사람이 고친 컷: 장면은 고친 컷으로, cuts.json 은 원래 전환, 인물은 얼굴 시각으로. review.json 이 없는 예전 결과는 지난 highlights 설정도 읽는다."""
        fixes = [{"transition_id": 1, "orig_start_sec": 10.0, "orig_kind": "cut", "removed": True},
                 {"transition_id": None, "start_sec": 25.0, "end_sec": 25.0, "kind": "cut"}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            work = root / "work"
            stage(work, "segments", {
                "transitions": [{"id": 1, "kind": "cut", "start_sec": 10.0, "end_sec": 10.0},
                                {"id": 2, "kind": "dissolve", "start_sec": 19.5, "end_sec": 20.0}],
                "segments": [{"id": 1, "start_sec": 0, "end_sec": 10, "transition_in": None, "transition_out": 1},
                             {"id": 2, "start_sec": 10, "end_sec": 19.5, "transition_in": 1, "transition_out": 2},
                             {"id": 3, "start_sec": 20, "end_sec": 30, "transition_in": 2, "transition_out": None}]})
            chars = json.loads((work / "characters.json").read_text(encoding="utf-8"))
            chars["result"]["faces"][1]["times"] = [5.0, 27.0]
            (work / "characters.json").write_text(json.dumps(chars), encoding="utf-8")
            d = bundle.build(root, META, review={"cut_fixes": fixes})
            (work / "highlights.json").write_text(json.dumps({"stage": "highlights", "params": {"cut_fixes": fixes},
                                                              "result": {"candidates": [], "error": "LLM 없음"}}), encoding="utf-8")
            again = bundle.build(root, META)  # review.json 이 없는 예전 결과는 지난 highlights 설정의 cut_fixes
            plain = bundle.build(root, META, review={"cut_fixes": []})
            original = bundle.files(root, META)["cuts.json"]["transitions"]
        cuts = d["segments"]
        self.assertEqual([(c["fields"]["from_sec"], c["fields"]["to_sec"]) for c in cuts], [(0, 19.5), (20.0, 25.0), (25.0, 30)])
        self.assertEqual([(c["fields"]["transition_in"] or {}).get("id") for c in cuts], [None, "tr-002", None])  # 추가한 전환은 id 없음
        self.assertEqual([(c["fields"]["transition_in"] or {}).get("source") for c in cuts], [None, "auto", "human"])
        self.assertEqual([[x["id"] for x in c["fields"]["characters"]] for c in cuts], [["char-10"], [], ["char-10"]])
        self.assertEqual([t["id"] for t in original], ["tr-001", "tr-002"])  # 컷 검수는 원래 전환
        self.assertEqual(again["segments"], d["segments"])
        self.assertEqual(len(plain["segments"]), 3)
        self.assertEqual(plain["segments"][1]["fields"]["from_sec"], 10)

    def test_on_screen_from_face_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            chars = json.loads((root / "work" / "characters.json").read_text())
            chars["result"]["faces"][1]["times"] = [3.0, 25.0]  # 얼굴 등장 시각이 있으면 대사 시간과 겹치는 인물
            (root / "work" / "characters.json").write_text(json.dumps(chars))
            d = bundle.build(root, META)
        f1 = d["segments"][0]["children"][0]["fields"]  # 2~4초 대사 (앞뒤 0.5초 넓혀 1.5~4.5초): 3초에 char-10 혼자
        self.assertEqual((f1["on_screen"], f1["speaker"]), ([{"id": "char-10", "name": "주인공"}],
                                                            {"id": "char-10", "name": "주인공", "source": "face", "score": 0.33}))  # 검사 3번 중 1번 보임
        f2 = d["segments"][1]["children"][0]["fields"]
        self.assertEqual((f2["on_screen"], f2["speaker"]), ([], None))

    def test_no_speaker_when_extra_or_two_people_on_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            path = root / "work" / "characters.json"
            chars = json.loads(path.read_text())
            faces = chars["result"]["faces"]
            faces[1]["times"] = [3.0, 20.0]
            faces[0]["times"] = [3.0]  # 단역(못 맞춘 얼굴)도 같이 보임 → 말한 사람을 정하지 않음
            faces.append({"id": "F3", "tmdb_person_id": 30, "score": 0.5, "scene_count": 1, "segment_ids": [2], "times": [20.0]})
            path.write_text(json.dumps(chars))
            d = bundle.build(root, META)
        f1 = d["segments"][0]["children"][0]["fields"]
        self.assertEqual(([x["id"] for x in f1["on_screen"]], f1["speaker"]), (["char-10"], None))  # 단역은 on_screen 에 안 넣음
        f2 = d["segments"][1]["children"][0]["fields"]
        self.assertEqual((f2["on_screen"], f2["speaker"]), ([{"id": "char-10", "name": "주인공"}, {"id": "char-30", "name": None}], None))  # 출연진에 없으면 이름 null  # 두 사람


    def test_no_meta_no_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            (root / "work").mkdir(parents=True)
            stage(root / "work", "preprocess", {"duration_sec": 30})
            d = bundle.build(root)
        self.assertEqual(d["header"]["show"], {"tmdb_id": None, "name": None, "episode": None, "episode_title": None})
        self.assertEqual(len(d["segments"]), 1)  # 장면 나누기 전이면 영상 전체 한 장면


class WriteBundleTest(unittest.TestCase):
    def test_header_from_drama_header_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep1"
            make(root)
            stage(root / "work", "header", {"show": {"query": "작품", "episode": 1, "tmdb_id": 9, "name": "작품"},
                                            "cast": META["cast"]})
            _save_job(root, "drama", {"tmdb_query": "작품", "episode": 1})
            write_bundle(root)  # 장르는 work/job.json, 작품·출연진은 work/header.json
            d = json.loads((root / "analyzer.json").read_text())
            show = json.loads((root / "show.json").read_text())
            faces = json.loads((root / "faces.json").read_text())
        h = d["header"]
        self.assertEqual((h["video"]["genre"], h["show"]["name"]), ("drama", "작품"))
        self.assertEqual(show["show"], {"tmdb_id": 9, "name": "작품", "episode": 1, "query": "작품"})
        self.assertEqual(show["cast"][0]["actor"], "배우1")
        self.assertEqual(faces["faces"][0]["id"], "char-10")

    def test_default_is_lol(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "g1"
            (root / "work").mkdir(parents=True)
            stage(root / "work", "preprocess", {"duration_sec": 30})
            write_bundle(root)
            d = json.loads((root / "analyzer.json").read_text())
        self.assertEqual(d["header"]["genre"], "lol")


if __name__ == "__main__":
    unittest.main()
