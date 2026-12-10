# Feature Decision Brief — <short name>

- Request: "<owner's words>"   - Date: <date>   - Intake id: FEAT-000
- Verdict: **BUILD | LATER | REJECT | NEEDS INFO**   - Decided by: product-manager (owner may override)

## Problem
<who has the problem, what it costs them today, and how we know>

## Success metric
<a measurable outcome, e.g. "30% of active workspaces use it within 60 days">

## Market evidence (market-analyst)
| Competitor / alternative | Has it? | Notes | Source |
|---|---|---|---|
| | | | [assumption] or link |

## Technical assessment (cto)
- Fit with the architecture / ADRs: …
- Build vs buy (or an existing library/service/toolkit): …
- Long-term cost (infra, maintenance, tokens) and effect on tech debt: …

## Options (architect + security)
| Option | Effort | Risk class | Impact on shared services / contracts |
|---|---|---|---|
| A. Full version | M | Medium | |
| B. Smaller version | S | Low | |

Pre-mortem: top 3 ways this could fail and how the spec addresses each one.

## Can we sell it? (sales-marketing)
One-sentence pitch: "<…>". If no such sentence exists, explain why.

## Recommendation
RICE: R= I= C= E= → score=
Recommended option and verdict, with the reasoning. For REJECT, add a cheaper alternative. For LATER, add the trigger for revisiting.

## Debate summary
What was challenged, by whom, and what changed as a result (links to the discussion thread).

## If BUILD: planned tasks
| Task | Risk | Size | Depends on | Sellable item |
|---|---|---|---|---|

## Open questions for the owner
- …

Owner reply options: `approve` · `override: build|later|reject` + reason · `answer: …`
