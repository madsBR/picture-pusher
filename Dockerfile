# picture-pusher: takes Reolink snapshots and pushes them to a server over SFTP.
# Built for linux/amd64 and linux/arm64 (64-bit Raspberry Pi OS).
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so code changes don't reinstall them. The reolink-api submodule is a
# path dependency, so it must be here before uv sync.
COPY pyproject.toml uv.lock .python-version README.md ./
COPY reolink-api/ ./reolink-api/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY src/ ./src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

RUN useradd --system --uid 1000 --home-dir /app app \
    && mkdir -p /spool /config \
    && chown app:app /spool
USER app

# Mount the SSH key and known_hosts at /config (read-only), and keep /spool on a volume so
# pictures waiting for upload survive a container restart. Everything else comes from
# PUSHER_* and REOLINK_* environment variables (docker run --env-file).
ENV PATH="/app/.venv/bin:$PATH" \
    PUSHER_SSH_KEY=/config/id_ed25519 \
    PUSHER_KNOWN_HOSTS=/config/known_hosts \
    PUSHER_SPOOL_DIR=/spool
VOLUME ["/spool"]

ENTRYPOINT ["picture-pusher"]
