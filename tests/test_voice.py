"""드라마 voice 단계 (pipeline/drama/voice.py): 런 끝에 한 번에 묶기, 이름표(사람 > 얼굴 표 2표·70% > 모름), analyzer.json. 지문은 가짜."""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from pipeline import review
from pipeline.drama import bundle, voice
from tests.test_drama_bundle import META, stage

A, B, C = np.eye(8)[0], np.eye(8)[1], np.eye(8)[2]  # 세 사람의 목소리


def make(root: Path, lines, faces=None):
    work = root / "work"
    work.mkdir(parents=True)
    (work / "audio.wav").write_bytes(b"")
    stage(work, "preprocess", {"duration_sec": 60, "range_start_sec": 0})
    stage(work, "segments", {"transitions": [], "segments": [{"id": 1, "start_sec": 0, "end_sec": 60, "transition_in": None}]})
    stage(work, "asr", {"lines": [{"id": i, "start_sec": a, "end_sec": b, "text": f"대사{i}", "language": "ko"}
                                  for i, (a, b, _) in enumerate(lines, 1)]})
    stage(work, "characters", {"sample_fps": 1.0, "faces": faces or []})
    voices = {(a, b): v for a, b, v in lines}
    rng = np.random.default_rng(0)
    return lambda a, b: voices[(a, b)] + rng.normal(0, 0.05, 8)


class VoiceTest(unittest.TestCase):
    def test_groups_and_names(self):
        # 가경(A) 4줄 · 사토(B) 4줄 · 스즈키(C) 3줄. 얼굴: 가경은 혼자 보이는 대사 2줄, 사토는 1줄, 스즈키는 없음
        lines = [(0, 2, A), (2, 4, B), (4, 6, A), (6, 8, B), (8, 10, C), (10, 12, C), (12, 14, A), (14, 16, B),
                 (16, 18, C), (18, 20, A), (20, 22, B), (22, 22.5, A)]  # 마지막은 짧은 대사
        faces = [{"id": "F1", "tmdb_person_id": 1, "times": [0.8, 1.2, 4.8, 5.2]},   # 가경: 대사 1·3
                 {"id": "F2", "tmdb_person_id": 2, "times": [2.8, 3.2]}]                # 사토: 대사 2
        meta = {"show": {}, "cast": [{"tmdb_person_id": 1, "actor": "김유정", "role": "이가경"},
                                     {"tmdb_person_id": 2, "actor": "진선규", "role": "사토"}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep"
            emb = make(root, lines, faces)
            stage(root / "work", "header", meta)
            out = json.loads(voice.run(Path("v.mp4"), root, {"threshold": 0.5}, embedder=emb).read_text())["result"]
            d = bundle.build(root)
            # 사람이 스즈키 대사 하나에 이름을 정하면(대사 검수 → work/review.json) 그 묶음 전체에 붙는다 (지문은 다시 뽑지 않음)
            review.save(root, {"lines": [{"line_id": 5, "asr_text": "대사5", "speaker": "char-3"}]})
            again = json.loads(voice.run(Path("v.mp4"), root, {"threshold": 0.5},
                                         embedder=lambda a, b: (_ for _ in ()).throw(AssertionError("다시 뽑음"))).read_text())["result"]
            d2 = bundle.build(root)
        by = {bundle.num(x["line_id"]): x for x in out["lines"]}  # line_id 는 analyzer.json 대사 id (line-001)
        self.assertEqual(len(out["groups"]), 3)                                    # 세 목소리
        self.assertEqual(by[1]["speaker"], "char-1")                               # 가경: 얼굴 2표 → 이름
        self.assertIsNone(by[2]["speaker"])                                        # 사토: 얼굴 1표뿐 → 모름 (2표 이상만)
        self.assertIsNone(by[5]["speaker"])                                        # 스즈키: 증거 없음 → 모름 (빌려 오지 않음)
        self.assertEqual(by[12]["group"], by[1]["group"])                          # 짧은 대사는 나중에 가까운 묶음에
        lines_d = [ln["fields"] for c in d["segments"] for ln in c["children"]]
        self.assertEqual((lines_d[6]["speaker"]["id"], lines_d[6]["speaker"]["source"]), ("char-1", "voice"))  # 얼굴 없던 가경 대사도
        self.assertEqual(lines_d[1]["speaker"]["source"], "face")                  # 묶음 이름이 없으면 얼굴 방식 그대로
        self.assertEqual(lines_d[0]["voice_group"], f"voice-{by[1]['group']:02d}")  # 목소리 묶음 id
        self.assertNotIn("voice", d["header"])                                     # 묶음 요약은 analyzer.json 에 없음 (대사의 voice_group)
        by2 = {bundle.num(x["line_id"]): x for x in again["lines"]}
        self.assertEqual((by2[9]["speaker"], by2[9]["source"]), ("char-3", "human"))  # 같은 묶음의 다른 줄도 (스즈키 9번)
        lines_d2 = [ln["fields"] for c in d2["segments"] for ln in c["children"]]
        self.assertEqual((lines_d2[4]["speaker"]["id"], lines_d2[4]["speaker"]["source"]), ("char-3", "human"))

    def test_no_token_keeps_going(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ep"
            make(root, [(0, 2, A)])
            def broken(a, b):
                raise RuntimeError("HF_TOKEN 이 없습니다")
            out = json.loads(voice.run(Path("v.mp4"), root, embedder=broken).read_text())["result"]
        self.assertIn("HF_TOKEN", out["error"])


if __name__ == "__main__":
    unittest.main()
