FROM python:3.13-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

COPY pyproject.toml README.md ./
COPY src ./src

RUN python -m pip wheel --wheel-dir /wheels .


FROM python:3.13-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MCP_MERCHANT_HOST=0.0.0.0 \
    MCP_MERCHANT_PORT=8082

RUN groupadd --system merchant \
    && useradd --system --gid merchant --create-home merchant

COPY --from=builder /wheels /wheels
RUN python -m pip install --no-cache-dir /wheels/* \
    && rm -rf /wheels

USER merchant

EXPOSE 8082

ENTRYPOINT ["merchant_mcp"]
