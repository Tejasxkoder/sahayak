FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the package first. Dependencies change less often than the migrations, so a migration
# edit does not reinstall everything.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --system --create-home --uid 10001 sahayak
USER sahayak

ENV PORT=8000
EXPOSE 8000

# Apply pending migrations, then start. $PORT is set by hosts such as Render and Fly.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn --factory sahayak.main:create_app --host 0.0.0.0 --port ${PORT}"]
