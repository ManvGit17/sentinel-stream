# One image, two entry points: `flow-scorer` and `log-scorer` (Compose sets the command).
# Build from the repo root: docker compose --profile app build
# No model is inside the image; models come from the registry at runtime (docs/adr/0014).
FROM python:3.13.18-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /bin/
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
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
RUN uv sync --frozen --no-dev --no-install-workspace --package scorers

COPY services/common/src services/common/src
COPY services/scorers/src services/scorers/src
RUN uv sync --frozen --no-dev --no-editable --package scorers

FROM python:3.13.18-slim-trixie
# LightGBM needs OpenMP.
RUN apt-get update \
    && apt-get install --no-install-recommends -y libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home scorer \
    && mkdir /models && chown scorer /models
COPY --from=build /app/.venv /app/.venv
# The contracts are validated by BaseConsumer; the loader looks for contracts/ next to the package.
COPY contracts /app/contracts
ENV PATH=/app/.venv/bin:$PATH \
    SENTINEL_CONTRACTS_DIR=/app/contracts \
    PYTHONUNBUFFERED=1
USER scorer
WORKDIR /home/scorer
