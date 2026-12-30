"""payments: charges an order after a fraud check. Reads config from the git repo."""
import asyncio
import logging
import os
import random
import uuid

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from common.config import load_yaml
from common.faults import Faults
from common.telemetry import APP_INFO, Upstream, instrument, log

SERVICE = "payments"
logger = logging.getLogger(SERVICE)
cfg = load_yaml(
    os.getenv("CONFIG_PATH", "/repo/payments/config.yaml"),
    {"version": "0.0.0", "fraud_timeout_s": 1.5, "fraud_retries": 2},
)
faults = Faults(SERVICE)
fraud = Upstream("fraud", os.getenv("FRAUD_URL", "http://fraud:8000"), timeout=float(cfg["fraud_timeout_s"]))

app = FastAPI(title=SERVICE)
instrument(app, SERVICE)
app.include_router(faults.router())
APP_INFO.labels(version=str(cfg["version"])).set(1)
log(logger, logging.INFO, "configuration loaded", version=cfg["version"],
    fraud_timeout_s=cfg["fraud_timeout_s"], fraud_retries=cfg["fraud_retries"])


class Charge(BaseModel):
    order_id: int
    amount_cents: int


@app.post("/charge")
async def charge(req: Charge):
    result = None
    for attempt in range(1, int(cfg["fraud_retries"]) + 1):
        reason = None
        try:
            resp = await fraud.request("POST", "/check", json=req.model_dump())
            if resp.status_code == 200:
                result = resp.json()
                break
            reason = f"status {resp.status_code}"
        except httpx.HTTPError as exc:
            reason = type(exc).__name__
        log(logger, logging.WARNING, "fraud check failed",
            attempt=attempt, reason=reason, order_id=req.order_id)
    if result is None:
        log(logger, logging.ERROR, "fraud check unavailable, rejecting charge", order_id=req.order_id)
        raise HTTPException(503, "fraud check unavailable")
    if result["risk"] == "high":
        raise HTTPException(402, "charge declined")
    await asyncio.sleep(random.uniform(0.02, 0.05))
    return {"txn_id": uuid.uuid4().hex[:10], "status": "approved"}