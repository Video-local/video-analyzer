"""/jobs 요청·응답 모양 (api ↔ analyzer 연동 스펙). api 는 이 모양만 믿는다.

요청은 genre 로 갈린다 (pydantic 판별 필드). 장르마다 context 모양이 다르고, 모르는 칸이 있으면 422.
    lol:   context {match, set, terms_extra, review}   (header 단계는 match·set 이 있어야 돈다)
    drama: context {tmdb_query, episode, review}       (drama header 단계가 TMDB 로 작품·출연진을 찾는다)
    review (두 장르, 12-06): 사람 검수 전체 {cut_fixes, lines, added, faces}. 단계 설정이 아니라 work/review.json 에 두고
           analyzer.json 을 만들 때 적용한다 (pipeline/review.py). null 이면 지난번 것 그대로.
장르마다 돌릴 수 있는 단계는 pipeline/genres.py (못 돌리는 단계는 400).
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]


class Review(BaseModel):
    """사람 검수 전체 (pipeline/review.py 형식). api 가 분석을 돌릴 때마다 지금 것을 통째로 보낸다."""
    model_config = ConfigDict(extra="forbid")

    cut_fixes: list[dict] = []        # 사람이 고친 장면 전환 (pipeline/game/cut_fixes.py 형식)
    lines: list[dict] = []            # 대사 검수 [{line_id, asr_text, text, start_sec, end_sec, removed, merged_into, speaker}]
    added: list[dict] = []            # 사람이 추가한 대사 [{added_id, start_sec, end_sec, text, speaker}]
    faces: list[dict] = []            # 사람이 고친 등장인물 (드라마) [{face_id: "char-<원래 배우 id>", person_id: 고친 배우 id | null, removed: [[시작, 끝]] 뺀 구간}]


class LolContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: int | None = None          # op.gg 경기 번호 (header 단계)
    set: int | None = None            # 세트 번호 (header 단계)
    terms_extra: list[dict] = []      # 받아쓰기 고유명사 교정에 더할 선수·팀 이름 [{text, kind, name}]
    review: Review | None = None      # 사람 검수 (null 이면 지난번 그대로)


class DramaContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tmdb_query: str | None = None     # 작품 이름 (TMDB 검색어). header 단계에 필요
    episode: int | None = None        # 회차
    review: Review | None = None      # 사람 검수 (null 이면 지난번 그대로)


class JobBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    video: str                        # VIDEOS_ROOT 기준 파일 이름
    stages: list[str]
    params: dict[str, dict] = {}      # {단계: 설정} 설정 조정용 (pipeline --set 으로 넘김). 장르 정보는 context 로


class LolJob(JobBase):
    genre: Literal["lol"]
    context: LolContext = LolContext()


class DramaJob(JobBase):
    genre: Literal["drama"]
    context: DramaContext


JobCreate = Annotated[LolJob | DramaJob, Field(discriminator="genre")]


class JobState(BaseModel):
    job_id: str
    video: str
    genre: str
    work_name: str           # outputs/<work_name>/ (영상 파일 이름에서 확장자 뺀 것)
    stages: list[str]
    status: JobStatus
    current_stage: str | None = None
    elapsed_sec: float = 0.0
    error: str | None = None
    bundle_key: str | None = None  # 끝났을 때 이번 작업이 MinIO 에 쓴 analyzer.json (실행 폴더 <영상>/<4자리 해시>/, manifest bundle_key)
