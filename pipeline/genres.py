"""장르 정의: 장르마다 돌릴 수 있는 단계, 단계 모듈 바꾸기, 기본 설정, 요청 context → 단계 설정, 화면·저장에 쓰는 장르 정보.
장르별 차이는 여기만 고친다 (12-04: api·ui 에 흩어져 있던 업로드 칸·단계 이름·탭·컷 반영 단계·숏폼 설정·저장 경로를 모음).

analyzer 는 시작할 때 export() 를 MinIO config/genres.json 에 쓰고 (pipeline/store.py), api 는 그 파일을 읽어 쓴다.

요청(/jobs, CLI)은 genre 와 그 장르의 context 를 준다 (api/jobs/schemas.py 가 모양을 검사).
    lol:   {match, set, terms_extra, review}  → header.match·set, asr.terms_extra
    drama: {tmdb_query, episode, review}       → header.tmdb_query·episode (드라마 header 단계가 TMDB 를 부른다)
    review(두 장르): 사람 검수 전체 (고친 컷 · 대사 · 추가한 대사). 단계 설정이 아니라 run_pipeline 이 work/review.json 에 두고
    analyzer.json 을 만들 때 적용한다 (pipeline/review.py). 뒤 단계는 analyzer.json(bundle.build)을 읽는다.
드라마의 다른 단계(characters 배우 사진, asr 이름 교정, analyzer.json 헤더)는 work/header.json 을 읽는다.
"""

import re

# 단계 이름·설명 (화면 문구). label: 상세 화면 단계 이름, note: 분석 진행 설명, run_label: 단계 고르기 칸 설명
STAGE_INFO: dict[str, dict] = {
    "header": {"label": "경기 정보", "note": "op.gg 에서 경기·선수 정보를 가져와요",
               "run_label": "경기 정보 (op.gg, 경기·세트가 있을 때)"},
    "preprocess": {"label": "전처리", "note": "영상을 분석하기 좋게 다듬어요"},
    "segments": {"label": "화면 종류", "note": "컷이 바뀌는 지점을 찾아 장면을 나눠요 (LoL 은 경기·리플레이·쉬는 시간까지)",
                 "run_label": "장면 나누기 (컷 전환, LCK 는 경기·리플레이·쉬는 시간까지)"},
    "roi_ocr": {"label": "화면 OCR", "note": "화면의 시간·킬 수를 읽어요"},
    "asr": {"label": "받아쓰기", "note": "해설을 글로 옮겨요"},
    "timeline": {"label": "이벤트", "note": "킬·오브젝트 이벤트를 영상 시간에 맞춰요", "run_label": "이벤트 (op.gg, 화면 OCR 뒤)"},
    "context": {"label": "바디", "note": "이벤트 앞뒤 해설로 장면 구간을 잡아요", "run_label": "바디 (이벤트 뒤)"},
    "shorts": {"label": "추천 장면", "note": "하이라이트에 넣을 장면을 골라 순위를 매겨요", "run_label": "숏폼 후보 (받아쓰기·바디 뒤)"},
    "subtitles": {"label": "자막 읽기", "note": "일본어 같은 외국어 대사의 화면 한국어 자막을 읽어요"},
    "characters": {"label": "등장인물", "note": "영상 속 얼굴을 모아 출연진과 맞춰요",
                   "run_label": "등장인물 (얼굴 묶기 · TMDB 배우 맞추기, 장면 나누기 뒤)"},
    "voice": {"label": "목소리 묶기", "note": "대사마다 목소리를 묶고 누가 말했는지 정해요"},
    "vlm": {"label": "장면 설명", "note": "AI 가 컷마다 화면을 보고 무슨 장면인지 적어요",
            "run_label": "장면 설명 (AI 가 컷마다 화면을 봄, Gemini 비용 있음)"},
    "highlights": {"label": "추천 장면", "note": "AI 가 대사를 읽고 하이라이트 장면을 골라 제목을 붙여요"},
}

