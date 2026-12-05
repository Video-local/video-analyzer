"""파이프라인 데이터 스키마 (schema_version 1).

단위
- segment: 장면 전환(cut · dissolve · wipe) 사이의 연속 구간. 화면 종류(live · replay · postgame · break)가 붙는다
- line: 해설 대사 한 줄 (asr)
- OcrRun: 중계 화면 고정 영역(tag + slot)에서 같은 값이 이어진 구간 (roi_ocr)

규칙
- 시간은 원본 영상 기준 초 단위 float, 필드명은 *_sec
- id는 영상 안에서 1부터 시작하는 정수
- 파일 경로는 작업 디렉터리(outputs/<영상명>/) 기준 상대 경로

파일 구성 (outputs/<영상명>/)
- work/<stage>.json   단계 사이에 넘기는 중간 결과. 재실행·디버그용
- shorts/<key>.mp4    숏폼 렌더 결과 (옆에 렌더 기록 .json)
"""

from datetime import datetime, timezone
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = 1

ScreenKind = Literal["live", "replay", "postgame", "countdown", "draft", "break"]
TransitionKind = Literal["cut", "dissolve", "wipe"]  # dissolve: 서서히 겹침·페이드, wipe: 한쪽부터 쓸고 지나감


class TimeSpan(BaseModel):
    start_sec: float = Field(ge=0)
    end_sec: float = Field(ge=0)

    @model_validator(mode="after")
    def _check_order(self):
        """end_sec 가 start_sec 보다 앞이면 거부한다."""
        if self.end_sec < self.start_sec:
            raise ValueError(f"end_sec({self.end_sec}) < start_sec({self.start_sec})")
        return self


# ---------------------------------------------------------------- 단계 공통 껍데기

R = TypeVar("R", bound=BaseModel)


class StageOutput(BaseModel, Generic[R]):
    """outputs/<영상명>/work/<stage>.json (중간 결과)"""

    schema_version: int = SCHEMA_VERSION
    stage: str
    episode: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    params: dict = {}  # 이 결과를 만들 때 쓴 설정 (임계값 등)
    result: R


# ---------------------------------------------------------------- preprocess

class VideoInfo(BaseModel):
    codec: str
    width: int
    height: int
    fps: float  # 평균 프레임레이트. 분석 단계는 이 값으로 CFR 에 맞춰 읽는다
    vfr: bool  # 가변 프레임레이트 여부 (화면 녹화본에서 흔함)


class AudioInfo(BaseModel):
    codec: str
    sample_rate: int
    channels: int


class AudioFile(BaseModel):
    path: str  # work/audio.wav
    sample_rate: int = 16000
    channels: int = 1


class PreprocessResult(BaseModel):
    source_path: str
    duration_sec: float
    video: VideoInfo
    audio: AudioInfo | None  # 오디오 트랙이 없으면 None
    audio_file: AudioFile | None
    range_start_sec: float = 0.0  # 일부 구간만 분석했으면 그 시작 (audio.wav 0초 = 원본 이 초)


# ---------------------------------------------------------------- segments (장면 전환 + 화면 종류)

class Transition(TimeSpan):
    """segment 사이의 전환. cut 은 start_sec == end_sec (한 시점)."""

    id: int
    kind: TransitionKind
    black: bool = False  # 검은 화면을 거침 (암전)


class Segment(TimeSpan):
    id: int
    transition_in: int | None = None   # 앞쪽 전환 id (영상 시작이면 None)
    transition_out: int | None = None  # 뒤쪽 전환 id (영상 끝이면 None)
    kind: ScreenKind | None = None   # live 경기 · replay 리플레이·하이라이트 · postgame 경기 뒤 통계 · countdown 세트 사이 · draft 밴픽 · break 그 밖 (screens 규칙 있을 때)
    game_start: str | None = None    # live 면 안에서 처음 읽은 경기 시간 "12:34"
    game_end: str | None = None      # live 면 안에서 마지막에 읽은 경기 시간


class SegmentsResult(BaseModel):
    layout: str | None = None        # 쓴 레이아웃 파일
    sample_sec: float | None = None  # 판별 간격 (구간 경계 오차는 이것의 절반)
    samples: dict[str, int] = {}     # 종류별 판별 화면 수
    transitions: list[Transition] = []
    segments: list[Segment] = []
    game: dict | None = None         # 경기 구간 {start_sec, end_sec, last_clock, header_length_sec, postgame?, checks?}


