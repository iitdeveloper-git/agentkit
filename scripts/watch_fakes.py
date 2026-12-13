"""Test seams for the watch-inbox poller: a fake Console HTTP server and a fake `claude` executable.

Test-only helper, stdlib only. Not shipped to users.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import stat
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path
from typing import Iterator

TEMPLATES = (
    Path(__file__).resolve().parents[1] / "plugins" / "agentkit" / "skills" / "agent-ecosystem-setup" / "templates"
)


class FakeConsole:
    """In-process Console inbox on 127.0.0.1:<free port>. Use as a context manager."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.statuses: list[tuple[str, str, str]] = []
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        self._fail_left = 0
        self._fail_code = 500
        self._seq = 0
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- test-facing API
    def queue(self, inbox_id: str, text: str, status: str = "queued") -> None:
        with self._lock:
            self._seq += 1
            self.items[inbox_id] = {
                "inbox_id": inbox_id,
                "title": text[:80],
                "requirement": text,
                "status": status,
                "created_at": f"2026-12-13T00:00:{self._seq:06d}Z",
                "status_note": "",
                "repo_id": "fake-repo",
                "claimed_by": "",
                "claimed_at": "",
                "priority": "normal",
                "created_by": "ceo",
                "updated_at": f"2026-12-13T00:00:{self._seq:06d}Z",
            }

    def reply(self, inbox_id: str, note: str) -> None:
        with self._lock:
            item = self.items[inbox_id]
            item["status"] = "in_progress"
            item["status_note"] = f"CEO reply: {note}"

    def fail_next(self, n: int, code: int = 500) -> None:
        with self._lock:
            self._fail_left, self._fail_code = n, code

    @property
    def url(self) -> str:
        assert self._server is not None, "FakeConsole is not running"
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def env(self) -> dict[str, str]:
        return {"AGENTKIT_CONSOLE_URL": self.url, "AGENTKIT_INGEST_TOKEN": "tok_test"}

    @contextlib.contextmanager
    def patch_env(self) -> Iterator[None]:
        """Point the Console client at this fake; HOME is a temp dir so ~/.agentkit/credentials is never read."""
        with tempfile.TemporaryDirectory() as home:
            patch = {**self.env(), "HOME": home}
            old = {k: os.environ.get(k) for k in [*patch, "AGENTKIT_CREDENTIALS_FILE"]}
            os.environ.pop("AGENTKIT_CREDENTIALS_FILE", None)
            os.environ.update(patch)
            try:
                yield
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    # -- server
    def __enter__(self) -> "FakeConsole":
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:  # silence request logging
                pass

            def _send(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                parsed = urllib.parse.urlparse(self.path)
                with outer._lock:
                    outer.calls.append((method, self.path))
                    if outer._fail_left > 0:
                        outer._fail_left -= 1
                        return self._send(outer._fail_code, {"status": "error"})
                    parts = [p for p in parsed.path.split("/") if p]
                    if method == "GET" and parts == ["api", "v1", "inbox"]:
                        want = urllib.parse.parse_qs(parsed.query).get("status", [""])[0]
                        # Real Console orders newest first (created_at DESC); ties: later insertion first.
                        items = [dict(i) for i in outer.items.values() if not want or i["status"] == want]
                        items.sort(key=lambda i: i["created_at"], reverse=True)
                        return self._send(200, {"repo_id": "fake-repo", "items": items})
                    if method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "inbox"]:
                        item = outer.items.get(urllib.parse.unquote(parts[3]))
                        if item is None:
                            return self._send(404, {"status": "error", "error": "unknown item"})
                        if parts[4] == "claim":
                            if item["status"] != "queued":
                                return self._send(409, {"status": "error", "error": "not queued"})
                            item["status"] = "in_progress"
                            item["claimed_by"] = "tok-dev"
                            item["claimed_at"] = item["updated_at"] = "2026-12-13T01:00:00Z"
                            return self._send(200, {"status": "ok", "item": dict(item)})
                        if parts[4] == "status":
                            try:
                                body = json.loads(raw or b"{}")
                            except ValueError:
                                return self._send(400, {"status": "error"})
                            new = body.get("status")
                            note = str(body.get("note") or body.get("reason") or "")
                            if new not in ("queued", "in_progress", "needs_info", "rejected", "done"):
                                return self._send(400, {"detail": f"invalid status {new!r}"})
                            if new in ("rejected", "needs_info") and not note.strip():
                                return self._send(400, {"detail": f"{new} requires a note"})
                            item["status"] = new
                            item["status_note"] = note
                            item["updated_at"] = "2026-12-13T01:00:00Z"
                            outer.statuses.append((item["inbox_id"], item["status"], item["status_note"]))
                            return self._send(200, {"status": "ok", "item": dict(item)})
                    self._send(404, {"status": "error", "error": "no route"})

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        assert self._server is not None and self._thread is not None
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


_FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent
scenario_path = here / "scenario.json"
# Concurrent invocations are not supported (no file lock on scenario.json / calls.jsonl).
with open(here / "calls.jsonl", "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid()}) + "\n")
data = json.loads(scenario_path.read_text(encoding="utf-8"))
steps = data["steps"]
if not steps:
    print("fake claude: scenario exhausted", file=sys.stderr)
    sys.exit(99)
step = steps.pop(0)
tmp = scenario_path.with_suffix(".tmp")
tmp.write_text(json.dumps(data), encoding="utf-8")
os.replace(tmp, scenario_path)

sys.path.insert(0, data["templates"])
import feature_state as fs

root = Path.cwd()
for eff in step.get("effects", []):
    if "set_feature" in eff:
        spec = dict(eff["set_feature"])
        fid = spec["id"]
        try:
            state = fs.load_feature(root, fid)
        except fs.StateError:
            state = {
                "id": fid, "request": spec.get("request", "fake"), "created": fs.now(), "status": "running",
                "stage": "intake", "results": {}, "claims": {}, "questions": [], "answers": [], "tasks": {}, "note": "",
            }
        state.update(spec)
        with fs.locked(root):
            fs.save_feature(root, state)
    if "touch" in eff:
        target = root / eff["touch"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()

if step.get("sleep"):
    time.sleep(float(step["sleep"]))
if step.get("garbage"):
    print("this is not json")
else:
    out = {"type": "result", "is_error": bool(step.get("is_error", False)), "result": step.get("result", "done"),
           "num_turns": 1, "permission_denials": step.get("denials", [])}
    if step.get("cost") is not None:
        out["total_cost_usd"] = step["cost"]
    print(json.dumps(out))
sys.exit(int(step.get("exit", 0)))
'''


def make_fake_claude(dir: Path, script: list[dict]) -> Path:
    """Write an executable fake `claude` plus its scenario into `dir`; returns the executable path."""
    dir = Path(dir)
    (dir / "scenario.json").write_text(json.dumps({"templates": str(TEMPLATES), "steps": script}), encoding="utf-8")
    (dir / "calls.jsonl").write_text("", encoding="utf-8")
    exe = dir / "claude"
    exe.write_text(_FAKE_CLAUDE.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def _records(dir: Path) -> list[dict]:
    path = Path(dir) / "calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def fake_claude_calls(dir: Path) -> list[list[str]]:
    return [r["argv"] for r in _records(dir)]


def fake_claude_cwds(dir: Path) -> list[str]:
    return [r["cwd"] for r in _records(dir)]


def fake_claude_pids(dir: Path) -> list[int]:
    return [int(r["pid"]) for r in _records(dir)]
