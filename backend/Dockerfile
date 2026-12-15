FROM python:3.12.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# The root requirements.txt and application/migrations are supplied by the
# backend implementation; do not generate placeholders in this image.
COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home app \
    && mkdir -p /app/.data/media \
    && chown -R app:app /app/.data

COPY --chown=app:app backend/ ./backend/
# Only copy migration inputs explicitly so local .env files and other secrets
# never enter the image. These inputs are owned by the backend implementation.
COPY --chown=app:app alembic.ini ./alembic.ini
COPY --chown=app:app db/ ./db/
COPY --chown=app:app frontend/ ./frontend/

USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=10 \
    CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8000), timeout=3).close()"
CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
