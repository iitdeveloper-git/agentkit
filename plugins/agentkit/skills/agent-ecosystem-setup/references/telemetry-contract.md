# Telemetry contract (v1.0): local outbox, attribution, and optional Console sync

AgentKit keeps **Git as the source of truth** for rules (`AGENTS.md`, `ecosystem.yaml`), roles, coaching notes, and task specs, while emitting structured telemetry for local dashboards (`build-dashboard`, `agentkit-console --repos ...`) and optional remote team aggregation (`AgentKit Console`).

Everything in this contract uses **Python standard library only** (`sqlite3`, `urllib.request`, `json`, `uuid`). Core AgentKit requires **no database server, no `pip install`, and no DB URI or server IP inside the repo**.

---

## 1. Shared main-repo state & attribution lineage

### Main-repo path resolution (mandatory for worktrees)
All worktrees share one `.agentkit/` directory in the **main repo root**, resolved by walking parent directories from `cwd` (then `script_root`) for `.git` / `commondir`, falling back to `git rev-parse --path-format=absolute --git-common-dir` (parent directory). Never store `.agentkit/state.db` or `.agentkit/session-roles.json` relative to a subdirectory or `.worktrees/<TASK-ID>/`, or worktree events will split across isolated DBs. Always add `.agentkit/` to `.gitignore`.

### Env exports & `session-roles.json`
1. `run-task`, `review-task`, and `run-loop` must export these environment variables for every agent or subagent process they start:
   - `AGENT_ROLE`, `AGENT_TASK_ID`, `AGENT_MODEL`, `AGENT_RUNTIME`
   - `AGENT_SESSION_ID`, `AGENT_PARENT_SESSION_ID`, `AGENT_PARENT_ROLE`, `AGENT_MACHINE_ID`
2. Write/update `.agentkit/session-roles.json` **atomically** (write to `session-roles.json.tmp.<pid>`, then `os.replace`) mapping `session_id -> {role, task_id, model, runtime, parent_session_id, parent_role}`.
3. `log-event` resolves attribution in this strict order:
   1. Explicit CLI flags / `AGENT_*` environment variables
   2. `.agentkit/session-roles.json` lookup by `session_id`
   3. `.worktrees/<TASK-ID>/...` regex match against `cwd` and hook payload (for `task_id`)
   4. `"orchestrator"` only for unmapped coordinator hooks; otherwise `"unknown"` / `"unassigned"`.

### Attribution success metric (strict denominator)
`>= 95%` attribution is measured **separately** for:
1. `action_events` (`agent != "unknown"`), and
2. `hook_*` events inside attributed task/worktree sessions (`agent not in {"unknown", "orchestrator"}` **and** `task_id == <TASK-ID>`).

---

## 2. Versioned JSON schemas (`schema_version: "1.0"`) & telemetry level

Default `telemetry.level` is **`metadata`**: only allowlisted fields below are kept (no raw `.env`, source blobs, or terminal stdout). Secret redaction runs **before** writing to JSONL or SQLite.

### Event (`events.jsonl` + SQLite `events`)
```json
{
  "schema_version": "1.0",
  "event_id": "uuid4",
  "ts": "2026-12-11T00:00:00Z",
  "repo": "sendrin",
  "machine_id": "ravi-macbook",
  "session_id": "sess-123",
  "parent_session_id": null,
  "runtime": "claude",
  "model": "claude-sonnet-4-6",
  "agent": "builder",
  "parent_agent": null,
  "task_id": "TASK-042",
  "event_type": "review_verdict",
  "tool": "",
  "summary": "Adversarial review: APPROVED",
  "files": ["apps/api/auth.py"],
  "result": "approved",
  "tokens_estimate": 4200
}
```
High-volume hook telemetry (`hook_posttooluse`, `session_start`, `session_stop`, `subagent_stop`) uses the same schema and is hidden by default in dashboards (with a toggle to show).

