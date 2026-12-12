# Governance: layers, guardrails, autonomy, logging

## The three layers (editor-agnostic design)

**Layer 1: Core (the source of truth)**
- `AGENTS.md`: universal rules, roles, task flow, risk classes, autonomy levels.
- `docs/agent-ecosystem/`: `PLAN.md`, `roles/*.md`, `decisions.md`, `lessons.md`, `ADDING_A_NEW_EDITOR.md`, `EXTRACTION_NOTES.md`.
- `scripts/agents/`: plain shell/Python scripts with a stable CLI. They read `ecosystem.yaml`:
  `guard-check`, `log-event`, `gate`, `verify` (the configured verify target; e.g. `deploy-dev` + smoke tests), `rollback` (where applicable), `worktree` (create/cleanup; sets the agent git identity), `run-task`, `review-task`, `status-report`, `search-logs`, `build-dashboard`, `run-loop`, `install-hooks`, `drift-audit`.
- `tasks/{backlog,in-progress,review,waiting-owner,done}/`: one markdown file per task (`templates/task.md`).
- `logs/`: discussions, events and digests.
- `ecosystem.yaml`: **all** project-specific settings (`templates/ecosystem.yaml`). No other file may hardcode project names, paths or commands.

**Layer 2: Enforcement that no editor can bypass**
- Git hooks, installed by `install-hooks`:
  - pre-commit: secret scan, forbidden paths, fast lint
  - commit-msg: naming and attribution rules
  - pre-push: block pushes to protected branches, run the fast gate
- CI (when the project has it or the owner chose to build it, preferably from a reusable toolkit such as DeployKit for GitHub): the full gate + guard checks on every PR, whoever wrote the code. **Without CI**, the full local gate in a clean worktree is the merge condition, and autonomy is capped (`capability-profiles.md`).
- CI must never pass vacuously: full history (`fetch-depth: 0`), commits from `base.sha..head.sha`, and a failure when files changed but 0 commits/files were examined. Commits that touch enforcement paths must carry the owner's git identity.
- Hosting settings: branch protection on main (and dev if suitable), required checks, required CODEOWNERS review, no direct pushes, and prod/UAT deploy workflows behind environments with required human reviewers. If the agent cannot apply these, it gives the owner the exact settings.
- **If the plan doesn't offer these** (e.g. private repos on a free plan): record Layer 2 as "partial", then add the compensating controls in `lessons-from-production.md` §5: PR-only auto-merge on fully completed green checks, a deploy actor lock, and a daily drift audit.

**Layer 3: Thin adapters.** See `editor-adapters.md`. Adapters contain configuration only; every check calls a Layer 1 script.

## Enforcement self-protection
The **enforcement paths** are `scripts/agents/`, `.git/hooks/`, editor hook/settings files, `.github/workflows/`, `.github/CODEOWNERS`, `AGENTS.md`, protection docs and `ecosystem.yaml`.
- Any change to them is **High risk**, `guard-check` itself enforces this, and `run-loop` never auto-merges such a diff.
- Agents never apply these changes. They prepare an **owner script** (`/tmp/owner-apply-N.sh`, following the Owner Script Standard in `lessons-from-production.md` §3 and `templates/owner-apply.sh`) that the owner reviews and runs.
- The override variable is set only by the owner, in the owner's own shell. Every use is logged and appears at the top of the digest.

## Guardrails (blocked + logged)
- Pushing or committing directly to protected branches; force-pushing; rewriting shared history. Push detection checks the exact target ref, `+`, `HEAD`/`@`, `--all`/`--mirror`, chained and sub-commands, and global git options (see `lessons-from-production.md` §4)
- Writing outside the task's worktree, or outside the allowed paths of related repos
- Reading/printing env files, keys or credentials
- Running prod/UAT deploy commands or workflow triggers (CLI, `workflow_dispatch`, tags)
- Deleting branches, worktrees, data or migrations without an owner-approved item list
- Touching the owner's uncommitted work, or discarding any changes to make a worktree clean (`git restore`/`checkout --`/`reset --hard`/`clean`, `rm -rf` in worktrees). Save a patch or ask first (`lessons-from-production.md` §13)
- Destructive DB commands against non-dev databases

**Self-test** (Phase 3): deliberately attempt each blocked action safely at 3 levels: (1) each editor adapter, (2) plain `git` with no AI involved, (3) CI on a test PR. Also show that allowed actions work (for example, writing inside a task worktree). "Skipped" counts as failed.

## Risk classes
- **Low**: tests, docs, lint fixes, refactors with no behaviour change, small UI/copy fixes, log/dashboard work, marketing drafts.
- **Medium**: new features/endpoints, backward-compatible schema changes, dependency upgrades, dev-infra changes, non-core changes in shared services.
- **High** (manual at every level): auth/tokens/OIDC, permissions/roles, tenant isolation, payments/billing, personal data, secrets, destructive migrations, deploy workflows, scope/roadmap or cost changes, and **any change to the enforcement paths**.

When unsure, choose the higher class.

