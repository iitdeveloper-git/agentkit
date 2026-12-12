# Mistakes ingest Implementation Plan

> For agentic workers: use superpowers:executing-plans. Test first, watch it fail, then implement.

**Goal:** mistakes logged on a machine reach the Console and show per agent.
**Architecture:** optional `mistakes` list on `POST /api/v1/ingest`; Console stores it scoped by token; the plugin's outbox sends and marks synced only on the Console's confirmation.
**Spec:** `docs/superpowers/specs/2026-12-13-mistakes-ingest-design.md` (approved 2026-12-13).

## Global Constraints
- Org, repo and developer come from the token, never the payload. Max 50 mistakes per request. Duplicate `mistake_id` stores one row.
- Plugin side stdlib-only; keep the lint-exempt header. Console untouched beyond its own PR; nothing deployed.
- agentkit-console is read-only on watched repos (unchanged).

## Review Focus
- Old Console (ignores the field) returns 2xx: mistakes must stay unsynced.
- Payload with events empty and mistakes present must still be processed.
- Bad category or oversize field rejects the whole request with 400 and stores nothing.
- Token of repo A cannot write rows visible to repo B.
- Overview counts per agent match the stored rows.

### Task 1 (agentkit-console, branch `feat/mistakes-ingest`): validation
**Files:** `src/agentkit_console/ingest.py`, `tests/test_server_p3.py`
**Produces:** `validate_ingest_payload(payload) -> list[dict]` keeps its signature; new `validate_mistakes(payload) -> list[dict]`; `MAX_BATCH_MISTAKES = 50`; `MISTAKE_CATEGORIES`, `MISTAKE_SEVERITIES`.
- [ ] Tests: valid mistake accepted; missing `mistake_id`/`category`/`ts` rejected; unknown category, unknown severity, 51 items, description over 2000 chars rejected; absent `mistakes` gives `[]`; events-only payload with no `events` key but with mistakes is valid.
- [ ] Run, see them fail. Implement `validate_mistakes`, and let `validate_ingest_payload` accept a missing `events` when `mistakes` is present. Run, pass.

### Task 2 (console): storage and endpoint
**Files:** `src/agentkit_console/store.py`, `src/agentkit_console/app.py`, `tests/test_server_p3.py`
**Consumes:** `validate_mistakes`. **Produces:** `Store.ingest_mistakes(token, mistakes) -> int` (rows newly stored); ingest response gains `mistakes_accepted` (count of rows in the request that are now stored, including duplicates).
- [ ] Tests through the HTTP client: stored under the token's org/repo; same id twice gives one row and `mistakes_accepted` 2 then 1 stored; token for repo B cannot read A's rows via the store's list call; 400 stores nothing, including valid siblings; mistakes-only request returns 200.
- [ ] Add table `mistakes` (design's columns) in the schema block with `_ensure_*` style migration; implement `ingest_mistakes` with `ON CONFLICT DO NOTHING`; call it from the ingest route after events.

### Task 3 (console): show them
**Files:** `src/agentkit_console/store.py` (server-mode overview/scorecard paths that hard-code `"mistakes": 0`, around the lines 957, 1013, 1028, 1045), `tests/`
- [ ] Test: after ingest, the agent scorecard shows the count and the overview lists the mistake; with none, still 0.
- [ ] Replace the hard-coded zeros with counts read from the table, scoped to the viewer's org and repo filter.
- [ ] Run the whole console suite (35+ tests). Commit; open PR (no deploy).

### Task 4 (agentkit, branch `feat/mistakes-sync`): plugin sends them
**Files:** `templates/telemetry_outbox.py`, `scripts/test_telemetry.py`, `CHANGELOG.md`, three plugin manifests + README badge (1.3.3)
**Produces:** `flush_outbox` payload key `"mistakes"`; sync marks `mistakes.synced = 1` only when the response JSON has `mistakes_accepted >= len(sent)`.
- [ ] Tests with a fake server: sends events and mistakes together; mistakes-only flush; non-2xx leaves both unsynced; response without `mistakes_accepted` leaves mistakes unsynced; a second flush sends nothing; mistakes table absent (old repo) does not break event flush.
- [ ] Run, fail. Implement (select `synced = 0` from `mistakes`, creating the table if missing through the same schema as `log_mistake.py`). Run the full telemetry and feature suites; bump versions; `check-manifests.sh`.
- [ ] Commit; push; open PR. Merge order: Console PR first, then plugin.

## Out of scope
Deploying the Console; the inbox-link feature (its own plan next); changing the Blocked rule.
