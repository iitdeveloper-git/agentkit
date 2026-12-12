---
name: agent-ecosystem-setup
description: Set up a governed, editor-agnostic multi-agent development ecosystem (CTO, manager, PM, market analyst, architect, builders, reviewer, tester, security, UI/UX, docs, sales-marketing, deployer) in an existing repo, with guardrails, debate protocol, full logging and graduated autonomy, adapted to whatever the project actually has (CI, tests, hosting, deploy target) via capability profiles, to drive the project to a sellable state. Use when the user asks to set up an agent team, an agent ecosystem, or autonomous agents to finish or run their project.
---

# Agent Ecosystem Setup

This skill turns an existing repository into a project run by a governed team of AI agents. The agents decide what is worth building, build it, challenge each other, test it, prove it works on a safe **verify target** (e.g. a dev environment, a package install test or an emulator, depending on the project), and prepare go-to-market drafts, while the human owner keeps final control.

The design works with any AI editor. All logic lives in plain scripts and markdown inside the repo, and thin adapters connect Antigravity, Claude Code, Cursor, Codex or any other tool.

## Golden rules (never break these)

1. Work in phases, **strictly in order**. Stop at the end of each phase and wait for the owner's approval.
2. Phase 0 is read-only. Do not modify anything before the owner has answered the Phase 1 questions and approved the Phase 2 plan.
3. Never deploy to production or UAT, and never publish to real release channels. Changes are verified only on the safe **verify target** chosen for the project (`references/capability-profiles.md`).
4. Never read, print, log or commit secrets. Ask the owner how secrets are provided.
5. Never delete code, branches, worktrees or data without listing each item and getting an explicit yes for it.
6. Never touch the owner's uncommitted work. Each task gets its own branch and git worktree.
7. Enforce guardrails in git hooks and CI as well as in editor config. Instructions alone are not enforcement.
8. Never discard changes (`restore`, `checkout --`, `reset --hard`, `clean`, `rm -rf`) to make a worktree clean. Save a patch or ask first.
9. Never fabricate market data, statistics, quotes or testimonials. Cite a source or label the claim `[assumption]`.
10. Never publish, post, email or contact anyone externally. Marketing, sales and legal output is drafts only.
11. Never raise your own autonomy level, and never lower a task's risk class to avoid an approval.
12. Never weaken your own guardrails. Changes to the **enforcement paths** (agent scripts, hooks, CI workflows, CODEOWNERS, `AGENTS.md`, `ecosystem.yaml`) are always High risk, are never auto-merged, and reach the repo only through an **owner script** that the owner reviews and runs (`templates/owner-apply.sh`).
13. Never self-approve. Override variables are set only by the owner, in the owner's own shell, and every use is logged.
14. Self-verify every script you hand to the owner (`bash -n`, `shellcheck`, a 2-pass dry run in a clone with no remote) before showing it.
15. Learn from mistakes: log every mistake you catch in the ledger, read your role's coaching note before each task, and never repeat a mistake that has a coaching item or an automatic check (`references/quality-control.md`).

## Phases

### Phase 0: Assess (read-only)
Read `references/capability-profiles.md` and `references/lessons-from-production.md` first. Discover the project's **capabilities** (project type, VCS hosting, CI, tests, quality and security tools, verify target, environments, data, related repos, AI runtimes, team) as present / partial / absent, with evidence. Don't assume GitHub, CI, E2E tests or a dev environment exist. Then map the stack, docs, test setup (run the tests and record the baseline), build/deploy setup (env var names only), git state (branches, worktrees, uncommitted changes), existing agent configs and skills, and related repos (shared auth/IAM, SDKs, infra). Output a short **Repo Assessment**: what the project is, the stack, done/half-done/missing work, the test baseline, deploy status, risks.

### Phase 1: Ask
For every absent or partial capability, ask whether to **build it** (a setup task; prefer a reusable toolkit such as DeployKit for GitHub CI), **skip it** (work without it, with capped autonomy) or do it **later** (section K). Ask the question bank in `references/questions.md` in **one numbered batch**, with a suggested default for every question, so the owner can reply "default". Ask only what the code cannot answer. Follow up on unclear answers about costly or irreversible choices.

