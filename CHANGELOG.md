# Changelog

## v1.4.0 — 2026-12-13
- **Unattended inbox watcher (`scripts/agents/watch-inbox`, `templates/watch_*.py`):** polls the Console inbox and drives queued requirements through `/feature` with `claude -p`, resumes a feature when its `needs_info` is answered. Off by default (`watch.enabled: false`); `--dry-run` first. Safety: explicit `watch.allowed_tools` allowlist (never `--dangerously-skip-permissions`), startup self-check for the `guard-check` hook, `.agentkit/PAUSE` kill switch, daily spend and run-hour caps, self-pause after repeated failures, `--status` and `--resume`. Medium and High work still stops at the owner gate (no `watch.max_risk` setting; a config that sets it gets a warning). Exit codes 0, 1, 2, 3, 4, 64, and 129/143 after SIGHUP/SIGTERM.
- **Hardening from the final review:** never resumes or starts while an interactive feature runs or any feature holds live job claims; a fixed `--disallowedTools` list denies `Edit`/`Write` on `.agentkit/**`, `.claude/**`, `ecosystem.yaml` and `scripts/agents/**`; self-check and protected-file hashes are re-checked before every call (a change pauses the watcher); `disableAllHooks` in any settings file fails the self-check; allowlist entries that look like flags are a config error; each call's cap is reserved before launch and reconciled after; SIGTERM/SIGHUP kill the running `claude`; a call left in flight by an unclean exit counts as a failure on the next start. Service examples restart only after a crash.
- **Prerequisite:** the watcher needs the full AgentKit setup (the `agent-ecosystem-setup` skill phase that wires the `guard-check` PreToolUse hook in `.claude/settings.json`). `scaffold.sh` alone does not, so `watch-inbox` exits 2 with the reason; `watch-inbox --status` or `--dry-run --once` show the self-check result.
- **Setup:** installs `watch_state.py`, `watch_runner.py`, `watch_inbox.py` and the `watch-inbox` command, and adds a commented `watch:` block to the `ecosystem.yaml` template. Existing repos: `scaffold.sh --upgrade`, then copy the `watch:` block by hand.
- Known limits are in the README ("Run it unattended").

## v1.3.5 — 2026-12-13
- **Per-project telemetry settings in `ecosystem.yaml` (`telemetry:`):** `repo_id` sets the project id events and mistakes are filed under (default: the folder name; `AGENT_REPO` still wins), and `extra_secret_patterns` adds regexes that are redacted from every event and mistake (max 20, 200 characters each; invalid ones are skipped). Works the same in every editor and shell, so a project that used to carry its own forked logger can use the shipped scripts. Both keys are optional; nothing changes without them.

## v1.3.4 — 2026-12-13
- **Console inbox to `/feature` (`templates/feature_inbox.py`):** `feature new --from-inbox [ID]` claims the oldest queued CEO requirement (or the named one) and starts a feature from its text; the text is the CEO's request, the product manager still decides. The engine then reports progress to the inbox item by itself: `in_progress`, `needs_info` (the PM's questions, or a stopped task), `rejected` (reason and alternative) and `done`. Reporting is best effort: a Console that is down or not configured never fails a command, and the latest status is retried by the next one. Notes are redacted and trimmed to 500 characters.
- **Setup:** installs `feature_inbox.py` and `console_inbox.py` with the engine. Existing repos: `scaffold.sh --upgrade`.

## v1.3.3 — 2026-12-13
- **Mistakes reach the Console (`templates/telemetry_outbox.py`):** unsynced rows of the local `mistakes` table are sent with events (`"mistakes"` list, up to 50 per request) and marked synced only when the Console answers with `mistakes_accepted` covering them. A Console that predates this (no such field) leaves them queued; rows with an unknown category or severity are never sent, and long text is trimmed to the Console's limits, so one bad row cannot block events. Needs agentkit-console with `POST /api/v1/ingest` mistakes support.

