FROM python:3.13-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

# The AP2 SDK is pinned to an upstream Git commit in pyproject.toml.
RUN apt-get update \
    && apt-get install --no-install-recommends -y git \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src

RUN python -m pip wheel --wheel-dir /wheels .


FROM python:3.13-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NPG_MCP_HOST=0.0.0.0 \
    NPG_MCP_PORT=8082

RUN groupadd --system merchant \
    && useradd --system --gid merchant --create-home merchant \
    && mkdir -p /data \
    && chown merchant:merchant /data

COPY --from=builder /wheels /wheels
# All transitive wheels, including the pinned AP2 wheel, are built in the
# builder. Install the wheel set directly so runtime does not need Git.
RUN python -m pip install --no-cache-dir --no-deps /wheels/* \
    && rm -rf /wheels

USER merchant

VOLUME ["/data"]

EXPOSE 8082

ENTRYPOINT ["npg-mcp-server"]
