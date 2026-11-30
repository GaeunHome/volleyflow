# The API, ready for any host that runs a container. The frontend is static
# files and is not part of this image.

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.0 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

# Dependencies first and on their own, so a change to the code does not
# reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY alembic ./alembic
COPY alembic.ini ./
RUN uv sync --locked --no-dev

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000
# Hosts such as Render choose the port through $PORT.
CMD ["sh", "-c", "exec uvicorn volleyflow.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
