# Feature intake: "I want X" → decision → delivery

Once the ecosystem is running, the owner's main job is to say **what they want**. The team decides whether it is worth building and, if so, delivers it end to end.

## Entry point
The owner submits a request in plain words through the `/feature` workflow (or by adding `tasks/intake/<date>-<slug>.md`):

> /feature Customers want delivery reports on WhatsApp

Requests can be vague. Clarifying them is the PM's job.

## The engine

`scripts/agents/feature` runs this flow and refuses to skip a step; `/feature` (Claude Code) drives it. In other editors, tell the agent to follow `.claude/commands/feature.md`.

| Command | Who | Meaning |
|---|---|---|
| `feature new "<request>"` | session | start a feature |
| `feature next` | session | every job that is ready now; independent jobs run in parallel |
| `feature submit <job> --claim C --result f.json` | session | hand in proof; the script runs the tests itself |
| `feature answer <FEAT> "..."` | session, with the owner's words | answer the PM |
| `feature status` | anyone | where everything is |
| `feature approve <TASK>` | **owner, in a terminal** | allow a held task to merge |
| `feature override <FEAT> build --reason "..."` | **owner, in a terminal** | overrule a refusal |
| `feature retry <TASK>` | **owner, in a terminal** | try a stopped task again |
| `feature next --resume` | session | take over jobs from a session that stopped |

Limits: the script cannot prove that review and code came from different agents. It deploys nothing and never touches the default branch. State lives in `.agentkit/features/` on one machine; briefs, task files and discussions are left uncommitted in the main checkout.

## Flow

```
owner request
  → product-manager: restate the problem, the target user and the success
    metric; ask the owner at most 3 questions, in one batch, with defaults
  → market-analyst: do competitors have it? Is there demand evidence?
    (each claim cited or marked [assumption])
  → cto: technical fit with the architecture/ADRs, build-vs-buy, long-term
    cost (infra, maintenance, tokens), effect on tech debt
  → architect + security: approach options, effort (S/M/L), risk class,
    impact on shared services/contracts, pre-mortem
  → ui-ux / docs / sales-marketing: user-facing impact, the docs needed,
    and "can we sell it in one sentence?"
  → debate (max 2 rounds, evidence only)
  → PM verdict + Feature Decision Brief (templates/feature-brief.md)
```

The intake has a timebox: by default the brief is due within 1 working session. Intake work is low-cost research, so keep its context small (see `token-management.md`).

## Verdicts
- **BUILD**: the PM writes user stories and acceptance criteria, the architect writes the spec, and the manager creates backlog tasks with risk classes. Delivery then follows the normal task flow at the current autonomy level. Low-risk tasks may run automatically; Medium/High tasks still wait for owner approval.
- **LATER**: goes on the roadmap with the reason and a trigger for revisiting it ("revisit when X customers ask" or "after task Y").
- **REJECT**: the brief gives the reason with evidence **and** proposes a cheaper alternative where one exists (configuration, docs, an integration, or a smaller version).
- **NEEDS INFO**: the PM couldn't decide; the brief lists exactly what is missing.

## Owner authority
- The PM can **recommend** rejecting a request. Only the owner makes the final call.
- To override, the owner replies `override: build` (or `override: later`, etc.) with an optional reason. The override is recorded as a decision (`DEC-…`) and the work proceeds. The team commits to the decision even if it disagreed.
- Agents never silently drop a request. Every intake ends in a brief, and every brief is linked from the daily digest.

## What the brief must contain
See `templates/feature-brief.md`: the problem, the user, the success metric, market evidence, options with effort/risk, the recommendation and verdict, the RICE score, the impact on the Definition of Sellable, the planned tasks (for BUILD), and the open questions.
