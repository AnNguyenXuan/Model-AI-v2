FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

WORKDIR /app

# Tạo user non-root để chạy an toàn trên VPS Linux
RUN useradd --create-home --shell /bin/bash botuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY config/ ./config/
COPY src/ ./src/
COPY scripts/ ./scripts/

RUN mkdir -p /app/data /app/logs && chown -R botuser:botuser /app

USER botuser

HEALTHCHECK --interval=60s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "import os, sys; sys.exit(0 if os.path.exists('/app/main.py') else 1)"

CMD ["python", "main.py", "--mode", "live", "--config", "config/config.yaml"]
