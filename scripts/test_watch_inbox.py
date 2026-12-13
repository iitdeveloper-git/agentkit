#!/usr/bin/env python3
"""Unit tests for the AgentKit watch-inbox poller modules, on temporary directories."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "plugins" / "agentkit" / "skills" / "agent-ecosystem-setup"
TEMPLATES = SKILL / "templates"
sys.path.insert(0, str(TEMPLATES))

import watch_state as ws  # noqa: E402


class WatchStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_add_spend_accumulates_and_resets_on_new_utc_date(self) -> None:
        self.assertEqual(ws.add_spend(self.root, 1.5, "2026-12-13"), 1.5)
        self.assertEqual(ws.add_spend(self.root, 2.0, "2026-12-13"), 3.5)
        self.assertEqual(ws.add_spend(self.root, 0.25, "2026-12-14"), 0.25)
        state = ws.load(self.root)
        self.assertEqual(state["date"], "2026-12-14")
        self.assertEqual(state["spend_usd"], 0.25)

    def test_failure_counter_trips_pause_at_limit_and_writes_reason(self) -> None:
        self.assertFalse(ws.record_failure(self.root, "boom 1", 1000.0, 60, 3))
        self.assertFalse(ws.record_failure(self.root, "boom 2", 1001.0, 60, 3))
        self.assertIsNone(ws.paused(self.root))
        self.assertTrue(ws.record_failure(self.root, "boom 3", 1002.0, 60, 3))
        state = ws.load(self.root)
        self.assertEqual(state["consecutive_failures"], 3)
        self.assertEqual(state["cooldown_until"], 1062.0)
        self.assertEqual(state["last_error"], "boom 3")
        self.assertEqual((self.root / ".agentkit" / "PAUSE").read_text(encoding="utf-8").strip(), "boom 3")

    def test_success_resets_consecutive_failures(self) -> None:
        ws.record_failure(self.root, "boom", 1000.0, 60, 5)
        ws.record_success(self.root)
        self.assertEqual(ws.load(self.root)["consecutive_failures"], 0)

    def test_corrupt_state_file_raises_and_is_not_overwritten(self) -> None:
        path = ws.agentkit_dir(self.root) / ws.STATE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{not json")
        with self.assertRaises(ws.StateCorrupt):
            ws.load(self.root)
        with self.assertRaises(ws.StateCorrupt):
            ws.add_spend(self.root, 1.0, "2026-12-13")
        self.assertEqual(path.read_bytes(), b"{not json")

    def test_paused_reads_pause_file(self) -> None:
        self.assertIsNone(ws.paused(self.root))
        d = ws.agentkit_dir(self.root)
        d.mkdir(parents=True, exist_ok=True)
        (d / "PAUSE").write_text("manual stop\n", encoding="utf-8")
        self.assertEqual(ws.paused(self.root), "manual stop")

    def test_empty_pause_file_still_counts_as_paused(self) -> None:
        d = ws.agentkit_dir(self.root)
        d.mkdir(parents=True, exist_ok=True)
        (d / "PAUSE").write_text("", encoding="utf-8")
        reason = ws.paused(self.root)
        self.assertTrue(reason)
        self.assertIsNotNone(reason)

    def test_record_failure_with_empty_reason_still_pauses_with_fallback_text(self) -> None:
        self.assertTrue(ws.record_failure(self.root, "", 1000.0, 60, 1))
        self.assertTrue(ws.paused(self.root))

    def test_nan_or_negative_stored_spend_is_corrupt(self) -> None:
        path = ws.agentkit_dir(self.root) / ws.STATE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        for raw in (b'{"spend_usd": NaN}', b'{"spend_usd": Infinity}', b'{"spend_usd": -1}'):
            path.write_bytes(raw)
            with self.assertRaises(ws.StateCorrupt):
                ws.load(self.root)
            self.assertEqual(path.read_bytes(), raw)

    def test_add_spend_rejects_nan_and_negative(self) -> None:
        for bad in (float("nan"), float("inf"), -0.01):
            with self.assertRaises(ValueError):
                ws.add_spend(self.root, bad, "2026-12-13")
        self.assertEqual(ws.load(self.root)["spend_usd"], 0.0)

    def test_valid_json_wrong_type_is_corrupt_and_untouched(self) -> None:
        path = ws.agentkit_dir(self.root) / ws.STATE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        for raw in (b"[]", b'{"spend_usd": "x"}'):
            path.write_bytes(raw)
            with self.assertRaises(ws.StateCorrupt):
                ws.load(self.root)
            self.assertEqual(path.read_bytes(), raw)


class WatchLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def _git(self, *args: str, cwd: Path) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    def _make_repo(self) -> Path:
        repo = self.tmp / "main"
        repo.mkdir()
        self._git("init", "-q", cwd=repo)
        self._git("config", "user.name", "T", cwd=repo)
        self._git("config", "user.email", "t@example.com", cwd=repo)
        self._git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
        return repo

    def test_second_acquire_raises_already_running(self) -> None:
        repo = self._make_repo()
        fd = ws.acquire_lock(repo)
        self.addCleanup(os.close, fd)
        with self.assertRaises(ws.AlreadyRunning) as ctx:
            ws.acquire_lock(repo)
        self.assertIn("watch-inbox is already running", str(ctx.exception))
        self.assertFalse(os.get_inheritable(fd))

    def test_lock_released_when_fd_closed(self) -> None:
        repo = self._make_repo()
        os.close(ws.acquire_lock(repo))
        fd = ws.acquire_lock(repo)
        os.close(fd)

    def test_worktree_and_main_checkout_share_one_lock(self) -> None:
        repo = self._make_repo()
        wt = self.tmp / "wt"
        self._git("worktree", "add", "-q", str(wt), "-b", "task", cwd=repo)
        fd = ws.acquire_lock(wt)
        self.addCleanup(os.close, fd)
        with self.assertRaises(ws.AlreadyRunning):
            ws.acquire_lock(repo)
        self.assertTrue((repo / ".agentkit" / "watch-inbox.lock").exists())


if __name__ == "__main__":
    unittest.main()
