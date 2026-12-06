"""analyzer 테스트. 컨테이너에 저장소 설정(S3_ENDPOINT_URL)이 있어도 실제 MinIO 에 올리지 않게 끈다.
저장소를 쓰는 테스트(test_store)는 가짜 클라이언트로 바꿔 끼운다."""
import os

os.environ.pop("S3_ENDPOINT_URL", None)
