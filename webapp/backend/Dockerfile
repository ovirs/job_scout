FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.20 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev
# uv compiles the dependencies' bytecode; compile the app's own too, as the app cannot write it
RUN python -m compileall -q src

# Run as an unprivileged user, not root. The code and the virtualenv stay root-owned, so the
# app can read them but not change them.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --no-create-home app
USER app

EXPOSE 8000
CMD ["uvicorn", "job_scout.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
