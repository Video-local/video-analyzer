"""분석 결과를 MinIO(S3 호환)에 올린다. analyzer 의 일은 여기서 끝난다 (api 는 MinIO 에서 읽는다, 12-04).

버킷 구조 (버킷 S3_BUCKET, 기본 vod):
    raw/<영상 이름>/manifest.json        {genre, run, bundle_key, fix_key, raw_prefix, files, uploaded_at, runs[시간순]} — api 는 이것으로
                                     가장 최근 실행의 위치를 안다
    raw/<영상 이름>/<실행>/            실행 하나(4자리 해시)의 중간 결과를 파일마다 따로. 다시 분석하면 새 실행 폴더 (덮어쓰지 않음)
        work/<단계>.json, work/job.log   단계 결과·실행 기록 (audio.wav 같은 큰 중간 파일은 안 올림)
        <옆 파일>.json                   드라마 show · faces · cuts · highlights · run (장르 정의 side_files)
        scene_index.json                 검색용 장면 목록 (있으면)
        faces/<F#>/<시각>.jpg            드라마 얼굴 썸네일
    lol/<리그>/<경기>/<세트>/<영상>/<실행>/analyzer.json · drama/<작품>/<회차>/<영상>/<실행>/analyzer.json   최종 analyzer.json (분석 원본)
        같은 폴더 analyzer_fix.json    사람 검수를 적용한 것 (늘 만든다, manifest fix_key). 검수를 고치면 이 파일만
                                     바꿔 올린다 (publish_fix, 새 실행 폴더 없이)
    shorts/<key>.mp4                숏폼 (api/shorts 워커가 올림)
    config/genres.json              장르 정의 (genres.export, 서버 시작할 때)

로컬 outputs/<영상>/ 은 작업 공간으로 그대로 둔다 (단계를 다시 돌릴 때 읽음).
설정은 환경변수 S3_ENDPOINT_URL · S3_ACCESS_KEY · S3_SECRET_KEY · S3_BUCKET · S3_REGION (api 와 같은 이름).
S3_ENDPOINT_URL 이 없으면 꺼진 것으로 보고 올리지 않는다 (CLI 로 로컬에서만 돌릴 때).

    python -m pipeline.store outputs/<영상>    # 이미 있는 결과를 올린다
    python -m pipeline.store --genres          # 장르 정의만 올린다
"""

import json
import logging
import mimetypes
import os
import sys
from datetime import datetime, timezone
from functools import cache
from pathlib import Path

from pipeline import genres
from pipeline.review import FIX_BUNDLE

log = logging.getLogger(__name__)

WORK_SUFFIXES = {".json", ".log"}  # work/ 에서 올리는 파일 (audio.wav 등 큰 중간 파일은 빼고)


def enabled() -> bool:
    return bool(os.environ.get("S3_ENDPOINT_URL"))


def bucket() -> str:
    return os.environ.get("S3_BUCKET", "vod")


