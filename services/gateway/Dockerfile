# The analyst gateway: one entry point, `gateway`.
# Build from the repo root: docker compose --profile ui build
FROM python:3.13.18-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_HTTP_TIMEOUT=180
WORKDIR /app

# Dependency layer first: it only changes when a pyproject.toml or the lockfile does. uv needs
# the pyproject.toml of every workspace member to read the lock.
COPY pyproject.toml uv.lock ./
COPY services/common/pyproject.toml services/common/pyproject.toml
COPY services/gateway/pyproject.toml services/gateway/pyproject.toml
COPY services/investigator/pyproject.toml services/investigator/pyproject.toml
COPY services/replayer/pyproject.toml services/replayer/pyproject.toml
COPY services/rag/pyproject.toml services/rag/pyproject.toml
COPY services/scorers/pyproject.toml services/scorers/pyproject.toml
COPY ml/pyproject.toml ml/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-workspace --package gateway

COPY services/common/src services/common/src
COPY services/gateway/src services/gateway/src
RUN uv sync --frozen --no-dev --no-editable --package gateway

FROM python:3.13.18-slim-trixie
RUN useradd --uid 10001 --create-home gateway
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    GATEWAY_HOST=0.0.0.0
USER gateway
WORKDIR /home/gateway
CMD ["gateway"]
