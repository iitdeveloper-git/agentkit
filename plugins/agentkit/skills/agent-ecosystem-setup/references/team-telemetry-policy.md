# Team telemetry policy (multi-developer / multi-laptop mode)

When `team.mode: team` is configured in `ecosystem.yaml` (and developers configure `AGENTKIT_CONSOLE_URL` + `AGENTKIT_INGEST_TOKEN` outside Git), AgentKit consolidates engineering telemetry across team laptops and CI runners.

## 1. What is tracked (`telemetry.level: metadata` default)
- Event metadata: timestamp, repository name, machine label (`AGENT_MACHINE_ID`), session & subagent lineage (`session_id`, `parent_session_id`), agent role, model, runtime, task ID, event type (`task_started`, `gate`, `review_verdict`, `guardrail_blocked`, `enforcement_override`, `hook_*`), tool name, short redacted summary (`<= 240` chars), relative file paths, result, and token usage.
- Quality-control mistakes (`logs/mistakes.jsonl`) and task snapshots (`tasks/*/*.md`).
- Developer attribution on the Console server is derived **strictly from the scoped `AGENTKIT_INGEST_TOKEN`** (never from unverified client headers).

## 2. What is NEVER collected or transmitted
- `.env` files, API keys, passwords, private keys, JWTs, or database URIs.
- Full source file contents, terminal stdout/stderr logs, or personal browsing/non-repo activity.
- Client-side redaction (`telemetry_outbox.redact`) runs **before** writing to `.agentkit/state.db` or `logs/events.jsonl` and **before** any HTTPS push.
- Built-in redaction patterns are generic. A project can add its own through the `AGENTKIT_EXTRA_SECRET_PATTERNS` environment variable: Python regexes separated by `;;`. An invalid regex is skipped without a warning, so test each pattern before relying on it.

## 3. Retention & pruning
- **Local outbox (`.agentkit/state.db`):**
  - When remote Console sync is active, rows marked `synced = 1` are pruned after `14` days (`retention_days`).
  - In local-only mode, rows older than `14` days are pruned regardless of `synced` status so the SQLite DB stays bounded.
- **Remote Console (Postgres):** configurable retention (default `90` days for raw `hook_*` telemetry; `365` days for action events, mistakes, and task outcomes).

## 4. Token security & rotation
- `AGENTKIT_INGEST_TOKEN` is **write-only** (append events/mistakes only; cannot query other developers' or other repos' data) and scoped per developer + repository.
- Tokens are stored outside Git (`~/.agentkit/env` or CI secrets), transmitted only over HTTPS (or `localhost` in local dev) with redirects disabled, and support immediate revocation and rotation from the Console admin CLI/UI.
