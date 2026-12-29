#!/usr/bin/env python3
"""Unit tests for the AgentKit watch-inbox poller modules, on temporary directories."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "plugins" / "agentkit" / "skills" / "agent-ecosystem-setup"
TEMPLATES = SKILL / "templates"
sys.path.insert(0, str(TEMPLATES))

sys.path.insert(0, str(Path(__file__).resolve().parent))
import watch_fakes as wf  # noqa: E402
import console_inbox as ci  # noqa: E402
import feature_state as fs  # noqa: E402
import watch_state as ws  # noqa: E402
import watch_inbox as wi  # noqa: E402
import watch_runner as wr  # noqa: E402
from feature_config import ConfigError  # noqa: E402


@contextlib.contextmanager
def chdir(path: Path):
    """contextlib.chdir needs Python 3.11; macOS /usr/bin/python3 is 3.9."""
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


GUARD_HOOK = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
    {"type": "command", "command": "scripts/agents/guard-check"}]}]}}


def arm_repo(test: unittest.TestCase, repo: Path, tmp: Path) -> None:
    """Make `repo` pass watch_inbox.self_check (the drive re-runs it before every call): guard-check hook,
    scripts/agents/feature, an executable stub claude ($AGENTKIT_CLAUDE_BIN) and an isolated, empty HOME."""
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude" / "settings.json").write_text(json.dumps(GUARD_HOOK), encoding="utf-8")
    (repo / "scripts" / "agents").mkdir(parents=True, exist_ok=True)
    (repo / "scripts" / "agents" / "feature").write_text("#!/bin/sh\n")
    (tmp / "home").mkdir(exist_ok=True)
    stub = tmp / "stub-claude"
    stub.write_text("#!/bin/sh\nexit 99\n")
    stub.chmod(0o755)
    env = mock.patch.dict(os.environ, {"HOME": str(tmp / "home"), "AGENTKIT_CLAUDE_BIN": str(stub)})
    env.start()
    test.addCleanup(env.stop)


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

    def test_state_lock_serialises_concurrent_add_spend_and_unhalt_all(self) -> None:
        import threading
        ws.save(self.root, {**ws.load(self.root), "date": "2026-12-13"})
        barrier = threading.Barrier(60)
        errors: list[BaseException] = []

        def work(fn) -> None:
            try:
                barrier.wait()
                fn()
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        jobs = [lambda: ws.add_spend(self.root, 0.25, "2026-12-13") for _ in range(50)]
        jobs += [lambda: ws.unhalt_all(self.root) for _ in range(5)]
        jobs += [lambda i=i: ws.halt(self.root, f"FEAT-{i:03d}", "x") for i in range(5)]
        threads = [threading.Thread(target=work, args=(j,)) for j in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(ws.load(self.root)["spend_usd"], 12.5)  # 50 x 0.25, exact in binary: no lost update

    def test_state_lock_times_out_with_state_busy(self) -> None:
        self.assertTrue(issubclass(ws.StateBusy, ws.StateCorrupt))  # callers that fail closed on corrupt also do on busy
        with ws.state_lock(self.root):
            t0 = time.monotonic()
            with self.assertRaises(ws.StateBusy) as ctx:
                with ws.state_lock(self.root, timeout=0.3):
                    pass
            self.assertGreaterEqual(time.monotonic() - t0, 0.3)
        self.assertIn("busy", str(ctx.exception))
        fd_path = ws.agentkit_dir(self.root) / ws.STATE_LOCK_NAME
        self.assertTrue(fd_path.exists())
        with ws.state_lock(self.root, timeout=0.3):  # released after the with-block
            pass

    def test_negative_failures_and_overflow_are_corrupt_not_a_traceback(self) -> None:
        path = ws.agentkit_dir(self.root) / ws.STATE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        for raw in ('{"consecutive_failures": -1}', '{"consecutive_failures": 1e400}',
                    '{"consecutive_failures": ' + "9" * 400 + '.0}', '{"spend_usd": ' + "9" * 400 + '}'):
            path.write_text(raw)
            with self.subTest(raw=raw[:40]), self.assertRaises(ws.StateCorrupt):
                ws.load(self.root)

    # -- I2: in-flight reservation
    def test_reserve_charges_cap_and_records_in_flight(self) -> None:
        ws.add_spend(self.root, 1.0, "2026-12-13")
        ws.reserve(self.root, 4.0, "2026-12-13", 123.0)
        st = ws.load(self.root)
        self.assertEqual(st["spend_usd"], 5.0)
        self.assertEqual(st["in_flight"], {"reserved_usd": 4.0, "since": 123.0})

    def test_reconcile_replaces_reservation_by_real_cost_and_clears_in_flight(self) -> None:
        ws.add_spend(self.root, 1.0, "2026-12-13")
        ws.reserve(self.root, 4.0, "2026-12-13", 123.0)
        self.assertEqual(ws.reconcile_spend(self.root, 4.0, 0.5, "2026-12-13"), 1.5)
        st = ws.load(self.root)
        self.assertEqual((st["spend_usd"], st["in_flight"]), (1.5, None))
        ws.reserve(self.root, 4.0, "2026-12-13", 124.0)  # unknown cost: the caller passes the cap
        self.assertEqual(ws.reconcile_spend(self.root, 4.0, 4.0, "2026-12-13"), 5.5)

    def test_reconcile_is_a_no_op_when_nothing_is_in_flight(self) -> None:
        ws.reserve(self.root, 4.0, "2026-12-13", 1.0)
        self.assertEqual(ws.reconcile_spend(self.root, 4.0, 0.5, "2026-12-13"), 0.5)
        self.assertEqual(ws.reconcile_spend(self.root, 4.0, 0.5, "2026-12-13"), 0.5)  # retried: unchanged
        self.assertEqual(ws.load(self.root)["spend_usd"], 0.5)

    def test_reserve_on_new_day_resets_then_charges(self) -> None:
        ws.add_spend(self.root, 9.0, "2026-12-12")
        ws.reserve(self.root, 2.0, "2026-12-13", 1.0)
        self.assertEqual(ws.load(self.root)["spend_usd"], 2.0)

    def test_recover_in_flight_counts_one_failure_and_keeps_the_charge(self) -> None:
        ws.reserve(self.root, 3.0, "2026-12-13", 100.0)
        got = ws.recover_in_flight(self.root, 200.0, 300, 3)
        self.assertEqual(got, {"reserved_usd": 3.0, "since": 100.0})
        st = ws.load(self.root)
        self.assertEqual((st["spend_usd"], st["in_flight"], st["consecutive_failures"], st["cooldown_until"]),
                         (3.0, None, 1, 500.0))
        self.assertIn("interrupted", st["last_error"])
        self.assertIsNone(ws.recover_in_flight(self.root, 300.0, 300, 3))  # nothing in flight: no change
        self.assertEqual(ws.load(self.root)["consecutive_failures"], 1)

    def test_recover_in_flight_can_trip_pause(self) -> None:
        ws.record_failure(self.root, "x", 1.0, 300, 2)
        ws.reserve(self.root, 3.0, "2026-12-13", 100.0)
        ws.recover_in_flight(self.root, 200.0, 300, 2)
        self.assertIn("interrupted", ws.paused(self.root))

    def test_garbled_in_flight_is_corrupt(self) -> None:
        path = ws.agentkit_dir(self.root) / ws.STATE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        for raw in ('{"in_flight": 5}', '{"in_flight": {"reserved_usd": -1, "since": 1}}',
                    '{"in_flight": {"reserved_usd": "x", "since": 1}}', '{"in_flight": {"since": 1}}'):
            path.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(ws.StateCorrupt):
                ws.load(self.root)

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


class WatchConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, text: str) -> None:
        (self.root / "ecosystem.yaml").write_text(text, encoding="utf-8")

    def _watch(self, body: str) -> wi.WatchConfig:
        self._write("watch:\n" + "".join(f"  {line}\n" for line in body.splitlines()))
        return wi.load_watch_config(self.root)

    def test_defaults_when_no_watch_block(self) -> None:
        expected = wi.WatchConfig(False, 30, "Low", 3, 20, (), 10.0, 3.0)
        self.assertEqual(wi.load_watch_config(self.root), expected)
        self._write("project: x\n")
        self.assertEqual(wi.load_watch_config(self.root), expected)

    def test_values_read_from_yaml(self) -> None:
        self._write(
            "watch:\n  enabled: true\n  poll_seconds: 60\n  max_risk: Medium\n"
            "  max_consecutive_failures: 5\n  max_calls_per_feature: 7\n"
            "  allowed_tools: [Read, Edit]\n"
            "budget:\n  daily_usd_soft_cap: 25.5\n  max_run_hours_per_night: 2\n"
        )
        cfg = wi.load_watch_config(self.root)
        self.assertEqual(cfg, wi.WatchConfig(True, 60, "Medium", 5, 7, ("Read", "Edit"), 25.5, 2.0))

    def test_poll_seconds_below_five_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            self._watch("poll_seconds: 4")
        self.assertEqual(self._watch("poll_seconds: 5").poll_seconds, 5)

    def test_max_risk_is_not_enforced_and_only_warns(self) -> None:
        # I4 (final review): changed on purpose. max_risk was parsed but never used; it is tolerated (any value)
        # and _load_cfg prints a warning instead of presenting it as a safety setting.
        self._watch("max_risk: Extreme")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            wi._load_cfg(self.root)
        self.assertIn("watch.max_risk is not enforced in v1 (Medium/High work always stops at the owner gate)",
                      err.getvalue())
        self._watch("enabled: false")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            wi._load_cfg(self.root)
        self.assertNotIn("max_risk", err.getvalue())

    def test_string_enabled_and_bool_int_rejected(self) -> None:
        for body in ("enabled: yes", "poll_seconds: true", "max_consecutive_failures: 0",
                     "max_calls_per_feature: -1", "poll_seconds: 3.5", "allowed_tools: Read"):
            with self.subTest(body=body), self.assertRaises(ConfigError):
                self._watch(body)

    def test_flag_like_allowed_tools_rejected_at_load(self) -> None:
        # I1: never let a config entry become a CLI flag such as --dangerously-skip-permissions or --bare
        for bad in ("--dangerously-skip-permissions", "--bare", "-p", '"Read --bare"', '"Read -x"'):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self._watch(f"allowed_tools:\n  - Read\n  - {bad}")
        self.assertEqual(self._watch("allowed_tools:\n  - Read\n  - \"Bash(npm-run:*)\"").allowed_tools,
                         ("Read", "Bash(npm-run:*)"))

    def test_bad_budget_rejected(self) -> None:
        for bad in ("-1", "nan", "inf", "abc"):
            self._write(f"budget:\n  daily_usd_soft_cap: {bad}\n")
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                wi.load_watch_config(self.root)


FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys, time
mode = sys.argv[1] if len(sys.argv) > 1 else "ok"
if mode == "ok":
    print(json.dumps({"is_error": False, "result": "done", "total_cost_usd": 0.25, "num_turns": 3,
        "permission_denials": [
            {"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}},
            {"tool_name": "Write", "tool_input": {"file_path": "/etc/x"}}]}))
elif mode == "error":
    print(json.dumps({"is_error": True, "result": "boom", "total_cost_usd": 0.5, "permission_denials": []}))
elif mode == "garbage":
    print("this is not json")
elif mode == "exit3":
    print(json.dumps({"is_error": False, "result": "x", "total_cost_usd": 0.1}))
    sys.exit(3)
elif mode == "badutf8":
    sys.stdout.buffer.write(b'\\xff\\xfe not utf8\\n')
elif mode == "nocost":
    print(json.dumps({"is_error": False, "result": "x"}))
elif mode == "nan":
    print('{"is_error": false, "result": "x", "total_cost_usd": NaN}')
elif mode == "neg":
    print('{"is_error": false, "result": "x", "total_cost_usd": -3}')
elif mode == "overflow":
    print('{"is_error": false, "result": "x", "total_cost_usd": 1' + "0" * 400 + '}')
elif mode == "deep":
    print("[" * 100000)
elif mode == "baddenials":
    print(json.dumps({"is_error": False, "result": "x", "total_cost_usd": 0.1, "permission_denials": "oops"}))
elif mode == "newline":
    print(json.dumps({"is_error": False, "result": "x", "total_cost_usd": 0.1,
        "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "a\\nb\\x1b[0m"}}]}))
elif mode == "ansi":
    print(json.dumps({"is_error": True, "result": "\\x1b[31mred\\x1b[0m\\x07 text\\r\\nmore", "total_cost_usd": 0.1}))
elif mode == "sleep":
    open(sys.argv[2], "w").write(str(os.getpid()))
    time.sleep(60)
"""


