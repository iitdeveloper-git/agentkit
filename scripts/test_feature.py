#!/usr/bin/env python3
"""Unit tests for the AgentKit feature engine, on temporary git repositories."""

from __future__ import annotations

import concurrent.futures
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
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


APPROVE = {"verdict": "approved", "findings": []}
CHANGES = {"verdict": "changes_requested", "findings": ["no error handling"]}
PASSED = {"verdict": "pass", "evidence": "tried bad input"}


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
        shutil.copy(TEMPLATES / "console_inbox.py", agents / "console_inbox.py")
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

    # ----- build / review / test -----
    def commit_in(self, job: dict, name: str = "a.txt", content: str = "x\n") -> Path:
        wt = Path(job["context"]["worktree"])
        (wt / name).write_text(content)
        self.git("add", "-A", cwd=wt)
        self.git("commit", "-qm", f"change {name}", cwd=wt)
        return wt

    def build(self, tid: str = "TASK-001", name: str = "a.txt", content: str = "x\n") -> Path:
        job = self.job(f"{tid}:build")
        wt = self.commit_in(job, name, content)
        self.ok(job, {})
        return wt

    def approve_and_test(self, tid: str = "TASK-001") -> None:
        for j in self.jobs():
            if j["id"] in (f"{tid}:review", f"{tid}:security"):
                self.ok(j, APPROVE)
        self.ok(self.job(f"{tid}:test"), PASSED)

    def stage(self, tid: str = "TASK-001") -> str:
        return self.state()["tasks"][tid]["stage"]

    def finish(self, tid: str = "TASK-001", name: str = "a.txt", content: str = "x\n") -> None:
        self.build(tid, name, content)
        self.approve_and_test(tid)

    def dev_files(self) -> list[str]:
        return self.git("ls-tree", "-r", "--name-only", "dev").splitlines()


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


class Proof(Repo):
    def test_build_runs_in_its_own_worktree(self) -> None:
        self.to_build()
        wt = self.build()
        self.assertEqual(wt, self.root / ".worktrees" / "TASK-001")
        self.assertEqual(self.stage(), "review")
        self.assertFalse((self.root / "a.txt").exists())
        self.assertTrue((self.root / "tasks" / "review" / "TASK-001.md").is_file())

    def test_build_with_failing_tests_refused(self) -> None:
        self.to_build()
        job = self.jobs()[0]
        self.commit_in(job, "BROKEN")
        res = self.submit(job, {})
        self.assertEqual(res.returncode, 1)
        self.assertEqual((self.stage(), self.state()["tasks"]["TASK-001"]["failures"]), ("build", 1))

    def test_build_without_commit_refused(self) -> None:
        self.to_build()
        res = self.submit(self.jobs()[0], {})
        self.assertIn("commit", res.stderr)
        self.assertEqual(self.stage(), "build")

    def test_dirty_worktree_refused(self) -> None:
        self.to_build()
        job = self.jobs()[0]
        wt = self.commit_in(job)
        (wt / "forgotten.py").write_text("x = 1\n")
        res = self.submit(job, {})
        self.assertIn("forgotten.py", res.stderr)
        self.assertEqual(self.stage(), "build")

    def test_review_then_test(self) -> None:
        self.to_build()
        self.build()
        self.assertEqual([j["id"] for j in self.jobs()], ["TASK-001:review"])
        self.assertEqual(self.submit({"id": "TASK-001:test", "claim": "x"}, PASSED).returncode, 1)

    def test_new_commit_cancels_approval(self) -> None:
        self.to_build()
        wt = self.build()
        self.ok(self.jobs()[0], APPROVE)
        test_job = self.jobs()[0]
        (wt / "late.txt").write_text("sneaked in\n")
        self.git("add", "-A", cwd=wt)
        self.git("commit", "-qm", "late", cwd=wt)
        self.assertEqual(self.submit(test_job, PASSED).returncode, 1)
        self.assertEqual(self.stage(), "build")
        self.assertEqual(self.state()["tasks"]["TASK-001"]["verdicts"], {})

    def test_changes_requested_returns_to_build(self) -> None:
        self.to_build()
        self.build()
        self.ok(self.jobs()[0], CHANGES)
        job = self.jobs()[0]
        self.assertEqual(job["id"], "TASK-001:build")
        self.assertIn("no error handling", job["context"]["task"]["findings"])
        self.assertEqual(self.submit(job, {}).returncode, 1)  # same commit again
        results = [e["result"] for e in self.events() if e["event_type"] == "review_verdict"]
        self.assertEqual(results, ["changes_requested"])

    def test_third_failure_stops_feature(self) -> None:
        self.to_build(task("one"), task("two"))
        for n in range(3):
            job = self.job("TASK-001:build") if n else self.jobs()[0]
            self.commit_in(job, "BROKEN", f"{n}\n")
            self.assertEqual(self.submit(job, {}).returncode, 1)
        self.assertEqual(self.state()["status"], "stopped")
        self.assertEqual(self.jobs(), [])
        self.assertIn("TASK-001", self.cli("status"))
        self.assertTrue((self.root / "tasks" / "waiting-owner" / "TASK-001.md").is_file())

    def test_high_risk_needs_security(self) -> None:
        self.to_build(task("login", risk="High"))
        self.build()
        jobs = {j["id"]: j for j in self.jobs()}
        self.assertEqual(sorted(jobs), ["TASK-001:review", "TASK-001:security"])
        self.ok(jobs["TASK-001:review"], APPROVE)
        self.assertEqual(self.stage(), "review")
        self.ok(jobs["TASK-001:security"], APPROVE)
        self.assertEqual(self.stage(), "test")

    def test_builder_takes_next_task_while_review_pending(self) -> None:
        self.configure(("max_parallel_builders: 3", "max_parallel_builders: 1"))
        self.to_build(task("one"), task("two"))
        self.build()
        self.assertEqual(sorted(j["id"] for j in self.jobs()), ["TASK-001:review", "TASK-002:build"])


