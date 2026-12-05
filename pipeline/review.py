"""사람 검수를 한 곳에서 받아 적용한다 (12-06). analyzer.json 은 이것을 적용한 결과이고, 뒤 단계는 모두 analyzer.json 을 읽는다.

api 는 분석을 돌릴 때마다(9번 · 8번 · 숏폼에 반영) 지금 검수 전체를 context.review 로 넘긴다. run_pipeline 이 단계를 돌리기 전에
work/review.json 한 곳에 둔다 (단계마다 따로 받지 않는다). 단계 결과(work/<단계>.json)는 분석한 그대로 두고,
analyzer.json 을 만들 때(drama/bundle · game/bundle) 와 컷이 필요한 LoL context 단계만 여기서 적용한다.

    {"cut_fixes": [...],   사람이 고친 장면 전환 (pipeline/game/cut_fixes.py 형식, ui 컷 검수 19~22번)
     "lines": [{"line_id": 46, "asr_text": "ASR 원문", "text": "고친 문장" | null, "start_sec": 1.0 | null,
                "end_sec": 2.0 | null, "removed": false, "merged_into": null, "speaker": "char-1234" | null}],
                                       대사 검수 13 · 29 · 30번 (null 이면 ASR 값 그대로)
     "added": [{"added_id": 3, "start_sec": 1.0, "end_sec": 2.0, "text": "...", "speaker": "char-1234" | null}]}
                                       사람이 추가한 대사 26~28번

대사 수정은 그 번호 대사의 ASR 원문이 asr_text 와 같을 때만 적용한다 (asr 를 다시 돌려 번호가 바뀌면 낡은 수정, api 와 같은 기준).
"""

import json
from pathlib import Path

FILE = "review.json"
EMPTY = {"cut_fixes": [], "lines": [], "added": []}


def save(work_dir: Path, review: dict) -> None:
    """api 가 넘긴 검수를 work/review.json 에 둔다 (빠진 칸은 빈 목록)."""
    path = Path(work_dir) / "work" / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {k: list(review.get(k) or []) for k in EMPTY}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load(work: Path) -> dict:
    """지금 검수 {cut_fixes, lines, added}. review.json 이 없는 예전 결과는 예전에 받은 고친 컷만 (work/cut_fixes.json ·
    highlights.json params.cut_fixes)."""
    path = Path(work) / FILE
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8")) or {}
        return {k: data.get(k) or [] for k in EMPTY}
    return {**EMPTY, "cut_fixes": _old_cut_fixes(Path(work))}


def _old_cut_fixes(work: Path) -> list[dict]:
    path = work / "cut_fixes.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8")) or []
    old = work / "highlights.json"
    if not old.exists():
        return []
    return (json.loads(old.read_text(encoding="utf-8")).get("params") or {}).get("cut_fixes") or []


def segments(seg: dict | None, review: dict) -> tuple[dict | None, dict | None]:
    """segments 단계 결과에 고친 컷을 적용한 것과 집계. 고친 컷이 없거나 segments 가 없으면 (None, None)."""
    if not seg or not review.get("cut_fixes"):
        return None, None
    from pipeline.game import cut_fixes

    return cut_fixes.apply(seg, review["cut_fixes"])


def lines(asr_lines: list[dict], review: dict, added_id=None) -> tuple[list[dict], list[dict], dict]:
    """ASR 대사에 대사 검수를 적용한다 → (고친 대사, 지운 대사, 집계 {fixed, removed, added, stale}).

    고친 대사: 지운 대사는 빼고, 문장 · 시간은 고친 값, 사람이 정한 말한 사람은 human_speaker, 무엇이든 고쳤으면
    asr {text, start_sec, end_sec} 에 원래 값. 사람이 추가한 대사는 source "human" · added_id 로 넣고, id 는 added_id(n) 로 만든다
    (안 주면 "added-<n>"). 시작 시각 순.
    지운 대사: ASR 대사 그대로 + merged_into (합쳐서 지웠으면 앞 대사 번호).
    """
    by = {}
    for f in review.get("lines") or []:
        by[f["line_id"]] = f
    out, removed, info = [], [], {"fixed": 0, "removed": 0, "added": 0, "stale": 0}
    for ln in asr_lines:
        f = by.get(ln["id"])
        if f is not None and f.get("asr_text") != ln["text"]:
            info["stale"] += 1
            f = None
        if f is None:
            out.append(dict(ln))
            continue
        if f.get("removed"):
            removed.append({**ln, "merged_into": f.get("merged_into")})
            info["removed"] += 1
            continue
        new = dict(ln)
        if f.get("text"):
            new["text"] = f["text"]
        if f.get("start_sec") is not None:
            new["start_sec"] = float(f["start_sec"])
        if f.get("end_sec") is not None:
            new["end_sec"] = float(f["end_sec"])
        if (new["text"], new["start_sec"], new["end_sec"]) != (ln["text"], ln["start_sec"], ln["end_sec"]):
            new["asr"] = {"text": ln["text"], "start_sec": ln["start_sec"], "end_sec": ln["end_sec"]}
            info["fixed"] += 1
        if f.get("speaker"):
            new["human_speaker"] = f["speaker"]
        out.append(new)
    make_id = added_id or (lambda n: f"added-{n}")
    for a in review.get("added") or []:
        out.append({"id": make_id(a["added_id"]), "start_sec": float(a["start_sec"]), "end_sec": float(a["end_sec"]),
                    "language": None, "text": a.get("text") or "", "source": "human", "added_id": a["added_id"],
                    **({"human_speaker": a["speaker"]} if a.get("speaker") else {})})
        info["added"] += 1
    out.sort(key=lambda x: (x["start_sec"], x.get("source") == "human"))
    return out, removed, info
