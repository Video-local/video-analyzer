"""말한 사람(voice) 수치: 이름을 찾은 목소리 묶음 수, 이름이 붙은 대사 수, 이름이 없는 큰 묶음 표.

이 수치는 **이름이 붙은 비율**이지 정확도가 아니다 (정답 화자 표가 없음). 사람이 이름표를 넣고 voice 를 다시 돌리기
전후를 같은 스크립트로 잰다. 화면(대사 검수 탭 목소리 묶음 상자)과 같은 값.

    python3 scripts/voice_stats.py outputs/<영상> [--table 8]
"""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


def cast_names(work: Path) -> dict[str, str]:
    show = work / "show.json"
    cast = json.loads(show.read_text(encoding="utf-8")).get("cast") or [] if show.exists() else []
    return {f'char-{c["tmdb_person_id"]}': f'{(c.get("role") or "?").split(" / ")[0]} ({c["actor"]})' for c in cast}


def lines(work: Path) -> list[dict]:
    d = json.loads((work / "analyzer.json").read_text(encoding="utf-8"))
    return [{**l["fields"], "id": l.get("id")} for c in d.get("segments") or [] for l in c.get("children") or [] if l["type"] == "line"]


def stats(work: Path) -> dict:
    groups = json.loads((work / "work" / "voice.json").read_text(encoding="utf-8"))["result"]["groups"]
    ls = lines(work)
    named_groups = [g for g in groups if g.get("speaker")]
    with_speaker = [l for l in ls if l.get("speaker")]
    by_source = Counter((l["speaker"] or {}).get("source") for l in with_speaker)
    return {"groups": len(groups), "named_groups": len(named_groups), "lines": len(ls), "named_lines": len(with_speaker),
            "by_source": dict(by_source)}


def table(work: Path, top: int) -> list[dict]:
    """이름이 없는 큰 묶음: 대표 대사 3줄, 얼굴 투표."""
    groups = json.loads((work / "work" / "voice.json").read_text(encoding="utf-8"))["result"]["groups"]
    names = cast_names(work)
    members = defaultdict(list)
    for l in lines(work):
        if l.get("voice_group"):
            members[l["voice_group"]].append(l)
    out = []
    for g in sorted(groups, key=lambda g: -g["size"]):
        if g.get("speaker"):
            continue
        key = f'voice-{g["id"]:02d}'
        ls = sorted(members.get(key, []), key=lambda l: -(l["to_sec"] - l["from_sec"]))[:3]
        out.append({"group": key, "size": g["size"],
                    "votes": {names.get(k, k): v for k, v in (g.get("votes") or {}).items()},
                    "samples": [f'{l["from_sec"]:.1f}s {l["text"][:30]}' for l in sorted(ls, key=lambda l: l["from_sec"])]})
        if len(out) >= top:
            break
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("works", nargs="+")
    ap.add_argument("--table", type=int, default=0, help="이름 없는 큰 묶음 N개 표")
    a = ap.parse_args()
    for w in map(Path, a.works):
        s = stats(w)
        print(f'{w.name}: 이름 찾은 묶음 {s["named_groups"]}/{s["groups"]} · 이름 붙은 대사 {s["named_lines"]}/{s["lines"]} · 출처 {s["by_source"]}')
        for row in table(w, a.table):
            print("  ", json.dumps(row, ensure_ascii=False))
