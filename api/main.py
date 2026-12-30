"""STUB webhook receiver (step 1). Replaced in step 4 by the real triage trigger."""
import logging

from fastapi import FastAPI, Request

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
app = FastAPI(title="triage-api (stub)")


@app.post("/webhook/alertmanager")
async def alertmanager(request: Request):
    payload = await request.json()
    for alert in payload.get("alerts", []):
        labels = alert.get("labels", {})
        logging.info("ALERT %s status=%s service=%s", labels.get("alertname"),
                     alert.get("status"), labels.get("service"))
    return {"received": len(payload.get("alerts", []))}