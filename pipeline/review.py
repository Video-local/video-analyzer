"""사람 검수를 한 곳에서 받아 적용한다 (12-06).

analyzer.json 은 분석 원본 그대로 두고, 검수를 적용한 결과는 analyzer_fix.json 에 따로 쓴다. analyzer_fix.json 은 늘 만든다
(12-06: 검수가 없으면 원본과 같은 내용). api 는 analyzer_fix.json 만 읽고 원본은 보존용이다.
ui 에서 검수를 고칠 때마다 api 가 POST /bundles 로 지금 검수를 보내면 단계를 돌리지 않고 analyzer_fix.json 만 다시 만든다
(pipeline/rebundle.py). 읽는 쪽(scene_index · 뒤 단계)은 analyzer_fix.json 이 있으면 그것, 없으면(예전 결과) analyzer.json (bundle_file).
뒤 단계(vlm · voice · highlights · shorts)는 bundle.build(work_dir) 로 그때 만들어 읽는다 = analyzer_fix.json 과 같은 내용.

api 는 분석을 돌릴 때마다(9번 · 8번 · 숏폼에 반영) 지금 검수 전체를 context.review 로 넘긴다. run_pipeline 이 단계를 돌리기 전에
work/review.json 한 곳에 둔다 (단계마다 따로 받지 않는다). 단계 결과(work/<단계>.json)는 분석한 그대로 두고,
analyzer_fix.json 을 만들 때(drama/bundle · game/bundle) 와 LoL context 단계(고친 컷 구간 context_fix.json)만 여기서 적용한다.

    {"cut_fixes": [...],   사람이 고친 장면 전환 (pipeline/game/cut_fixes.py 형식, ui 컷 검수 19~22번)
     "lines": [{"line_id": 46, "asr_text": "ASR 원문", "text": "고친 문장" | null, "start_sec": 1.0 | null,
                "end_sec": 2.0 | null, "removed": false, "merged_into": null, "speaker": "char-1234" | null}],
                                       대사 검수 13 · 29 · 30번 (null 이면 ASR 값 그대로)
     "added": [{"added_id": 3, "start_sec": 1.0, "end_sec": 2.0, "text": "...", "speaker": "char-1234" | null}],
                                       사람이 추가한 대사 26~28번
     "faces": [{"face_id": "char-1234", "person_id": 5678 | null, "removed": [[10.0, 14.5], ...]}]}
                                       사람이 고친 등장인물 (드라마, faces.json 은 원래 id 그대로)
                                       person_id (24번): 그 얼굴 묶음은 사실 이 배우 (null 이면 그대로). 장면 인물 · 화면 인물 ·
                                                  얼굴 · 목소리로 정한 말한 사람을 그 배우로 바꾼다
                                       removed (31번): 이 구간(컷 시각 [시작, 끝))에서는 이 얼굴 묶음이 아님 → 그 구간의 얼굴 검출을 뺀다

대사 수정은 그 번호 대사의 ASR 원문이 asr_text 와 같을 때만 적용한다 (asr 를 다시 돌려 번호가 바뀌면 낡은 수정, api 와 같은 기준).
"""

import json
from pathlib import Path

FILE = "review.json"
EMPTY = {"cut_fixes": [], "lines": [], "added": [], "faces": []}
FIX_BUNDLE = "analyzer_fix.json"  # 검수를 적용한 analyzer.json (원본 analyzer.json 은 그대로)


def has(review: dict | None) -> bool:
    """적용할 검수가 하나라도 있는지 (예전 결과의 말한 사람 이름표 labels 포함)."""
    return any((review or {}).get(k) for k in (*EMPTY, "labels"))