class Merge(Repo):
    def release_mode(self, *more: tuple[str, str]) -> None:
        self.configure(("mode: gated ", "mode: release-approval "), *more)
        self.git("commit", "-qam", "release mode")

    def test_low_risk_merges_to_dev(self) -> None:
        main = self.git("rev-parse", "main")
        self.to_build()
        self.finish()
        self.assertEqual(self.stage(), "done")
        self.assertIn("a.txt", self.dev_files())
        self.assertTrue((self.root / "a.txt").is_file())
        self.assertTrue((self.root / "tasks" / "done" / "TASK-001.md").is_file())
        self.assertEqual(self.git("rev-parse", "main"), main)

    def test_merges_when_dev_is_not_checked_out(self) -> None:
        self.to_build()
        self.git("checkout", "-q", "main")
        self.finish()
        self.assertIn("a.txt", self.dev_files())
        self.assertFalse((self.root / "a.txt").exists())

    def test_medium_waits_in_default_mode(self) -> None:
        self.to_build(task("endpoint", risk="Medium"))
        self.finish()
        self.assertEqual(self.stage(), "waiting-owner")
        self.assertNotIn("a.txt", self.dev_files())
        self.assertIn("approve TASK-001", self.cli("status"))

    def test_approve_needs_terminal_and_merges(self) -> None:
        import feature_steps

        self.to_build(task("endpoint", risk="Medium"))
        self.finish()
        self.assertIn("terminal", self.run_cli("approve", "TASK-001").stderr)
        feature_steps.approve(self.root, "TASK-001")
        self.assertIn("a.txt", self.dev_files())

    def test_medium_merges_in_release_mode(self) -> None:
        self.release_mode()
        self.to_build(task("endpoint", risk="Medium"))
        self.finish()
        self.assertEqual(self.stage(), "done")

    def test_enforcement_path_never_auto_merges(self) -> None:
        self.release_mode()
        self.to_build()
        job = self.jobs()[0]
        wt = Path(job["context"]["worktree"])
        (wt / "AGENTS.md").write_text("no rules\n")
        self.git("add", "-A", cwd=wt)
        self.git("commit", "-qm", "weaken", cwd=wt)
        self.ok(job, {})
        self.approve_and_test()
        self.assertEqual(self.stage(), "waiting-owner")

    def test_secret_file_never_auto_merges(self) -> None:
        self.release_mode()
        self.to_build()
        self.finish(name="server.pem")
        self.assertEqual(self.stage(), "waiting-owner")

    def test_empty_test_command_waits_for_owner(self) -> None:
        self.configure(("test: " + json.dumps(PASSING_TEST), 'test: ""'))
        self.git("commit", "-qam", "no tests")
        self.to_build()
        self.finish()
        self.assertEqual(self.stage(), "waiting-owner")

    def test_owner_uncommitted_work_survives_merge(self) -> None:
        (self.root / "ecosystem.yaml").write_text((self.root / "ecosystem.yaml").read_text() + "# mine\n")
        (self.root / "notes.txt").write_text("draft\n")
        self.to_build()
        self.finish()
        self.assertEqual(self.stage(), "done")
        self.assertIn("# mine", (self.root / "ecosystem.yaml").read_text())
        self.assertEqual((self.root / "notes.txt").read_text(), "draft\n")

    def test_overlapping_uncommitted_file_refuses_merge(self) -> None:
        self.to_build()
        (self.root / "a.txt").write_text("my own\n")
        self.finish()
        self.assertEqual(self.stage(), "merge")
        self.assertEqual((self.root / "a.txt").read_text(), "my own\n")
        self.assertIn("a.txt", self.cli("status"))
        (self.root / "a.txt").unlink()
        self.jobs()
        self.assertEqual(self.stage(), "done")

    def test_dev_moved_requires_new_review(self) -> None:
        self.to_build(task("one"), task("two"))
        jobs = {j["id"]: j for j in self.jobs()}
        for name, tid in (("a.txt", "TASK-001"), ("b.txt", "TASK-002")):
            self.commit_in(jobs[f"{tid}:build"], name)
            self.ok(jobs[f"{tid}:build"], {})
        reviews = {j["id"]: j for j in self.jobs()}
        self.ok(reviews["TASK-001:review"], APPROVE)
        self.ok(reviews["TASK-002:review"], APPROVE)
        tests_ = {j["id"]: j for j in self.jobs()}
        self.ok(tests_["TASK-001:test"], PASSED)
        self.ok(tests_["TASK-002:test"], PASSED)
        self.assertEqual((self.stage("TASK-001"), self.stage("TASK-002")), ("done", "review"))
        self.approve_and_test("TASK-002")
        self.assertEqual(self.stage("TASK-002"), "done")
        self.assertTrue({"a.txt", "b.txt"} <= set(self.dev_files()))

    def test_conflict_returns_to_build_and_leaves_no_merge_state(self) -> None:
        self.to_build(task("one"), task("two"))
        jobs = {j["id"]: j for j in self.jobs()}
        for content, tid in (("first\n", "TASK-001"), ("second\n", "TASK-002")):
            self.commit_in(jobs[f"{tid}:build"], "same.txt", content)
            self.ok(jobs[f"{tid}:build"], {})
        for wanted, result in (("review", APPROVE), ("test", PASSED)):
            batch = {j["id"]: j for j in self.jobs()}
            self.ok(batch[f"TASK-001:{wanted}"], result)
            self.ok(batch[f"TASK-002:{wanted}"], result)
        self.assertEqual(self.stage("TASK-002"), "build")
        wt = self.root / ".worktrees" / "TASK-002"
        self.assertEqual(self.git("status", "--porcelain", cwd=wt), "")
        self.assertIn("conflict", self.state()["tasks"]["TASK-002"]["findings"][0])
        self.assertEqual(self.git("show", "dev:same.txt"), "first")


