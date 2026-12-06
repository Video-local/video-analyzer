"""장면 목록(scene_index): 장르별 analyzer.json → 모든 장르가 같은 칸을 쓰는 검색용 장면 목록 (12-04, docs/scene_index 시제품을 옮김).

장면 하나 = {id, start, end, people[{name, role, ...}], action, tags[], group, text, source}
장르마다 다른 것은 칸이 아니라 칸에 들어갈 수 있는 값(장르 정의 scene_vocab)이다.
analyzer 는 목록을 만들어 raw/<영상>/<실행>/scene_index.json 으로 올리기만 한다. 검색(문장 → 조건 → 장면)은 api 가 한다.

새 장르는 BUILDERS 에 analyzer.json → 장면 목록 함수 하나와 genres.py scene_vocab 만 더한다.

    python -m pipeline.scene_index outputs/<영상>   # analyzer.json 옆에 scene_index.json
"""

import json
import sys
from pathlib import Path

from pipeline import genres

SCHEMA_VERSION = "1.1.0"  # 1.1.0: 드라마 화면 설명의 이름도 인물로 (from: desc)


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))


def _split(tag: str) -> tuple[str, int | None]:
    """'teamfight:2' → ('teamfight', 2). 번호는 같은 한타·멀티킬 묶음."""
    name, _, num = tag.partition(":")
    return name, int(num) if num.isdigit() else None


def from_lol(d: dict) -> list[dict]:
    """이벤트 하나 = 장면. 구간은 숏폼 클립(header.shorts.clips)과 같게, 클립이 없으면 장르 정의 앞뒤 여유."""
    players = (d.get("header") or {}).get("players") or {}
    clips = {c["event_id"]: c for c in ((d.get("header") or {}).get("shorts") or {}).get("clips") or []}
    pad = genres.GENRES["lol"]["shorts"]
    seen, out = set(), []
    for n in _walk(d.get("segments") or []):
        if n["type"] != "cut":
            continue
        for e in n["fields"].get("events") or []:
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            people = []
            for role, key in (("killer", "killer"), ("victim", "victims"), ("assist", "assists")):
                v = e.get(key)
                for slot in ([v] if isinstance(v, str) else v or []):
                    p = players.get(slot)
                    if p:
                        people.append({"name": p["name"], "role": role, "team": p["team"], "side": slot.split("_")[0],
                                       "position": slot.split("_", 1)[1], "champion": p.get("champion"),
                                       "champion_en": p.get("champion_en")})
            tags, group = [], None
            for t in e.get("tags") or []:
                name, num = _split(t)
                tags.append(name)
                if name == "teamfight" and num is not None:
                    group = f"teamfight-{num}"  # "두 번째 한타" 를 찾을 수 있게
            if e.get("team"):
                tags.append(e["team"])
            if e.get("subtype"):
                tags.append(_split(e["subtype"])[0])
            clip = clips.get(e["id"])
            start, end = ((clip["start_sec"], clip["end_sec"]) if clip
                          else (max(0.0, e["t"] - pad["pre_sec"]), e["t"] + pad["post_sec"]))
            out.append({
                "id": f'lol-ev-{e["id"]}', "start": round(start, 3), "end": round(end, 3),
                "people": people, "action": e["type"], "tags": list(dict.fromkeys(tags)), "group": group,
                "text": " ".join(l["text"] for l in e.get("lines") or []),
                "source": {"kind": "event", "id": e["id"], "game_time": e.get("game_time")},
            })
    return out


def _desc_names(d: dict, cast: list[dict] | None) -> dict[str, str]:
    """화면 설명에서 찾을 이름 {부르는 이름 → 장면 인물 이름}. 얼굴로 찾은 이름 + 출연진 배역 ("이가경 / 금서희" → 둘 다 이가경)."""
    names = {ch["name"]: ch["name"] for c in d.get("segments") or [] if c["type"] == "cut"
             for ch in c["fields"].get("characters") or [] if ch.get("name")}
    for person in cast or []:
        parts = [x.strip() for x in (person.get("role") or "").split("/") if x.strip()]
        for alias in parts:
            names.setdefault(alias, parts[0])
    return {k: v for k, v in names.items() if len(k) >= 2}


