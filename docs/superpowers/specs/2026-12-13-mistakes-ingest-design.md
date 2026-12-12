# Sending mistakes to the Console: design

Status: **approved and implemented** (agentkit-console#4, agentkit #23). Date: 2026-12-13. Spans two repos: agentkit (plugin) and agentkit-console.

## Intent
Mistakes are logged on each machine (`logs/mistakes.jsonl`, outbox table `mistakes`, shipped in v1.3.2) but never leave it, so the hosted Console shows "Mistakes: 0" for every agent and cannot drive the coaching and circuit-breaker views.

## Goals
- Console accepts mistakes on the existing ingest path, scoped by the token's org and repo exactly like events.
- The outbox sends unsynced mistakes in the same flush as events and marks them synced only after a 2xx.
- Safe to resend: the same `mistake_id` twice stores one row.

## Non-goals
Editing or deleting mistakes in the UI; changing how the Console computes Blocked/Stale (separate, offered earlier); backfilling other machines.

## Anti-goals
- A token for repo A writing mistakes for repo B or another org (org/repo always come from the token, never from the payload).
- Secrets reaching the server: the sender sends only already-redacted ledger fields; the server also caps field lengths.

## Approaches
| Option | Trade-off | Decision |
|---|---|---|
| A. Add an optional `mistakes` list to `POST /api/v1/ingest` | One request, one token, one rate limit, old clients unaffected (field is optional) | **Proposed** |
| B. New `POST /api/v1/mistakes` | Cleaner separation, but a second flush path, retry logic and rate limit | Rejected |

## Design
- **Console:** table `mistakes(org_id, repo_id, mistake_id, ts, agent, model, task_id, category, severity, caught_by, description, check_added, files_json, received_at, PRIMARY KEY(org_id, repo_id, mistake_id))`; insert is `ON CONFLICT DO NOTHING`. `validate_ingest_payload` checks the list (max 50, required `mistake_id`, `category`, `ts`; category and severity from the known sets; string caps). The reader/overview counts come from this table in server mode.
- **Plugin:** `flush_outbox` also selects `synced = 0` rows from `mistakes`, adds `"mistakes": [...]`, and marks both sets synced on 2xx. An older Console that ignores the field returns 2xx, so the plugin must check the response's `mistakes_accepted` count and keep rows unsynced when it is absent.

## Testing
Console: token-scoped insert, duplicate id stored once, other repo's token cannot write, bad category rejected (400, nothing stored), oversize rejected. Plugin: fake server receives both lists; non-2xx keeps both unsynced; an old server (no `mistakes_accepted`) keeps mistakes unsynced; mistakes flush when there are no events.

## Open questions
1. OK to change `agentkit-console` (a hosted service) for this? I will open a PR there and not deploy.
2. Console's Blocked rule stays as is for now: yes?
