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


INTAKE = {"problem": "p", "user": "u", "metric": "m", "questions": []}
RESEARCH = {"findings": "competitors have it [assumption]", "sources": []}
BUILD_IT = {"verdict": "BUILD", "rice": {"r": 5, "i": 2, "c": 0.8, "e": 2}, "reason": "demand", "alternative": ""}
DESIGN = {"spec_path": "docs/spec.md", "premortem": "could be slow"}


def task(title: str, risk: str = "Low", depends_on: list[int] | None = None) -> dict:
    return {"title": title, "risk": risk, "depends_on": depends_on or [], "acceptance": [f"{title} works"]}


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

    # ----- driving helpers -----
    def jobs(self) -> list[dict]:
        return json.loads(self.cli("next"))

    def job(self, job_id: str) -> dict:
        for j in self.jobs():
            if j["id"] == job_id:
                return j
        self.fail(f"no job {job_id}")

    def submit(self, job: dict, result: dict) -> subprocess.CompletedProcess[str]:
        path = self.root / ".agentkit" / "result.json"
        path.write_text(json.dumps(result))
        return self.run_cli("submit", job["id"], "--claim", job["claim"], "--result", str(path))

    def ok(self, job: dict, result: dict) -> None:
        res = self.submit(job, result)
        self.assertEqual(res.returncode, 0, res.stderr)

    def state(self, fid: str = "FEAT-001") -> dict:
        return json.loads((self.root / ".agentkit" / "features" / f"{fid}.json").read_text())

    def to_research(self, request: str = "Delivery reports") -> None:
        self.cli("new", request)
        self.ok(self.jobs()[0], INTAKE)

    def to_decision(self) -> None:
        self.to_research()
        for j in self.jobs():
            self.ok(j, RESEARCH)

    def to_plan(self) -> None:
        self.to_decision()
        self.ok(self.jobs()[0], BUILD_IT)
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / "docs" / "spec.md").write_text("# spec")
        for j in self.jobs():
            self.ok(j, DESIGN if j["role"] == "architect" else {"findings": "none blocking"})

    def to_build(self, *tasks: dict) -> None:
        self.to_plan()
        self.ok(self.jobs()[0], {"tasks": list(tasks) or [task("one")]})

    def events(self) -> list[dict]:
        return [json.loads(x) for x in (self.root / "logs" / "events.jsonl").read_text().splitlines()]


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


class Steps(Repo):
    def test_first_job_is_intake(self) -> None:
        self.cli("new", "Delivery reports")
        jobs = self.jobs()
        self.assertEqual([(j["id"], j["role"]) for j in jobs], [("FEAT-001:intake", "product-manager")])
        self.assertEqual(jobs[0]["context"]["request"], "Delivery reports")
        self.assertIn("docs/agent-ecosystem/coaching/product-manager.md", jobs[0]["reads"])

    def test_cannot_submit_later_step(self) -> None:
        self.cli("new", "x")
        job = self.jobs()[0]
        res = self.submit({**job, "id": "FEAT-001:decision"}, BUILD_IT)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.state()["stage"], "intake")

    def test_questions_pause_until_answer(self) -> None:
        self.cli("new", "x")
        self.ok(self.jobs()[0], {**INTAKE, "questions": ["Which channel?"]})
        self.assertEqual(self.jobs(), [])
        self.assertIn("Which channel?", self.cli("status"))
        self.cli("answer", "FEAT-001", "WhatsApp")
        self.assertEqual(self.jobs()[0]["context"]["answers"], ["WhatsApp"])

    def test_research_jobs_are_parallel(self) -> None:
        self.to_research()
        self.assertEqual(sorted(j["role"] for j in self.jobs()), ["cto", "market-analyst", "sales-marketing"])

    def test_claimed_job_not_offered_twice(self) -> None:
        self.cli("new", "x")
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(self.jobs(), [])

    def test_expired_claim_is_reoffered_and_old_claim_refused(self) -> None:
        self.cli("new", "x")
        old = self.jobs()[0]
        state = self.state()
        state["claims"][old["id"]]["expires"] = 0
        (self.root / ".agentkit" / "features" / "FEAT-001.json").write_text(json.dumps(state))
        new = self.jobs()[0]
        self.assertNotEqual(new["claim"], old["claim"])
        self.assertEqual(self.submit(old, INTAKE).returncode, 1)
        self.ok(new, INTAKE)

    def test_incomplete_result_is_refused(self) -> None:
        self.cli("new", "x")
        res = self.submit(self.jobs()[0], {"problem": "p"})
        self.assertEqual(res.returncode, 1)
        self.assertIn("user", res.stderr)

    def test_reject_requires_alternative_and_ends_run(self) -> None:
        self.to_decision()
        job = self.jobs()[0]
        reject = {**BUILD_IT, "verdict": "REJECT"}
        self.assertEqual(self.submit(job, reject).returncode, 1)
        self.ok(job, {**reject, "alternative": "use the export button"})
        self.assertEqual(self.state()["status"], "ended")
        self.assertEqual(self.jobs(), [])
        self.assertIn("use the export button", self.cli("status"))

    def test_needs_info_asks_again_after_answer(self) -> None:
        self.to_decision()
        self.ok(self.jobs()[0], {**BUILD_IT, "verdict": "NEEDS_INFO", "reason": "who pays?"})
        self.cli("answer", "FEAT-001", "the customer")
        self.assertEqual(self.jobs()[0]["id"], "FEAT-001:decision")

    def test_override_needs_terminal(self) -> None:
        self.to_decision()
        self.ok(self.jobs()[0], {**BUILD_IT, "verdict": "LATER"})
        res = self.run_cli("override", "FEAT-001", "build", "--reason", "customer asked")
        self.assertEqual(res.returncode, 1)
        self.assertIn("terminal", res.stderr)
        self.assertEqual(self.state()["status"], "ended")

    def test_override_continues_to_design_and_is_recorded(self) -> None:
        import feature_steps

        self.to_decision()
        self.ok(self.jobs()[0], {**BUILD_IT, "verdict": "LATER"})
        feature_steps.override(self.root, "FEAT-001", "customer asked")
        self.assertEqual(sorted(j["role"] for j in self.jobs()), ["architect", "security", "ui-ux-designer"])
        self.assertIn("customer asked", (self.root / "docs" / "agent-ecosystem" / "decisions.md").read_text())

    def test_disabled_role_is_skipped(self) -> None:
        self.configure(("ui-ux-designer, ", ""), ("reviewer, tester, security, ", ""))
        self.to_decision()
        self.ok(self.jobs()[0], BUILD_IT)
        self.assertEqual(sorted(j["role"] for j in self.jobs()), ["architect", "security"])

    def test_design_needs_a_real_spec_file(self) -> None:
        self.to_decision()
        self.ok(self.jobs()[0], BUILD_IT)
        architect = next(j for j in self.jobs() if j["role"] == "architect")
        self.assertEqual(self.submit(architect, DESIGN).returncode, 1)
        self.assertEqual(self.submit(architect, {**DESIGN, "spec_path": "/etc/hosts"}).returncode, 1)


