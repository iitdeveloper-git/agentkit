# IITDeveloper AgentKit

**Turn any repo into a project run by a governed AI agent team.**

AgentKit sets up a multi-agent development team in an existing repository. The agents decide which features are worth building, build them, challenge each other's work, test it, deploy it to **dev**, and draft the go-to-market material, while you keep the final say on everything that matters.

AgentKit is editor-agnostic. It works with Google Antigravity, Claude Code, Codex, Cursor, or whatever tool you use next.

> **Status: beta (v0.1).** It is being validated on a real production-bound SaaS project. Expect changes.

---

## Why

One AI agent running loose in a repo produces drift, bloat and risky changes. AgentKit adds the structure a senior engineering team would have:

- **Roles** with clear ownership and hard limits
- **Guardrails** enforced in git hooks and CI, not only in prompts
- **Healthy conflict**: agents challenge each other with evidence, for at most 2 rounds, and anything unresolved escalates to you
- **A full audit trail**: who said what, when and why, for every task
- **Graduated autonomy**: agents start supervised and earn more autonomy based on measured results
- **Product thinking**: every feature has to justify itself (RICE), and marketing claims have to be verified first

## The team

| Agent | Responsibility |
|---|---|
| manager | Breaks down work, assigns risk classes, runs the queue, writes reports |
| product-manager | Decides *what* and *why*: RICE triage, acceptance criteria, roadmap |
| market-analyst | Competitors, pricing, personas; every claim is cited or marked `[assumption]` |
| architect | Specs, pre-mortems, cross-repo contracts |
| builder (1..N) | Implements tasks in isolated git worktrees |
| reviewer | Adversarial review, ideally on a different model from the builder |
| tester | Tries to break things and collects evidence |
| security | Secrets, dependencies, auth/tenant isolation, red-teaming |
| ui-ux-designer | UX consistency, accessibility, before/after screenshots |
| docs-writer | API/SDK docs, onboarding, changelog |
| sales-marketing | Positioning, landing copy, launch drafts (drafts only, never published) |
| deployer | Dev-only deploys, smoke tests, rollback |

## How it works

```
Phase 0  Assess (read-only)  →  Phase 1  Ask (one batch, with defaults)
   →  Phase 2  Plan (PLAN.md, triage, backlog, Definition of Sellable)
   →  Phase 3  Build (core + git/CI enforcement + editor adapters, self-test, dry run)
   →  Phase 4  Execute (autonomy Level C → B, morning reports, until "sellable")
```

Each phase stops and waits for your approval.

### Three layers
1. **Core**: `AGENTS.md`, role docs, plain scripts in `scripts/agents/`, file-based `tasks/` and `logs/`, and a single `ecosystem.yaml` for all project-specific settings.
2. **Enforcement**: git hooks + CI + branch protection. These work no matter which editor, agent or person wrote the code.
3. **Adapters**: thin configs for each editor that only call the core scripts.

### Autonomy levels
- **C (start)**: low-risk work (tests, docs, small fixes) ships to dev automatically. Everything else waits for you.
- **B (earned)**: medium-risk work goes into one batch approval per day, and night runs are allowed. Promotion happens only with your approval, after ≥ 20 tasks, ≤ 15% rejections and zero incidents.
- **High-risk** work (auth, payments, data, secrets, deploy workflows, scope changes) is always manual.

## Install

### Claude Code (plugin, recommended)
One step (Claude Code 2.1.275 or later):
```
/plugin install agentkit --marketplace iitdeveloper-git/agentkit
```
Or in two steps:
```bash
claude plugin marketplace add iitdeveloper-git/agentkit
claude plugin install agentkit@iitdeveloper
```
The skill is then available as `/agentkit:agent-ecosystem-setup`. To update later, run `claude plugin marketplace update iitdeveloper`.

> The repo is currently private, so only people with access to it can install the plugin.

### Antigravity / other editors with skill support
Copy `plugins/agentkit/skills/agent-ecosystem-setup` into your editor's skills folder (check your editor's docs for the location).

### Any other AI tool
Point the agent at the skill directly:
> Read `plugins/agentkit/skills/agent-ecosystem-setup/SKILL.md` and its references, then set up the agent ecosystem in this repo.

## Quick start

Open your repo in your AI editor and say:

> Use the agent-ecosystem-setup skill to set up a governed agent team for this repo. Start with Phase 0.

To create just the folder skeleton (this never overwrites existing files):
```bash
bash path/to/agent-ecosystem-setup/scripts/scaffold.sh --dry-run   # preview
bash path/to/agent-ecosystem-setup/scripts/scaffold.sh             # create
```

## Repository layout

```
.claude-plugin/marketplace.json          # marketplace "iitdeveloper"
plugins/agentkit/
  .claude-plugin/plugin.json             # plugin "agentkit"
  skills/agent-ecosystem-setup/
    SKILL.md                             # the process + golden rules
    references/                          # question bank, roles & debate, governance, editor adapters
    templates/                           # ecosystem.yaml, task, discussion, decision, sellable, role
    scripts/scaffold.sh                  # safe skeleton generator
```

## Roadmap
- [ ] Reference implementations of the core scripts (guard-check, log-event, gate, run-loop, dashboard), extracted from a production project
- [ ] Ready-made adapters for Antigravity and Claude Code
- [ ] An `install-hooks` script and CI templates (GitHub Actions)
- [ ] A multi-project portfolio manager

## License
Apache License 2.0. See [LICENSE](LICENSE).

Built by [IITDeveloper](https://iitdeveloper.com).