@cache
def client():
    import boto3
    from botocore.client import Config

    return boto3.client(
        "s3", endpoint_url=os.environ["S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ.get("S3_ACCESS_KEY", "minioadmin"),
        aws_secret_access_key=os.environ.get("S3_SECRET_KEY", "minioadmin"),
        region_name=os.environ.get("S3_REGION", "us-east-1"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, connect_timeout=5, read_timeout=60,
                      retries={"max_attempts": 3, "mode": "standard"}))


def ensure_bucket() -> None:
    from botocore.exceptions import ClientError

    try:
        client().head_bucket(Bucket=bucket())
    except ClientError:
        client().create_bucket(Bucket=bucket())


def put_file(path: Path, key: str, content_type: str | None = None) -> None:
    ctype = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.suffix == ".json":
        ctype = "application/json"
    client().upload_file(str(path), bucket(), key, ExtraArgs={"ContentType": ctype})


def put_json(data, key: str) -> None:
    body = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    client().put_object(Bucket=bucket(), Key=key, Body=body, ContentType="application/json")


def raw_prefix(work_name: str) -> str:
    return f"raw/{work_name}/"


def raw_files(work_dir: Path, genre: str) -> list[Path]:
    """raw/<영상>/<실행>/ 에 올릴 파일 (work_dir 기준 상대 경로로 키를 만든다)."""
    files = [p for p in sorted((work_dir / "work").glob("*")) if p.is_file() and p.suffix in WORK_SUFFIXES]
    names = [*genres.GENRES.get(genre, {}).get("side_files", []), "scene_index"]
    files += [work_dir / f"{n}.json" for n in names if (work_dir / f"{n}.json").is_file()]
    if (work_dir / "faces").is_dir():
        files += [p for p in sorted((work_dir / "faces").rglob("*.jpg")) if p.is_file()]
    return files


def publish(work_dir: Path, genre: str) -> dict:
    """work_dir(outputs/<영상>)의 결과를 이번 실행 폴더(4자리 해시)에 올린다. 아무것도 덮어쓰지 않는다 (12-04).

    중간 결과·옆 파일·얼굴 → raw/<영상>/<실행>/, analyzer.json → <장르별 위치>/<영상>/<실행>/analyzer.json,
    사람 검수 적용본은 같은 폴더 analyzer_fix.json (manifest fix_key, api 는 이것만 읽는다. 예전 결과처럼 없으면 null).
    한 실행의 파일은 한 폴더에만 있어 서로 다른 분석의 파일이 섞이지 않는다. 실행 순서는 raw/<영상>/manifest.json 의
    runs (시간순)에 적고, api 는 manifest 의 맨 위 칸(가장 최근 실행)을 읽는다.
    돌려주는 값 = manifest {genre, work_name, run, bundle_key, fix_key, raw_prefix, files, uploaded_at, runs}.
    """
    work_dir = Path(work_dir)
    work_name = work_dir.name
    bundle_path = work_dir / "analyzer.json"
    data = json.loads(bundle_path.read_text(encoding="utf-8")) if bundle_path.exists() else {}
    ensure_bucket()
    publish_genres()  # 시작할 때 못 썼어도(저장소가 늦게 뜸) 분석이 끝날 때마다 다시 쓴다
    now = datetime.now(timezone.utc)
    previous = (get_json(manifest_key(work_name)) or {}).get("runs") or []
    run = run_id(work_name, now, {r["run"] for r in previous})
    prefix = f"{raw_prefix(work_name)}{run}/"
    uploaded = []
    for path in raw_files(work_dir, genre):
        rel = path.relative_to(work_dir).as_posix()
        put_file(path, prefix + rel)
        uploaded.append(rel)
    key = fix_key = None
    if data:  # 이번 실행이 analyzer.json 을 못 만들었으면 예전 실행 것을 이번 결과처럼 알리지 않는다
        folder = genres.bundle_key(genre, data.get("header") or {}, work_name).rsplit("/", 1)[0]
        key = f"{folder}/{run}/analyzer.json"
        put_file(bundle_path, key)
        fix_path = work_dir / FIX_BUNDLE
        if fix_path.is_file():
            fix_key = f"{folder}/{run}/{FIX_BUNDLE}"
            put_file(fix_path, fix_key)
    at = now.isoformat(timespec="seconds")
    runs = [*previous, {"run": run, "uploaded_at": at, "bundle_key": key, "fix_key": fix_key, "raw_prefix": prefix}]
    manifest = {"genre": genre, "work_name": work_name, "run": run, "bundle_key": key, "fix_key": fix_key, "raw_prefix": prefix,
                "files": uploaded, "uploaded_at": at, "runs": runs}
    put_json(manifest, manifest_key(work_name))
    (work_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("MinIO 에 올림: 실행 %s · %s (%d개) · %s · %s", run, prefix, len(uploaded), key or "-", fix_key or "검수 적용본 없음")
    return manifest


def publish_fix(work_dir: Path) -> dict:
    """단계 없이 다시 만든 analyzer_fix.json(pipeline/rebundle)을 가장 최근 실행 폴더에 바꿔 올린다 (12-06).
    새 실행 폴더를 만들지 않는다: 원본 analyzer.json · 단계 결과는 그 실행 그대로이고, 사람 검수 적용본만 지금 검수로 바뀐다.
    scene_index.json · work/review.json · work/context_fix.json(LoL 고친 컷)도 그 실행 폴더에 다시 올린다.
    manifest 의 fix_key · fixed_at(맨 위 칸과 runs 의 그 실행) 을 고친다. 돌려주는 값 = manifest.

    Raises:
        FileNotFoundError: 올린 분석 결과(manifest bundle_key)가 없거나 analyzer_fix.json 이 없음.
    """
    work_dir = Path(work_dir)
    fix_path = work_dir / FIX_BUNDLE
    manifest = get_json(manifest_key(work_dir.name)) or {}
    if not manifest.get("bundle_key") or not fix_path.is_file():
        raise FileNotFoundError(f"올린 분석 결과가 없습니다: {work_dir.name}")
    fix_key = f"{manifest['bundle_key'].rsplit('/', 1)[0]}/{FIX_BUNDLE}"
    put_file(fix_path, fix_key)
    for rel in ("scene_index.json", "work/review.json", "work/context_fix.json"):
        if (work_dir / rel).is_file():
            put_file(work_dir / rel, (manifest.get("raw_prefix") or raw_prefix(work_dir.name)) + rel)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest.update(fix_key=fix_key, fixed_at=at)
    for r in manifest.get("runs") or []:
        if r.get("run") == manifest.get("run"):
            r.update(fix_key=fix_key, fixed_at=at)
    put_json(manifest, manifest_key(work_dir.name))
    (work_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("MinIO 검수 적용본 바꿈: %s", fix_key)
    return manifest


def manifest_key(work_name: str) -> str:
    return f"{raw_prefix(work_name)}manifest.json"


def run_id(work_name: str, at: datetime, taken: set[str]) -> str:
    """실행 하나의 이름: 영상 이름 + 올린 시각(마이크로초)의 해시 앞 4자리. 같은 영상의 예전 실행과 겹치면 다시 만든다.
    해시는 순서가 없으므로 순서는 manifest runs 에 시간순으로 둔다."""
    import hashlib

    for n in range(1000):
        h = hashlib.sha1(f"{work_name}|{at.isoformat()}|{n}".encode()).hexdigest()[:4]
        if h not in taken:
            return h
    raise RuntimeError(f"실행 이름을 못 만듦: {work_name}")


def get_json(key: str) -> dict | None:
    from botocore.exceptions import ClientError

    try:
        return json.loads(client().get_object(Bucket=bucket(), Key=key)["Body"].read())
    except ClientError:
        return None


def publish_genres() -> None:
    """장르 정의를 config/genres.json 에 쓴다 (api 가 읽는다)."""
    ensure_bucket()
    put_json(genres.export(), "config/genres.json")


def publish_short(path: Path, key: str) -> str:
    """숏폼 mp4 → shorts/<key>.mp4. 저장 키를 돌려준다."""
    storage_key = f"shorts/{key}.mp4"
    put_file(path, storage_key, "video/mp4")
    return storage_key


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if not enabled():
        sys.exit("S3_ENDPOINT_URL 이 없어 올릴 수 없습니다")
    if argv == ["--genres"]:
        publish_genres()
        print("config/genres.json")
        return
    from pipeline.stages import _job

    for arg in argv:
        work_dir = Path(arg)
        genre, _ = _job(work_dir, None, None)
        print(json.dumps(publish(work_dir, genre), ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
