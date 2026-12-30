#!/usr/bin/env python3
"""Fault injector + demo git repo seeder.

  inject.py init-repo                 seed the demo git repo (runs automatically on `up`)
  inject.py list                      show available faults
  inject.py inject <fault> [k=v ...]  inject a fault (prints ground-truth JSON)
  inject.py status                    show active faults
  inject.py clear                     remove all faults (reverts bad_deploy)
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

REPO = Path(os.getenv("REPO_PATH", "/repo"))
STATE = REPO / ".git" / "injector_state.json"
URLS = {
    "orders": os.getenv("ORDERS_URL", "http://orders:8000"),
    "fraud": os.getenv("FRAUD_URL", "http://fraud:8000"),
}

# category + root_cause_service are the ground truth used later by the eval harness.
FAULTS = {
    "memory_leak": dict(service="orders", params={"leak_kb": 200},
                        description="orders retains memory on every request -> RSS climbs, OOM kills"),
    "slow_db": dict(service="orders", params={"extra_ms": 600},
                    description="orders' inventory query becomes slow -> latency, pool pressure"),
    "bad_deploy": dict(service="orders", params={},
                       description="git commit shrinks orders db_pool_size to 1 -> pool exhaustion"),
    "dependency_failure": dict(service="fraud", params={"error_rate": 1.0},
                               description="fraud returns 503 -> payments, orders, gateway fail"),
}

# ----------------------------------------------------------------------------- git helpers


def git(*args: str, date: str | None = None, author: str = "ci-bot") -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": f"{author}@shop.example",
           "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": f"{author}@shop.example"}
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    out = subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True, text=True, env=env)
    return out.stdout.strip()


def orders_cfg(version: str, pool: int) -> str:
    return f"version: {version}\ndb_pool_size: {pool}\ndb_acquire_timeout_s: 2.0\n"


def payments_cfg(version: str, retries: int) -> str:
    return f"version: {version}\nfraud_timeout_s: 1.5\nfraud_retries: {retries}\n"


CHANGELOG = "# Changelog\n\n- orders 1.4.2: maintenance release\n- payments 2.3.1: retry fraud check\n"

SEED = [  # (message, author, days_ago, files)  -- realistic, mostly harmless history
    ("chore: initial service configs", "alice", 21,
     {"orders/config.yaml": orders_cfg("1.0.0", 5), "payments/config.yaml": payments_cfg("2.3.0", 1),
      "CHANGELOG.md": "# Changelog\n"}),
    ("feat(orders): raise db pool to 10 for holiday traffic", "bob", 14,
     {"orders/config.yaml": orders_cfg("1.3.0", 10)}),
    ("fix(payments): retry fraud check on timeout", "carol", 9,
     {"payments/config.yaml": payments_cfg("2.3.1", 2)}),
    ("feat(orders): add idempotency key support", "bob", 5,
     {"orders/config.yaml": orders_cfg("1.4.0", 10)}),
    ("docs: update changelog", "alice", 3, {"CHANGELOG.md": CHANGELOG}),
    ("chore(orders): bump version to 1.4.2", "dave", 1,
     {"orders/config.yaml": orders_cfg("1.4.2", 10)}),
]


def init_repo() -> None:
    if (REPO / ".git").exists():
        print("demo repo already initialised")
        return
    REPO.mkdir(parents=True, exist_ok=True)
    git("init", "-b", "main")
    for msg, author, days_ago, files in SEED:
        for rel, content in files.items():
            p = REPO / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        git("add", "-A")
        date = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - days_ago * 86400))
        git("commit", "-m", msg, date=date, author=author)
    print(f"seeded demo repo with {len(SEED)} commits")


def bad_deploy() -> str:
    cfg = REPO / "orders" / "config.yaml"
    text = cfg.read_text()
    text = re.sub(r"db_pool_size: \d+", "db_pool_size: 1", text)
    text = text.replace("version: 1.4.2", "version: 1.4.3")
    cfg.write_text(text)
    log = REPO / "CHANGELOG.md"
    log.write_text(log.read_text() + "- orders 1.4.3: reduce db pool size to cut idle connections\n")
    git("add", "-A")
    git("commit", "-m", "perf(orders): reduce db pool size to cut idle connections", author="erin")
    return git("rev-parse", "HEAD")


# ----------------------------------------------------------------------------- service helpers


def call(service: str, method: str, path: str, body: dict | None = None) -> None:
    r = httpx.request(method, URLS[service] + path, json=body, timeout=10)
    r.raise_for_status()


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state))


# ----------------------------------------------------------------------------- commands


def inject(name: str, overrides: dict) -> None:
    if name not in FAULTS:
        sys.exit(f"unknown fault '{name}'. choose from: {', '.join(FAULTS)}")
    spec = FAULTS[name]
    params = {**spec["params"], **overrides}
    started = time.time()
    truth = {"fault": name, "root_cause_service": spec["service"], "params": params}
    if name == "bad_deploy":
        truth["commit"] = bad_deploy()
        call("orders", "POST", "/admin/reload")
    else:
        call(spec["service"], "POST", f"/admin/faults/{name}", params)
    truth["injected_at"] = started
    state = load_state()
    state[name] = truth
    save_state(state)
    print(json.dumps(truth))


def clear() -> None:
    state = load_state()
    for service in URLS:
        call(service, "DELETE", "/admin/faults")
    if "bad_deploy" in state:
        git("revert", "--no-edit", state["bad_deploy"]["commit"], author="erin")
        call("orders", "POST", "/admin/reload")
    save_state({})
    print("all faults cleared")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "init-repo":
        init_repo()
    elif cmd == "list":
        for name, spec in FAULTS.items():
            print(f"{name:20s} [{spec['service']}] {spec['description']}")
    elif cmd == "inject" and len(sys.argv) > 2:
        overrides = {k: float(v) if v.replace(".", "").isdigit() else v
                     for k, v in (a.split("=", 1) for a in sys.argv[3:])}
        inject(sys.argv[2], overrides)
    elif cmd == "status":
        print(json.dumps(load_state(), indent=2))
    elif cmd == "clear":
        clear()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()