def face_map(review: dict | None) -> dict[int, int]:
    """사람이 고친 등장인물 → {원래 TMDB 배우 id: 고친 배우 id} (같은 배우로 확정한 것은 뺀다)."""
    out = {}
    for f in (review or {}).get("faces") or []:
        try:
            old, new = int(str(f["face_id"]).removeprefix("char-")), int(f["person_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if old != new:
            out[old] = new
    return out


def face_cuts(review: dict | None) -> dict[int, list[tuple[float, float]]]:
    """사람이 뺀 얼굴 (31번) → {원래 TMDB 배우 id: [(시작, 끝), ...]}: 이 구간에서는 이 얼굴 묶음이 아니다."""
    out = {}
    for f in (review or {}).get("faces") or []:
        try:
            pid = int(str(f["face_id"]).removeprefix("char-"))
            spans = [(float(a), float(b)) for a, b in f.get("removed") or []]
        except (KeyError, TypeError, ValueError):
            continue
        if spans:
            out[pid] = spans
    return out


def bundle_file(work_dir: Path) -> Path:
    """읽을 analyzer 결과: analyzer_fix.json 이 있으면 그것, 없으면 원본 analyzer.json."""
    fix = Path(work_dir) / FIX_BUNDLE
    return fix if fix.exists() else Path(work_dir) / "analyzer.json"


def save(work_dir: Path, review: dict) -> None:
    """api 가 넘긴 검수를 work/review.json 에 둔다 (빠진 칸은 빈 목록)."""
    path = Path(work_dir) / "work" / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {k: list(review.get(k) or []) for k in EMPTY}
    if review.get("labels"):  # 예전 결과에서 옮긴 말한 사람 이름표 (migrate)
        data["labels"] = list(review["labels"])
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load(work: Path) -> dict:
    """지금 검수 {cut_fixes, lines, added}. review.json 이 없는 예전 결과(12-06 전, CLI 로 다시 돌릴 때)는 예전에 단계 설정으로
    받아 둔 것을 읽는다: 고친 컷(work/cut_fixes.json · highlights.json · context.json params.cut_fixes),
    사람이 정한 말한 사람(work/voice_labels.json {start_sec, end_sec, speaker} → labels, 대사와 시각으로 맞춤)."""
    work = Path(work)
    path = work / FILE
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8")) or {}
        return {k: data.get(k) or [] for k in EMPTY} | ({"labels": data["labels"]} if data.get("labels") else {})
    out = {**EMPTY, "cut_fixes": _old_cut_fixes(work)}
    labels = _read(work / "voice_labels.json")
    if labels:
        out["labels"] = labels
    return out


def migrate(work_dir: Path) -> bool:
    """review.json 이 없는 예전 결과면 예전에 받아 둔 검수(load)를 review.json 으로 옮긴다. 다시 돌린 단계가 예전 설정을
    덮어써도(예: LoL context.json params) 검수가 남게. 옮겼으면 True."""
    work = Path(work_dir) / "work"
    if (work / FILE).exists():
        return False
    old = load(work)
    if not has(old):
        return False
    save(work_dir, old)
    return True


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _old_cut_fixes(work: Path) -> list[dict]:
    saved = _read(work / "cut_fixes.json")
    if saved is not None:
        return saved or []
    for stage in ("highlights", "context"):  # 드라마는 highlights, LoL 은 context 단계 설정으로 받았다
        fixes = ((_read(work / f"{stage}.json") or {}).get("params") or {}).get("cut_fixes")
        if fixes:
            return fixes
    return []


def _label_of(ln: dict, labels: list[dict]) -> str | None:
    """예전 이름표: 대사와 가장 많이 겹치는 것 (대사 길이의 절반 이상 겹칠 때만)."""
    best, over = None, 0.0
    for lb in labels:
        o = min(ln["end_sec"], lb["end_sec"]) - max(ln["start_sec"], lb["start_sec"])
        if o > over:
            best, over = lb.get("speaker"), o
    return best if best and over >= 0.5 * max(0.01, ln["end_sec"] - ln["start_sec"]) else None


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
    합쳐서 지운 대사는 앞 대사의 검수도 지금 원문에 맞을 때만 뺀다: 앞 대사 검수가 낡아(asr 다시 실행) 앞 대사가 원래 문장으로
    돌아가면 합친 대사도 살려 둔다 (안 그러면 그 말이 어디에도 없다). 이것도 stale 로 센다.
    """
    asr_text = {ln["id"]: ln["text"] for ln in asr_lines}
    valid = {f["line_id"]: f for f in review.get("lines") or [] if asr_text.get(f["line_id"]) == f.get("asr_text")}
    stale = sum(1 for f in review.get("lines") or [] if f["line_id"] in asr_text and f["line_id"] not in valid)
    out, removed, info = [], [], {"fixed": 0, "removed": 0, "added": 0, "stale": stale}
    for ln in asr_lines:
        f = valid.get(ln["id"])
        if f is not None and f.get("removed") and f.get("merged_into") and f["merged_into"] not in valid:
            f = {**f, "removed": False, "merged_into": None}  # 앞 대사 검수가 낡음 → 합친 것을 풀어 둔다
            info["stale"] += 1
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
    if review.get("labels"):  # 예전 결과의 말한 사람 이름표 (12-06 전 voice_labels.json)
        for x in out:
            if not x.get("human_speaker"):
                h = _label_of(x, review["labels"])
                if h:
                    x["human_speaker"] = h
    out.sort(key=lambda x: (x["start_sec"], x.get("source") == "human"))
    return out, removed, info
