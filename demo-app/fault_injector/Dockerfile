FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir httpx==0.28.1 \
    && git config --global --add safe.directory '*'
WORKDIR /app
COPY inject.py .
ENTRYPOINT ["python", "/app/inject.py"]