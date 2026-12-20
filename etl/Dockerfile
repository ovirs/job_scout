FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.20 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" \
    AIRFLOW_HOME=/opt/airflow AIRFLOW__CORE__DAGS_FOLDER=/app/dags

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev
# uv compiles the dependencies' bytecode; compile the ETL's own too, as Airflow cannot write it
RUN python -m compileall -q src dags

# Run as an unprivileged user, not root. The code and the virtualenv stay root-owned, so
# Airflow can read them but not change them. Airflow writes only under AIRFLOW_HOME: the
# user owns it, and its logs directory, so a fresh airflow-logs volume mounted there
# takes that owner.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /opt/airflow --no-create-home app \
    && mkdir -p /opt/airflow/logs \
    && chown -R app:app /opt/airflow
USER app

# Compose names the Airflow component each container runs
ENTRYPOINT ["airflow"]
