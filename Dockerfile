# Two images from one file:
#   dev  — development and tests (dev dependencies, source bind-mounted by
#          docker-compose.yml, runs as root). The default target.
#   prod — the centre's server (docker-compose.prod.yml): no dev tools, a
#          non-root user, translations compiled and static files collected
#          into the image.
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"

# gettext provides msgfmt for `manage.py compilemessages`.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

WORKDIR /app


FROM base AS prod

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

COPY . .

# Settings need a key and a database URL to import; neither is used here.
# static/src is the Tailwind source, not served (its output is static/css).
RUN DJANGO_SETTINGS_MODULE=config.settings.prod \
    DJANGO_SECRET_KEY=build-only DATABASE_URL=sqlite:////tmp/build.db \
    sh -c "python manage.py compilemessages --ignore=node_modules --ignore=.venv \
           && python manage.py collectstatic --noinput --ignore src"

RUN useradd --create-home --uid 1000 crm \
    && mkdir -p /app/media \
    && chown -R crm:crm /app/media
USER crm

ENV DJANGO_SETTINGS_MODULE=config.settings.prod
EXPOSE 8000
# --proxy-headers: the client address comes from Caddy (sign-in log, lockout).
CMD ["daphne", "--proxy-headers", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]


FROM base AS dev

# Dependencies first for layer caching. The venv lives outside /app so the
# dev bind mount of the source tree does not hide it.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY . .

EXPOSE 8000
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "config.asgi:application"]
