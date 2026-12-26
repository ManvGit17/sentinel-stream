# The agent layer: one entry point, `agent-service`.
# Build from the repo root: docker compose --profile agents build
# The embedding and reranking models are not inside the image; `make rag-index` downloads them and
# Compose mounts them read-only.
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
RUN uv sync --frozen --no-dev --no-install-workspace --package investigator

COPY services/common/src services/common/src
COPY services/rag/src services/rag/src
COPY services/investigator/src services/investigator/src
RUN uv sync --frozen --no-dev --no-editable --package investigator

FROM python:3.13.18-slim-trixie
RUN useradd --uid 10001 --create-home agent
COPY --from=build /app/.venv /app/.venv
COPY contracts /app/contracts
COPY infra/agents/assets.yaml /app/agents/assets.yaml
COPY services/investigator/prompts /app/agents/prompts
ENV PATH=/app/.venv/bin:$PATH \
    SENTINEL_CONTRACTS_DIR=/app/contracts \
    AGENT_ASSETS_PATH=/app/agents/assets.yaml \
    AGENT_PROMPTS_DIR=/app/agents/prompts \
    PYTHONUNBUFFERED=1
USER agent
WORKDIR /home/agent
CMD ["agent-service"]
