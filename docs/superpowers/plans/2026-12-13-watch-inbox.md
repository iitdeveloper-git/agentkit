# Watch-inbox Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A vendored `scripts/agents/watch-inbox` that polls the Console inbox with zero LLM cost while idle and runs the `/feature` flow headless (`claude -p`) when work appears.

**Architecture:** Three small stdlib modules plus a CLI. `watch_state.py` (state file, spend, failures, pause, lock), `watch_runner.py` (build/run/parse one `claude -p` call), `watch_inbox.py` (config, self-check, tick, continuation loop, CLI). Reuses `console_inbox`, `feature_inbox`, `feature_state`. Tests drive a fake Console (local HTTP server) and a fake `claude` executable.

**Tech Stack:** Python 3.13 stdlib only, `unittest`, `fcntl`, `subprocess`.

**Spec:** `docs/superpowers/specs/2026-12-13-watch-inbox-design.md` (v3, approved 2026-12-13)

## Global Constraints
- Stdlib only; each shipped file starts with the vendored header (`# ruff: noqa`, `# flake8: noqa`, `# fmt: off`) like `console_inbox.py`. POSIX only (`fcntl`).
- Files: lock `.agentkit/watch-inbox.lock`, state `.agentkit/watch-state.json`, kill switch `.agentkit/PAUSE`. `.agentkit/` is resolved from the **main checkout** (`feature_state.main_root`).
- Defaults: `poll_seconds: 30`, backoff cap 300 s with jitter, cooldown after a failure 300 s, `max_consecutive_failures: 3`, `max_calls_per_feature: 20`, `max_risk: Low`, `enabled: false`.
- Never pass `--dangerously-skip-permissions` or `--bare`. Always `--output-format json`, `--max-budget-usd`, `--allowedTools`, and stdin from `/dev/null`.
- The prompt contains only a validated inbox id (`^[A-Za-z0-9_-]{1,64}$`), never requirement text.
- Budget: `budget.daily_usd_soft_cap` and `budget.max_run_hours_per_night` from `ecosystem.yaml`.
- Owner commands (`approve`, `override`, `retry`) are never in the allowlist.

## Review Focus
1. Console down / 5xx / slow: back off, never crash or tight-loop (Task 7).
2. Hostile or malformed `inbox_id` (spaces, quotes, `;`, 200 chars): rejected before it reaches a prompt or shell (Task 4).
3. Corrupt `watch-state.json`: fail closed (paused, reason shown), never reset the spend counter (Task 1).
4. `claude` missing or not logged in: counts as failures and pauses with a clear note (Task 8).
5. `.agentkit/PAUSE` created mid-run, or UTC midnight rollover mid-run: current call ends, next call is refused / spend resets (Tasks 1, 6).

## File Structure
- Create `plugins/agentkit/skills/agent-ecosystem-setup/templates/watch_state.py`
- Create `.../templates/watch_runner.py`
- Create `.../templates/watch_inbox.py` (installed as `scripts/agents/watch-inbox`)
- Create `scripts/test_watch_inbox.py`, `scripts/watch_fakes.py` (fake Console, fake `claude`)
- Modify `.../templates/feature.py` (`status --json`), `.../scripts/scaffold.sh`, `.../templates/ecosystem.yaml`, `.github/workflows/ci.yml`, `README.md`, `CHANGELOG.md`, manifests (version 1.4.0)

---

### Task 1: State file, spend, failures, pause
**Files:** Create `templates/watch_state.py`; Test `scripts/test_watch_inbox.py`
**Interfaces:**
- Produces: `STATE_NAME`; `agentkit_dir(root: Path) -> Path`; `load(root) -> dict` (keys `date`, `spend_usd: float`, `consecutive_failures: int`, `cooldown_until: float`, `last_error: str`); `save(root, state)` (atomic write: temp file + `os.replace`); `add_spend(root, usd: float, today: str) -> float` (resets when `today` differs from stored `date`); `record_failure(root, reason: str, now: float, cooldown_s: int, limit: int) -> bool` (True when this failure tripped the limit and wrote `.agentkit/PAUSE` containing the reason); `record_success(root)`; `paused(root) -> str | None` (reason text or None); `StateCorrupt(Exception)`.
- [ ] Failing tests: `test_add_spend_accumulates_and_resets_on_new_utc_date`, `test_failure_counter_trips_pause_at_limit_and_writes_reason`, `test_success_resets_consecutive_failures`, `test_corrupt_state_file_raises_and_is_not_overwritten` (file bytes unchanged after the error), `test_paused_reads_pause_file`.
- [ ] Run, see failures; implement; run, see pass; commit `feat(watch): state file, spend and failure tracking`.