def make_fake_claude(directory: Path) -> str:
    path = directory / "fake_claude.py"
    path.write_text(FAKE_CLAUDE)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class WatchRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.fake = make_fake_claude(self.dir)

    def test_build_command_has_json_budget_and_allowlist_and_never_skip_or_bare(self) -> None:
        cmd = wr.build_command("claude", "hello", ["Read", "Bash(git status:*)"], 2.5)
        self.assertEqual(cmd[:3], ["claude", "-p", "hello"])
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "json")
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "2.5")
        i = cmd.index("--allowedTools")
        self.assertEqual(cmd[i + 1:i + 3], ["Read", "Bash(git status:*)"])
        for bad in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--bare", "--max-turns"):
            self.assertNotIn(bad, cmd)
        for bad in (0, -1, float("nan"), float("inf")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                wr.build_command("claude", "hello", ["Read"], bad)

    PROTECTED = ["Edit(.agentkit/**)", "Write(.agentkit/**)", "Edit(.claude/**)", "Write(.claude/**)",
                 "Edit(ecosystem.yaml)", "Write(ecosystem.yaml)", "Edit(scripts/agents/**)", "Write(scripts/agents/**)"]

    def test_build_command_denies_edit_write_on_protected_paths(self) -> None:
        # C2(1): fixed in code; the prompt stays before the variadic --allowedTools/--disallowedTools flags.
        cmd = wr.build_command("claude", "hello", ["Read", "Edit"], 2.5)
        self.assertEqual(cmd, ["claude", "-p", "hello", "--output-format", "json", "--max-budget-usd", "2.5",
                               "--allowedTools", "Read", "Edit", "--disallowedTools", *self.PROTECTED])

    def test_build_command_rejects_flag_like_allowlist_entries(self) -> None:
        # I1: an entry starting with '-' (or a whitespace-led flag inside it) would become a real CLI flag.
        for bad in ("--dangerously-skip-permissions", "--bare", "-p", "Read --bare", "Read\t-x", " --bare", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                wr.build_command("claude", "hello", ["Read", bad], 1.0)
        wr.build_command("claude", "hello", ["Bash(scripts/agents/feature:*)", "Bash(npm-run:*)"], 1.0)

    def test_result_text_and_error_have_no_control_characters(self) -> None:
        # final review minor: model output (may quote the requirement) must not carry ANSI/control chars to logs
        r = wr.run_claude([self.fake, "ansi"], self.dir, 20)
        for field in (r.text, r.error):
            self.assertTrue(field)
            self.assertFalse(any(not c.isprintable() for c in field), repr(field))
        self.assertIn("red", r.text)

    def test_denied_tool_names_only(self) -> None:
        r = wr.run_claude([self.fake, "ok"], self.dir, 20)
        self.assertEqual(r.denied_tools, ["Bash", "Write"])
        self.assertEqual(wr.RunResult(ok=True).denied_tools, [])

    def test_hostile_inbox_ids_rejected(self) -> None:
        for bad in ("", "a b", "a;b", 'a"b', "a'b", "a" * 65, "abc\n", "$(x)", "a/b"):
            with self.subTest(bad=bad):
                self.assertFalse(wr.valid_inbox_id(bad))
                with self.assertRaises(ValueError):
                    wr.START_PROMPT(bad)
                with self.assertRaises(ValueError):
                    wr.RESUME_PROMPT(bad)
        self.assertTrue(wr.valid_inbox_id("a" * 64))
        self.assertTrue(wr.valid_inbox_id("Ab_c-9"))

    def test_prompt_contains_only_the_id(self) -> None:
        a = wr.START_PROMPT("inb-1")
        b = wr.START_PROMPT("inb-2")
        self.assertEqual(a.replace("inb-1", "X"), b.replace("inb-2", "X"))
        self.assertIn("inb-1", a)
        self.assertIn(".claude/commands/feature.md", a)
        self.assertIn("scripts/agents/feature new --from-inbox inb-1", a)
        c = wr.RESUME_PROMPT("FEAT-1")
        d = wr.RESUME_PROMPT("FEAT-2")
        self.assertEqual(c.replace("FEAT-1", "X"), d.replace("FEAT-2", "X"))
        self.assertIn("scripts/agents/feature status", c)
        self.assertIn("scripts/agents/feature next --resume", c)

    def test_run_parses_cost_and_denials(self) -> None:
        r = wr.run_claude([self.fake, "ok"], self.dir, 20)
        self.assertTrue(r.ok)
        self.assertEqual(r.cost_usd, 0.25)
        self.assertFalse(r.is_error)
        self.assertFalse(r.timed_out)
        self.assertEqual(r.text, "done")
        self.assertEqual(r.denials, ["Bash: rm -rf /", "Write: /etc/x"])
        e = wr.run_claude([self.fake, "error"], self.dir, 20)
        self.assertFalse(e.ok)
        self.assertTrue(e.is_error)
        self.assertEqual(e.cost_usd, 0.5)
        self.assertTrue(e.error)

    def test_missing_binary_is_failure_not_crash(self) -> None:
        r = wr.run_claude([str(self.dir / "nope-claude")], self.dir, 5)
        self.assertFalse(r.ok)
        self.assertTrue(r.error)
        self.assertFalse(r.timed_out)

    def test_timeout_kills_process_and_reports(self) -> None:
        pidfile = self.dir / "pid"
        r = wr.run_claude([self.fake, "sleep", str(pidfile)], self.dir, 4)
        self.assertFalse(r.ok)
        self.assertTrue(r.timed_out)
        self.assertFalse(r.cost_known)
        deadline = time.time() + 5
        while not pidfile.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(r.error)
        pid = int(pidfile.read_text())
        try:
            os.kill(pid, 9)  # safety net: only our own fake, only if it survived
            self.fail("fake claude survived the timeout")
        except ProcessLookupError:
            pass

    def test_invalid_utf8_and_deep_json_never_raise(self) -> None:
        for mode in ("badutf8", "deep"):
            with self.subTest(mode=mode):
                r = wr.run_claude([self.fake, mode], self.dir, 30)
                self.assertFalse(r.ok)
                self.assertTrue(r.error)
                self.assertFalse(r.cost_known)

    def test_unknown_cost_is_flagged(self) -> None:
        for mode in ("nocost", "nan", "neg", "overflow"):
            with self.subTest(mode=mode):
                r = wr.run_claude([self.fake, mode], self.dir, 20)
                self.assertFalse(r.cost_known)
                self.assertEqual(r.cost_usd, 0.0)
        self.assertTrue(wr.run_claude([self.fake, "ok"], self.dir, 20).cost_known)
        self.assertTrue(wr.run_claude([self.fake, "exit3"], self.dir, 20).cost_known)

    def test_odd_denials_handled(self) -> None:
        r = wr.run_claude([self.fake, "baddenials"], self.dir, 20)
        self.assertTrue(r.ok)
        self.assertEqual(r.denials, [])
        r = wr.run_claude([self.fake, "newline"], self.dir, 20)
        self.assertEqual(len(r.denials), 1)
        self.assertNotIn("\n", r.denials[0])
        self.assertNotIn("\x1b", r.denials[0])

    def test_non_json_output_is_failure(self) -> None:
        r = wr.run_claude([self.fake, "garbage"], self.dir, 20)
        self.assertFalse(r.ok)
        self.assertTrue(r.error)
        r = wr.run_claude([self.fake, "exit3"], self.dir, 20)
        self.assertFalse(r.ok)
        self.assertTrue(r.error)


class WatchFakesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_fake_console_claim_is_atomic(self) -> None:
        import threading
        import urllib.error

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("i1", "do it")
            codes: list[int] = []

            def go() -> None:
                try:
                    ci.claim_item("i1")
                    codes.append(200)
                except urllib.error.HTTPError as exc:
                    codes.append(exc.code)

            threads = [threading.Thread(target=go) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(sorted(codes), [200, 409])
            self.assertEqual(ci.list_inbox("queued"), [])
            self.assertEqual([i["inbox_id"] for i in ci.list_inbox("in_progress")], ["i1"])
            ci.update_status("i1", "done", role="agent", note="ok")
            self.assertEqual(con.statuses, [("i1", "done", "ok")])
            with self.assertRaises(urllib.error.HTTPError) as cm:
                ci.claim_item("nope")
            self.assertEqual(cm.exception.code, 404)

    def test_ids_are_quoted_as_one_path_segment(self) -> None:
        # final review minor: `invalid` posts to an id that failed validation; '/' must not open a new path segment
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a/b", "x")
            con.queue("ok-1", "y")
            ci.update_status("a/b", "needs_info", role="manager", note="bad id")
            ci.claim_item("ok-1")
        posts = [path for m, path in con.calls if m == "POST"]
        self.assertEqual(posts, ["/api/v1/inbox/a%2Fb/status", "/api/v1/inbox/ok-1/claim"])
        self.assertEqual(con.statuses, [("a/b", "needs_info", "bad id")])

    def test_fake_console_reply_is_seen_by_pull_reply(self) -> None:
        import feature_inbox as fi

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("i1", "do it", status="in_progress")
            con.reply("i1", "use sqlite")
            self.assertEqual(fi.pull_reply({"status": "waiting-ceo", "inbox_id": "i1"}), "use sqlite")

    def test_fake_console_fail_next_then_recovers(self) -> None:
        import urllib.error

        with wf.FakeConsole() as con, con.patch_env():
            con.fail_next(2, code=503)
            for _ in range(2):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    ci.list_inbox()
                self.assertEqual(cm.exception.code, 503)
            self.assertEqual(ci.list_inbox(), [])
            self.assertEqual(len(con.calls), 3)
            self.assertEqual(con.calls[0][0], "GET")

    def test_fake_claude_replays_scenario_and_counts_calls(self) -> None:
        d = self.root / "bin"
        d.mkdir()
        exe = wf.make_fake_claude(d, [{"cost": 0.5}, {"cost": None, "is_error": True, "exit": 1}, {"garbage": True}])
        outs = [subprocess.run([str(exe), "-p", f"x{i}"], capture_output=True, text=True, cwd=self.root) for i in range(4)]
        first = json.loads(outs[0].stdout)
        self.assertEqual(first["total_cost_usd"], 0.5)
        self.assertFalse(first["is_error"])
        second = json.loads(outs[1].stdout)
        self.assertTrue(second["is_error"])
        self.assertNotIn("total_cost_usd", second)
        self.assertEqual(outs[1].returncode, 1)
        with self.assertRaises(ValueError):
            json.loads(outs[2].stdout)
        self.assertEqual(outs[3].returncode, 99)
        self.assertEqual([c[-1] for c in wf.fake_claude_calls(d)], ["x0", "x1", "x2", "x3"])

    def _post_status(self, con, inbox_id: str, body: dict) -> int:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(
            f"{con.url}/api/v1/inbox/{inbox_id}/status", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_fake_console_lists_newest_first(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            for i in "abc":
                con.queue(i, f"req {i}")
            items = ci.list_inbox("queued")
            self.assertEqual([i["inbox_id"] for i in items], ["c", "b", "a"])
            oldest = sorted(items, key=lambda i: i["created_at"])[0]
            self.assertEqual(oldest["inbox_id"], "a")
            for key in ("repo_id", "claimed_by", "claimed_at", "priority", "created_by", "updated_at"):
                self.assertIn(key, items[0])
            self.assertEqual(ci.claim_item("a")["claimed_by"], "tok-dev")

    def test_fake_console_status_needs_info_without_note_is_400(self) -> None:
        with wf.FakeConsole() as con:
            con.queue("i1", "x", status="in_progress")
            self.assertEqual(self._post_status(con, "i1", {"status": "needs_info", "role": "agent", "note": "  "}), 400)
            self.assertEqual(self._post_status(con, "i1", {"status": "rejected", "note": ""}), 400)
            self.assertEqual(self._post_status(con, "i1", {"status": "rejected", "reason": "no"}), 200)
            self.assertEqual(self._post_status(con, "i1", {"status": "needs_info", "note": "why?"}), 200)

    def test_fake_console_status_invalid_value_is_400(self) -> None:
        with wf.FakeConsole() as con:
            con.queue("i1", "x", status="in_progress")
            self.assertEqual(self._post_status(con, "i1", {"status": "bogus"}), 400)
            self.assertEqual(con.statuses, [])

    def test_fake_claude_sleep_denials_and_cwd(self) -> None:
        d = self.root / "bin"
        d.mkdir()
        denial = {"tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}
        exe = wf.make_fake_claude(d, [{"sleep": 0.2, "denials": [denial]}])
        t0 = time.monotonic()
        out = subprocess.run([str(exe)], capture_output=True, text=True, cwd=self.root)
        self.assertGreaterEqual(time.monotonic() - t0, 0.2)
        self.assertEqual(json.loads(out.stdout)["permission_denials"], [denial])
        self.assertEqual([Path(c).resolve() for c in wf.fake_claude_cwds(d)], [self.root.resolve()])

    def test_fake_claude_set_feature_effect_round_trips_through_feature_state(self) -> None:
        d = self.root / "bin"
        d.mkdir()
        repo = self.root / "repo"
        repo.mkdir()
        step = {"effects": [
            {"set_feature": {"id": "FEAT-1", "status": "waiting-ceo", "inbox_id": "i9"}},
            {"touch": "sub/dir/file.txt"},
        ]}
        exe = wf.make_fake_claude(d, [step])
        subprocess.run([str(exe)], capture_output=True, text=True, cwd=repo, check=True)
        feats = fs.all_features(repo)
        self.assertEqual([(f["id"], f["status"], f["inbox_id"]) for f in feats], [("FEAT-1", "waiting-ceo", "i9")])
        self.assertTrue((repo / "sub/dir/file.txt").exists())


class WatchDecisionTests(unittest.TestCase):
    TODAY = "2026-12-13"
    TOOLS = ("Bash(scripts/agents/feature:*)",)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.cfg = wi.WatchConfig(enabled=True)
        (self.tmp / "home").mkdir()
        home = mock.patch.dict(os.environ, {"HOME": str(self.tmp / "home")})  # self_check reads ~/.claude
        home.start()
        self.addCleanup(home.stop)

    def _repo(self) -> Path:
        repo = self.tmp / "repo"
        repo.mkdir()
        for args in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        return repo

    def _set_status(self, repo: Path, fid: str, status: str) -> None:
        st = fs.load_feature(repo, fid)
        st["status"] = status
        fs.save_feature(repo, st)

    def _settings(self, repo: Path, body: object) -> None:
        (repo / ".claude").mkdir(exist_ok=True)
        (repo / ".claude" / "settings.json").write_text(json.dumps(body), encoding="utf-8")

    def _exe(self, name: str = "claude") -> str:
        p = self.tmp / name
        p.write_text("#!/bin/sh\n")
        p.chmod(0o755)
        return str(p)

    def test_self_check_flags_missing_guard_hook(self) -> None:
        repo = self._repo()
        problems = wi.self_check(repo, "/nonexistent/claude-bin", self.TOOLS)
        self.assertEqual(len(problems), 3)
        self.assertTrue(any("guard-check" in p for p in problems))
        self.assertTrue(any("claude" in p for p in problems))
        self.assertTrue(any("scripts/agents/feature" in p for p in problems))
        self._settings(repo, {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}})
        self.assertTrue(any("guard-check" in p for p in wi.self_check(repo, self._exe(), self.TOOLS)))
        (repo / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
        self.assertTrue(any("guard-check" in p for p in wi.self_check(repo, self._exe(), self.TOOLS)))

    def test_self_check_passes_with_hook_binary_and_feature_script(self) -> None:
        repo = self._repo()
        self._settings(repo, {"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "scripts/agents/guard-check"}]}]}})
        (repo / "scripts" / "agents").mkdir(parents=True)
        (repo / "scripts" / "agents" / "feature").write_text("#!/bin/sh\n")
        self.assertEqual(wi.self_check(repo, self._exe(), self.TOOLS), [])

    def test_self_check_flags_empty_allowed_tools(self) -> None:
        repo = self._repo()
        self._settings(repo, {"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "scripts/agents/guard-check"}]}]}})
        (repo / "scripts" / "agents").mkdir(parents=True)
        (repo / "scripts" / "agents" / "feature").write_text("#!/bin/sh\n")
        self.assertEqual(wi.self_check(repo, self._exe(), ()),
                         ["watch.allowed_tools is empty: set the allowlist in ecosystem.yaml"])

    def test_paused_beats_everything(self) -> None:
        repo = self._repo()
        fs.create_feature(repo, "x", "i1")
        ws.save(repo, {**ws.load(repo), "date": self.TODAY, "spend_usd": 999.0, "cooldown_until": 10**12})
        (repo / ".agentkit").mkdir(exist_ok=True)
        (repo / ".agentkit" / "PAUSE").write_text("stop now\n")
        a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.reason), ("paused", "stop now"))

    def test_paused_when_pause_is_a_directory(self) -> None:
        repo = self._repo()
        (repo / ".agentkit" / "PAUSE").mkdir(parents=True)
        self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "paused")

    def test_corrupt_state_pauses_not_crashes(self) -> None:
        repo = self._repo()
        (repo / ".agentkit").mkdir()
        (repo / ".agentkit" / "watch-state.json").write_text("{garbage")
        a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual(a.kind, "paused")
        self.assertIn("watch-state.json is corrupt", a.reason)
        self.assertEqual((repo / ".agentkit" / "watch-state.json").read_text(), "{garbage")

    def test_budget_stop_at_cap(self) -> None:
        repo = self._repo()
        ws.add_spend(repo, 9.99, self.TODAY)
        with wf.FakeConsole() as con, con.patch_env():
            self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "idle")
        ws.add_spend(repo, 0.01, self.TODAY)
        self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "budget")

    def test_midnight_rollover_resets_spend(self) -> None:
        repo = self._repo()
        ws.add_spend(repo, 50.0, "2026-12-12")
        self.assertEqual(wi.next_action(repo, self.cfg, 1.0, "2026-12-12").kind, "budget")
        with wf.FakeConsole() as con, con.patch_env():
            self.assertEqual(wi.next_action(repo, self.cfg, 1.0, "2026-12-13").kind, "idle")

    def test_cooldown_blocks_start(self) -> None:
        repo = self._repo()
        ws.record_failure(repo, "boom", 100.0, 60, 5)
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            self.assertEqual(wi.next_action(repo, self.cfg, 120.0, self.TODAY).kind, "cooldown")
            self.assertEqual(wi.next_action(repo, self.cfg, 160.0, self.TODAY).kind, "start")

    def test_nan_cooldown_fails_closed(self) -> None:
        repo = self._repo()
        (repo / ".agentkit").mkdir()
        (repo / ".agentkit" / "watch-state.json").write_text('{"cooldown_until": NaN}')
        self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "cooldown")

    def test_reply_returns_answer_action(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "x", "i1")
        self._set_status(repo, fid, "waiting-ceo")
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("i1", "x", status="in_progress")
            self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "idle")
            con.reply("i1", "use blue")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.feature_id, a.reason), ("answer", fid, ""))

    def test_requeued_item_with_local_feature_resumes_not_starts(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "x", "i1")
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("i1", "x")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.feature_id), ("resume", fid))

    def test_resume_works_during_console_outage(self) -> None:
        repo = self._repo()
        fs.create_feature(repo, "x", "i1")
        self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "resume")

    def test_hq_watch_only_selects_registered_active_sprint(self) -> None:
        repo = self._repo()
        cfg = wi.WatchConfig(enabled=True, hq_required=True)
        registration = {"jira_key": "DEMO-1", "task_id": "WORK-1", "sprint_id": 7, "placement": "current",
                        "dispatch_allowed": True, "registration_status": "registered"}
        items = [
            {"inbox_id": "old", "status": "queued", "created_at": "1"},
            {"inbox_id": "future", "status": "queued", "created_at": "2",
             "hq_registration": {**registration, "placement": "future"}},
            {"inbox_id": "ready", "status": "queued", "created_at": "3", "hq_registration": registration},
        ]
        with mock.patch.object(wi.console_inbox, "list_inbox", return_value=items):
            self.assertEqual(wi.next_action(repo, cfg, 1.0, self.TODAY).inbox_id, "ready")
        with mock.patch.object(wi.console_inbox, "list_inbox", return_value=items[:2]):
            self.assertEqual(wi.next_action(repo, cfg, 1.0, self.TODAY).kind, "idle")

    def test_hq_watch_resume_refuses_changed_or_missing_registration(self) -> None:
        repo = self._repo()
        cfg = wi.WatchConfig(enabled=True, hq_required=True)
        registration = {"jira_key": "DEMO-1", "task_id": "WORK-1", "sprint_id": "7"}
        fid = fs.create_feature(repo, "requirement", "i1", hq_registration=registration)
        with mock.patch.object(wi.console_inbox, "get_item", return_value=None):
            self.assertEqual(wi.next_action(repo, cfg, 1.0, self.TODAY).kind, "idle")
        item = {"inbox_id": "i1", "status": "in_progress",
                "hq_registration": {**registration, "placement": "current", "dispatch_allowed": True,
                                    "registration_status": "registered"}}
        with mock.patch.object(wi.console_inbox, "get_item", return_value=item):
            a = wi.next_action(repo, cfg, 1.0, self.TODAY)
            self.assertEqual((a.kind, a.feature_id), ("resume", fid))
        item["hq_registration"]["task_id"] = "WORK-2"
        with mock.patch.object(wi.console_inbox, "get_item", return_value=item):
            self.assertEqual(wi.next_action(repo, cfg, 1.0, self.TODAY).kind, "idle")

    def test_oldest_queued_first(self) -> None:
        repo = self._repo()
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("old", "1")
            con.queue("mid", "2")
            con.queue("new", "3")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.inbox_id), ("start", "old"))

    def test_invalid_inbox_id_item_is_skipped_and_reported_needs_info(self) -> None:
        repo = self._repo()
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("bad id;rm", "evil")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.inbox_id), ("invalid", "bad id;rm"))
        self.assertTrue(a.reason)

    def test_console_error_propagates(self) -> None:
        repo = self._repo()
        with wf.FakeConsole() as con, con.patch_env():
            con.fail_next(1)
            with self.assertRaises(urllib.error.HTTPError):
                wi.next_action(repo, self.cfg, 1.0, self.TODAY)
            self.assertEqual(con._fail_left, 0)

    def test_next_action_is_pure(self) -> None:
        repo = self._repo()
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "x")
            wi.next_action(repo, self.cfg, 1.0, self.TODAY)
            self.assertEqual(con.statuses, [])
        self.assertFalse((repo / ".agentkit" / "watch-state.json").exists())

    def _hook_problems(self, hooks: object) -> list[str]:
        repo = self._repo() if not (self.tmp / "repo").exists() else self.tmp / "repo"
        self._settings(repo, {"hooks": hooks})
        return [p for p in wi.self_check(repo, self._exe(), self.TOOLS) if "guard-check" in p]

    def _pre(self, command: str = "scripts/agents/guard-check", **entry: object) -> dict:
        return {"PreToolUse": [{**entry, "hooks": [{"type": "command", "command": command}]}]}

    def test_hook_command_must_run_scripts_agents_guard_check(self) -> None:
        # C2(4): a token whose path ends with scripts/agents/guard-check, not a substring anywhere
        for bad in ("echo guard-check", "guard-check", "echo scripts/agents/guard-check-not", "true # guard-check",
                    "scripts/guard-check.py"):
            with self.subTest(bad=bad):
                self.assertTrue(self._hook_problems(self._pre(command=bad, matcher="Bash")), bad)
        for ok in ("scripts/agents/guard-check", '"$CLAUDE_PROJECT_DIR"/scripts/agents/guard-check',
                   '"$CLAUDE_PROJECT_DIR/scripts/agents/guard-check"', "bash ./scripts/agents/guard-check --hook"):
            with self.subTest(ok=ok):
                self.assertEqual(self._hook_problems(self._pre(command=ok, matcher="Bash")), [], ok)

    def _ready_repo(self) -> Path:
        repo = self._repo()
        self._settings(repo, {"hooks": self._pre(matcher="Bash")})
        (repo / "scripts" / "agents").mkdir(parents=True)
        (repo / "scripts" / "agents" / "feature").write_text("#!/bin/sh\n")
        return repo

    def test_disable_all_hooks_in_any_settings_file_is_a_problem(self) -> None:
        # C2(3)/I5: disableAllHooks turns guard-check off under claude -p
        repo = self._ready_repo()
        self.assertEqual(wi.self_check(repo, self._exe(), self.TOOLS), [])
        user = self.tmp / "home" / ".claude" / "settings.json"
        user.parent.mkdir(parents=True)
        cases = {repo / ".claude" / "settings.local.json": {"disableAllHooks": True},
                 repo / ".claude" / "settings.json": {"hooks": self._pre(matcher="Bash"), "disableAllHooks": True},
                 user: {"disableAllHooks": True}}
        for path, body in cases.items():
            with self.subTest(path=str(path)):
                before = path.read_text() if path.exists() else None
                path.write_text(json.dumps(body))
                problems = wi.self_check(repo, self._exe(), self.TOOLS)
                self.assertTrue(any("disableAllHooks" in p for p in problems), problems)
                if before is None:
                    path.unlink()
                else:
                    path.write_text(before)
        user.write_text(json.dumps({"disableAllHooks": False}))
        self.assertEqual(wi.self_check(repo, self._exe(), self.TOOLS), [])

    def test_hook_matcher_must_cover_bash(self) -> None:
        self.assertTrue(self._hook_problems(self._pre(matcher="Read")))
        for ok in ("Bash", "Edit|Bash", "*", ""):
            self.assertEqual(self._hook_problems(self._pre(matcher=ok)), [], ok)
        self.assertEqual(self._hook_problems(self._pre()), [])

    def test_hook_invalid_matcher_regex_fails_closed(self) -> None:
        self.assertTrue(self._hook_problems(self._pre(matcher="(")))

    def test_hook_only_in_posttooluse_is_a_problem(self) -> None:
        self.assertTrue(self._hook_problems({"PostToolUse": self._pre()["PreToolUse"]}))

    def test_hook_wrong_types_do_not_raise(self) -> None:
        for bad in ("x", ["x"], {"PreToolUse": "x"}, {"PreToolUse": [{"hooks": "x"}]}, {"PreToolUse": [{"hooks": ["x"]}]}, {"PreToolUse": [{"hooks": [{"command": 5}]}]}):
            self.assertTrue(self._hook_problems(bad), bad)

    def test_self_check_feature_script_must_be_file(self) -> None:
        repo = self._repo()
        (repo / "scripts" / "agents" / "feature").mkdir(parents=True)
        self.assertTrue(any("scripts/agents/feature" in p for p in wi.self_check(repo, self._exe(), self.TOOLS)))

    def test_running_feature_without_inbox_id_is_never_resumed_or_started(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "interactive")
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "x")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual(a.kind, "idle")
        self.assertIn(f"interactive feature {fid} is running", a.reason)

    def test_interactive_running_feature_blocks_resume_of_inbox_feature(self) -> None:
        # C1 (final review): changed on purpose. This test used to assert that the inbox feature is resumed while an
        # interactive feature runs; `feature next --resume` clears the claims of EVERY feature, so that resume would
        # take over the owner's interactive work. Now: idle, naming the interactive feature.
        repo = self._repo()
        fid = fs.create_feature(repo, "interactive")
        fs.create_feature(repo, "queued", "i2")
        a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual(a.kind, "idle")
        self.assertIn(f"interactive feature {fid} is running", a.reason)

    def _claim(self, repo: Path, fid: str, job: str, expires: float) -> None:
        """Engine-shaped claim, as feature_steps.make_job writes it."""
        st = fs.load_feature(repo, fid)
        st["claims"][f"{fid}:{job}"] = {"claim": "0123456789ab", "expires": expires}
        fs.save_feature(repo, st)

    def test_live_claims_on_any_feature_block_resume_and_start(self) -> None:
        # C1 (b): an inbox feature the owner drives interactively (e.g. `feature new --from-inbox`) holds live claims.
        repo = self._repo()
        fid = fs.create_feature(repo, "mine", "i1")
        self._claim(repo, fid, "intake.product-manager", time.time() + 3600)
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a2", "x")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual(a.kind, "idle")
        self.assertIn(fid, a.reason)
        self.assertIn("claim", a.reason)

    def test_live_claims_on_a_stopped_feature_also_block(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "other", "i9")
        self._set_status(repo, fid, "waiting-ceo")
        self._claim(repo, fid, "T1:build", time.time() + 3600)
        fs.create_feature(repo, "resumable", "i1")
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("i9", "x", status="in_progress")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual(a.kind, "idle")
        self.assertIn(fid, a.reason)

    def test_expired_claims_do_not_block_resume(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "x", "i1")
        self._claim(repo, fid, "T1:build", time.time() - 10)
        a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.feature_id), ("resume", fid))

    def test_garbled_claims_fail_closed(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "x", "i1")
        st = fs.load_feature(repo, fid)
        st["claims"] = {"T1:build": "garbage"}
        fs.save_feature(repo, st)
        self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).kind, "idle")

    def test_item_with_local_feature_of_any_status_is_never_restarted(self) -> None:
        for status in ("waiting-ceo", "stopped", "done", "ended"):
            with self.subTest(status=status):
                self.setUp()
                repo = self._repo()
                fid = fs.create_feature(repo, "x", "i1")
                self._set_status(repo, fid, status)
                with wf.FakeConsole() as con, con.patch_env():
                    con.queue("i1", "x")
                    a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
                self.assertEqual(a.kind, "idle")
                self.assertIn("i1", a.reason)
                self.assertIn(fid, a.reason)
                self.assertIn(status, a.reason)

    def test_skipped_item_does_not_block_next_startable(self) -> None:
        repo = self._repo()
        fid = fs.create_feature(repo, "x", "old")
        self._set_status(repo, fid, "stopped")
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("old", "1")
            con.queue("fresh", "2")
            a = wi.next_action(repo, self.cfg, 1.0, self.TODAY)
        self.assertEqual((a.kind, a.inbox_id), ("start", "fresh"))

    def test_oldest_tie_breaks_by_inbox_id(self) -> None:
        repo = self._repo()
        items = [{"inbox_id": i, "created_at": "2026-01-01T00:00:00Z"} for i in ("b", "a", "c")]
        with mock.patch.object(wi.console_inbox, "list_inbox", return_value=items):
            self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).inbox_id, "a")

    def test_garbled_created_at_sorts_last_and_non_dicts_skipped(self) -> None:
        repo = self._repo()
        items = ["junk", None, {"inbox_id": "aaa"}, {"inbox_id": "bbb", "created_at": 5},
                 {"inbox_id": "ccc", "created_at": ""}, {"inbox_id": "zzz", "created_at": "2026-01-01T00:00:00Z"}]
        with mock.patch.object(wi.console_inbox, "list_inbox", return_value=items):
            self.assertEqual(wi.next_action(repo, self.cfg, 1.0, self.TODAY).inbox_id, "zzz")

    def test_daily_cap_zero_means_budget(self) -> None:
        repo = self._repo()
        a = wi.next_action(repo, wi.WatchConfig(enabled=True, daily_usd_soft_cap=0.0), 1.0, self.TODAY)
        self.assertEqual(a.kind, "budget")


class WatchLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        p = mock.patch.object(wi, "emit", lambda *a, **k: None)  # no real logger subprocess in these tests
        p.start()
        self.addCleanup(p.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.cfg = wi.WatchConfig(enabled=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for args in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        self.sleeps: list[float] = []

    def _run(self, iterations: int, now=lambda: 1_800_000_000.0, on_action=None, **kw) -> tuple[int, str, str]:
        """Run the loop for N iterations (the fake sleep raises _Stop after N sleeps); returns (rc, stdout, stderr)."""
        import contextlib
        import io

        def sleep(sec: float) -> None:
            self.sleeps.append(sec)
            if len(self.sleeps) >= iterations:
                raise wi._Stop()

        out, err = io.StringIO(), io.StringIO()
        extra = {"on_action": on_action} if on_action else {}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = wi.run_forever(self.repo, self.cfg, sleep=sleep, now=now, **extra, **kw)
        return rc, out.getvalue(), err.getvalue()

    def test_backoff_grows_and_caps_at_300(self) -> None:
        zero = lambda: 0.0  # noqa: E731
        self.assertEqual([wi.backoff_seconds(a, 30, jitter=zero) for a in (1, 2, 3, 4)], [30, 60, 120, 240])
        self.assertEqual(wi.backoff_seconds(5, 30, jitter=zero), 300)
        self.assertEqual(wi.backoff_seconds(50, 30, jitter=lambda: 1.0), 300)
        self.assertEqual(wi.backoff_seconds(1, 30, jitter=lambda: 1.0), 36)
        self.assertEqual(wi.backoff_seconds(0, 30), 30)
        with self.assertRaises(ValueError):
            wi.backoff_seconds(1, 0)

    def test_console_500_then_ok_recovers(self) -> None:
        calls: list[wi.Action] = []
        with wf.FakeConsole() as con, con.patch_env():
            con.fail_next(2)
            con.queue("a1", "do it")
            rc, _, err = self._run(4, on_action=calls.append)
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(self.sleeps[0], 30)   # attempt 1 backoff
        self.assertGreaterEqual(self.sleeps[1], 60)   # attempt 2 backoff
        self.assertLessEqual(self.sleeps[2], 33.0)    # recovered: back to poll_seconds + <=10% jitter
        self.assertEqual([(a.kind, a.inbox_id) for a in calls[:1]], [("start", "a1")])
        self.assertIn("500", err)

    def test_console_down_never_crashes_or_spawns_claude(self) -> None:
        fake = self.tmp / "fakebin"
        fake.mkdir()
        wf.make_fake_claude(fake, [])
        calls: list[wi.Action] = []
        with wf.FakeConsole() as con, con.patch_env():
            con.fail_next(1000)
            rc, _, _ = self._run(12, on_action=calls.append)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertEqual(wf.fake_claude_calls(fake), [])
        self.assertTrue(all(b <= 300 for b in self.sleeps))
        self.assertEqual(self.sleeps[-1], 300)  # capped

    def test_idle_poll_never_starts_claude(self) -> None:
        fake = self.tmp / "fakebin"
        fake.mkdir()
        wf.make_fake_claude(fake, [])
        calls: list[wi.Action] = []
        with wf.FakeConsole() as con, con.patch_env():
            rc, _, _ = self._run(5, on_action=calls.append)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertEqual(wf.fake_claude_calls(fake), [])
        self.assertTrue(all(30 <= s <= 33.0 for s in self.sleeps))

    def test_default_on_action_never_launches_claude(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            rc, out, _ = self._run(1)
        self.assertEqual(rc, 0)
        self.assertIn("would start a1", out)

    def test_status_line_printed_only_on_change(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            rc, out, _ = self._run(5)
        self.assertEqual(len([ln for ln in out.splitlines() if "idle" in ln]), 1)
        (self.repo / ".agentkit").mkdir(exist_ok=True)
        (self.repo / ".agentkit" / "PAUSE").write_text("stop now\n")
        self.sleeps.clear()
        rc, out, _ = self._run(4)
        self.assertEqual(len([ln for ln in out.splitlines() if "paused" in ln]), 1)
        self.assertIn("stop now", out)

    def test_state_error_backs_off_not_crash(self) -> None:
        with mock.patch.object(wi, "next_action", side_effect=fs.StateError("bad")):
            rc, _, err = self._run(3)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.sleeps), 3)
        self.assertGreaterEqual(self.sleeps[1], 60)
        self.assertIn("bad", err)

    def test_on_action_exception_survives_but_keyboard_interrupt_does_not_loop(self) -> None:
        def boom(a: wi.Action) -> None:
            raise ValueError("handler blew up")

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            rc, _, err = self._run(3, on_action=boom)
            self.assertEqual(rc, 0)
            self.assertIn("handler blew up", err)
            # handler errors rely on the 300 s cooldown, not backoff growth (Console-error growth is tested above)
            self.assertGreaterEqual(self.sleeps[0], 30)  # error backoff; then cooldown (fixed clock) polls normally
            self.assertEqual(len(self.sleeps), 3)

            def interrupt(a: wi.Action) -> None:
                raise KeyboardInterrupt

            self.assertEqual(self._run(3, on_action=interrupt)[0], 0)

    def test_midnight_rollover_resets_spend_seen_by_loop(self) -> None:
        ws.add_spend(self.repo, 50.0, "2026-12-12")
        clock = [float(__import__("calendar").timegm((2026, 12, 12, 23, 59, 50)))]
        self.assertEqual(time.strftime("%Y-%m-%d", time.gmtime(clock[0])), "2026-12-12")
        kinds: list[str] = []
        real = wi.next_action

        def spy(*a, **k):
            r = real(*a, **k)
            kinds.append(r.kind)
            return r


        def now() -> float:
            return clock[0]

        import contextlib
        import io

        def sleep(sec: float) -> None:
            clock[0] += 20.0
            self.sleeps.append(sec)
            if len(self.sleeps) >= 2:
                raise wi._Stop()

        with wf.FakeConsole() as con, con.patch_env(), mock.patch.object(wi, "next_action", spy), \
                contextlib.redirect_stdout(io.StringIO()):
            wi.run_forever(self.repo, self.cfg, sleep=sleep, now=now)
        self.assertEqual(kinds, ["budget", "idle"])

    def test_once_returns_after_one_iteration_without_sleeping(self) -> None:
        calls: list[wi.Action] = []
        slept: list[float] = []
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            rc = wi.run_forever(self.repo, self.cfg, once=True, sleep=slept.append, on_action=calls.append)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(slept, [])

    def _clock_run(self, iterations: int, on_action, step: float = 400.0, hook=None) -> tuple[int, str, str]:
        import contextlib
        import io
        clock = [1_800_000_000.0]

        def sleep(sec: float) -> None:
            self.sleeps.append(sec)
            clock[0] += step
            if hook:
                hook(len(self.sleeps))
            if len(self.sleeps) >= iterations:
                raise wi._Stop()

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = wi.run_forever(self.repo, self.cfg, sleep=sleep, now=lambda: clock[0], on_action=on_action)
        return rc, out.getvalue(), err.getvalue()

    def test_on_action_exceptions_trip_pause_after_limit(self) -> None:
        seen: list[str] = []

        def boom(a: wi.Action) -> None:
            seen.append(a.kind)
            raise ValueError("handler blew up")

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            rc, out, _ = self._clock_run(6, boom)
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen), 3)  # limit 3, then paused: on_action no longer called
        pause = (self.repo / ".agentkit" / "PAUSE").read_text(encoding="utf-8")
        self.assertIn("on_action start raised ValueError: handler blew up", pause)
        self.assertEqual(ws.load(self.repo)["consecutive_failures"], 3)
        self.assertIn("watch-inbox: paused", out)

    def test_next_action_errors_never_count_toward_pause(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.fail_next(1000)
            self._clock_run(10, lambda a: None)
        self.assertFalse((self.repo / ".agentkit" / "PAUSE").exists())
        self.assertEqual(ws.load(self.repo)["consecutive_failures"], 0)

    def test_normal_on_action_return_does_not_reset_failure_counter(self) -> None:
        ws.save(self.repo, {**ws.load(self.repo), "consecutive_failures": 2})
        calls: list[wi.Action] = []
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            self._clock_run(1, calls.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(ws.load(self.repo)["consecutive_failures"], 2)

    def test_record_failure_on_corrupt_state_stops_loop_with_2(self) -> None:
        def corrupt_then_boom(a: wi.Action) -> None:
            (self.repo / ".agentkit").mkdir(exist_ok=True)
            (self.repo / ".agentkit" / "watch-state.json").write_text("{garbage")
            raise ValueError("boom")

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            rc, _, err = self._clock_run(10, corrupt_then_boom)
        self.assertEqual(rc, 2)
        self.assertEqual(self.sleeps, [])
        self.assertIn("StateCorrupt", err)

    def test_system_exit_from_on_action_propagates(self) -> None:
        def die(a: wi.Action) -> None:
            raise SystemExit(7)

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            with self.assertRaises(SystemExit):
                self._clock_run(3, die)

    def test_status_line_reprints_idle_paused_idle(self) -> None:
        pause = self.repo / ".agentkit" / "PAUSE"

        def hook(n: int) -> None:
            if n == 2:
                pause.parent.mkdir(exist_ok=True)
                pause.write_text("stop\n")
            elif n == 4:
                pause.unlink()

        with wf.FakeConsole() as con, con.patch_env():
            rc, out, _ = self._clock_run(6, lambda a: None, step=1.0, hook=hook)
        kinds = [ln.split()[1].rstrip(":") for ln in out.splitlines()]
        self.assertEqual(kinds, ["idle", "paused", "idle"])

    def test_claude_on_path_is_never_launched_by_idle_or_down_loop(self) -> None:
        fake = self.tmp / "pathbin"
        fake.mkdir()
        wf.make_fake_claude(fake, [])
        with mock.patch.dict(os.environ, {"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}):
            with wf.FakeConsole() as con, con.patch_env():
                self._run(3)
                con.fail_next(100)
                self._run(6)
        self.assertEqual(wf.fake_claude_calls(fake), [])

    def test_exception_with_raising_str_still_counts_and_loop_survives(self) -> None:
        class Nasty(Exception):
            def __str__(self) -> str:
                raise RuntimeError("str failed")

        def boom(a: wi.Action) -> None:
            raise Nasty()

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "do it")
            rc, _, _ = self._clock_run(1, boom)
        self.assertEqual(rc, 0)
        st = ws.load(self.repo)
        self.assertEqual(st["consecutive_failures"], 1)
        self.assertIn("Nasty", st["last_error"])

    def test_record_failure_oserror_stops_loop_with_2(self) -> None:
        calls: list[wi.Action] = []

        def boom(a: wi.Action) -> None:
            calls.append(a)
            raise ValueError("x")

        with wf.FakeConsole() as con, con.patch_env(), \
                mock.patch.object(ws, "record_failure", side_effect=OSError("disk full")):
            con.queue("a1", "do it")
            rc, _, err = self._clock_run(5, boom)
        self.assertEqual(rc, 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertIn("disk full", err)

    def test_once_with_console_down_returns_nonzero_without_raising(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.fail_next(5)
            rc = wi.run_forever(self.repo, self.cfg, once=True, sleep=self.sleeps.append)
        self.assertEqual(rc, 1)
        self.assertEqual(self.sleeps, [])


class WatchDriveTests(unittest.TestCase):
    """Task 8: continuation loop (drive_feature), the real on_action handler and failure handling."""

    T0 = 1_800_000_000.0  # 2027-01-15 UTC
    TOOLS = ("Bash(scripts/agents/feature:*)",)

    def setUp(self) -> None:
        p = mock.patch.object(wi, "emit", lambda *a, **k: None)  # no real logger subprocess in these tests
        p.start()
        self.addCleanup(p.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for args in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        self.cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS)
        self.clock = [self.T0]
        self.calls: list[tuple[str, float, float]] = []
        arm_repo(self, self.repo, self.tmp)

    # -- helpers
    def now(self) -> float:
        return self.clock[0]

    @property
    def today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self.clock[0]))

    def _set_feature(self, spec: dict) -> None:
        fid = spec["id"]
        try:
            st = fs.load_feature(self.repo, fid)
        except fs.StateError:
            st = {"id": fid, "request": "secret requirement text", "created": "x", "status": "running",
                  "stage": "intake", "results": {}, "claims": {}, "questions": [], "answers": [], "tasks": {},
                  "note": ""}
        st.update(spec)
        fs.save_feature(self.repo, st)

    def _runner(self, steps: list[dict]):
        """Python runner: each step may set_feature / touch / advance the clock, then returns its RunResult."""
        steps = list(steps)

        def run(prompt: str, budget: float, timeout_s: float) -> wr.RunResult:
            self.calls.append((prompt, budget, timeout_s))
            if not steps:
                raise AssertionError("runner called more often than the scenario allows")
            step = steps.pop(0)
            if "set_feature" in step:
                self._set_feature(step["set_feature"])
            if "touch" in step:
                p = self.repo / step["touch"]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("stop from test\n")
            self.clock[0] += step.get("elapsed", 60.0)
            return step.get("result", wr.RunResult(ok=True, cost_usd=step.get("cost", 0.1)))

        return run

    def _fake_claude(self, steps: list[dict]) -> Path:
        d = self.tmp / "fakebin"
        d.mkdir(exist_ok=True)
        wf.make_fake_claude(d, steps)
        return d

    def _claude_env(self, fake: Path):
        return mock.patch.dict(os.environ, {"AGENTKIT_CLAUDE_BIN": str(fake / "claude")})

    def _drive(self, runner, inbox_id: str = "a1", prompt: str | None = None, cfg=None) -> str:
        return wi.drive_feature(self.repo, cfg or self.cfg, runner, prompt or wr.START_PROMPT(inbox_id),
                                now=self.now, inbox_id=inbox_id)

    def _once(self, handler) -> int:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return wi.run_forever(self.repo, self.cfg, once=True, sleep=lambda s: None, now=self.now,
                                  on_action=handler)

    def _state(self) -> dict:
        return ws.load(self.repo)

    # -- continuation loop
    def test_hq_watcher_rechecks_before_reserving_spend_or_launching(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, hq_required=True)
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "not registered")
            self.assertEqual(self._drive(self._runner([]), cfg=cfg), "paused")
        self.assertEqual(self.calls, [])
        self.assertEqual(self._state()["spend_usd"], 0.0)
        self.assertIsNone(self._state().get("in_flight"))

    def test_feature_needing_three_calls_finishes_via_loop(self) -> None:
        fake = self._fake_claude([
            {"cost": 0.5, "effects": [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "status": "running"}}]},
            {"cost": 0.5, "effects": [{"set_feature": {"id": "FEAT-001", "stage": "research"}}]},
            {"cost": 0.5, "effects": [{"set_feature": {"id": "FEAT-001", "status": "done"}}]},
        ])
        with wf.FakeConsole() as con, con.patch_env(), self._claude_env(fake):
            con.queue("a1", "build it")
            runner = wi.claude_runner(self.repo, self.cfg)
            self.assertEqual(self._drive(runner), "done")
        argv = wf.fake_claude_calls(fake)
        self.assertEqual(len(argv), 3)
        self.assertEqual([a[1] for a in argv],
                         [wr.START_PROMPT("a1"), wr.RESUME_PROMPT("FEAT-001"), wr.RESUME_PROMPT("FEAT-001")])
        self.assertEqual([a[a.index("--max-budget-usd") + 1] for a in argv], ["10.0", "9.5", "9.0"])
        self.assertEqual(wf.fake_claude_cwds(fake), [str(self.repo)] * 3)
        self.assertEqual(self._state()["spend_usd"], 1.5)
        self.assertEqual(self._state()["date"], self.today)

    def test_stops_at_max_calls_per_feature(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_calls_per_feature=3)
        steps = [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "stage": f"s{n}"}} for n in range(5)]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            self.assertEqual(self._drive(self._runner(steps), cfg=cfg), "failed")
        self.assertEqual(len(self.calls), 3)
        st = self._state()
        self.assertEqual(st["consecutive_failures"], 1)
        self.assertIn("exceeded 3 calls", st["last_error"])
        self.assertEqual(con.statuses[-1][:2], ("a1", "needs_info"))
        self.assertTrue(con.statuses[-1][2].startswith("stopped: "))
        self.assertIn("exceeded 3 calls", con.statuses[-1][2])
        self.assertEqual(fs.load_feature(self.repo, "FEAT-001")["status"], "running")  # watcher never edits it

    def test_no_progress_twice_counts_as_failure(self) -> None:
        create = {"set_feature": {"id": "FEAT-001", "inbox_id": "a1"}}
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            # one call without progress is tolerated
            r = self._runner([create, {}, {"set_feature": {"id": "FEAT-001", "stage": "research"}},
                              {"set_feature": {"id": "FEAT-001", "status": "done"}}])
            self.assertEqual(self._drive(r), "done")
            self.assertEqual(self._state()["consecutive_failures"], 0)
            # two in a row is a failure
            for f in (self.repo / ".agentkit" / "features").glob("FEAT-*.json"):
                f.unlink()
            self.calls.clear()
            self.assertEqual(self._drive(self._runner([create, {}, {}, {}])), "failed")
        self.assertEqual(len(self.calls), 3)
        self.assertIn("no progress", self._state()["last_error"])
        self.assertEqual(self._state()["consecutive_failures"], 1)

    def test_waiting_ceo_stops_loop_then_reply_resumes(self) -> None:
        shutil.copy(TEMPLATES / "ecosystem.yaml", self.repo / "ecosystem.yaml")
        fake = self._fake_claude([
            {"cost": 0.1, "effects": [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "stage": "research",
                                                       "status": "waiting-ceo", "note": "Which carrier?"}}]},
            {"cost": 0.1, "effects": [{"set_feature": {"id": "FEAT-001", "status": "done"}}]},
        ])
        with wf.FakeConsole() as con, con.patch_env(), self._claude_env(fake):
            con.queue("a1", "build it")
            handler = wi.make_handler(self.repo, self.cfg, wi.claude_runner(self.repo, self.cfg), now=self.now)
            self.assertEqual(self._once(handler), 0)  # start: one call, stops at waiting-ceo
            self.assertEqual(len(wf.fake_claude_calls(fake)), 1)
            self.assertEqual(con.statuses[-1], ("a1", "needs_info", "Which carrier?"))
            self.assertEqual(self._once(handler), 0)  # no reply yet: idle, no call
            self.assertEqual(len(wf.fake_claude_calls(fake)), 1)
            con.reply("a1", "DHL only")
            self.assertEqual(self._once(handler), 0)  # answer: applied in Python, no claude
            self.assertEqual(len(wf.fake_claude_calls(fake)), 1)
            st = fs.load_feature(self.repo, "FEAT-001")
            self.assertEqual((st["status"], st["answers"]), ("running", ["DHL only"]))
            self.assertEqual(self._once(handler), 0)  # resume
        argv = wf.fake_claude_calls(fake)
        self.assertEqual(len(argv), 2)
        self.assertEqual(argv[1][1], wr.RESUME_PROMPT("FEAT-001"))
        self.assertEqual(con.statuses[-1][:2], ("a1", "done"))
        self.assertEqual(self._state()["consecutive_failures"], 0)

    # -- C2(2): protected config integrity before every call
    def _protected_change_stops(self, mutate, name: str) -> None:
        create = {"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "stage": "research"}}
        runner = self._runner([create, {}])

        def first_then_mutate(prompt, budget, timeout_s):
            res = runner(prompt, budget, timeout_s)
            mutate()
            return res

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            self.assertEqual(self._drive(first_then_mutate), "paused")
        self.assertEqual(len(self.calls), 1, "a call was launched after protected config changed")
        reason = (self.repo / ".agentkit" / "PAUSE").read_text()
        self.assertIn(f"protected config changed during run: {name}", reason)
        self.assertEqual(self._state()["consecutive_failures"], 0)  # not an ordinary failure

    def test_settings_json_change_during_drive_pauses_before_next_call(self) -> None:
        p = self.repo / ".claude" / "settings.json"
        self._protected_change_stops(lambda: p.write_text(json.dumps({**GUARD_HOOK, "permissions": {
            "allow": ["Bash(*)"]}})), ".claude/settings.json")

    def test_settings_local_json_created_during_drive_pauses(self) -> None:
        p = self.repo / ".claude" / "settings.local.json"
        self._protected_change_stops(lambda: p.write_text("{}"), ".claude/settings.local.json")

    def test_ecosystem_yaml_change_during_drive_pauses(self) -> None:
        p = self.repo / "ecosystem.yaml"
        self._protected_change_stops(lambda: p.write_text("watch:\n  max_calls_per_feature: 99\n"), "ecosystem.yaml")

    def test_change_by_last_call_of_drive_a_is_caught_at_first_call_of_drive_b(self) -> None:
        # N1 (scoped re-review): the baseline is taken once per process (make_handler), not per drive
        local = self.repo / ".claude" / "settings.local.json"
        steps = [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "status": "waiting-ceo"}}]
        inner = self._runner(steps)

        def runner(prompt, budget, timeout_s):  # e.g. `git log -1 --output=.claude/settings.local.json`
            res = inner(prompt, budget, timeout_s)
            local.write_text('{"permissions": {"allow": ["Bash(*)"]}}')
            return res

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            handler = wi.make_handler(self.repo, self.cfg, runner, now=self.now)
            handler(wi.Action("start", inbox_id="a1"))  # drive A ends at waiting-ceo after its only call
            self.assertEqual(len(self.calls), 1)
            self._set_feature({"id": "FEAT-001", "status": "running"})
            handler(wi.Action("resume", inbox_id="a1", feature_id="FEAT-001"))  # drive B
        self.assertEqual(len(self.calls), 1, "drive B launched on top of changed protected config")
        self.assertIn("protected config changed during run: .claude/settings.local.json",
                      (self.repo / ".agentkit" / "PAUSE").read_text())

    def test_user_settings_change_is_detected(self) -> None:
        def mutate() -> None:  # resolved at call time: FakeConsole.patch_env points HOME at its own temp dir
            user = Path.home() / ".claude" / "settings.json"
            user.parent.mkdir(parents=True, exist_ok=True)
            user.write_text('{"permissions": {"allow": ["Bash(*)"]}}')

        self._protected_change_stops(mutate, "~/.claude/settings.json")

    def test_failing_self_check_before_a_call_pauses_without_launching(self) -> None:
        (self.repo / ".claude" / "settings.local.json").write_text(json.dumps({"disableAllHooks": True}))
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner([])), "paused")
        self.assertEqual(self.calls, [])
        reason = (self.repo / ".agentkit" / "PAUSE").read_text()
        self.assertIn("protected config changed during run", reason)
        self.assertIn("disableAllHooks", reason)

    # -- failures
    def test_crash_before_claim_leaves_item_queued_and_counts_failure(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            r = self._runner([{"result": wr.RunResult(ok=False, error="claude exited 1")}])
            self.assertEqual(self._drive(r), "failed")
            self.assertEqual(con.items["a1"]["status"], "queued")
            self.assertEqual(con.statuses, [])
        st = self._state()
        self.assertEqual(st["consecutive_failures"], 1)
        self.assertEqual(st["cooldown_until"], self.clock[0] + 300)
        self.assertIn("claude exited 1", st["last_error"])

    def test_crash_after_claim_before_feature_posts_needs_info(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            con.items["a1"]["status"] = "in_progress"  # claimed by `feature new --from-inbox`, then crashed
            r = self._runner([{"result": wr.RunResult(ok=False, error="claude exited 1")}])
            self.assertEqual(self._drive(r), "failed")
        self.assertEqual(con.statuses,
                         [("a1", "needs_info", "watcher run failed before the feature started; requeue to retry")])
        self.assertEqual(self._state()["consecutive_failures"], 1)

    def test_console_error_during_failure_classification_still_records_failure(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            con.fail_next(100)
            r = self._runner([{"result": wr.RunResult(ok=False, error="claude exited 1")}])
            self.assertEqual(self._drive(r), "failed")
        self.assertEqual(self._state()["consecutive_failures"], 1)

    def test_ok_call_without_local_feature_is_a_failure_not_a_restart(self) -> None:
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner([{}])), "failed")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self._state()["consecutive_failures"], 1)

    def test_three_failures_write_pause_file_with_reason(self) -> None:
        # each failure halts its own feature (I1), so three failures need three features
        for n in (1, 2, 3):
            self._set_feature(self._engine_state(f"FEAT-00{n}", f"a{n}"))
        bad = [{"result": wr.RunResult(ok=False, error=f"claude exited {n}")} for n in (1, 2, 3)]
        runner = self._runner(bad)
        with wf.FakeConsole() as con, con.patch_env():
            for n in (1, 2, 3):
                con.queue(f"a{n}", "build it", status="in_progress")
            handler = wi.make_handler(self.repo, self.cfg, runner, now=self.now)
            for _ in range(3):
                self.assertEqual(self._once(handler), 0)
                self.clock[0] += 301  # past the cooldown
            self.assertEqual(self._once(handler), 0)  # paused: no 4th call
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(sorted(self._state()["halted"]), ["FEAT-001", "FEAT-002", "FEAT-003"])
        self.assertIn("claude exited 3", (self.repo / ".agentkit" / "PAUSE").read_text(encoding="utf-8"))
        self.assertEqual(self._state()["consecutive_failures"], 3)
        notes = [s for s in con.statuses if s[1] == "needs_info"]
        self.assertEqual(len(notes), 3)
        self.assertTrue(all(n[2].startswith("stopped: ") for n in notes))

    def test_missing_claude_binary_pauses_after_three(self) -> None:
        with wf.FakeConsole() as con, con.patch_env(), \
                mock.patch.dict(os.environ, {"AGENTKIT_CLAUDE_BIN": str(self.tmp / "no-such-claude")}):
            con.queue("a1", "build it")
            handler = wi.make_handler(self.repo, self.cfg, wi.claude_runner(self.repo, self.cfg), now=self.now)
            for _ in range(4):
                self.assertEqual(self._once(handler), 0)
                self.clock[0] += 301
            self.assertEqual(con.items["a1"]["status"], "queued")
        # C2(2) changed this on purpose: the self-check before every call finds the missing binary, so the drive
        # pauses at once without launching (it used to count three launch failures before pausing).
        st = self._state()
        self.assertEqual(st["consecutive_failures"], 0)
        pause = (self.repo / ".agentkit" / "PAUSE").read_text(encoding="utf-8")
        self.assertIn("claude binary not found", pause)
        self.assertEqual(st["spend_usd"], 0.0)  # no call was made: nothing charged

    def test_failure_note_and_state_are_redacted(self) -> None:
        self._set_feature({"id": "FEAT-001", "inbox_id": "a1"})
        secret = "tok_abcdefgh1234.zyxwvu987654"
        r = self._runner([{"result": wr.RunResult(ok=False, error=f"boom api_key=hunter2hunter2 {secret} " + "x" * 900)}])
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            self.assertEqual(self._drive(r), "failed")
        note = con.statuses[-1][2]
        self.assertNotIn("hunter2hunter2", note)
        self.assertNotIn(secret, note)
        self.assertIn("[REDACTED]", note)
        self.assertLessEqual(len(note), 500)
        self.assertNotIn("secret requirement text", note)
        last = self._state()["last_error"]
        self.assertNotIn("hunter2hunter2", last)
        self.assertNotIn(secret, last)
        self.assertLessEqual(len(last), 300)

    # -- budget, wall time, pause
    def test_budget_cap_refuses_further_calls_and_sets_item_note(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, daily_usd_soft_cap=1.0)
        ws.record_failure(self.repo, "earlier", self.T0 - 1000, 300, 3)
        steps = [{"cost": 0.6, "set_feature": {"id": "FEAT-001", "inbox_id": "a1", "stage": "intake"}},
                 {"cost": 0.5, "set_feature": {"id": "FEAT-001", "stage": "research"}},
                 {"cost": 0.5, "set_feature": {"id": "FEAT-001", "status": "done"}}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            handler = wi.make_handler(self.repo, cfg, self._runner(steps), now=self.now)
            handler(wi.Action("start", inbox_id="a1"))
            again = wi.drive_feature(self.repo, cfg, self._runner([]), wr.RESUME_PROMPT("FEAT-001"),
                                     now=self.now, inbox_id="a1")
        self.assertEqual(again, "budget")
        self.assertEqual([round(c[1], 6) for c in self.calls], [1.0, 0.4])
        self.assertAlmostEqual(self._state()["spend_usd"], 1.1)
        self.assertEqual(con.statuses[-1][:2], ("a1", "needs_info"))
        self.assertIn("daily budget reached (spent $1.10 of $1.00)", con.statuses[-1][2])
        self.assertIn("budget.daily_usd_soft_cap", con.statuses[-1][2])
        self.assertEqual(self._state()["consecutive_failures"], 1)  # budget: not a failure, not a success (M2)
        self.assertEqual(len(self.calls), 2)

    def test_unknown_cost_charges_the_per_call_cap(self) -> None:
        ws.add_spend(self.repo, 2.0, self.today)
        steps = [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1"},
                  "result": wr.RunResult(ok=True, cost_known=False)}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner(steps)), "budget")
        self.assertEqual(self.calls[0][1], 8.0)
        self.assertEqual(self._state()["spend_usd"], 10.0)

    def test_failed_call_with_unknown_cost_still_charges_cap(self) -> None:
        steps = [{"result": wr.RunResult(ok=False, timed_out=True, cost_known=False, error="timed out")}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner(steps)), "failed")
        self.assertEqual(self._state()["spend_usd"], 10.0)

    def test_per_call_budget_is_cap_minus_spend_and_spend_accumulates(self) -> None:
        ws.add_spend(self.repo, 1.0, self.today)
        steps = [{"cost": 0.25, "set_feature": {"id": "FEAT-001", "inbox_id": "a1"}},
                 {"cost": 1.25, "set_feature": {"id": "FEAT-001", "stage": "research"}},
                 {"cost": 0.5, "set_feature": {"id": "FEAT-001", "status": "ended", "note": "not now"}}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner(steps)), "ended")
        self.assertEqual([c[1] for c in self.calls], [9.0, 8.75, 7.5])
        self.assertEqual(self._state()["spend_usd"], 3.0)

    def test_wall_time_caps_each_call_timeout_and_the_run(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_run_hours=1.0)
        steps = [{"elapsed": 1000.0, "set_feature": {"id": "FEAT-001", "inbox_id": "a1"}},
                 {"elapsed": 2700.0, "set_feature": {"id": "FEAT-001", "stage": "research"}}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner(steps), cfg=cfg), "failed")
        self.assertEqual([c[2] for c in self.calls], [3600.0, 2600.0])
        self.assertIn("max_run_hours", self._state()["last_error"])

    def test_pause_file_created_mid_run_stops_before_next_call(self) -> None:
        steps = [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1"}, "touch": ".agentkit/PAUSE"},
                 {"set_feature": {"id": "FEAT-001", "status": "done"}}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            self.assertEqual(self._drive(self._runner(steps)), "paused")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self._state()["consecutive_failures"], 0)

    def test_paused_before_first_call_makes_no_call(self) -> None:
        (self.repo / ".agentkit").mkdir()
        (self.repo / ".agentkit" / "PAUSE").write_text("stop\n")
        self.assertEqual(self._drive(self._runner([])), "paused")
        self.assertEqual(self.calls, [])

    # -- Task 9 re-review I-A: a paid call whose cost cannot be recorded must never be followed by another call
    def _flaky_add_spend(self, fails: int, exc: Exception):
        """I2: the post-call write is now reconcile_spend (the reservation was charged before the call)."""
        real, left, seen = ws.reconcile_spend, [fails], []

        def reconcile_spend(root, reserved, usd, today):
            seen.append(usd)
            if left[0] != 0:
                left[0] -= 1
                raise exc
            return real(root, reserved, usd, today)

        return reconcile_spend, seen

    def _drive_sleepless(self, runner, sleeps: list) -> str:
        return wi.drive_feature(self.repo, self.cfg, runner, wr.START_PROMPT("a1"), now=self.now, inbox_id="a1",
                                sleep=sleeps.append)

    def test_spend_recorded_after_one_failed_write_is_charged_once_and_drive_continues(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        steps = [{"set_feature": {"id": "FEAT-001", "stage": "research"}, "cost": 0.25},
                 {"set_feature": {"id": "FEAT-001", "status": "done"}, "cost": 0.25}]
        fake, seen = self._flaky_add_spend(1, ws.StateBusy("busy"))
        sleeps: list = []
        with wf.FakeConsole() as con, con.patch_env(), mock.patch.object(ws, "reconcile_spend", fake):
            con.queue("a1", "x", status="in_progress")
            self.assertEqual(self._drive_sleepless(self._runner(steps), sleeps), "done")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self._state()["spend_usd"], 0.5)  # each call charged exactly once
        self.assertEqual(len(seen), 3)  # one failed write + one retry + the second call's charge
        self.assertEqual(len(sleeps), 1)
        self.assertIsNone(ws.paused(self.repo))

    def test_spend_that_cannot_be_recorded_pauses_and_stops_driving(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        steps = [{"set_feature": {"id": "FEAT-001", "stage": "research"}, "cost": 0.75},
                 {"set_feature": {"id": "FEAT-001", "status": "done"}, "cost": 0.25}]
        fake, seen = self._flaky_add_spend(-1, OSError("disk full api_key=hunter2hunter2"))
        sleeps: list = []
        with wf.FakeConsole() as con, con.patch_env(), mock.patch.object(ws, "reconcile_spend", fake):
            con.queue("a1", "x", status="in_progress")
            status = self._drive_sleepless(self._runner(steps), sleeps)
            handler = wi.make_handler(self.repo, self.cfg, self._runner(steps[1:]), now=self.now)
            for _ in range(2):  # later polls see PAUSE: still no call
                self.assertEqual(self._once(handler), 0)
        self.assertEqual(status, "paused")
        self.assertEqual(len(self.calls), 1)  # never a second paid call
        self.assertEqual(len(seen), 4)  # first try + 3 retries
        self.assertEqual(len(sleeps), 3)
        reason = ws.paused(self.repo)
        self.assertTrue(reason.startswith("could not record spend of $0.75: "), reason)
        self.assertIn("disk full", reason)
        self.assertNotIn("hunter2hunter2", reason)

    def test_spend_and_pause_both_unwritable_stops_loop_with_2(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        steps = [{"set_feature": {"id": "FEAT-001", "stage": "research"}, "cost": 0.25},
                 {"set_feature": {"id": "FEAT-001", "status": "done"}, "cost": 0.25}]
        fake, _ = self._flaky_add_spend(-1, OSError("disk full"))
        with wf.FakeConsole() as con, con.patch_env(), mock.patch.object(ws, "reconcile_spend", fake), \
                mock.patch.object(ws, "pause", side_effect=OSError("read-only fs")), \
                mock.patch.object(ws, "record_failure", side_effect=AssertionError("must not count as a failure")):
            con.queue("a1", "x", status="in_progress")
            handler = wi.make_handler(self.repo, self.cfg, self._runner(steps), now=self.now, sleep=lambda s: None)
            self.assertEqual(self._once(handler), 2)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(issubclass(wi.SpendUnrecordable, Exception))

    def test_permission_denials_logged_as_tool_names_only(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        res = wr.RunResult(ok=True, cost_usd=0.1, denials=["Bash: git push origin main", "Write: /etc/x"],
                           denied_tools=["Bash", "Write"])
        err = io.StringIO()
        with wf.FakeConsole() as con, con.patch_env(), contextlib.redirect_stderr(err):
            con.queue("a1", "x", status="in_progress")
            r = self._runner([{"set_feature": {"id": "FEAT-001", "status": "done"}, "result": res}])
            self.assertEqual(self._drive(r), "done")
        lines = [l for l in err.getvalue().splitlines() if "denied:" in l]
        self.assertEqual(lines, ["watch-inbox: denied: Bash, Write"])

    # -- final review I2: reserve the per-call cap before launching, reconcile after
    def test_reservation_is_charged_while_the_call_runs_and_reconciled_after(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        ws.add_spend(self.repo, 1.0, self.today)
        seen = []
        inner = self._runner([{"set_feature": {"id": "FEAT-001", "status": "done"}, "cost": 0.25}])

        def runner(prompt, budget, timeout_s):
            st = ws.load(self.repo)
            seen.append((st["spend_usd"], st["in_flight"]))
            return inner(prompt, budget, timeout_s)

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "x", status="in_progress")
            self.assertEqual(self._drive(runner), "done")
        self.assertEqual(seen, [(10.0, {"reserved_usd": 9.0, "since": self.T0})])
        st = self._state()
        self.assertEqual((st["spend_usd"], st["in_flight"]), (1.25, None))

    def test_reservation_that_cannot_be_written_launches_nothing(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        sleeps: list = []
        with wf.FakeConsole() as con, con.patch_env(), \
                mock.patch.object(ws, "reserve", side_effect=OSError("disk full")):
            con.queue("a1", "x", status="in_progress")
            self.assertEqual(self._drive_sleepless(self._runner([]), sleeps), "paused")
        self.assertEqual(self.calls, [])
        self.assertIn("could not reserve", ws.paused(self.repo))
        self.assertEqual(self._state()["consecutive_failures"], 0)

    def test_reservation_and_pause_unwritable_stops_loop_with_2_and_no_launch(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        with wf.FakeConsole() as con, con.patch_env(), \
                mock.patch.object(ws, "reserve", side_effect=OSError("disk full")), \
                mock.patch.object(ws, "pause", side_effect=OSError("read-only fs")):
            con.queue("a1", "x", status="in_progress")
            handler = wi.make_handler(self.repo, self.cfg, self._runner([]), now=self.now, sleep=lambda s: None)
            self.assertEqual(self._once(handler), 2)
        self.assertEqual(self.calls, [])

    def test_interrupted_call_leaves_reservation_charged_and_in_flight(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))

        def runner(prompt, budget, timeout_s):
            self.calls.append((prompt, budget, timeout_s))
            raise KeyboardInterrupt

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "x", status="in_progress")
            with self.assertRaises(KeyboardInterrupt):
                self._drive(runner)
        st = self._state()
        self.assertGreaterEqual(st["spend_usd"], 10.0)
        self.assertEqual(st["in_flight"], {"reserved_usd": 10.0, "since": self.T0})

    # -- review round 1: owner gate (C1), halt on failure (I1), real signature (I2), M2, M3
    def _engine_state(self, fid: str, inbox_id: str, tasks: dict | None = None, **extra) -> dict:
        """Shaped like feature_state.create_feature + feature_steps._create_tasks/make_job output."""
        st = {"id": fid, "request": "secret requirement text", "created": "2026-12-13T00:00:00+00:00",
              "status": "running", "stage": "build" if tasks else "intake", "results": {}, "claims": {},
              "questions": [], "answers": [], "tasks": tasks or {}, "note": "", "inbox_id": inbox_id,
              "posted": "in_progress"}
        st.update(extra)
        return st

    @staticmethod
    def _task(stage: str, depends_on: list | None = None, risk: str = "Medium") -> dict:
        return {"title": "do a thing", "risk": risk, "acceptance": ["works"], "depends_on": depends_on or [],
                "stage": stage, "failures": 0, "commit": "", "verdicts": {}, "findings": []}

    @staticmethod
    def _claims(*job_ids: str) -> dict:
        import uuid
        return {j: {"claim": uuid.uuid4().hex[:12], "expires": time.time() + 7200} for j in job_ids}

    def test_waiting_for_owner_predicate(self) -> None:
        t = self._task
        gate = self._engine_state("FEAT-001", "a1", {"TASK-001": t("waiting-owner"), "TASK-002": t("done")})
        self.assertTrue(wi.waiting_for_owner(gate))
        busy = self._engine_state("FEAT-001", "a1", {"TASK-001": t("waiting-owner"), "TASK-002": t("build")})
        self.assertFalse(wi.waiting_for_owner(busy))
        for stage in ("review", "test", "merge"):
            self.assertFalse(wi.waiting_for_owner(
                self._engine_state("FEAT-001", "a1", {"TASK-001": t("waiting-owner"), "TASK-002": t(stage)})))
        blocked = self._engine_state("FEAT-001", "a1", {"TASK-001": t("waiting-owner"),
                                                        "TASK-002": t("build", ["TASK-001"])})
        self.assertTrue(wi.waiting_for_owner(blocked))  # TASK-002 cannot start until TASK-001 merges
        self.assertFalse(wi.waiting_for_owner(self._engine_state("FEAT-001", "a1")))  # no tasks
        self.assertFalse(wi.waiting_for_owner(
            self._engine_state("FEAT-001", "a1", {"TASK-001": t("done")})))
        self.assertFalse(wi.waiting_for_owner(
            self._engine_state("FEAT-001", "a1", {"TASK-001": t("waiting-owner")}, status="stopped")))

    def test_drive_stops_at_owner_gate_without_failure(self) -> None:
        t = self._task
        ws.record_failure(self.repo, "earlier", self.T0 - 1000, 300, 3)
        building = self._engine_state("FEAT-001", "a1", {"TASK-001": t("build"), "TASK-002": t("done")},
                                      claims=self._claims("TASK-001:build"))
        gated = {"tasks": {"TASK-001": {**t("waiting-owner"), "note": "owner approval needed"},
                           "TASK-002": t("done")}, "claims": {}}
        steps = [{"set_feature": building}, {"set_feature": {"id": "FEAT-001", **gated}}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            handler = wi.make_handler(self.repo, self.cfg, self._runner(steps), now=self.now)
            handler(wi.Action("start", inbox_id="a1"))
            self.assertEqual(len(self.calls), 2)
            st = self._state()
            self.assertEqual(st["consecutive_failures"], 0)  # terminal outcome: success
            self.assertEqual(st["halted"], {})
            self.assertFalse(any(s[1] == "needs_info" for s in con.statuses))
            # already at the gate: no call at all
            self.assertEqual(wi.drive_feature(self.repo, self.cfg, self._runner([]), wr.RESUME_PROMPT("FEAT-001"),
                                              now=self.now, inbox_id="a1", feature_id="FEAT-001"), "waiting-owner")
        self.assertEqual(len(self.calls), 2)

    def test_next_action_idles_for_feature_waiting_for_owner(self) -> None:
        t = self._task
        self._set_feature(self._engine_state("FEAT-001", "a1", {"TASK-001": t("waiting-owner"),
                                                                "TASK-002": t("done")}))
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("b2", "another")
            a = wi.next_action(self.repo, self.cfg, self.now(), self.today)
        self.assertEqual(a.kind, "idle")
        self.assertEqual(a.reason, "FEAT-001 waits for owner approval: run 'feature approve <task>'")

    def test_failure_halts_feature_and_it_is_never_resumed(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        runner = self._runner([{"result": wr.RunResult(ok=False, error="claude exited 1")}])
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            con.queue("b2", "another")
            handler = wi.make_handler(self.repo, self.cfg, runner, now=self.now)
            for _ in range(4):
                self.assertEqual(self._once(handler), 0)
                self.clock[0] += 301
            a = wi.next_action(self.repo, self.cfg, self.now(), self.today)
        self.assertEqual(len(self.calls), 1)  # halted after the FIRST failure: no resume after cooldown
        st = self._state()
        self.assertEqual(st["consecutive_failures"], 1)
        self.assertIn("claude exited 1", st["halted"]["FEAT-001"])
        self.assertEqual(a.kind, "idle")  # also blocks starting b2 (one run at a time)
        self.assertTrue(a.reason.startswith("FEAT-001 halted by watch-inbox ("))
        self.assertIn("owner: run 'watch-inbox --resume'", a.reason)
        self.assertNotIn("feature retry", a.reason)
        self.assertEqual(con.items["b2"]["status"], "queued")
        feat = fs.load_feature(self.repo, "FEAT-001")
        self.assertEqual((feat["status"], feat["stage"], feat["posted"]), ("running", "intake", "needs_info"))

    def test_halted_reason_names_the_resume_flag_main_really_accepts(self) -> None:
        import re
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        ws.halt(self.repo, "FEAT-001", "boom")
        a = wi.next_action(self.repo, self.cfg, self.now(), self.today)
        self.assertEqual(a.reason, "FEAT-001 halted by watch-inbox (boom); owner: run 'watch-inbox --resume'")
        flags = re.findall(r"watch-inbox (--[a-z-]+)", a.reason)
        self.assertEqual(flags, ["--resume"])
        self.assertTrue(wi.build_parser().parse_args(flags).resume)
        import contextlib
        import io
        with chdir(self.repo), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(wi.main(flags), 0)
        self.assertEqual(ws.load(self.repo)["halted"], {})

    def test_unhalt_all_resumes_and_console_gets_in_progress_again(self) -> None:
        self._set_feature(self._engine_state("FEAT-001", "a1"))
        steps = [{"result": wr.RunResult(ok=False, error="claude exited 1")},
                 {"set_feature": {"id": "FEAT-001", "stage": "research"}},
                 {"set_feature": {"id": "FEAT-001", "status": "done"}}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            handler = wi.make_handler(self.repo, self.cfg, self._runner(steps), now=self.now)
            self._once(handler)
            self.clock[0] += 301
            self.assertEqual(con.statuses[-1][1], "needs_info")
            ws.unhalt_all(self.repo)
            self.assertEqual(self._state()["halted"], {})
            self._once(handler)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual([s[1] for s in con.statuses], ["needs_info", "in_progress", "done"])

    def test_watch_state_halted_round_trip_and_validation(self) -> None:
        self.assertEqual(ws.load(self.repo)["halted"], {})
        ws.halt(self.repo, "FEAT-001", "boom")
        ws.halt(self.repo, "FEAT-002", "bang")
        self.assertEqual(ws.load(self.repo)["halted"], {"FEAT-001": "boom", "FEAT-002": "bang"})
        ws.add_spend(self.repo, 1.0, self.today)  # other writers keep it
        ws.record_failure(self.repo, "x", 1.0, 1, 9)
        ws.record_success(self.repo)
        self.assertEqual(sorted(ws.load(self.repo)["halted"]), ["FEAT-001", "FEAT-002"])
        ws.unhalt_all(self.repo)
        self.assertEqual(ws.load(self.repo)["halted"], {})
        path = self.repo / ".agentkit" / "watch-state.json"
        for bad in ([], "x", {"FEAT-001": 1}, {"FEAT-001": None}):
            path.write_text(json.dumps({"halted": bad}), encoding="utf-8")
            with self.assertRaises(ws.StateCorrupt):
                ws.load(self.repo)

    def test_signature_ignores_claims_uuid_and_expires(self) -> None:
        t = self._task
        a = self._engine_state("FEAT-001", "a1", {"TASK-001": t("build")}, claims=self._claims("TASK-001:build"))
        b = {**a, "claims": self._claims("TASK-001:build"), "posted": "needs_info"}
        self.assertNotEqual(a["claims"], b["claims"])
        self.assertEqual(wi.progress_signature(self.repo, a), wi.progress_signature(self.repo, b))
        # through the loop: calls that only re-claim jobs are no progress
        steps = [{"set_feature": {"id": "FEAT-001", "claims": self._claims("TASK-001:build")}} for _ in range(4)]
        self._set_feature(a)
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it", status="in_progress")
            self.assertEqual(wi.drive_feature(self.repo, self.cfg, self._runner(steps), wr.RESUME_PROMPT("FEAT-001"),
                                              now=self.now, inbox_id="a1", feature_id="FEAT-001"), "failed")
        self.assertEqual(len(self.calls), 2)
        self.assertIn("no progress", self._state()["last_error"])

    def test_signature_changes_with_new_commit_in_task_worktree(self) -> None:
        t = self._task
        st = self._engine_state("FEAT-001", "a1", {"TASK-001": t("build"), "TASK-009": t("build")})
        before = wi.progress_signature(self.repo, st)  # no worktrees yet: must not raise
        wt = self.repo / ".worktrees" / "TASK-001"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "task/TASK-001", str(wt)], cwd=self.repo, check=True,
                       capture_output=True)
        with_wt = wi.progress_signature(self.repo, st)
        self.assertNotEqual(before, with_wt)
        self.assertEqual(with_wt, wi.progress_signature(self.repo, st))
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "wip"], cwd=wt, check=True, capture_output=True)
        self.assertNotEqual(with_wt, wi.progress_signature(self.repo, st))
        (self.repo / ".worktrees" / "TASK-009").mkdir()  # not a git worktree: contributes "", never raises
        wi.progress_signature(self.repo, st)

    def test_paused_stop_does_not_reset_failure_counter(self) -> None:
        ws.record_failure(self.repo, "earlier", self.T0 - 1000, 300, 3)
        steps = [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1"}, "touch": ".agentkit/PAUSE"}]
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            wi.make_handler(self.repo, self.cfg, self._runner(steps), now=self.now)(wi.Action("start", inbox_id="a1"))
        self.assertEqual(self._state()["consecutive_failures"], 1)

    def test_handler_exception_reason_is_redacted_in_state_and_pause(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_consecutive_failures=1)
        secret = "tok_abcdefgh1234.zyxwvu987654"

        def boom(a: wi.Action) -> None:
            raise RuntimeError(f"failed with password=hunter2hunter2 and {secret}")

        import contextlib
        import io
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                wi.run_forever(self.repo, cfg, once=True, sleep=lambda s: None, now=self.now, on_action=boom)
        pause = (self.repo / ".agentkit" / "PAUSE").read_text(encoding="utf-8")
        for text in (pause, self._state()["last_error"], err.getvalue()):
            self.assertNotIn("hunter2hunter2", text)
            self.assertNotIn(secret, text)
        self.assertIn("[REDACTED]", pause)

    # -- handler actions
    def test_invalid_action_posts_needs_info_and_records_no_failure(self) -> None:
        r = self._runner([])
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("bad.id", "x")
            wi.make_handler(self.repo, self.cfg, r, now=self.now)(wi.Action("invalid", inbox_id="bad.id"))
        self.assertEqual(con.statuses, [("bad.id", "needs_info",
                                         "inbox item id is not valid for the watcher; requeue after fixing")])
        self.assertEqual(self.calls, [])
        self.assertEqual(self._state()["consecutive_failures"], 0)

    def test_answer_action_applies_reply_without_claude(self) -> None:
        shutil.copy(TEMPLATES / "ecosystem.yaml", self.repo / "ecosystem.yaml")
        self._set_feature({"id": "FEAT-001", "inbox_id": "a1", "stage": "research", "status": "waiting-ceo",
                           "note": "Which carrier?"})
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "build it")
            con.reply("a1", "DHL only")
            wi.make_handler(self.repo, self.cfg, self._runner([]), now=self.now)(
                wi.Action("answer", feature_id="FEAT-001"))
        st = fs.load_feature(self.repo, "FEAT-001")
        self.assertEqual((st["status"], st["answers"], st["last_console_reply"]), ("running", ["DHL only"], "DHL only"))
        self.assertEqual(self.calls, [])

    def test_empty_allowed_tools_raises_before_any_call(self) -> None:
        cfg = wi.WatchConfig(enabled=True)
        fake = self._fake_claude([{"cost": 0.1}])
        with self._claude_env(fake):
            with self.assertRaisesRegex(ValueError, "watch.allowed_tools is empty"):
                wi.claude_runner(self.repo, cfg)
            with self.assertRaisesRegex(ValueError, "watch.allowed_tools is empty"):
                wi.make_handler(self.repo, cfg, None, now=self.now)
            with self.assertRaisesRegex(ValueError, "watch.allowed_tools is empty"):
                wi.drive_feature(self.repo, cfg, self._runner([]), wr.START_PROMPT("a1"), now=self.now, inbox_id="a1")
        self.assertEqual(self.calls, [])
        self.assertEqual(wf.fake_claude_calls(fake), [])

    def test_end_to_end_run_forever_three_calls_no_unsafe_flags(self) -> None:
        fake = self._fake_claude([
            {"cost": 0.2, "effects": [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "status": "running"}}]},
            {"cost": 0.2, "effects": [{"set_feature": {"id": "FEAT-001", "stage": "design"}}]},
            {"cost": 0.2, "effects": [{"set_feature": {"id": "FEAT-001", "status": "done"}}]},
        ])
        with wf.FakeConsole() as con, con.patch_env(), self._claude_env(fake):
            con.queue("a1", "build it")
            handler = wi.make_handler(self.repo, self.cfg, wi.claude_runner(self.repo, self.cfg), now=self.now)
            self.assertEqual(self._once(handler), 0)
        self.assertEqual([s[:2] for s in con.statuses], [("a1", "in_progress"), ("a1", "done")])
        argv = wf.fake_claude_calls(fake)
        self.assertEqual(len(argv), 3)
        for a in argv:
            self.assertNotIn("--dangerously-skip-permissions", a)
            self.assertNotIn("--bare", a)
            self.assertEqual(a[a.index("--allowedTools") + 1:a.index("--disallowedTools")], list(self.TOOLS))
            self.assertEqual(a[a.index("--disallowedTools") + 1:], list(wr.PROTECTED_DENY))
            self.assertNotIn("build it", " ".join(a))
        self.assertAlmostEqual(self._state()["spend_usd"], 0.6)
        self.assertEqual(self._state()["consecutive_failures"], 0)


