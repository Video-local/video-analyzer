"""단계를 돌리지 않고 사람 검수만 다시 적용해 analyzer_fix.json 을 새로 만든다 (12-06).

ui 에서 검수(컷 · 대사 · 추가한 대사)를 고칠 때마다 api 가 지금 검수 전체를 POST /bundles 로 보낸다.
analyzer 는 작업 폴더(outputs/<영상>/)의 단계 결과 work/*.json 으로 analyzer_fix.json 을 다시 조립하고
scene_index.json 도 다시 만든 뒤, MinIO 가장 최근 실행 폴더의 analyzer_fix.json 을 바꿔 올린다 (store.publish_fix).
원본 analyzer.json · 다른 단계 결과는 그대로다. 분석 단계(vlm · highlights · voice 등)는 다시 돌리지 않으므로
그 결과는 다음 분석 때 고친 검수로 바뀐다. 예외는 LoL 고친 컷: 컷 구간마다 경기 시간 · 이벤트를 다시 나누는
work/context_fix.json 은 영상을 읽지 않는 계산이라 고친 컷이 바뀌었으면 여기서 다시 만든다.

이미 분석한 영상(analyzer_fix.json 이 없던 예전 실행)도 이것 한 번으로 적용본이 생긴다.

    python -m pipeline.rebundle outputs/<영상>    # work/review.json 그대로 다시 만들고 올린다
"""

import json
import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)


def run(work_dir: Path, review_in: dict | None = None, publish: bool = True) -> dict:
    """work_dir 의 analyzer_fix.json · scene_index.json 을 다시 만든다. review_in 을 주면 work/review.json 을 그것으로 바꾼다.

    Returns:
        {work_name, genre, fix_key, scene_index} (fix_key 는 MinIO 에 올렸을 때만).

    Raises:
        FileNotFoundError: 작업 폴더나 단계 결과가 없음 (분석한 적이 없는 영상).
    """
    from pipeline import review, scene_index, store
    from pipeline.stages import _job, build_fix

    work_dir = Path(work_dir)
    work = work_dir / "work"
    if not (work / "job.json").exists() and not (work_dir / "analyzer.json").exists():
        raise FileNotFoundError(f"분석한 결과가 없습니다: {work_dir.name}")
    genre, _ = _job(work_dir, None, None)
    before = review.load(work)
    if review_in is not None:
        review.save(work_dir, review_in)
    rv = review.load(work)
    if genre == "lol" and (rv.get("cut_fixes") or []) != (before.get("cut_fixes") or []):
        _lol_context_fix(work_dir)
    fix = build_fix(work_dir, genre)
    (work_dir / review.FIX_BUNDLE).write_text(json.dumps(fix, ensure_ascii=False, indent=1), encoding="utf-8")
    index = scene_index.write(work_dir, genre)
    out = {"work_name": work_dir.name, "genre": genre, "fix_key": None, "scene_index": index is not None}
    if publish and store.enabled():
        out["fix_key"] = store.publish_fix(work_dir)["fix_key"]
    log.info("검수 적용본 다시 만듦: %s (%s) → %s", work_dir.name, genre, out["fix_key"] or "로컬만")
    return out


def _lol_context_fix(work_dir: Path) -> None:
    """LoL 고친 컷으로 나눈 context_fix.json 을 다시 만든다 (context 단계와 같은 계산, 영상은 읽지 않는다).
    context 단계를 아직 안 돌렸으면(roi_ocr 결과 없음) 건너뛴다: analyzer_fix.json 은 segments 의 고친 컷으로 만든다."""
    from pipeline.game import context

    saved = work_dir / "work" / "context.json"
    if not saved.exists():
        return
    params = {k: v for k, v in (json.loads(saved.read_text(encoding="utf-8")).get("params") or {}).items()
              if k in context.DEFAULT_PARAMS}
    context.run(Path(f"{work_dir.name}.mp4"), work_dir, params)


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for arg in argv:
        print(json.dumps(run(Path(arg)), ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