### Task 2: Single-instance lock
**Files:** Modify `templates/watch_state.py`; Test `scripts/test_watch_inbox.py`
**Interfaces:** Produces `acquire_lock(root: Path) -> int` (fd; raises `AlreadyRunning(Exception)` with message "watch-inbox is already running (lock .agentkit/watch-inbox.lock)"). Uses `fcntl.flock(LOCK_EX | LOCK_NB)` on the main checkout's `.agentkit/`.
- [ ] Failing tests: `test_second_acquire_raises_already_running`, `test_lock_released_when_fd_closed`, `test_worktree_and_main_checkout_share_one_lock` (temp git repo + `git worktree add`).
- [ ] Implement, pass, commit `feat(watch): single-instance lock`.

### Task 3: Config
**Files:** Create `WatchConfig` in `templates/watch_inbox.py` (new file, config section only)
**Interfaces:** Produces `@dataclass WatchConfig(enabled, poll_seconds, max_risk, max_consecutive_failures, max_calls_per_feature, allowed_tools: list[str], daily_usd_soft_cap: float, max_run_hours: float)` and `load_watch_config(root) -> WatchConfig` using `feature_config.parse_yaml_subset` on `ecosystem.yaml`; missing file or block gives the defaults above. Invalid values (non-int, `poll_seconds < 5`, `max_risk` not Low/Medium/High) raise `ConfigError`.
- [ ] Failing tests: `test_defaults_when_no_watch_block`, `test_values_read_from_yaml`, `test_poll_seconds_below_five_rejected`, `test_bad_max_risk_rejected`.
- [ ] Implement, pass, commit `feat(watch): config`.

### Task 4: Runner (one `claude -p` call)
**Files:** Create `templates/watch_runner.py`
**Interfaces:**
- Produces: `valid_inbox_id(s: str) -> bool`; `build_command(claude_bin: str, prompt: str, allowed_tools: list[str], budget_usd: float) -> list[str]`; `@dataclass RunResult(ok: bool, cost_usd: float, is_error: bool, timed_out: bool, denials: list[str], text: str, error: str)`; `run_claude(cmd: list[str], cwd: Path, timeout_s: float) -> RunResult` (stdin `/dev/null`, parses the JSON, maps a missing binary, non-JSON output, non-zero exit, `is_error` and timeout to `ok=False` with an `error`); `START_PROMPT(inbox_id) -> str` and `RESUME_PROMPT(feature_id) -> str` (fixed text; the id is the only variable).
- [ ] Failing tests: `test_build_command_has_json_budget_and_allowlist_and_never_skip_or_bare`, `test_hostile_inbox_ids_rejected` (spaces, `;`, quotes, 65 chars, empty), `test_prompt_contains_only_the_id`, `test_run_parses_cost_and_denials` (fake claude), `test_missing_binary_is_failure_not_crash`, `test_timeout_kills_process_and_reports`, `test_non_json_output_is_failure`.
- [ ] Implement, pass, commit `feat(watch): claude runner`.