GENRES: dict[str, dict] = {
    "lol": {
        "label": "LoL 중계", "clue": "킬 피드 · 점수판 · 해설로 장면을 찾아요",
        "stages": ["header", "preprocess", "segments", "roi_ocr", "asr", "timeline", "context", "shorts"],
        "modules": {},
        "defaults": {},
        # 영상 올리기 칸 (api POST /games 의 장르별 칸). name(api 필드) · label · hint · type · placeholder · min · max · grow
        "form": {"fields": [{"name": "match", "label": "경기", "hint": "op.gg 경기 번호", "type": "number",
                             "placeholder": "32706", "min": 1},
                            {"name": "set", "label": "세트", "type": "number", "placeholder": "1", "min": 1, "max": 5}],
                 "note": "경기 번호는 esports.op.gg/matches/32706/… 주소의 숫자예요. 넣으면 선수·킬 정보를 op.gg 에서 가져와요. 비워도 돼요.",
                 "time_note": "17분 영상 기준 화면 OCR 약 12분, 받아쓰기 약 13분."},  # 단계 고르기 아래 걸리는 시간
        "tabs": ["shorts", "make", "review", "json"],  # 영상 상세 탭 (그 탭에 필요한 단계가 있을 때만 보임)
        "apply_stages": ["context", "shorts"],  # 컷 검수 "숏폼에 반영" 때 다시 돌리는 단계
        "shorts": {"layout": "lol", "pre_sec": 6.0, "post_sec": 4.0},  # 숏폼 화면 구성 · 이벤트 앞뒤 여유 (초)
        "schema_major": 2,   # analyzer.json schema_version 앞자리 (pipeline/game/bundle.py)
        "side_files": [],    # analyzer.json 옆 파일 (raw/<영상>/<실행>/ 에 같이 올림)
        "storage": "lol/{league}/{match}/{set}",  # MinIO 의 최종 analyzer.json 위치 (bundle_key)
        # 장면 검색 값 목록 (pipeline/scene_index.py 가 만들고 api 장면 검색이 조건 검사에 씀). 장면 = 이벤트 (shorts 클립 구간)
        "scene_vocab": {"action": ["kill", "objective", "tower"],
                        "role": ["killer", "victim", "assist"],
                        "tags": ["first_blood", "multikill", "teamfight", "grubs", "herald", "baron", "dragon",
                                 "elder", "atakhan", "blue", "red"]},
        # 장면 검색 문장 해석 도움말 (api 가 LLM 프롬프트에 넣는다)
        "scene_hint": ("'X 킬' · 'X 가 잡은' 은 X 가 killer, 'X 가 죽는' · 'X 데스' 는 victim, 'X 어시스트' 는 assist. "
                       "챔피언 이름은 그 챔피언을 한 선수. 오브젝트 이름(바론 · 드래곤 · 유충 · 전령 · 장로 · 아타칸)은 태그. "
                       "'한타' 는 teamfight, 'N 번째 한타' · '마지막 한타' 는 [묶음] (마지막 = 가장 큰 번호)."),
        "scene_labels": {"kill": "킬", "objective": "오브젝트", "tower": "타워", "killer": "킬", "victim": "데스", "assist": "어시스트",
                         "first_blood": "퍼스트 블러드", "multikill": "멀티킬", "teamfight": "한타", "grubs": "유충",
                         "herald": "전령", "baron": "바론", "dragon": "드래곤", "elder": "장로", "atakhan": "아타칸",
                         "blue": "블루", "red": "레드"},
    },
    "drama": {
        "label": "드라마", "clue": "등장인물 · 대사 흐름으로 장면을 찾아요",
        "stages": ["header", "preprocess", "segments", "asr", "subtitles", "characters", "voice", "vlm", "highlights"],
        "modules": {"header": "pipeline.drama.header"},  # TMDB 작품·출연진
        "defaults": {"segments": {"layout": None}},      # 화면 종류 규칙은 LoL 중계용 → 장면 나누기만
        "stage_info": {"header": {"label": "작품·출연진", "note": "TMDB 에서 작품·출연진·배우 사진을 가져와요",
                                  "run_label": "작품·출연진 (TMDB, 작품 이름이 있을 때)"},
                       "segments": {"label": "장면 나누기", "note": "컷이 바뀌는 지점을 찾아 장면을 나눠요",
                                    "run_label": "장면 나누기 (컷 전환)"},
                       "asr": {"note": "대사를 글로 옮기고 배역 이름을 바로잡아요"}},
        "form": {"fields": [{"name": "tmdb_query", "label": "작품 찾기", "hint": "TMDB", "type": "search",
                             "placeholder": "작품 이름", "grow": True},
                            {"name": "episode", "label": "회차", "type": "number", "placeholder": "1", "min": 1}],
                 "note": "작품을 고르면 출연진과 배우 사진을 불러와 등장인물 얼굴에 이름을 자동으로 붙여요.",
                 "time_note": ""},
        "tabs": ["shorts", "make", "characters", "review", "json"],
        "apply_stages": ["vlm", "highlights"],
        "shorts": {"layout": "drama", "pre_sec": 0.0, "post_sec": 0.0},
        "schema_major": 3,   # pipeline/drama/bundle.py
        "side_files": ["show", "faces", "cuts", "highlights", "run"],  # pipeline/drama/bundle.py files()
        "storage": "drama/{show}/{episode}",
        # 장면 = 컷. action · 감정은 vlm 단계 값 (pipeline/drama/vlm.py ACTIONS · EMOTIONS), intense = 강도 2 이상
        "scene_vocab": {"action": ["talk", "fight", "chase", "embrace", "cry", "shock", "walk", "look", "none"],
                        "role": ["on_screen", "speaker"],
                        "tags": ["tension", "joy", "sad", "anger", "fear", "intense"]},
        "scene_hint": ("'말하는' · '대화하는' 은 action talk (role 은 null: 말한 사람 이름은 아직 드물다). "
                       "웃는 · 기쁜 = joy, 긴장 = tension, 슬픈 = sad, 화난 = anger, 무서운 = fear 태그. "
                       "놀라는 = action shock. 안는 · 포옹 · 손잡는 = embrace, 우는 = cry, 걷는 = walk, 쳐다보는 = look."),
        "scene_labels": {"talk": "대화", "fight": "몸싸움", "chase": "추격", "embrace": "포옹", "cry": "울음", "shock": "놀람",
                         "walk": "걷기", "look": "바라봄", "none": "", "on_screen": "화면", "speaker": "말함",
                         "tension": "긴장", "joy": "기쁨", "sad": "슬픔", "anger": "분노", "fear": "두려움", "intense": "격함"},
    },
}
DEFAULT_GENRE = "lol"
DEFAULT_UPLOAD_GENRE = "drama"  # 영상 올리기 화면에서 처음 고른 장르


