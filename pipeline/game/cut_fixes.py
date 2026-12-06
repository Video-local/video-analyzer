"""사람이 고친 장면 전환(컷)을 segments 결과에 적용한다 (pipeline/review.segments 가 부른다, 영상은 읽지 않는다).

ui 컷 탭에서 고친 내용은 api 에 저장되고(19~22번), api 가 분석을 돌릴 때마다 검수 전체 review.cut_fixes 로 넘긴다
(work/review.json, 12-06). 원본 work/segments.json · context.json 은 그대로 둔다 (컷 탭은 원본 전환을 보고 검수하므로).
고친 전환으로 구간을 다시 나눈 것은 LoL context_fix.json · 드라마 analyzer_fix.json 컷에 들어가고, shorts · highlights 는
그것을 읽으므로 숏폼에 그대로 반영된다.

cut_fixes 한 줄:
  {"transition_id": 5, "orig_start_sec": 120.0, "orig_kind": "cut", "start_sec": 120.4, "end_sec": 120.4, "kind": "cut"}  시각·종류 고침
  {"transition_id": 9, "orig_start_sec": 300.0, "orig_kind": "cut", "removed": true}                                      전환 아님
  {"transition_id": null, "start_sec": 300.2, "end_sec": 300.2, "kind": "cut"}                                            사람이 추가
transition_id 가 있는 줄은 지금 segments 의 같은 번호 전환이 원래 시각(SAME_SEC)·종류와 같을 때만 적용한다.
segments 를 다시 돌려 전환이 바뀌었으면 그 수정은 낡은 것으로 보고 건너뛴다 (stale).

새 구간의 화면 종류(kind)는 원래 구간과 겹치는 길이로 다수결한다. 화면 종류는 2초마다 판별한 것이라
영상을 다시 읽지 않아도 이 정도면 맞다. 경기 시간(game_start·game_end)은 겹치는 원래 구간의 처음·마지막 값.
"""

SAME_SEC = 0.05  # api 의 cuts.SAME_SEC 와 같다


def apply(segments: dict, fixes: list[dict]) -> tuple[dict, dict]:
    """segments 결과(dict)에 cut_fixes 를 적용한 새 결과와 집계 {moved, removed, added, stale, overlap}.

    전환 번호는 시간순으로 다시 매긴다 (원래 번호는 orig_id, 사람이 추가한 전환은 None). 앞 전환과 겹치거나 SAME_SEC 안에 붙은 전환(사람이 옮겨 겹친 것)은 뒤의 것을 버린다 (overlap).
    """
    old_trans = segments.get("transitions") or []
    old_segs = segments.get("segments") or []
    by_id = {t["id"]: {**t, "orig_id": t["id"]} for t in old_trans}  # orig_id: 다시 매기기 전 원래 번호 (드라마 analyzer.json 컷)
    info = {"moved": 0, "removed": 0, "added": 0, "stale": 0, "overlap": 0}
    added = []
    for f in fixes or []:
        tid = f.get("transition_id")
        if tid is None:
            start = float(f["start_sec"])
            added.append({"id": 0, "kind": f.get("kind") or "cut", "start_sec": start,
                          "end_sec": float(f.get("end_sec", start)), "black": False, "source": "human", "orig_id": None})
            info["added"] += 1
            continue
        t = by_id.get(tid)
        if t is None or t["kind"] != f.get("orig_kind") or abs(t["start_sec"] - float(f.get("orig_start_sec", -1))) > SAME_SEC:
            info["stale"] += 1
            continue
        if f.get("removed"):
            del by_id[tid]
            info["removed"] += 1
            continue
        start = float(f.get("start_sec", t["start_sec"]))
        t.update(start_sec=start, end_sec=float(f.get("end_sec", start + t["end_sec"] - t["start_sec"])),
                 kind=f.get("kind") or t["kind"], source="human")
        info["moved"] += 1

    trans: list[dict] = []
    for t in sorted(list(by_id.values()) + added, key=lambda t: (t["start_sec"], t["end_sec"])):
        if trans and t["start_sec"] <= trans[-1]["end_sec"] + SAME_SEC:  # 같은 시각(SAME_SEC 안)도 겹침
            info["overlap"] += 1
            continue
        trans.append(t)
    for i, t in enumerate(trans, 1):
        t["id"] = i

    begin = old_segs[0]["start_sec"] if old_segs else 0.0
    end = old_segs[-1]["end_sec"] if old_segs else (trans[-1]["end_sec"] if trans else 0.0)
    segs, cursor, prev = [], begin, None
    for t in trans:
        if t["start_sec"] - cursor > 1e-6:
            segs.append(_segment(len(segs) + 1, cursor, t["start_sec"], prev, t["id"], old_segs))
        cursor, prev = max(cursor, t["end_sec"]), t["id"]
    if end - cursor > 1e-6:
        segs.append(_segment(len(segs) + 1, cursor, end, prev, None, old_segs))
    return {**segments, "transitions": trans, "segments": segs}, info


def _segment(sid: int, start: float, end: float, t_in: int | None, t_out: int | None, old: list[dict]) -> dict:
    """새 구간 하나. 화면 종류는 겹치는 원래 구간의 길이 다수결, 경기 시간은 겹치는 것의 처음·마지막."""
    overlap: dict[str | None, float] = {}
    starts, ends = [], []
    for s in old:
        o = min(end, s["end_sec"]) - max(start, s["start_sec"])
        if o <= 0:
            continue
        overlap[s.get("kind")] = overlap.get(s.get("kind"), 0.0) + o
        if s.get("game_start"):
            starts.append((s["start_sec"], s["game_start"]))
        if s.get("game_end"):
            ends.append((s["end_sec"], s["game_end"]))
    known = {k: v for k, v in overlap.items() if k is not None}
    kind = max(known, key=known.get) if known else None
    return {"id": sid, "start_sec": round(start, 3), "end_sec": round(end, 3), "transition_in": t_in,
            "transition_out": t_out, "kind": kind,
            "game_start": min(starts)[1] if starts and kind == "live" else None,
            "game_end": max(ends)[1] if ends and kind == "live" else None}
