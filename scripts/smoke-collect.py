"""Run one real morning agent run against a FinPilot Collect URL and print a summary.

Usage: COLLECT_PASSWORD=... .venv/bin/python scripts/smoke-collect.py [base-url] [--extra-indus-paid]
The password is read from the environment and never printed.
"""
import json
import os
import sys
import time

import httpx

base = next((a for a in sys.argv[1:] if a.startswith("http")), "http://127.0.0.1:8026").rstrip("/")
extra = "--extra-indus-paid" in sys.argv
client = httpx.Client(base_url=base + "/api/v1", timeout=60)
client.post("/auth/login", json={"username": "admin", "password": os.environ["COLLECT_PASSWORD"]}).raise_for_status()
messages = []
if extra:
    messages.append({"customer_id": "DEMO-C06", "subject": "DEMO-INV-6001 paid",
                     "body": "Hello Priya, we paid DEMO-INV-6001 (₹42,000.00) yesterday. UTR DEMO-UTR-77. Please update your records. Arjun Malhotra, Indus Logistics"})
started = time.monotonic()
response = client.post("/collect/run", json={"reset_demo": True, "extra_messages": messages})
if response.status_code >= 400:
    sys.exit(f"Run refused: HTTP {response.status_code} {response.text[:300]}")
job_id = response.json()["job_id"]
seen = 0
while True:
    job = client.get(f"/collect/jobs/{job_id}").json()
    for step in job.get("steps", [])[seen:]:
        print(f"+{step['seconds']:>5.1f}s  {step['kind']:<7} {step['title']}" + (f"  ({step['detail']})" if step.get("detail") else ""), flush=True)
    seen = len(job.get("steps", []))
    if job["state"] in ("complete", "failed"):
        break
    if time.monotonic() - started > 300:
        sys.exit("Timed out after 300 s.")
    time.sleep(1)
if job["state"] == "failed":
    sys.exit(f"Run failed: {job.get('error')}")
run = client.get("/collect/runs/latest").json()
print(json.dumps({
    "tiles": run["tiles"],
    "receipt": {k: run["receipt"][k] for k in ("calls", "input_tokens", "cached_tokens", "output_tokens", "total_tokens", "cost_usd", "elapsed_seconds", "minutes_saved")},
    "steps": {c["customer_name"]: c["step"] for c in run["customers"]},
    "drafts": {c["customer_name"]: {"source": c["draft"]["source"], "subject": c["draft"]["subject"]} for c in run["customers"] if c.get("draft")},
    "needs_person": [n["title"] for n in run["needs_person"]],
    "briefing_source": run["briefing_source"],
    "briefing": run["briefing"],
    "teams": {k: run["teams"].get(k) for k in ("configured", "posted", "error")},
}, indent=2, ensure_ascii=False))
