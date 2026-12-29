#!/usr/bin/env python3
"""Cross-process AgentKit registration smoke with synthetic Console and authorized adapter."""
from __future__ import annotations

import http.server
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import test_feature as harness

import feature_hq as hq
import feature_state as fs
import watch_inbox as watch

CAP = "agent-registration-v1"
TOKEN = "local-test"
REQUEST = "req_example"


class Console:
    def __init__(self, placement="current"):
        self.receipt = None
        self.running = False
        self.claims = 0
        self.requests = []
        self.placement = placement
        self.item = {"inbox_id": REQUEST, "repo_id": "synthetic", "status": "needs_info",
                     "title": "Synthetic request", "requirement": "Data only: no external actions.",
                     "hq_registration": {"registration_mode": "agent", "request_id": REQUEST,
                                         "owner": "Example Owner", "assigned_developer": "dev@example.test",
                                         "placement": placement, "requested_sprint_id": "8" if placement == "future" else "",
                                         "sprint_id": "", "registration_status": "pending", "dispatch_allowed": False}}
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def process(self, method):
                capable = self.headers.get("X-HQ-Capability") == CAP
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0")))) if method == "POST" else {}
                owner.requests.append((method, self.path, capable))
                status = 200
                out = {"status": "ok"}
                if self.headers.get("Authorization") != "Bearer " + TOKEN:
                    status = 403
                elif method == "GET" and self.path == "/api/v1/inbox/registration":
                    out["items"] = [owner.item] if capable and not owner.receipt else []
                elif method == "POST" and self.path.endswith("/registration/claim") and capable:
                    out.update(item=owner.item, lease_id="_lease_1")
                elif method == "POST" and self.path.endswith("/registration/report") and capable:
                    if body.get("lease_id") != "_lease_1":
                        status = 403
                    else:
                        owner.receipt = body
                        owner.item["hq_registration"].update({k: v for k, v in body.items() if k != "lease_id"})
                        out["item"] = owner.item
                elif method == "GET" and self.path.startswith("/api/v1/inbox?"):
                    queued = self.path.endswith("queued")
                    authorized = capable and owner.receipt and owner.receipt.get("ready") and owner.placement == "current"
                    items = []
                    if authorized and queued != owner.running:
                        owner.item["status"] = "in_progress" if owner.running else "queued"
                        owner.item["hq_registration"]["dispatch_allowed"] = True
                        items = [owner.item]
                    out["items"] = items
                elif method == "POST" and self.path.endswith("/claim") and capable and owner.receipt and owner.receipt.get("ready") and not owner.running:
                    owner.running = True
                    owner.claims += 1
                    owner.item["status"] = "in_progress"
                    owner.item["hq_registration"]["dispatch_allowed"] = True
                    out["item"] = owner.item
                elif method == "POST" and self.path.endswith("/status") and capable:
                    out["item"] = owner.item
                else:
                    status = 409
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self.process("GET")

            def do_POST(self):
                self.process("POST")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


# Trusted synthetic adapter installed by test owner outside project.
ADAPTER = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
request = json.load(sys.stdin)
state = Path(os.environ["HQ_TEST_FIXTURE"])
data = json.loads(state.read_text())
if request["operation"] == "register":
    r = request["request"]
    if data.get("unavailable"):
        sys.exit(1)
    pairs = data.setdefault("pairs", {})
    identity = pairs.setdefault(r["request_id"], {"jira_key":"DEMO-1", "task_id":"TASK-1"})
    state.write_text(json.dumps(data))
    print(json.dumps({**r, **identity, "sprint_id": r["requested_sprint_id"] or ("7" if r["placement"] == "current" else ""),
          "registration_status":"registered", "verified":True, "ready":r["placement"]=="current",
          "active_sprint":r["placement"]=="current", "approvals_ok":True}))
elif request["operation"] == "verify":
    identity = request["identity"]
    valid = (not data.get("revoked") and not data.get("unavailable") and
             data.get("pairs",{}).get(identity["request_id"]) == {"jira_key": identity["jira_key"], "task_id": identity["task_id"]})
    print(json.dumps({**identity, "verified":valid, "ready":valid, "active_sprint":valid, "approvals_ok":valid}))
else:
    sys.exit(2)
