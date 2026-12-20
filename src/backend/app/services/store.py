"""Transactional single-instance store. Azure data lives outside the deployed code."""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import settings


def now():
    return datetime.now(UTC).isoformat()


def db_path():
    default = (
        "/data/cash-recovery.sqlite3"
        if settings.get("CONTAINER_APP_NAME")
        else str(Path(__file__).resolve().parents[2] / ".runtime/unified.sqlite3")
    )
    return Path(settings.get("O2C_DB_PATH") or default)


@contextmanager
def connect():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")
    # DELETE journaling works on the persistent App Service mounted filesystem.
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, payload TEXT NOT NULL, password TEXT);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS login_attempts(key TEXT PRIMARY KEY, failures INTEGER NOT NULL, until REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS invoices(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS banks(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, user_id TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reservations(invoice_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS remittances(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS disputes(id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, user_id TEXT NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,state TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS usage_events(id TEXT PRIMARY KEY,created_at TEXT NOT NULL,user_id TEXT NOT NULL,run_id TEXT,purpose TEXT NOT NULL,model TEXT NOT NULL,input_tokens INTEGER,output_tokens INTEGER,cached_tokens INTEGER,total_tokens INTEGER,latency_ms INTEGER,error TEXT,response_id TEXT);
        CREATE TABLE IF NOT EXISTS agent_steps(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,created_at TEXT NOT NULL,tool TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS proposals_run ON proposals(run_id);
        CREATE TABLE IF NOT EXISTS payment_cases(id TEXT PRIMARY KEY,created_by TEXT NOT NULL,created_at TEXT NOT NULL,version INTEGER NOT NULL,status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS payment_evidence(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES payment_cases(id),version INTEGER NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL,actor TEXT NOT NULL,payload TEXT NOT NULL,UNIQUE(case_id,version));
        CREATE TABLE IF NOT EXISTS payment_runs(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES payment_cases(id),version INTEGER NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,created_at TEXT NOT NULL,completed_at TEXT,payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS payment_runs_case ON payment_runs(case_id,version,kind);
        CREATE TABLE IF NOT EXISTS payment_decisions(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES payment_cases(id),run_id TEXT NOT NULL REFERENCES payment_runs(id),action TEXT NOT NULL,actor TEXT NOT NULL,decided_at TEXT NOT NULL,payload TEXT NOT NULL,UNIQUE(run_id,action));
        CREATE TABLE IF NOT EXISTS collect_runs(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,created_at TEXT NOT NULL,user_id TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS collect_runs_created ON collect_runs(created_at);
        CREATE TABLE IF NOT EXISTS collect_drafts(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,customer_id TEXT NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS collect_drafts_run ON collect_drafts(run_id);
        
        -- Phase 2: AI Evaluation Framework (NEW)
        CREATE TABLE IF NOT EXISTS evaluation_metrics(
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            user_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            signal_id TEXT,
            draft_id TEXT,
            metric_type TEXT NOT NULL,
            score REAL NOT NULL CHECK(score >= 0 AND score <= 1),
            feedback_text TEXT,
            reviewer_id TEXT,
            human_reviewed BOOLEAN DEFAULT FALSE,
            model_version TEXT
        );
        CREATE INDEX IF NOT EXISTS eval_metrics_run ON evaluation_metrics(run_id);
        CREATE INDEX IF NOT EXISTS eval_metrics_type ON evaluation_metrics(metric_type);
        CREATE INDEX IF NOT EXISTS eval_metrics_created ON evaluation_metrics(created_at DESC);
        
        -- Phase 2: Model Versioning (NEW)
        CREATE TABLE IF NOT EXISTS model_versions(
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            model_name TEXT NOT NULL,
            deployment_date TEXT NOT NULL,
            status TEXT NOT NULL,
            prompt_template TEXT,
            config TEXT NOT NULL,
            metadata TEXT,
            created_by TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS model_versions_status ON model_versions(status);
        CREATE INDEX IF NOT EXISTS model_versions_created ON model_versions(created_at DESC);
        """)


def audit(db, user_id, action, payload):
    db.execute(
        "INSERT INTO audit VALUES(?,?,?,?,?)",
        (uuid.uuid4().hex, now(), user_id, action, json.dumps(payload, default=str)),
    )


def objects(table):
    assert table in {"invoices", "banks", "runs", "proposals", "remittances", "disputes", "users"}
    with connect() as db:
        return [json.loads(r["payload"]) for r in db.execute(f"SELECT payload FROM {table}")]
