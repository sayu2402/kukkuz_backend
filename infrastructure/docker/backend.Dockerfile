FROM ghcr.io/astral-sh/uv:0.13.16@sha256:492bbd8e3e2c99944a4c1d7b27710e89394d969552b744997797029223094c09 AS uv
FROM python:3.14.11-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN groupadd --system kukkuz && useradd --system --gid kukkuz --create-home kukkuz \
    && install -d -o kukkuz -g kukkuz /app \
    && install -d -m 0700 -o kukkuz -g kukkuz /home/kukkuz/customer-mail /home/kukkuz/catalog-media
WORKDIR /app
COPY --chown=kukkuz:kukkuz pyproject.toml uv.lock .python-version ./
USER kukkuz
RUN uv sync --locked --no-dev
COPY --chown=kukkuz:kukkuz manage.py openapi.yaml ./
COPY --chown=kukkuz:kukkuz apps/ ./apps/
COPY --chown=kukkuz:kukkuz common/ ./common/
COPY --chown=kukkuz:kukkuz kukkuz/ ./kukkuz/
COPY --chown=kukkuz:kukkuz tests/ ./tests/
ENV PATH=/app/.venv/bin:$PATH