def from_drama(d: dict, cast: list[dict] | None = None) -> list[dict]:
    """컷 하나 = 장면. 사람 = 화면 인물(on_screen) + 그 컷 대사의 말한 사람(speaker). 이름을 모르는 인물은 뺀다.
    얼굴을 못 찾았어도 화면 설명(vlm desc)에 이름이 나오면 on_screen 으로 넣는다 (from: desc). 대사에 나온 이름은 넣지 않는다."""
    out, desc_names = [], _desc_names(d, cast)
    for c in d.get("segments") or []:
        if c["type"] != "cut":
            continue
        f = c["fields"]
        v = f.get("vision") or {}
        people = [{"name": ch["name"], "role": "on_screen"} for ch in f.get("characters") or [] if ch.get("name")]
        seen = {p["name"] for p in people}
        for alias, name in desc_names.items():
            if name not in seen and alias in (v.get("desc") or ""):
                people.append({"name": name, "role": "on_screen", "from": "desc"})
                seen.add(name)
        lines = [l["fields"] for l in c.get("children", []) if l["type"] == "line"]
        for l in lines:
            sp = l.get("speaker")
            name = sp.get("name") if isinstance(sp, dict) else sp
            if name and {"name": name, "role": "speaker"} not in people:
                people.append({"name": name, "role": "speaker"})
        tags = [v["emotion"]] if v.get("emotion") not in (None, "none") else []
        if (v.get("intensity") or 0) >= 2:
            tags.append("intense")
        out.append({
            "id": f'drama-{c["id"]}', "start": f["from_sec"], "end": f["to_sec"],
            "people": people, "action": v.get("action") or "none", "tags": tags, "group": None,
            "text": " ".join([v.get("desc") or ""] + [l["text"] for l in lines]).strip(),
            "source": {"kind": "cut", "id": c["id"]},
        })
    return out


BUILDERS = {"lol": from_lol, "drama": from_drama}


def check(genre: str, scenes: list[dict]) -> list[tuple]:
    """값이 장르 값 목록에 있는지. 틀린 값 [(장면, 칸, 값)] (빈 목록이면 통과)."""
    v, bad = genres.GENRES[genre]["scene_vocab"], []
    for s in scenes:
        if s["action"] not in v["action"]:
            bad.append((s["id"], "action", s["action"]))
        bad += [(s["id"], "role", p["role"]) for p in s["people"] if p["role"] not in v["role"]]
        bad += [(s["id"], "tag", t) for t in s["tags"] if t not in v["tags"]]
        if not s["start"] < s["end"]:
            bad.append((s["id"], "time", (s["start"], s["end"])))
    return bad


def build(data: dict, genre: str, cast: list[dict] | None = None) -> dict:
    """analyzer.json → {schema_version, genre, vocab, scenes, invalid}. 값 목록 밖의 값은 버리지 않고 invalid 에 센다.
    cast: 드라마 출연진 (show.json cast, 화면 설명에서 이름 찾기)."""
    if genre not in BUILDERS or not data:
        scenes = []
    else:
        scenes = from_drama(data, cast) if genre == "drama" else BUILDERS[genre](data)
    return {"schema_version": SCHEMA_VERSION, "genre": genre, "vocab": genres.GENRES.get(genre, {}).get("scene_vocab", {}),
            "scenes": scenes, "invalid": len(check(genre, scenes)) if genre in BUILDERS else 0}


def write(work_dir: Path, genre: str) -> Path | None:
    """outputs/<영상>/analyzer_fix.json(사람 검수 적용, 없으면 analyzer.json) → scene_index.json. 둘 다 없으면 만들지 않는다."""
    from pipeline import review

    src = review.bundle_file(work_dir)
    if not src.exists() or genre not in BUILDERS:
        return None
    show = Path(work_dir) / "show.json"
    cast = json.loads(show.read_text(encoding="utf-8")).get("cast") if show.exists() else None
    out = Path(work_dir) / "scene_index.json"
    out.write_text(json.dumps(build(json.loads(src.read_text(encoding="utf-8")), genre, cast), ensure_ascii=False, indent=1),
                   encoding="utf-8")
    return out


if __name__ == "__main__":
    from pipeline.stages import _job

    for arg in sys.argv[1:]:
        g, _ = _job(Path(arg), None, None)
        p = write(Path(arg), g)
        idx = json.loads(p.read_text(encoding="utf-8")) if p else {}
        print(arg, g, len(idx.get("scenes", [])), "장면, 틀린 값", idx.get("invalid"))
