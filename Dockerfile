# syntax=docker/dockerfile:1.7

FROM node:22-bookworm-slim AS frontend-build
WORKDIR /build/frontend
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime-build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential libsndfile1 libgomp1 ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements-engine-cpu.txt /build/requirements-engine-cpu.txt
RUN python -m venv /opt/vajin-engines/chatterbox \
    && /opt/vajin-engines/chatterbox/bin/pip install --upgrade pip \
    && /opt/vajin-engines/chatterbox/bin/pip install \
       --index-url https://download.pytorch.org/whl/cpu \
       torch==2.6.0+cpu torchaudio==2.6.0+cpu \
    && /opt/vajin-engines/chatterbox/bin/pip install -r /build/requirements-engine-cpu.txt

RUN python -m venv /opt/vajin-engines/omnivoice/onnx \
    && /opt/vajin-engines/omnivoice/onnx/bin/pip install --upgrade pip \
    && /opt/vajin-engines/omnivoice/onnx/bin/pip install \
       onnxruntime==1.24.4 tokenizers==0.22.1 \
       soundfile==0.13.1 pydub==0.25.1 'numpy>=1.26,<3' \
    && touch /opt/vajin-engines/omnivoice/onnx/.vajin-omnivoice-v1

FROM python:3.12-slim AS app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/user \
    HF_HOME=/data/huggingface \
    PATH=/app/.venv-web/bin:$PATH \
    PVS_HOST=0.0.0.0 \
    PVS_PORT=7860 \
    PVS_DATA_DIR=/data/vajin \
    PVS_ENGINE_ENV=/opt/vajin-engines/chatterbox \
    PVS_ENGINE_REQUIREMENTS=/app/backend/requirements-engine-cpu.txt \
    PVS_ENGINE_PREINSTALLED=1 \
    PVS_OMNIVOICE_ALLOWED_RUNTIME=onnx \
    PVS_OMNIVOICE_RUNTIME_DIR=/opt/vajin-engines/omnivoice

RUN apt-get update && apt-get install -y --no-install-recommends \
      libsndfile1 libgomp1 ffmpeg curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 user

WORKDIR /app
COPY --from=runtime-build /opt/vajin-engines /opt/vajin-engines
COPY backend/ ./backend/
COPY scripts/ ./scripts/
COPY frontend/package.json ./frontend/package.json
COPY --from=frontend-build /build/frontend/dist ./frontend/dist
RUN python -m venv /app/.venv-web \
    && /app/.venv-web/bin/pip install --upgrade pip \
    && /app/.venv-web/bin/pip install -r /app/backend/requirements.txt \
    && mkdir -p /data/vajin /data/huggingface /tmp/vajin \
    && chown -R user:user /app /home/user /tmp/vajin

COPY --chown=user:user deploy/huggingface/entrypoint.sh /usr/local/bin/vajin-hf-entrypoint
RUN chmod 755 /usr/local/bin/vajin-hf-entrypoint

USER user
EXPOSE 7860
HEALTHCHECK --interval=60s --timeout=5s --start-period=180s --retries=5 \
  CMD /app/.venv-web/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7860/api/health', timeout=3).read()" || exit 1

ENTRYPOINT ["/usr/local/bin/vajin-hf-entrypoint"]
