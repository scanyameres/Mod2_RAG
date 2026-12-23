# Rulebook in a container (e.g. Render's free web service, Fly.io).
# The library (library/ and data/library.db) is part of the image; data/app.db is not: on a host
# whose disk is lost at restart, set BACKUP_REPO and GITHUB_TOKEN so it is restored at start-up.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1 FORWARDED_ALLOW_IPS="*"
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev
EXPOSE 8000
CMD ["sh", "-c", "uv run --no-sync rulebook --host 0.0.0.0 --port ${PORT:-8000}"]