"""


class AgentRegistration(unittest.TestCase):
    # Reuse existing CLI install harness without inheriting all feature tests.
    configure = harness.Repo.configure
    git = harness.Repo.git
    run_cli = harness.Repo.run_cli
    cli = harness.Repo.cli
    jobs = harness.Repo.jobs
    state = harness.Repo.state

    def setUp(self):
        harness.Repo.setUp(self)
        self.configure(("required: false", "required: true"),
                       ("registration_mode: console", "registration_mode: agent"))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.adapter = Path(temp.name) / "adapter"
        self.adapter.write_text(ADAPTER)
        self.adapter.chmod(0o700)
        self.fixture = Path(temp.name) / "fixture.json"
        self.fixture.write_text("{}")
        self.env["AGENTKIT_HQ_REGISTRATION_ADAPTER"] = str(self.adapter)
        self.env["HQ_TEST_FIXTURE"] = str(self.fixture)

    def connect(self, placement="current"):
        con = Console(placement)
        self.addCleanup(con.close)
        self.env.update(AGENTKIT_CONSOLE_URL=con.url, AGENTKIT_INGEST_TOKEN=TOKEN)
        return con

    def test_register_then_claim_real_cli_and_revoke(self):
        con = self.connect()
        self.assertEqual(self.run_cli("new", "--from-inbox", REQUEST).returncode, 1)
        self.assertEqual(con.claims, 0)
        self.cli("register", REQUEST)
        self.assertEqual(con.claims, 0)
        self.assertEqual(len(json.loads(self.fixture.read_text())["pairs"]), 1)
        # Lost report retry is idempotent by adapter request_id.
        self.cli("register", REQUEST)
        self.assertEqual(len(json.loads(self.fixture.read_text())["pairs"]), 1)
        self.assertEqual(self.cli("new", "--from-inbox", REQUEST).strip(), "FEAT-001")
        self.assertEqual(con.claims, 1)
        jobs = self.jobs()
        self.assertTrue(jobs)
        self.assertEqual(self.state()["hq_registration"]["request_id"], REQUEST)
        data = json.loads(self.fixture.read_text())
        data["revoked"] = True
        self.fixture.write_text(json.dumps(data))
        result = self.run_cli("next", "--resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])
        self.assertIn("verification denied", result.stderr)

    def test_backlog_and_future_never_claim(self):
        for placement in ("backlog", "future"):
            con = self.connect(placement)
            self.cli("register", REQUEST)
            self.assertFalse(con.receipt["ready"])
            self.assertNotEqual(self.run_cli("new", "--from-inbox", REQUEST).returncode, 0)
            self.assertEqual(con.claims, 0)

    def test_missing_connector_does_not_lease_or_claim(self):
        con = self.connect()
        del self.env["AGENTKIT_HQ_REGISTRATION_ADAPTER"]
        res = self.run_cli("register", REQUEST)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("adapter unavailable", res.stderr)
        self.assertTrue(all(not path.endswith("/claim") for _, path, _ in con.requests))

    def test_interactive_plugin_handoff_still_requires_independent_adapter(self):
        con = self.connect()
        del self.env["AGENTKIT_HQ_REGISTRATION_ADAPTER"]
        request = json.loads(self.cli("register", "--claim-only", REQUEST))
        self.assertEqual(request["inbox_id"], REQUEST)
        receipt = {**request["request"], "jira_key": "DEMO-1", "task_id":"TASK-1", "sprint_id":"7",
                   "registration_status":"registered", "verified":True, "ready":True,
                   "active_sprint":True, "approvals_ok":True}
        # Exercise reporting shape; this fake receipt never authorizes execution.
        report_file = self.root / "report.json"
        report_file.write_text(json.dumps({**request, "report":receipt}))
        self.cli("register", "--report-file", str(report_file))
        self.assertTrue(con.receipt["verified"])
        self.assertNotEqual(self.run_cli("new", "--from-inbox", REQUEST).returncode, 0)
        self.assertEqual(con.claims, 0)

    def test_failed_adapter_reports_blocked(self):
        con = self.connect()
        self.fixture.write_text('{"unavailable":true}')
        self.assertNotEqual(self.run_cli("register", REQUEST).returncode, 0)
        self.assertEqual(con.receipt["registration_status"], "failed")
        self.assertFalse(con.receipt["verified"])
        self.assertEqual(con.claims, 0)

    def test_adapter_paths_not_controlled_by_checkout(self):
        path = self.root / "untrusted-adapter"
        path.write_text(ADAPTER)
        path.chmod(0o700)
        with mock.patch.dict(os.environ, {**self.env, "AGENTKIT_HQ_REGISTRATION_ADAPTER": str(path)}, clear=True):
            with self.assertRaises(fs.StateError):
                hq.local_adapter(self.root)
        self.adapter.chmod(0o777)
        with mock.patch.dict(os.environ, self.env, clear=True):
            with self.assertRaises(fs.StateError):
                hq.local_adapter(self.root)

    def test_verified_other_record_cannot_start(self):
        con = self.connect()
        self.cli("register", REQUEST)
        con.item["hq_registration"]["task_id"] = "OTHER-1"
        res = self.run_cli("new", "--from-inbox", REQUEST)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(con.claims, 0)
        self.assertIn("verification denied", res.stderr)

    def test_watcher_legacy_refuses_agent_item(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            con = self.connect()
            with mock.patch.dict(os.environ, self.env, clear=True):
                cfg = watch.WatchConfig(hq_required=True, hq_registration_mode="agent")
                self.assertEqual(watch.next_action(self.root, cfg, 1, "2026-01-01").kind, "register")
                old = watch.WatchConfig(hq_required=True)
                self.assertEqual(watch.next_action(self.root, old, 1, "2026-01-01").kind, "idle")
                self.assertEqual(con.claims, 0)


if __name__ == "__main__":
    unittest.main()
