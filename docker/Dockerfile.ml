# Isolated ML training & ONNX export image (Cold Path ONLY — never run in live container).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# libgomp1 is required by LightGBM Linux wheels.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/research
COPY research/pyproject.toml ./
COPY research/src ./src
RUN pip install --upgrade pip && pip install ".[ml,dev]"
