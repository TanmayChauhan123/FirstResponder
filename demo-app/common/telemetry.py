"""Shared telemetry: JSON logs, Prometheus metrics, request-id propagation."""
import contextvars
import json
import logging
import sys
import time
import uuid

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

request_id_var = contextvars.ContextVar("request_id", default="-")
_service = "app"
BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)

HTTP_REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds", "HTTP request latency", ["method", "route"], buckets=BUCKETS
)
UPSTREAM_REQUESTS = Counter(
    "upstream_requests_total", "Outbound calls to other services", ["upstream", "outcome"]
)
UPSTREAM_LATENCY = Histogram(
    "upstream_request_duration_seconds", "Outbound call latency", ["upstream"], buckets=BUCKETS
)
APP_INFO = Gauge("app_info", "Running version (from deployed config)", ["version"])


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
        payload = {
            "ts": f"{ts}.{int(record.msecs):03d}Z",
            "level": record.levelname,
            "service": _service,
            "request_id": request_id_var.get(),
            "msg": record.getMessage(),
        }
        payload.update(getattr(record, "fields", {}) or {})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging(service: str) -> None:
    global _service
    _service = service
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def log(logger: logging.Logger, level: int, msg: str, **fields) -> None:
    logger.log(level, msg, extra={"fields": fields})


def instrument(app: FastAPI, service: str) -> None:
    """Add /metrics, /health and a middleware that records metrics + request logs."""
    setup_logging(service)
    logger = logging.getLogger(f"{service}.http")

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.middleware("http")
    async def observe(request: Request, call_next):
        if request.url.path.startswith(("/admin", "/metrics", "/health")):
            return await call_next(request)
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        token = request_id_var.set(rid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("unhandled exception")
            response = JSONResponse({"error": "internal error"}, status_code=500)
        duration = time.perf_counter() - start
        route = getattr(request.scope.get("route"), "path", "unmatched")
        HTTP_REQUESTS.labels(request.method, route, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, route).observe(duration)
        log(
            logger,
            logging.ERROR if response.status_code >= 500 else logging.INFO,
            "request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round(duration * 1000, 1),
        )
        response.headers["x-request-id"] = rid
        request_id_var.reset(token)
        return response


class Upstream:
    """httpx client wrapper that records metrics and propagates x-request-id."""

    def __init__(self, name: str, base_url: str, timeout: float):
        self.name = name
        self.client = httpx.AsyncClient(base_url=base_url, timeout=timeout)
        self.logger = logging.getLogger(f"upstream.{name}")

    async def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = {"x-request-id": request_id_var.get()}
        start = time.perf_counter()
        try:
            resp = await self.client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            outcome = "timeout" if isinstance(exc, httpx.TimeoutException) else "error"
            UPSTREAM_REQUESTS.labels(self.name, outcome).inc()
            UPSTREAM_LATENCY.labels(self.name).observe(time.perf_counter() - start)
            log(self.logger, logging.WARNING, f"call to {self.name} failed",
                upstream=self.name, error=type(exc).__name__, path=path)
            raise
        UPSTREAM_REQUESTS.labels(self.name, "ok" if resp.status_code < 500 else "error").inc()
        UPSTREAM_LATENCY.labels(self.name).observe(time.perf_counter() - start)
        return resp