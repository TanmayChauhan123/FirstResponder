"""Shared helpers for the FirstResponder MCP servers. Everything here is READ-ONLY.

NOTE: MCP stdio servers talk over stdout, so never print() to stdout in a server.
Logging goes to stderr.
"""
import functools
import logging
import os
import re
import sys
from datetime import datetime, timezone

import httpx

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
LOKI_URL = os.getenv("LOKI_URL", "http://localhost:3100").rstrip("/")
SERVICES = ("gateway", "orders", "payments", "fraud")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def check_service(name: str) -> str:
    """Validate a service name before it is interpolated into PromQL/LogQL."""
    if not _NAME_RE.match(name or ""):
        raise ValueError(f"invalid service name {name!r}; use one of {', '.join(SERVICES)}")
    return name


def clamp(value, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def truncate(text: str, limit: int = 6000) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated, {len(text) - limit} more characters]"


def hhmmss(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime("%H:%M:%S")


async def get_json(url: str, params: dict | None = None, timeout: float = 15.0) -> dict:
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()


def safe_tool(fn):
    """Turn exceptions into readable error strings so the LLM can react to them."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return f"ERROR: {type(exc).__name__}: {exc}"

    return wrapper