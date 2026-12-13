#!/usr/bin/env python3
"""Unit tests for the AgentKit watch-inbox poller modules, on temporary directories."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
