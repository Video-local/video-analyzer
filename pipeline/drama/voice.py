"""드라마 voice 단계: 대사마다 목소리 지문 → 런 끝에 한 번에 묶기 → 이름표로 이름 (누가 말했는지).

얼굴만으로는 "화면에 한 명만 보일 때"만 말한 사람을 정할 수 있고(6분에 15줄 안팎), 반응 숏(화면엔 듣는 사람)에서 틀린다.
목소리는 화면에 없는 사람도 묶을 수 있다. 다만 묶음이 "누구"인지는 이름표가 있어야 한다.

1. 지문: 대사마다 pyannote community-1 의 목소리 임베딩 (짧은 대사는 가운데를 기준으로 min_sec 까지 넓힘).
   지문은 work/voice_emb.json 에 대사 시각과 같이 두고, 시각이 같으면 다시 뽑지 않는다 (다시 정리는 몇 초).
2. 런 끝 정리 (영상 전체를 한 번에):
   ① 이 영상 지문의 평균을 빼고 다시 정규화 (녹음·배경음처럼 모두에게 공통인 부분을 빼서 사람 차이가 드러나게)
   ② 짧은 대사(short_sec 아래)는 묶기에서 빼고, 묶음이 정해진 뒤 가장 가까운 묶음에 붙인다 (attach_sim 이상일 때만).
      앞뒤 대사와 섞지 않는다: 대화는 번갈아 말해서 앞뒤가 다른 사람인 경우가 많다
   ③ 코사인 평균 연결로 묶고(threshold) → 묶음 중심 → 각 대사를 가장 가까운 중심으로 다시 배정 (refine_iters 번)
3. 이름: 사람이 정한 이름 > 얼굴 표 > 모름.
   - 사람이 정한 이름: analyzer.json(bundle.build) 대사의 speaker source human (사람 검수 work/review.json, 12-06 전에는
     단계 설정 labels 로 따로 받았다). 묶음 안 사람 표의 다수결.
   대사는 analyzer.json 대사 그대로다: 고친 시간으로 지문을 뽑고, 지운 대사는 빼고, 사람이 추가한 대사도 넣는다.
   - 얼굴 표: bundle 이 얼굴로 정한 말한 사람(화면에 배우를 맞춘 사람이 한 명만). 묶음 안에 face_min_votes 표 이상이고
     face_min_share 이상 같은 사람일 때만. 얼굴을 엄격하게(점수·길이) 걸러도 정확도가 오르지 않아(반응 숏은 오래 보여도 틀림)
     한 표로만 쓴다 (12-01 1·16화 시험).
   - 증거가 없는 묶음은 가까운 묶음 이름을 빌리지 않고 모름 (None).
결과 work/voice.json: 묶음 {id, size, speaker, source(human·face), votes} · 대사 {line_id(analyzer.json 대사 id), group, speaker, source, sim}.
analyzer.json 대사 speaker {id, source(human · voice · face), score} · voice_group voice-NN (drama/bundle).
"""

import hashlib
import json
import logging
import os
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from pipeline.io import save_stage, stage_path
from pipeline.schema import VoiceGroup, VoiceLine, VoiceResult

log = logging.getLogger(__name__)

MODEL = "pyannote/speaker-diarization-community-1"
DEFAULT_PARAMS = {
    "min_sec": 1.0,          # 지문을 뽑을 최소 길이 (짧은 대사는 가운데 기준으로 넓힘)
    "short_sec": 1.0,        # 이보다 짧은 대사는 묶기에서 빼고 나중에 가까운 묶음에 붙임
    "threshold": 0.7,        # 묶는 기준 (코사인 거리, 평균 연결). 1·16화 시험: 0.3~0.7 중 0.7 이 얼굴 증거와 가장 잘 맞음
    "refine_iters": 3,       # 묶음 중심으로 다시 배정하는 횟수
    "attach_sim": 0.5,       # 짧은 대사를 묶음에 붙일 최소 코사인 유사도
    "face_min_votes": 2,     # 얼굴 표로 이름을 붙일 최소 표 수
    "face_min_share": 0.7,   # 그 이름이 얼굴 표에서 차지해야 하는 비율
}


