"""orders: writes orders to Postgres, then charges via payments.

Faults handled here: memory_leak, slow_db.  The `bad_deploy` fault is a real git
commit to orders/config.yaml (db_pool_size) followed by POST /admin/reload.
"""
import asyncio
import logging
import os
import random
import time
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException
from prometheus_client import Gauge, Histogram
from pydantic import BaseModel

from common.config import load_yaml
from common.faults import Faults
from common.telemetry import APP_INFO, BUCKETS, Upstream, instrument, log

SERVICE = "orders"
logger = logging.getLogger(SERVICE)
DSN = os.getenv("DATABASE_URL", "postgresql://demo:demo@postgres:5432/shop")
CONFIG_PATH = os.getenv("CONFIG_PATH", "/repo/orders/config.yaml")
DEFAULTS = {"version": "0.0.0", "db_pool_size": 10, "db_acquire_timeout_s": 2.0}

DB_QUERY = Histogram("db_query_duration_seconds", "DB query latency", ["query"], buckets=BUCKETS)
POOL_IN_USE = Gauge("db_pool_connections_in_use", "DB connections currently checked out")
POOL_MAX = Gauge("db_pool_max_connections", "Configured max pool size")
POOL_WAITERS = Gauge("db_pool_waiters", "Requests waiting for a DB connection")

faults = Faults(SERVICE)
state: dict = {"pool": None, "cfg": dict(DEFAULTS)}
leaked: list[bytes] = []  # grows when the memory_leak fault is active
payments = Upstream("payments", os.getenv("PAYMENTS_URL", "http://payments:8000"), timeout=3.0)

POOL_IN_USE.set_function(lambda: (state["pool"].get_size() - state["pool"].get_idle_size()) if state["pool"] else 0)
POOL_MAX.set_function(lambda: state["pool"].get_max_size() if state["pool"] else 0)


async def apply_config() -> None:
    cfg = load_yaml(CONFIG_PATH, DEFAULTS)
    new_pool = await asyncpg.create_pool(DSN, min_size=1, max_size=int(cfg["db_pool_size"]))
    old = state["pool"]
    state.update(pool=new_pool, cfg=cfg)
    APP_INFO.clear()
    APP_INFO.labels(version=str(cfg["version"])).set(1)
    log(logger, logging.INFO, "configuration loaded", version=cfg["version"],
        db_pool_size=cfg["db_pool_size"], db_acquire_timeout_s=cfg["db_acquire_timeout_s"])
    if old:
        asyncio.create_task(old.close())


@asynccontextmanager
async def lifespan(_: FastAPI):
    for attempt in range(30):
        try:
            await apply_config()
            break
        except (OSError, asyncpg.PostgresError):
            await asyncio.sleep(1)
    else:
        raise RuntimeError("database not reachable")
    async with state["pool"].acquire() as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS orders (id BIGSERIAL PRIMARY KEY, user_id INT, "
            "total_cents INT, status TEXT, created_at TIMESTAMPTZ DEFAULT now())"
        )
    yield


app = FastAPI(title=SERVICE, lifespan=lifespan)
instrument(app, SERVICE)
app.include_router(faults.router())


@app.post("/admin/reload", include_in_schema=False)
async def reload_config():
    await apply_config()
    return state["cfg"]


class Item(BaseModel):
    sku: str
    qty: int


class Order(BaseModel):
    user_id: int
    items: list[Item]


async def timed(conn, name: str, sql: str, *args):
    start = time.perf_counter()
    try:
        return await conn.fetchval(sql, *args)
    finally:
        duration = time.perf_counter() - start
        DB_QUERY.labels(name).observe(duration)
        if duration > 0.5:
            log(logger, logging.WARNING, "slow query", query=name, duration_ms=round(duration * 1000))


@app.post("/orders")
async def create_order(order: Order):
    if (leak := faults.get("memory_leak")):
        leaked.append(os.urandom(int(leak.get("leak_kb", 200)) * 1024))

    pool, cfg = state["pool"], state["cfg"]
    POOL_WAITERS.inc()
    try:
        conn = await pool.acquire(timeout=float(cfg["db_acquire_timeout_s"]))
    except asyncio.TimeoutError:
        log(logger, logging.ERROR, "timed out acquiring database connection",
            pool_max=pool.get_max_size(), in_use=pool.get_size() - pool.get_idle_size(),
            timeout_s=cfg["db_acquire_timeout_s"])
        raise HTTPException(503, "database busy")
    finally:
        POOL_WAITERS.dec()

    try:
        total = sum(i.qty for i in order.items) * 1999
        order_id = await timed(
            conn, "insert_order",
            "INSERT INTO orders (user_id, total_cents, status) VALUES ($1, $2, 'created') RETURNING id",
            order.user_id, total,
        )
        extra = float((faults.get("slow_db") or {}).get("extra_ms", 0)) / 1000
        await timed(conn, "inventory_check", "SELECT pg_sleep($1)", random.uniform(0.08, 0.12) + extra)
    finally:
        await pool.release(conn)

    try:
        resp = await payments.request("POST", "/charge", json={"order_id": order_id, "amount_cents": total})
    except httpx.HTTPError:
        raise HTTPException(502, "payments unreachable")
    if resp.status_code != 200:
        log(logger, logging.WARNING, "payment failed", order_id=order_id, status=resp.status_code)
        raise HTTPException(502, "payment failed")
    return {"order_id": order_id, "status": "paid", "txn_id": resp.json()["txn_id"]}