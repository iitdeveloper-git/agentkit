#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Append a mistake to logs/mistakes.jsonl and the local outbox (.agentkit/state.db)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # never leave __pycache__ in the user's project

from telemetry_outbox import machine_id, redact, resolve_main_root  # noqa: E402

MAIN_ROOT = resolve_main_root(Path(__file__).resolve().parents[2])
LEDGER = MAIN_ROOT / "logs" / "mistakes.jsonl"
STATE_DB = MAIN_ROOT / ".agentkit" / "state.db"
# Extend per project in ecosystem.yaml notes; keep in step with references/quality-control.md.
CATEGORIES = (
    "untested-output", "wrong-contract", "unsafe-shortcut", "vacuous-check",
    "process-violation", "scope-creep", "security", "regression",
)
SEVERITIES = ("low", "medium", "high", "critical")
SCHEMA = """
CREATE TABLE IF NOT EXISTS mistakes (
    mistake_id TEXT PRIMARY KEY, schema_version TEXT NOT NULL, ts TEXT NOT NULL, repo TEXT NOT NULL,
    machine_id TEXT NOT NULL, agent TEXT NOT NULL, model TEXT NOT NULL, runtime TEXT NOT NULL,
    task_id TEXT NOT NULL, category TEXT NOT NULL, severity TEXT NOT NULL, files_json TEXT,
    caught_by TEXT NOT NULL, description TEXT NOT NULL, check_added TEXT,
    synced INTEGER NOT NULL DEFAULT 0, synced_at TEXT)
"""


def store(entries: list[dict]) -> None:
    """Insert into the outbox (idempotent). Raises on failure so callers can warn."""
    STATE_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(STATE_DB, timeout=0.5)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=500;")
        conn.execute(SCHEMA)
        for e in entries:
            conn.execute(
                "INSERT OR IGNORE INTO mistakes (mistake_id, schema_version, ts, repo, machine_id, agent, model,"
                " runtime, task_id, category, severity, files_json, caught_by, description, check_added, synced)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (e["mistake_id"], e.get("schema_version", "1.0"), e["ts"], e.get("repo", MAIN_ROOT.name),
                 e.get("machine_id", ""), e.get("agent", "unknown"), e.get("model", ""), e.get("runtime", ""),
                 e.get("task", e.get("task_id", "unassigned")), e["category"], e.get("severity", "medium"),
                 json.dumps(e.get("files", [])), e.get("caught_by", ""), e.get("description", ""),
                 e.get("check_added", "")),
            )
        conn.commit()
    finally:
        conn.close()


def read_ledger() -> list[dict]:
    rows: list[dict] = []
    if LEDGER.exists():
        for line in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("category") and row.get("ts"):
                row.setdefault("mistake_id", "ledger-" + hashlib.sha256(line.encode()).hexdigest()[:24])
                rows.append(row)
    return rows


def main() -> int:
    p = argparse.ArgumentParser(description="Log a quality-control mistake.")
    p.add_argument("--agent", default=os.environ.get("AGENT_ROLE", "unknown"))
    p.add_argument("--model", default=os.environ.get("AGENT_MODEL", ""))
    p.add_argument("--runtime", default=os.environ.get("AGENT_RUNTIME", ""))
    p.add_argument("--task", default=os.environ.get("AGENT_TASK_ID", "unassigned"))
    p.add_argument("--repo", default=os.environ.get("AGENT_REPO", MAIN_ROOT.name))
    p.add_argument("--category", choices=CATEGORIES)
    p.add_argument("--severity", default="medium", choices=SEVERITIES)
    p.add_argument("--files", nargs="*", default=[])
    p.add_argument("--caught-by")
    p.add_argument("--description")
    p.add_argument("--check-added", default="pending-cto-triage")
    p.add_argument("--reconcile-jsonl", action="store_true", help="copy ledger rows missing from the outbox")
    args = p.parse_args()

    if args.reconcile_jsonl:
        try:
            store(read_ledger())
        except (OSError, sqlite3.Error) as exc:
            print(f"warning: outbox not updated: {exc}", file=sys.stderr)
            return 1
        return 0
    if not (args.category and args.caught_by and args.description):
        p.error("--category, --caught-by and --description are required")

    entry = {
        "schema_version": "1.0", "mistake_id": str(uuid.uuid4()),
        "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "repo": redact(args.repo), "machine_id": os.environ.get("AGENT_MACHINE_ID") or machine_id(),
        "agent": redact(args.agent), "model": redact(args.model), "runtime": redact(args.runtime),
        "task": redact(args.task), "category": args.category, "severity": args.severity,
        "files": [redact(f) for f in args.files[:20]], "caught_by": redact(args.caught_by),
        "description": redact(args.description), "check_added": redact(args.check_added),
    }
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    try:
        store([entry])
    except (OSError, sqlite3.Error) as exc:  # the ledger is the record; say that the outbox missed it
        print(f"warning: outbox not updated ({exc}); run with --reconcile-jsonl later", file=sys.stderr)

    rows = read_ledger()
    repeats = Counter(r["category"] for r in rows)[args.category]
    if repeats >= 2:
        print(f"[CTO ACTION REQUIRED] Category '{args.category}' has repeated {repeats} times; "
              "propose an automated check task.")
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)
    weekly = 0
    for r in rows:
        try:
            when = datetime.fromisoformat(str(r["ts"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        weekly += r.get("agent") == args.agent and r["category"] == args.category and when >= week_ago
    if weekly >= 2:
        print(f"[CIRCUIT BREAKER] Agent '{args.agent}' hit '{args.category}' {weekly}x in 7d -> "
              "CTO root-cause + switch model/approach.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
