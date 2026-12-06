# video-analyzer

LoL 중계와 드라마에서 볼 장면을 골라 숏폼을 만드는 프로젝트의 **분석 파이프라인**. 장르에 맞게 영상을 읽어 추천 장면을 고르고, 고른 장면을 세로 숏폼으로 렌더한다. video-api 가 HTTP(:8001)로 부른다.

**하는 일은 분석하고 결과를 MinIO 에 저장하는 것까지** (12-04). video-api 가 분석을 시키고, 결과는 MinIO 에서 읽는다.
**하지 않는 일**: 결과를 내주기 · 검수 · 검색 · 화면 (video-api / video-ui). `outputs/<영상>/` 는 작업 공간(다시 돌릴 때 읽음).

### MinIO 버킷 (`vod`, `pipeline/store.py`)
```
raw/<영상>/manifest.json         가장 최근 실행 · 실행 목록(runs, 시간순). api 는 이것으로 위치를 찾는다
raw/<영상>/<실행>/                실행 하나(4자리 해시)의 중간 결과 (work/*.json, job.log, show·faces·cuts·highlights·run.json, scene_index.json, faces/F1/12.3.jpg)
lol/<리그>/<경기>/<세트>/<영상>/<실행>/analyzer.json  예) lol/lck/2026-grand-final-gen-vs-hle/set1/lck_final_1080/665f/analyzer.json
drama/<작품>/<회차>/<영상>/<실행>/analyzer.json      예) drama/100일의-거짓말/ep01/100days_lie_ep1_1080/4f9b/analyzer.json
  다시 분석하면 새 실행 폴더에 쓴다 (아무것도 덮어쓰지 않음, 한 실행의 파일은 한 폴더에만). api 는 가장 최근 실행을 읽는다
shorts/<key>.mp4       숏폼
config/genres.json     장르 정의 (pipeline/genres.py export)
```
원본 mp4 는 호스트 영상 폴더에 그대로 둔다.

## 세 레포
| 레포 | 역할 | 포트 |
|---|---|---|
| **video-analyzer** (여기) | 분석 파이프라인 (영상 → 경기 데이터 → 숏폼 렌더), FastAPI | :8001 |
| [video-api](https://github.com/Video-local/video-api) | 저장 · 검수 · 숏폼 요청, ui 에 데이터 제공 | :8002 |
| [video-ui](https://github.com/Video-local/video-ui) | 화면 (Django 템플릿, DB 없음) | :8000 |

ui → api → analyzer 순서로만 부른다. 같이 띄우는 compose 는 video-api 에 있다.

## 기준 문서
- api ↔ analyzer 요청·응답 모양: `api/<엔드포인트>/schemas.py`
- 단계별 상세 동작·파라미터·작업 규칙: [`CLAUDE.md`](CLAUDE.md)

## 단계 (`pipeline/stages.py`, 결과는 `outputs/<영상>/work/<단계>.json`)
장르 정의는 `pipeline/genres.py` 한 곳: 단계, 단계 이름, 영상 올리기 칸, 상세 탭, 숏폼 화면, 저장 위치, 장면 검색 값 목록. api·ui 는 `config/genres.json` 을 그대로 쓴다.

### LoL 중계
| 단계 | 내용 |
|---|---|
| header | op.gg 경기·세트 + Data Dragon → 팀·선수·챔피언·밴·결과, op.gg 세트 기록(킬·오브젝트 시각). 영상 안 읽음 |
| preprocess | 영상 정보, 16kHz wav |
| segments | 장면 전환(cut · dissolve · wipe, TransNetV2) + 구간별 화면 종류(live · replay · …) + 경기 구간 |
| roi_ocr | 화면 고정 영역 OCR (시간·KDA·골드·팀 킬·타워 …) → 같은 값이 이어진 구간 |
| asr | faster-whisper 해설 받아쓰기 + 고유명사 교정 |
| timeline | 경기 이벤트. op.gg 가 있으면 킬·오브젝트는 op.gg, 킬당한 선수는 킬 피드 아이콘 매칭(없으면 KDA), 타워는 화면 숫자 |
| context | 시계(영상 초 ↔ 경기 시각), 구간, 이벤트 태그(first_blood · multikill · teamfight), 초 단위 신호 |
| shorts | 숏폼 후보: 컷을 해설로 이어 장면으로 묶고 킬·오브젝트 있는 장면을 고름, 이벤트별 클립. 순위·제목은 LLM(Gemini) + 코드 검사 |

### 드라마
| 단계 | 내용 |
|---|---|
| header | TMDB 작품·출연진·배우 사진 |
| preprocess, segments, asr | LoL 과 같은 단계. 화면 종류 규칙은 쓰지 않고 장면만 나눈다 |
| subtitles | 화면 자막 OCR |
| characters | 얼굴을 묶고 TMDB 출연진 사진과 맞춤 |
| voice | 목소리가 비슷한 대사를 묶어 말한 사람을 붙임. 근거가 부족하면 비워 둠 |
| vlm | 컷마다 화면 설명 (Gemini 에 이미지를 보냄) |
| highlights | 대사를 읽고 추천 장면을 고름 (Gemini) + 코드 검사 |

끝나면 `outputs/<영상>/analyzer.json`으로 묶는다. 드라마는 옆 파일(show · faces · cuts · highlights · run.json)도 만든다. LLM(Gemini)은 LoL 순위·제목과 요청 글 해석, 드라마 vlm·highlights 에 쓴다.

숏폼 렌더(`pipeline/shorts/render.py`)는 단계가 아니라 요청마다: 고른 구간 → 1080x1920 mp4 (위 제목, 가운데 화면, 자막. 원본 소리 그대로) → `outputs/<영상>/shorts/<key>.mp4`.

화면 좌표(1920x1080 기준)는 레이아웃 파일 하나에: `configs/lol/lck_2026.json`(LCK, 화면 종류 규칙·킬 피드 포함) · `worlds_2026.json`. header 리그로 `layouts.json`에서 고른다.

## HTTP (:8001, `api/`)
| 경로 | 내용 |
|---|---|
| `POST /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/cancel` | 파이프라인 실행 (한 번에 하나, `params`로 단계 설정 덮어쓰기) |
| `POST /shorts`, `GET /shorts/{key}` | 숏폼 렌더 접수(줄 세움) · 상태 (끝나면 MinIO `shorts/<key>.mp4`) |

결과를 내주는 엔드포인트는 없다. 원본 영상 목록·재생은 api, 장면 검색도 api (12-04).

작업 기록은 메모리에만 있어 서버를 다시 띄우면 사라진다 (결과 파일은 남음).

## 실행
보통은 `video-api`에서 `docker compose up`으로 같이 띄우고 ui 의 "영상 추가"에서 분석한다. 직접 돌릴 때:
```
docker compose exec analyzer python -m unittest discover -s tests          # 테스트 (video-api 폴더에서)
python -m pipeline /data/game.mp4 --only header,preprocess,segments,roi_ocr,asr,timeline,context,shorts \
  --set header.match=32655 --set header.set=1 [--start-sec 900 --max-sec 600]
```

원본 영상과 만든 숏폼은 비상업 개인 연구용으로만 쓰고 공개·배포하지 않으며 레포에 올리지 않는다. 드라마 vlm 단계는 컷 이미지를, 추천 장면 단계는 대사를 Gemini 에 보낸다 (`*.mp4`, `data/`, `outputs/`는 git 제외).
