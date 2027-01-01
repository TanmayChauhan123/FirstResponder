"""Starts each MCP server over stdio and calls its tools, like the agent will.

Run from the repo root with the stack up:   python mcp_servers/smoke_test.py
"""
import asyncio
import os
import re
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).parent
failures = 0


async def session_for(script: str, calls):
    """calls: async function(session) that runs the tool calls."""
    params = StdioServerParameters(command=sys.executable, args=[str(HERE / script)],
                                   env={**os.environ})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(f"\n=== {script}: tools = {[t.name for t in tools.tools]}")
            await calls(session)


async def call(session, tool: str, args: dict | None = None) -> str:
    global failures
    result = await session.call_tool(tool, args or {})
    text = "".join(c.text for c in result.content if getattr(c, "type", "") == "text")
    bad = result.isError or text.startswith("ERROR")
    failures += bad
    print(f"\n[{'FAIL' if bad else ' ok '}] {tool}({args or {}})")
    print(text[:700] + (" ..." if len(text) > 700 else ""))
    return text


async def prometheus_calls(s):
    await call(s, "list_firing_alerts")
    await call(s, "service_health", {"service": "orders", "minutes": 5})
    await call(s, "query_instant", {"promql": "up"})


async def loki_calls(s):
    await call(s, "log_summary", {"service": "all", "minutes": 10})
    text = await call(s, "query_logs", {"service": "orders", "min_level": "INFO", "minutes": 3, "limit": 5})
    match = re.search(r"rid=([0-9a-f]{6,32})", text)
    if match:
        await call(s, "trace_request", {"request_id": match.group(1)})


async def git_calls(s):
    await call(s, "recent_commits", {"limit": 5})
    await call(s, "show_commit", {"revision": "HEAD"})
    await call(s, "file_history", {"path": "orders/config.yaml", "limit": 3})


async def main():
    await session_for("prometheus_server.py", prometheus_calls)
    await session_for("loki_server.py", loki_calls)
    await session_for("git_server.py", git_calls)
    print(f"\n{'ALL CALLS OK' if not failures else str(failures) + ' CALL(S) FAILED'}")
    sys.exit(1 if failures else 0)


asyncio.run(main())