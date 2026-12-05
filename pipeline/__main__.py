"""로컬 실행 (컨테이너 안). run_pipeline() 을 감싼 CLI.

docker run --rm -v "$PWD":/app -v ~/vod-data:/data video-analyzer python -m pipeline /data/game.mp4 --until roi_ocr
docker run --rm -v "$PWD":/app -v ~/vod-data:/data video-analyzer python -m pipeline /data/game.mp4 --only preprocess,asr
docker run --rm --env-file .env -v "$PWD":/app -v ~/vod-data:/data video-analyzer python -m pipeline /data/game.mp4 \
    --only header --context '{"match": 32655, "set": 1}'
python -m pipeline /data/ep1.mp4 --genre drama --context '{"tmdb_query": "100일의 거짓말", "episode": 1}'
--genre 를 안 주면 그 영상 결과 폴더에 저장된 장르·context(work/job.json)를 쓰고, 없으면 lol.
사람 검수는 --context 의 review 로 (큰 것은 --context @파일.json). 안 주면 work/review.json 그대로.
"""

import argparse
import json
import logging
from pathlib import Path

from pipeline.genres import GENRES
from pipeline.stages import STAGES, run_pipeline


def main():
    """파이프라인 CLI 진입점.

    --only 로 고른 단계만, 또는 --from 부터 --until 까지 실행한다. 미구현 단계는 건너뛴다.
    결과는 <work-dir>/<영상 파일명>/ 아래에 저장된다.

    예: python -m pipeline /data/game.mp4 --from segments --until roi_ocr
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("--work-dir", type=Path, default=Path("outputs"))
    parser.add_argument("--from", dest="start", choices=STAGES)
    parser.add_argument("--until", choices=STAGES)
    parser.add_argument("--only", help="쉼표로 구분한 단계 목록 (예: preprocess,asr)")
    parser.add_argument("--start-sec", type=float, help="이 초부터 분석 (예: 900). 결과 시각은 원본 기준")
    parser.add_argument("--max-sec", type=float, help="몇 초만 분석 (예: 300). 결과는 <영상명>_<시작>-<끝>s/ 에 따로")
    parser.add_argument("--genre", choices=sorted(GENRES), help="장르 (안 주면 저장된 장르, 없으면 lol)")
    parser.add_argument("--context", type=load_context,
                        help="장르별 요청 정보 JSON 또는 @파일 경로 (lol: match·set·terms_extra, drama: tmdb_query·episode, "
                             "둘 다 review: 사람 검수 {cut_fixes, lines, added} → work/review.json)")
    parser.add_argument("--set", action="append", default=[], metavar="STAGE.KEY=VALUE",
                        help='단계 설정 덮어쓰기. 값은 JSON 으로 읽고 안 되면 문자열 (예: header.match=32655)')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    stages = [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
    try:
        run_pipeline(args.video, args.work_dir, stages=stages, start=args.start, until=args.until,
                     params=parse_sets(args.set), max_sec=args.max_sec,
                     start_sec=args.start_sec, genre=args.genre, context=args.context)
    except ValueError as e:
        parser.error(str(e))


def load_context(value: str) -> dict:
    """--context 값: JSON 문자열, 또는 @경로 면 그 파일의 JSON (analyzer 서버가 큰 검수를 파일로 넘긴다)."""
    if value.startswith("@"):
        return json.loads(Path(value[1:]).read_text(encoding="utf-8"))
    return json.loads(value)


def parse_sets(items: list[str]) -> dict[str, dict]:
    """["header.set=1", ...] → {"header": {"set": 1}}.

    Raises:
        ValueError: STAGE.KEY=VALUE 형식이 아님.
    """
    params: dict[str, dict] = {}
    for item in items:
        key, sep, raw = item.partition("=")
        stage, dot, name = key.partition(".")
        if not (sep and dot and stage and name):
            raise ValueError(f"--set 은 STAGE.KEY=VALUE 형식이어야 합니다: {item}")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        params.setdefault(stage, {})[name] = value
    return params


if __name__ == "__main__":
    main()
