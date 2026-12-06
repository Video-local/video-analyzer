# video-analyzer

긴 영상(LoL 중계, 드라마)을 읽어 **볼 만한 장면을 고르고**, 고른 장면을 **세로 숏폼으로 렌더**하는 분석 서버입니다.

![Python](https://img.shields.io/badge/Python-3776AB?style=flat&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-007808?style=flat&logo=ffmpeg&logoColor=white)
![faster-whisper](https://img.shields.io/badge/ASR-faster--whisper-555555?style=flat)
![TransNetV2](https://img.shields.io/badge/장면%20전환-TransNetV2-555555?style=flat)
![InsightFace](https://img.shields.io/badge/얼굴-InsightFace-555555?style=flat)
![Gemini](https://img.shields.io/badge/Gemini-8E75B2?style=flat&logo=googlegemini&logoColor=white)
![MinIO](https://img.shields.io/badge/MinIO-C72E49?style=flat&logo=minio&logoColor=white)

- **기간**: 2026.11 ~ 진행 중 · 개인 프로젝트
- **테스트**: 152개

## 하이라이트 스튜디오

영상을 올리면 장면을 읽어 추천하고, 사람이 검수한 뒤 숏폼으로 만드는 서비스입니다. 세 레포로 나뉘어 있고, ui → api → analyzer 순서로만 호출합니다.

| 레포 | 역할 |
| --- | --- |
| **video-analyzer** (여기) | 영상 분석, 장면 추천, 숏폼 렌더 (FastAPI) |
| [video-api](https://github.com/Video-local/video-api) | 결과 저장, 사람 검수, 장면 검색, 숏폼 요청 (Django REST) |
| [video-ui](https://github.com/Video-local/video-ui) | 화면: 영상 올리기, 추천 장면, 검수, 숏폼 만들기 (Django 템플릿) |

## 분석 단계

장르마다 필요한 단계만 돌립니다. 장면 나누기와 받아쓰기는 공통입니다.

| 장르 | 단계 |
| --- | --- |
| LoL 중계 | 경기 정보(op.gg) → 장면 나누기 → 화면 숫자 OCR → 해설 받아쓰기 → 경기 이벤트 → 추천 장면 |
| 드라마 | 작품·출연진(TMDB) → 장면 나누기 → 받아쓰기 → 자막 OCR → 등장인물 → 목소리 묶기 → 장면 설명 → 추천 장면 |

## 핵심 구현

### 공통 엔진

**1. 장르는 정의 한 곳으로**

장르마다 돌릴 단계, 단계 설정, 화면에 보일 단계 이름·업로드 칸·저장 위치를 `pipeline/genres.py` 한 곳에 모았습니다. analyzer가 시작할 때 이 정의를 `config/genres.json`으로 내보내고 api와 화면이 그대로 읽어, 장르를 더할 때 세 레포를 따로 고치지 않습니다. 장면 나누기(TransNetV2)와 받아쓰기(faster-whisper)는 모든 장르가 같이 씁니다.

**2. LLM은 고르고, 코드는 검사**

LLM이 추천 장면과 순위·제목을 고르면(LoL은 경기 이벤트 후보에서, 드라마는 회차 대사 전체를 읽고) 코드가 다시 검사합니다.

- 없는 대사 번호, 앞 순위와 겹치는 장면은 버림
- 제목은 길이·형식 규칙과 실제 승패를 확인해 틀리면 버림
- 구간은 장면 컷 경계까지 넓혀 말과 화면이 중간에 끊기지 않게 함
- 같은 입력·모델·프롬프트면 지난 LLM 응답을 다시 써서 비용과 결과 흔들림을 줄임

**3. 사람 검수를 분석에 반영**

- 사람이 고친 컷·대사·등장인물은 원본 결과(`analyzer.json`)를 건드리지 않고 적용본(`analyzer_fix.json`)으로 만들고, 뒤 단계는 적용본만 읽음
- 검수만 바뀌면 단계를 다시 돌리지 않고 적용본만 다시 만듦

**4. 장르별 화면 구성으로 렌더**

고른 구간들을 ffmpeg 한 번으로 이어 세로 1080x1920으로 렌더합니다. 화면 구성만 장르마다 다릅니다. LoL은 점수판과 KDA 표가 보이게 가운데를 자르고, 드라마는 인물이 잘리지 않게 원본 화면 전체를 두고 위아래를 흐린 배경으로 채웁니다. 결과는 임시 파일에 쓴 뒤 이름을 바꿔 반쯤 쓴 파일이 보이지 않게 합니다.

**5. 덮어쓰지 않는 실행 기록**

분석은 실행마다 새 폴더에 저장해 이전 결과를 덮어쓰지 않습니다. 단계가 실패하면 이유를 먼저 기록하고, 메모리 부족으로 강제 종료된 경우는 따로 알려 줍니다.

### 장르별 판독

**LoL: 킬 피드로 죽은 선수 찾기**

한타 중에는 중계 화면이 바뀌어 KDA 표가 사라지고, op.gg에도 죽은 선수 정보가 없습니다. 킬 피드 줄을 진영 색 띠로 찾고 칸마다 이 경기 챔피언 10명의 초상화와 맞춰, 결승 1세트 죽은 선수를 **8 → 26/26** 채웠습니다.

**드라마: 등장인물 이름 붙이기**

얼굴을 1초에 한 프레임씩 찾아(InsightFace) 코사인 유사도 0.45 이상끼리 한 사람으로 묶고, TMDB 출연진 사진과 맞춰 이름을 붙입니다. 목소리가 비슷한 대사를 묶어 말한 사람도 붙이며, 근거가 부족하면 비워 둡니다.

## 실행

보통은 [video-api](https://github.com/Video-local/video-api)에서 `docker compose up`으로 세 레포를 같이 띄웁니다.

```bash
docker compose exec analyzer python -m unittest discover -s tests   # 테스트 (video-api 폴더에서)
python -m pipeline /data/game.mp4 --only header,preprocess,segments,roi_ocr,asr,timeline,context,shorts \
  --set header.match=32655 --set header.set=1
```

단계별 입출력, MinIO 저장 위치, HTTP 엔드포인트는 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)에 있습니다.

## 데이터 사용

원본 영상과 만든 숏폼은 비상업 개인 연구용으로만 쓰고, 공개·배포하지 않으며 레포에 올리지 않습니다.
