FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first (cached unless they change), pinned by the lock file.
COPY pyproject.toml requirements.lock ./
COPY app ./app
RUN pip install -c requirements.lock .

# The sample recording, for replay mode (WIKIPULSE_SOURCE=replay).
COPY tests/data/sample_events.jsonl ./tests/data/sample_events.jsonl

RUN useradd --create-home --uid 10001 wikipulse
USER wikipulse

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
