"""드라마 추천 장면 (highlights 단계): LLM 이 회차 대사 전체를 읽고 하이라이트 장면(대사 범위)·제목·순위를 고르고, 코드가 검사한다.

LoL shorts 와 달리 미리 고른 후보가 없다 (경기 이벤트가 없음). 입력은 analyzer.json(드라마)의 대사 · 말한 사람 · 등장인물.
영상은 읽지 않는다. LLM 은 회차당 한 번, 같은 입력·모델·프롬프트 버전이면 지난 응답을 다시 쓴다 (work/highlights_llm.json).

검사 (코드가 고치거나 표시)
- 고침: 대사 번호가 없거나 순서가 틀림 → 그 장면 버림 · 앞 순위 장면과 겹침 → 버림 · 제목 규칙(TITLE_MAX 자 이내,
  이모지·#·"공식" 없음, 겹치지 않음) → 걸린 제목 버림, 다 버려지면 자동 제목("<말 많이 한 배역> 장면")
- 표시만(warnings): 길이가 min_sec 보다 짧음 · SHORTS_MAX_SEC(3분) 넘음
구간은 대사 앞뒤 LINE_PAD_SEC 를 더한 뒤 장면 컷 경계로 넓힌다 (말·화면이 중간에 끊기지 않게).
LLM 이 없거나 실패하면 후보 없이 error 만 남긴다 (드라마는 규칙으로 고를 신호가 없다).
"""

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from pipeline import llm
from pipeline.drama import bundle
from pipeline.io import save_stage, stage_path
from pipeline.schema import DramaHighlight, HighlightsResult

log = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
TITLE_MAX = 15
LINE_PAD_SEC = 0.5
SHORTS_MAX_SEC = 180.0
BANNED = ("공식", "#")
EMOJI_RE = re.compile("[\U0001F000-\U0001FFFF☀-➿️]")

DEFAULT_PARAMS = {
    "max_scenes": 5,     # 고를 장면 수 (최대)
    "min_sec": 15.0,     # 이보다 짧으면 표시
    "max_sec": 90.0,     # LLM 에 주는 장면 길이 기준 (넘어도 버리지 않음)
    "use_llm": True,
    "llm_model": llm.DEFAULT_MODEL,
}

SYSTEM_PROMPT = """너는 드라마 하이라이트 편집자다. 입력은 드라마 한 회차(또는 그 일부)의 대사 목록(JSON)이다.
시청자가 짧은 영상으로 보고 싶어 할 장면을 골라, 장면마다 (1) 어디서부터 어디까지(대사 번호), (2) 제목, (3) 순위를 정해
지정한 JSON 으로만 답한다.

[입력에서 알아 둘 것]
- lines: {id, t(시작 초), d(길이 초), speaker(말한 배역, 모르면 null), text}. 받아쓰기라 오타와 잘못 들은 이름이 있다.
- speaker 는 화면에 한 사람만 보일 때만 채워져 있어 대부분 null 이다. 말투·내용으로 누가 말하는지 짐작해도 된다.
- characters 는 이 회차에 얼굴이 나온 인물(배역 · 배우)이다. 이름은 여기 있는 배역 이름만 쓴다.

[고르기]
- 이야기가 움직이는 장면: 갈등·대립, 비밀이 드러남, 고백·감정이 터짐, 반전, 웃긴 장면, 회차의 첫 만남이나 마지막 장면.
- 한 장면은 하나의 상황이 시작해서 끝날 때까지다. 대화 중간에서 시작하거나 끝내지 않는다.
- 길이는 대략 <MIN_SEC>~<MAX_SEC>초. 장면끼리 겹치지 않는다. 최대 <MAX_SCENES>개, 좋은 장면이 적으면 적게 고른다.
- start_line · end_line 은 lines.id 이고 start_line ≤ end_line.

[제목]
- 한국어, 공백 포함 <TITLE_MAX>자 이내, 3개. 첫 번째가 가장 좋은 것.
- 배역 이름 + 무슨 일인지 한 마디. 예: "가경의 첫 거짓말", "태웅의 경고". 대사에 없는 사건을 지어내지 않는다.
- 이모지 · 해시태그 · "공식" 같은 표현은 쓰지 않는다.

[순위] 1이 가장 좋다. 순위는 겹치지 않는다. reason 에 한 줄로 이유를 쓴다."""

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"scenes": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {"rank": {"type": "INTEGER"}, "start_line": {"type": "INTEGER"}, "end_line": {"type": "INTEGER"},
                       "titles": {"type": "ARRAY", "items": {"type": "STRING"}}, "reason": {"type": "STRING"}},
        "required": ["rank", "start_line", "end_line", "titles", "reason"]}}},
    "required": ["scenes"],
}


