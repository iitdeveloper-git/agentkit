# AgentKit feature engine: design

Status: **approved by the owner**; sections 6.2, 6.6, 6.7 updated after checking the existing code. Date: 2026-12-12.

## 1. Intent

Anyone installs AgentKit in their own project, answers its setup questions, and then acts as CEO:
they say which feature they want, the AI company decides whether it is worth building, builds it
until it is ready to sell, and the CEO makes it live.

**Why:** AgentKit already describes the roles, the feature intake and the Definition of Sellable,
but nothing runs them. The owner has to push each step through chat.

## 2. Order of work

Each part gets its own plan. This document designs part 1 and only outlines the others.

| # | Part | Result |
|---|---|---|
| 1 | Feature engine | One request goes from PM decision to tested code on `dev`, with agents working in parallel |
| 2 | Always-on runner | Agents keep taking pending work without an open session |
| 3 | Release pipeline | `dev` deploy and tests, UAT deploy and tests, then live on the CEO's approval |
| 4 | Learning loop | The six quality rules are enforced by code |
| 5 | Sales agent | Keeps working to sell the released product |
| 6 | Team tracking | AgentKit Console receives data from other machines |

## 3. Goals, non-goals, anti-goals

**Goals (part 1)**
- One command, `/feature <request>`, starts the work.
- The CEO is asked only: PM questions, a refusal to overrule, and the stops in section 7.
- Work resumes where it stopped after a closed session or a usage limit.
- No step is skipped, and each step is logged under its own role.
- Every job that is ready runs at the same time as the others; no role waits for unrelated work.

**Non-goals**
- The always-on runner (part 2) and deployments (part 3).
- Changes to AgentKit Console.

**Anti-goals** (failure even if it technically works)
- The engine accepts an agent's claim that tests passed.
- It overwrites files or uncommitted work in an existing project.
- The CEO still has to tell each role what to do next.

## 4. Constraints

- Scripts use the Python standard library only, like the existing templates.
- Project settings come from `ecosystem.yaml`. Nothing project-specific is hardcoded.
- The scripts are shipped as tested templates, not written afresh by whichever agent does setup.
- The golden rules in `SKILL.md` stay, except the one change in section 7.

## 5. Approaches

| Option | How | Trade-off | Decision |
|---|---|---|---|
| A. Script decides, editor does the work | A repo script holds the state and checks proof; the editor session runs each role | Works across editors; a session must stay open | **Chosen** |
| B. Script runs everything | The script starts headless agents | Unattended; harder permissions and cost control, differs per editor | Part 2, on the same state files |
| C. Instructions only | A long `/feature` command | Quickest; agents can skip steps, which is today's problem | Rejected |

## 6. Design

### 6.1 Parts

| Part | Does | Depends on |
|---|---|---|
| `scripts/agents/feature` (new template) | State machine: what is next, is the proof good, merge when allowed | git, `ecosystem.yaml`, `log-event` |
| `/feature` command (new, in the plugin) | Loop: ask the script for the next step, run that role, report back | the script, the role files |
| Setup (`SKILL.md`, `scaffold.sh`) | Installs the script and command without overwriting anything | existing setup |

### 6.2 Commands

| Command | Meaning |
|---|---|
| `feature new "<request>"` | Creates `FEAT-001` |
| `feature next` | Prints every job that is ready now, across all features: step, role, files to read, proof required. Each job is claimed so it cannot run twice |
| `feature submit FEAT-001` | Checks the proof and moves on, or refuses with the reason |
| `feature status` | Lists features and where each one is |
| `feature override FEAT-001 build --reason "..."` | CEO overrules a PM refusal; recorded as a decision |

Engine state lives in `.agentkit/features/` (local, git-ignored), so a new session on the same
machine can resume. The documents people read (brief, spec, task files, discussion) are written in
the main checkout. Part 1 never commits them; part 3 commits them with the release.

### 6.3 Steps

| Step | Role | Proof required |
|---|---|---|
| Intake | product-manager | Problem, user, success metric; at most 3 questions to the CEO |
| Research | market-analyst, sales-marketing, cto | Evidence cited or marked `[assumption]`; one-sentence pitch; technical fit |
| Decision | product-manager | Verdict `BUILD`, `LATER`, `REJECT` or `NEEDS INFO` with a RICE score |
| Design | architect, security, ui-ux-designer | Spec, pre-mortem, proposed tasks with acceptance criteria |
| Plan the work | manager | Task queue with dependencies, risk classes and an owner for each task |
| Build (per task) | builder | Commit in the task's worktree; the script's own gate run passes |
| Review (per task) | reviewer, plus security for High risk | `approved` verdict bound to that commit |
| Test (per task) | tester | Pass verdict with evidence, bound to that commit |
| Merge (per task) | the script | All three pass for the same commit; CI green where CI exists |
| Docs and drafts | docs-writer, sales-marketing | Docs updated; marketing drafts only |
| Report | manager | Summary for the CEO: what was built, what waits, what failed |

Roles turned off in `roles_enabled` are skipped. Reviewer, tester and security are never skipped.

All 13 roles in the README org chart take part. `verifier` (deploy and smoke test) starts in part
3, and the CTO's weekly review and coaching in part 4.

### 6.4 Parallel work

The steps in 6.3 are the order for **one** piece of work. Different pieces run at the same time:

