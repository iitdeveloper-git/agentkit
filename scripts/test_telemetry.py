#!/usr/bin/env python3
"""Unit tests for AgentKit reference telemetry scripts (outbox, WAL fallback, sync, redaction, attribution, debounce)."""

from __future__ import annotations

import concurrent.futures
import http.server
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

TEMPLATES = Path(__file__).resolve().parents[1] / "plugins" / "agentkit" / "skills" / "agent-ecosystem-setup" / "templates"
sys.path.insert(0, str(TEMPLATES))

import log_event as le  # noqa: E402
import telemetry_outbox as to  # noqa: E402


class TelemetryTests(unittest.TestCase):
    def _sample_event(self, eid: str, ts: str, task_id: str = "TASK-1") -> dict:
        return {
            "schema_version": "1.0",
            "event_id": eid,
            "ts": ts,
            "repo": "demo",
            "machine_id": "dev1",
            "session_id": "s1",
            "parent_session_id": None,
            "runtime": "claude",
            "model": "sonnet",
            "agent": "builder",
            "parent_agent": None,
            "task_id": task_id,
            "event_type": "hook_posttooluse",
            "tool": "Bash",
            "summary": "token=secret_999999 tok_abcdefgh.xyz123",
            "files": ["a.py"],
            "result": "ok",
            "tokens_estimate": 10,
            "tokens_status": "recorded",
            "cost_usd": 0.0125,
            "raw_stdout_secret": "MUST_BE_DROPPED",
        }

    def test_redaction_and_metadata_allowlist(self) -> None:
        clean = to.sanitize_event(self._sample_event("e1", "2026-12-11T00:00:00Z"))
        self.assertNotIn("raw_stdout_secret", clean)
        self.assertEqual(clean["tokens_status"], "recorded")
        self.assertEqual(clean["cost_usd"], 0.0125)
        self.assertNotIn("secret_999999", clean["summary"])
        self.assertNotIn("tok_abcdefgh.xyz123", clean["summary"])
        self.assertEqual(clean["summary"].count("[REDACTED]"), 2)

        # Negative tests: ordinary identifiers/filenames must not be redacted
        benign = "files: key_utils.test.py pk_columns.append tok_stream.next sk_buff.len"
        self.assertEqual(to.redact(benign), benign)

        # Optional per-project pattern via env var
        with mock.patch.dict(os.environ, {"AGENTKIT_EXTRA_SECRET_PATTERNS": r"\bcustom_[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_.-]{3,}"}):
            self.assertEqual(to.redact("leak custom_abc.xyz ok"), "leak [REDACTED] ok")

    def test_runtime_model_fallback_and_tokens_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.com"], check=True)
            (repo / "README.md").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

            base_env = os.environ | {
                "AGENTKIT_DISABLE_BG": "1",
                "AGENT_RUNTIME": "antigravity",
                "AGENT_ROLE": "builder",
                "AGENT_TASK_ID": "T-M",
            }
            # 1) Unset AGENT_MODEL -> runtime fallback
            env_unset = dict(base_env)
            env_unset.pop("AGENT_MODEL", None)
            subprocess.run(
                [sys.executable, str(TEMPLATES / "log_event.py"), "--event-type", "token_usage", "--tokens-status", "unavailable", "--summary", "unset"],
                cwd=str(repo),
                env=env_unset,
                check=True,
            )
            # 2) unknown / DEFAULT / whitespace -> runtime fallback; empty runtime -> ""
            for model_val, rt_val, expected_model in (
                ("unknown", "antigravity", "gemini"),
                ("DEFAULT", "claude", "claude-sonnet"),
                ("   ", "codex", "gpt-codex"),
                ("unknown", "", ""),
            ):
                env_case = base_env | {"AGENT_MODEL": model_val, "AGENT_RUNTIME": rt_val}
                subprocess.run(
                    [
                        sys.executable,
                        str(TEMPLATES / "log_event.py"),
                        "--event-type",
                        "token_usage",
                        "--tokens-status",
                        "recorded",
                        "--cost-usd",
                        "0.042",
                        "--summary",
                        "case",
                    ],
                    cwd=str(repo),
                    env=env_case,
                    check=True,
                )
                last = json.loads((repo / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(last["model"], expected_model)

            rows = [json.loads(l) for l in (repo / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            rec_row = rows[-1]
            db_path = repo / ".agentkit" / "state.db"
            with sqlite3.connect(db_path) as conn:
                db_row = conn.execute("SELECT model, tokens_status, cost_usd FROM events WHERE event_id = ?", (rec_row["event_id"],)).fetchone()
            self.assertEqual(db_row[0], "")
            self.assertEqual(db_row[1], "recorded")
            self.assertAlmostEqual(db_row[2], 0.042)

            # 3) Legacy DB with synced + unsynced rows + half-migrated schema + idempotent init_db
            legacy_db = repo / ".agentkit" / "legacy.db"
            with sqlite3.connect(legacy_db) as conn:
                conn.execute(
                    """
                    CREATE TABLE events (
                        event_id TEXT PRIMARY KEY, schema_version TEXT NOT NULL, ts TEXT NOT NULL,
                        repo TEXT NOT NULL, machine_id TEXT NOT NULL, session_id TEXT,
                        parent_session_id TEXT, runtime TEXT, model TEXT, agent TEXT NOT NULL,
                        parent_agent TEXT, task_id TEXT NOT NULL, event_type TEXT NOT NULL,
                        tool TEXT, summary TEXT, files_json TEXT, result TEXT,
                        tokens_estimate INTEGER DEFAULT 0, tokens_status TEXT, synced INTEGER NOT NULL DEFAULT 0, synced_at TEXT
                    )
                    """
                )
                now_ts = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    "INSERT INTO events (event_id, schema_version, ts, repo, machine_id, agent, task_id, event_type, synced) VALUES (?, '1.0', ?, 'app', 'm1', 'builder', 'T-1', 'tool_call', 0)",
                    ("legacy-unsynced", now_ts),
                )
                conn.execute(
                    "INSERT INTO events (event_id, schema_version, ts, repo, machine_id, agent, task_id, event_type, synced, synced_at) VALUES (?, '1.0', ?, 'app', 'm1', 'builder', 'T-1', 'tool_call', 1, ?)",
                    ("legacy-synced", now_ts, now_ts),
                )
                conn.execute(
                    "INSERT INTO events (event_id, schema_version, ts, repo, machine_id, agent, task_id, event_type, synced) VALUES (?, '1.0', ?, 'app', 'm1', 'builder', 'T-M', 'token_usage', 0)",
                    (rec_row["event_id"], now_ts),
                )
                to.init_db(conn)
                to.init_db(conn)  # idempotent second call

            inserted = to.reconcile_jsonl(repo / "logs" / "events.jsonl", legacy_db, retention_days=14)
            self.assertEqual(inserted, len(rows) - 1)  # rec_row already existed -> backfilled, not counted as inserted
            with sqlite3.connect(legacy_db) as conn:
                migrated_row = conn.execute("SELECT tokens_status, cost_usd FROM events WHERE event_id = ?", (rec_row["event_id"],)).fetchone()
            self.assertEqual(migrated_row[0], "recorded")
            self.assertAlmostEqual(migrated_row[1], 0.042)

            # 4) flush_outbox sends tokens_status and cost_usd (including null for legacy rows)
            sent_payloads: list[dict] = []

            class _Resp:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *a): return False

            class _Opener:
                def open(self, req, timeout=1.5):
                    sent_payloads.append(json.loads(req.data.decode("utf-8")))
                    return _Resp()

            with (
                mock.patch.dict(os.environ, {"AGENTKIT_CONSOLE_URL": "https://console.example.com", "AGENTKIT_INGEST_TOKEN": "tok"}),
                mock.patch.object(to.urllib.request, "build_opener", return_value=_Opener()),
            ):
                flushed = to.flush_outbox(legacy_db, repo / ".agentkit" / "flush.lock")
            self.assertGreaterEqual(flushed, 2)
            by_id = {e["event_id"]: e for e in sent_payloads[0]["events"]}
            self.assertIn("tokens_status", by_id["legacy-unsynced"])
            self.assertIsNone(by_id["legacy-unsynced"]["tokens_status"])
            self.assertIsNone(by_id["legacy-unsynced"]["cost_usd"])
            self.assertEqual(by_id[rec_row["event_id"]]["tokens_status"], "recorded")
            self.assertAlmostEqual(by_id[rec_row["event_id"]]["cost_usd"], 0.042)

    def test_placeholder_model_keeps_session_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            base = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_", "AGENTKIT_"))}
            base |= {"AGENTKIT_DISABLE_BG": "1", "AGENT_RUNTIME": "claude", "AGENT_SESSION_ID": "s1"}
            for model in ("claude-opus-5-5", "unknown", "DEFAULT", ""):
                subprocess.run(
                    [sys.executable, str(TEMPLATES / "log_event.py"), "--agent", "builder", "--task-id", "T-1", "--event-type", "gate", "--summary", "s"],
                    cwd=str(repo), env=base | {"AGENT_MODEL": model}, check=True,
                )
                last = json.loads((repo / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1])
                self.assertEqual(last["model"], "claude-opus-5-5", f"AGENT_MODEL={model!r}")

    def test_keyword_redaction_does_not_depend_on_pattern_order(self) -> None:
        local = re.compile(r"local_[a-z]{6,}")
        jwt = ".".join(["eyJ" + "a" * 12, "b" * 12, "c" * 12])
        with mock.patch.object(to, "SECRET_PATTERNS", [local, *to.SECRET_PATTERNS]):
            self.assertEqual(to.redact(f"jwt {jwt}"), "jwt [REDACTED]")
            self.assertEqual(to.redact("password=hunter22"), "password=[REDACTED]")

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
                # Verify git-common-dir subprocess fallback when parent walk is mocked empty
                os.chdir(wt / "apps" / "api")
                with mock.patch("pathlib.Path.is_dir", return_value=False), mock.patch("pathlib.Path.is_file", return_value=False):
                    self.assertEqual(to.resolve_main_root(wt / "apps" / "api"), root)
            finally:
                os.chdir(old_cwd)

    def test_wal_lock_fallback_never_fails_and_writes_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            events_file = td_p / "events.jsonl"
            db_path = td_p / "state.db"
            ev = self._sample_event("lock-ev-1", datetime.now(timezone.utc).isoformat())
            with mock.patch.object(to, "open_wal_db", side_effect=sqlite3.OperationalError("database is locked")):
                clean = to.append_event(events_file, db_path, ev)
            self.assertEqual(clean["event_id"], "lock-ev-1")
            rows = [json.loads(l) for l in events_file.read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["event_id"], "lock-ev-1")

    def test_concurrent_wal_writes_capture_all_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            events_file = td_p / "events.jsonl"
            db_path = td_p / "state.db"
            now = datetime.now(timezone.utc).isoformat()
            with sqlite3.connect(db_path) as conn:
                to.init_db(conn)

            def write_one(i: int) -> None:
                to.append_event(events_file, db_path, self._sample_event(f"conc-{i}", now, task_id=f"WT-{i % 4}"))

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(write_one, range(20)))
            with sqlite3.connect(db_path) as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            self.assertGreaterEqual(cnt, 1)
            reconciled = to.reconcile_jsonl(events_file, db_path)
            with sqlite3.connect(db_path) as conn:
                final_cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            self.assertEqual(final_cnt, 20)
            self.assertEqual(cnt + reconciled, 20)

    def test_outbox_sync_transitions_offline_and_unsafe_url_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            events_file = td_p / "events.jsonl"
            db_path = td_p / "state.db"
            lock_file = td_p / "flush.lock"

            old_synced_ts = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
            cur_ts = datetime.now(timezone.utc).isoformat()
            to.append_event(events_file, db_path, self._sample_event("ev-sync-1", cur_ts))
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    "INSERT INTO events (event_id, schema_version, ts, repo, machine_id, agent, task_id, event_type, synced, synced_at) VALUES ('ev-old-synced', '1.0', ?, 'demo', 'm1', 'builder', 'TASK-1', 'gate', 1, ?)",
                    (old_synced_ts, old_synced_ts),
                )

            try:
                # 1. Plain HTTP non-localhost must be refused (never sends token in cleartext)
                os.environ["AGENTKIT_CONSOLE_URL"] = "http://remote.example.com"
                os.environ["AGENTKIT_INGEST_TOKEN"] = "tok-1"
                self.assertEqual(to.flush_outbox(db_path, lock_file, timeout_s=0.3), 0)

                # 2. Offline unreachable localhost -> returns 0, keeps synced=0
                os.environ["AGENTKIT_CONSOLE_URL"] = "http://127.0.0.1:1"
                self.assertEqual(to.flush_outbox(db_path, lock_file, timeout_s=0.3), 0)
                with sqlite3.connect(db_path) as conn:
                    self.assertEqual(conn.execute("SELECT synced FROM events WHERE event_id='ev-sync-1'").fetchone()[0], 0)

                # 3. Live mock ingest -> transitions 0 -> 1, sets synced_at, prunes old synced row
                class Handler(http.server.BaseHTTPRequestHandler):
                    def do_POST(self):
                        _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                        self.send_response(200)
                        self.end_headers()

                    def log_message(self, format, *args):
                        pass

                srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
                t = threading.Thread(target=srv.handle_request, daemon=True)
                t.start()
                os.environ["AGENTKIT_CONSOLE_URL"] = f"http://127.0.0.1:{srv.server_port}"
                flushed = to.flush_outbox(db_path, lock_file, timeout_s=1.5, retention_days=14)
                t.join(timeout=2)
                srv.server_close()

                self.assertEqual(flushed, 1)
                with sqlite3.connect(db_path) as conn:
                    synced, synced_at = conn.execute("SELECT synced, synced_at FROM events WHERE event_id='ev-sync-1'").fetchone()
                    self.assertEqual(synced, 1)
                    self.assertIsNotNone(synced_at)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE event_id='ev-old-synced'").fetchone()[0], 0)
            finally:
                os.environ.pop("AGENTKIT_CONSOLE_URL", None)
                os.environ.pop("AGENTKIT_INGEST_TOKEN", None)

    def test_local_prune_and_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            events_file = td_p / "events.jsonl"
            db_path = td_p / "state.db"
            lock_file = td_p / "flush.lock"

            old_ts = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
            new_ts = datetime.now(timezone.utc).isoformat()
            for eid, ts in (("old-1", old_ts), ("new-1", new_ts)):
                to.append_event(events_file, db_path, self._sample_event(eid, ts, task_id="TASK-2"))

            os.environ.pop("AGENTKIT_CONSOLE_URL", None)
            os.environ.pop("AGENTKIT_INGEST_TOKEN", None)
            prev_creds = os.environ.get("AGENTKIT_CREDENTIALS_FILE")
            os.environ["AGENTKIT_CREDENTIALS_FILE"] = str(td_p / "missing-credentials.json")
            try:
                to.flush_outbox(db_path, lock_file, retention_days=14)
                with sqlite3.connect(db_path) as conn:
                    self.assertEqual({r[0] for r in conn.execute("SELECT event_id FROM events").fetchall()}, {"new-1"})
                    conn.execute("DELETE FROM events WHERE event_id='new-1'")

                self.assertEqual(to.reconcile_jsonl(events_file, db_path, retention_days=14), 1)
            finally:
                if prev_creds is None:
                    os.environ.pop("AGENTKIT_CREDENTIALS_FILE", None)
                else:
                    os.environ["AGENTKIT_CREDENTIALS_FILE"] = prev_creds
            with sqlite3.connect(db_path) as conn:
                self.assertEqual({r[0] for r in conn.execute("SELECT event_id FROM events").fetchall()}, {"new-1"})

    def test_atomic_session_roles_concurrent_and_eviction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            roles_file = td_p / "session-roles.json"
            lock_file = td_p / "session-roles.lock"

            def save_one(i: int) -> None:
                to.save_session_role(roles_file, lock_file, f"sess-{i}", "builder", f"TASK-{i}", "m", "claude", None, None)

            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(save_one, range(25)))

            loaded = to.load_session_roles(roles_file)
            self.assertEqual(len(loaded), 25)
            self.assertEqual(loaded["sess-0"]["task_id"], "TASK-0")
            self.assertEqual(loaded["sess-24"]["task_id"], "TASK-24")

    def test_o_excl_lock_stale_break_and_dashboard_debounce(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            dash_lock = td_p / ".dash_build.lock"
            dash_stamp = td_p / ".dash_last_build"
            fake_bd = td_p / "build-dashboard"
            fake_bd.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            # Stale lock (>120s) is broken and re-acquired cleanly
            dash_lock.write_text("99999", encoding="utf-8")
            old_t = time.time() - 200.0
            os.utime(dash_lock, (old_t, old_t))
            self.assertTrue(to.acquire_dash_lock(dash_lock, stale_seconds=120.0))
            self.assertFalse(to.acquire_dash_lock(dash_lock, stale_seconds=120.0))
            dash_lock.unlink()

            # Debounce <= 1/min: second call within 60s does NOT spawn Popen
            with (
                mock.patch.object(le, "AGENTKIT_DIR", td_p),
                mock.patch.object(le, "DASH_LOCK", dash_lock),
                mock.patch.object(le, "DASH_STAMP", dash_stamp),
                mock.patch.object(le, "BUILD_DASHBOARD", fake_bd),
                mock.patch.object(le.subprocess, "Popen") as popen_mock,
            ):
                os.environ.pop("AGENTKIT_DISABLE_BG", None)
                le.maybe_trigger_background("gate")
                dash_lock.unlink(missing_ok=True)
                le.maybe_trigger_background("gate")
                self.assertEqual(popen_mock.call_count, 1)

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

    def test_console_inbox_client_list_claim_status_and_https_guard(self) -> None:
        import console_inbox as ci

        with mock.patch.dict(os.environ, {"AGENTKIT_CONSOLE_URL": "http://remote.example.com", "AGENTKIT_INGEST_TOKEN": "tok"}):
            with self.assertRaises(RuntimeError):
                ci.list_inbox()

        calls: list[tuple[str, str]] = []

        class _Resp:
            def __init__(self, body: dict): self._b = json.dumps(body).encode("utf-8")
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return self._b

        class _Opener:
            def open(self, req, timeout=5.0):
                calls.append((req.get_method(), req.full_url))
                if req.full_url.endswith("/claim"):
                    return _Resp({"item": {"inbox_id": "req_1", "status": "in_progress"}})
                if req.full_url.endswith("/status"):
                    return _Resp({"item": {"inbox_id": "req_1", "status": "rejected", "status_note": "Out of scope"}})
                return _Resp({"items": [{"inbox_id": "req_1", "status": "queued"}]})

        with (
            mock.patch.dict(os.environ, {"AGENTKIT_CONSOLE_URL": "https://agentkit.iitdeveloper.com", "AGENTKIT_INGEST_TOKEN": "tok"}),
            mock.patch.object(ci.urllib.request, "build_opener", return_value=_Opener()),
        ):
            self.assertEqual(ci.list_inbox()[0]["inbox_id"], "req_1")
            self.assertEqual(ci.claim_item("req_1")["status"], "in_progress")
            res = ci.update_status("req_1", "rejected", role="product-manager", note="Out of scope")
            self.assertEqual(res["status"], "rejected")
            self.assertEqual(res["status_note"], "Out of scope")
        self.assertEqual([c[0] for c in calls], ["GET", "POST", "POST"])


class SubagentAttributionTests(unittest.TestCase):
    """Hook payloads from inside a subagent name it (agent_type); the logger must use that."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}
        self.env["AGENTKIT_DISABLE_BG"] = "1"

    def hook(self, payload: dict, **env: str) -> dict:
        subprocess.run([sys.executable, str(TEMPLATES / "log_event.py"), "--from-hook"], input=json.dumps(payload),
                       text=True, cwd=str(self.root), env={**self.env, **env}, check=True)
        lines = (self.root / "logs" / "events.jsonl").read_text().splitlines()
        return json.loads(lines[-1])

    def post(self, **extra: str) -> dict:
        return {"hook_event_name": "PostToolUse", "session_id": "main-sess", "tool_name": "Bash", **extra}

    def test_subagent_events_carry_its_role(self) -> None:
        ev = self.hook(self.post(agent_id="a1", agent_type="Builder"))
        self.assertEqual(ev["agent"], "builder")

    def test_main_session_stays_orchestrator(self) -> None:
        self.assertEqual(self.hook(self.post())["agent"], "orchestrator")

    def test_subagent_does_not_relabel_the_main_session(self) -> None:
        self.hook(self.post(agent_id="a1", agent_type="builder"))
        self.assertEqual(self.hook(self.post())["agent"], "orchestrator")

    def test_explicit_role_beats_the_payload(self) -> None:
        ev = self.hook(self.post(agent_id="a1", agent_type="builder"), AGENT_ROLE="reviewer")
        self.assertEqual(ev["agent"], "reviewer")

    def test_blank_or_odd_agent_type_is_ignored(self) -> None:
        for bad in ("", "   ", 7, None, "x" * 80, "has space/slash"):
            self.assertEqual(self.hook(self.post(agent_id="a1", agent_type=bad))["agent"], "orchestrator", repr(bad))

    def test_subagent_stop_is_attributed(self) -> None:
        ev = self.hook({"hook_event_name": "SubagentStop", "session_id": "main-sess", "agent_id": "a1",
                        "agent_type": "tester"})
        self.assertEqual((ev["agent"], ev["event_type"]), ("tester", "hook_subagentstop"))


class LogMistakeTests(unittest.TestCase):
    SCRIPT = TEMPLATES / "log_mistake.py"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "my-app"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_")}

    def run_script(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-B", str(self.SCRIPT), *args], cwd=str(self.root),
                              env={**self.env, **env}, capture_output=True, text=True)

    def log(self, category: str = "wrong-contract", **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_script("--category", category, "--caught-by", "reviewer", "--description", "bad signature",
                               "--agent", "builder", "--task", "TASK-1", **env)

    def rows(self) -> list[tuple]:
        db = sqlite3.connect(self.root / ".agentkit" / "state.db")
        self.addCleanup(db.close)
        return db.execute("select agent, repo, category, synced from mistakes order by ts").fetchall()

    def test_writes_ledger_and_database(self) -> None:
        res = self.log()
        self.assertEqual(res.returncode, 0, res.stderr)
        ledger = [json.loads(x) for x in (self.root / "logs" / "mistakes.jsonl").read_text().splitlines()]
        self.assertEqual((ledger[0]["agent"], ledger[0]["task"], ledger[0]["schema_version"]), ("builder", "TASK-1", "1.0"))
        self.assertEqual(self.rows(), [("builder", "my-app", "wrong-contract", 0)])

    def test_secrets_are_redacted(self) -> None:
        self.run_script("--category", "security", "--caught-by", "owner", "--agent", "builder",
                        "--description", "committed token=abcdef123456789 by mistake")
        text = (self.root / "logs" / "mistakes.jsonl").read_text()
        self.assertNotIn("abcdef123456789", text)

    def test_unknown_category_is_refused(self) -> None:
        res = self.log("made-up")
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse((self.root / "logs" / "mistakes.jsonl").exists())

    def test_repeat_prints_cto_and_circuit_breaker_notices(self) -> None:
        self.log()
        out = self.log().stdout
        self.assertIn("CTO ACTION REQUIRED", out)
        self.assertIn("CIRCUIT BREAKER", out)

    def test_no_project_name_is_hardcoded(self) -> None:
        text = self.SCRIPT.read_text().lower()
        for word in ("sendrin", "antigravity", "iitdeveloper"):
            self.assertNotIn(word, text)

    def test_reconcile_backfills_missing_database_rows(self) -> None:
        self.log()
        ledger = self.root / "logs" / "mistakes.jsonl"
        extra = {"schema_version": "1.0", "mistake_id": "old-1", "ts": "2026-12-01T00:00:00Z", "repo": "my-app",
                 "agent": "tester", "category": "regression", "severity": "low", "caught_by": "ci", "description": "d"}
        with ledger.open("a") as fh:
            fh.write(json.dumps(extra) + "\n")
        self.assertEqual(self.run_script("--reconcile-jsonl").returncode, 0)
        self.assertEqual(len(self.rows()), 2)
        self.run_script("--reconcile-jsonl")
        self.assertEqual(len(self.rows()), 2)

    def test_database_failure_is_reported_not_silent(self) -> None:
        (self.root / ".agentkit").write_text("a file where the folder should be")
        res = self.log()
        self.assertEqual(res.returncode, 0)
        self.assertIn("warning", res.stderr)
        self.assertTrue((self.root / "logs" / "mistakes.jsonl").exists())


class MistakeSyncTests(unittest.TestCase):
    """The outbox sends mistakes with events and marks them synced only when the Console confirms storing them."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = self.dir / "state.db"
        self.lock = self.dir / "flush.lock"
        self.requests: list[dict] = []
        self.reply = (200, {})
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                outer.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                code, body = outer.reply
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        env = mock.patch.dict(os.environ, {"AGENTKIT_CONSOLE_URL": f"http://127.0.0.1:{self.srv.server_port}",
                                           "AGENTKIT_INGEST_TOKEN": "tok"})
        env.start()
        self.addCleanup(env.stop)

    def put(self, events: int = 0, mistakes: int = 0, with_table: bool = True) -> None:
        with sqlite3.connect(self.db) as conn:
            to.init_db(conn)
            if with_table:
                conn.execute(to.MISTAKES_SCHEMA)
            for i in range(events):
                conn.execute("INSERT INTO events (event_id, schema_version, ts, repo, machine_id, agent, task_id, event_type, synced)"
                             " VALUES (?, '1.0', ?, 'r', 'm', 'builder', 'T', 'x', 0)", (f"e{i}", f"2026-12-12T10:00:0{i}Z"))
            for i in range(mistakes):
                conn.execute("INSERT INTO mistakes (mistake_id, schema_version, ts, repo, machine_id, agent, model, runtime,"
                             " task_id, category, severity, files_json, caught_by, description, check_added, synced)"
                             " VALUES (?, '1.0', ?, 'r', 'm', 'builder', '', '', 'T', 'regression', 'high', '[\"a.py\"]',"
                             " 'ci', 'd', 'c', 0)", (f"m{i}", f"2026-12-12T10:00:0{i}Z"))

    def synced(self, table: str) -> list[int]:
        with sqlite3.connect(self.db) as conn:
            return [r[0] for r in conn.execute(f"SELECT synced FROM {table} ORDER BY 1, rowid")]

    def flush(self) -> int:
        return to.flush_outbox(self.db, self.lock, timeout_s=2.0)

    def test_sends_events_and_mistakes_together_and_marks_both_on_confirmation(self) -> None:
        self.put(events=2, mistakes=2)
        self.reply = (200, {"status": "ok", "mistakes_accepted": 2})
        self.flush()
        sent = self.requests[0]
        self.assertEqual(len(sent["events"]), 2)
        self.assertEqual([m["mistake_id"] for m in sent["mistakes"]], ["m0", "m1"])
        self.assertEqual(sent["mistakes"][0]["files"], ["a.py"])
        self.assertEqual((self.synced("events"), self.synced("mistakes")), ([1, 1], [1, 1]))

    def test_mistakes_alone_are_flushed(self) -> None:
        self.put(mistakes=1)
        self.reply = (200, {"mistakes_accepted": 1})
        self.flush()
        self.assertEqual((self.requests[0]["events"], len(self.requests[0]["mistakes"])), ([], 1))
        self.assertEqual(self.synced("mistakes"), [1])

    def test_old_console_that_does_not_confirm_keeps_mistakes_unsynced(self) -> None:
        self.put(events=1, mistakes=1)
        self.reply = (200, {"status": "ok"})  # a Console from before mistakes existed
        self.flush()
        self.assertEqual((self.synced("events"), self.synced("mistakes")), ([1], [0]))

    def test_partial_confirmation_keeps_mistakes_unsynced(self) -> None:
        self.put(mistakes=2)
        self.reply = (200, {"mistakes_accepted": 1})
        self.flush()
        self.assertEqual(self.synced("mistakes"), [0, 0])

    def test_server_error_keeps_everything_unsynced(self) -> None:
        self.put(events=1, mistakes=1)
        self.reply = (500, {})
        self.flush()
        self.assertEqual((self.synced("events"), self.synced("mistakes")), ([0], [0]))

    def test_second_flush_sends_nothing_once_confirmed(self) -> None:
        self.put(mistakes=1)
        self.reply = (200, {"mistakes_accepted": 1})
        self.flush()
        self.flush()
        self.assertEqual(len(self.requests), 1)

    def test_database_without_a_mistakes_table_still_flushes_events(self) -> None:
        self.put(events=1, with_table=False)
        with sqlite3.connect(self.db) as conn:
            conn.execute("DROP TABLE IF EXISTS mistakes")
        self.reply = (200, {})
        self.assertEqual(self.flush(), 1)
        self.assertEqual(self.requests[0].get("mistakes", []), [])
        self.assertEqual(self.synced("events"), [1])

    def test_row_with_unknown_category_is_not_sent_and_does_not_block_others(self) -> None:
        self.put(events=1, mistakes=2)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE mistakes SET category = 'custom-thing' WHERE mistake_id = 'm0'")
        self.reply = (200, {"mistakes_accepted": 1})
        self.flush()
        self.assertEqual([m["mistake_id"] for m in self.requests[0]["mistakes"]], ["m1"])
        self.assertEqual((self.synced("events"), self.synced("mistakes")), ([1], [0, 1]))

    def test_over_long_text_is_trimmed_to_the_console_limit(self) -> None:
        self.put(mistakes=1)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE mistakes SET description = ?", ("x" * 5000,))
        self.reply = (200, {"mistakes_accepted": 1})
        self.flush()
        self.assertEqual(len(self.requests[0]["mistakes"][0]["description"]), 2000)

    def test_events_only_payload_keeps_old_shape_when_no_mistakes(self) -> None:
        self.put(events=1)
        self.flush()
        self.assertEqual(self.requests[0]["mistakes"], [])


class ProjectTelemetryConfigTests(unittest.TestCase):
    """telemetry.repo_id and telemetry.extra_secret_patterns in ecosystem.yaml, for every editor and shell."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "folder-name"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT") }
        self.env["AGENTKIT_DISABLE_BG"] = "1"

    def yaml(self, text: str) -> None:
        (self.root / "ecosystem.yaml").write_text(text, encoding="utf-8")

    def event(self, summary: str = "s", **env: str) -> dict:
        subprocess.run([sys.executable, "-B", str(TEMPLATES / "log_event.py"), "--agent", "builder", "--task-id", "T-1",
                        "--event-type", "gate", "--summary", summary], cwd=str(self.root), env={**self.env, **env}, check=True)
        return json.loads((self.root / "logs" / "events.jsonl").read_text().splitlines()[-1])

    def mistake(self, description: str = "d", **env: str) -> dict:
        res = subprocess.run([sys.executable, "-B", str(TEMPLATES / "log_mistake.py"), "--category", "regression",
                              "--caught-by", "ci", "--description", description, "--agent", "builder"],
                             cwd=str(self.root), env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads((self.root / "logs" / "mistakes.jsonl").read_text().splitlines()[-1])

    def test_without_config_the_folder_name_is_used(self) -> None:
        self.assertEqual(self.event()["repo"], "folder-name")
        self.assertEqual(self.mistake()["repo"], "folder-name")

    def test_repo_id_from_ecosystem_yaml(self) -> None:
        self.yaml("project:\n  name: other\ntelemetry:\n  level: metadata\n  repo_id: sendrin   # console project\n")
        self.assertEqual(self.event()["repo"], "sendrin")
        self.assertEqual(self.mistake()["repo"], "sendrin")

    def test_environment_beats_the_file(self) -> None:
        self.yaml("telemetry:\n  repo_id: sendrin\n")
        self.assertEqual(self.event(AGENT_REPO="forced")["repo"], "forced")

    def test_repo_id_outside_the_telemetry_section_is_ignored(self) -> None:
        self.yaml("other:\n  repo_id: wrong\ntelemetry:\n  level: metadata\n")
        self.assertEqual(self.event()["repo"], "folder-name")

    def test_unsafe_repo_id_is_ignored(self) -> None:
        self.yaml('telemetry:\n  repo_id: "bad name/with slash"\n')
        self.assertEqual(self.event()["repo"], "folder-name")

    def test_extra_secret_patterns_redact_events_and_mistakes(self) -> None:
        self.yaml("telemetry:\n  extra_secret_patterns:\n"
                  "    - 'sendrin_[A-Za-z0-9_-]+\\.[A-Za-z0-9_.-]+'   # api keys\n"
                  '    - "internal-[0-9]{6}"\n  retention_days: 14\n')
        ev = self.event("key sendrin_abc123.secretpart1 and internal-123456 done")
        self.assertNotIn("secretpart1", ev["summary"])
        self.assertNotIn("123456", ev["summary"])
        self.assertIn("[REDACTED]", ev["summary"])
        self.assertNotIn("secretpart1", self.mistake("leaked sendrin_abc123.secretpart1")["description"])

    def test_generic_redaction_still_applies_with_a_config(self) -> None:
        self.yaml("telemetry:\n  extra_secret_patterns:\n    - 'zzz[0-9]+'\n")
        self.assertNotIn("abcdef0123456789", self.event("password=abcdef0123456789")["summary"])

    def test_bad_or_excessive_patterns_do_not_break_logging(self) -> None:
        many = "".join(f"    - 'p{i}x'\n" for i in range(40))
        self.yaml("telemetry:\n  extra_secret_patterns:\n    - '[unclosed'\n    - '" + "a" * 500 + "'\n" + many)
        self.assertEqual(self.event("hello p3x")["summary"], "hello [REDACTED]")
        self.assertEqual(self.event("p30x")["summary"], "p30x")  # only the first 20 patterns count

    def test_config_is_read_from_the_main_checkout_in_a_worktree(self) -> None:
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@e.com", "commit",
                        "-q", "--allow-empty", "-m", "i"], check=True)
        self.yaml("telemetry:\n  repo_id: sendrin\n")
        wt = self.root / ".worktrees" / "W"
        subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-q", "-b", "w", str(wt)], check=True)
        subprocess.run([sys.executable, "-B", str(TEMPLATES / "log_event.py"), "--agent", "builder", "--task-id", "T-1",
                        "--event-type", "gate", "--summary", "x"], cwd=str(wt), env=self.env, check=True)
        last = json.loads((self.root / "logs" / "events.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["repo"], "sendrin")


if __name__ == "__main__":
    unittest.main()
