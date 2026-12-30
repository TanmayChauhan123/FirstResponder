"""gateway: public entrypoint. POST /checkout -> orders -> payments -> fraud."""
import logging
import os
import random

import httpx
from fastapi import FastAPI, HTTPException

from common.telemetry import Upstream, instrument, log

SERVICE = "gateway"
logger = logging.getLogger(SERVICE)
app = FastAPI(title=SERVICE)
instrument(app, SERVICE)
orders = Upstream("orders", os.getenv("ORDERS_URL", "http://orders:8000"), timeout=5.0)

PRODUCTS = [{"sku": f"SKU-{i}", "price_cents": 500 + i * 37} for i in range(1, 21)]


@app.get("/products")
async def products():
    return PRODUCTS


@app.post("/checkout")
async def checkout():
    payload = {
        "user_id": random.randint(1, 500),
        "items": [{"sku": f"SKU-{random.randint(1, 50)}", "qty": random.randint(1, 3)}
                  for _ in range(random.randint(1, 4))],
    }
    try:
        resp = await orders.request("POST", "/orders", json=payload)
    except httpx.HTTPError:
        log(logger, logging.ERROR, "orders service unreachable or timed out")
        raise HTTPException(504, "orders unavailable")
    if resp.status_code >= 400:
        log(logger, logging.ERROR, "checkout failed upstream", upstream_status=resp.status_code)
        raise HTTPException(502, "checkout failed")
    return resp.json()