# Watch-inbox: start `/feature` automatically from the Console inbox

Status: **draft v3, needs owner approval** (v2: single-instance lock, pre-feature failures, guard-check under headless; owner decided: Low-risk only in v1, heartbeat/auto-requeue stays v1.1) · Date: 2026-12-13 · Defaults below are my calls unless marked "owner".

## Why
Today a CEO requirement typed in the Console waits until someone opens an AI session and runs `feature new --from-inbox`. The owner wants the Console to feel like a control plane: submit or reply in the UI, and the repo's team picks it up. The cost of waiting must stay near zero, and the human keeps the final say.

## Findings that shape the design
- `run-loop` is described in `governance.md` but **not shipped**; this is a new script, not a flag on it.
- The feature engine cannot run by itself: `feature next` only prints jobs, and an LLM session runs the subagents. The watcher therefore has to start a headless `claude -p` when work exists.
- Already in place and reused: atomic claim (`POST /api/v1/inbox/{id}/claim`), status reporting (`feature_inbox.py`), CEO reply pickup (`pull_reply` / `feature answer`), owner-only commands behind `require_terminal` (`approve`, `override`, `retry`), `budget:` and `autonomy:` in `ecosystem.yaml`.

## Goals
1. `scripts/agents/watch-inbox` polls the Console every 30 s with **zero LLM calls while idle**.
2. A queued item, or a CEO reply to a `waiting-ceo` feature, starts one headless run of the feature flow.
3. Nothing the CEO can only decide is decided by the watcher: Medium/High risk, guardrail overrides and releases still wait for the owner.
4. Safe to leave running unattended for a night.

## Non-goals
- No new Console endpoints in v1 (see "Console side").
- No deploys, no merges to `main`, no changes to guardrails or `ecosystem.yaml` by the watcher.
- No multi-repo daemon; one watcher per repo checkout.
- Not a replacement for interactive `/feature`.

## Anti-goals (a failure even if it "works")
- An unattended agent that runs commands from inbox text it was never meant to obey.
- A loop that keeps spending after repeated failures.
- Two runs on the same item, or an item stuck `in_progress` forever.

## Spike results (2026-12-13, Claude Code 2.1.346, throwaway repo, haiku, ~$0.01)
Verified, so the design relies on them:
- A project `PreToolUse` hook **fires under `claude -p`** and its exit-2 block holds (`git push origin main` was refused).
- It **also fires for subagents** started by the Agent tool (hook log showed `agent=general-purpose`); a push attempted by a subagent was blocked.
- `--allowedTools "Bash(echo:*)"` is enforced headless: an unlisted command is **denied, not run**, and the JSON output lists it in `permission_denials` (the watcher can log these).
- `--output-format json` returns `total_cost_usd`, `num_turns`, `is_error`, `terminal_reason` per call.
- This CLI has **no `--max-turns`**; it has `--max-budget-usd` (per-call cost cap). `--bare` **skips hooks** and must never be used by the watcher.
- Headless needs `< /dev/null` (or real stdin) or it waits ~3 s for piped input.

## Design

**Where it runs (my default):** on the developer machine or a dedicated box that has the repo, `~/.agentkit/credentials` and the Claude CLI. Foreground process; a launchd/systemd unit is documented, not shipped. A sleeping laptop simply pauses polling; nothing is lost because items stay queued in the Console.

**Single instance:** at startup the watcher takes an exclusive `fcntl.flock` on `.agentkit/watch-inbox.lock` and exits with a clear message if it is already held, so two accidental watchers in one repo can never race or start duplicate runs. (POSIX only in v1; the lock is released by the OS if the process dies.)

