"""결과 올리기 (pipeline/store.py): 분석 한 번(실행, 4자리 해시)마다 raw/<영상>/<실행>/ 에 파일마다, 최종 analyzer.json 은 장르별 위치/<영상>/<실행>/. 진짜 S3 는 안 부른다."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import genres, store


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def head_bucket(self, Bucket):
        return {}

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        self.objects[key] = Path(path).read_bytes()

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body

    def get_paginator(self, name):
        fake = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in fake.objects if k.startswith(Prefix)]}
        return P()

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    def get_object(self, Bucket, Key):
        self.head_object(Bucket, Key)
        import io
        return {"Body": io.BytesIO(self.objects[Key])}

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[Key] = self.objects[CopySource["Key"]]

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)


def write(root: Path, name: str, files: dict) -> Path:
    d = root / name
    for rel, data in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode())
    return d


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        self.patch = mock.patch.object(store, "client", return_value=self.s3)
        self.patch.start()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_drama_keys(self):
        d = write(Path(self.tmp.name), "ep1", {
            "analyzer.json": {"header": {"show": {"name": "100일의 거짓말", "episode": 1}}},
            "faces.json": {"faces": []}, "show.json": {}, "notes.json": {},
            "work/asr.json": {}, "work/job.log": b"log", "work/audio.wav": b"big",
            "faces/F1/5.0.jpg": b"jpg"})
        m = store.publish(d, "drama")
        run = m["run"]
        self.assertRegex(run, r"^[0-9a-f]{4}$")  # 실행 하나 = 4자리 해시 폴더
        self.assertEqual(m["bundle_key"], f"drama/100일의-거짓말/ep01/ep1/{run}/analyzer.json")  # <영상>/<실행>/
        self.assertEqual(m["raw_prefix"], f"raw/ep1/{run}/")
        keys = set(self.s3.objects)
        self.assertIn("config/genres.json", keys)  # 결과를 올릴 때 장르 정의도 다시 쓴다
        for k in ("faces.json", "show.json", "work/asr.json", "work/job.log", "faces/F1/5.0.jpg"):
            self.assertIn(f"raw/ep1/{run}/{k}", keys)
        self.assertIn("raw/ep1/manifest.json", keys)  # manifest 는 영상마다 한 곳 (api 가 찾는 곳)
        self.assertNotIn(f"raw/ep1/{run}/work/audio.wav", keys)  # 큰 중간 파일은 안 올림
        self.assertNotIn(f"raw/ep1/{run}/notes.json", keys)      # 장르 옆 파일 목록에 없는 파일
        self.assertNotIn(f"raw/ep1/{run}/analyzer.json", keys)   # analyzer.json 은 장르별 위치에만
        self.assertEqual(json.loads(self.s3.objects["raw/ep1/manifest.json"])["bundle_key"], m["bundle_key"])

    def test_publish_fix_same_run(self):
        """검수만 다시 적용하면 가장 최근 실행 폴더의 analyzer_fix.json 만 바꾼다 (새 실행 폴더 없음, 원본 그대로)."""
        d = write(Path(self.tmp.name), "ep3", {"analyzer.json": {"header": {"show": {"name": "작품", "episode": 3}}},
                                               "analyzer_fix.json": {"v": 1}, "work/review.json": {"lines": []}})
        first = store.publish(d, "drama")
        n_keys = len(self.s3.objects)
        (d / "analyzer_fix.json").write_text(json.dumps({"v": 2}))
        (d / "scene_index.json").write_text(json.dumps({"scenes": []}))
        m = store.publish_fix(d)
        self.assertEqual((m["run"], m["bundle_key"], m["fix_key"]), (first["run"], first["bundle_key"], first["fix_key"]))
        self.assertEqual(json.loads(self.s3.objects[m["fix_key"]]), {"v": 2})
        self.assertIn(first["raw_prefix"] + "scene_index.json", self.s3.objects)
        self.assertEqual(len(m["runs"]), 1)
        self.assertTrue(m["runs"][0]["fixed_at"])
        self.assertEqual(json.loads(self.s3.objects["raw/ep3/manifest.json"])["fixed_at"], m["fixed_at"])
        self.assertEqual(len(self.s3.objects), n_keys + 1)  # scene_index 하나만 새로

    def test_publish_fix_needs_run(self):
        d = write(Path(self.tmp.name), "ep4", {"analyzer_fix.json": {}})
        with self.assertRaises(FileNotFoundError):
            store.publish_fix(d)

    def test_fix_bundle_next_to_original(self):
        """사람 검수 적용본 analyzer_fix.json 은 원본과 같은 실행 폴더에, manifest fix_key. 없으면 fix_key null."""
        d = write(Path(self.tmp.name), "ep2", {"analyzer.json": {"header": {"show": {"name": "작품", "episode": 2}}},
                                               "analyzer_fix.json": {"fixed": True}})
        m = store.publish(d, "drama")
        self.assertEqual(m["fix_key"], m["bundle_key"].replace("analyzer.json", "analyzer_fix.json"))
        self.assertEqual(json.loads(self.s3.objects[m["fix_key"]]), {"fixed": True})
        self.assertEqual(m["runs"][-1]["fix_key"], m["fix_key"])
        (d / "analyzer_fix.json").unlink()
        self.assertIsNone(store.publish(d, "drama")["fix_key"])

    def test_rerun_makes_new_run_folder(self):
        """같은 영상을 다시 분석하면 새 실행 폴더에 쓰고 예전 실행은 그대로, manifest runs 는 시간순 (12-04)."""
        d = write(Path(self.tmp.name), "ep2", {"analyzer.json": {"header": {"show": {"name": "작품", "episode": 2}}, "v": 1},
                                               "cuts.json": {"v": 1}})
        first = store.publish(d, "drama")
        before = dict(self.s3.objects)
        (d / "analyzer.json").write_text(json.dumps({"header": {"show": {"name": "작품", "episode": 2}}, "v": 2}))
        (d / "cuts.json").write_text(json.dumps({"v": 2}))
        second = store.publish(d, "drama")
        self.assertNotEqual(first["run"], second["run"])
        for k, v in before.items():  # 예전 실행의 파일은 하나도 안 바뀜 (manifest · 장르 정의만 다시 씀)
            if k not in ("raw/ep2/manifest.json", "config/genres.json"):
                self.assertEqual(self.s3.objects[k], v, k)
        self.assertEqual(json.loads(self.s3.objects[second["bundle_key"]])["v"], 2)
        self.assertEqual(json.loads(self.s3.objects[second["raw_prefix"] + "cuts.json"])["v"], 2)  # 옆 파일도 그 실행 폴더에
        self.assertEqual([r["run"] for r in second["runs"]], [first["run"], second["run"]])  # 시간순

    def test_run_id_avoids_taken(self):
        from datetime import datetime, timezone

        at = datetime(2026, 12, 4, tzinfo=timezone.utc)
        a = store.run_id("v", at, set())
        self.assertNotEqual(store.run_id("v", at, {a}), a)

    def test_lol_key_and_unsorted(self):
        h = {"context": {"match": {"league": "LCK", "name": "Grand final: GEN vs HLE", "year": 2026, "set": 1}}}
        self.assertEqual(genres.bundle_key("lol", h, "x"), "lol/lck/2026-grand-final-gen-vs-hle/set1/x/analyzer.json")
        # 같은 세트를 다른 영상(영어 해설)으로 돌려도 위치가 다르다
        self.assertNotEqual(genres.bundle_key("lol", h, "final_en"), genres.bundle_key("lol", h, "final_ko"))
        self.assertEqual(genres.bundle_key("lol", {}, "game_1080"), "lol/_unsorted/game_1080/analyzer.json")

    def test_genres_file(self):
        store.publish_genres()
        body = json.loads(self.s3.objects["config/genres.json"])
        self.assertEqual([g["key"] for g in body["genres"]], ["lol", "drama"])

    def test_no_bundle_this_run(self):
        """이번 실행이 analyzer.json 을 못 만들었으면 예전 실행 것을 이번 결과처럼 알리지 않는다 (코드 리뷰 12-04)."""
        m = store.publish(write(Path(self.tmp.name), "g3", {"work/job.log": b"log"}), "lol")
        self.assertIsNone(m["bundle_key"])
        self.assertIn(m["raw_prefix"] + "work/job.log", self.s3.objects)


if __name__ == "__main__":
    unittest.main()
