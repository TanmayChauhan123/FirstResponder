"""MCP server: read-only access to service logs in Loki."""
import json
import re
import time
from collections import Counter

from mcp.server.fastmcp import FastMCP

from mcp_common import (LOKI_URL, SERVICES, check_service, clamp, get_json,
                        hhmmss, safe_tool, truncate)

mcp = FastMCP("firstresponder-loki")
ALL = "|".join(SERVICES)
LEVELS = {"INFO": "INFO|WARNING|ERROR", "WARNING": "WARNING|ERROR", "ERROR": "ERROR"}
_ID_RE = re.compile(r"^[0-9a-f]{6,32}$")


def selector(service: str, min_level: str) -> str:
    level = LEVELS.get(min_level.upper())
    if level is None:
        raise ValueError("min_level must be INFO, WARNING or ERROR")
    svc = f'service=~"{ALL}"' if service in ("all", "") else f'service="{check_service(service)}"'
    return f'{{{svc},level=~"{level}"}}'


async def fetch(logql: str, minutes: int, limit: int) -> list[tuple[int, str, str]]:
    end = time.time_ns()
    data = await get_json(f"{LOKI_URL}/loki/api/v1/query_range", {
        "query": logql, "start": end - minutes * 60 * 1_000_000_000, "end": end,
        "limit": limit, "direction": "backward"})
    rows = []
    for stream in data["data"]["result"]:
        svc = stream["stream"].get("service", "?")
        for ts, line in stream["values"]:
            rows.append((int(ts), svc, line))
    rows.sort()
    return rows


def parse(line: str) -> dict:
    try:
        d = json.loads(line)
        return d if isinstance(d, dict) else {"msg": line}
    except json.JSONDecodeError:
        return {"msg": line}


def fmt(ts_ns: int, svc: str, line: str) -> str:
    d = parse(line)
    level, msg, rid = d.pop("level", "?"), d.pop("msg", ""), d.pop("request_id", "-")
    for k in ("ts", "service"):
        d.pop(k, None)
    extras = " ".join(f"{k}={str(v)[:200]}" for k, v in d.items())
    return f"{hhmmss(ts_ns / 1e9)} {level:<7} {svc:<8} {msg} {extras} [rid={rid}]".replace("  ", " ")


@mcp.tool()
@safe_tool
async def query_logs(service: str = "all", min_level: str = "WARNING", contains: str = "",
                     minutes: int = 15, limit: int = 40) -> str:
    """Fetch recent log lines (newest last, times UTC). service: gateway, orders, payments,
    fraud or all. min_level: INFO (everything), WARNING (warnings+errors) or ERROR.
    contains: optional text the line must include (e.g. 'pool' or 'timeout').
    Each line ends with [rid=<request_id>] which you can pass to trace_request."""
    minutes, limit = clamp(minutes, 1, 240), clamp(limit, 1, 100)
    query = selector(service, min_level)
    if contains:
        text = contains[:100].replace("\\", "\\\\").replace('"', '\\"')
        query += f' |= "{text}"'
    rows = await fetch(query, minutes, limit)
    if not rows:
        return "No matching log lines."
    lines = [fmt(*r) for r in rows]
    return truncate(f"{len(lines)} lines (UTC, oldest first):\n" + "\n".join(lines), 8000)


@mcp.tool()
@safe_tool
async def log_summary(service: str = "all", minutes: int = 10) -> str:
    """Summarise WARNING and ERROR logs over the last N minutes: counts per level and the most
    frequent messages with first/last time and an example request id. Best first step for logs."""
    minutes = clamp(minutes, 1, 120)
    rows = await fetch(selector(service, "WARNING"), minutes, 1000)
    if not rows:
        return "No warnings or errors in this window."
    by_level, groups = Counter(), {}
    for ts, svc, line in rows:
        d = parse(line)
        level, msg = d.get("level", "?"), d.get("msg", "")
        by_level[level] += 1
        key = (svc, level, msg if msg != "request" else f"request {d.get('path', '')} -> {d.get('status', '')}")
        g = groups.setdefault(key, {"count": 0, "first": ts, "last": ts, "rid": d.get("request_id")})
        g["count"] += 1
        g["last"] = ts
    top = sorted(groups.items(), key=lambda kv: kv[1]["count"], reverse=True)[:10]
    report = {
        "window_minutes": minutes, "lines_sampled": len(rows), "by_level": dict(by_level),
        "top_messages": [{"service": k[0], "level": k[1], "message": k[2], "count": g["count"],
                          "first": hhmmss(g["first"] / 1e9), "last": hhmmss(g["last"] / 1e9),
                          "example_request_id": g["rid"]} for k, g in top]}
    return truncate(json.dumps(report, separators=(",", ":")), 7000)


@mcp.tool()
@safe_tool
async def trace_request(request_id: str) -> str:
    """Show every log line, across all services, for one request id (from a [rid=...] field).
    Use it to follow a failing request through gateway -> orders -> payments -> fraud."""
    if not _ID_RE.match(request_id or ""):
        raise ValueError("request_id must be 6-32 lowercase hex characters")
    rows = await fetch(f'{{service=~"{ALL}"}} |= "{request_id}"', 60, 100)
    if not rows:
        return "No log lines found for that request id in the last hour."
    return truncate("\n".join(fmt(*r) for r in rows), 8000)


if __name__ == "__main__":
    mcp.run()