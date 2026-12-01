FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY news_bridge ./news_bridge
COPY topics.yaml ./topics.yaml

RUN useradd --create-home --uid 10001 appuser && mkdir -p /data && chown -R appuser:appuser /data /app
USER appuser

EXPOSE 8088

CMD ["uvicorn", "news_bridge.main:app", "--host", "0.0.0.0", "--port", "8088", "--proxy-headers"]
