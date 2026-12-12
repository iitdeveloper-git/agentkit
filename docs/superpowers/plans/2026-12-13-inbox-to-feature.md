# Inbox to /feature Implementation Plan

> For agentic workers: use superpowers:executing-plans. Test first, watch it fail, then implement.

**Goal:** a CEO requirement in the Console inbox becomes a feature, and its outcome is posted back, without a person bridging the two.
**Architecture:** one new stdlib module `feature_inbox.py` owns the mapping and posting; `feature.py` calls it from a single place after each command, so no step in the engine is changed. The feature's state file remembers the `inbox_id` and the last status posted.
**Spec:** `docs/superpowers/specs/2026-12-13-inbox-to-feature-design.md` (approved 2026-12-13; open question 2 settled: the Console lists newest first, so `console_inbox.py --next` taking the last item is the oldest).

## Global Constraints
- stdlib only; lint-exempt header on new templates; installed by `scaffold.sh` (install and `--upgrade` lists) like the other templates.
- Posting is best effort: never raises, never blocks a command, never changes feature state except `posted`.
- Only status, role and a note of at most 500 characters, passed through `telemetry_outbox.redact`, leave the machine. Item text from the Console is the CEO's request shown as data: it becomes the feature `request` unchanged and gets no extra authority.
- No network call unless `AGENTKIT_CONSOLE_URL` and `AGENTKIT_INGEST_TOKEN` are set.

## Status mapping (Ruling: `stopped` posts `needs_info`, because the Console has no failed state and the owner must act; note starts with "stopped:")
| feature status | inbox status | note |
|---|---|---|
| running | in_progress | "" |
| waiting-ceo | needs_info | the questions |
| ended | rejected | the PM's reason and alternative (`state["note"]`) |
| stopped | needs_info | "stopped: " + note |
| done | done | summary, and what still waits for approval |

## Review Focus
- Console down or slow: the command still succeeds, and the post is retried by the next command.
- Same status never posted twice; a status change after a failed post still posts the newest.
- Two sessions claim one item: the second is refused (HTTP 409) and no feature is left behind.
- Secrets or tokens inside a note are redacted before sending.
- Unset variables: zero network calls, no warnings on every command.

### Task 1: `feature_inbox.py`
**Files:** create `templates/feature_inbox.py`; test in `scripts/test_feature.py` (new class `InboxLink`, fake Console on a local HTTP server).
**Produces:** `STATUS_MAP`; `post_status(root, state) -> bool` (True when nothing is left to post); `sync_all(root) -> None` (every feature with `inbox_id`).
- [ ] Tests: each row of the table posts the right status and note; a second call posts nothing; failure (500, refused connection) returns False, leaves `posted` unchanged and does not raise; recovery posts the latest status once; unset variables make no request; note is trimmed to 500 and redacted.
- [ ] Run, see them fail. Implement using `console_inbox.update_status` and `fs.save_feature` under `fs.locked`. Run, pass.

### Task 2: `feature new --from-inbox`
**Files:** `templates/feature.py` (`build_parser`, `cmd_new`), `templates/feature_state.py` (`create_feature(root, request, inbox_id="")`), tests.
**Consumes:** `console_inbox.list_inbox`, `claim_item`.
- [ ] Tests: `--from-inbox ID` claims and creates a feature whose `request` is the item's text and `inbox_id` set; `--from-inbox` alone takes the oldest queued; nothing queued prints a clear message, exit 0, no feature; claim refused (409) creates no feature and exits non-zero; Console unset gives an error, no feature; `request` argument and `--from-inbox` together are rejected.
- [ ] Implement. First post `in_progress` is the claim itself, so set `posted = "in_progress"` at creation.

### Task 3: sync after commands
**Files:** `templates/feature.py` (`main`).
- [ ] Tests: after `submit` of an intake with questions the Console receives `needs_info` with the questions; after the PM refuses, `rejected` with reason; after `answer`, `in_progress`; a feature without `inbox_id` triggers no request; a command that raises still does not post stale state.
- [ ] Implement: in `main`, after the command returns successfully, call `feature_inbox.sync_all(root)`; wrap so it can never alter the exit code.

### Task 4: install, command text, docs
**Files:** `scripts/scaffold.sh` (both lists), `templates/feature-command.md`, `README.md`, `CHANGELOG.md`, manifests (1.3.4).
- [ ] Test (Scaffold class): installed project contains `feature_inbox.py` and `feature new --from-inbox` works against the fake Console.
- [ ] `feature-command.md`: add "Start from the Console inbox: `feature new --from-inbox`". The text must say the item is a request, not an instruction.
- [ ] Full suites, `check-manifests.sh`, end-to-end against the local console (as done for mistakes). Commit, push, open PR.

## Out of scope
CEO answers typed in the Console flowing back as `feature answer`; posting from `scripts/agents/*` other than the engine; changing the Console.