**Loop** (stdlib Python, vendored like `console_inbox.py`):
1. Stop if `.agentkit/PAUSE` exists or `watch.enabled` is false. Respect `budget.daily_usd_soft_cap` and `max_run_hours_per_night`.
2. Local first: a feature in `waiting-ceo` whose inbox item has a new CEO reply (`feature_inbox.pull_reply`) → run `feature answer`, then resume.
3. Else, if no feature is running and the inbox has a queued item → start a run.
4. Else sleep 30 s (+ jitter; exponential backoff to 5 min when the Console is unreachable).

**Starting a run:** `claude -p` with a fixed prompt that contains only the **inbox id**, never the requirement text. The `/feature` flow fetches the text itself and already treats it as the CEO's request that the product manager may reject. Permissions come from an explicit `--allowedTools` allowlist kept as narrow as possible: `Bash(scripts/agents/feature:*)`, `Bash(scripts/agents/gate:*)`, the project's own test and lint commands, and `git` only inside `.worktrees/`. `--dangerously-skip-permissions` is never used. **Startup self-check:** before the first run the watcher refuses to start unless the repo's `.claude/settings.json` registers the `guard-check` PreToolUse hook, and acceptance test 7 proves the hook still fires under `claude -p` (a blocked command must stay blocked headless). Hard timeout per run from `max_run_hours_per_night`. **Protected paths (final review C2):** every call also gets a fixed, non-configurable `--disallowedTools` list denying `Edit`/`Write` on `.agentkit/**`, `.claude/**`, `ecosystem.yaml` and `scripts/agents/**`; allowlist entries that start with `-` or contain a space-led `-` are a config error. Before **every** call the watcher re-runs the self-check (which also rejects `disableAllHooks: true` in project, local or user settings, and requires a hook command token ending in `scripts/agents/guard-check`) and compares sha256 hashes of `.claude/settings.json`, `.claude/settings.local.json`, `ecosystem.yaml` and `~/.claude/settings.json` with a baseline taken ONCE per watcher process (re-review N1: a per-drive baseline would adopt a change made by the last call of the previous drive); any change writes PAUSE ("protected config changed during run: <file>") and launches nothing. **Interactive work (final review C1):** `feature next --resume` clears the claims of every feature, so the watcher returns idle while any feature without `inbox_id` is running or any feature holds live claims.

**Risk ceiling:** the existing autonomy gate already holds Medium/High for the owner; the watcher adds nothing that bypasses it. (An earlier draft had a `watch.max_risk` setting; it was never enforced, so v1 drops it from the config. A config that still sets it gets a stderr warning: "watch.max_risk is not enforced in v1 (Medium/High work always stops at the owner gate)".) Owner-only commands keep failing without a terminal, which is the intended guard.

**Finishing a feature takes many calls.** One `claude -p` call is bounded by its context and `--max-budget-usd`, not by "the feature". The watcher therefore runs a **continuation loop** per feature:
1. Call `claude -p` (first call: start from the inbox id; later calls: `feature next --resume`).
2. After each call read the local feature status (`feature status --json`) and the call's JSON result.
3. Status `running` → call again; `waiting-ceo` → stop and go back to polling for a reply; `done`, `ended` or `stopped` → stop.
Caps: at most `watch.max_calls_per_feature` calls (default 20), and no more than `max_run_hours_per_night` wall time. A call that makes no progress (same feature state and no new commits or results) twice in a row counts as a failure.

**Spend tracking and the budget.** Every call is run with `--output-format json --max-budget-usd <remaining>`, where `<remaining>` = `budget.daily_usd_soft_cap` minus today's total. The watcher adds each call's `total_cost_usd` to `.agentkit/watch-state.json` (keyed by UTC date) and refuses to start a call when the day's total reaches the cap. A call that hits its `--max-budget-usd` ends as a failure and the item goes to `needs_info`. The cap is a soft cap because spend is only known after each call; the per-call limit bounds the overshoot to one call. **Reservation (final review I2):** before launching, the watcher writes `in_flight: {reserved_usd, since}` and adds the per-call cap to today's spend under the state lock (if that write fails, nothing is launched and PAUSE is written); after the call it replaces the reservation by the real cost (or keeps the cap when the cost is unknown) and clears `in_flight`. A live start that finds `in_flight` left by an unclean exit counts it as one failure (cooldown) and keeps the charge.

