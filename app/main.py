"""analyzer HTTP 서버. api 가 분석·숏폼 렌더 작업을 맡기고 상태를 묻는다.

analyzer 는 결과를 MinIO 에 올리면 역할이 끝난다 (pipeline/store.py). 원본 목록·재생, 장르 정의, 결과 조회처럼
데이터를 내주는 엔드포인트는 두지 않는다 (12-04: /videos · /genres · /shorts/query 는 api 로 옮기거나 뺐다).
엔드포인트는 `api/<엔드포인트>/views.py` (요청·응답 모양은 같은 폴더의 schemas.py). 여기서는 묶기만 한다.
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from api import views as common
from api.bundles import views as bundles
from api.jobs import views as jobs
from api.shorts import views as shorts

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """시작할 때 장르 정의를 MinIO config/genres.json 에 쓴다 (api 가 읽는다). 저장소가 꺼져 있어도 서버는 뜬다.
    compose 는 MinIO 가 준비(healthcheck)된 뒤에 analyzer 를 띄운다 (12-04 코드 리뷰)."""
    from pipeline import store

    if store.enabled():
        try:
            store.publish_genres()
        except Exception as e:  # noqa: BLE001 — 저장소가 꺼진 경우. 분석 결과를 올릴 때(store.publish) 다시 쓴다
            log.warning("장르 정의를 MinIO 에 못 씀: %s", e)
    yield


app = FastAPI(title="video-analyzer", lifespan=lifespan)

app.include_router(common.router, tags=["health"])
app.include_router(jobs.router, tags=["jobs"])  # 분석 작업 시작·조회·취소 (결과는 MinIO)
app.include_router(shorts.router, tags=["shorts"])  # 숏폼 렌더 접수·조회 (결과는 MinIO shorts/)
app.include_router(bundles.router, tags=["bundles"])  # 검수만 다시 적용 (analyzer_fix.json, 단계 안 돌림)
