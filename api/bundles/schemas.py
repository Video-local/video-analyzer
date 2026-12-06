"""/bundles 요청·응답 모양 (api ↔ analyzer 연동 스펙, 12-06).

ui 에서 사람 검수를 고칠 때마다 api 가 지금 검수 전체를 보내면, 단계를 돌리지 않고 analyzer_fix.json 만 다시 만들어
MinIO 가장 최근 실행 폴더에 바꿔 올린다 (pipeline/rebundle.py). api 는 끝나면 manifest fix_key 로 다시 읽는다.
"""

from pydantic import BaseModel, ConfigDict

from api.jobs.schemas import Review


class BundleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_name: str          # outputs/<work_name>/ (분석한 결과 폴더 이름 = api Video.work_name)
    review: Review          # 지금 사람 검수 전체 (work/review.json 을 이것으로 바꾼다)


class BundleState(BaseModel):
    work_name: str
    genre: str
    fix_key: str | None     # MinIO 에 올린 analyzer_fix.json (저장소가 꺼져 있으면 null)
    scene_index: bool       # scene_index.json 도 다시 만들었는지
