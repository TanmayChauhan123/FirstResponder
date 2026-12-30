"""Per-service fault state, controlled through an /admin API.

State is persisted to a shared volume so a fault survives container restarts
(e.g. after an OOM kill). Admin calls are deliberately NOT logged or counted in
metrics: the agent must never be able to read the ground truth from telemetry.
"""
import json
import os
from pathlib import Path

from fastapi import APIRouter, Body


class Faults:
    def __init__(self, service: str):
        self.path = Path(os.getenv("FAULT_DIR", "/tmp/faults")) / f"{service}.json"
        self.active: dict = {}
        try:
            self.active = json.loads(self.path.read_text())
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.active))
        except OSError:
            pass

    def get(self, name: str):
        """Return the fault's params dict if active, else None."""
        return self.active.get(name)

    def router(self) -> APIRouter:
        r = APIRouter(prefix="/admin")

        @r.get("/faults")
        def list_faults():
            return self.active

        @r.post("/faults/{name}")
        def set_fault(name: str, params: dict | None = Body(default=None)):
            self.active[name] = params or {}
            self._save()
            return self.active

        @r.delete("/faults")
        def clear_all():
            self.active = {}
            self._save()
            return self.active

        @r.delete("/faults/{name}")
        def clear_one(name: str):
            self.active.pop(name, None)
            self._save()
            return self.active

        return r