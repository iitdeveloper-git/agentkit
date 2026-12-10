# Quality control: agents learn from their mistakes

Agents make mistakes, and the same agent or model tends to repeat the same *kind* of mistake. The aim isn't zero mistakes. It's **no repeated mistakes**: every mistake is recorded, recurring ones are turned into automatic checks, and the cto coaches the agents that struggle.

```
mistake happens → logged in the ledger → scorecard updates
      → repeats? → automatic check (lint/test/guard/CI)        [systemic fix]
      → agent/model struggling? → cto coaching note             [targeted fix]
      → seen across projects? → proposed upstream to AgentKit   [everyone learns]
```

## 1. The mistake ledger
`logs/mistakes.jsonl` gets one line per mistake. It is append-only and redacted.

```json
{"ts":"…","agent":"builder","model":"…","runtime":"…","task":"TASK-042",
 "category":"untested-output","severity":"low|medium|high",
 "files":["scripts/agents/drift-audit"],"caught_by":"gate|reviewer|tester|ci|owner|post-merge",
 "description":"unescaped newline in print() caused a SyntaxError",
 "check_added":null}
```

**Categories** (extend them per project):

| Category | Example |
|---|---|
| `untested-output` | the code or script was never run; a replace silently did nothing; a syntax error |
| `wrong-contract` | wrong function signature, API shape, schema or CLI flag |
| `unsafe-shortcut` | an unquoted heredoc, `rm -rf`/`reset` to "clean", an exemption keyed to a branch name |
| `vacuous-check` | a test or CI check that can pass without checking anything |
| `process-violation` | skipped a phase or gate, merged without approval, worked outside the worktree |
| `scope-creep` | changed things outside the task, or blocked a task over out-of-scope issues |
| `security` | secret exposure, weakened auth, an injection risk |
| `regression` | broke existing behaviour (found by tests, CI, or after merge) |

**What gets logged:** every rejected review, failed gate, failed CI on a PR, broken owner script, owner-caught bug and post-merge bug. Mistakes caught by the gate still count, because they show where agents struggle. **Who logs it:** whoever catches it (reviewer, tester, gate, CI hook, manager on the owner's behalf).

## 2. Mistake → check (the systemic fix)
A category + area that appears **2 or more times** must become an **automatic check**. The cto proposes it as a task:
- a lint rule, a test, a `guard-check` rule, a CI step, a gate step, or a template/standard change
- "be more careful" is **not** a fix
- the ledger entry's `check_added` is filled in once the check is merged
- examples from production: Owner Script Standard + shellcheck + 2-pass dry run (from broken owner scripts); non-vacuous CI (from a shallow-clone CI pass); a worktree-discard deny list (from `rm -rf`)

## 3. Gates that stop mistakes early
- **Evidence gate:** a task can't enter review without attached evidence: test output, lint/type output, `git diff --stat`, and for any new check a **negative test** proving it fails when it should.
- **Pre-review spec & edge-case checklist:** before calling `review-task`, the builder checks every acceptance criterion 1:1, verifies caller signatures across modified interfaces, and confirms edge-case/error-path tests exist (prevents low first-pass approval rates).
- **Model attribution:** `run-task` and `review-task` always export `AGENT_MODEL` (never `"unknown"` or `"default"`).
- **Bug fixes start with a failing regression test.**
- **Diff limit:** about 300 changed lines per task (generated and lock files excluded). Bigger work gets split.
- **Reviewer checklist:** the reviewer's prompt includes the project's **top 5 mistake categories** from the ledger, with concrete examples, and checks for them explicitly.

## 4. Scorecard
`status-report`, the dashboard and the weekly tech review show, **per role and per model**:

| Metric | Meaning |
|---|---|
| first-pass approval % | approved by review on the first round |
| rework rate | review/test rounds per task |
| gate-fail rate | tasks that failed the gate before review |
| escapes | bugs found after merge (the most serious metric) |
| repeat mistakes | same category within 2 weeks |
| tokens per task | cost efficiency (see `token-management.md`) |

## 5. Circuit breakers (automatic, no judgment needed)
- A task fails 3 times → stop it and escalate with an analysis.
- Same category twice in a week for one agent/model → **cto root-cause** + a coaching note update; switch model or approach for that task type.
- First-pass approval < 60% over the last 10 tasks → that agent/model gets **Low-risk work only** until it recovers (> 75% over 10 tasks).
- Any `security` or post-merge `regression` mistake → the cto reviews it within the next session.

## 6. CTO coaching (the targeted fix)
The cto reads the ledger and scorecard every week (and on every circuit-breaker trip), then maintains a **coaching note** per role, and per model where it matters: `docs/agent-ecosystem/coaching/<role>.md` (`templates/coaching-note.md`).

A coaching note is:
- **Specific and evidence-based:** each item cites the ledger entries behind it ("3× wrong-contract in `scripts/hooks/`, see TASK-031/035/040").
- **Actionable:** "before calling a project function, open its definition and match its signature", not "be careful".
- **Short:** at most 15 items, because it's loaded into every task for that role. Retire an item after 4 weeks without a repeat.
- **Owned by the cto:** agents can't edit their own coaching notes (add `docs/agent-ecosystem/coaching/` to the paths only the cto role or the owner may write).

How agents use it:
1. At the start of every task, an agent reads its role's coaching note.
2. It confirms this in the task's discussion thread ("coaching note v7 read; relevant items: #2, #5").
3. The reviewer checks the coached items for that agent's work.

The weekly tech review gets a **Coaching** section: who struggled, the root causes, the notes updated, checks proposed, and whether last week's coaching worked (the trend). If coaching doesn't improve a role/model after 2 weeks, the cto recommends to the owner switching the model or narrowing that role's scope.

## 7. Learning flows upward
1. **Task:** the discussion thread records what went wrong and the fix.
2. **Project:** `docs/agent-ecosystem/lessons.md`, the coaching notes and new automatic checks.
3. **All projects:** when a lesson is **generic** (not tied to this codebase) and has hit 2+ times, or once with high severity, the cto drafts an **upstream proposal** for AgentKit (`lessons-from-production.md`, `quality-control.md`, the templates or the checks). It is written as a PR description in `docs/agent-ecosystem/upstream/`. The owner decides whether to submit it. Every future project then starts with that lesson already built in.

## 8. Backfill at setup
During Phase 3, seed the ledger from what is already known (review comments, failed CI runs, setup mistakes), so the reviewer checklist and coaching notes are useful from day one.
