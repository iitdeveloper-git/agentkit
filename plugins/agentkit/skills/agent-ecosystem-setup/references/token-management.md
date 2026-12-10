# Token and usage-limit management

Tokens are the ecosystem's running cost, and plan usage limits are its throughput ceiling. Most of the waste comes from three things: **oversized context**, **using the strongest model for everything**, and **unbounded loops or debates**.

## 1. Model tiers per role
Set these in `ecosystem.yaml` → `models`. Choose a tier per role; the concrete model names are config, not code.

| Tier | Default roles |
|---|---|
| **fast/cheap** | manager routing, log summaries, digest, status reports, docs drafts, marketing drafts, intake triage |
| **strong** | cto (weekly and on escalation only), architect, reviewer, security, builders on Medium/High tasks |
| **default** | builders on Low tasks, tester, PM, market analyst |

Use a different model or vendor for the builder and the reviewer. This improves review quality and also splits usage across separate quotas.

## 2. Context hygiene (the biggest saving)
- Give each agent only its task file, the spec, and the files relevant to the task. Never the whole repo or whole directories.
- **Summarize tool output before it enters context.** Pass test runs, CI logs and diffs as summaries (for example: "1583 passed, 2 failed: test_a, test_b" plus the failing tracebacks only).
- Use code search/indexing tools (for example a codebase-memory MCP, ripgrep) instead of reading whole files.
- Keep role files, `AGENTS.md` and rules short, because they load into every session. Move detail into on-demand references.
- Compact or restart long sessions at natural boundaries (end of a task). Carry state in `tasks/` and the logs, not in chat history.

## 3. Budget and ledger
- `log-event` records `tokens_estimate` (and the runtime/model) for every agent step.
- `status-report` and the dashboard show tokens **per task, per role and per day** against `budget.daily_usd_soft_cap`.
- **Outlier rule:** a task that uses more than 3× the median for its size is flagged in the digest. The usual cause is context bloat or a loop.
- Hard stops: the daily budget, the maximum night run time, a maximum of 3 retries per task, and a maximum of 2 debate rounds.

## 4. Usage limits
- When a runtime reports a usage or rate limit, `run-loop` writes a checkpoint, logs `usage_limit_pause` with the reset time if one is known, and either switches to another configured runtime for the roles that allow it, or waits and resumes from the checkpoint.
- Schedule heavy work (full test suites, big refactors, audits) inside the night window so the daytime quota stays free for the owner.
- Never retry a limited call in a tight loop.

## 5. Weekly review
Once a week, the manager adds a short cost section to the digest: the top 5 most expensive tasks and why, tier changes it suggests, and context files that grew too large.
