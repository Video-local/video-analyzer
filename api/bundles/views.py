"""/bundles 엔드포인트: 사람 검수만 다시 적용해 analyzer_fix.json 을 새로 만든다 (단계는 안 돌림, 12-06).

몇 초 안에 끝나는 일이라 요청 안에서 바로 하고 결과를 돌려준다. 한 번에 하나씩 (같은 폴더를 두 요청이 같이 쓰지 않게).
그 영상의 분석 작업(/jobs)이 돌고 있으면 409: 작업이 끝나면 api 가 다시 보낸다.
"""

import logging
import threading

from fastapi import APIRouter, HTTPException

from api.bundles.schemas import BundleCreate, BundleState
from api.jobs import views as jobs
from api.paths import OUTPUTS

log = logging.getLogger(__name__)
router = APIRouter()
_lock = threading.Lock()
BUSY: set[str] = set()  # 지금 적용본을 만드는 결과 폴더 (/jobs 가 같은 폴더 분석을 시작하지 않게, jobs.create_job)


@router.post("/bundles", response_model=BundleState)
def rebuild(body: BundleCreate):
    """검수를 적용한 analyzer_fix.json 을 다시 만들어 올린다.

    404 분석한 결과 폴더 없음 · 409 그 영상 분석 중 · 502 저장소에 못 올림
    """
    from pipeline import rebundle

    work_dir = OUTPUTS / body.work_name
    if work_dir.parent != OUTPUTS or not work_dir.is_dir():
        raise HTTPException(404, f"분석한 결과가 없습니다: {body.work_name}")
    with jobs._lock:  # 분석 시작(jobs.create_job)과 같은 락: 확인과 BUSY 표시 사이에 작업이 끼어들지 않게
        if _analyzing(body.work_name):
            raise HTTPException(409, "이 영상을 분석하고 있습니다")
        BUSY.add(body.work_name)
    try:
        with _lock:
            out = rebundle.run(work_dir, body.review.model_dump())
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except Exception as e:  # noqa: BLE001 — 저장소 오류 등
        log.exception("검수 적용본을 못 만듦: %s", body.work_name)
        raise HTTPException(502, f"검수 적용본을 만들지 못했습니다: {type(e).__name__}: {e}") from e
    finally:
        with jobs._lock:
            BUSY.discard(body.work_name)
    return BundleState(**out)


def _analyzing(work_name: str) -> bool:
    """그 결과 폴더를 쓰는 분석 작업이 돌고 있는지 (구간 분석 폴더 <영상>_900-1500s 포함). jobs._lock 안에서 부른다."""
    from pathlib import Path

    return any(j.proc.poll() is None and same_video(work_name, Path(j.spec.video).stem) for j in jobs.JOBS.values())


def same_video(work_name: str, stem: str) -> bool:
    """결과 폴더 work_name 이 영상 stem 의 것인지 (구간 분석 폴더 <영상>_900-1500s 포함)."""
    return work_name == stem or work_name.startswith(stem + "_")