# ---------------------------------------------------------------- characters (드라마 등장인물, pipeline/drama/characters.py)

class FaceSample(BaseModel):
    """얼굴 연결 확인용 한 장 (장면마다 검출 점수가 가장 높은 얼굴)."""

    t: float
    segment_id: int
    thumb_url: str | None = None     # (예전) 작은 썸네일 data URI. 12-01 부터는 thumb_path
    thumb_path: str | None = None    # 썸네일 파일 outputs/<영상>/ 기준 상대 경로 (faces/F2/99.0.jpg)


class CharacterFace(BaseModel):
    """영상 안의 한 사람 (F1, F2 …: 배우를 맞춘 사람 먼저 얼굴 수 많은 순, 못 맞춘 군집은 그 뒤). 라벨은 영상마다 새로 붙는다."""

    id: str                          # F1
    count: int                       # 검출된 얼굴 수
    scene_count: int                 # 나온 segment 수
    segment_ids: list[int]
    best_time_sec: float             # 대표 얼굴(검출 점수 가장 높은)이 나온 시각
    best_bbox: tuple[float, float, float, float]  # 그 프레임에서의 위치 x1, y1, x2, y2 (0~1)
    thumb_url: str | None = None     # (예전) 대표 얼굴 썸네일 data URI. 12-01 부터는 thumb_path
    thumb_path: str | None = None    # 대표 얼굴 썸네일 파일 outputs/<영상>/ 기준 (faces/F2/best.jpg)
    tmdb_person_id: int | None = None  # 맞춘 배우 (설정 cast 가 있고 score 가 min_match 이상일 때)
    score: float | None = None       # 가장 닮은 배우 사진과의 코사인 유사도 (ArcFace, 같은 사람이면 보통 0.3~0.6)
    clusters: int = 1                # 합친 군집 수 (같은 배우로 맞춘 군집은 한 사람으로 합친다)
    times: list[float] = []          # 얼굴이 나온 시각 (sample_fps 간격, 겹침 없이 정렬)
    samples: list[FaceSample] = []   # 얼굴 연결 확인용: 장면마다 한 장 (max_samples 까지)


class CharactersResult(BaseModel):
    sample_fps: float
    detections: int                  # 거른 뒤 남은 얼굴 수 (군집에 못 든 것 포함)
    faces: list[CharacterFace] = []
    cast: dict[str, int] = {}        # 배우 사진 {given: 받은 수, embedded: 얼굴을 찾은 수, downloaded: 이번에 새로 받은 수}


# ---------------------------------------------------------------- roi_ocr (중계 화면 고정 영역 OCR)

class OcrRun(TimeSpan):
    """한 영역(tag + slot)에서 같은 값이 이어진 구간. 읽지 못한(검증 실패) 구간은 기록하지 않는다."""

    tag: str               # 설정 파일의 tag (player_name, kda, team …)
    slot: str              # 같은 tag 안의 위치 (blue_top, red …). 없으면 ""
    kind: str | None = None  # team / player / score / time …
    text: str              # 최종 값 (사전 대조로 고친 정식 이름이면 그 이름)
    raw: str               # OCR 이 읽은 그대로 (허용 문자 정리 전)
    conf: float            # 구간 안 OCR 신뢰도 평균
    samples: int           # 구간에 들어간 샘플 프레임 수


class RoiOcrResult(BaseModel):
    layout: str            # 설정 파일 경로
    sample_fps: float
    base_resolution: tuple[int, int]
    rois: int              # 설정의 영역 수
    frames: int            # 읽은 샘플 프레임 수
    ocr_calls: int         # 실제로 OCR 을 돌린 횟수 (화면이 그대로면 앞 값을 다시 씀)
    runs: list[OcrRun]


# ---------------------------------------------------------------- asr

class Line(TimeSpan):
    """한 사람이 한 번 말한 대사. segment 경계를 넘어도 자르지 않는다."""

    id: int
    speaker: str | None = None  # S1, S2 … (화자 분리 전이면 None)
    language: str | None = None  # 대사별 감지 언어 (ko, ja, en …)
    text: str                    # 고유명사 교정을 거친 문장 (pipeline/audio/terms.py)
    raw: str | None = None       # whisper 원문 (교정으로 바뀐 게 있을 때만)
    fixes: list[dict] = []       # [{from, to, kind, slot, score}] 바꾼 내역


