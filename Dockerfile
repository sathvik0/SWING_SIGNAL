FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data/storage /app/var && chown -R app:app /data /app/var
COPY pyproject.toml ./
COPY app ./app
RUN pip install ".[dashboard]"
COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts
COPY dashboard ./dashboard
USER app
EXPOSE 8000 8501
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://localhost:8000/healthz')" || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
