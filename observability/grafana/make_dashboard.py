"""Generates dashboards/overview.json (run once from the repo root)."""
import json
from pathlib import Path

P = {"type": "prometheus", "uid": "prometheus"}


def ts(i, title, targets, x, y, unit="short"):
    return {
        "id": i, "title": title, "type": "timeseries", "datasource": P,
        "gridPos": {"x": x, "y": y, "w": 12, "h": 8},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "targets": [{"refId": chr(65 + n), "expr": e, "legendFormat": lg} for n, (e, lg) in enumerate(targets)],
    }


panels = [
    ts(1, "Request rate by service", [("sum by (service) (rate(http_requests_total[1m]))", "{{service}}")], 0, 0, "reqps"),
    ts(2, "5xx ratio by service", [('sum by (service) (rate(http_requests_total{status=~"5.."}[1m])) / sum by (service) (rate(http_requests_total[1m]))', "{{service}}")], 12, 0, "percentunit"),
    ts(3, "p95 latency by service", [("histogram_quantile(0.95, sum by (service, le) (rate(http_request_duration_seconds_bucket[1m])))", "{{service}}")], 0, 8, "s"),
    ts(4, "Resident memory", [("process_resident_memory_bytes", "{{service}}")], 12, 8, "bytes"),
    ts(5, "DB query p95 (orders)", [("histogram_quantile(0.95, sum by (query, le) (rate(db_query_duration_seconds_bucket[1m])))", "{{query}}")], 0, 16, "s"),
    ts(6, "DB pool (orders)", [("db_pool_connections_in_use", "in use"), ("db_pool_max_connections", "max"), ("db_pool_waiters", "waiting")], 12, 16),
    ts(7, "Failed upstream calls", [('sum by (service, upstream, outcome) (rate(upstream_requests_total{outcome!="ok"}[1m]))', "{{service}} -> {{upstream}} ({{outcome}})")], 0, 24, "ops"),
    ts(8, "Running version", [("app_info", "{{service}} {{version}}")], 12, 24),
    {
        "id": 9, "title": "Warnings & errors", "type": "logs",
        "datasource": {"type": "loki", "uid": "loki"},
        "gridPos": {"x": 0, "y": 32, "w": 24, "h": 10},
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"},
        "targets": [{"refId": "A", "queryType": "range",
                     "expr": '{service=~"gateway|orders|payments|fraud"} | json | level=~"WARNING|ERROR"'}],
    },
]

dash = {"uid": "triage-overview", "title": "Demo Shop - Service Overview", "schemaVersion": 39,
        "version": 1, "refresh": "10s", "time": {"from": "now-15m", "to": "now"}, "panels": panels}

out = Path(__file__).parent / "dashboards" / "overview.json"
out.write_text(json.dumps(dash, indent=2))
print("wrote", out)