class AsrResult(BaseModel):
    lines: list[Line]


# ---------------------------------------------------------------- timeline (화면 숫자 변화 → 경기 이벤트)

EventType = Literal["kill", "tower", "objective"]


class TimelineEvent(TimeSpan):
    """경기 이벤트. 숏폼 구간의 기준점.

    source=opgg: op.gg 기록(경기 시각)을 화면 경기 시계로 영상 초로 옮긴 것. start_sec = end_sec = 그 시각.
    source=ocr: 화면 숫자(팀 킬·타워·오브젝트 수)가 오른 시점 (op.gg 가 없을 때, 타워는 항상).
      start_sec: 이벤트가 일어났을 수 있는 가장 이른 시각 (앞 값이 마지막으로 읽힌 때).
      end_sec: 새 값이 처음 읽힌 시각. 화면이 계속 보였으면 둘이 거의 같다.
    """

    id: int
    type: EventType
    subtype: str | None = None    # objective: grubs · dragon:<종류> · elder · baron · herald · atakhan (화면에서 알 수 있을 때)
    team: str | None              # 진영 슬롯 (blue / red), 모르면 None
    team_name: str | None = None  # 화면에서 읽은 팀 이름
    value_before: int
    value_after: int
    game_time: str | None = None  # 새 값이 읽힌 시점의 경기 시계 (mm:ss)
    players: dict[str, list[str]] = {}  # {"killer": [...], "victims": [...], "assists": [...]} killer 는 op.gg, victims 는 킬 피드나 KDA, assists 는 KDA
    victim_source: Literal["killfeed", "kda"] | None = None  # 킬: victims 를 어디서 찾았나 (없으면 None)
    line_ids: list[int] = []      # 앞뒤 대사 (asr)
    evidence: list[str] = []      # 근거 ("team_kills/red 2→3 @386.0", "opgg kill 15:10")
    source: Literal["opgg", "ocr"] = "ocr"
    position: dict | None = None  # op.gg 맵 좌표 {x, y}
    ocr_lag_sec: float | None = None  # op.gg 킬: 화면 팀 킬 수가 오른 시각 - 이 시각 (동기화 검증, 정상 1~2초)


class TimelineResult(BaseModel):
    events: list[TimelineEvent]
    teams: dict[str, str] = {}    # {진영: 팀 이름}
    players: dict[str, str] = {}  # {진영_포지션: 선수 이름}
    source: Literal["opgg", "ocr"] = "ocr"  # 킬·오브젝트를 어디서 만들었나 (타워는 항상 ocr)
    unmapped: list[str] = []      # 영상 초로 옮기지 못한 op.gg 기록 (분석 범위 밖 제외) "kill 15:10"
    sync: dict = {}               # 시계 동기화 검증 {checked, matched, lag_median_sec, lag_min_sec, lag_max_sec, outliers}


# ---------------------------------------------------------------- header

class DramaCastMember(BaseModel):
    """TMDB 출연진 한 명 (한국어 이름 표를 적용한 값)."""

    tmdb_person_id: int
    actor: str
    role: str = ""                   # 배역 이름 (없으면 빈 문자열)
    order: int = 0                   # TMDB 출연 순서
    photo_url: str | None = None     # 배우 사진 (w185)


class DramaHeaderResult(BaseModel):
    """드라마 회차의 헤더 (pipeline/drama/header.py). TMDB 를 못 쓰면 error 만 채운다."""

    show: dict = {}                  # {query, episode, tmdb_id?, name?, overview?, genres?, episode_title?, episode_overview?}
    cast: list[DramaCastMember] = []
    error: str | None = None