def run(video: Path, work_dir: Path, params: dict | None = None, embedder=None) -> Path:
    """work/voice.json 을 만든다. asr · preprocess(audio.wav) 결과가 있어야 한다 (얼굴 표는 characters 가 있으면)."""
    from pipeline.drama import bundle

    p = {**DEFAULT_PARAMS, **(params or {})}
    work = work_dir / "work"
    if not stage_path(work_dir, "asr").exists() or not (work / "audio.wav").exists():
        raise FileNotFoundError("voice 는 work/asr.json 과 work/audio.wav 가 필요합니다 (preprocess · asr 먼저)")
    data = bundle.build(work_dir, voice=False)  # 말한 사람은 사람이 정한 것 · 얼굴로 정한 것만 (voice 결과를 섞지 않음)
    lines = []
    for c in data.get("segments") or []:
        for ln in c.get("children") or []:
            sp = ln["fields"].get("speaker") or {}
            lines.append({"id": ln["id"], "a": ln["fields"]["from_sec"], "b": ln["fields"]["to_sec"],
                          "human": sp.get("id") if sp.get("source") == "human" else None,
                          "face": sp.get("id") if sp.get("source") == "face" else None})
    result = VoiceResult(model=MODEL, threshold=p["threshold"])
    if not lines:
        return save_stage(work_dir, "voice", result, _params(p))
    try:
        emb = embeddings(work, lines, p, embedder)
    except Exception as e:  # 토큰 없음 · 약관 동의 안 함 · 모델 못 받음
        log.warning("voice: 목소리 지문을 못 뽑음: %s", e)
        result.error = f"목소리 지문을 못 뽑음: {e}"
        return save_stage(work_dir, "voice", result, _params(p))
    groups, sims = cluster(emb, [ln["b"] - ln["a"] for ln in lines], p)
    names = name_groups(lines, groups, p)
    result.groups = [VoiceGroup(id=g, size=sum(1 for x in groups if x == g), speaker=names[g][0], source=names[g][1],
                                votes=names[g][2]) for g in sorted(set(x for x in groups if x is not None))]
    result.lines = [VoiceLine(line_id=ln["id"], start_sec=ln["a"], end_sec=ln["b"], group=g, speaker=names[g][0] if g is not None else None,
                              source=names[g][1] if g is not None else None, sim=round(s, 3) if s is not None else None)
                    for ln, g, s in zip(lines, groups, sims)]
    named = sum(1 for x in result.lines if x.speaker)
    log.info("voice: 대사 %d줄, 묶음 %d개, 이름 붙은 대사 %d줄 (사람이 정한 대사 %d줄)", len(lines), len(result.groups), named,
             sum(1 for ln in lines if ln["human"]))
    return save_stage(work_dir, "voice", result, _params(p))


def _params(p: dict) -> dict:
    return dict(p)


# ---------------------------------------------------------------- 지문

def embeddings(work: Path, lines: list[dict], p: dict, embedder=None) -> np.ndarray:
    """대사마다 정규화한 지문 (N, D). 시각이 같은 대사는 work/voice_emb.json 에 둔 것을 다시 쓴다."""
    cache_path = work / "voice_emb.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    key = lambda ln: hashlib.sha1(f"{MODEL}|{p['min_sec']}|{ln['a']:.3f}|{ln['b']:.3f}".encode()).hexdigest()[:16]
    todo = [ln for ln in lines if key(ln) not in cache]
    if todo:
        fn = embedder or _pyannote_embedder(work / "audio.wav", p["min_sec"])
        for ln in todo:
            cache[key(ln)] = [round(float(x), 5) for x in fn(ln["a"], ln["b"])]
        cache_path.write_text(json.dumps({key(ln): cache[key(ln)] for ln in lines}), encoding="utf-8")
        log.info("voice: 지문 %d개 새로 뽑음 (재사용 %d)", len(todo), len(lines) - len(todo))
    X = np.array([cache[key(ln)] for ln in lines], dtype=np.float32)
    return X / (np.linalg.norm(X, axis=1, keepdims=True) + 1e-9)


