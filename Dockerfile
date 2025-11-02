FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Etc/UTC

WORKDIR /app

# Install Poetry and project dependencies
RUN pip install --no-cache-dir poetry

COPY pyproject.toml /app/pyproject.toml
# If you later add poetry.lock, copy it as well for reproducible builds
# COPY poetry.lock /app/poetry.lock
RUN poetry config virtualenvs.create false \
 && poetry install --only main --no-interaction --no-ansi

COPY app/fastmile_service.py /app/fastmile_service.py

USER nobody

HEALTHCHECK --interval=1m --timeout=5s CMD pgrep -f fastmile_service.py || exit 1

ENTRYPOINT ["python", "/app/fastmile_service.py"]
