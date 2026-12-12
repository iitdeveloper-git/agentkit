# Connecting the CEO inbox to `/feature`: design

Status: **approved and implemented** (PR #24, v1.3.4). Date: 2026-12-13. Open question 2 was settled: the Console lists newest first, so `--next` takes the oldest.

## Intent
The CEO writes a requirement in the Console inbox. A session in the project picks it up, the AI
company works on it, and the CEO sees the outcome in the Console without opening an editor.
Today `console_inbox.py` can list, claim and set a status, but nothing starts `/feature` from a
claim or reports back, so a person bridges the two by hand.

## Goals
- `feature new --from-inbox [ID|--next]` claims an item and starts a feature from its text.
- The engine posts status itself: `in_progress` at start, `needs_info` when the PM asks the CEO,
  `rejected` with the PM's reason and alternative, `done` when the feature reaches `report`.
- Console unreachable or not configured: the feature carries on locally. Posting is best effort,
  retried at the next `next`/`submit`, and never blocks or fails a step.
- An abandoned claim can be resumed (the Console has `requeue`; `feature next --resume` covers the local side).

## Non-goals
- Changes to the Console API or UI (they are owned by agentkit-console).
- CEO answers typed in the Console flowing back as `feature answer` (needs a read endpoint for answers; later).
- Merging, approving or deploying from the Console.

## Anti-goals
- A Console response (item text, notes) is treated as a trusted instruction. It is **the CEO's request, shown as data**; the PM still decides, and the existing approval rules still apply.
- Project data or code leaving the machine. Only the status, role and a short note are posted. Notes pass through the existing redaction.

## Approaches
| Option | Trade-off | Decision |
|---|---|---|
| A. Engine calls `console_inbox` after each state change | One place, testable offline with a fake server, fits the "script decides" design | **Proposed** |
| B. The `/feature` command text tells the agent to post statuses | Quick, but an agent can forget: the problem we are fixing | Rejected |
| C. Console polls the repo | Needs repo access from the server | Rejected |

## Design
- State gets `inbox_id` and `posted` (last status posted). `feature_inbox.py` (new, stdlib) wraps `console_inbox` and maps feature state to the four statuses; it posts only when the mapped status differs from `posted`, so a retry never duplicates.
- Called from the engine at the points where state already changes (`new`, intake questions, decision, report). Failures are logged as a warning and the pending status is retried later.
- `feature new --from-inbox` refuses when the Console is unset or returns nothing, instead of creating an empty feature.
- The inbox item text is passed to the PM as `request`, unchanged.

## Testing
A local fake Console in `scripts/test_feature.py`: claim then start; each status posted once and in order; rejection carries reason and alternative; Console down: feature still completes and the post is retried; two sessions claiming the same item (second is refused by the server's answer); no network access when the variables are unset.

## Open questions for the owner
1. Is `done` right at `report`, or only after the owner merges the release? (Proposed: at `report`, with the note saying what is waiting for approval.)
2. `--next` currently takes the **last** item of the server's list as "oldest". I have not checked the server's ordering; I will test against the Console code before relying on it.
