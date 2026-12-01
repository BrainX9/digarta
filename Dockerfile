# syntax=docker/dockerfile:1
# One image for the `app` and `worker` services (ADR-0006).
# Stages: builder (Python dependencies) → runtime. A frontend build stage follows with #8.

ARG PYTHON_IMAGE=python:3.14-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
# Dependencies first (cached layer), then the project itself.
COPY backend/pyproject.toml backend/uv.lock backend/README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM ${PYTHON_IMAGE} AS runtime
ARG VERSION=dev
LABEL org.opencontainers.image.title="DIGARTA" \
      org.opencontainers.image.description="Prepares documents for Paperless-ngx with local OCR, AI metadata suggestions and explicit approval" \
      org.opencontainers.image.source="https://github.com/BrainX9/digarta" \
      org.opencontainers.image.licenses="AGPL-3.0-only" \
      org.opencontainers.image.version="${VERSION}"

# OCR engine with German and English models. No Ghostscript, unpaper or pngquant (ADR-0006).
# `upgrade` pulls in Debian security fixes released after the base image was built.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* \
    # pip is not needed at runtime and ships vendored libraries with known CVEs
    && python -m pip uninstall --yes --quiet pip \
    && groupadd --system --gid 10001 digarta \
    && useradd --system --uid 10001 --gid digarta --no-create-home --shell /usr/sbin/nologin digarta

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["digarta", "healthcheck", "app"]
ENTRYPOINT ["digarta"]
CMD ["serve"]
