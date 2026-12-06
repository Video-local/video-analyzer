"""HTTP 서버 스모크 테스트. 분석 단계는 돌리지 않는다 (CI 에 torch 등을 설치하지 않음)."""

import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from pipeline.stages import IMPLEMENTED, STAGES


class AppTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_genres_export(self):
        """장르 정의 한 곳(pipeline/genres.py) → MinIO config/genres.json (export). api·ui 는 이것만 읽는다."""
        from pipeline import genres

        body = genres.export()
        g = {x["key"]: x for x in body["genres"]}
        self.assertEqual(list(g), ["lol", "drama"])
        self.assertEqual(g["lol"]["stages"], ["header", "preprocess", "segments", "roi_ocr", "asr", "timeline", "context", "shorts"])
        self.assertEqual(g["drama"]["stages"], ["header", "preprocess", "segments", "asr", "subtitles", "characters", "voice", "vlm", "highlights"])
        self.assertEqual(g["drama"]["stage_info"]["header"]["label"], "작품·출연진")  # 장르가 바꾼 이름
        self.assertEqual(g["lol"]["stage_info"]["header"]["label"], "경기 정보")
        self.assertEqual([f["name"] for f in g["drama"]["form"]["fields"]], ["tmdb_query", "episode"])
        self.assertEqual((g["lol"]["apply_stages"], g["drama"]["apply_stages"]), (["context", "shorts"], ["vlm", "highlights"]))
        self.assertEqual((body["default"], body["default_upload"]), ("lol", "drama"))

    def test_job_exit_reason(self):
        """신호로 죽은 작업은 로그 끝 대신 그 사실을 (SIGKILL = 대개 메모리 부족, 12-04)."""
        import signal
        from types import SimpleNamespace
        from api.jobs import views as jv

        job = SimpleNamespace(current_stage="voice", log_path=Path("/nonexistent/job.log"))
        self.assertIn("메모리 부족", jv._exit_reason(job, -signal.SIGKILL))
        self.assertIn("voice 단계", jv._exit_reason(job, -signal.SIGKILL))
        self.assertIn("SIGSEGV", jv._exit_reason(job, -signal.SIGSEGV))
        self.assertEqual(jv._exit_reason(job, 1), "종료 코드 1 (voice 단계)")

    def test_job_context_goes_by_file(self):
        """검수가 큰 회차도 시작한다: context 는 명령 인자가 아니라 work/job_context.json 으로 넘기고 CLI 가 @경로 로 읽는다."""
        import json
        import tempfile
        from unittest import mock
        from api.jobs import views as jv
        from pipeline.__main__ import load_context

        lines = [{"line_id": i, "asr_text": "가" * 100, "text": "나" * 100, "speaker": "char-1"} for i in range(1000)]
        body = {"job_id": "big", "video": "ep.mp4", "stages": ["highlights"], "genre": "drama",
                "context": {"tmdb_query": None, "episode": 1, "review": {"lines": lines}}}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(jv, "OUTPUTS", Path(tmp)), \
             mock.patch.object(jv, "video_path", return_value=Path(tmp) / "ep.mp4"), \
             mock.patch.object(jv.subprocess, "Popen") as popen, mock.patch.dict(jv.JOBS, clear=True):
            popen.return_value.poll.return_value = None
            r = self.client.post("/jobs", json=body)
            cmd = popen.call_args.args[0]
            arg = cmd[cmd.index("--context") + 1]
            ctx = load_context(arg)
        self.assertLess(r.status_code, 300)
        self.assertTrue(arg.startswith("@") and len(arg) < 300)
        self.assertEqual(len(ctx["review"]["lines"]), 1000)
        self.assertEqual(load_context('{"episode": 2}'), {"episode": 2})

    def test_bundles(self):
        """POST /bundles: 단계 없이 검수만 다시 적용 (pipeline/rebundle). 없는 폴더 404 · 그 영상 분석 중 409."""
        import tempfile
        from types import SimpleNamespace
        from unittest import mock
        from api.bundles import views as bv
        from api.jobs import views as jv
        from pipeline import rebundle

        rv = {"cut_fixes": [], "lines": [{"line_id": 1, "asr_text": "a", "text": "b"}], "added": []}
        out = {"work_name": "ep1", "genre": "drama", "fix_key": "drama/x/ep1/ab12/analyzer_fix.json", "scene_index": True}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bv, "OUTPUTS", Path(tmp)), \
             mock.patch.dict(jv.JOBS, clear=True), mock.patch.object(rebundle, "run", return_value=out) as run:
            (Path(tmp) / "ep1").mkdir()
            missing = self.client.post("/bundles", json={"work_name": "nope", "review": rv})
            escape = self.client.post("/bundles", json={"work_name": "../ep1", "review": rv})
            ok = self.client.post("/bundles", json={"work_name": "ep1", "review": rv})
            jv.JOBS["j"] = SimpleNamespace(spec=SimpleNamespace(video="ep1.mp4"), proc=SimpleNamespace(poll=lambda: None))
            busy = self.client.post("/bundles", json={"work_name": "ep1", "review": rv})
        self.assertEqual((missing.status_code, escape.status_code, ok.status_code, busy.status_code), (404, 404, 200, 409))
        self.assertEqual(ok.json(), out)
        self.assertEqual(run.call_args.args[1]["lines"][0]["text"], "b")
        self.assertEqual(bv.BUSY, set())  # 끝나면 비운다

    def test_job_waits_for_bundle(self):
        """적용본을 만드는 중인 영상(구간 폴더 포함)은 분석을 시작하지 않는다 (409, 같은 폴더에 동시에 쓰지 않게)."""
        import tempfile
        from unittest import mock
        from api.bundles import views as bv
        from api.jobs import views as jv

        body = {"job_id": "j2", "video": "ep1.mp4", "stages": ["asr"], "genre": "drama", "context": {"episode": 1}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(jv, "video_path", return_value=Path(tmp) / "ep1.mp4"), \
             mock.patch.dict(jv.JOBS, clear=True), mock.patch.object(bv, "BUSY", {"ep1_900-1500s"}), \
             mock.patch.object(jv.subprocess, "Popen") as popen:
            r = self.client.post("/jobs", json=body)
        self.assertEqual(r.status_code, 409)
        popen.assert_not_called()

    def test_health(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["stages"], list(STAGES))
        self.assertEqual(res.json()["implemented"], list(IMPLEMENTED))

    def test_openapi(self):
        """analyzer 는 작업 접수·조회만 한다 (원본 목록·재생, 장르 정의, 요청 글 해석은 12-04 api 로 옮김)."""
        paths = self.client.get("/openapi.json").json()["paths"]
        for path in ("/jobs", "/shorts"):
            self.assertTrue(any(p.startswith(path) for p in paths), path)
        for path in ("/videos", "/genres", "/shorts/query"):
            self.assertFalse(any(p.startswith(path) for p in paths), path)


if __name__ == "__main__":
    unittest.main()
