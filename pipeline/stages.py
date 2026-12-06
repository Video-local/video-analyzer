"""파이프라인 단계 정의와 실행 함수.

코드에서 바로 실행한다 (CLI 는 이 함수를 감싼 것뿐이고, 나중에 워커도 같은 함수를 부른다).

    from pipeline import run_pipeline

    run_pipeline("/data/game.mp4")                                   # 구현된 전 단계
    run_pipeline("/data/game.mp4", stages=["preprocess", "asr"])    # 고른 단계만 (순서는 STAGES 순)
    run_pipeline("/data/game.mp4", start="segments", until="roi_ocr")  # 구간 (포함, 미구현 단계는 건너뜀)
    run_pipeline("/data/game.mp4", stages=["roi_ocr"], params={"roi_ocr": {"sample_fps": 1}})
    run_pipeline("/data/ep1.mp4", genre="drama", context={"tmdb_query": "작품", "episode": 1})  # 장르별 요청 (pipeline/genres.py)

각 단계는 work_dir/work/<stage>.json 을 출력한다.
단계마다 걸린 시간과 프로세스 최대 메모리를 work/run_log.json 에 쌓는다.
"""

import importlib
import json
import logging
import resource
import time
from datetime import datetime, timezone
from pathlib import Path

from pipeline import genres

log = logging.getLogger(__name__)

STAGES = [
    "header",      # 헤더. LoL: 경기 기본 정보 (op.gg 경기·세트 + Data Dragon). 드라마: TMDB 작품·출연진. 영상 안 읽음
    "preprocess",  # ffprobe 메타데이터·VFR 점검 + 16kHz 모노 wav
    "segments",    # 화면 종류 (live · replay · postgame · break) 구간 + 경기 구간. 2초마다 정해진 자리 글자 OCR
    "roi_ocr",     # 중계 화면 고정 영역(선수·팀·KDA·골드·시간) OCR -> 값이 이어진 구간
    "asr",         # faster-whisper (내장 Silero VAD, word timestamps) -> 해설 대사 줄
    "subtitles",   # 드라마: 한국어가 아닌 대사의 화면 한국어 자막 읽기 (RapidOCR PP-OCRv5 한국어). asr 뒤
    "characters",  # 드라마: 얼굴 찾기·묶기(InsightFace) + TMDB 배우 사진 맞추기. segments 뒤
    "voice",       # 드라마: 대사마다 목소리 지문 → 런 끝에 한 번에 묶기 → 이름표(사람 > 얼굴 표)로 말한 사람 (pyannote, 로컬). characters 뒤
    "vlm",         # 드라마: 컷마다 화면 설명 (Gemini 이미지, 행동·분위기·강도). characters 뒤
    "highlights",  # 드라마: LLM 이 대사를 읽고 추천 장면(대사 범위)·제목·순위를 고름. asr·characters 뒤
    "timeline",    # 화면 숫자(팀 킬·타워·오브젝트) 변화 → 경기 이벤트 (숏폼 기준점), LLM 없음
    "context",     # 바디: 영상 기준 경기 데이터 (시계·구간 종류·이벤트 태그·초 단위 신호), LLM 없음
    "shorts",      # 숏폼 후보: 컷을 대사로 이어 장면으로 묶고 킬·오브젝트가 있는 live 장면을 고름, LLM 없음
]

# 구현된 단계 → 모듈. 모듈마다 run(video, work_dir, params) 를 가진다
IMPLEMENTED = {
    "header": "pipeline.header",
    "preprocess": "pipeline.audio.preprocess",
    "segments": "pipeline.screen.segments",
    "roi_ocr": "pipeline.screen.roi_ocr",
    "asr": "pipeline.audio.asr",
    "characters": "pipeline.drama.characters",
    "subtitles": "pipeline.drama.subtitles",
    "voice": "pipeline.drama.voice",
    "vlm": "pipeline.drama.vlm",
    "highlights": "pipeline.drama.highlights",
    "timeline": "pipeline.game.timeline",
    "context": "pipeline.game.context",
    "shorts": "pipeline.shorts.scenes",
}