## v1.3.2 — 2026-12-13
- **Subagent attribution (`templates/log_event.py`):** hook events fired inside a subagent now carry that subagent's role (from the hook's `agent_type`) instead of `orchestrator`/`unknown`. An explicit `AGENT_ROLE` still wins, and the main session is unchanged.
- **Mistake ledger (`templates/log_mistake.py`, installed as `scripts/agents/log-mistake`):** shipped with AgentKit for the first time. It writes `logs/mistakes.jsonl` and the local outbox, redacts secrets, prints the repeat-mistake and circuit-breaker notices, warns (not silently) if the outbox write fails, and `--reconcile-jsonl` copies ledger rows the outbox missed. Sending mistakes to the Console needs a Console endpoint that does not exist yet.
- Existing repos: re-run `scaffold.sh --upgrade` to get both files.

## v1.3.1 — 2026-12-12
- **Host-project lint:** the Python scripts copied into a repo now opt out of its ruff and flake8 checks and formatting, so installing them no longer fails that repo's CI. A repo that installed the 1.3.0 engine must replace those files by hand: setup never overwrites.

## v1.3.0 — 2026-12-12
- **Feature engine (`templates/feature*.py`, `/feature`):** one request goes from PM decision to reviewed and tested code on the integration branch. The script orders the steps, runs the test/lint/type commands itself, binds review and test verdicts to a commit, runs independent jobs in parallel and merges one at a time. Records use the formats AgentKit Console reads.
- **`autonomy.mode: release-approval` (opt-in):** Medium and High tasks can merge to the integration branch without per-task approval. Default unchanged.
- **Setup:** `scaffold.sh` installs the engine and command without overwriting existing files.

## v1.2.2 — 2026-12-11
- **Model attribution (`templates/log_event.py`):** an `unknown` / `default` `AGENT_MODEL` no longer overrides or overwrites the model already recorded for the session.
- **Redaction (`templates/telemetry_outbox.py`):** the keyword pattern is selected by group count, so adding a project pattern to `SECRET_PATTERNS` can't crash the logger on a JWT.

## v1.2.1 — 2026-12-11
- **Hardening (`templates/telemetry_outbox.py`, `templates/ecosystem.yaml`, `references/questions.md`, CI):** Console registration is now opt-in (default No) and local paths stay out of Git; secret patterns require longer tokens to avoid false positives, with project extras through `AGENTKIT_EXTRA_SECRET_PATTERNS`; invalid `cost_usd` values are stored as null; missing token and cost values are backfilled on reconcile; the SQLite migration tolerates a duplicate column; CI runs with read-only permissions.
- **Telemetry SQLite persistence & attribution (`templates/telemetry_outbox.py`, `templates/log_event.py`, `scripts/test_telemetry.py`):** add `tokens_status` and `cost_usd` columns (plus safe `ALTER TABLE` migration for existing `.agentkit/state.db`), forward them in `insert_event_row`, `reconcile_jsonl`, and `flush_outbox`, normalize `"unknown"` / `"default"` `AGENT_MODEL` via runtime fallback, and replace project-specific secret regexes with generic patterns.
- **Pre-review gate & Phase 0 Console registration (`references/quality-control.md`, `references/questions.md`, `templates/ecosystem.yaml`):** add pre-review spec/edge-case checklist, `AGENT_MODEL` requirement, Phase 0 Q51 (`Connect to AgentKit Console?`), and `display_name`/`product`/`console` fields in `templates/ecosystem.yaml`.

## v1.2.0 — 2026-12-11
- **Outcome tracking fields (`templates/task.md`, `references/roles.md`):** add `Outcome owner`, `Expected outcome` (defined before work starts by `product-manager` for product tasks or `cto` for technical tasks, locked once claimed), and `Outcome result` (`pending | met | partial | not_met | pending_measurement | unknown`), with matching `product-manager`, `cto`, and `builder` duties.

## v1.1.1 — 2026-12-11
- **Expanded telemetry test suite (`scripts/test_telemetry.py`):** added tests for WAL lock fallback (`OperationalError`), 4-thread concurrent WAL writes + reconciliation, `git-common-dir` subprocess fallback, `synced` `0 -> 1` transitions & `synced_at` timestamps, unsafe HTTP URL refusal, 4-thread atomic `session-roles.json` writes, stale `O_EXCL` lock breaking, and `<= 1/min` dashboard debounce.

