"""analyzer.json (드라마, schema_version "3.6.0"): 영상·작품 기본 정보(header)와 본문(장면 → 대사)만 둔다.
analyzer.json 은 분석 원본 그대로다. 사람 검수(pipeline/review.py, work/review.json)가 있으면 그것을 적용한 같은 모양을
analyzer_fix.json 에 따로 쓴다 (12-06, 3.6.0): 장면은 고친 컷, 대사는 고친 문장 · 시간, 지운(합친) 대사는 빼고 사람이 추가한 대사는 넣는다.
vlm · voice · highlights 는 build() 로 고친 것을 그때 만들어 읽고, scene_index · api 는 analyzer_fix.json(없으면 analyzer.json)을 읽는다.

    {schema_version: "3.6.0", created_at,
     header:   {video: {id, genre: "drama", range: {from_sec, to_sec}},
                show:  {tmdb_id, name, episode, episode_title},
                review: (analyzer_fix.json 에만) {cut_fixes, lines: {fixed, removed, added, stale}, removed_lines: [지운 대사
                         ASR 그대로 {id, from_sec, to_sec, language, text, merged_into}]}  (적용 집계. api 검수 화면이 지운 대사를 보여 줄 때),
                segment_types: 필드 설명서},
     segments: [cut{id, type, fields, children: [line{id, type, fields}]}]  시간순}

본문 밖 정보는 analyzer.json 옆 파일로 따로 낸다 (12-02, 3.5.0. 전에는 header 에 단계마다 붙였다):
    show.json        TMDB 작품(줄거리 포함) · 출연진 {show, cast, error}     → api DramaEpisode · Cast
    faces.json       얼굴로 찾은 인물 + 장면별 얼굴 {faces: [...]}            → api Face · MinIO
    cuts.json        segments 단계가 감지한 원래 전환 {range, transitions}    → api 컷 검수 (사람이 고치기 전)
    highlights.json  추천 장면 {highlights: [...]}                           → api 14번
    run.json         단계 상태 {stages: [{stage, status, elapsed_sec, error}]} → api 2번 단계 화면
토큰 사용량·자세한 오류는 work/*.json · job.log 에만 둔다.

id 는 사람이 읽기 쉽게 종류-번호: cut-003 · line-046 · tr-012 · voice-03 · hl-1 · char-<TMDB 배우 id>.
다른 곳에서 가리킬 때도 같은 문자열을 쓴다. 인물은 마지막에 {id, name}(name = 배역 이름 앞부분, 없으면 배우, 모르면 null)으로
바꿔 json 만 봐도 누구인지 보이게 한다 (api 는 id 로 DB 출연진과 잇는다).
안 돌린 단계의 칸은 빼지 않고 null 로 둔다.

cut.fields   from_sec · to_sec
             transition_in  이 장면으로 들어온 전환 {id, kind(cut · dissolve · wipe), black, source(auto · human)}, 영상 시작이면 null.
                            id 는 cuts.json 의 원래 전환 (사람이 추가한 전환이면 null)
             characters     이 장면에 얼굴이 나온 인물 [{id, name}]
             vision         화면 설명 {desc, action, emotion, intensity, same_as_prev} (vlm 단계). 컷 시각이 vlm 때와 다르면 null
line.fields  from_sec · to_sec · language · text (사람이 고쳤으면 고친 값, 교정했으면 raw · fixes)
             asr         사람이 문장·시간을 고쳤으면 ASR 원래 값 {text, from_sec, to_sec}, 아니면 없음
             source      사람이 추가한 대사면 "human" (+ added_id, id 는 added-NNN), ASR 대사는 없음
             subtitle    한국어가 아닌 대사의 화면 한국어 자막 {text, score} (subtitles 단계), 없으면 null
             speaker     말한 사람 {id, name, source, score}, 모르면 null.
                         source: human(사람이 정함) > voice(목소리 묶음 이름) > face(화면에 한 명). 다시 정리할 때마다 새로 쓴다
             on_screen   대사가 나오는 동안 화면에 있던 인물 [{id, name}] (얼굴 등장 시각 times 가 있을 때만.
                         얼굴 검사가 sample_fps 간격이라 대사 앞뒤로 검사 간격의 절반씩 넓혀 본다)
             voice_group 목소리 묶음 id (voice 단계), 없으면 null
장면은 segments 단계의 컷이다. 사람이 고친 컷(review.cut_fixes)이 있으면 그것을 적용한 컷이다 (pipeline/game/cut_fixes.py).
cuts.json 은 원래 전환 그대로 (컷 검수가 이 번호로 저장).
장면에 나온 인물은 얼굴이 잡힌 시각(times)으로 정한다 (characters 의 segment_ids 는 원래 구간 번호라서).
사람이 다른 배우로 고친 얼굴 묶음(review.faces person_id)은 장면 인물 · 화면 인물 · 얼굴 · 목소리로 정한 말한 사람 모두 고친 배우다 (faces.json 은 원래 id).
사람이 뺀 구간(review.faces removed)에서는 그 얼굴 묶음이 잡히지 않은 것으로 본다 (얼굴 시각 times 가 있는 결과만).
대사는 시작 시각이 든 장면에, 장면 사이(전환 구간)면 바로 앞 장면, 첫 장면 앞이면 첫 장면에 넣는다.
화면 기준 말한 사람(face): 대사 중 화면에 맞춘 인물이 한 명뿐이고 단역(못 맞춘 얼굴)도 없으면 그 사람,
score 는 대사 시간 동안 그 사람 얼굴이 보인 비율. 반응 숏(듣는 사람 얼굴)이면 틀릴 수 있다.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from pipeline import review
from pipeline.bundle_parts import load as _load, stages_done, stages_failed
from pipeline.genres import GENRES

SCHEMA_VERSION = "3.6.0"  # analyzer.json 드라마 스키마 (semver, LoL 과 따로 관리)
SHOW_KEYS = ("tmdb_id", "name", "episode", "episode_title")  # analyzer.json header.show (작품 기본 정보)
SHOW_FILE_KEYS = ("tmdb_id", "name", "episode", "query", "genres", "overview", "episode_title", "episode_overview")  # show.json
PART_FILES = ("show", "faces", "cuts", "highlights", "run")  # analyzer.json 옆에 내는 파일 (<이름>.json)

SEGMENT_TYPES = {
    "cut": {
        "description": "장면 전환(cut · dissolve · wipe) 사이의 연속 장면",
        "fields": {
            "from_sec": {"type": "float"}, "to_sec": {"type": "float"},
            "transition_in": {"type": "object", "description": "이 장면으로 들어온 전환 {id(cuts.json, 사람이 추가했으면 null), "
                                                              "kind cut · dissolve · wipe, black, source auto · human}. 영상 시작이면 null"},
            "characters": {"type": "list[object]", "description": "이 장면에 얼굴이 나온 인물 [{id(char-<TMDB 배우 id>), name}]"},
            "vision": {"type": "object", "description": "화면 설명 (vlm 단계, Gemini) {desc 한 줄, action, emotion, "
                                                       "intensity 0~3, same_as_prev}. 없으면 null"},
        },
        "allowed_children": {"line": None},
    },
    "line": {
        "description": "대사 한 줄 (받아쓰기)",
        "fields": {
            "from_sec": {"type": "float"}, "to_sec": {"type": "float"},
            "language": {"type": "string", "description": "ko · ja · en"},
            "text": {"type": "string", "description": "문장 (사람이 고쳤으면 고친 문장)"},
            "asr": {"type": "object", "description": "사람이 문장·시간을 고쳤을 때 ASR 원래 값 {text, from_sec, to_sec}"},
            "source": {"type": "string", "description": "사람이 추가한 대사면 human (added_id 같이). ASR 대사는 없음"},
            "raw": {"type": "string", "description": "고유명사 교정 전 원문 (교정했을 때만)"},
            "fixes": {"type": "list[object]", "description": "교정 내역 (교정했을 때만)"},
            "subtitle": {"type": "object", "description": "한국어가 아닌 대사의 화면 한국어 자막 {text, score 0~1} (subtitles 단계). 없으면 null"},
            "speaker": {"type": "object", "description": "말한 사람 {id, name, source human · voice · face, score 0~1}. 모르면 null"},
            "on_screen": {"type": "list[object]", "description": "대사가 나오는 동안 화면에 있던 인물 [{id, name}]"},
            "voice_group": {"type": "string", "description": "목소리 묶음 id voice-NN (voice 단계). 없으면 null"},
        },
        "allowed_children": {},
    },
}


def char_id(tmdb_person_id: int) -> str:
    """인물 id. 같은 배우는 회차가 달라도 같은 id."""
    return f"char-{tmdb_person_id}"


def cut_id(n: int) -> str:
    return f"cut-{n:03d}"


def line_id(n: int) -> str:
    return f"line-{n:03d}"


def added_line_id(n: int) -> str:
    """사람이 추가한 대사 (api LineAdded 번호)."""
    return f"added-{n:03d}"


def line_text(f: dict) -> str:
    """LLM 에 보낼 대사 문장: 사람이 고쳤거나 추가한 문장 → (한국어가 아닌 대사면) 화면 한국어 자막 → 받아쓰기."""
    if f.get("source") == "human" or (f.get("asr") and f["asr"]["text"] != f["text"]):
        return f["text"]
    return (f.get("subtitle") or {}).get("text") or f.get("text") or ""


def tr_id(n: int) -> str:
    return f"tr-{n:03d}"


def voice_id(n: int) -> str:
    return f"voice-{n:02d}"


def hl_id(n: int) -> str:
    return f"hl-{n}"


def num(ref) -> int:
    """"line-046" · "cut-66" · 46 → 46."""
    return int(str(ref).rsplit("-", 1)[-1])


def person_name(c: dict) -> str | None:
    """배역 이름 "이가경 / 금서희" → "이가경" (없으면 배우, 둘 다 없으면 None)."""
    return ((c.get("role") or c.get("actor") or "").split("/")[0]).strip() or None


def show(work_dir: Path, meta: dict | None = None) -> dict:
    """작품 정보 전부 (show.json · vlm 작품 설명용, 줄거리 포함). meta 는 {show, cast} (안 주면 work/header.json)."""
    meta = _meta(work_dir, meta)
    return {k: v for k, v in (meta.get("show") or {}).items() if k in SHOW_FILE_KEYS}


def characters(work_dir: Path, meta: dict | None = None) -> list[dict]:
    """이 회차에 얼굴로 찾은 인물 [{id, tmdb_person_id, actor, role}] (vlm · highlights 가 이름으로 쓴다). 배우를 못 맞춘 얼굴은 뺀다."""
    meta = _meta(work_dir, meta)
    cast = {c["tmdb_person_id"]: c for c in meta.get("cast") or []}
    faces = (_load(work_dir / "work", "characters") or {}).get("faces") or []
    return [{"id": char_id(f["tmdb_person_id"]), "tmdb_person_id": f["tmdb_person_id"],
             "actor": cast.get(f["tmdb_person_id"], {}).get("actor"), "role": cast.get(f["tmdb_person_id"], {}).get("role")}
            for f in faces if f.get("tmdb_person_id") is not None]


def _meta(work_dir: Path, meta: dict | None) -> dict:
    if meta is not None:
        return meta
    h = _load(work_dir / "work", "header") or {}
    return {"show": h.get("show") or {}, "cast": h.get("cast") or []}


def build(work_dir: Path, meta: dict | None = None, review: dict | None = None, voice: bool = True) -> dict:
    """드라마 단계 결과 → 검수를 적용한 analyzer.json (= analyzer_fix.json, 검수가 없으면 원본과 같음). 원본은 build(review=review.EMPTY).

    Args:
        work_dir: 회차 작업 디렉터리 (work/ 아래 단계 결과).
        meta: {show, cast}. 안 주면 work/header.json (드라마 header 단계 결과).
        review: 사람 검수 {cut_fixes, lines, added}. 안 주면 work/review.json (pipeline/review.load).
        voice: False 면 목소리 결과를 섞지 않는다 (voice 단계가 얼굴로만 정한 말한 사람을 볼 때).
    """
    return _assemble(work_dir, meta, review, voice)[0]


def files(work_dir: Path, meta: dict | None = None) -> dict[str, dict | None]:
    """결과 폴더에 쓸 파일 전부 {"analyzer.json": 원본, "analyzer_fix.json": 검수 적용(검수가 없어도 늘, 원본과 같은 내용),
    "show.json": …, "faces.json": …, "cuts.json": …, "highlights.json": …, "run.json": …}. 옆 파일은 원본 기준."""
    data, parts = _assemble(work_dir, meta, dict(review.EMPTY), True)
    fix = _assemble(work_dir, meta, review.load(work_dir / "work"), True)[0]  # 늘 만든다 (검수가 없으면 원본과 같은 내용, 12-06)
    return {"analyzer.json": data, review.FIX_BUNDLE: fix, **{f"{k}.json": parts[k] for k in PART_FILES}}


def _assemble(work_dir: Path, meta: dict | None, rv: dict | None, voice: bool) -> tuple[dict, dict]:
    """(analyzer.json, 옆 파일 {show, faces, cuts, highlights, run})."""
    work = work_dir / "work"
    header_raw = _load_result(work, "header") or {}
    meta = _meta(work_dir, meta)
    pre, seg = _load(work, "preprocess") or {}, _load(work, "segments") or {}
    asr, chars = _load(work, "asr") or {}, _load(work, "characters") or {}
    vlm = _load_result(work, "vlm")  # 일부 묶음이 실패(error)해도 받은 컷 설명은 붙인다
    subs = {s["line_id"]: s for s in (_load(work, "subtitles") or {}).get("lines") or [] if s.get("text")}
    start = pre.get("range_start_sec") or 0.0
    if rv is None:
        rv = review.load(work)
    fixed, cut_info = review.segments(seg, rv)
    cut_src = fixed or seg  # 장면은 고친 컷, cuts.json 은 원래 전환
    segments = cut_src.get("segments") or []
    end = pre.get("duration_sec") or max((s["end_sec"] for s in segments), default=start)
    rng = {"from_sec": start, "to_sec": end}

    all_faces = chars.get("faces", [])
    faces = [f for f in all_faces if f.get("tmdb_person_id") is not None]  # faces.json 은 원래 배우 id 그대로 (api 얼굴 검수가 이 id 로 저장)
    extras = [f for f in all_faces if f.get("tmdb_person_id") is None]
    moved = review.face_map(rv)  # 사람이 고친 등장인물: 이 얼굴 묶음은 사실 다른 배우
    gone = review.face_cuts(rv)  # 사람이 뺀 얼굴: 이 구간에서는 이 얼굴 묶음이 아님 (잡힌 시각 times 에서 뺀다)
    people = [{**f, "tmdb_person_id": moved.get(f["tmdb_person_id"], f["tmdb_person_id"]),
               **({"times": [t for t in f.get("times") or [] if not any(a <= t < b for a, b in gone[f["tmdb_person_id"]])]}
                  if f["tmdb_person_id"] in gone and f.get("times") else {})} for f in faces]
    renamed = {char_id(a): char_id(b) for a, b in moved.items()}
    fps = chars.get("sample_fps") or 1.0

    trans = {t["id"]: t for t in cut_src.get("transitions") or []}
    # vlm 은 컷 시각으로 붙인다 (컷 번호는 고친 컷이면 바뀐다). 시각이 다르면(vlm 뒤에 컷을 고침) 붙이지 않는다
    seen = {_span_key(c["from_sec"], c["to_sec"]): {k: c.get(k) for k in VISION_KEYS}
            for c in (vlm or {}).get("cuts") or [] if c.get("desc")}
    segments = segments or [{"id": 1, "start_sec": start, "end_sec": end, "transition_in": None}]
    cuts = [{"id": cut_id(s["id"]), "type": "cut",
             "fields": {"from_sec": s["start_sec"], "to_sec": s["end_sec"],
                        "transition_in": _transition(trans.get(s.get("transition_in"))), "characters": [],
                        "vision": seen.get(_span_key(s["start_sec"], s["end_sec"]))},
             "children": []} for s in segments]
    by_segment = {s["id"]: c for s, c in zip(segments, cuts)}
    for f in people:  # 얼굴 수가 많은 사람 순으로 장면에 넣는다 (두 얼굴 묶음이 같은 배우면 한 번만)
        # 얼굴이 잡힌 시각(times)이 있으면 늘 시각으로 정한다: 고친 컷이든 아니든 같은 방식이어야
        # 컷 하나를 고쳤을 때 다른 컷의 인물이 바뀌지 않는다 (vlm 은 인물 이름이 바뀐 컷을 다시 묻는다)
        if f.get("times"):
            for c in cuts:
                if _hits(f, c["fields"]["from_sec"], c["fields"]["to_sec"] - 1e-6) and \
                        char_id(f["tmdb_person_id"]) not in c["fields"]["characters"]:
                    c["fields"]["characters"].append(char_id(f["tmdb_person_id"]))
            continue
        if fixed:  # 시각이 없는 옛 결과: 구간 번호가 바뀌었으므로 붙이지 않는다
            continue
        for sid in f.get("segment_ids") or []:
            if sid in by_segment and char_id(f["tmdb_person_id"]) not in by_segment[sid]["fields"]["characters"]:
                by_segment[sid]["fields"]["characters"].append(char_id(f["tmdb_person_id"]))

    # voice 결과는 대사 id 로 (예전 결과는 정수 번호 → line-NNN)
    voiced = {x["line_id"] if isinstance(x["line_id"], str) else line_id(x["line_id"]): x
              for x in ((_load_result(work, "voice") or {}).get("lines") or [])} if voice else {}
    fixed_lines, removed, line_info = review.lines(sorted(asr.get("lines", []), key=lambda x: x["start_sec"]), rv,
                                                   added_id=added_line_id)
    for ln in fixed_lines:
        node = _line(ln, people, extras, fps)
        orig = ln.get("asr") or ln  # 자막은 ASR 시각으로 읽었다
        sub = subs.get(ln["id"]) if ln.get("source") != "human" else None  # 한국어가 아닌 대사의 화면 한국어 자막 (subtitles 단계)
        # 읽은 시각이 이 대사 안일 때만 (asr 을 다시 돌리면 대사 번호가 새로 매겨져 예전 자막이 다른 대사를 가리킬 수 있다)
        if sub and sub.get("t") is not None and orig["start_sec"] - 0.05 <= sub["t"] <= orig["end_sec"] + 0.05:
            node["fields"]["subtitle"] = {"text": sub["text"], "score": sub["score"]}
        _apply_voice(node["fields"], ln, voiced.get(node["id"]), ln.get("human_speaker"), renamed)
        _cut_at(cuts, ln["start_sec"])["children"].append(node)

    _name_people(cuts, {char_id(c["tmdb_person_id"]): person_name(c) for c in meta.get("cast") or []})
    s = show(work_dir, meta)
    data = {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "header": {"video": {"id": work_dir.name, "genre": "drama", "range": rng},
                   "show": {k: s.get(k) for k in SHOW_KEYS},
                   **({"review": {"cut_fixes": cut_info, "lines": line_info,
                                  "removed_lines": [{"id": line_id(x["id"]), "from_sec": x["start_sec"], "to_sec": x["end_sec"],
                                                     "language": x.get("language"), "text": x["text"],
                                                     "merged_into": line_id(x["merged_into"]) if x.get("merged_into") else None}
                                                    for x in removed]}} if review.has(rv) else {}),
                   "segment_types": SEGMENT_TYPES},
        "segments": cuts,
    }
    names = GENRES["drama"]["stages"]
    elapsed = {x["stage"]: x.get("elapsed_sec") for x in stages_done(work, names)}
    errors = {x["stage"]: x["error"] for x in stages_failed(work, names)}
    parts = {
        "show": {"show": s, "cast": [{k: c.get(k) for k in ("tmdb_person_id", "actor", "role", "order", "photo_url")}
                                      for c in meta.get("cast") or []],
                 "error": header_raw.get("error")},
        "faces": {"faces": [{"id": char_id(f["tmdb_person_id"]), "tmdb_person_id": f["tmdb_person_id"],
                             **{k: f.get(k) for k in ("score", "scene_count")}, **_thumb(f),
                             "samples": [{"t": x["t"], "cut_id": _cut_at(cuts, x["t"])["id"], **_thumb(x)}
                                         for x in f.get("samples") or []]} for f in faces]},
        "cuts": {"range": rng, "transitions": [{"id": tr_id(t["id"]), **{k: t.get(k) for k in ("start_sec", "end_sec", "kind")},
                                                "black": bool(t.get("black"))} for t in seg.get("transitions") or []]},
        "highlights": {"highlights": [_highlight(h) for h in (_load(work, "highlights") or {}).get("candidates") or []]},
        "run": {"stages": [{"stage": n, "status": "failed" if n in errors else "done", "elapsed_sec": elapsed.get(n),
                            "error": errors.get(n)} for n in names if n in elapsed or n in errors]},
    }
    return data, parts


VISION_KEYS = ("desc", "action", "emotion", "intensity", "same_as_prev")


def _name_people(cuts: list[dict], names: dict[str, str | None]) -> None:
    """마지막 보정: 인물 id → {id, name} (장면 characters · 대사 on_screen · speaker). 이름은 출연진 배역 (모르면 null)."""
    who = lambda cid: {"id": cid, "name": names.get(cid)}
    for c in cuts:
        c["fields"]["characters"] = [who(x) for x in c["fields"]["characters"]]
        for ln in c["children"]:
            f = ln["fields"]
            f["on_screen"] = [who(x) for x in f["on_screen"]]
            if f["speaker"]:
                sp = f["speaker"]
                f["speaker"] = {"id": sp["id"], "name": names.get(sp["id"]), "source": sp["source"], "score": sp["score"]}


def _transition(t: dict | None) -> dict | None:
    """장면으로 들어온 전환 → {id, kind, black, source}. id 는 원래 전환 번호 (고친 컷은 cut_fixes 가 orig_id 로 남김)."""
    if not t:
        return None
    oid = t["orig_id"] if "orig_id" in t else t.get("id")
    return {"id": tr_id(oid) if oid is not None else None, "kind": t.get("kind"), "black": bool(t.get("black")),
            "source": t.get("source") or "auto"}


def _thumb(x: dict) -> dict:
    """썸네일: jpg 파일 경로(thumb_path, outputs/<영상>/ 기준). 옛 결과는 data URI(thumb_url)."""
    return {"thumb_path": x["thumb_path"]} if x.get("thumb_path") else {"thumb_url": x.get("thumb_url")}


def _highlight(h: dict) -> dict:
    """highlights 단계 후보 → highlights.json 한 줄. 옛 결과의 id(h1 · cut-66 · 정수 대사)도 지금 형식으로."""
    hid = str(h["id"])
    return {**h, "id": hid if hid.startswith("hl-") else hl_id(int(hid.lstrip("h"))),
            "line_ids": [x if isinstance(x, str) else line_id(x) for x in h.get("line_ids") or []],
            "cuts": [cut_id(num(c)) for c in h.get("cuts") or []]}


def _span_key(a: float, b: float) -> tuple[float, float]:
    return round(float(a), 2), round(float(b), 2)


def _load_result(work: Path, stage: str) -> dict | None:
    """work/<stage>.json 의 result (error 가 있어도 돌려준다, 파일이 없으면 None)."""
    path = work / f"{stage}.json"
    return json.loads(path.read_text(encoding="utf-8")).get("result") if path.exists() else None


def _cut_at(cuts: list[dict], t: float) -> dict:
    """시각 t 가 든 장면. 장면 사이면 바로 앞 장면, 첫 장면 앞이면 첫 장면."""
    target = cuts[0]
    for c in cuts:
        if c["fields"]["from_sec"] <= t:
            target = c
        else:
            break
    return target


def _apply_voice(fields: dict, ln: dict, v: dict | None, human: str | None, renamed: dict[str, str] | None = None) -> None:
    """말한 사람: 사람이 이 대사에 정한 이름 > 목소리 묶음 이름(사람·얼굴 표로 정함) > 얼굴(화면에 한 명). voice_group 도 붙인다.
    목소리 결과는 대사 시각이 같을 때만 쓴다 (asr 을 다시 돌려 대사가 바뀌면 voice 를 다시 돌릴 때까지 얼굴 방식).
    시각은 지금 대사(사람이 고친 시간)나 ASR 원래 시각 중 하나와 같으면 된다: voice 를 돈 뒤 사람이 시간만 고친 대사도
    목소리 묶음이 그대로 붙는다 (12-06). 얼굴로 정한 목소리 이름은 사람이 고친 등장인물(renamed)로 바꾼다."""
    if v is not None and not any(abs(v.get("start_sec", -1) - x["start_sec"]) <= 0.01 and abs(v.get("end_sec", -1) - x["end_sec"]) <= 0.01
                                 for x in (ln, ln.get("asr") or ln)):
        v = None  # 대사가 바뀜 (asr 을 다시 돌림) → voice 를 다시 돌릴 때까지 쓰지 않음
    if v is not None and v.get("group") is not None:
        fields["voice_group"] = voice_id(v["group"])
    if human:
        fields["speaker"] = {"id": human, "source": "human", "score": 1.0}
    elif v and v.get("speaker"):
        manual = v.get("source") == "human"
        sp = v["speaker"] if manual else (renamed or {}).get(v["speaker"], v["speaker"])
        fields["speaker"] = {"id": sp, "source": "human" if manual else "voice", "score": v.get("sim")}


def _line(ln: dict, faces: list[dict], extras: list[dict], fps: float) -> dict:
    fields = {"from_sec": ln["start_sec"], "to_sec": ln["end_sec"], "language": ln.get("language"), "text": ln["text"]}
    if ln.get("raw"):
        fields["raw"], fields["fixes"] = ln["raw"], ln.get("fixes", [])
    if ln.get("asr"):
        a = ln["asr"]
        fields["asr"] = {"text": a["text"], "from_sec": a["start_sec"], "to_sec": a["end_sec"]}
    if ln.get("source") == "human":
        fields["source"], fields["added_id"] = "human", ln["added_id"]
    a, b = ln["start_sec"] - 0.5 / fps, ln["end_sec"] + 0.5 / fps  # 검사 간격의 절반씩 넓힘 (짧은 대사도 검사 한 번은 들어오게)
    seen = {}
    for f in faces:  # 두 얼굴 묶음이 같은 배우(사람이 고침)면 잡힌 횟수를 더한다
        seen[char_id(f["tmdb_person_id"])] = seen.get(char_id(f["tmdb_person_id"]), 0) + _hits(f, a, b)
    on_screen = [c for c, n in seen.items() if n]
    speaker = None
    if len(on_screen) == 1 and not any(_hits(f, a, b) for f in extras):
        speaker = {"id": on_screen[0], "source": "face",
                   "score": round(min(1.0, seen[on_screen[0]] / max(1, round((b - a) * fps))), 2)}
    fields.update(subtitle=None, speaker=speaker, on_screen=on_screen, voice_group=None)
    return {"id": ln["id"] if isinstance(ln["id"], str) else line_id(ln["id"]), "type": "line", "fields": fields}


def _hits(face: dict, a: float, b: float) -> int:
    """[a, b] 안에서 이 얼굴이 검사에 잡힌 횟수 (characters 결과의 times)."""
    return sum(1 for t in face.get("times") or [] if a <= t <= b)