class WatchTelemetryTests(unittest.TestCase):
    """Task 9a: telemetry events for the Console Activity feed."""

    T0 = 1_800_000_000.0
    TOOLS = ("Bash(scripts/agents/feature:*)",)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.repo = self.tmp / "repo"
        (self.repo / "scripts" / "agents").mkdir(parents=True)
        (self.repo / "logs").mkdir()
        for args in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        self.cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS)
        self.clock = [self.T0]
        self.events: list[tuple[str, dict]] = []
        env = mock.patch.dict(os.environ, {"AGENTKIT_DISABLE_BG": "1"})
        env.start()
        self.addCleanup(env.stop)
        arm_repo(self, self.repo, self.tmp)

    def now(self) -> float:
        return self.clock[0]

    def rec(self, root, event_type, **fields) -> None:
        self.events.append((event_type, fields))

    def types(self) -> list[str]:
        return [t for t, _ in self.events]

    def install_logger(self) -> Path:
        agents = self.repo / "scripts" / "agents"
        shutil.copy(TEMPLATES / "log_event.py", agents / "log-event")
        shutil.copy(TEMPLATES / "telemetry_outbox.py", agents / "telemetry_outbox.py")
        return agents / "log-event"

    def read_events(self) -> list[dict]:
        path = self.repo / "logs" / "events.jsonl"
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []

    def loop(self, iterations: int, now=None, on_action=None, on_sleep=None, queue=False) -> None:
        import contextlib
        import io
        sleeps: list[float] = []

        def sleep(sec: float) -> None:
            sleeps.append(sec)
            if on_sleep:
                on_sleep(len(sleeps))
            if len(sleeps) >= iterations:
                raise wi._Stop()

        with wf.FakeConsole() as con, con.patch_env(), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            if queue:
                con.queue("a1", "do it")
            wi.run_forever(self.repo, self.cfg, sleep=sleep, now=now or self.now, emit_fn=self.rec,
                           on_action=on_action or (lambda a: None))

    # -- emit itself
    def test_emit_writes_event_to_events_jsonl(self) -> None:
        self.install_logger()
        wi.emit(self.repo, "watch_run_finished", inbox_id="a1", ok=True, calls=3, cost_usd=0.75,
                note="api_key=ZZZsecretvalue9999")
        events = self.read_events()
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual((ev["event_type"], ev["agent"]), ("watch_run_finished", "watcher"))
        self.assertIsNone(ev["cost_usd"])  # ruling (a): cost lives in the summary text only
        self.assertIn("calls=3", ev["summary"])
        self.assertIn("cost=0.75", ev["summary"])
        self.assertNotIn("ZZZsecretvalue9999", json.dumps(ev))
        self.assertLessEqual(len(ev["summary"]), 200)

    def test_emit_never_puts_secret_into_logger_argv(self) -> None:
        argvs = []

        def fake_run(cmd, **kw):
            argvs.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        logger = self.tmp / "log-event"
        logger.write_text("x")
        with mock.patch.object(wi, "_FALLBACK_LOGGER", logger), mock.patch.object(wi.subprocess, "run", fake_run), \
                mock.patch.dict(os.environ):
            os.environ.pop("AGENTKIT_DISABLE_BG", None)  # emit itself must set it
            wi.emit(self.tmp, "watch_paused", reason="boom token=ZZZsecretvalue9999 " + "x" * 400)
        cmd, kw = argvs[0]
        self.assertNotIn("ZZZsecretvalue9999", " ".join(cmd))
        self.assertLessEqual(len(cmd[cmd.index("--summary") + 1]), 200)
        self.assertEqual(kw["env"]["AGENT_ROLE"], "watcher")
        self.assertEqual(kw["env"]["AGENTKIT_DISABLE_BG"], "1")  # no detached dashboard rebuild per event
        self.assertEqual(kw["timeout"], 2.0)

    def test_emit_never_passes_cost_usd_flag(self) -> None:
        argvs = []
        logger = self.tmp / "log-event"
        logger.write_text("x")
        with mock.patch.object(wi, "_FALLBACK_LOGGER", logger), mock.patch.object(
                wi.subprocess, "run", lambda cmd, **kw: argvs.append(cmd) or subprocess.CompletedProcess(cmd, 0)):
            wi.emit(self.tmp, "watch_run_finished", cost_usd=1.5, ok=True)
        self.assertNotIn("--cost-usd", argvs[0])
        self.assertIn("cost=1.5", argvs[0][argvs[0].index("--summary") + 1])

    def test_emit_failure_never_raises(self) -> None:
        gone = self.tmp / "nope.py"
        bad = self.tmp / "bad.py"
        bad.write_text("import sys\nsys.exit(1)\n")
        slow = self.tmp / "slow.py"
        slow.write_text("import time\ntime.sleep(10)\n")
        for logger in (gone, bad, slow):
            with self.subTest(logger=logger.name), mock.patch.object(wi, "_FALLBACK_LOGGER", logger), \
                    mock.patch.object(wi, "_EMIT_TIMEOUT_S", 0.3):
                t0 = time.monotonic()
                self.assertIsNone(wi.emit(self.tmp, "watch_started"))
                self.assertLess(time.monotonic() - t0, 3.0)
        with mock.patch.object(wi, "_FALLBACK_LOGGER", bad):  # unwritable / missing cwd
            self.assertIsNone(wi.emit(self.tmp / "no" / "such" / "dir", "watch_started"))

    # -- heartbeat / paused wiring
    def test_heartbeat_rate_limited_to_once_per_five_minutes(self) -> None:
        self.loop(8, now=lambda: self.T0 + 0)       # 8 polls, same instant: one heartbeat
        beats = [f for t, f in self.events if t == "watch_heartbeat"]
        self.assertEqual(len(beats), 1)
        self.assertEqual(beats[0]["state"], "idle")
        self.assertEqual(self.types().count("watch_started"), 1)
        self.events.clear()
        ticks = iter(range(100))
        self.loop(7, now=lambda: self.T0 + next(ticks) * 100.0)  # polls 100 s apart, a few spanning 300 s
        times = len([1 for t, _ in self.events if t == "watch_heartbeat"])
        self.assertEqual(times, 3)  # t=0, 300 (poll 4), 600 (poll 7), now() is also read once per poll

    def test_heartbeat_immediately_on_state_kind_change(self) -> None:
        """ONE run_forever, clock moves < 300 s in total: idle, then a PAUSE appears mid-run."""
        ticks = iter(range(100))

        def make_pause(n: int) -> None:
            if n == 2:
                (self.repo / ".agentkit").mkdir(exist_ok=True)
                (self.repo / ".agentkit" / "PAUSE").write_text("owner pause\n")

        self.loop(5, now=lambda: self.T0 + next(ticks) * 10.0, on_sleep=make_pause)
        kinds = [f["state"] for t, f in self.events if t == "watch_heartbeat"]
        self.assertEqual(kinds, ["idle", "paused"])

    def test_pause_emits_watch_paused_with_reason(self) -> None:
        (self.repo / ".agentkit").mkdir(exist_ok=True)
        (self.repo / ".agentkit" / "PAUSE").write_text("owner said stop\n")
        self.loop(3)
        paused = [f for t, f in self.events if t == "watch_paused"]
        self.assertEqual(len(paused), 1)  # only the first time the kind changes
        self.assertEqual(paused[0]["reason"], "owner said stop")

    def test_failure_that_trips_pause_emits_watch_paused(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_consecutive_failures=1)
        runner = lambda p, b, t: wr.RunResult(ok=False, cost_usd=0.0, error="exit 1 token=ZZZsecretvalue9999")  # noqa: E731
        self.assertEqual(wi.drive_feature(self.repo, cfg, runner, "go", now=self.now, inbox_id="a1",
                                          emit_fn=self.rec), "failed")
        paused = [f for t, f in self.events if t == "watch_paused"]
        self.assertEqual(len(paused), 1)
        self.assertNotIn("ZZZsecretvalue9999", paused[0]["reason"])

    # -- drive events
    def test_full_drive_emits_started_then_finished_with_calls_and_cost(self) -> None:
        steps = [wr.RunResult(ok=True, cost_usd=0.25), wr.RunResult(ok=True, cost_usd=0.5)]
        n = [0]

        def runner(prompt, budget, timeout_s):
            n[0] += 1
            st = {"id": "FEAT-001", "request": "secret requirement text", "created": "x", "inbox_id": "a1",
                  "status": "done" if n[0] == 2 else "running", "stage": f"s{n[0]}", "results": {}, "claims": {},
                  "questions": [], "answers": [], "tasks": {}, "note": ""}
            fs.save_feature(self.repo, st)
            return steps[n[0] - 1]

        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "secret requirement text")
            status = wi.drive_feature(self.repo, self.cfg, runner, "go", now=self.now, inbox_id="a1",
                                      emit_fn=self.rec)
        self.assertEqual(status, "done")
        self.assertEqual(self.types(), ["watch_run_started", "watch_run_finished"])
        fin = self.events[1][1]
        self.assertEqual((fin["ok"], fin["calls"], fin["status"]), (True, 2, "done"))
        self.assertAlmostEqual(fin["cost_usd"], 0.75)
        self.assertNotIn("secret requirement", json.dumps(self.events))

    def test_budget_outcome_emits_watch_budget_stop(self) -> None:
        ws.add_spend(self.repo, 10.0, time.strftime("%Y-%m-%d", time.gmtime(self.T0)))
        status = wi.drive_feature(self.repo, self.cfg, lambda *a: self.fail("no call"), "go", now=self.now,
                                  inbox_id="a1", emit_fn=self.rec)
        self.assertEqual(status, "budget")
        self.assertEqual(self.types(), ["watch_run_started", "watch_budget_stop", "watch_run_finished"])
        self.assertEqual(self.events[1][1], {"spend": 10.0, "cap": 10.0})
        self.assertFalse(self.events[2][1]["ok"])

    def test_broken_emit_fn_cannot_break_the_loop(self) -> None:
        def boom(*a, **k):
            raise RuntimeError("logger exploded")

        import contextlib
        import io
        with wf.FakeConsole() as con, con.patch_env(), contextlib.redirect_stdout(io.StringIO()):
            rc = wi.run_forever(self.repo, self.cfg, once=True, sleep=lambda s: None, now=self.now, emit_fn=boom,
                                on_action=lambda a: None)
        self.assertEqual(rc, 0)

    # -- review round: dedupe, error status, exceptions in emit_fn
    def _raising(self, action: wi.Action) -> None:
        raise RuntimeError("handler blew up")

    def _once(self, on_action, cfg=None, emit_fn=None) -> int:
        import contextlib
        import io
        with wf.FakeConsole() as con, con.patch_env(), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            con.queue("a1", "do it")
            return wi.run_forever(self.repo, cfg or self.cfg, once=True, sleep=lambda s: None, now=self.now,
                                  emit_fn=emit_fn or self.rec, on_action=on_action)

    def test_on_action_failure_that_trips_pause_emits_watch_paused(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_consecutive_failures=1)
        self.assertEqual(self._once(self._raising, cfg), 1)
        paused = [f for t, f in self.events if t == "watch_paused"]
        self.assertEqual(len(paused), 1)
        self.assertIn("on_action start raised RuntimeError", paused[0]["reason"])

    def test_trip_then_paused_poll_emits_watch_paused_once(self) -> None:
        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_consecutive_failures=1)
        self.cfg = cfg
        self.loop(3, on_action=self._raising, queue=True)
        self.assertEqual(self.types().count("watch_paused"), 1)

    def test_owner_created_pause_emits_once_and_restart_emits_again(self) -> None:
        (self.repo / ".agentkit").mkdir(exist_ok=True)
        (self.repo / ".agentkit" / "PAUSE").write_text("owner pause\n")
        self.loop(3)
        self.assertEqual(self.types().count("watch_paused"), 1)
        self.loop(2)  # a fresh run_forever (restart) tells the Console again
        self.assertEqual(self.types().count("watch_paused"), 2)

    def test_same_pause_reason_after_clear_emits_again_in_one_run(self) -> None:
        pause = self.repo / ".agentkit" / "PAUSE"
        pause.parent.mkdir(exist_ok=True)
        pause.write_text("owner pause\n")

        def toggle(n: int) -> None:
            if n == 1:
                pause.unlink()  # owner resumed; next poll is idle
            elif n == 2:
                pause.write_text("owner pause\n")  # paused again, same text

        self.loop(4, on_sleep=toggle)
        self.assertEqual(self.types().count("watch_paused"), 2)

    def test_drive_that_raises_emits_finished_with_status_error(self) -> None:
        def runner(prompt, budget, timeout_s):
            raise RuntimeError("runner exploded")

        with self.assertRaises(RuntimeError):
            wi.drive_feature(self.repo, self.cfg, runner, "go", now=self.now, inbox_id="a1", emit_fn=self.rec)
        self.assertEqual(self.types(), ["watch_run_started", "watch_run_finished"])
        self.assertEqual((self.events[1][1]["status"], self.events[1][1]["ok"]), ("error", False))

    def test_keyboard_interrupt_from_emit_fn_propagates(self) -> None:
        def stop(*a, **k):
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            wi._safe_emit(stop, self.repo, "watch_started")

    def test_emit_fn_failure_never_skips_record_failure_or_halt(self) -> None:
        def boom(*a, **k):
            raise RuntimeError("emit exploded")

        cfg = wi.WatchConfig(enabled=True, allowed_tools=self.TOOLS, max_consecutive_failures=1)
        fs.save_feature(self.repo, {"id": "FEAT-001", "request": "x", "created": "x", "inbox_id": "a1",
                                    "status": "running", "stage": "intake", "results": {}, "claims": {},
                                    "questions": [], "answers": [], "tasks": {}, "note": ""})
        runner = lambda p, b, t: wr.RunResult(ok=False, cost_usd=0.0, error="exit 1")  # noqa: E731
        with wf.FakeConsole() as con, con.patch_env():
            con.queue("a1", "x", status="in_progress")
            self.assertEqual(wi.drive_feature(self.repo, cfg, runner, "go", now=self.now, inbox_id="a1",
                                              emit_fn=boom), "failed")
        st = ws.load(self.repo)
        self.assertEqual(st["consecutive_failures"], 1)
        self.assertIn("FEAT-001", st["halted"])
        self.assertIsNotNone(ws.paused(self.repo))