### Task 5: Fakes (test seams)
**Files:** Create `scripts/watch_fakes.py`
**Interfaces:** Produces `FakeConsole` (context manager; `http.server` on 127.0.0.1; routes `GET /api/v1/inbox`, `POST …/claim` (409 if not queued), `POST …/status`; methods `queue(id, text, status="queued")`, `reply(id, note)`, `fail_next(n, code=500)`, attributes `statuses: list[(id, status, note)]`, `url`), and `make_fake_claude(dir: Path, script: list[dict]) -> Path` writing an executable that, per call, pops the next scenario step: `{cost, is_error, exit, sleep, effects: [state edits]}` and prints the JSON result; `effects` can create or update `.agentkit/features/FEAT-1.json` through `feature_state`. Env `AGENTKIT_CONSOLE_URL`/`AGENTKIT_INGEST_TOKEN` point at the fake.
- [ ] Failing tests (fakes' own): `test_fake_console_claim_is_atomic`, `test_fake_claude_replays_scenario_and_counts_calls`.
- [ ] Implement, pass, commit `test(watch): fake Console and fake claude`.

### Task 6: Startup self-check and tick decision
**Files:** Modify `templates/watch_inbox.py`
**Interfaces:**
- Produces: `self_check(root, claude_bin) -> list[str]` (problems; empty = ok): `.claude/settings.json` must register a `PreToolUse` hook whose command contains `guard-check`; `claude_bin` must resolve on PATH; `scripts/agents/feature` must exist.
- Produces: `next_action(root, cfg, now: float, today: str) -> Action` where `Action` is a frozen dataclass `(kind: str, inbox_id: str = "", feature_id: str = "", reason: str = "")` and `kind` is one of `idle | paused | budget | cooldown | answer | resume | start`. Order: PAUSE file, daily spend ≥ cap, cooldown, a `waiting-ceo` feature with `feature_inbox.pull_reply` text, a local feature with `status == "running"` (match by inbox id first, so Requeue never starts a second one), else oldest queued item, else `idle`.
- [ ] Failing tests: `test_self_check_flags_missing_guard_hook`, `test_self_check_passes_with_hook_binary_and_feature_script`, `test_paused_beats_everything`, `test_budget_stop_at_cap`, `test_cooldown_blocks_start`, `test_reply_returns_answer_action`, `test_requeued_item_with_local_feature_resumes_not_starts`, `test_oldest_queued_first`, `test_invalid_inbox_id_item_is_skipped_and_reported_needs_info` (Review Focus 2), `test_midnight_rollover_resets_spend` (Review Focus 5).
- [ ] Implement, pass, commit `feat(watch): self-check and decision`.

### Task 7: Polling loop with backoff
**Files:** Modify `templates/watch_inbox.py`
**Interfaces:** Produces `run_forever(root, cfg, *, once: bool = False, sleep=time.sleep, now=time.time) -> int` and `backoff_seconds(attempt: int, base: int, cap: int = 300, jitter=random.random) -> float`. A Console error (URLError, HTTP 5xx, timeout) increments the attempt counter, sleeps with backoff and never raises; success resets it. `sleep` and `now` are injectable so tests run instantly.
- [ ] Failing tests: `test_backoff_grows_and_caps_at_300`, `test_console_500_then_ok_recovers` (FakeConsole `fail_next`), `test_console_down_never_crashes_or_spawns_claude` (Review Focus 1), `test_idle_poll_never_starts_claude` (fake claude call count 0).
- [ ] Implement, pass, commit `feat(watch): poll loop and backoff`.

### Task 8: Run a feature to completion (continuation loop) and failures
**Files:** Modify `templates/watch_inbox.py`
**Interfaces:** Produces `drive_feature(root, cfg, runner, first_prompt: str) -> str` returning the final local status (`done|ended|stopped|waiting-ceo|failed|budget`), where `runner(prompt, budget) -> RunResult` is injected. Loop per the spec: after each call re-read `feature_state.all_features`, add the call's cost with `watch_state.add_spend`, stop on `waiting-ceo`/`done`/`ended`/`stopped`, call again on `running`, stop at `cfg.max_calls_per_feature`, and treat two consecutive calls with no state change as a failure. Failure cases per the spec: (a) feature exists → rely on `feature_inbox.post_status`; (b) crash before claim → item stays queued, failure recorded; (c) claimed but no local feature → `console_inbox.update_status(id, "needs_info", role="manager", note=…)`. Every failure calls `watch_state.record_failure(...)`.
- [ ] Failing tests: `test_feature_needing_three_calls_finishes_via_loop`, `test_stops_at_max_calls_per_feature`, `test_no_progress_twice_counts_as_failure`, `test_waiting_ceo_stops_loop_then_reply_resumes`, `test_crash_before_claim_leaves_item_queued_and_counts_failure`, `test_crash_after_claim_before_feature_posts_needs_info`, `test_three_failures_write_pause_file_with_reason`, `test_missing_claude_binary_pauses_after_three` (Review Focus 4), `test_budget_cap_refuses_further_calls_and_sets_item_note`, `test_pause_file_created_mid_run_stops_before_next_call` (Review Focus 5).
- [ ] Implement, pass, commit `feat(watch): continuation loop and failure handling`.

### Task 9a: Watcher telemetry events (visible in the Console)
**Files:** Modify `templates/watch_inbox.py`; Test `scripts/test_watch_inbox.py`
**Interfaces:** Produces `emit(root: Path, event_type: str, **fields) -> None`, best effort (never raises, 2 s timeout): runs `scripts/agents/log-event` with `AGENT_ROLE=watcher` so the event reaches `logs/events.jsonl` and the outbox, and from there the Console through the existing ingest. Event types: `watch_started`, `watch_run_started` (inbox_id, feature_id), `watch_run_finished` (cost_usd, ok, calls), `watch_paused` (reason), `watch_budget_stop` (spend, cap), `watch_heartbeat` (state, spend, failures; sent at most once per 5 minutes and on every state change, never per poll). No secrets or requirement text in any field.
- [ ] Failing tests: `test_emit_writes_event_to_events_jsonl`, `test_emit_failure_never_raises`, `test_heartbeat_rate_limited_to_once_per_five_minutes`, `test_pause_emits_watch_paused_with_reason`.
- [ ] Implement, pass, commit `feat(watch): telemetry events for the Console`.

### Task 9: CLI, dry-run, `status --json`
**Files:** Modify `templates/watch_inbox.py`, `templates/feature.py`
**Interfaces:** `feature status --json` prints `json.dumps(fs.all_features(root))`. `watch-inbox` CLI: `[--once] [--dry-run] [--status]`. Live runs need `watch.enabled: true` **and** no `--dry-run`; otherwise it only prints `would start feature for <id>` / `would answer <id>` and spends nothing. `--status` prints pause reason, today's spend, failure count. Exit codes: 0 ok, 2 self-check failed, 3 already running, 4 config error.
- [ ] Failing tests: `test_dry_run_prints_would_start_and_never_calls_claude`, `test_disabled_config_forces_dry_run`, `test_status_shows_pause_and_spend`, `test_exit_codes_for_lock_selfcheck_config`, `test_feature_status_json_is_valid_json_list`.
- [ ] Implement, pass, commit `feat(watch): CLI, dry-run, status --json`.

### Task 10: Install, template, CI, docs, version
**Files:** Modify `scripts/scaffold.sh`, `templates/ecosystem.yaml`, `.github/workflows/ci.yml`, `README.md`, `CHANGELOG.md`, the three plugin manifests (1.4.0)
- [ ] Add `watch_state watch_runner watch_inbox` to `engine=(…)`, install `watch_inbox.py` as executable `scripts/agents/watch-inbox` (both normal and `--upgrade` paths); add the commented-out-by-default `watch:` block (`enabled: false`) to the template; add `python3 -B -m unittest -v scripts/test_watch_inbox.py` to the `feature-tests` job; README section "Run it unattended" (kill switch, dry-run first, allowlist, launchd/systemd example as text); CHANGELOG v1.4.0; bump manifests.
- [ ] Verify: `bash scripts/check-manifests.sh`; `bash -n` on scaffold.sh; scaffold into a temp repo and run `scripts/agents/watch-inbox --status`; ruff check on the vendored files passes in the host-project lint test already in `test_feature.py`.
- [ ] Commit `feat(watch): install, docs, v1.4.0`.

### Task 11: Live guard-check smoke test (opt-in)
**Files:** Test `scripts/test_watch_inbox.py`
- [ ] `test_live_guard_check_blocks_push_under_claude_p` — skipped unless `AGENTKIT_LIVE_CLAUDE=1`. Builds a temp repo with a PreToolUse hook that exits 2 on `git push`, runs `watch_runner.run_claude` with `--model haiku --max-budget-usd 0.5`, and asserts the hook log shows the call and nothing was pushed (spec acceptance 7).
- [ ] Run once manually with the env var set and paste the output into the PR. Commit `test(watch): live guard-check smoke test`.

## Console visibility
- **Already visible, no Console change:** inbox status moves (`in_progress`, `needs_info`, `rejected`, `done`) and notes; every hook event from the headless runs (builder, reviewer, tester, tool calls, mistakes) flows through the normal telemetry, so Execution Flow, Agent Inspector and Activity show the work as they do for interactive sessions.
- **Added here (Task 9a):** `watch_*` events so the Activity feed shows when the watcher started, ran, paused or stopped on budget.
- **Follow-up in `agentkit-console` (separate spec, not part of this plan):** a "Watcher" status card (running / idle / paused + reason, today's spend vs cap, last heartbeat, last failure) built from the latest `watch_*` events, plus a Pause button once the Console can reach the repo machine. Also the v1.1 heartbeat-based auto-requeue.

## Self-review
- Spec coverage: lock → T2; poll/idle zero cost → T7; hostile text → T4/T6; continuation loop + max calls → T8; spend/budget → T1/T8; failure cases a/b/c + circuit breaker + cooldown → T1/T8; PAUSE → T1/T6/T8; allowlist, no skip/bare → T4; guard-check self-check → T6; live proof → T11; dry-run/config default off → T3/T9; Requeue duplicate → T6; install/enforcement path → T10. Heartbeat/auto-requeue is v1.1 and deliberately absent.
- Acceptance checks 1–11 map to: 1→T7, 2→T8 (+manual on sendrin), 3→T8, 4→T6/T8, 5→T8, 6→existing gate (manual on sendrin), 7→T11, 8→T2, 9→T8, 10→T8, 11→T8.