## v1.1.0 — 2026-12-11
- **Telemetry contract v1.0 (`references/telemetry-contract.md`, `references/team-telemetry-policy.md`):** versioned JSON schemas for events (with subagent lineage `parent_session_id` / `parent_agent`), mistakes, and task snapshots; local zero-dependency WAL SQLite outbox (`.agentkit/state.db`, gitignored in `scaffold.sh`); optional offline-safe HTTP ingest sink (`AGENTKIT_CONSOLE_URL` + scoped append-only `AGENTKIT_INGEST_TOKEN` outside Git, never a raw DB URI or server IP).
- **Tested Python reference scripts (`templates/telemetry_outbox.py`, `templates/log_event.py`, `templates/build_dashboard.py`, `scripts/test_telemetry.py`):** stdlib-only reference implementation with unit tests covering WAL outbox, sync flags, pre-outbox redaction, worktree/subdir attribution fallback, offline behavior, local pruning, `--reconcile-jsonl`, and `O_EXCL` debouncing.
- **Multi-developer / multi-laptop governance (`governance.md`, `questions.md`, `templates/ecosystem.yaml`, `templates/task.md`):** `owner` vs `developer` separation, git-native `Claimed by` task locking, per-developer scorecards, and client-side redaction before telemetry push.

## v0.5.3 — 2026-12-11
Production fixes from Sendrin rollout (`lessons-from-production.md` §16–17):
- **Worktree git config isolation (`worktree`):** enable `extensions.worktreeConfig true` and set agent `user.name`/`user.email` with `git config --worktree` so agent identity never overwrites the main repo's `.git/config`.
- **Hook event attribution & dashboard telemetry separation (`log-event`, `build-dashboard`, `run-task`, `review-task`, `run-loop`):** export `AGENT_ROLE`, `AGENT_TASK_ID`, `AGENT_MODEL`, and `AGENT_RUNTIME` on agent launch; fall back in `log-event` to `.worktrees/<TASK-ID>` in `cwd`/payload and a `session_id` → role map (or `"orchestrator"`); separate high-volume hook telemetry (`hook_posttooluse`, `session_stop`, `session_start`) from agent actions in `build-dashboard` and surface task queue counts + Sellable progress.
- README redesign: a new branded banner (`.github/assets/banner.svg` + PNG), badges, a feature grid, a comparison table, Mermaid diagrams (phases, task flow, org chart, learning loop), a verify-target matrix, collapsible install sections, and the IITDeveloper toolkit family (DeployKit).

## v0.5.2 — 2026-12-11
**Agents learn from their mistakes** (`references/quality-control.md`):
- **Mistake ledger** (`logs/mistakes.jsonl`) with categories (untested output, wrong contract, unsafe shortcut, vacuous check, process violation, scope creep, security, regression). Every caught mistake is logged by whoever catches it.
- **Mistake → automatic check:** a category that repeats 2+ times must become a lint rule, test, guard rule, CI step or standard. "Be careful" doesn't count.
- **Early gates:** evidence required before review (including negative tests for new checks), regression test first for bug fixes, a ~300-line diff limit, and a reviewer checklist built from the top mistake categories.
- **Scorecard** per role/model: first-pass approval, rework, gate fails, escapes, repeats, tokens.
- **Circuit breakers:** a repeated category → cto root-cause; < 60% first-pass approval → Low-risk work only.
- **CTO coaching notes** (`templates/coaching-note.md`): specific, evidence-backed, at most 15 items, read at the start of every task and checked by the reviewer; agents can't edit their own notes.
- **Upstream learning:** generic lessons are drafted as AgentKit proposals, so every project inherits them.
- Golden rule 15, a tech-review "Agent quality & coaching" section, a `quality` block in `ecosystem.yaml`, ledger backfill at setup, README.

## v0.5.1 — 2026-12-11
- **New role: `cto`.** Owns technical direction: ADRs, build-vs-buy, a tech-debt budget (default 20% of each batch), technical feasibility and long-term cost in feature briefs, tie-breaks for engineering debates, a weekly tech review, and cross-repo consistency. It runs weekly and on escalation only (strong model tier). It can't override the owner, approve High-risk work, change enforcement paths or write feature code. For small projects its duties fold into `architect`.
- Org chart (owner → cto + product-manager → manager → team); the escalation path now splits technical issues (to the cto) from product/scope/cost/security/High-risk issues (to the owner).
- New templates: `adr.md` and `tech-review.md`. The feature brief gains a "Technical assessment (cto)" section. `ecosystem.yaml` gains a `cto` block and a model tier.

