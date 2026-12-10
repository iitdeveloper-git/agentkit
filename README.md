# IITDeveloper AgentKit

**Turn any repo into a project run by a governed AI agent team.**

Installable as a plugin in **Claude Code**, **Cursor** and **Google Antigravity**, from one shared skill source.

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
| cto | Technical direction: ADRs, build-vs-buy, the tech-debt budget, tie-breaks engineering debates, weekly tech review, agent coaching from the mistake ledger |
| manager | Engineering manager: breaks down work, assigns risk classes, runs the queue, writes reports |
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
| verifier/deployer | Proves changes on the safe verify target (dev deploy, package install, emulator...); never touches prod |

## Your job once it runs: say what you want

```
/feature Customers want delivery reports on WhatsApp
```
The **product-manager** researches the request with the market analyst, architect, security and sales agents. They debate it (with evidence, for at most 2 rounds), and you get a one-page **Feature Decision Brief** with a verdict:
**BUILD** (backlog tasks are created and delivered end to end), **LATER** or **REJECT** (with a cheaper alternative where one exists). You can always override the verdict.

## Works with the project you actually have

No CI? No tests? Not on GitHub? A library, CLI, mobile app or data pipeline instead of a web app? AgentKit **discovers what exists**, asks you whether to **build, skip or defer** each missing piece, and picks a profile:

| Profile | You have | Max autonomy |
|---|---|---|
| **Minimal** | git, few or no tests | everything waits for you, until a test baseline exists |
| **Standard** | git + tests (+ maybe CI) | Low-risk changes auto-merge when tests cover them |
| **Full** | hosted repo + CI + tests + scans + a verify target | earned Level B |

"Deploy to dev" generalizes to a **verify target** that fits the project type: a dev environment, a package install test, CLI smoke commands, an emulator, a sample dataset, a sandbox `plan`, or a docs preview.

**Need CI?** On GitHub, AgentKit sets it up with **[DeployKit](https://github.com/iitdeveloper-git/deploykit)**, IITDeveloper's open-source reusable workflows (CI, security scan, Docker build, rollback-guarded deploys, release, notifications), pinned to a release or SHA. It doesn't hand-write pipelines.

### Org chart
```
              You (owner / CEO, final say)
             /                         \
   cto (technology)               product-manager (product)
        |                           market-analyst · sales-marketing
   manager (engineering)
        |
   architect · builders · reviewer · tester · security · ui-ux · docs · verifier
```
Engineering debates that are still unresolved go to the **cto**. Product, scope, cost, security and High-risk questions come to **you**.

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

### Built-in lessons from production
AgentKit ships with the failure modes we hit running it on a real SaaS project, together with the rules that prevent them (`references/lessons-from-production.md`):
- agents can't weaken or self-approve their own guardrails; enforcement changes reach the repo only through reviewed **owner scripts** (a self-verified template is included)
- hardened push detection, non-vacuous CI checks, and bootstrap exemptions pinned to a PR number + SHA
- a fallback for hosting plans without branch protection: PR-only merges on fully completed green checks, a deploy actor lock, and a daily drift audit
- agent vs owner identity, dev/prod database parity, stale integration branches, and dependency alerts as "sellable" blockers

### Agents that learn from their mistakes
Every mistake (a failed gate, a rejected review, a broken script, a bug found after merge) goes into a **mistake ledger**. A mistake that repeats becomes an **automatic check** (lint, test, guard or CI), so it can't happen a third time. A **scorecard** per agent and model tracks first-pass approval, rework and escapes. The **cto** writes **coaching notes** for agents that struggle; they read them before every task, and the reviewer checks those items. Circuit breakers limit a struggling model to Low-risk work. Generic lessons are proposed upstream to AgentKit, so every future project starts smarter (`references/quality-control.md`).

### Token management
Model tiers per role, strict context hygiene, a per-task token ledger with outlier flags, daily budgets, and pause/resume on usage limits (`references/token-management.md`).

### Autonomy levels
- **C (start)**: low-risk work (tests, docs, small fixes) ships to dev automatically. Everything else waits for you.
- **B (earned)**: medium-risk work goes into one batch approval per day, and night runs are allowed. Promotion happens only with your approval, after ≥ 20 tasks, ≤ 15% rejections, zero incidents, and a separate bot account for the agents.
- **High-risk** work (auth, payments, data, secrets, deploy workflows, scope changes, and any change to the agents' own guardrails) is always manual.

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

### Cursor
AgentKit ships a Cursor plugin manifest (`.cursor-plugin/plugin.json`) and a marketplace file (`.cursor-plugin/marketplace.json`).

- **From the repo (local plugin):**
  ```bash
  git clone https://github.com/iitdeveloper-git/agentkit
  mkdir -p ~/.cursor/plugins/local
  cp -r agentkit/plugins/agentkit ~/.cursor/plugins/local/agentkit
  ```
  Restart Cursor. The `agent-ecosystem-setup` skill then shows up in the agent.
- **Team marketplace:** a Cursor team admin can add this repo to the team marketplace (Dashboard → Plugins).

### Google Antigravity
AgentKit ships an Antigravity manifest (`.antigravity-plugin/plugin.json`).

```bash
git clone https://github.com/iitdeveloper-git/agentkit
agy plugin validate ./agentkit/plugins/agentkit
agy plugin install ./agentkit/plugins/agentkit
```
Or copy `plugins/agentkit` into `.agents/plugins/` (one workspace) or `~/.gemini/config/plugins/` (all workspaces).

> Antigravity and Cursor support is **beta**. The manifests follow each editor's published format, but please report any install issue.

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
.claude-plugin/marketplace.json          # Claude Code marketplace "iitdeveloper"
.cursor-plugin/marketplace.json          # Cursor marketplace "iitdeveloper"
scripts/check-manifests.sh               # keeps all manifests on the same name/version
plugins/agentkit/
  .claude-plugin/plugin.json             # Claude Code manifest
  .cursor-plugin/plugin.json             # Cursor manifest
  .antigravity-plugin/plugin.json        # Antigravity manifest
  skills/agent-ecosystem-setup/
    SKILL.md                             # the process + golden rules
    references/                          # questions, roles & debate, governance, editor adapters,
                                         # capability-profiles, lessons-from-production, quality-control,
                                         # feature-intake, token-management
    templates/                           # ecosystem.yaml, task, discussion, decision, sellable, role,
                                         # feature-brief, owner-apply.sh, adr, tech-review,
                                         # coaching-note
    scripts/scaffold.sh                  # safe skeleton generator
```

## Roadmap
- [x] Production lessons, feature intake, token management, and an owner-script template (v0.4)
- [ ] Reference implementations of the core scripts (guard-check, log-event, gate, run-loop, drift-audit, dashboard), extracted from a production project
- [ ] Ready-made adapters for Antigravity and Claude Code
- [ ] An `install-hooks` script and CI templates (GitHub Actions)
- [ ] A multi-project portfolio manager

## Releasing
Bump `version` in all three plugin manifests, run `bash scripts/check-manifests.sh` and `claude plugin validate .`, and update `CHANGELOG.md`.

## License
Apache License 2.0. See [LICENSE](LICENSE).

Built by [IITDeveloper](https://iitdeveloper.com).
