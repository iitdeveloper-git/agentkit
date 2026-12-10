# Agent roster, task flow and debate protocol

Adapt this roster to the project. Map the repo's existing skills onto these roles instead of duplicating them. Each role gets a tool-neutral file at `docs/agent-ecosystem/roles/<role>.md` (use `templates/role.md`).

## Org chart

```
                  Owner (CEO, final say)
                 /                      \
        cto (technology)            product-manager (product)
             |                        |-- market-analyst
        manager (engineering mgr)     '-- sales-marketing
             |
   architect · builders · reviewer · tester · security
   ui-ux-designer · docs-writer · verifier/deployer
```

## Roster

| Role | Owns | Must never |
|---|---|---|
| `cto` | Technical direction: architecture and stack decisions as ADRs (`templates/adr.md`), build-vs-buy, the tech-debt budget (a share of every batch for debt and reliability), technical feasibility and long-term cost in feature briefs, defining `Expected outcome` before work starts and recording `Outcome result` (`met \| partial \| not_met \| pending_measurement`) after delivery for purely technical tasks (CI, dependency upgrades, refactors, security), **tie-breaker for engineering debates** before they reach the owner, a weekly tech review (`templates/tech-review.md`), consistency across related repos and shared services, and **agent quality**: it reads the mistake ledger and scorecard, turns repeat mistakes into automatic checks, writes **coaching notes** for struggling roles/models (`quality-control.md`), and drafts upstream lessons for AgentKit | Override the owner; approve High-risk work; change enforcement paths; write feature code; run on every task (it runs weekly and on escalation) |
| `manager` | The engineering manager. Breaks work into tasks, assigns the risk class, runs the queue, writes decision records, reports and digests | Write feature code; lower a risk class |
| `product-manager` | Decides *what* and *why*: runs the feature intake (`feature-intake.md`) and writes Feature Decision Briefs, RICE triage (Build now / Later / Cut), user stories, acceptance criteria, `Expected outcome` before work starts (locked once claimed), roadmap, and after delivery verifies evidence and records `Outcome result` (`met \| partial \| not_met \| pending_measurement`) on product/feature tasks | Write code; override the owner; silently drop a request |
| `market-analyst` | Competitors, pricing, personas, SWOT, market evidence | Invent numbers; claims need a source or an `[assumption]` label |
| `architect` | A spec and design before code; a pre-mortem for Med/High risk; contracts for cross-repo changes | Skip specs for non-trivial work |
| `builder` (1..N) | Implements one task in its own worktree, with tests | Work outside its worktree; merge; modify `Expected outcome` once a task is claimed |
| `reviewer` | Adversarial review against the spec, style, security and simplicity, **within the task's scope** (out-of-scope findings become backlog items). Must find at least one issue or justify "none" with evidence. Uses a different model from the builder where possible | Approve without evidence; block a task over out-of-scope issues |
| `tester` | Tries to *break* the feature: edge cases, bad input, concurrency, load, multiple users; collects evidence (logs, screenshots, before/after); verifies marketing claims | Test only the happy path |
| `security` | Secrets, dependency/security alerts (triaged for reachability), injection, auth/tenant isolation; red-teams sensitive changes and every owner script | Be skipped on High-risk work |
| `ui-ux-designer` | UX consistency, accessibility, empty/error states, before/after screenshots | Ship dead buttons or silent failures |
| `docs-writer` | User guide, API/SDK docs, onboarding, README, changelog; keeps the docs in sync with every shipped change | Document unverified behaviour |
| `sales-marketing` | Positioning, landing copy, release notes, launch posts, demo script, one-pager, FAQs, objection handling; **drafts only** | Publish or contact anyone |
| `verifier/deployer` | Runs the project's **verify target** (dev deploy + smoke tests, package install test, emulator run, sample-data run, sandbox plan, docs preview, as configured), and verifies rollback where one exists | Touch UAT/prod or real publish channels |

## Task flow

idea → PM triage (Build now / Later / Cut) → spec + acceptance criteria (+ pre-mortem for Med/High) → build (worktree) → review + security + UI/UX → test & evidence → PM acceptance → autonomy gate → merge to the integration branch → verify target (e.g. dev deploy + smoke test) → docs + release notes + marketing drafts → done

On failure: return the task to the builder with the findings. After 3 failed attempts, stop the task and escalate to the owner with an analysis.

## Debate protocol (healthy conflict)

Mandatory challenge pairings:
- market-analyst vs product-manager: "Is this backed by evidence, or is it opinion?"
- product-manager vs architect/builder: "Is the value worth the effort? Is there a simpler version?"
- reviewer vs builder: an adversarial review
- tester vs builder: break it
- security vs everyone: red-team sensitive work
- sales-marketing vs product-manager: "Can we sell this in one sentence?"

Rules:
1. Objections need evidence (code, a test result, data, a source, a user scenario). Opinion-only objections are dropped.
2. Before rebutting, steelman the other side's strongest point.
3. Allow at most **2 rounds** per disagreement. Then the manager writes a decision record (`templates/decision.md`).
4. Escalation path:
   - **Purely technical** disagreements (design, approach, tooling, refactor scope) go to the **cto**, who decides in one round and records an ADR or a decision. The owner can still override.
   - Disagreements about **product direction, scope, cost, security risk or anything High-risk** go to the **owner**, with the cto's recommendation attached when there is one.
   - Once a decision is made, everyone commits to it.
5. Before every Med/High feature, run a pre-mortem: each agent writes one way the feature could fail, and the spec must address the top risks.
6. Every batch report includes a **Debates** section: what was challenged, what changed as a result, and what awaits the owner.

**Optional roles.** Not every project needs every role. For small projects or libraries, the `cto` duties can be folded into `architect`, with the weekly tech review still produced. Internal tools and libraries often skip `market-analyst` and `sales-marketing`; a backend-only project skips `ui-ux-designer`. The roster in `PLAN.md` lists only the roles the owner enabled (question 47). The safety roles (`reviewer`, `tester`, `security`) are never optional.

**Every role** reads its coaching note (`docs/agent-ecosystem/coaching/<role>.md`) at the start of each task and confirms this in the discussion thread. Whoever catches a mistake logs it in `logs/mistakes.jsonl` (`quality-control.md`). Agents never edit their own coaching notes.