### Phase 2: Plan (docs only)
Write `docs/agent-ecosystem/PLAN.md` and show a summary. It must include:
- The **capability profile** (Minimal / Standard / Full), the capability table with the owner's build/skip/later decisions, the chosen verify target and toolkits, and the resulting autonomy cap
- The agent roster and org chart (owner → cto + product-manager → manager → team), reusing existing skills: `references/roles.md`
- The cto's initial ADRs for the current architecture and stack, and the tech-debt budget
- The task flow, the debate protocol and the pre-mortem: `references/roles.md`
- Guardrails, risk classes, autonomy levels and logging: `references/governance.md`
- A product & market brief, a feature triage table (show R, I, C, E per item; verdicts Build now / Later / Cut) and a GTM outline
- The Definition of Sellable checklist (`templates/definition-of-sellable.md`)
- The backlog table: ID, title, repo, risk, size, dependencies, which Sellable item it moves. Split bundled high-risk work into separately reviewable tasks.
- A worktree/branch triage, with no deletions.
- An impact check for related repos (shared services must stay generic, with versioned contracts).

### Phase 3: Build (on branch `chore/agent-ecosystem`)
Build only what the capability profile calls for: don't generate CI workflows, deploy scripts, E2E jobs or drift audits for capabilities the owner skipped. Build the three layers in `references/governance.md`:
1. **Core**: `AGENTS.md`, `docs/agent-ecosystem/roles/*.md`, `scripts/agents/*`, `tasks/`, `logs/`, and `ecosystem.yaml` (all project-specific settings live there; no hardcoded project names anywhere else).
2. **Enforcement**: git hooks, CI gate, and the branch protection and deploy environment settings (apply them, or hand the owner the exact settings).
3. **Adapters**: one thin config per editor that only calls core scripts (`references/editor-adapters.md`).

You can start from `scripts/scaffold.sh` (it creates the folders and templates without overwriting existing files). It also installs the **feature engine** (`scripts/agents/feature` and `/feature`); use it as shipped instead of writing another task runner, then set `commands`, `autonomy` and `hosting` in `ecosystem.yaml` and write the role files it reads. Seed the mistake ledger from what is already known (review comments, failed CI, setup mistakes) and create the initial coaching notes (`references/quality-control.md` §8). Then run the **guardrail self-test** at every level that exists (editor adapter, plain git with no AI involved, and CI on a test PR when there is CI), and run a **dry run** of one small low-risk task end to end. Show the evidence.

### Phase 4: Execute
Start only after the owner has merged the bootstrap PR and CI on the integration branch is green. If the baseline is red, the first tasks restore it, without skipping or weakening any check. Run the backlog at the current autonomy level (start at **Level C**). New owner requests come in through the feature intake (`references/feature-intake.md`): the PM researches and debates them, then returns a Feature Decision Brief with a BUILD / LATER / REJECT verdict that the owner can override. Keep costs within budget using `references/token-management.md`. Each batch produces a report with Debates, Waiting-for-owner and metrics sections. Update the Definition of Sellable progress, the lessons log and the decisions log. Stop at any stop condition. When the Definition of Sellable reaches 100%, present a "ready to sell" report. The production launch is always the owner's manual decision.

## Reference files
- `references/questions.md`: the Phase 1 question bank (A–L)
- `references/roles.md`: the org chart, the agent roster (incl. cto), the task flow, the debate protocol and escalation path
- `references/governance.md`: the 3 layers, guardrails, risk classes, autonomy levels, logging, stop conditions
- `references/editor-adapters.md`: how to wire Antigravity, Claude Code and other editors
- `references/capability-profiles.md`: discover what the project has; build, skip or defer each capability; toolkits (DeployKit for GitHub CI); verify targets; autonomy caps (read this first)
- `references/lessons-from-production.md`: real failure modes and the rules that prevent them (apply each one when its capability exists)
- `references/quality-control.md`: the mistake ledger, mistake → automatic check, evidence gate, scorecard, circuit breakers, cto coaching notes, upstream learning
- `references/feature-intake.md`: "I want X" → research → debate → verdict → delivery
- `references/token-management.md`: model tiers, context hygiene, budgets, usage-limit pause/resume
- `references/telemetry-contract.md`: versioned telemetry schema (`1.0`), attribution & subagent lineage, local SQLite outbox (`.agentkit/state.db`), and optional HTTP ingest sync to AgentKit Console
- `references/team-telemetry-policy.md`: multi-developer telemetry disclosure (metadata tracked, exclusions, retention, token rotation)
- `templates/`: ecosystem.yaml, task file, discussion thread, decision record, Definition of Sellable, role file, feature brief, owner-apply.sh, ADR, weekly tech review, coaching note, plus tested stdlib reference scripts (`telemetry_outbox.py`, `log_event.py`, `build_dashboard.py`)
- `scripts/scaffold.sh`: creates the skeleton safely (it never overwrites files)

## Communication
Give short status updates at the end of each phase, not long narration. Answer in the owner's language and style.