class DramaHighlight(BaseModel):
    """드라마 추천 장면 하나 (pipeline/drama/highlights.py). LLM 이 대사 범위·제목·순위를 고르고 코드가 검사한 최종값."""

    id: str                          # hl-1, hl-2 … (순위 순, 3.5.0. 옛 결과는 h1)
    rank: int
    start_sec: float                 # 장면 컷 경계에 맞춘 구간
    end_sec: float
    duration_sec: float
    line_ids: list[str]              # [시작 대사, 끝 대사] line-046 (3.5.0. 옛 결과는 정수)
    cuts: list[str] = []             # analyzer.json 컷 id
    characters: list[str] = []       # 구간에 나온 인물 id (char-<배우 id>)
    title: str
    titles: list[str] = []
    reason: str = ""
    source: str = "llm"              # llm · llm+fixed (코드가 제목·구간을 고침)
    warnings: list[str] = []


class SubtitleLine(BaseModel):
    """한국어가 아닌 대사 하나의 화면 한국어 자막 (subtitles 단계). 못 읽으면 text 가 None."""

    line_id: int
    text: str | None = None
    score: float | None = None       # OCR 평균 점수 0~1
    t: float | None = None           # 읽은 프레임 시각


class SubtitlesResult(BaseModel):
    lines: list[SubtitleLine] = []
    read: int = 0                    # 자막을 읽은 대사 수


class VlmCut(BaseModel):
    """컷 하나의 화면 설명 (vlm 단계, Gemini). 못 받은 컷은 desc 가 None."""

    cut_id: str
    from_sec: float
    to_sec: float
    desc: str | None = None          # 보이는 일 한 줄 (40자 이내)
    action: str = "none"             # talk fight chase embrace cry shock walk look none
    emotion: str = "none"            # anger sad fear joy tension none
    intensity: int = 0               # 0 평범 ~ 3 매우 강함
    same_as_prev: bool = False       # 앞 컷과 같은 상황이 이어짐
    frames_sec: list[float] = []     # 보낸 프레임 시각


class VlmResult(BaseModel):
    """드라마 vlm 단계: 컷마다 화면 설명. 자세한 호출 기록(응답 원문)은 work/vlm_llm.json."""

    model: str | None = None
    prompt_version: str | None = None
    frame_every_sec: float | None = None
    media_resolution: str | None = None
    cuts_described: int = 0
    usage: dict = {}                 # {calls, reused, input_tokens, output_tokens, thoughts_tokens, images}
    error: str | None = None
    cuts: list[VlmCut] = []


class VoiceGroup(BaseModel):
    """목소리 묶음 하나 (voice 단계). speaker 는 이름표로 정한 인물 id, 증거가 없으면 None (모름)."""

    id: int
    size: int
    speaker: str | None = None
    source: str | None = None        # human (사람이 정함) · face (얼굴 표) · None
    votes: dict[str, int] = {}       # 이름을 정한 표 (사람이 정했으면 사람 표, 아니면 얼굴 표)


class VoiceLine(BaseModel):
    line_id: str | int  # analyzer.json 대사 id (line-046 · added-003). 12-06 전 결과는 정수
    start_sec: float = 0.0           # 대사 시각 (asr 을 다시 돌려 대사가 바뀌었는지 확인용)
    end_sec: float = 0.0
    group: int | None = None         # 묶음 번호 (짧은 대사가 어느 묶음과도 안 닮았으면 None)
    speaker: str | None = None
    source: str | None = None
    sim: float | None = None         # 묶음 중심과 코사인 유사도


class VoiceResult(BaseModel):
    """드라마 voice 단계: 대사마다 목소리 묶음과 말한 사람. 지문은 work/voice_emb.json, 사람이 정한 이름은 analyzer.json 대사 speaker human (사람 검수 work/review.json)."""

    model: str | None = None
    threshold: float | None = None
    groups: list[VoiceGroup] = []
    lines: list[VoiceLine] = []
    error: str | None = None


class HighlightsResult(BaseModel):
    """드라마 highlights 단계. LLM 을 못 쓰면 candidates 는 비고 error. 자세한 기록은 work/highlights_llm.json."""

    candidates: list[DramaHighlight] = []
    model: str | None = None
    error: str | None = None


class HeaderResult(BaseModel):
    """세트 영상의 경기 기본 정보 (pipeline/header/). op.gg·Data Dragon 만으로 만든다. 받지 못하면 error 만 채운다."""

    match: dict = {}
    teams: dict = {}
    players: list[dict] = []
    bans: dict = {}
    result: dict = {}
    series: dict = {}
    source: dict = {}
    error: str | None = None


# ---------------------------------------------------------------- opgg_timeline (header 단계가 같이 만듦, 정답지)