def check(genre: str, stages: list[str]) -> None:
    """장르에서 못 돌리는 단계가 있으면 ValueError."""
    if genre not in GENRES:
        raise ValueError(f"모르는 장르: {genre}")
    bad = [s for s in stages if s not in GENRES[genre]["stages"]]
    if bad:
        raise ValueError(f"{genre} 에서 돌릴 수 없는 단계: {bad}")


def module_of(genre: str, stage: str) -> str | None:
    """장르가 바꾼 단계 모듈 (없으면 None → 기본 모듈)."""
    return GENRES.get(genre, {}).get("modules", {}).get(stage)


def stage_params(genre: str, context: dict | None, params: dict | None) -> dict[str, dict]:
    """장르 기본 설정 < context 에서 온 설정 < 직접 준 params 순으로 합친 단계별 설정."""
    out: dict[str, dict] = {s: dict(v) for s, v in GENRES.get(genre, {}).get("defaults", {}).items()}
    for stage, values in _from_context(genre, context or {}).items():
        out.setdefault(stage, {}).update(values)
    for stage, values in (params or {}).items():
        out.setdefault(stage, {}).update(values)
    return out


def _from_context(genre: str, c: dict) -> dict[str, dict]:
    if genre == "lol":
        out: dict[str, dict] = {}
        if c.get("match") is not None or c.get("set") is not None:
            out["header"] = {"match": c.get("match"), "set": c.get("set")}
        if c.get("terms_extra"):
            out["asr"] = {"terms_extra": c["terms_extra"]}
        return out
    if genre == "drama":
        return {"header": {"tmdb_query": c.get("tmdb_query"), "episode": c.get("episode")}}
    return {}