### Mistake (`logs/mistakes.jsonl` + SQLite `mistakes`)
```json
{
  "schema_version": "1.0",
  "mistake_id": "uuid4",
  "ts": "2026-12-11T00:00:00Z",
  "repo": "sendrin",
  "machine_id": "ravi-macbook",
  "agent": "builder",
  "model": "claude-sonnet-4-6",
  "runtime": "claude",
  "task_id": "TASK-042",
  "category": "wrong-contract",
  "severity": "medium",
  "files": ["scripts/agents/worktree"],
  "caught_by": "reviewer",
  "description": "Missing --worktree flag leaked agent git identity",
  "check_added": "pending-cto-triage"
}
```

### Task snapshot (SQLite `task_snapshots`)
Derived from `tasks/{backlog,in-progress,review,waiting-owner,done}/*.md`:
`{schema_version, ts, repo, task_id, title, status, risk, size, owner_agent, claimed_by, branch, sellable_item, reject_count}`.

---

## 3. Local SQLite outbox (`.agentkit/state.db`) & performance (`p95 < 100ms`)

- `log-event` and `log-mistake` auto-create `<MAIN_ROOT>/.agentkit/state.db` (gitignored under `.agentkit/`) with:
  - `PRAGMA journal_mode=WAL;`
  - `PRAGMA synchronous=NORMAL;`
  - `PRAGMA busy_timeout=50;` (50ms connection timeout; if locked by concurrent writers, catch `OperationalError` and never fail/stall the hook).
- **JSONL → SQLite reconciliation:** before enabling P3 remote sync, run `log-event --reconcile-jsonl` to backfill any `schema_version=1.0` events in `logs/events.jsonl` that were skipped in SQLite due to a transient lock (`INSERT OR IGNORE`).
- **Retention pruning:** every row carries `synced INTEGER NOT NULL DEFAULT 0` and `synced_at TEXT`. When remote sync is enabled, prune `synced = 1 AND synced_at < cutoff` (`14` days default). In **local-only mode** (no remote configured), prune rows older than `retention_days` regardless of `synced` state so `state.db` never grows unbounded.
- **Debounced dashboard rebuild (`O_EXCL` lock):** `build-dashboard` uses an atomic `O_EXCL` lock file (`.agentkit/.dash_build.lock`, cleaned in `finally:` with stale lock break > 120s) + `60s` timestamp debounce, running detached (`start_new_session=True`) and completing in `< 1s` at `10,000` events.
- **Read-only local UI readers:** `agentkit-console --repos ...` opens `<repo>/.agentkit/state.db` with SQLite URI `mode=ro` (`uri=True`) so readers never acquire write locks.

---

## 4. Optional remote Console sync (for multi-machine / 4+ developer teams)

If a developer or CI runner configures **outside Git** (e.g. `~/.agentkit/env` or CI secrets):
- `AGENTKIT_CONSOLE_URL` (DNS URL, e.g. `https://console.example.com`)
- `AGENTKIT_INGEST_TOKEN` (scoped, write-only, revocable/rotatable token issued per developer + repo)

Then on `session_stop`, `subagent_stop`, or explicit `--flush-outbox` (NOT on every `PostToolUse` hook, and skipped completely when env vars are unset):
1. Spawn a detached flush (`urllib.request` POST to `${AGENTKIT_CONSOLE_URL}/api/v1/ingest`, `sync_batch_size: 50`, `1.5s` timeout).
2. On `2xx`, mark rows `synced = 1` with `synced_at`. On offline/error, keep `synced = 0` and never fail the hook.

### Security & Ingest Server Requirements
- **Never give agents a raw database URI or hardcoded server IP.**
- **Write-only, revocable tokens:** server validates rate limit, payload size limit, and `schema_version`, resolves `developer_id` + `repo_scope` from the token, and performs idempotent upserts.
- **Read-only Console first:** task claiming (`Claimed by`) stays in Git; UI approvals wait until strong IAM auth + audit logging are enabled.
