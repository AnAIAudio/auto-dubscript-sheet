# Node.js는 Claude CLI를 설치하는 빌드 단계에서만 사용한다.
FROM node:26.15.0-trixie-slim AS claude

RUN npm install --global @anthropic-ai/claude-code@2.1.337

FROM python:3.11.18-slim-trixie AS base

WORKDIR /app

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONUTF8=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/data/huggingface \
    OMP_NUM_THREADS=2 \
    OMP_THREAD_LIMIT=1

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        libgomp1 \
        libsndfile1 \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-kor \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv
COPY --from=claude \
    /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe \
    /usr/local/bin/claude
RUN claude --version

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# 앱이 생성하는 파일은 /data 볼륨에 보관한다.
RUN useradd --uid 10001 --user-group --create-home app \
    && install -d -o app -g app /data \
    && install -d /home/app/panns_data \
    && ln -s /data/jobs /app/jobs \
    && ln -s /data/shows /app/shows \
    && ln -s /data/models /app/models \
    && ln -s /data/usage /home/app/.jwtool \
    && touch /etc/auto-dubscript-sheet-image

# 오프라인 음향 분석에 필요한 PANNs 모델과 분류 라벨을 이미지에 포함한다.
ADD --chmod=0444 \
    --checksum=sha256:dd3b4043a87d4ec13df8082c0fcfee3fb5084151808e47e060987a95eabdd142 \
    https://zenodo.org/records/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1 \
    /home/app/panns_data/Cnn14_DecisionLevelMax_mAP=0.385.pth
ADD --chmod=0444 \
    --checksum=sha256:cdd1049833c4b86127c2773ac0d14a2754b6a6d0d1798002ed5c66e699708429 \
    https://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv \
    /home/app/panns_data/class_labels_indices.csv

ADD --chmod=0444 https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem /etc/ssl/certs/rds-global-bundle.pem

COPY ct ./ct
COPY rules ./rules

FROM base AS test

RUN apt-get update && apt-get install -y --no-install-recommends postgresql \
    && rm -rf /var/lib/apt/lists/*

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked
COPY tests ./tests

USER app
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]

FROM base AS runtime

USER app
EXPOSE 8790
CMD ["python", "-m", "ct.web"]