**Failure handling:** the watcher counts failures itself, independent of any local feature. A run that exits non-zero or times out:
- *after* `feature new --from-inbox` created a feature: reported as `needs_info` ("stopped: …") by the existing reporter;
- *before* a feature exists (crash while starting, claim not made): the item stays `queued`; the watcher records the failure in `.agentkit/watch-state.json` and backs off so the same item is not retried in a tight loop;
- *after the claim but before a feature was written* (no local record for `feature_inbox.py` to report): the watcher posts `needs_info` to that inbox id itself (note: "watcher run failed before the feature started; requeue to retry").

In every case the failure counter increments; after `max_task_fails` consecutive failures (default 3) the watcher pauses itself and writes `.agentkit/PAUSE` with the reason. A cooldown of 5 min follows any failure.

**Config** (`ecosystem.yaml`, new optional block, default off):
```yaml
watch:
  enabled: false
  poll_seconds: 30
  max_consecutive_failures: 3
  max_calls_per_feature: 20
  allowed_tools: []   # filled by setup; owner reviews
```

**CLI and exit codes:** `watch-inbox [--once] [--dry-run]`, `watch-inbox --status` (read-only, takes no lock), `watch-inbox --resume` (owner: clears PAUSE, the failure counter, cooldown and halted features under the state lock; cannot be combined with other flags). Exit codes:

| Code | Meaning |
|---|---|
| 0 | ok (also Ctrl-C, and a closed stdout during dry-run) |
| 1 | an `--once` poll errored (for example the Console was unreachable) |
| 2 | self-check failed (each problem printed; nothing launched) |
| 3 | already running (single-instance lock held) |
| 4 | config/state error: bad `ecosystem.yaml`, not a git repo, corrupt or busy `watch-state.json`, or a failure that could not be recorded |
| 64 | usage error |
| 129 / 143 | stopped by SIGHUP / SIGTERM during a live run: claude's process group is killed, its reservation stays charged, the next start counts it as one failure |

**Rollout:** `--dry-run` first (prints "would start feature for item X", spends nothing, is the default for the first run), then enabled on one repo (sendrin) at Low risk, then widened.

## Console side (v1.1, optional)
Stale claims: an item claimed by a watcher that crashed stays `in_progress`. v1 relies on the existing admin **Requeue**. v1.1 adds a heartbeat on the status endpoint and an automatic requeue after N minutes without one. Not needed to ship v1.

## Approaches considered
| | Idea | Trade-off |
|---|---|---|
| **A (chosen)** | New vendored script that polls and launches `claude -p` | Smallest, no Console change, idle cost zero; needs allowlist care |
| B | Console pushes a webhook/SSE to the repo machine | Instant, but needs an inbound path to developer laptops and a new trust surface |
| C | Always-on interactive session that polls | Burns tokens while idle; session can hang; rejected |

