# Feature Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One `/feature` request goes from PM decision to reviewed and tested code on `dev`, with independent jobs running in parallel.

**Architecture:** A standard-library Python script owns the state and checks proof; the editor session asks it for ready jobs, runs each as a role, and submits the result. Records use the file formats AgentKit Console already reads.

**Tech Stack:** Python 3 standard library, git, `gh` (only in PR merge mode), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-12-feature-engine-design.md` (part 1 only)

## Global Constraints

- Standard library only; no YAML library. Python 3.13 in CI.
- Project settings come from `ecosystem.yaml`; unreadable config or state exits non-zero. Never guess.
- Never overwrite an existing file in a user's project. Never discard or commit the owner's uncommitted work.
- Never commit or merge to the default branch (`main`). Never use `--force` or `--no-verify`.
- `autonomy.mode: release-approval` is opt-in; absent means today's rules (Medium and High wait for the owner).
- Owner-only commands (`override`, `approve`) refuse unless stdin is a terminal.
- Tests never touch the network or a real GitHub repository.

Paths below: `T` = `plugins/agentkit/skills/agent-ecosystem-setup/templates`.

## Files

| File | Responsibility |
|---|---|
| `T/feature_config.py` | Read the needed `ecosystem.yaml` keys |
| `T/feature_state.py` | State files, lock, job claims |
| `T/feature_steps.py` | Step order, result validation, task queue |
| `T/feature_git.py` | Worktrees, gate run, merge |
| `T/feature_records.py` | Task files, events, discussion |
| `T/feature.py` | CLI; installed as `scripts/agents/feature` |
| `plugins/agentkit/skills/agent-ecosystem-setup/templates/feature-command.md` | Installed as `.claude/commands/feature.md` |
| `scripts/test_feature.py` | All engine tests, on temporary git repositories |

## Review Focus

1. Session dies while holding a claim: the job becomes available again, and a late submit from the dead claim is refused.
2. Main checkout is on `dev` with uncommitted work: merge leaves it intact or refuses.
3. Two tasks change the same lines: the second returns to build with the conflict; nothing half-merged remains.
4. `commands.test` is empty: nothing merges by itself (an empty gate is not a pass).
5. Project already has `.claude/commands/feature.md` or `scripts/agents/feature`: setup keeps theirs and says so.

---

### Task 1: Config, state, `new` and `status`

**Files:** Create `T/feature_config.py`, `T/feature_state.py`, `T/feature.py`, `scripts/test_feature.py`

**Interfaces (produces):**
- `load_config(root: Path) -> Config` with `integration_branch, default_branch, test_cmd, lint_cmd, typecheck_cmd, level, mode, max_builders (3), max_retries (3), roles: set[str], has_ci: bool, hosting: str`; raises `ConfigError`.
- `locked(root)` context manager (O_EXCL file `.agentkit/features/.lock`, stale after 120 s).
- `create_feature(root, request: str) -> str` (`FEAT-001`, ...); `load_feature(root, fid) -> dict`; `save_feature(root, state)` (temp file + `os.replace`).
- CLI: `feature new "<request>"`, `feature status`.

- [ ] Write tests: `test_load_config_reads_template` (template `ecosystem.yaml` gives `integration_branch == "dev"`, `max_builders == 3`, `mode == "gated"`); `test_missing_config_exits_nonzero`; `test_new_numbers_features` (two calls give `FEAT-001`, `FEAT-002`); `test_concurrent_new_gives_unique_ids` (8 processes, 8 ids); `test_corrupt_state_exits_nonzero`.
- [ ] Run `python3 -m unittest -v scripts/test_feature.py`. Expected: FAIL, modules not found.
- [ ] Implement. Parse only the listed keys (two-level mappings and inline lists).
- [ ] Run again. Expected: PASS.
- [ ] Commit `feat: feature engine config and state`.

### Task 2: Steps up to the decision and design

**Files:** Create `T/feature_steps.py`; modify `T/feature.py`, `scripts/test_feature.py`

**Interfaces (produces):**
- `ready_jobs(root) -> list[Job]`, `Job = {id, claim, step, role, reads: list[str], result_schema: dict}`; `id` is `FEAT-001:intake` or `TASK-003:build`.
- `submit(root, job_id, claim, result: dict) -> None`; raises `Rejected(reason)`.
- Steps: `intake` (product-manager) → `research` (market-analyst, sales-marketing, cto, as three parallel jobs) → `decision` (product-manager) → `design` (architect; security; ui-ux-designer if enabled) → `plan` (manager).
- Results: intake `{problem, user, metric, questions: [≤3]}`; research `{findings, sources: [str]}`; decision `{verdict: BUILD|LATER|REJECT|NEEDS_INFO, rice: {r,i,c,e}, reason, alternative}`; design `{spec_path, premortem}`.
- CLI: `next` (JSON list), `submit <job> --claim C --result FILE`, `answer <FEAT> "<text>"`, `override <FEAT> build --reason "..."`.
- Claims expire after 120 minutes.

- [ ] Write tests: `test_first_job_is_intake`; `test_cannot_submit_later_step` (submitting `decision` first is refused); `test_questions_pause_until_answer`; `test_research_jobs_are_parallel` (three jobs at once); `test_claimed_job_not_offered_twice`; `test_expired_claim_is_reoffered_and_old_claim_refused`; `test_reject_requires_alternative_and_ends_run`; `test_override_needs_terminal` (piped stdin exits non-zero); `test_disabled_role_is_skipped` but `security` never.
- [ ] Run. Expected: FAIL. Implement. Run. Expected: PASS.
- [ ] Commit `feat: feature intake to design steps`.

### Task 3: Task queue and records

**Files:** Create `T/feature_records.py`; modify `T/feature_steps.py`, `scripts/test_feature.py`

**Interfaces (produces):**
- `plan` result: `{tasks: [{title, risk: Low|Medium|High, depends_on: [index], acceptance: [str]}]}`.
- `write_task(root, task) -> str` (`TASK-NNN`, next free across all queues, `T/task.md` format); `move_task(root, tid, queue)`.
- `log(root, role, task_id, event_type, result="ok", summary="")` calls `scripts/agents/log-event` with `--agent role`; a failure warns and never blocks.
- Every claim and submit is logged and appended to `logs/discussions/<id>.md`.

- [ ] Write tests: `test_plan_writes_backlog_files` (contains `- Risk: Medium`, `Owner agent: builder`); `test_task_ids_do_not_reuse_existing`; `test_dependency_blocks_job`; `test_at_most_max_builders_jobs` (5 independent tasks give 3 build jobs); `test_dependency_cycle_refused`; `test_events_carry_role` (events.jsonl has `"agent": "builder"`).
- [ ] Run. Expected: FAIL. Implement. Run. Expected: PASS.
- [ ] Commit `feat: parallel task queue and console records`.

### Task 4: Build, review, test with proof

**Files:** Create `T/feature_git.py`; modify `T/feature_steps.py`, `scripts/test_feature.py`

**Interfaces (produces):**
- `ensure_worktree(root, tid, branch_base) -> Path` (`.worktrees/<tid>`, branch `task/<tid>`).
- `run_gate(worktree, config) -> GateResult(ok, commit, outputs)`; runs test, lint, typecheck itself; empty `test_cmd` is not ok; a dirty worktree is refused.
- Results: build `{}` (the script runs the gate); review `{verdict: approved|changes_requested, findings: [str]}`; test `{verdict: pass|fail, evidence: str}`. Each verdict is stored with the commit it judged.
- `review_verdict` events use results `approved` / `changes_requested`. High risk also needs a `security` review.

- [ ] Write tests: `test_build_with_failing_tests_refused`; `test_build_without_commit_refused`; `test_dirty_worktree_refused`; `test_empty_test_command_waits_for_owner`; `test_new_commit_cancels_approval`; `test_changes_requested_returns_to_build`; `test_third_failure_stops_feature`; `test_high_risk_needs_security`; `test_builder_next_task_while_review_pending`.
- [ ] Run. Expected: FAIL. Implement. Run. Expected: PASS.
- [ ] Commit `feat: gated build, review and test`.

### Task 5: Merge

**Files:** Modify `T/feature_git.py`, `T/feature_steps.py`, `T/feature.py`, `scripts/test_feature.py`

**Interfaces (produces):**
- `may_auto_merge(config, risk, changed_files) -> bool`: false for enforcement paths, always; false without tests; Low: level B or C; Medium/High: only `mode == "release-approval"`; level A: never. Otherwise the task goes to `waiting-owner` and needs `feature approve TASK-NNN`.
- `merge(root, tid, config) -> None`, one at a time under the lock. First merge the latest integration branch into the task branch; if that changes the commit, rerun the gate and require review and test again. PR mode (`hosting == "github"` and `has_ci`): push the task branch, `gh pr create`, merge only when all checks are green. Local mode: `--ff-only` in the worktree that has `dev` checked out, else `git update-ref` with the expected old commit.

- [ ] Write tests: `test_low_risk_merges_to_dev`; `test_medium_waits_in_default_mode`; `test_medium_merges_in_release_mode`; `test_enforcement_path_never_auto_merges`; `test_main_is_never_changed`; `test_owner_uncommitted_work_survives_merge`; `test_overlapping_uncommitted_file_refuses_merge`; `test_conflict_returns_to_build_and_leaves_no_merge_state`; `test_dev_moved_requires_new_review`; `test_pr_mode_waits_for_green_checks` (fake `gh` on `PATH`).
- [ ] Run. Expected: FAIL. Implement. Run. Expected: PASS.
- [ ] Commit `feat: serialized merge with autonomy gate`.

### Task 6: Docs step, report, command and setup

**Files:** Create `T/feature-command.md`; modify `T/feature_steps.py`, `T/ecosystem.yaml` (add `autonomy.mode: gated`), `scripts/scaffold.sh`, `SKILL.md`, `references/{feature-intake,governance,editor-adapters}.md`, `.github/workflows/ci.yml`, `README.md`, `CHANGELOG.md`, three `plugin.json` (1.3.0), `scripts/test_feature.py`

**Interfaces:**
- Last steps: `docs` (docs-writer, sales-marketing drafts) → `report` (manager).
- `/feature <request>`: run `feature new`, then repeat `feature next`; start one subagent per ready job, in parallel; each reads its role file and coaching note and submits its own result; show CEO questions; stop when no job is ready or in flight.

- [ ] Write tests: `test_full_run_to_report` (scripted results drive one feature to merged and reported); `test_scaffold_installs_engine`; `test_scaffold_keeps_existing_files`; `test_installed_script_runs_from_project`.
- [ ] Run. Expected: FAIL. Implement. Run. Expected: PASS.
- [ ] Add the CI job `feature-tests`; add `release-approval` to governance; correct the README (public repo, `/feature`, roadmap).
- [ ] Run `./scripts/check-manifests.sh`, `claude plugin validate .`, `python3 -m unittest -v scripts/test_telemetry.py scripts/test_feature.py`. Expected: all pass.
- [ ] Commit `feat: /feature command and setup, release 1.3.0`.

### Task 7: End-to-end proof on a sample project

**Files:** none in the repo; the sample project is created in the scratchpad.

- [ ] Create a small Python project with tests and a `dev` branch; run setup's scaffold; set `release-approval`.
- [ ] Run one real `/feature` request in Claude Code. Expected: code on `dev`, `main` unchanged, no role told what to do by hand.
- [ ] Start `agentkit-console --repos <sample> --port 8766`. Expected: tasks and roles appear; stop only that process.
- [ ] Report the transcript summary, `git log`, and test output to the owner. Fix what fails, test first.