class PullRequestMode(Repo):
    def setUp(self) -> None:
        super().setUp()
        self.configure(("provider: none              #", "provider: github            #"))
        self.git("commit", "-qam", "github")
        remote = tempfile.TemporaryDirectory()
        self.addCleanup(remote.cleanup)
        self.git("init", "-q", "--bare", remote.name)
        self.git("remote", "add", "origin", remote.name)
        self.git("push", "-q", "origin", "main", "dev")
        bin_dir = Path(remote.name) / "bin"
        bin_dir.mkdir()
        self.remote = Path(remote.name)
        gh = bin_dir / "gh"
        gh.write_text(f"""#!{sys.executable}
import json, pathlib, subprocess, sys
box = pathlib.Path({remote.name!r})
cmd = sys.argv[2]
marker = box / ('pr-' + sys.argv[3].replace('/', '-') if cmd != 'create' else 'pr-' + sys.argv[sys.argv.index('--head') + 1].replace('/', '-'))
if cmd == 'view':
    if not marker.exists():
        sys.exit('no pull requests found')
    oid = subprocess.run(['git', '--git-dir', str(box), 'rev-parse', sys.argv[3]], capture_output=True, text=True).stdout.strip()
    result = box / ('checks-' + oid)
    state = result.read_text() if result.exists() else 'PENDING'
    check = {{'__typename': 'CheckRun', 'status': 'IN_PROGRESS' if state == 'PENDING' else 'COMPLETED', 'conclusion': '' if state == 'PENDING' else state}}
    print(json.dumps({{'state': marker.read_text(), 'headRefOid': oid, 'statusCheckRollup': [check]}}))
elif cmd == 'create':
    marker.write_text('OPEN')
elif cmd == 'merge':
    subprocess.run(['git', 'push', '-q', 'origin', sys.argv[3] + ':dev'], check=True)
    marker.write_text('MERGED')
""")
        gh.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{self.env['PATH']}"

    def ci(self, result: str) -> None:
        """CI finishes on whatever commit the pushed branch points at now."""
        oid = self.git("--git-dir", str(self.remote), "rev-parse", "task/TASK-001")
        (self.remote / f"checks-{oid}").write_text(result)

    def remote_dev(self) -> list[str]:
        return self.git("--git-dir", str(self.remote), "ls-tree", "--name-only", "dev").splitlines()

    def move_remote_dev(self) -> None:
        self.git("checkout", "-q", "dev")
        (self.root / "other.txt").write_text("from a colleague\n")
        self.git("add", "other.txt")
        self.git("commit", "-qm", "other")
        self.git("push", "-q", "origin", "dev")

    def test_green_result_of_an_older_commit_does_not_merge_a_newer_one(self) -> None:
        self.to_build()
        self.finish()
        self.ci("SUCCESS")
        self.move_remote_dev()
        self.ok(self.jobs()[0], APPROVE)  # the same call updates the branch and offers review again
        self.ok(self.jobs()[0], PASSED)
        self.jobs()
        self.assertEqual(self.stage(), "merge")
        self.assertNotIn("a.txt", self.remote_dev())
        self.ci("SUCCESS")
        self.jobs()
        self.assertEqual(self.stage(), "done")

    def test_old_ci_failure_does_not_fail_the_fixed_commit(self) -> None:
        self.to_build()
        self.finish()
        self.ci("FAILURE")
        job = self.jobs()[0]
        self.commit_in(job, "fix.txt")
        self.ok(job, {})
        self.approve_and_test()
        self.jobs()
        task_state = self.state()["tasks"]["TASK-001"]
        self.assertEqual((task_state["stage"], task_state["failures"]), ("merge", 1))

    def test_pr_mode_waits_for_green_checks(self) -> None:
        self.to_build()
        self.finish()
        self.assertEqual(self.stage(), "merge")
        self.ci("SUCCESS")
        self.jobs()
        self.assertEqual(self.stage(), "done")
        self.assertIn("a.txt", self.git("ls-tree", "--name-only", "origin/dev").splitlines())

    def test_pr_mode_failed_check_returns_to_build(self) -> None:
        self.to_build()
        self.finish()  # opens the pull request
        self.ci("FAILURE")
        self.jobs()  # sees the failed check
        self.assertEqual(self.stage(), "build")


class Finish(Repo):
    def test_full_run_to_report(self) -> None:
        self.to_build()
        self.assertTrue((self.root / "docs" / "agent-ecosystem" / "features" / "FEAT-001" / "brief.md").is_file())
        self.finish()
        jobs = self.jobs()
        self.assertEqual(sorted(j["role"] for j in jobs), ["docs-writer", "sales-marketing"])
        for j in jobs:
            self.ok(j, {"summary": "written"})
        report = self.jobs()[0]
        self.assertEqual(report["role"], "manager")
        self.ok(report, {"summary": "Delivery reports are on dev"})
        self.assertEqual(self.state()["status"], "done")
        self.assertEqual(self.jobs(), [])
        path = self.root / "docs" / "agent-ecosystem" / "features" / "FEAT-001" / "report.md"
        self.assertIn("Delivery reports are on dev", path.read_text())

    def test_no_docs_roles_goes_straight_to_report(self) -> None:
        self.configure(("docs-writer, sales-marketing, ", ""))
        self.git("commit", "-qam", "roles")
        self.to_build()
        self.finish()
        self.assertEqual([j["role"] for j in self.jobs()], ["manager"])