def run_stage(name: str, video: str | Path, work_dir: str | Path, params: dict | None = None,
              genre: str | None = None) -> Path:
    """단계 하나를 실행한다.

    Args:
        name: 단계 이름 (STAGES 중 하나).
        video: 원본 영상 경로.
        work_dir: 회차 작업 디렉터리 (outputs/<영상명>/).
        params: 그 단계의 DEFAULT_PARAMS 를 덮어쓸 설정.
        genre: 장르. 장르가 단계 모듈을 바꾸면(드라마 header) 그 모듈을 쓴다.

    Returns:
        저장된 단계 결과 파일 경로 (work/<stage>.json).

    Raises:
        ValueError: 알 수 없는 단계 이름.
        NotImplementedError: 아직 구현하지 않은 단계.
    """
    if name not in STAGES:
        raise ValueError(f"unknown stage: {name}")
    if name not in IMPLEMENTED:
        raise NotImplementedError(f"stage '{name}' is not implemented yet")
    module = importlib.import_module(genres.module_of(genre or genres.DEFAULT_GENRE, name) or IMPLEMENTED[name])
    return module.run(Path(video), Path(work_dir), params)


def run_pipeline(
    video: str | Path,
    out_root: str | Path = "outputs",
    stages: list[str] | None = None,
    start: str | None = None,
    until: str | None = None,
    params: dict[str, dict] | None = None,
    max_sec: float | None = None,
    start_sec: float | None = None,
    genre: str | None = None,
    context: dict | None = None,
) -> dict[str, Path | None]:
    """영상 하나에 대해 여러 단계를 STAGES 순서대로 실행한다.

    아직 구현하지 않은 단계는 경고만 남기고 건너뛴다. 단계끼리는 work/ 의 중간 결과로 이어지므로,
    앞 단계를 이미 돌렸다면 뒤 단계만 골라 실행해도 된다 (예: asr 는 work/preprocess.json, timeline 은 work/roi_ocr.json 이 필요).

    Args:
        video: 원본 영상 경로.
        out_root: 출력 루트. 결과는 <out_root>/<영상 파일명>/ 아래에 저장된다.
        stages: 실행할 단계 목록. 주면 start/until 은 쓸 수 없다. 순서는 STAGES 순으로 맞춘다.
        start: 시작 단계 (포함). 없으면 처음부터.
        until: 끝 단계 (포함). 없으면 끝까지.
        params: {단계 이름: 설정} 단계별 설정 덮어쓰기.
        max_sec: max_sec 초만 분석 (빠른 확인용).
        start_sec: 이 초부터 분석. 둘 중 하나라도 주면 결과는 <영상 파일명>_<시작>-<끝>s/ 에 따로 저장해
            전체 결과를 덮지 않는다. 결과 시각은 원본 영상 기준 그대로다.
        genre: 장르 (pipeline/genres.py). 주면 context 와 함께 work/job.json 에 두고, 안 주면 저장해 둔 것을 쓴다
            (CLI 로 단계 하나만 다시 돌릴 때). 둘 다 없으면 lol.
        context: 장르별 요청 정보 (lol: match·set·terms_extra, drama: tmdb_query·episode) + 두 장르 공통 review(사람 검수 전체).
            review 는 단계 설정이 아니라 work/review.json 한 곳에 두고 analyzer.json 을 만들 때 적용한다 (pipeline/review.py).

    Returns:
        {단계 이름: 결과 파일 경로}. 건너뛴 단계는 None.

    Raises:
        ValueError: 알 수 없는 단계, start 가 until 보다 뒤, stages 와 start/until 을 같이 줌, 장르에서 못 돌리는 단계.
    """
    if stages is not None:
        if start or until:
            raise ValueError("stages 와 start/until 은 같이 쓸 수 없습니다")
        unknown = [s for s in stages if s not in STAGES]
        if unknown:
            raise ValueError(f"unknown stage: {unknown}")
        selected = [s for s in STAGES if s in stages]
    else:
        for s in (start, until):
            if s is not None and s not in STAGES:
                raise ValueError(f"unknown stage: {s}")
        i, j = STAGES.index(start or STAGES[0]), STAGES.index(until or STAGES[-1])
        if i > j:
            raise ValueError(f"start({start}) 가 until({until}) 보다 뒤 단계입니다")
        selected = STAGES[i : j + 1]

    from pipeline.media import set_range

    set_range(start_sec, max_sec)
    suffix = ""
    if start_sec or max_sec:
        a = int(start_sec or 0)
        suffix = f"_{a}-{a + int(max_sec)}s" if max_sec else f"_{a}s-"
    work_dir = Path(out_root) / (Path(video).stem + suffix)
    saved_genre = _job(work_dir, None, None)[0] if (work_dir / "work" / "job.json").exists() else None
    genre, context = _job(work_dir, genre, context)
    review_in = context.pop("review", None) if context else None  # job.json 에는 안 둔다 (work/review.json 한 곳)
    if stages is None:  # 구간으로 고르면 그 장르 단계만
        selected = [s for s in selected if s in genres.GENRES[genre]["stages"]]
    genres.check(genre, selected)
    work_dir.mkdir(parents=True, exist_ok=True)
    if saved_genre and saved_genre != genre:  # 장르를 바꿔 다시 돌림: 예전 장르의 header(경기 정보·작품)는 섞이지 않게 지운다
        (work_dir / "work" / "header.json").unlink(missing_ok=True)
        log.info("장르가 %s → %s 로 바뀌어 예전 header.json 을 지움", saved_genre, genre)
    _save_job(work_dir, genre, context)
    from pipeline import review

    if review_in is not None:
        review.save(work_dir, review_in)
    elif review.migrate(work_dir):  # CLI 로 예전 결과를 다시 돌림: 예전 단계 설정의 검수를 review.json 으로
        log.info("예전 검수(고친 컷 · 말한 사람 이름표)를 work/review.json 으로 옮김")
    params = genres.stage_params(genre, context, params)
    results: dict[str, Path | None] = {}
    failed, name = False, None
    try:
        for name in selected:
            if name not in IMPLEMENTED:
                log.warning("[%s] 아직 구현되지 않아 건너뜀", name)
                results[name] = None
                continue
            log.info("[%s] 시작", name)
            t0 = time.monotonic()
            results[name] = run_stage(name, video, work_dir, params.get(name), genre)
            elapsed = time.monotonic() - t0
            if results[name] is None:  # 결과를 저장하지 않는 실행 (예: translate dry_run)
                log.info("[%s] 끝 %.1f초 (결과 저장 안 함)", name, elapsed)
                continue
            peak_mb = _peak_rss_mb()
            log.info("[%s] 완료 %.1f초, 최대 메모리 %.0fMB → %s", name, elapsed, peak_mb, results[name])
            _append_run_log(work_dir, name, elapsed, peak_mb)
    except BaseException:
        failed = True
        log.exception("[%s] 실패", name)  # 실패 이유를 job.log 에 먼저 남긴다 (아래 묶기·올리기가 또 실패해도 가려지지 않게)
        raise
    finally:  # 중간 단계가 실패해도 앞에서 끝난 단계는 analyzer.json 에 넣고 MinIO 에 올린다 (api 는 MinIO 에서 읽음)
        try:
            log.info("단계 결과 묶음 (시간순 트리) → %s", write_bundle(work_dir, genre))
            from pipeline import store

            if store.enabled():
                store.publish(work_dir, genre)  # 못 올리면 작업이 실패로 끝난다 (api 가 읽을 결과가 없으므로)
            else:
                log.warning("S3_ENDPOINT_URL 이 없어 MinIO 에 올리지 않음 (로컬 outputs 에만)")
        except Exception:
            if not failed:
                raise
            # 단계가 이미 실패했으면 그 이유가 작업의 실패 이유다. 묶기·올리기 실패는 기록만 (12-04 코드 리뷰)
            log.exception("단계 실패 뒤 결과 묶기·올리기도 실패")
    return results