## v0.5.0 — 2026-12-11
AgentKit now adapts to whatever the project has, instead of assuming a GitHub + CI + E2E + dev-environment setup.
- **New** `references/capability-profiles.md`: discover capabilities (project type, hosting, CI, tests, tools, verify target, environments, data, runtimes, team); ask **build / skip / later** for each missing one; Minimal / Standard / Full profiles; hard autonomy caps (no covering tests → no auto-merge; no CI → no Level B; Minimal → Level A); generate only what applies; lessons apply when their capability exists.
- **Verify target** generalizes "dev deploy" by project type (dev env, package install, CLI smoke, emulator, sample data, sandbox plan, docs preview, none). The `deployer` role becomes `verifier/deployer`.
- **Toolkits:** for GitHub CI, prefer **DeployKit** reusable workflows (pinned to a release or SHA) over hand-written pipelines; native CI for other hosts. CI files land through owner scripts, prod/UAT deploy jobs only when the owner asks, and secrets stay with the owner.
- **Optional roles:** market/sales/UI roles can be disabled per project; reviewer, tester and security never can.
- Question bank section K (questions 41–48); `ecosystem.yaml` gains `profile`, `capabilities`, `toolkits`, `roles_enabled`, `commands.verify`/`rollback`; the Definition of Sellable is tailored per project; editor workflows `/verify`, `/feature`.

## v0.4.1 — 2026-12-10
More lessons from going live (`lessons-from-production.md` §11–15):
- Phase 4 starts only after the owner merges the bootstrap PR and CI on the integration branch is green.
- Pre-existing red CI (newly published CVEs, infra flakes) blocks every auto-merge: check the default-branch CI in Phase 0, make "restore a green baseline" the first tasks, add a nightly default-branch CI run, and never skip or weaken checks.
- New golden rule: never discard changes (`restore`, `checkout --`, `reset --hard`, `clean`, `rm -rf`) to make a worktree clean.
- Long-running commands: streaming reporters, timeouts, `tee` to logs, never pipe through `tail`.
- CI attribution guards check only the PR's own commits; disabled dependency alerts are a blind spot; `npm audit fix` can bump framework versions (treat as Medium); re-run the gate after review changes.
- Question 40 (default-branch CI state); Definition of Sellable Q-04 (nightly CI green for 7 days).

## v0.4.0 — 2026-12-10
Lessons from the first production rollout, plus owner-facing workflows.
- **New** `references/lessons-from-production.md`: enforcement self-protection, no self-approval, the Owner Script Standard, hardened push detection, a fallback for plans without branch protection (PR-only merges on completed green checks, deploy actor lock, drift audit), non-vacuous CI checks and pinned bootstrap exemptions, agent vs owner identity, dev/prod DB parity, stale integration branches, dependency alerts.
- **New** `references/feature-intake.md` + `templates/feature-brief.md`: `/feature` → PM research and debate → BUILD / LATER / REJECT verdict with owner override.
- **New** `references/token-management.md`: model tiers per role, context hygiene, token ledger and outlier flags, usage-limit pause/resume.
- **New** `templates/owner-apply.sh`: a self-verifying owner script template (shellcheck-clean; idempotency tested).
- Governance: enforcement paths are always High risk; promotion to Level B requires a bot account; identity section; digest shows overrides and drift flags first.
- `ecosystem.yaml` template: owner/agent identity, hosting capabilities, enforcement paths, model tiers, intake settings.
- Question bank section J (hosting plan, identity, dependency alerts, DB parity, workflow names); Definition of Sellable S-06, S-07, R-06.

## v0.3.0 — 2026-12-10
- Cursor plugin manifest + Cursor marketplace file.
- Google Antigravity plugin manifest.
- One shared skill source for all three editors; `scripts/check-manifests.sh` keeps names and versions in sync.
- README: install steps for Cursor and Antigravity.

## v0.2.0 — 2026-12-10
- Packaged as a Claude Code plugin (`agentkit`) in the `iitdeveloper` marketplace. Skill moved to `plugins/agentkit/skills/agent-ecosystem-setup/`.
- README: plugin install instructions.

## v0.1.0 — 2026-12-10
- Initial release of the `agent-ecosystem-setup` skill: phased process (assess → ask → plan → build → execute), 12-role roster with debate protocol, 3-layer editor-agnostic governance, graduated autonomy (C → B), full logging/audit trail, templates and a safe scaffold script.