def run(video: Path, work_dir: Path, params: dict | None = None) -> Path:
    """work/highlights.json 을 만든다. asr 결과가 있어야 한다 (등장인물은 있으면 이름을 쓴다)."""
    p = {**DEFAULT_PARAMS, **(params or {})}
    if not stage_path(work_dir, "asr").exists():
        raise FileNotFoundError("highlights 는 work/asr.json 이 필요합니다 (asr 단계 먼저)")
    data = bundle.build(work_dir)  # 사람 검수(고친 컷 · 대사)를 적용한 analyzer.json
    p["review"] = {k: v for k, v in ((data.get("header") or {}).get("review") or {}).items() if k != "removed_lines"}
    if p["review"].get("cut_fixes") or any((p["review"].get("lines") or {}).values()):
        log.info("highlights: 사람 검수 적용 %s", p["review"])
    people = bundle.characters(work_dir)
    inp = build_input(data, people)
    work = work_dir / "work"
    prev_path = work / "highlights_llm.json"
    previous = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else None
    rec = call(inp, p, previous)
    rec["input"] = inp
    rec["candidates"] = decide(data, people, (llm.parse_json(rec["raw_response"]) or {}).get("scenes") or [] if rec["raw_response"] else [], p)
    prev_path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    if rec["error"]:
        log.warning("highlights: %s", rec["error"])
    else:
        log.info("highlights: LLM %s%s → 장면 %d, 토큰 %s", rec["model"], " (지난 응답 재사용)" if rec["reused"] else "",
                 len(rec["candidates"]), {k: v for k, v in rec["usage"].items() if k.endswith("TokenCount")})
    result = HighlightsResult(candidates=[DramaHighlight(**c) for c in rec["candidates"]], model=rec["model"], error=rec["error"])
    return save_stage(work_dir, "highlights", result, {k: v for k, v in p.items()} | {"prompt_version": PROMPT_VERSION})


def build_input(data: dict, people: list[dict]) -> dict:
    """analyzer.json(드라마) + 얼굴로 찾은 인물(bundle.characters) → LLM 입력 {show, characters, lines}. 말한 사람은 배역 이름으로.
    대사 번호는 시간순 1, 2, … (numbered): 사람이 추가한 대사(added-NNN)도 순서대로 들어가게. 검수가 없으면 ASR 번호와 같다."""
    h = data.get("header") or {}
    roles = {c["id"]: c.get("role") or c.get("actor") for c in people}
    lines = [{"id": n, "t": round(f["from_sec"], 1), "d": round(f["to_sec"] - f["from_sec"], 1),
              "speaker": roles.get((f.get("speaker") or {}).get("id")),
              "text": bundle.line_text(f)}  # 사람이 고친 문장 > 일본어 등은 화면 한국어 자막
             for n, (_, f) in numbered(data).items()]
    show = h.get("show") or {}
    return {"show": {"name": show.get("name"), "episode": show.get("episode")},
            "characters": [{"role": c.get("role"), "actor": c.get("actor")} for c in people],
            "lines": lines}


def numbered(data: dict) -> dict[int, tuple[str, dict]]:
    """{LLM 대사 번호: (analyzer.json 대사 id, fields)} 시작 시각 순 1부터."""
    nodes = sorted(((ln["id"], ln["fields"]) for cut in data.get("segments") or [] for ln in cut.get("children") or []),
                   key=lambda x: x[1]["from_sec"])
    return {i + 1: x for i, x in enumerate(nodes)}


