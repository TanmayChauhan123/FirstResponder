"""MCP server: read-only access to Prometheus metrics and alerts."""
import asyncio
import json
import math
import time

from mcp.server.fastmcp import FastMCP

from mcp_common import (PROMETHEUS_URL, SERVICES, check_service, clamp, get_json,
                        hhmmss, safe_tool, truncate)

mcp = FastMCP("firstresponder-prometheus")


async def prom(path: str, params: dict) -> dict:
    data = await get_json(f"{PROMETHEUS_URL}{path}", params)
    if data.get("status") != "success":
        raise RuntimeError(data.get("error", "query failed"))
    return data["data"]


def sig(x: float) -> float:
    return float(f"{x:.4g}")


def summarize(values: list, points: int = 6) -> dict | None:
    """Compress a series into start/now/min/max/avg plus a few samples (saves LLM context)."""
    pairs = [(float(t), float(v)) for t, v in values if math.isfinite(float(v))]
    if not pairs:
        return None
    nums = [v for _, v in pairs]
    if len(pairs) > points:
        idx = sorted({round(i * (len(pairs) - 1) / (points - 1)) for i in range(points)})
    else:
        idx = list(range(len(pairs)))
    return {
        "first_seen": hhmmss(pairs[0][0]), "last_seen": hhmmss(pairs[-1][0]),
        "start": sig(nums[0]), "now": sig(nums[-1]),
        "min": sig(min(nums)), "max": sig(max(nums)), "avg": sig(sum(nums) / len(nums)),
        "samples": [[hhmmss(pairs[i][0]), sig(pairs[i][1])] for i in idx],
    }


async def range_series(expr: str, minutes: int) -> list[dict]:
    end = time.time()
    data = await prom("/api/v1/query_range", {
        "query": expr, "start": end - minutes * 60, "end": end,
        "step": max(5, minutes * 60 // 120)})
    out = []
    for series in data["result"]:
        summary = summarize(series["values"])
        if summary:
            labels = {k: v for k, v in series["metric"].items() if k != "__name__"}
            out.append({"labels": labels, **summary})
    out.sort(key=lambda s: s["max"], reverse=True)
    return out


def dump(obj) -> str:
    return truncate(json.dumps(obj, separators=(",", ":")), 7000)


@mcp.tool()
@safe_tool
async def list_firing_alerts() -> str:
    """List alerts that are currently firing or pending in Prometheus.
    Start here to see what is wrong right now. Times are UTC."""
    data = await prom("/api/v1/alerts", {})
    alerts = [{
        "alert": a["labels"].get("alertname"), "service": a["labels"].get("service"),
        "severity": a["labels"].get("severity"), "state": a["state"],
        "active_since": a.get("activeAt"), "summary": a["annotations"].get("description"),
    } for a in data["alerts"]]
    return dump(alerts) if alerts else "No alerts are firing or pending."


@mcp.tool()
@safe_tool
async def service_health(service: str, minutes: int = 10) -> str:
    """One-call health report for a service (gateway, orders, payments or fraud) over the last
    N minutes: request rate, 5xx error ratio, p95 latency, memory (RSS), restarts, failed
    upstream calls, running version, and (for orders) database pool and query latency.
    Each metric lists start/now/min/max so you can see what changed and when. Times are UTC."""
    svc = check_service(service)
    minutes = clamp(minutes, 2, 120)
    s = f'service="{svc}"'
    queries = {
        "request_rate_per_s": f"sum(rate(http_requests_total{{{s}}}[1m]))",
        "error_ratio_5xx": (f'sum(rate(http_requests_total{{{s},status=~"5.."}}[1m]))'
                            f"/sum(rate(http_requests_total{{{s}}}[1m]))"),
        "p95_latency_seconds": (f"histogram_quantile(0.95,sum by (le)"
                                f"(rate(http_request_duration_seconds_bucket{{{s}}}[1m])))"),
        "memory_rss_bytes": f"process_resident_memory_bytes{{{s}}}",
        "process_start_time": f"process_start_time_seconds{{{s}}}",
        "failed_upstream_calls_per_s": (f'sum by (upstream,outcome)'
                                        f'(rate(upstream_requests_total{{{s},outcome!="ok"}}[1m]))'),
        "running_version": f"app_info{{{s}}}",
        "db_pool_in_use": f"db_pool_connections_in_use{{{s}}}",
        "db_pool_max": f"db_pool_max_connections{{{s}}}",
        "db_pool_waiters": f"db_pool_waiters{{{s}}}",
        "db_query_p95_seconds": (f"histogram_quantile(0.95,sum by (le,query)"
                                 f"(rate(db_query_duration_seconds_bucket{{{s}}}[1m])))"),
    }
    results = await asyncio.gather(*(range_series(q, minutes) for q in queries.values()))
    report = {name: r for name, r in zip(queries, results) if r}
    if not report:
        return f"No metrics found for service '{svc}'. Valid services: {', '.join(SERVICES)}."
    return dump({"service": svc, "window_minutes": minutes, "metrics": report})


@mcp.tool()
@safe_tool
async def query_range(promql: str, minutes: int = 15) -> str:
    """Run any PromQL expression over the last N minutes. Returns per-series summaries
    (start, now, min, max, avg, first/last seen, a few samples), highest max first, top 8 series.
    Useful metrics: http_requests_total{service,route,status}, http_request_duration_seconds_bucket,
    upstream_requests_total{upstream,outcome}, process_resident_memory_bytes,
    process_start_time_seconds, db_pool_connections_in_use, db_pool_waiters,
    db_query_duration_seconds_bucket{query}, app_info{version}."""
    minutes = clamp(minutes, 1, 240)
    series = await range_series(promql, minutes)
    if not series:
        return "No data for this query. Check metric and label names."
    note = f" (showing top 8 of {len(series)})" if len(series) > 8 else ""
    return dump({"window_minutes": minutes, "note": note.strip(), "series": series[:8]})


@mcp.tool()
@safe_tool
async def query_instant(promql: str) -> str:
    """Run a PromQL expression and return the current value of each resulting series."""
    data = await prom("/api/v1/query", {"query": promql})
    rows = []
    for item in data["result"][:20]:
        labels = {k: v for k, v in item["metric"].items() if k != "__name__"}
        value = float(item["value"][1])
        rows.append({"labels": labels, "value": sig(value) if math.isfinite(value) else str(value)})
    return dump(rows) if rows else "No data for this query."


if __name__ == "__main__":
    mcp.run()