class Queue(Repo):
    def test_plan_writes_backlog_files(self) -> None:
        self.to_build(task("Send webhook", risk="Medium"))
        text = (self.root / "tasks" / "backlog" / "TASK-001.md").read_text()
        for line in ("# TASK-001: Send webhook", "Risk: Medium", "Owner agent: builder", "- [ ] Send webhook works"):
            self.assertIn(line, text)

    def test_task_ids_do_not_reuse_existing(self) -> None:
        (self.root / "tasks" / "done").mkdir(parents=True)
        (self.root / "tasks" / "done" / "TASK-007.md").write_text("# TASK-007: old\n")
        self.to_build(task("new one"))
        self.assertTrue((self.root / "tasks" / "backlog" / "TASK-008.md").is_file())

    def test_claimed_task_moves_to_in_progress(self) -> None:
        self.to_build(task("one"))
        self.assertEqual([j["id"] for j in self.jobs()], ["TASK-001:build"])
        self.assertIn("Status: in-progress", (self.root / "tasks" / "in-progress" / "TASK-001.md").read_text())
        self.assertFalse((self.root / "tasks" / "backlog" / "TASK-001.md").exists())

    def test_dependency_blocks_job(self) -> None:
        self.to_build(task("base"), task("on top", depends_on=[0]))
        self.assertEqual([j["id"] for j in self.jobs()], ["TASK-001:build"])

    def test_at_most_max_builders_jobs(self) -> None:
        self.to_build(*[task(f"t{n}") for n in range(5)])
        self.assertEqual(len(self.jobs()), 3)
        self.assertEqual(self.jobs(), [])

    def test_dependency_cycle_refused(self) -> None:
        self.to_plan()
        job = self.jobs()[0]
        res = self.submit(job, {"tasks": [task("a", depends_on=[1]), task("b", depends_on=[0])]})
        self.assertEqual(res.returncode, 1)
        self.assertIn("cycle", res.stderr)
        self.assertFalse((self.root / "tasks").exists())

    def test_events_carry_role(self) -> None:
        self.to_build(task("one"))
        self.jobs()
        roles = {(e["agent"], e["task_id"]) for e in self.events()}
        self.assertIn(("product-manager", "FEAT-001"), roles)
        self.assertIn(("manager", "FEAT-001"), roles)
        self.assertIn(("builder", "TASK-001"), roles)
        self.assertIn("`builder`", (self.root / "logs" / "discussions" / "TASK-001.md").read_text())


if __name__ == "__main__":
    unittest.main()