- Research roles work side by side on the same request.
- Tasks with no dependency on each other are built at the same time, each in its own worktree,
  up to `autonomy.max_parallel_builders` (3 by default).
- The reviewer and tester take finished tasks while builders start the next ones.
- Several features can be in progress together.
- Merging is one at a time: the script updates the task onto the latest `dev` and runs the gate
  again. If the code changes, review and test are repeated.

With part 1 this happens while the CEO's session is open.

### 6.5 Proof and failure

- The script runs the project's test, lint and type commands itself and records the exit codes.
- A new commit cancels earlier review and test verdicts.
- A task that fails 3 times stops the feature and reports to the CEO.
- Unreadable state or config stops the engine. It never guesses.
- `LATER` and `REJECT` end the run with the reason and, for `REJECT`, a cheaper alternative.

**Known limit:** with option A, the script cannot prove that the review was written by a different
agent from the builder. Each role runs as a separate subagent where the editor supports it. A
second model reviews when `review.reviewer_runtime` is configured.

### 6.6 Tracking in AgentKit Console

Checked in the code: the console has no receiving endpoint. It reads the files of each registered
project: `tasks/<queue>/*.md`, `logs/events.jsonl`, `logs/mistakes.jsonl`, `logs/discussions/`
and `.agentkit/state.db`. So the engine needs no console change:

- Build tasks are written in the existing `task.md` format and moved between the queues.
- Each step is logged through `log-event` under its own role.
- A project is registered with `agentkit-console add-project <path>` (opt-in, setup question 51).

**Existing gap:** `telemetry_outbox.py` can POST to `/api/v1/ingest`, but the console does not
provide that route. Tracking works on one machine only. Team tracking is a later part.

### 6.7 Installing

| Editor | Today | Part 1 |
|---|---|---|
| Claude Code | Plugin from the marketplace | Setup also installs `/feature` in the project |
| Cursor, Antigravity | Plugin copied by hand (beta) | Script works; command file added after reading their current documentation |
| Others | Read `SKILL.md` | The agent runs the script directly |

The repositories are public. The README still says private and will be corrected. The console is a
separate install.

## 7. Control: the rules that change

Today, Medium and High tasks wait for the owner. A new opt-in setting,
`autonomy.mode: release-approval`, lets the team merge its own reviewed and tested work into
`dev`. The CEO approves one release pull request, and that approval is the go-live decision.
The default stays as it is today.

It still stops and asks for: secrets, spending money, deleting data or branches, and any change to
the enforcement paths. Without tests, nothing merges by itself. Nothing merges into `main`.

Sign-in, permissions, payments and personal data changes **do** merge into `dev` under this mode.
They are listed at the top of the release pull request.

**Risk accepted:** a bad change can sit in `dev` until the release review.

## 8. Testing

- Unit tests for the state machine against temporary git repositories, run in CI: skipped step
  refused, failing gate refused, stale approval refused, resume works, nothing overwritten.
- One end-to-end run on a small sample project, with the evidence shown.

**Done when:** in a fresh sample project, a person installs AgentKit, finishes setup, types one
`/feature` request, and gets tested code on `dev` without telling any role what to do.

## 9. Later parts (outline only)

**Part 2, always-on runner:** a script keeps calling `feature next` and starts a headless agent
for each ready job. It restarts after a crash or a usage limit. It stops at the daily budget, the
maximum run time, three failures on one task, or a question only the CEO can answer, and keeps
working on other jobs meanwhile. Needs its own design for permissions and cost.

**Part 3, release pipeline**

| Stage | Who acts | Moves on when |
|---|---|---|
| Merge to `dev` | Script | Gate, review and test pass |
| Deploy to dev and smoke test | Verifier | Smoke test passes; otherwise roll back |
| Deploy the same commit to UAT | Verifier | Deploy succeeds |
| UAT testing | Tester, PM | Acceptance criteria and Definition of Sellable items pass |
| Release pull request | Script | **CEO approves: this is go-live** |
| Deploy to live | Project's deploy pipeline | Post-deploy smoke passes; otherwise roll back |

This changes golden rule 3, which today forbids any UAT or production deploy. Agents would deploy
to UAT. Production would run only from the CEO's approval, through the project's protected
pipeline, and agents would never hold production credentials. Projects without a UAT or a deploy
pipeline skip those stages or set them up first.

**Part 4, learning loop**

| Item | Rule enforced by code |
|---|---|
| Mistake ledger | A failed gate or rejected review logs itself |
| Scorecard | First-pass rate for each agent and model |
| Coaching note | Loaded into the role's instructions by `feature next` |
| Repeat 2+ | Opens a task for an automatic check; open until the check exists |
| Under 60% first-pass | That agent is refused Medium and High work |
| Upstream to AgentKit | Writes a draft; the owner sends it |

**Part 5, sales agent:** finds prospects, drafts outreach and follow-ups, and keeps a pipeline.
Today the golden rules forbid contacting anyone. The proposed change is that the CEO approves each
batch before it is sent. No invented claims and no bulk unsolicited messaging. Needs its own design.

**Part 6, team tracking:** add the ingest route and tokens to AgentKit Console.

## 10. Left to the implementation plan

- File format details and the exact `state.json` fields.
- How to read the few needed `ecosystem.yaml` keys without a YAML library (fail closed).
- Command files for Cursor and Antigravity, after reading their current documentation. Claude Code
  comes first.