def _job(work_dir: Path, genre: str | None, context: dict | None) -> tuple[str, dict]:
    """이번 실행의 장르·context. 안 주면 work/job.json 에 저장해 둔 것, 그것도 없으면 lol.
    장르만 주고 context 를 안 주면, 저장된 장르와 같을 때 저장된 context 를 쓴다 (CLI --genre 만 줘도 작품 이름이 안 지워지게)."""
    path = work_dir / "work" / "job.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    genre = genre or saved.get("genre") or genres.DEFAULT_GENRE
    if context is None:
        context = saved.get("context") or {} if saved.get("genre") == genre else {}
    return genre, dict(context)


def _save_job(work_dir: Path, genre: str, context: dict) -> None:
    path = work_dir / "work" / "job.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"genre": genre, "context": context}, ensure_ascii=False), encoding="utf-8")


def write_bundle(work_dir: Path, genre: str | None = None) -> Path:
    """analyzer.json(분석 원본)과 사람 검수(work/review.json)를 적용한 analyzer_fix.json 을 다시 만든다.
    analyzer_fix.json 은 늘 만든다 (검수가 없으면 원본과 같은 내용, 12-06: api 는 analyzer_fix.json 만 읽는다).
    장르에 따라 LoL(pipeline/game/bundle) · 드라마(pipeline/drama/bundle: 옆 파일도 같이, 작품은 work/header.json).
    genre 를 안 주면 work/job.json 의 장르, 없으면 lol."""
    genre, _ = _job(work_dir, genre, None)
    out = work_dir / "analyzer.json"
    if genre == "drama":  # analyzer.json(본문) + analyzer_fix.json + 옆 파일 show · faces · cuts · highlights · run
        from pipeline.drama import bundle as drama_bundle

        files = drama_bundle.files(work_dir)
    else:
        from pipeline import review
        from pipeline.game import bundle

        files = {"analyzer.json": bundle.build(work_dir, dict(review.EMPTY)), review.FIX_BUNDLE: build_fix(work_dir, genre)}
    for name, data in files.items():
        (work_dir / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    from pipeline import scene_index

    scene_index.write(work_dir, genre)  # 검색용 장면 목록 (raw/<영상>/<실행>/scene_index.json 으로 같이 올라감)
    return out


def build_fix(work_dir: Path, genre: str) -> dict:
    """work/review.json 을 적용한 analyzer_fix.json 내용 (단계 결과 work/*.json 으로 조립, 단계는 돌리지 않는다)."""
    if genre == "drama":
        from pipeline.drama import bundle as drama_bundle

        return drama_bundle.build(work_dir)
    from pipeline.game import bundle

    return bundle.build(work_dir)


def _peak_rss_mb() -> float:
    """이 프로세스의 지금까지 최대 메모리(MB). 리눅스 ru_maxrss 는 KB 단위.

    단계별 값이 아니라 프로세스 누적 최대값이다. 단계 하나의 메모리를 정확히 보려면 그 단계만 따로 실행한다.
    """
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _append_run_log(work_dir: Path, stage: str, elapsed: float, peak_mb: float) -> None:
    """work/run_log.json 에 단계 실행 기록을 한 줄 추가한다 (시간·메모리 점검용)."""
    path = work_dir / "work" / "run_log.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        log_entries = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        log_entries = []
    log_entries.append({"stage": stage, "elapsed_sec": round(elapsed, 2), "peak_rss_mb": round(peak_mb, 1),
                        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    path.write_text(json.dumps(log_entries, ensure_ascii=False, indent=2), encoding="utf-8")