## Autonomy levels
The **capability profile caps autonomy** (`capability-profiles.md` Step 4): Minimal → Level A until a test baseline exists; no tests covering a change → no auto-merge; no CI → no Level B.
- **Start condition:** Phase 4 (and any merge) begins only after the owner has merged the bootstrap PR and the integration branch has a green CI baseline (`lessons-from-production.md` §11–12).
- **Level C (the start)**: Low-risk tasks auto-merge to dev (via a PR, only when every check is completed and green) and auto-deploy to dev after passing the full gate. Medium and High risk tasks wait for the owner.
- **Level B**: Low is automatic; Medium gets one batch approval per day; night runs are allowed; High waits for the owner per item.
- **Level A (fallback)**: everything waits.

**Release approval (opt-in, `autonomy.mode: release-approval`):** the feature engine also merges Medium and High tasks into the integration branch after its gate, review and test pass; the owner approves the release instead of each task. Enforcement paths, secret-like files, Level A and projects without a test command still wait for the owner. The default, `gated`, keeps the levels above.

**Promotion C → B**: the manager *proposes* it when all of these hold: ≥ 20 tasks done, owner rejection rate ≤ 15%, zero guardrail incidents or secret leaks, the test suite stable over the last 5 runs, **a separate bot account with a repo-scoped token for the agents**, and Layer 2 either fully enforced or its compensating controls verified. Only the owner can approve it.

**Automatic downgrade** (one level): rejection rate > 25% over the last 10 tasks, a guardrail incident, 2 consecutive failed dev smoke tests, or a budget overrun. Tell the owner why.

**Quality circuit breakers** (`quality-control.md` §5): the same mistake category twice in a week → cto root-cause + coaching; first-pass approval < 60% over 10 tasks → that agent/model gets Low-risk work only.

**Stop conditions**: budget or maximum run time reached; a task fails 3 times; a High-risk decision is needed; a debate escalates; the Definition of Sellable reaches 100% (present a "ready to sell" report).

**run-loop**: runs headless with the configured runtime, picks the next allowed task, writes a checkpoint after every step, resumes after a crash, a context reset or a usage-limit pause, and enforces the level, the budget and the stop conditions. It refuses to run if the git hooks are missing or not executable. Token handling: `token-management.md`.

## Logging and audit trail
- `logs/discussions/<task-id>.md`: a chronological thread (`templates/discussion.md`). Agents write to it *while* working. A task without a thread cannot enter review.
- `docs/agent-ecosystem/decisions.md`: decision records (`templates/decision.md`).
- `logs/mistakes.jsonl`: the mistake ledger (`quality-control.md`). It feeds the scorecard, the reviewer checklist, circuit breakers and cto coaching notes in `docs/agent-ecosystem/coaching/` (only the cto or the owner may write these).
- `logs/events.jsonl`: one JSON object per line: `{ts, session_id, runtime, model, agent, repo, task_id, event_type, tool, summary, files, result, tokens_estimate}`. Event types include task_assigned, tool_call, file_changed, test_run, review_verdict, debate_round, guardrail_block, escalation, approval_requested, approved, rejected, deployed, rolled_back.
- The guardrail log: every block is recorded with its reason. Blocks are never silent.
- `docs/agent-ecosystem/adr/`: architecture decision records owned by the cto (`templates/adr.md`); `logs/tech-review/<date>.md`: the cto's weekly tech review (`templates/tech-review.md`).
- `logs/digest/<date>.md`: a morning report. At the top: enforcement overrides and drift-audit flags. Then what shipped automatically, what is waiting for the owner (sorted by risk), feature decisions, debates, blocks, token usage versus budget, metrics, the autonomy level and the Definition of Sellable progress.
- `logs/dashboard.html`: one self-contained local page with a timeline (separating high-volume hook telemetry like `hook_posttooluse`/`session_stop`/`session_start` from agent actions by default, with a toggle), task queue counts, open `waiting-owner` tasks, owner overrides, guardrail blocks by agent, per-role/model scorecard, CI health per repo, per-task threads, decisions, activity and cost, and Sellable progress %.
- Logging is triggered by hooks (it does not rely on agents remembering to log), logs are append-only, and secrets and personal data are redacted.

## Identity & Team Governance
- Agents commit with a distinct git identity (from `ecosystem.yaml`), set per worktree using `extensions.worktreeConfig true` and `git config --worktree` so it never leaks into the main repo's `.git/config`. The owner commits with the owner's own identity.
- If agents share the owner's hosting token, the hosting service can't tell them apart. Record this as a decision; a bot account is required before Level B (see `lessons-from-production.md` §7).
- **Multi-developer teams (`team.mode: team`):** distinguish **`owner`** (listed in `ecosystem.yaml -> team.owners`, allowed to approve High-risk tasks and enforcement changes) from **`developer`** (runs agents on their own laptop/worktree, submits PRs, and has an independent scorecard and autonomy track).
- **Git-native task claiming:** before starting work on a task, claim it in Git (`Claimed by` in `tasks/<bucket>/TASK-*.md` and/or an active branch/PR) so multiple developers never run the same task concurrently. Remote dashboards only *display* claims; they never hold blocking locks.
- **Telemetry contract (`telemetry-contract.md`):** `log-event` and `log-mistake` write redacted events to `logs/events.jsonl` and a local SQLite outbox (`.agentkit/state.db`), and optionally flush unsynced rows to `AGENTKIT_CONSOLE_URL` via a scoped `AGENTKIT_INGEST_TOKEN` (never a raw DB URI).