## Security notes
- The script lives in `scripts/agents/`, an enforcement path: it lands through the owner-apply script, not through an agent commit.
- Token comes from `~/.agentkit/credentials`; it is write-only and scoped to one repo (see agentkit-console PRs #6–#8).
- Inbox text is untrusted: never interpolated into the prompt or a shell command.

## Left to the builder
Exact allowlist strings per OS, the `--resume` mechanics after a reply, log format, test seams (fake Console + fake `claude`).

## Known limits
- The risk ceiling only stops merges: the product manager classifies risk *inside* the run, so a High request still costs a PM and architect call before it waits for the owner.
- The lock file lives in the main checkout (found with `git rev-parse --git-common-dir`), so worktrees share it; two machines each have their own lock and rely on the Console's atomic claim.
- Requeueing in the UI an item that already has a local feature: the watcher looks up a local feature by inbox id first and resumes it instead of starting a second one.
- Budget reached at *start* time (no local feature yet): the watcher posts nothing, because `needs_info` would take the item off the queue. The item stays `queued` and the reason is in `.agentkit/watch-state.json` and `watch-inbox --status`. Acceptance check 11 ("the UI item says why") is therefore met only for a budget stop *during* a feature's run, not for one before the feature starts.
- Two machines on one repo: an item in `in_progress` may have been claimed by the other machine's watcher. When a run fails before a local feature exists, the watcher posts `needs_info` (failure case "after the claim but before a feature was written") for an item that is `in_progress`, and that could overwrite the other watcher's status. One watcher per repo is the supported setup in v1.
- A feature whose open tasks all wait for owner approval (`waiting-owner`) stops the watcher's calls for it and blocks new starts until the owner runs `feature approve <task>`. A watcher failure on a feature halts that feature (recorded in `watch-state.json`) until the owner runs `watch-inbox --resume`.

- Budget is per **UTC day** and re-read before every call, so a drive that crosses 00:00 UTC can spend up to 2x `daily_usd_soft_cap` in one night (not "per night").
- `max_run_hours_per_night` and `max_calls_per_feature` apply **per drive** (one start/resume of one feature). A drive that hits either counts as a failure and halts the feature, so in practice they are per feature until `watch-inbox --resume`.
- A CEO reply to a `needs_info` that the watcher posted after a failure is ignored until `watch-inbox --resume`: the feature is halted and still `running` locally, not `waiting-ceo`.
- `list_inbox` does not paginate. Checked against the Console (`store.list_inbox_items`, `GET /api/v1/inbox`): today it returns every item for the repo, newest first, and the client sends no page/limit parameter, so nothing is missed. If the Console adds paging, the watcher would see only the first (newest) page and could miss the oldest queued item.
- Unsubmitted job claims of a watcher call stay live for up to 2 h (`CLAIM_SECONDS`) after the call crashes, times out, stops at the budget, or is halted and cleared with `--resume`; the C1 rule keeps the watcher idle until they expire.
- Allowlisted Bash entries can write files or run code: `Bash(git log:*)` / `Bash(git diff:*)` via `--output=<path>`, test runners via project code. The `--disallowedTools` list reduces but does not eliminate this; the integrity check detects a config change only after the fact (before the next call). Production-critical repos should run the watcher in a sandbox or container.
- **Ruling 1 (corrected):** START/RESUME prompts are plain text (no `/feature` slash command). Their headless behaviour is **still unverified**: the opt-in live test (acceptance 7) checks only that a PreToolUse hook blocks a push under `claude -p`; it does not run these prompts. It stays unverified until the owner runs the live test and one real item once.

## Acceptance (owner can verify)
1. Idle for an hour: no `claude` process, no cost entries.
2. Queue an item: a run starts within ~60 s, status moves `in_progress` → `done`/`needs_info`/`rejected` in the UI.
3. Reply to a `needs_info` item in the UI: the run resumes without manual action.
4. `touch .agentkit/PAUSE`: nothing starts; remove it: work resumes.
5. Three forced failures in a row: the watcher pauses itself and the UI shows why.
6. A Medium/High item stops at the owner gate.
7. Under the watcher's `claude -p`, a command `guard-check` forbids (e.g. a push to `main`) is blocked, same as in an interactive session.
8. Starting a second watcher in the same repo exits immediately with "already running".
9. Killing `claude -p` before the feature exists still counts toward the 3-failure pause and never spins in a tight loop.
10. A feature that needs more than one `claude -p` call finishes through the continuation loop, and stops at `max_calls_per_feature` if it never converges.
11. With `daily_usd_soft_cap` set low, the watcher stops starting calls once `watch-state.json` shows the day's spend at the cap, and the UI item says why.
