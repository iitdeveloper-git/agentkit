#!/usr/bin/env python3
"""Unit tests for the AgentKit feature engine, on temporary git repositories."""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "plugins" / "agentkit" / "skills" / "agent-ecosystem-setup"
TEMPLATES = SKILL / "templates"
sys.path.insert(0, str(TEMPLATES))

import feature_config as fc  # noqa: E402

PASSING_TEST = "python3 -c \"import pathlib,sys; sys.exit(pathlib.Path('BROKEN').exists())\""


class Repo(unittest.TestCase):
    """A temporary project with the engine installed, on branch `dev`."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {
            **os.environ,
            "AGENTKIT_DISABLE_BG": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        }
        for key in ("AGENT_ROLE", "AGENT_TASK_ID", "AGENT_SESSION_ID", "AGENTKIT_CONSOLE_URL"):
            self.env.pop(key, None)
        self.git("init", "-q", "-b", "main")
        agents = self.root / "scripts" / "agents"
        agents.mkdir(parents=True)
        for src in TEMPLATES.glob("feature_*.py"):
            shutil.copy(src, agents / src.name)
        shutil.copy(TEMPLATES / "telemetry_outbox.py", agents / "telemetry_outbox.py")
        for src, dst in (("feature.py", "feature"), ("log_event.py", "log-event")):
            if (TEMPLATES / src).exists():
                shutil.copy(TEMPLATES / src, agents / dst)
                (agents / dst).chmod(0o755)
        self.configure()
        (self.root / ".gitignore").write_text(".agentkit/\n.worktrees/\nlogs/events.jsonl\n__pycache__/\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")
        self.git("checkout", "-qb", "dev")

    def configure(self, *replacements: tuple[str, str]) -> None:
        text = (TEMPLATES / "ecosystem.yaml").read_text()
        text = text.replace('test: "pytest -q"', "test: " + json.dumps(PASSING_TEST))
        text = text.replace('lint: "ruff check ."', 'lint: ""').replace('typecheck: "mypy ."', 'typecheck: ""')
        text = text.replace("provider: github            # github | gitlab", "provider: none              # github | gitlab")
        for old, new in replacements:
            assert old in text, old
            text = text.replace(old, new)
        (self.root / "ecosystem.yaml").write_text(text)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.root, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def run_cli(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(self.root / "scripts" / "agents" / "feature"), *args],
                              cwd=cwd or self.root, env=self.env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    def cli(self, *args: str) -> str:
        res = self.run_cli(*args)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout


class ConfigAndState(Repo):
    def test_load_config_reads_template(self) -> None:
        shutil.copy(TEMPLATES / "ecosystem.yaml", self.root / "ecosystem.yaml")
        cfg = fc.load_config(self.root)
        self.assertEqual((cfg.integration_branch, cfg.default_branch), ("dev", "main"))
        self.assertEqual((cfg.max_builders, cfg.max_retries, cfg.level, cfg.mode), (3, 3, "C", "gated"))
        self.assertEqual((cfg.test_cmd, cfg.hosting, cfg.has_ci), ("pytest -q", "github", True))
        self.assertIn("ui-ux-designer", cfg.roles)
        self.assertIn(".github/workflows/", cfg.enforcement_paths)

    def test_missing_config_exits_nonzero(self) -> None:
        (self.root / "ecosystem.yaml").unlink()
        res = self.run_cli("new", "x")
        self.assertEqual(res.returncode, 1)
        self.assertIn("ecosystem.yaml", res.stderr)

    def test_new_numbers_features(self) -> None:
        self.assertEqual(self.cli("new", "one").strip(), "FEAT-001")
        self.assertEqual(self.cli("new", "two").strip(), "FEAT-002")
        self.assertIn("FEAT-002", self.cli("status"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_concurrent_new_gives_unique_ids(self) -> None:
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            ids = list(pool.map(lambda n: self.cli("new", f"f{n}").strip(), range(8)))
        self.assertEqual(len(set(ids)), 8)

    def test_corrupt_state_exits_nonzero(self) -> None:
        self.cli("new", "one")
        (self.root / ".agentkit" / "features" / "FEAT-001.json").write_text("{not json")
        res = self.run_cli("status")
        self.assertEqual(res.returncode, 1)
        self.assertIn("FEAT-001", res.stderr)


if __name__ == "__main__":
    unittest.main()
