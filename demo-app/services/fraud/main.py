"""fraud: tiny risk-scoring service. Fault: dependency_failure."""
import asyncio
import logging
import random

from fastapi import FastAPI, HTTPException

from common.faults import Faults
from common.telemetry import instrument, log

SERVICE = "fraud"
logger = logging.getLogger(SERVICE)
faults = Faults(SERVICE)
app = FastAPI(title=SERVICE)
instrument(app, SERVICE)
app.include_router(faults.router())


@app.post("/check")
async def check(body: dict):
    fault = faults.get("dependency_failure")
    if fault and random.random() < float(fault.get("error_rate", 1.0)):
        log(logger, logging.ERROR, "risk model backend unreachable",
            backend="risk-model:9000", error="connection refused")
        raise HTTPException(503, "risk model unavailable")
    await asyncio.sleep(random.uniform(0.01, 0.03))
    return {"risk": "high" if random.random() < 0.01 else "low"}