class OpggTimelineResult(BaseModel):
    """op.gg 이 세트 기록 (pipeline/header/opgg.py parse_timeline). 시각은 경기 시각(초), 좌표는 맵 좌표.

    바디(context)는 쓰지 않고, 바디를 검증하는 정답지로만 쓴다. 받지 못하면 error 만 채운다.
    """

    opgg_game_id: int | None = None
    detailed: bool = False        # op.gg 상세 기록 여부 (false 면 아래 목록이 비어 있을 수 있음)
    length_sec: float | None = None
    objectives: list[dict] = []   # [{t, game_time, type, subtype, side, killer, position}]
    kills: list[dict] = []        # [{t, game_time, side, killer, position}]
    positions: dict = {}          # {슬롯: [[t, x, y], ...]} 1분마다
    gold: dict = {}               # {진영: [[t, 골드], ...]} 1분마다
    totals: dict = {}             # {진영: {towers, inhibitors, dragons, elders, barons, heralds, atakhans}}
    error: str | None = None


# ---------------------------------------------------------------- context (바디, pipeline/game/context.py)

class ContextResult(BaseModel):
    """영상 기준 경기 데이터 (바디). 사실만 담고, 하이라이트 판단은 숏폼 쪽에서 한다."""

    game: dict = {}             # {start_sec, end_sec, length_sec, winner, checks}
    players: dict = {}          # {슬롯: {team, name, champion, champion_en}}
    clock: list[dict] = []      # [{start_sec, end_sec, game_start_sec}] 경기 시간이 흐르는 구간
    segments: list[dict] = []   # [{id, start_sec, end_sec, kind, transition_in, game_time}]
    events: list[dict] = []     # [{id, t, start_sec, end_sec, game_time, type, team, killer, victims, assists, tags, segment, line_ids, source}]
    signals: dict = {}          # {step_sec, start_sec, loudness, gold_diff, cut_rate, kind}


# ---------------------------------------------------------------- shorts (숏폼 후보, pipeline/shorts/scenes.py)

class ShortCandidate(BaseModel):
    """대사로 이은 컷 묶음(장면) 중 숏폼 후보 하나. 구간은 장면 처음~끝 그대로."""

    id: str                     # c1, c2 … (시간순)
    cuts: list[str]             # analyzer.json 컷 id
    kind: str | None = None
    start_sec: float
    end_sec: float
    duration_sec: float
    events: list[dict] = []     # [{id, t, type, subtype, team, tags}]
    lines: list[str] = []       # 장면 안 해설 문장 (시간순)
    # LLM 순위·제목·자를 위치를 코드가 검사한 최종값 (rank.py, 자세한 기록은 work/shorts_llm.json)
    rank: int | None = None
    title: str | None = None
    titles: list[str] = []
    reason: str = ""
    clip_start_sec: float | None = None
    clip_end_sec: float | None = None
    source: str | None = None   # llm · llm+fixed · rule
    warnings: list[str] = []


class ShortClip(BaseModel):
    """이벤트 하나의 클립 (모음형 숏폼 재료). 구간은 해설 소리 크기로 정한다 (scenes.event_clip)."""

    event_id: int | str
    t: float
    game_time: str | None = None
    type: str
    subtype: str | None = None
    team: str | None = None
    killer: str | None = None    # 슬롯 (blue_bot …)
    victims: list[str] = []
    assists: list[str] = []
    tags: list[str] = []
    area: str | None = None
    start_sec: float
    end_sec: float
    on_screen: str | None = None  # 이벤트 순간 화면 종류 (live · replay …)
    scene: str | None = None      # 이 이벤트가 든 후보 장면 id (c1 …), 후보가 아니면 None
    replay: dict | None = None    # 뒤따르는 리플레이 장면 {start_sec, end_sec, cuts}
    score: dict | None = None     # 킬: 이 킬 직후 팀 킬 점수 {blue, red} (op.gg 누적, 분석 범위 앞 킬 포함)


class ShortsResult(BaseModel):
    scenes: int = 0             # 묶은 장면 수 (후보가 아닌 것 포함)
    candidates: list[ShortCandidate] = []
    clips: list[ShortClip] = []  # 이벤트별 클립 (킬·오브젝트·타워 전부, 시간순)