def _pyannote_embedder(wav_path: Path, min_sec: float):
    """시각 (a, b) → 지문. 모델은 Hugging Face 에서 받는다 (약관 동의 + HF_TOKEN)."""
    import torchaudio
    from pyannote.audio import Inference, Model
    from pyannote.core import Segment

    token = os.environ.get("HF_TOKEN")
    if not token:
        raise RuntimeError("HF_TOKEN 이 없습니다 (analyzer .env)")
    inf = Inference(Model.from_pretrained(MODEL, subfolder="embedding", token=token), window="whole")
    wav, sr = torchaudio.load(str(wav_path))
    dur = wav.shape[1] / sr
    file = {"waveform": wav, "sample_rate": sr}

    def fn(a: float, b: float) -> np.ndarray:
        if b - a < min_sec:
            m = (a + b) / 2
            a, b = max(0.0, m - min_sec / 2), min(dur, m + min_sec / 2)
        return np.asarray(inf.crop(file, Segment(a, b)), dtype=np.float32).reshape(-1)
    return fn


# ---------------------------------------------------------------- 런 끝 정리

def cluster(emb: np.ndarray, durations: list[float], p: dict) -> tuple[list[int | None], list[float | None]]:
    """① 평균 빼기 ② 짧은 대사는 빼고 ③ 묶기 → 중심으로 다시 배정 → 짧은 대사 붙이기. (대사마다 묶음 번호, 중심과 유사도)."""
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import pdist

    X = emb - emb.mean(axis=0, keepdims=True)  # ①
    X = X / (np.linalg.norm(X, axis=1, keepdims=True) + 1e-9)
    long = [i for i, d in enumerate(durations) if d >= p["short_sec"]]  # ②
    if len(long) < 2:
        long = list(range(len(durations)))
    groups: list[int | None] = [None] * len(durations)
    sims: list[float | None] = [None] * len(durations)
    if len(long) == 1:
        groups[long[0]], sims[long[0]] = 1, 1.0
        return groups, sims
    raw = fcluster(linkage(pdist(X[long], "cosine"), "average"), t=p["threshold"], criterion="distance")  # ③
    assign = {i: int(g) for i, g in zip(long, raw)}
    for _ in range(p["refine_iters"]):
        cent = _centroids(X, assign)
        new = {i: max(cent, key=lambda g: float(X[i] @ cent[g])) for i in long}
        if new == assign:
            break
        assign = new
    cent = _centroids(X, assign)
    for i in range(len(durations)):
        if i in assign:
            groups[i], sims[i] = assign[i], float(X[i] @ cent[assign[i]])
            continue
        g = max(cent, key=lambda k: float(X[i] @ cent[k]))  # 짧은 대사: 충분히 비슷할 때만 붙임
        s = float(X[i] @ cent[g])
        if s >= p["attach_sim"]:
            groups[i], sims[i] = g, s
    order = {g: n for n, g in enumerate(sorted(set(x for x in groups if x is not None),
                                               key=lambda g: -sum(1 for x in groups if x == g)), 1)}
    return [order[g] if g is not None else None for g in groups], sims  # 큰 묶음부터 1, 2, 3 …


def _centroids(X: np.ndarray, assign: dict[int, int]) -> dict[int, np.ndarray]:
    by = defaultdict(list)
    for i, g in assign.items():
        by[g].append(X[i])
    out = {}
    for g, v in by.items():
        c = np.mean(v, axis=0)
        out[g] = c / (np.linalg.norm(c) + 1e-9)
    return out


def name_groups(lines: list[dict], groups: list[int | None], p: dict) -> dict:
    """묶음 → (이름, 근거 human·face·None, 표 {이름: 수}). 사람 표 > 얼굴 표(최소 표·비율) > 모름."""
    human, face = defaultdict(Counter), defaultdict(Counter)
    for ln, g in zip(lines, groups):
        if g is None:
            continue
        if ln.get("human"):
            human[g][ln["human"]] += 1
        if ln.get("face"):
            face[g][ln["face"]] += 1
    out = {}
    for g in set(x for x in groups if x is not None):
        if human[g]:
            out[g] = (human[g].most_common(1)[0][0], "human", dict(human[g]))
            continue
        votes = face[g]
        top, n = votes.most_common(1)[0] if votes else (None, 0)
        if n >= p["face_min_votes"] and n >= p["face_min_share"] * sum(votes.values()):
            out[g] = (top, "face", dict(votes))
        else:
            out[g] = (None, None, dict(votes))
    return out