def stage_info(genre: str, stage: str) -> dict:
    """단계 이름·설명 (장르가 바꾼 것 우선). {label, note, run_label}"""
    base = {"label": stage, "note": "", **STAGE_INFO.get(stage, {})}
    base.update(GENRES.get(genre, {}).get("stage_info", {}).get(stage, {}))
    base.setdefault("run_label", base["label"])
    return base


def ordered_stages(genre: str) -> list[str]:
    """장르 단계를 실행 순서(pipeline/stages.py STAGES)로."""
    from pipeline.stages import STAGES

    return [s for s in STAGES if s in GENRES[genre]["stages"]]


def export() -> dict:
    """api·ui 가 읽는 장르 정의 전체 (MinIO config/genres.json). 단계 모듈·기본 설정처럼 analyzer 안에서만 쓰는 것은 뺀다."""
    out = []
    for key, g in GENRES.items():
        stages = ordered_stages(key)
        out.append({"key": key, "label": g["label"], "clue": g["clue"], "stages": stages,
                    "stage_info": {s: stage_info(key, s) for s in stages},
                    "form": g["form"], "tabs": g["tabs"], "apply_stages": g["apply_stages"], "shorts": g["shorts"],
                    "schema_major": g["schema_major"], "side_files": g["side_files"], "storage": g["storage"], "scene_vocab": g["scene_vocab"], "scene_labels": g["scene_labels"], "scene_hint": g["scene_hint"],
                    "context_keys": CONTEXT_KEYS[key], "upload_default": key == DEFAULT_UPLOAD_GENRE})
    return {"version": 1, "default": DEFAULT_GENRE, "default_upload": DEFAULT_UPLOAD_GENRE, "genres": out}


# 장르마다 요청 context 에 받는 칸 (api/jobs/schemas.py 와 같아야 한다)
CONTEXT_KEYS = {"lol": ["match", "set", "terms_extra", "review"],
                "drama": ["tmdb_query", "episode", "review"]}  # review: 사람 검수 전체 (단계 설정이 아님, pipeline/review.py)


def slug(value) -> str:
    """저장 경로 한 칸: 소문자, 글자·숫자 밖은 -, 앞뒤 - 없음 ("Grand final: GEN vs HLE" → grand-final-gen-vs-hle).
    한글은 그대로 둔다 ("100일의 거짓말" → 100일의-거짓말)."""
    text = re.sub(r"[^\w]+", "-", str(value).strip().lower(), flags=re.UNICODE).strip("-_")
    return text or "unknown"


def bundle_key(genre: str, header: dict, work_name: str) -> str:
    """최종 analyzer.json 의 MinIO 위치. 장르 정의 storage 모양에 analyzer.json header 값을 채운다.
    맨 끝 칸은 영상 이름: 같은 경기·세트나 회차를 다른 영상(해설 언어, 구간 분석)으로 돌려도 서로 덮지 않는다 (12-04 코드 리뷰).
    header 에서 경기·작품 정보를 못 찾으면 <장르>/_unsorted/<영상 이름>/.

    lol:   lol/<리그>/<연도-경기 이름>/set<세트>/<영상 이름>/analyzer.json   (op.gg 경기 정보, header.context.match)
    drama: drama/<작품>/ep<회차 2자리>/<영상 이름>/analyzer.json            (header.show)
    """
    values: dict[str, str] = {}
    if genre == "lol":
        m = ((header or {}).get("context") or {}).get("match") or {}
        values = {"league": slug(m["league"]) if m.get("league") else None,
                  "match": slug(f"{m['year']}-{m['name']}" if m.get("year") else m["name"]) if m.get("name") else None,
                  "set": f"set{m['set']}" if m.get("set") else None}
    elif genre == "drama":
        show = (header or {}).get("show") or {}
        values = {"show": slug(show["name"]) if show.get("name") else None,
                  "episode": f"ep{int(show['episode']):02d}" if show.get("episode") else None}
    pattern = GENRES.get(genre, {}).get("storage") or f"{genre}/{{work}}"
    names = re.findall(r"{(\w+)}", pattern)
    if any(not values.get(n) for n in names):  # 경기·작품 정보가 없으면 영상 이름 한 칸
        return f"{genre}/_unsorted/{slug(work_name)}/analyzer.json"
    return f"{pattern.format(**values)}/{slug(work_name)}/analyzer.json"