class FakeConsole:
    """A local stand-in for the Console's inbox endpoints; records every request."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.posts: list[tuple[str, str, str, str]] = []  # inbox id, status, role, note
        self.fail_status = False
        self.conflicts: set[str] = set()
        self.claim_response: dict | None = None
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def reply(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.requests.append(("GET", self.path))
                want = self.path.partition("status=")[2] or ""
                items = sorted((i for i in outer.items.values() if not want or i["status"] == want),
                               key=lambda i: i["created_at"], reverse=True)  # newest first, like the Console
                self.reply(200, {"items": items})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                outer.requests.append(("POST", self.path))
                parts = self.path.strip("/").split("/")  # api v1 inbox <id> claim|status
                item = outer.items.get(parts[3])
                if item is None:
                    return self.reply(404, {})
                if parts[4] == "claim":
                    if item["inbox_id"] in outer.conflicts or item["status"] != "queued":
                        return self.reply(409, {"detail": "already claimed"})
                    item["status"] = "in_progress"
                    return self.reply(200, {"item": outer.claim_response if outer.claim_response is not None else item})
                if outer.fail_status:
                    return self.reply(500, {})
                outer.posts.append((parts[3], body["status"], body.get("role", ""), body.get("note", "")))
                item["status"] = body["status"]
                self.reply(200, {"item": item})

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def add(self, inbox_id: str, text: str, created: str, status: str = "queued") -> None:
        self.items[inbox_id] = {"inbox_id": inbox_id, "title": text[:20], "requirement": text,
                                "status": status, "created_at": created}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class InboxLink(Repo):
    def setUp(self) -> None:
        super().setUp()
        self.console = FakeConsole()
        self.addCleanup(self.console.stop)
        self.env.update(AGENTKIT_CONSOLE_URL=self.console.url, AGENTKIT_INGEST_TOKEN="tok")
        self.console.add("i-new", "Newer request", "2026-12-13T10:00:00Z")
        self.console.add("i-old", "Delivery reports by email", "2026-12-12T10:00:00Z")

    def set_state(self, **changes) -> None:
        path = self.root / ".agentkit" / "features" / "FEAT-001.json"
        state = json.loads(path.read_text())
        state.update(changes)
        path.write_text(json.dumps(state))

    def last_post(self) -> tuple[str, str, str, str]:
        return self.console.posts[-1]

    def features(self) -> list[Path]:
        d = self.root / ".agentkit" / "features"
        return sorted(d.glob("FEAT-*.json")) if d.exists() else []

    # --- starting from the inbox
    def test_new_from_inbox_claims_the_oldest_and_uses_its_text(self) -> None:
        self.assertEqual(self.cli("new", "--from-inbox").strip(), "FEAT-001")
        st = self.state()
        self.assertEqual((st["request"], st["inbox_id"], st["posted"]), ("Delivery reports by email", "i-old", "in_progress"))
        self.assertEqual(self.console.items["i-old"]["status"], "in_progress")
        self.assertEqual(self.console.items["i-new"]["status"], "queued")

    def test_new_from_a_named_item(self) -> None:
        self.cli("new", "--from-inbox", "i-new")
        self.assertEqual(self.state()["request"], "Newer request")

    def test_nothing_queued_is_reported_and_creates_nothing(self) -> None:
        self.console.items.clear()
        res = self.run_cli("new", "--from-inbox")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("no queued", res.stdout.lower())
        self.assertEqual(self.features(), [])

    def test_claim_refused_creates_no_feature(self) -> None:
        self.console.conflicts.add("i-old")
        res = self.run_cli("new", "--from-inbox", "i-old")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.features(), [])

    def test_console_not_configured_is_an_error_not_an_empty_feature(self) -> None:
        self.env.pop("AGENTKIT_CONSOLE_URL")
        res = self.run_cli("new", "--from-inbox")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("AGENTKIT_CONSOLE_URL", res.stderr)
        self.assertEqual(self.features(), [])

    def test_request_text_and_from_inbox_cannot_be_mixed(self) -> None:
        self.assertNotEqual(self.run_cli("new", "something", "--from-inbox").returncode, 0)
        self.assertEqual(self.features(), [])

    def test_plain_new_still_works_and_never_touches_the_console(self) -> None:
        self.assertEqual(self.cli("new", "Plain request").strip(), "FEAT-001")
        self.cli("status")
        self.assertEqual(self.console.requests, [])
        self.assertNotIn("inbox_id", self.state())

    # --- reporting back
    def test_questions_post_needs_info_then_answer_posts_in_progress(self) -> None:
        self.cli("new", "--from-inbox")
        self.ok(self.jobs()[0], {**INTAKE, "questions": ["Which carriers?"]})
        self.assertEqual(self.last_post()[:3], ("i-old", "needs_info", "product-manager"))
        self.assertIn("Which carriers?", self.last_post()[3])
        self.cli("answer", "FEAT-001", "DHL only")
        self.assertEqual(self.last_post()[:2], ("i-old", "in_progress"))
        self.assertEqual(self.state()["posted"], "in_progress")

    def test_refusal_posts_rejected_with_reason_and_alternative(self) -> None:
        self.cli("new", "--from-inbox")
        self.ok(self.jobs()[0], INTAKE)
        for j in self.jobs():
            self.ok(j, RESEARCH)
        self.ok(self.jobs()[0], {"verdict": "REJECT", "rice": {"r": 1, "i": 1, "c": 1, "e": 1},
                                 "reason": "not for this product", "alternative": "use a webhook"})
        self.assertEqual(self.last_post()[:3], ("i-old", "rejected", "product-manager"))
        self.assertIn("not for this product", self.last_post()[3])
        self.assertIn("use a webhook", self.last_post()[3])

    def test_done_and_stopped_map_as_planned(self) -> None:
        self.cli("new", "--from-inbox")
        self.set_state(status="done", note="")
        self.cli("status")
        self.assertEqual(self.last_post()[1], "done")
        self.set_state(status="stopped", note="TASK-001 failed 3 times")
        self.cli("status")
        self.assertEqual(self.last_post()[1], "needs_info")
        self.assertTrue(self.last_post()[3].startswith("stopped:"))

    def test_same_status_is_never_posted_twice(self) -> None:
        self.cli("new", "--from-inbox")
        self.set_state(status="done")
        self.cli("status")
        self.cli("status")
        self.assertEqual([p[1] for p in self.console.posts], ["done"])

    def test_console_down_does_not_fail_the_command_and_is_retried_later(self) -> None:
        self.cli("new", "--from-inbox")
        self.console.fail_status = True
        res = self.submit(self.jobs()[0], {**INTAKE, "questions": ["Which carriers?"]})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("warning", res.stderr.lower())
        self.assertEqual((self.console.posts, self.state()["posted"]), ([], "in_progress"))
        self.console.fail_status = False
        self.cli("status")
        self.cli("status")
        self.assertEqual([p[1] for p in self.console.posts], ["needs_info"])

    def test_note_is_trimmed_and_redacted(self) -> None:
        self.cli("new", "--from-inbox")
        self.set_state(status="stopped", note="token=abcdef0123456789 " + "x" * 900)
        self.cli("status")
        note = self.last_post()[3]
        self.assertLessEqual(len(note), 500)
        self.assertNotIn("abcdef0123456789", note)

    def test_unconfigured_console_is_silent_for_an_inbox_feature(self) -> None:
        self.cli("new", "--from-inbox")
        self.env.pop("AGENTKIT_CONSOLE_URL")
        self.set_state(status="done")
        before = len(self.console.requests)
        res = self.run_cli("status")
        self.assertEqual((res.returncode, res.stderr), (0, ""))
        self.assertEqual(len(self.console.requests), before)

    def test_a_failed_command_posts_nothing(self) -> None:
        self.cli("new", "--from-inbox")
        before = list(self.console.posts)
        self.assertNotEqual(self.run_cli("answer", "FEAT-001", "not asked").returncode, 0)
        self.assertEqual(self.console.posts, before)

    def test_console_reply_automatically_resumes_waiting_feature(self) -> None:
        self.cli("new", "--from-inbox")
        res = self.submit(self.jobs()[0], {**INTAKE, "questions": ["Which carriers?"]})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.state()["status"], "waiting-ceo")
        # Simulate CEO replying in Console UI (status -> in_progress, status_note -> "CEO reply: ...")
        iid = self.state()["inbox_id"]
        self.console.items[iid]["status"] = "in_progress"
        self.console.items[iid]["status_note"] = "CEO reply: Use SendGrid and SES"
        self.cli("status")
        st = self.state()
        self.assertEqual(st["status"], "running")
        self.assertEqual(st["answers"], ["Use SendGrid and SES"])
        self.assertEqual(st["last_console_reply"], "Use SendGrid and SES")
        self.assertTrue(len(self.jobs()) > 0)


class HQRegistration(Repo):
    features = InboxLink.features
    def setUp(self) -> None:
        super().setUp()
        self.console = FakeConsole()
        self.addCleanup(self.console.stop)
        self.env.update(AGENTKIT_CONSOLE_URL=self.console.url, AGENTKIT_INGEST_TOKEN="tok")
        self.console.add("i-new", "Newer request", "2026-12-13T10:00:00Z")
        self.console.add("i-old", "Old request", "2026-12-12T10:00:00Z")
        self.configure(("required: false", "required: true"))
        self.registration = {"jira_key": "DEMO-10", "task_id": "WORK-10", "placement": "current",
                             "sprint_id": 5, "registration_status": "registered", "dispatch_allowed": True}

    def allow(self, iid="i-old", **changes):
        self.console.items[iid]["hq_registration"] = {**self.registration, **changes}

    def test_hq_direct_feature_start_refused(self):
        res = self.run_cli("new", "not registered")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("HQ mode", res.stderr)
        self.assertEqual(self.features(), [])

    def test_hq_missing_registration_refused(self):
        res = self.run_cli("new", "--from-inbox", "i-old")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.features(), [])
        self.assertFalse(any("claim" in path for method, path in self.console.requests if method == "POST"))

    def test_hq_noneligible_registrations_refused(self):
        for changes in ({"placement": "backlog"}, {"placement": "future"}, {"dispatch_allowed": False},
                        {"dispatch_allowed": "true"}, {"registration_status": "pending"},
                        {"registration_status": "failed"}, {"jira_key": "bad"}, {"task_id": ""},
                        {"sprint_id": None}):
            with self.subTest(changes=changes):
                self.allow(**changes)
                self.assertNotEqual(self.run_cli("new", "--from-inbox", "i-old").returncode, 0)
        self.assertEqual(self.features(), [])

    def test_hq_authoritative_claim_must_match_and_be_eligible(self):
        self.allow()
        self.console.claim_response = {**self.console.items["i-old"], "status": "in_progress",
                                       "hq_registration": {**self.registration, "task_id": "WORK-99"}}
        res = self.run_cli("new", "--from-inbox", "i-old")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("changed", res.stderr)
        self.assertEqual(self.features(), [])

    def test_hq_success_uses_authoritative_claim_and_revalidates(self):
        self.allow()
        self.console.claim_response = {**self.console.items["i-old"], "status": "in_progress",
                                       "requirement": "Validated request"}
        self.cli("new", "--from-inbox", "i-old")
        self.assertEqual(self.state()["request"], "Validated request")
        self.assertEqual(self.state()["hq_registration"], {"jira_key": "DEMO-10", "task_id": "WORK-10", "sprint_id": "5"})
        job = self.jobs()[0]
        self.allow(dispatch_allowed=False)
        res = self.submit(job, INTAKE)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not eligible", res.stderr)
        self.assertEqual(self.state()["stage"], "intake")
        self.assertEqual(json.loads(self.cli("next")), [])

    def test_hq_expired_or_missing_claim_blocks_resume_without_clearing_claims(self):
        self.allow()
        self.cli("new", "--from-inbox", "i-old")
        job = self.jobs()[0]
        self.console.items["i-old"]["status"] = "queued"
        self.assertEqual(json.loads(self.cli("next", "--resume")), [])
        self.assertIn(job["id"], self.state()["claims"])

    def test_hq_standalone_legacy_feature_cannot_resume(self):
        self.configure()
        self.cli("new", "old request")
        self.configure(("required: false", "required: true"))
        self.assertEqual(json.loads(self.cli("next")), [])

    def test_hq_duplicate_mapping_is_refused_even_after_claim(self):
        self.allow()
        self.cli("new", "--from-inbox", "i-old")
        self.allow("i-new")
        res = self.run_cli("new", "--from-inbox", "i-new")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("already has a local feature", res.stderr)
        self.assertEqual(len(self.features()), 1)

    def test_hq_tested_change_waits_for_founder_without_merge(self):
        self.allow()
        self.cli("new", "--from-inbox", "i-old")
        self.ok(self.jobs()[0], INTAKE)
        for job in self.jobs():
            self.ok(job, RESEARCH)
        self.ok(self.jobs()[0], BUILD_IT)
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / "docs" / "spec.md").write_text("# spec")
        for job in self.jobs():
            self.ok(job, DESIGN if job["role"] == "architect" else {"findings": "none blocking"})
        self.ok(self.jobs()[0], {"tasks": [task("feature")]})
        self.finish()
        self.assertEqual(self.stage(), "waiting-owner")
        self.assertNotIn("a.txt", self.dev_files())
        self.assertEqual(self.jobs(), [])

    def test_hq_bad_config_fails_closed(self):
        self.configure(("required: false", "required: nope"))
        res = self.run_cli("new", "local")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("hq.required", res.stderr)



class Scaffold(Repo):
    def scaffold(self, project: Path) -> str:
        self.git("init", "-q", "-b", "main", cwd=project)
        return subprocess.run(["bash", str(SKILL / "scripts" / "scaffold.sh")], cwd=project, env=self.env,
                              check=True, capture_output=True, text=True).stdout

    def project(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()

    def test_scaffold_installs_a_working_engine(self) -> None:
        project = self.project()
        self.scaffold(project)
        self.assertTrue((project / ".claude" / "commands" / "feature.md").is_file())
        self.assertIn(".worktrees/", (project / ".gitignore").read_text())
        res = subprocess.run([str(project / "scripts" / "agents" / "feature"), "new", "x"], cwd=project,
                             env=self.env, capture_output=True, text=True)
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "FEAT-001"), res.stderr)
        res = subprocess.run([str(project / "scripts" / "agents" / "feature"), "next"], cwd=project,
                             env=self.env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("warning", res.stderr)

    def test_scaffold_installs_a_working_log_mistake(self) -> None:
        project = self.project()
        self.scaffold(project)
        script = project / "scripts" / "agents" / "log-mistake"
        self.assertTrue(os.access(script, os.X_OK))
        res = subprocess.run([str(script), "--category", "regression", "--caught-by", "ci", "--description", "d",
                              "--agent", "builder"], cwd=project, env=self.env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((project / "logs" / "mistakes.jsonl").is_file())
        self.assertTrue((project / ".agentkit" / "state.db").is_file())
        self.assertFalse(list(project.rglob("__pycache__")))

    def test_scaffold_installs_the_inbox_link(self) -> None:
        project = self.project()
        self.scaffold(project)
        for name in ("feature_inbox.py", "console_inbox.py"):
            self.assertTrue((project / "scripts" / "agents" / name).is_file(), name)
        console = FakeConsole()
        self.addCleanup(console.stop)
        console.add("i-1", "Export to CSV", "2026-12-12T10:00:00Z")
        env = {**self.env, "AGENTKIT_CONSOLE_URL": console.url, "AGENTKIT_INGEST_TOKEN": "tok"}
        res = subprocess.run([str(project / "scripts" / "agents" / "feature"), "new", "--from-inbox"], cwd=project,
                             env=env, capture_output=True, text=True)
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "FEAT-001"), res.stderr)
        self.assertEqual(console.items["i-1"]["status"], "in_progress")
        self.assertFalse(list(project.rglob("__pycache__")))

    def test_scaffold_skips_the_whole_engine_on_a_clash(self) -> None:
        project = self.project()
        (project / "scripts" / "agents").mkdir(parents=True)
        (project / "scripts" / "agents" / "feature").write_text("my own tool")
        out = self.scaffold(project)
        self.assertFalse((project / ".claude" / "commands" / "feature.md").exists())
        self.assertFalse((project / "scripts" / "agents" / "feature_steps.py").exists())
        self.assertIn("feature engine NOT installed", out)

    def test_scaffold_keeps_existing_files(self) -> None:
        project = self.project()
        mine = project / ".claude" / "commands" / "feature.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine")
        (project / "scripts" / "agents").mkdir(parents=True)
        (project / "scripts" / "agents" / "feature").write_text("mine too")
        out = self.scaffold(project)
        self.assertEqual(mine.read_text(), "mine")
        self.assertEqual((project / "scripts" / "agents" / "feature").read_text(), "mine too")
        self.assertIn("feature engine NOT installed", out)

    def test_scaffold_unignores_feature_command(self) -> None:
        project = self.project()
        (project / ".gitignore").write_text(".claude/\n", encoding="utf-8")
        out = self.scaffold(project)
        self.assertIn("un-ignored .claude/commands/feature.md", out)
        res_cmd = subprocess.run(["git", "check-ignore", "-q", ".claude/commands/feature.md"], cwd=project)
        res_local = subprocess.run(["git", "check-ignore", "-q", ".claude/settings.local.json"], cwd=project)
        self.assertEqual(res_cmd.returncode, 1)
        self.assertEqual(res_local.returncode, 0)

    def test_scaffold_installs_watch_inbox(self) -> None:
        project = self.project()
        self.scaffold(project)
        agents = project / "scripts" / "agents"
        for name in ("watch_state.py", "watch_runner.py", "watch_inbox.py"):
            self.assertTrue((agents / name).is_file(), name)
        self.assertTrue(os.access(agents / "watch-inbox", os.X_OK))
        self.assertEqual((project / ".gitignore").read_text().splitlines().count(".agentkit/"), 1)
        self.scaffold_again(project)
        self.assertEqual((project / ".gitignore").read_text().splitlines().count(".agentkit/"), 1)
        res = subprocess.run([str(agents / "watch-inbox"), "--status"], cwd=project, env=self.env,
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("Traceback", res.stderr)

    def test_scaffold_only_watch_inbox_refuses_with_actionable_guard_check_text(self) -> None:
        project = self.project()
        self.scaffold(project)
        with open(project / "ecosystem.yaml", "a", encoding="utf-8") as f:
            f.write("\nwatch:\n  enabled: true\n  allowed_tools:\n    - Read\n")
        env = {k: v for k, v in self.env.items() if not k.startswith("AGENTKIT_CONSOLE")}
        res = subprocess.run([str(project / "scripts" / "agents" / "watch-inbox")], cwd=project, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertNotIn("Traceback", res.stderr)
        self.assertIn(".claude/settings.json", res.stderr + res.stdout)
        self.assertIn("agent-ecosystem-setup", res.stderr + res.stdout)

    def test_self_check_passes_once_guard_hook_and_allowlist_exist(self) -> None:
        project = self.project()
        self.scaffold(project)
        (project / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 scripts/agents/guard-check"}]}]}}))
        code = ("import sys, pathlib; sys.path.insert(0, 'scripts/agents'); import watch_inbox as w; "
                "print(w.self_check(pathlib.Path('.'), sys.executable, ('Read',)))")
        res = subprocess.run([sys.executable, "-B", "-c", code], cwd=project, env=self.env,
                             capture_output=True, text=True)
        self.assertEqual((res.returncode, res.stdout.strip()), (0, "[]"), res.stderr)

    def test_template_allowlist_is_least_privilege(self) -> None:
        text = (SKILL / "templates" / "ecosystem.yaml").read_text(encoding="utf-8")
        text = text[text.index("# watch:"):text.index("\nmodels:")]
        self.assertNotIn("Bash(git:*)", text)
        self.assertNotIn("agents/gate", text)
        for bad in ("git push", "git reset", "git clean", "git checkout"):
            self.assertNotIn(f'"Bash({bad}', text)
        self.assertIn('Bash(git commit:*)', text)

    def test_readme_and_manifest_badge_version(self) -> None:
        readme = (SKILL.parents[3] / "README.md").read_text(encoding="utf-8")
        self.assertIn("version-1.4.0", readme)
        self.assertNotIn("1.3.5", readme)

    def scaffold_again(self, project: Path) -> None:
        subprocess.run(["bash", str(SKILL / "scripts" / "scaffold.sh"), "--upgrade"], cwd=project, env=self.env,
                       check=True, capture_output=True, text=True)

    def test_scaffold_upgrade_installs_watch_inbox(self) -> None:
        project = self.project()
        self.git("init", "-q", "-b", "main", cwd=project)
        (project / "scripts" / "agents").mkdir(parents=True)
        (project / "scripts" / "agents" / "feature").write_text("old")
        self.scaffold_again(project)
        self.assertTrue(os.access(project / "scripts" / "agents" / "watch-inbox", os.X_OK))
        self.assertTrue((project / "scripts" / "agents" / "watch_state.py").is_file())
        self.assertIn(".agentkit/", (project / ".gitignore").read_text().splitlines())

    def test_scaffold_upgrade_updates_engine_and_old_ecosystem_yaml(self) -> None:
        project = self.project()
        self.git("init", "-q", "-b", "main", cwd=project)
        (project / "scripts" / "agents").mkdir(parents=True)
        (project / "scripts" / "agents" / "feature").write_text("old-v1.2")
        (project / "ecosystem.yaml").write_text("profile: full\nautonomy:\n  level: A\n", encoding="utf-8")
        res = subprocess.run(["bash", str(SKILL / "scripts" / "scaffold.sh"), "--upgrade"],
                             cwd=project, env=self.env, check=True, capture_output=True, text=True)
        self.assertIn("upgraded         scripts/agents/feature", res.stdout)
        self.assertIn("upgraded         ecosystem.yaml", res.stdout)
        eco = (project / "ecosystem.yaml").read_text(encoding="utf-8")
        self.assertIn("profile: full", eco)
        self.assertIn("project:", eco)
        self.assertIn("commands:", eco)
        backups = list((project / ".agentkit" / "upgrade-backup").rglob("feature"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "old-v1.2")
        feat = subprocess.run([str(project / "scripts" / "agents" / "feature"), "new", "x"],
                              cwd=project, env=self.env, capture_output=True, text=True)
        self.assertEqual((feat.returncode, feat.stdout.strip()), (0, "FEAT-001"), feat.stderr)


class ReviewFindings(Repo):
    def release_mode(self) -> None:
        self.configure(("mode: gated ", "mode: release-approval "))
        self.git("commit", "-qam", "release mode")

    def core_roles_only(self) -> None:
        self.configure(("cto, ", ""), ("market-analyst, ", ""), ("ui-ux-designer, docs-writer, sales-marketing, ", ""))

    def test_build_decision_needs_no_alternative(self) -> None:
        self.to_decision()
        self.ok(self.jobs()[0], {k: v for k, v in BUILD_IT.items() if k != "alternative"})

    def test_error_in_one_feature_keeps_the_others_jobs(self) -> None:
        self.to_build()
        (self.root / ".worktrees").mkdir(exist_ok=True)
        (self.root / ".worktrees" / "TASK-001").write_text("in the way")
        self.cli("new", "second")
        self.assertEqual([j["id"] for j in self.jobs()], ["FEAT-002:intake"])
        self.assertIn("TASK-001", self.cli("status"))
        (self.root / ".worktrees" / "TASK-001").unlink()
        self.assertEqual([j["id"] for j in self.jobs()], ["TASK-001:build"])

    def test_resume_takes_over_a_dead_sessions_jobs(self) -> None:
        self.cli("new", "x")
        old = self.jobs()[0]
        self.assertIn("in progress: FEAT-001:intake", self.cli("status"))
        new = json.loads(self.cli("next", "--resume"))[0]
        self.assertEqual(new["id"], old["id"])
        self.assertEqual(self.submit(old, INTAKE).returncode, 1)
        self.ok(new, INTAKE)

    def test_answer_skips_research_when_no_researcher_is_enabled(self) -> None:
        self.core_roles_only()
        self.cli("new", "x")
        self.ok(self.jobs()[0], {**INTAKE, "questions": ["which?"]})
        self.cli("answer", "FEAT-001", "this one")
        self.assertEqual([j["id"] for j in self.jobs()], ["FEAT-001:decision"])

    def test_owner_can_retry_a_stopped_task(self) -> None:
        import feature_steps

        self.configure(("max_retries_per_task: 3", "max_retries_per_task: 1"))
        self.to_build()
        job = self.jobs()[0]
        self.commit_in(job, "BROKEN")
        self.submit(job, {})
        self.assertEqual(self.state()["status"], "stopped")
        self.assertIn("terminal", self.run_cli("retry", "TASK-001").stderr)
        feature_steps.retry(self.root, "TASK-001")
        self.assertEqual([j["id"] for j in self.jobs()], ["TASK-001:build"])
        self.assertEqual(self.state()["tasks"]["TASK-001"]["failures"], 0)

    def test_integration_branch_may_not_be_main(self) -> None:
        self.configure(("integration_branch: dev ", "integration_branch: main "))
        res = self.run_cli("new", "x")
        self.assertEqual(res.returncode, 1)
        self.assertIn("integration_branch", res.stderr)

    def test_killed_process_does_not_keep_the_lock(self) -> None:
        code = ("import os,sys; sys.path.insert(0, sys.argv[1]); import feature_state as fs; from pathlib import Path\n"
                "with fs.locked(Path(sys.argv[2])): os._exit(9)")
        subprocess.run([sys.executable, "-B", "-c", code, str(TEMPLATES), str(self.root)], env=self.env)
        res = subprocess.run([sys.executable, str(self.root / "scripts" / "agents" / "feature"), "new", "x"],
                             cwd=self.root, env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)

    def assert_held_in_release_mode(self, name: str) -> None:
        self.release_mode()
        self.to_build()
        job = self.jobs()[0]
        wt = Path(job["context"]["worktree"])
        (wt / name).parent.mkdir(parents=True, exist_ok=True)
        (wt / name).write_text("x\n")
        self.git("add", "-f", "-A", cwd=wt)
        self.git("commit", "-qm", "c", cwd=wt)
        self.ok(job, {})
        self.approve_and_test()
        self.assertEqual(self.stage(), "waiting-owner", name)

    def test_agent_instructions_never_auto_merge(self) -> None:
        self.assert_held_in_release_mode("pkg/CLAUDE.md")

    def test_editor_command_files_never_auto_merge(self) -> None:
        self.assert_held_in_release_mode(".claude/commands/feature.md")

    def test_role_files_never_auto_merge(self) -> None:
        self.assert_held_in_release_mode("docs/agent-ecosystem/roles/reviewer.md")

    def test_non_ascii_secret_file_never_auto_merges(self) -> None:
        self.assert_held_in_release_mode("\u043a\u043b\u044e\u0447.pem")

    def test_reviewer_can_raise_the_risk(self) -> None:
        self.to_build()
        self.build()
        self.ok(self.jobs()[0], {**APPROVE, "risk": "High"})
        self.assertEqual(self.state()["tasks"]["TASK-001"]["risk"], "High")
        self.assertEqual([j["id"] for j in self.jobs()], ["TASK-001:security"])

    def test_reviewer_is_told_when_test_definitions_changed(self) -> None:
        self.to_build()
        self.build(name="conftest.py")
        self.assertEqual(self.jobs()[0]["context"]["gate_files_changed"], ["conftest.py"])

    def test_local_merge_never_moves_the_branch_backwards(self) -> None:
        import feature_git

        self.git("checkout", "-q", "-b", "side")
        self.git("commit", "-q", "--allow-empty", "-m", "side")
        side = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "dev")
        self.git("commit", "-q", "--allow-empty", "-m", "newer")
        newer = self.git("rev-parse", "dev")
        self.git("checkout", "-q", "main")
        with self.assertRaises(feature_git.MergeBlocked):
            feature_git.merge_local(self.root, "side", side, "dev")
        self.assertEqual(self.git("rev-parse", "dev"), newer)

    def test_task_numbers_skip_existing_branches(self) -> None:
        self.git("branch", "task/TASK-005")
        self.to_build()
        self.assertIn("TASK-006", self.state()["tasks"])


class HostProjectLint(unittest.TestCase):
    """The scripts are copied into other people's repos and must not break their lint checks."""

    shipped = sorted(TEMPLATES.glob("*.py"))

    def test_every_shipped_script_opts_out(self) -> None:
        for path in self.shipped:
            head = path.read_text(encoding="utf-8").splitlines()[:8]
            for marker in ("# ruff: noqa", "# flake8: noqa", "# fmt: off"):
                self.assertIn(marker, head, path.name)

    @unittest.skipUnless(shutil.which("ruff"), "ruff is not installed")
    def test_strict_ruff_passes(self) -> None:
        files = [str(p) for p in self.shipped]
        for args in (["check", "--select", "ALL", "--ignore", "PGH004"], ["format", "--check", "--line-length", "60"]):
            res = subprocess.run(["ruff", *args, "--isolated", "--no-cache", *files], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout[-2000:] + res.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