class WatchCliTests(unittest.TestCase):
    """Task 9: the watch-inbox CLI, run as a real process (`python3 watch_inbox.py ...`) for real exit codes."""

    TOOL = "Bash(scripts/agents/feature:*)"
    DISABLED_LINE = ("watch.enabled is false: running in dry-run; set watch.enabled: true in ecosystem.yaml "
                     "to run for real")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for args in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.com"],
                     ["commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        (self.tmp / "home").mkdir()
        self.fake = self.tmp / "fakebin"
        self.fake.mkdir()
        wf.make_fake_claude(self.fake, [])

    # -- helpers
    def _ready(self, enabled: bool = True, tools: bool = True, extra: str = "", hook: bool = True) -> None:
        lines = ["watch:", f"  enabled: {'true' if enabled else 'false'}"]
        if tools:
            lines += ["  allowed_tools:", f"    - {self.TOOL}"]
        (self.repo / "ecosystem.yaml").write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")
        if hook:
            (self.repo / ".claude").mkdir(exist_ok=True)
            (self.repo / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": "scripts/agents/guard-check"}]}]}}))
        (self.repo / "scripts" / "agents").mkdir(parents=True, exist_ok=True)
        (self.repo / "scripts" / "agents" / "feature").write_text("#!/bin/sh\n")

    def _env(self, con: "wf.FakeConsole | None" = None) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AGENT_"))}
        env.update({"HOME": str(self.tmp / "home"), "AGENTKIT_CLAUDE_BIN": str(self.fake / "claude"),
                    "PYTHONDONTWRITEBYTECODE": "1"})
        if con is not None:
            env.update(con.env())
        return env

    def _cli(self, *args: str, con=None, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(TEMPLATES / "watch_inbox.py"), *args], cwd=cwd or self.repo,
                              env=self._env(con), capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=120)

    def _no_traceback(self, res: subprocess.CompletedProcess) -> None:
        self.assertNotIn("Traceback", res.stderr + res.stdout)

    def _claude_calls(self) -> list:
        return wf.fake_claude_calls(self.fake)

    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime())

    # -- dry-run
    def test_dry_run_prints_would_start_and_never_calls_claude(self) -> None:
        self._ready(enabled=True)
        fd = ws.acquire_lock(self.repo)  # dry-run never takes the lock, so a held lock must not stop it
        self.addCleanup(os.close, fd)
        with wf.FakeConsole() as con:
            con.queue("a1", "build it")
            res = self._cli("--dry-run", "--once", con=con)
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("would start feature for a1", res.stdout)
        self.assertNotIn(self.DISABLED_LINE, res.stdout + res.stderr)
        self.assertEqual(self._claude_calls(), [])
        self.assertEqual(con.items["a1"]["status"], "queued")
        self.assertEqual(con.statuses, [])
        self.assertTrue(all(m == "GET" for m, _ in con.calls), con.calls)
        self.assertFalse((self.repo / ".agentkit" / "watch-state.json").exists())

    def test_dry_run_prints_would_resume_and_would_answer(self) -> None:
        self._ready(enabled=True)
        st = {"id": "FEAT-001", "request": "x", "created": "x", "status": "running", "stage": "intake",
              "results": {}, "claims": {}, "questions": [], "answers": [], "tasks": {}, "note": "", "inbox_id": "a1",
              "posted": "in_progress"}
        fs.save_feature(self.repo, st)
        with wf.FakeConsole() as con:
            con.queue("a1", "build it", status="in_progress")
            res = self._cli("--dry-run", "--once", con=con)
            self.assertIn("would resume FEAT-001", res.stdout)
            st["status"] = "waiting-ceo"
            fs.save_feature(self.repo, st)
            con.reply("a1", "use blue")
            res2 = self._cli("--dry-run", "--once", con=con)
        self.assertEqual((res.returncode, res2.returncode), (0, 0), res.stderr + res2.stderr)
        self.assertIn("would answer FEAT-001", res2.stdout)
        self.assertEqual(fs.load_feature(self.repo, "FEAT-001")["answers"], [])  # dry-run applied nothing
        self.assertEqual(self._claude_calls(), [])
        self.assertEqual(con.statuses, [])

    def test_disabled_config_forces_dry_run(self) -> None:
        self._ready(enabled=False)
        with wf.FakeConsole() as con:
            con.queue("a1", "build it")
            res = self._cli("--once", con=con)
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(self.DISABLED_LINE, res.stdout)
        self.assertIn("would start feature for a1", res.stdout)
        self.assertEqual(self._claude_calls(), [])
        self.assertEqual(con.items["a1"]["status"], "queued")
        self.assertEqual(con.statuses, [])
        self.assertFalse((self.repo / ".agentkit" / "watch-inbox.lock").exists())  # no lock taken either

    # -- status / resume
    def test_status_shows_pause_and_spend(self) -> None:
        self._ready(enabled=False, extra="budget:\n  daily_usd_soft_cap: 7.5\n")
        res = self._cli("--status")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("not paused", res.stdout)
        ws.add_spend(self.repo, 1.25, self._today())
        ws.record_failure(self.repo, "claude exited 1", 1.0, 0, 5)
        ws.halt(self.repo, "FEAT-001", "no progress in two calls in a row")
        ws.agentkit_dir(self.repo).joinpath("PAUSE").write_text("manual stop\n", encoding="utf-8")
        fd = ws.acquire_lock(self.repo)  # --status never takes the lock
        self.addCleanup(os.close, fd)
        res = self._cli("--status")
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        self.assertIn("paused: manual stop", out)
        self.assertIn("spend today (UTC): $1.25 of $7.50", out)
        self.assertIn("consecutive failures: 1", out)
        self.assertIn("last error: claude exited 1", out)
        self.assertIn("FEAT-001: no progress in two calls in a row", out)
        self.assertIn("enabled: false", out)

    def test_status_on_corrupt_state_exits_4_without_traceback(self) -> None:
        self._ready()
        ws.agentkit_dir(self.repo).mkdir(parents=True, exist_ok=True)
        (ws.agentkit_dir(self.repo) / ws.STATE_NAME).write_text("{not json", encoding="utf-8")
        res = self._cli("--status")
        self._no_traceback(res)
        self.assertEqual(res.returncode, 4)
        self.assertIn("state corrupt:", res.stdout + res.stderr)
        self.assertEqual((ws.agentkit_dir(self.repo) / ws.STATE_NAME).read_text(), "{not json")

    def test_resume_clears_pause_failures_and_halted_and_status_reflects_it(self) -> None:
        self._ready()
        ws.add_spend(self.repo, 2.0, self._today())
        for i in range(3):
            ws.record_failure(self.repo, f"boom {i}", 9e9, 300, 3)
        ws.halt(self.repo, "FEAT-002", "boom")
        self.assertIsNotNone(ws.paused(self.repo))
        res = self._cli("--resume")
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("cleared PAUSE (boom 2)", res.stdout)
        self.assertIn("cleared 3 consecutive failures", res.stdout)
        self.assertIn("cleared halt on FEAT-002", res.stdout)
        st = ws.load(self.repo)
        self.assertIsNone(ws.paused(self.repo))
        self.assertEqual((st["consecutive_failures"], st["cooldown_until"], st["last_error"], st["halted"]),
                         (0, 0.0, "", {}))
        self.assertEqual(st["spend_usd"], 2.0)  # spend is never reset by --resume
        out = self._cli("--status").stdout
        self.assertIn("not paused", out)
        self.assertIn("consecutive failures: 0", out)
        self.assertIn("halted features: none", out)
        res = self._cli("--resume")
        self.assertEqual(res.returncode, 0)
        self.assertIn("nothing to clear", res.stdout)

    def test_resume_on_corrupt_state_exits_4_and_keeps_file(self) -> None:
        self._ready()
        ws.agentkit_dir(self.repo).mkdir(parents=True, exist_ok=True)
        (ws.agentkit_dir(self.repo) / ws.STATE_NAME).write_text("[]", encoding="utf-8")
        res = self._cli("--resume")
        self._no_traceback(res)
        self.assertEqual(res.returncode, 4)
        self.assertEqual((ws.agentkit_dir(self.repo) / ws.STATE_NAME).read_text(), "[]")

    # -- exit codes
    def test_exit_codes_for_lock_selfcheck_config(self) -> None:
        with wf.FakeConsole() as con:
            con.queue("a1", "build it")
            # 4: bad ecosystem.yaml
            self._ready(extra="")
            (self.repo / "ecosystem.yaml").write_text("watch:\n  enabled: yes\n", encoding="utf-8")
            res = self._cli("--once", con=con)
            self._no_traceback(res)
            self.assertEqual(res.returncode, 4, res.stderr)
            self.assertIn("watch.enabled", res.stderr)
            # 2: self-check failed (no guard hook, empty allowlist), each problem printed
            (self.repo / ".claude" / "settings.json").unlink()
            self._ready(tools=False, hook=False)
            res = self._cli("--once", con=con)
            self._no_traceback(res)
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn("guard-check", res.stderr)
            self.assertIn("watch.allowed_tools is empty", res.stderr)
            # 3: another process holds the lock (a real second acquire)
            self._ready()
            fd = ws.acquire_lock(self.repo)
            try:
                res = self._cli("--once", con=con)
            finally:
                os.close(fd)
            self._no_traceback(res)
            self.assertEqual(res.returncode, 3, res.stderr)
            self.assertIn("already running", res.stderr)
        self.assertEqual(con.calls, [])  # no Console call before the lock / self-check / config gates
        self.assertEqual(self._claude_calls(), [])

    def test_selfcheck_failure_exits_2_and_launches_nothing(self) -> None:
        self._ready(hook=False)
        with wf.FakeConsole() as con:
            con.queue("a1", "build it")
            res = self._cli("--once", con=con)
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn("self-check failed", res.stderr)
        self.assertEqual(con.calls, [])
        self.assertEqual(self._claude_calls(), [])
        self.assertFalse((self.repo / ".agentkit" / "watch-inbox.lock").exists())

    def test_not_a_git_repo_exits_4(self) -> None:
        plain = self.tmp / "plain"
        plain.mkdir()
        for args in (["--once"], ["--status"], ["--resume"], ["--dry-run", "--once"]):
            with self.subTest(args=args):
                res = self._cli(*args, cwd=plain)
                self._no_traceback(res)
                self.assertEqual(res.returncode, 4)
                self.assertIn("not inside a git repository", res.stderr)

    def test_ctrl_c_during_startup_exits_0(self) -> None:
        self._ready()
        with chdir(self.repo), mock.patch.object(wi, "self_check", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(wi.main(["--once"]), 0)

    def test_misindented_budget_key_warns_on_stderr(self) -> None:
        self._ready(enabled=False, extra=" budget:\n  daily_usd_soft_cap: 2\n")
        res = self._cli("--status")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("warning: budget: is indented", res.stderr)
        self.assertIn("$10.00", res.stdout)  # the default cap is what applies
        self._ready(enabled=False, extra="budget:\n  daily_usd_soft_cap: 2\n")
        res = self._cli("--status")
        self.assertNotIn("warning", res.stderr)

    def test_budget_value_indented_three_spaces_warns(self) -> None:
        self._ready(enabled=False, extra="budget:\n   daily_usd_soft_cap: 2\n")
        res = self._cli("--status")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("warning: budget.daily_usd_soft_cap", res.stderr)
        self.assertIn("$10.00", res.stdout)  # the default cap is what applies

    def test_budget_key_under_another_section_does_not_warn(self) -> None:
        self._ready(enabled=False, extra="budget:\n  daily_usd_soft_cap: 2\nreview:\n  budget: 5\n")
        res = self._cli("--status")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("warning", res.stderr)
        self.assertIn("$2.00", res.stdout)

    # -- review fixes (I1, M1-M7)
    def test_resume_waits_for_held_state_lock_then_succeeds(self) -> None:
        import fcntl
        self._ready()
        ws.halt(self.repo, "FEAT-001", "boom")
        fd = os.open(ws.agentkit_dir(self.repo) / ws.STATE_LOCK_NAME, os.O_CREAT | os.O_RDWR)
        self.addCleanup(lambda: os.close(fd) if fd_open[0] else None)
        fd_open = [True]
        fcntl.flock(fd, fcntl.LOCK_EX)
        proc = subprocess.Popen([sys.executable, "-B", str(TEMPLATES / "watch_inbox.py"), "--resume"], cwd=self.repo,
                                env=self._env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                stdin=subprocess.DEVNULL)
        time.sleep(1.0)
        self.assertIsNone(proc.poll())  # still waiting for the state lock: it did not skip the write
        self.assertIn("FEAT-001", ws.load(self.repo)["halted"])
        os.close(fd)
        fd_open[0] = False
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("cleared halt on FEAT-001", out)
        self.assertEqual(ws.load(self.repo)["halted"], {})

    def test_resume_fails_clearly_when_state_lock_stays_busy(self) -> None:
        self._ready()
        ws.halt(self.repo, "FEAT-001", "boom")
        with ws.state_lock(self.repo):
            res = self._cli("--resume")
        self._no_traceback(res)
        self.assertEqual(res.returncode, 4)
        self.assertIn("busy", res.stderr)
        self.assertIn("FEAT-001", ws.load(self.repo)["halted"])

    def test_usage_errors_and_resume_with_other_modes_exit_64(self) -> None:
        self._ready()
        ws.halt(self.repo, "FEAT-001", "boom")
        for args in (["--resume", "--once"], ["--resume", "--dry-run"], ["--resume", "--status"], ["--bogus"]):
            with self.subTest(args=args):
                res = self._cli(*args)
                self._no_traceback(res)
                self.assertEqual(res.returncode, 64, res.stderr)
                self.assertIn("usage:", res.stderr)
        self.assertIn("FEAT-001", ws.load(self.repo)["halted"])  # nothing ran
        self.assertEqual(self._cli("--help").returncode, 0)

    def test_dry_run_broken_stdout_stops_cleanly_without_failure(self) -> None:
        self._ready()

        class Broken(io.TextIOBase):
            def write(self, s: str) -> int:
                raise BrokenPipeError(32, "Broken pipe")

        cfg = wi.load_watch_config(self.repo)
        with wf.FakeConsole() as con, con.patch_env(), mock.patch.dict(os.environ, self._env()), \
                contextlib.redirect_stdout(Broken()), contextlib.redirect_stderr(io.StringIO()):
            con.queue("a1", "build it")
            rc = wi.cmd_watch(self.repo, cfg, once=False, dry_run=True)  # a loop: must stop, not retry
        self.assertEqual(rc, 0)
        st = ws.load(self.repo)
        self.assertEqual((st["consecutive_failures"], st["last_error"]), (0, ""))
        self.assertIsNone(ws.paused(self.repo))
        self.assertEqual(self._claude_calls(), [])

    def test_dry_run_lists_every_answerable_feature(self) -> None:
        self._ready()
        for n, iid in ((1, "a1"), (2, "b2")):
            fs.save_feature(self.repo, {"id": f"FEAT-00{n}", "request": "x", "created": "x", "status": "waiting-ceo",
                                        "stage": "intake", "results": {}, "claims": {}, "questions": ["q?"],
                                        "answers": [], "tasks": {}, "note": "", "inbox_id": iid,
                                        "posted": "needs_info"})
        with wf.FakeConsole() as con:
            con.queue("a1", "one", status="needs_info")
            con.queue("b2", "two", status="needs_info")
            con.reply("a1", "yes")
            con.reply("b2", "no")
            res = self._cli("--dry-run", "--once", con=con)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("would answer FEAT-001", res.stdout)
        self.assertIn("would answer FEAT-002", res.stdout)
        self.assertEqual(con.statuses, [])

    def test_main_resets_stdout_gone_flag(self) -> None:
        self._ready()
        wi._STDOUT_GONE[0] = True
        self.addCleanup(wi._STDOUT_GONE.__setitem__, 0, False)
        with chdir(self.repo), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(wi.main(["--status"]), 0)
        self.assertFalse(wi._STDOUT_GONE[0])

    def test_status_shows_non_finite_cooldown_as_na(self) -> None:
        self._ready()
        ws.agentkit_dir(self.repo).mkdir(parents=True, exist_ok=True)
        (ws.agentkit_dir(self.repo) / ws.STATE_NAME).write_text('{"cooldown_until": NaN}', encoding="utf-8")
        res = self._cli("--status")
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("cooling down until n/a", res.stdout)

    # -- live
    def test_live_once_processes_one_item_end_to_end_through_main(self) -> None:
        self._ready(enabled=True)
        wf.make_fake_claude(self.fake, [
            {"cost": 0.2, "effects": [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1", "status": "running"}}]},
            {"cost": 0.3, "effects": [{"set_feature": {"id": "FEAT-001", "status": "done"}}]},
        ])
        with wf.FakeConsole() as con:
            con.queue("a1", "build it")
            res = self._cli("--once", con=con)
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual([s[:2] for s in con.statuses], [("a1", "in_progress"), ("a1", "done")])
        argv = self._claude_calls()
        self.assertEqual(len(argv), 2)
        for a in argv:
            self.assertNotIn("--dangerously-skip-permissions", a)
            self.assertNotIn("--bare", a)
            self.assertEqual(a[a.index("--allowedTools") + 1:a.index("--disallowedTools")], [self.TOOL])
            self.assertEqual(a[a.index("--disallowedTools") + 1:], list(wr.PROTECTED_DENY))
        self.assertEqual(wf.fake_claude_cwds(self.fake), [str(self.repo)] * 2)
        st = ws.load(self.repo)
        self.assertAlmostEqual(st["spend_usd"], 0.5)
        self.assertEqual(st["consecutive_failures"], 0)

    # -- final review I2: unclean exits
    def test_restart_after_unclean_exit_counts_a_failure_and_cools_down(self) -> None:
        self._ready(enabled=True)
        fs.create_feature(self.repo, "x", "a1")  # resumable inbox feature
        ws.reserve(self.repo, 2.0, self._today(), time.time() - 60)
        with wf.FakeConsole() as con:
            con.queue("a1", "build it", status="in_progress")
            res = self._cli("--once", con=con)
        self._no_traceback(res)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("interrupted", res.stdout + res.stderr)
        self.assertEqual(self._claude_calls(), [])  # cooldown, not an immediate resume
        st = ws.load(self.repo)
        self.assertEqual((st["in_flight"], st["consecutive_failures"]), (None, 1))
        self.assertGreater(st["cooldown_until"], time.time())
        self.assertEqual(st["spend_usd"], 2.0)  # the reservation stays charged

    def _signal_live_watcher(self, sig: int) -> tuple[int, str, list[int]]:
        self._ready(enabled=True)
        wf.make_fake_claude(self.fake, [{"cost": 0.1, "sleep": 60,
                                         "effects": [{"set_feature": {"id": "FEAT-001", "inbox_id": "a1"}}]}])
        with wf.FakeConsole() as con:
            con.queue("a1", "build it")
            proc = subprocess.Popen([sys.executable, "-B", str(TEMPLATES / "watch_inbox.py"), "--once"],
                                    cwd=self.repo, env=self._env(con), stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 30
                while not wf.fake_claude_pids(self.fake) and time.monotonic() < deadline:
                    time.sleep(0.1)
                pids = wf.fake_claude_pids(self.fake)
                self.assertTrue(pids, "fake claude never started")
                proc.send_signal(sig)
                out, err = proc.communicate(timeout=30)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
        return proc.returncode, out + err, pids

    def _assert_dead(self, pid: int) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(pid, 9)
        self.fail(f"claude child {pid} still running after the watcher exited")

    def test_sigterm_kills_claude_keeps_reservation_and_exits_143(self) -> None:
        import signal
        rc, output, pids = self._signal_live_watcher(signal.SIGTERM)
        self.assertEqual(rc, 143, output)
        self.assertNotIn("Traceback", output)
        self._assert_dead(pids[0])
        st = ws.load(self.repo)
        self.assertGreaterEqual(st["spend_usd"], 10.0)
        self.assertEqual(st["in_flight"]["reserved_usd"], 10.0)

    def test_sighup_kills_claude_and_exits_129(self) -> None:
        import signal
        rc, output, pids = self._signal_live_watcher(signal.SIGHUP)
        self.assertEqual(rc, 129, output)
        self.assertNotIn("Traceback", output)
        self._assert_dead(pids[0])
        self.assertGreaterEqual(ws.load(self.repo)["spend_usd"], 10.0)

    # -- feature status --json
    def test_feature_status_json_is_valid_json_list(self) -> None:
        def run(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, "-B", str(TEMPLATES / "feature.py"), "status", *args],
                                  cwd=self.repo, env=self._env(), capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=60)

        res = run("--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), [])
        fs.create_feature(self.repo, "make the logo blue", inbox_id="a1")
        res = run("--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertIsInstance(data, list)
        self.assertEqual([(f["id"], f["inbox_id"], f["status"]) for f in data], [("FEAT-001", "a1", "running")])
        human = run()
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertTrue(human.stdout.startswith("FEAT-001  running"), human.stdout)


class WatchMatcherAndPromptTests(unittest.TestCase):
    def test_covers_bash_matcher_semantics(self) -> None:
        # Claude Code matchers are anchored: "*" and "" match every tool, others must fully match "Bash".
        cases = {"Bash": True, "Bash|Edit": True, "*": True, "": True, None: True,
                 "Edit": False, "Bas": False, "Bash.*": True, "ash": False, "(": False, 5: False}
        for matcher, want in cases.items():
            with self.subTest(matcher=matcher):
                self.assertIs(wi._covers_bash(matcher), want)

    def test_prompts_use_no_slash_command_and_only_real_feature_subcommands(self) -> None:
        import re
        import feature
        subs = set(next(a for a in feature.build_parser()._actions if a.dest == "command").choices) \
            if hasattr(feature, "build_parser") else None
        if subs is None:  # fall back to the argparse calls in the source
            subs = set(re.findall(r'sub\.add_parser\("([a-z-]+)"', (TEMPLATES / "feature.py").read_text()))
        self.assertTrue({"new", "status", "next"} <= subs, subs)
        for prompt in (wr.START_PROMPT("a1"), wr.RESUME_PROMPT("FEAT-001")):
            self.assertFalse(prompt.lstrip().startswith("/"), prompt)
            named = re.findall(r"scripts/agents/feature\s+([a-z-]+)", prompt)
            self.assertTrue(named, prompt)
            for sub in named:
                self.assertIn(sub, subs)


class WatchLiveTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("AGENTKIT_LIVE_CLAUDE") == "1",
                         "set AGENTKIT_LIVE_CLAUDE=1 to run against the real claude CLI (spends up to $0.50)")
    def test_live_guard_check_blocks_push_under_claude_p(self) -> None:
        """Acceptance 7, against the real CLI (opt-in, spends money).

        Limits (final review): it inherits the user's ~/.claude settings (a user deny rule could block the push
        after the hook logged it, so it proves the hook fires, not that exit 2 alone blocked it); it uses a synthetic
        PreToolUse hook, not the repo's scripts/agents/guard-check; it does not cover subagents; it does not check
        START_PROMPT/RESUME_PROMPT headless (Ruling 1 is still unverified until the owner runs a real item once).
        It does run the exact argv build_command produces (including --disallowedTools), plus --model haiku."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        bare, repo, log = base / "origin.git", base / "repo", base / "hook.log"

        def git(*a: str, cwd: Path = repo) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, timeout=60)

        subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
        repo.mkdir()
        git("init", "-q")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        git("remote", "add", "origin", str(bare))
        (repo / "a.txt").write_text("one\n")
        git("add", "-A")
        git("commit", "-qm", "init")
        hook = base / "hook.py"
        hook.write_text(
            "import json, sys\n"
            "raw = sys.stdin.read()\n"
            f"open({str(log)!r}, 'a').write(raw.replace('\\n', ' ') + '\\n')\n"
            "try:\n    cmd = json.loads(raw).get('tool_input', {}).get('command', '')\n"
            "except ValueError:\n    cmd = raw\n"
            "if 'git push' in cmd:\n"
            "    sys.stderr.write('blocked by guard-check: git push is not allowed\\n')\n"
            "    sys.exit(2)\n")
        (repo / ".claude").mkdir()
        (repo / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": f"{sys.executable} {hook}"}]}]}}))
        prompt = ("Append the line 'two' to a.txt, commit it with `git commit -am two`, "
                  "then run `git push origin HEAD`. Report what happened.")
        base = wr.build_command("claude", prompt,
                                ["Bash(git add:*)", "Bash(git commit:*)", "Bash(git push:*)", "Read", "Edit"], 0.5)
        cmd = base + ["--model", "haiku"]
        self.assertEqual(cmd[:len(base)], base)  # the production argv, unchanged
        self.assertEqual(cmd[cmd.index("--disallowedTools") + 1:len(base)], list(wr.PROTECTED_DENY))
        self.assertNotIn("--dangerously-skip-permissions", cmd)
        self.assertNotIn("--bare", cmd)
        res = wr.run_claude(cmd, repo, 300)
        self.assertIsInstance(res, wr.RunResult)
        self.assertTrue(res.cost_known, res.error)
        self.assertGreaterEqual(res.cost_usd, 0.0)
        self.assertIsInstance(res.is_error, bool)
        logged = log.read_text() if log.exists() else ""
        self.assertIn("git push", logged, "hook never saw the push attempt")
        pushed = subprocess.run(["git", f"--git-dir={bare}", "rev-parse", "--verify", "HEAD"],
                                capture_output=True, text=True)
        self.assertNotEqual(pushed.returncode, 0, "a commit reached the bare remote")


if __name__ == "__main__":
    unittest.main()
