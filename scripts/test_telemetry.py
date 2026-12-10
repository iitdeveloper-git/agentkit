#!/usr/bin/env python3
"""Unit tests for AgentKit reference telemetry scripts (outbox, sync flags, redaction, attribution, offline)."""

from __future__ import annotations

import http.server
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "plugins" / "agentkit" / "skills" / "agent-ecosystem-setup" / "templates"
sys.path.insert(0, str(TEMPLATES))

import telemetry_outbox as to  # noqa: E402


class TelemetryTests(unittest.TestCase):
    def test_redaction_and_metadata_allowlist(self) -> None:
        raw = {
            "schema_version": "1.0",
            "event_id": "e1",
            "ts": "2026-12-11T00:00:00Z",
            "repo": "demo",
            "machine_id": "dev1",
            "session_id": "s1",
            "parent_session_id": None,
            "runtime": "claude",
            "model": "sonnet",
            "agent": "builder",
            "parent_agent": None,
            "task_id": "TASK-1",
            "event_type": "hook_posttooluse",
            "tool": "Bash",
            "summary": "token=secret_999999 sendrin_abc.xyz",
            "files": ["a.py"],
            "result": "ok",
            "tokens_estimate": 10,
            "raw_stdout_secret": "MUST_BE_DROPPED",
        }
        clean = to.sanitize_event(raw)
        self.assertNotIn("raw_stdout_secret", clean)
        self.assertNotIn("secret_999999", clean["summary"])
        self.assertNotIn("sendrin_abc.xyz", clean["summary"])
        self.assertEqual(clean["summary"].count("[REDACTED]"), 2)

    def test_resolve_main_root_across_root_subdir_and_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "t@e.com"], check=True)
            (root / "apps" / "api").mkdir(parents=True)
            (root / "apps" / "api" / "a.py").write_text("x=1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "init"], check=True)
            wt = root / ".worktrees" / "TASK-99"
            subprocess.run(["git", "-C", str(root), "worktree", "add", "-b", "task/99", str(wt), "HEAD"], check=True, capture_output=True)

            old_cwd = Path.cwd()
            try:
                for p in (root, root / "apps" / "api", wt, wt / "apps" / "api"):
                    os.chdir(p)
                    self.assertEqual(to.resolve_main_root(wt), root)
            finally:
                os.chdir(old_cwd)

    def test_outbox_sync_flags_and_offline_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            events_file = td_p / "events.jsonl"
            db_path = td_p / "state.db"
            lock_file = td_p / "flush.lock"

            to.append_event(
                events_file,
                db_path,
                {
                    "schema_version": "1.0",
                    "event_id": "ev-sync-1",
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "repo": "demo",
                    "machine_id": "m1",
                    "session_id": "s1",
                    "parent_session_id": None,
                    "runtime": "claude",
                    "model": "sonnet",
                    "agent": "builder",
                    "parent_agent": None,
                    "task_id": "TASK-1",
                    "event_type": "gate",
                    "tool": "gate",
                    "summary": "ok",
                    "files": [],
                    "result": "ok",
                    "tokens_estimate": 0,
                },
            )

            # Offline / unreachable localhost port -> must return 0 without raising, keep synced=0
            os.environ["AGENTKIT_CONSOLE_URL"] = "http://127.0.0.1:1"
            os.environ["AGENTKIT_INGEST_TOKEN"] = "tok-1"
            try:
                self.assertEqual(to.flush_outbox(db_path, lock_file, timeout_s=0.3), 0)
                with sqlite3.connect(db_path) as conn:
                    self.assertEqual(conn.execute("SELECT synced FROM events WHERE event_id='ev-sync-1'").fetchone()[0], 0)

                received: list[dict] = []

                class Handler(http.server.BaseHTTPRequestHandler):
                    def do_POST(self):
                        length = int(self.headers.get("Content-Length", "0"))
                        received.append(json.loads(self.rfile.read(length)))
                        self.send_response(200)
                        self.end_headers()

                    def log_message(self, format, *args):
                        pass

                srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
                t = threading.Thread(target=srv.handle_request, daemon=True)
                t.start()
                os.environ["AGENTKIT_CONSOLE_URL"] = f"http://127.0.0.1:{srv.server_port}"
                flushed = to.flush_outbox(db_path, lock_file, timeout_s=1.5)
                t.join(timeout=2)
                srv.server_close()

                self.assertEqual(flushed, 1)
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0]["events"][0]["event_id"], "ev-sync-1")
                with sqlite3.connect(db_path) as conn:
                    self.assertEqual(conn.execute("SELECT synced FROM events WHERE event_id='ev-sync-1'").fetchone()[0], 1)
            finally:
                os.environ.pop("AGENTKIT_CONSOLE_URL", None)
                os.environ.pop("AGENTKIT_INGEST_TOKEN", None)

    def test_local_prune_reconcile_and_o_excl_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            events_file = td_p / "events.jsonl"
            db_path = td_p / "state.db"
            lock_file = td_p / "flush.lock"
            dash_lock = td_p / ".dash_build.lock"

            old_ts = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
            new_ts = datetime.now(timezone.utc).isoformat()
            for eid, ts in (("old-1", old_ts), ("new-1", new_ts)):
                to.append_event(
                    events_file,
                    db_path,
                    {
                        "schema_version": "1.0",
                        "event_id": eid,
                        "ts": ts,
                        "repo": "demo",
                        "machine_id": "m1",
                        "session_id": "s1",
                        "parent_session_id": None,
                        "runtime": "claude",
                        "model": "sonnet",
                        "agent": "builder",
                        "parent_agent": None,
                        "task_id": "TASK-2",
                        "event_type": "tool_call",
                        "tool": "Bash",
                        "summary": eid,
                        "files": [],
                        "result": "ok",
                        "tokens_estimate": 0,
                    },
                )

            os.environ.pop("AGENTKIT_CONSOLE_URL", None)
            os.environ.pop("AGENTKIT_INGEST_TOKEN", None)
            to.flush_outbox(db_path, lock_file, retention_days=14)
            with sqlite3.connect(db_path) as conn:
                ids = {r[0] for r in conn.execute("SELECT event_id FROM events").fetchall()}
                self.assertEqual(ids, {"new-1"})
                conn.execute("DELETE FROM events WHERE event_id='new-1'")

            inserted = to.reconcile_jsonl(events_file, db_path, retention_days=14)
            self.assertEqual(inserted, 1)
            with sqlite3.connect(db_path) as conn:
                ids = {r[0] for r in conn.execute("SELECT event_id FROM events").fetchall()}
                self.assertEqual(ids, {"new-1"})

            self.assertTrue(to.acquire_dash_lock(dash_lock))
            self.assertFalse(to.acquire_dash_lock(dash_lock))
            dash_lock.unlink()

    def test_log_event_attribution_fallback_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "t@e.com"], check=True)
            (root / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "init"], check=True)
            wt = root / ".worktrees" / "WT-REF-1"
            subprocess.run(["git", "-C", str(root), "worktree", "add", "-b", "task/ref", str(wt), "HEAD"], check=True, capture_output=True)

            log_script = TEMPLATES / "log_event.py"
            env1 = os.environ.copy()
            env1.update({"AGENTKIT_DISABLE_BG": "1", "AGENT_ROLE": "builder", "AGENT_TASK_ID": "WT-REF-1", "AGENT_SESSION_ID": "sess-ref-1"})
            subprocess.run(
                [sys.executable, str(log_script), "--from-hook"],
                input=json.dumps({"hookEventName": "SessionStart", "session_id": "sess-ref-1"}),
                text=True,
                cwd=str(wt),
                env=env1,
                check=True,
            )

            env2 = os.environ.copy()
            env2["AGENTKIT_DISABLE_BG"] = "1"
            for k in ("AGENT_ROLE", "AGENT_TASK_ID", "AGENT_SESSION_ID"):
                env2.pop(k, None)
            subprocess.run(
                [sys.executable, str(log_script), "--from-hook"],
                input=json.dumps({"hookEventName": "Stop", "session_id": "sess-ref-1"}),
                text=True,
                cwd=str(wt),
                env=env2,
                check=True,
            )

            rows = [json.loads(l) for l in (root / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["agent"] == "builder" and r["task_id"] == "WT-REF-1" for r in rows))


if __name__ == "__main__":
    unittest.main()