def call(inp: dict, p: dict, previous: dict | None = None, client=None) -> dict:
    """LLM 을 부른다 (같은 입력이면 지난 응답 재사용). → 기록 {model, prompt_version, input_hash, raw_response, usage, reused, error}."""
    system = (SYSTEM_PROMPT.replace("<MIN_SEC>", str(int(p["min_sec"]))).replace("<MAX_SEC>", str(int(p["max_sec"])))
              .replace("<MAX_SCENES>", str(p["max_scenes"])).replace("<TITLE_MAX>", str(TITLE_MAX)))
    text = json.dumps(inp, ensure_ascii=False, separators=(",", ":"))
    model = p["llm_model"]
    input_hash = hashlib.sha256(f"{PROMPT_VERSION}|{model}|{system}|{text}".encode()).hexdigest()[:16]
    out = {"model": model, "prompt_version": PROMPT_VERSION, "input_hash": input_hash,
           "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "raw_response": None, "usage": {}, "reused": False, "error": None}
    if not inp["lines"]:
        out["error"] = "대사가 없어 고를 장면이 없음"
    elif previous and previous.get("input_hash") == input_hash and previous.get("raw_response"):
        out.update(raw_response=previous["raw_response"], usage=previous.get("usage", {}), reused=True,
                   created_at=previous.get("created_at", out["created_at"]))
    elif not p["use_llm"]:
        out["error"] = "LLM 을 부르지 않음 (use_llm 꺼짐)"
    elif client is not None or llm.available():
        try:
            out["raw_response"], out["usage"] = (client or llm.Gemini(model)).generate_json(system, text, RESPONSE_SCHEMA)
        except Exception as e:  # 연결 실패, 키 오류
            out["error"] = f"LLM 호출 실패: {e}"
    else:
        out["error"] = "GEMINI_API_KEY 가 없어 LLM 을 부르지 않음"
    if out["raw_response"] and llm.parse_json(out["raw_response"]) is None:
        out["error"] = "응답을 읽지 못함"
    return out


def decide(data: dict, people: list[dict], answers: list[dict], p: dict | None = None) -> list[dict]:
    """LLM 답 → 검사한 최종 장면 (DramaHighlight 모양, 순위 순). 버린 장면은 넣지 않는다."""
    p = {**DEFAULT_PARAMS, **(p or {})}
    cuts = data.get("segments") or []
    nums = numbered(data)
    lines = {n: f for n, (_, f) in nums.items()}
    roles = {c["id"]: c.get("role") or c.get("actor") for c in people}
    ordered = sorted((a for a in answers if isinstance(a, dict)), key=lambda a: (a.get("rank") or 999))
    out, used_titles, spans = [], set(), []
    for a in ordered:
        sl, el = lines.get(a.get("start_line")), lines.get(a.get("end_line"))
        if not sl or not el or sl["from_sec"] > el["from_sec"]:
            log.info("highlights: 대사 %s~%s 이 없거나 순서가 틀려 버림", a.get("start_line"), a.get("end_line"))
            continue
        start, end = _snap(cuts, sl["from_sec"] - LINE_PAD_SEC, el["to_sec"] + LINE_PAD_SEC)
        if any(start < b and a0 < end for a0, b in spans):
            log.info("highlights: 대사 %s~%s 이 앞 순위 장면과 겹쳐 버림", a["start_line"], a["end_line"])
            continue
        spans.append((start, end))
        in_span = [c for c in cuts if c["fields"]["from_sec"] < end and c["fields"]["to_sec"] > start]
        chars = list(dict.fromkeys(x["id"] for c in in_span for x in c["fields"].get("characters") or []))
        warnings = []
        if end - start < p["min_sec"]:
            warnings.append(f"{end - start:.0f}초, 짧음 ({p['min_sec']:.0f}초 미만)")
        if end - start > SHORTS_MAX_SEC:
            warnings.append(f"{end - start:.0f}초, 쇼츠(3분)로는 못 올림")
        titles, dropped = _titles(a.get("titles") or [], used_titles)
        span_lines = [f for i, f in lines.items() if a["start_line"] <= i <= a["end_line"]]
        title = titles[0] if titles else auto_title(span_lines, roles, len(out) + 1)
        used_titles.add(title)
        if dropped:
            warnings.append("버린 제목: " + ", ".join(dropped) + ("" if titles else " → 자동 제목"))
        out.append({"id": bundle.hl_id(len(out) + 1), "rank": len(out) + 1, "start_sec": round(start, 3), "end_sec": round(end, 3),
                    "duration_sec": round(end - start, 3), "line_ids": [nums[a["start_line"]][0], nums[a["end_line"]][0]],
                    "cuts": [c["id"] for c in in_span], "characters": chars, "title": title, "titles": titles or [title],
                    "reason": a.get("reason") or "", "source": "llm+fixed" if dropped else "llm", "warnings": warnings})
        if len(out) >= p["max_scenes"]:
            break
    return out


def _snap(cuts: list[dict], a: float, b: float) -> tuple[float, float]:
    """[a, b] 를 걸친 컷의 경계로 넓힌다 (컷이 없으면 그대로, 0 아래로는 안 감)."""
    a, b = max(0.0, a), b
    for c in cuts:
        f = c["fields"]
        if f["from_sec"] <= a < f["to_sec"]:
            a = f["from_sec"]
        if f["from_sec"] < b <= f["to_sec"]:
            b = f["to_sec"]
    return a, b


def _titles(raw: list, used: set) -> tuple[list[str], list[str]]:
    keep, dropped = [], []
    for t in raw:
        t = (t or "").strip()
        why = None
        if not t:
            why = "빈 제목"
        elif len(t) > TITLE_MAX:
            why = f"{len(t)}자"
        elif EMOJI_RE.search(t) or any(b in t for b in BANNED):
            why = "이모지·해시태그·공식 표현"
        elif t in keep or t in used:
            why = "겹침"
        if why:
            dropped.append(f"'{t}'({why})")
        else:
            keep.append(t)
    return keep, dropped


def auto_title(span_lines: list[dict], roles: dict, n: int) -> str:
    """자동 제목: 구간에서 말을 가장 많이 한 배역 + "장면", 모르면 "장면 n"."""
    count: dict[str, int] = {}
    for f in span_lines:
        r = roles.get((f.get("speaker") or {}).get("id"))
        if r:
            count[r] = count.get(r, 0) + 1
    if count:
        role = max(count, key=count.get).split("/")[0].strip()
        t = f"{role} 장면"
        if len(t) <= TITLE_MAX:
            return t
    return f"장면 {n}"
