<p align="center">
  <img src=".github/assets/banner.png" alt="AgentKit by IITDEVELOPER: your AI engineering team, governed" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-1.4.0-3b82f6?style=for-the-badge" alt="Version 1.4.0" />
  <img src="https://img.shields.io/badge/status-stable-22c55e?style=for-the-badge" alt="Status: stable" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-22c55e?style=for-the-badge" alt="Apache 2.0 License" /></a>
</p>
<p align="center">
  <img src="https://img.shields.io/badge/Claude_Code-plugin-d97757?style=for-the-badge" alt="Claude Code plugin" />
  <img src="https://img.shields.io/badge/Cursor-plugin-111827?style=for-the-badge" alt="Cursor plugin" />
  <img src="https://img.shields.io/badge/Antigravity-plugin-4285f4?style=for-the-badge" alt="Antigravity plugin" />
  <img src="https://img.shields.io/badge/any_AI_editor-AGENTS.md-6b7280?style=for-the-badge" alt="Any AI editor via AGENTS.md" />
</p>

<h3 align="center">Turn any repo into a project run by a governed AI engineering team.</h3>

<p align="center">
  A CTO, a product manager, architects, builders, reviewers, testers, security and docs agents:<br/>
  they <b>debate</b>, <b>build</b>, <b>verify</b> and <b>learn from their mistakes</b>, while <b>you keep the final say</b>.
</p>

<p align="center">
  <a href="#-quick-start"><b>Quick start</b></a> ·
  <a href="#-what-you-get"><b>Features</b></a> ·
  <a href="#-how-it-works"><b>How it works</b></a> ·
  <a href="#-install"><b>Install</b></a> ·
  <a href="#-the-iitdeveloper-toolkit-family"><b>DeployKit</b></a>
</p>

---

## 🤔 Why AgentKit?

One AI agent running loose in a repo gives you drift, bloat and risky changes. **AgentKit gives your agents the structure of a senior engineering team**: roles, reviews, guardrails, audit trails and a learning loop, with a human owner who has the final word.

| | ❌ A single unsupervised agent | ✅ AgentKit |
|---|---|---|
| **Decisions** | builds whatever it's asked | the PM runs RICE triage, debates the request, and returns BUILD / LATER / REJECT |
| **Quality** | self-reviews | an adversarial reviewer on a different model, a tester who tries to break things, an evidence gate |
| **Safety** | prompt-level "please be careful" | guardrails in **git hooks + CI**; agents can't weaken or self-approve them |
| **Autonomy** | all or nothing | earned step by step (Level A → C → B), capped by what the project can safely support |
| **Mistakes** | repeated | logged → turned into automatic checks → **CTO coaching** for agents that struggle |
| **Traceability** | chat history | every debate, decision and action logged; daily digest; dashboard |
| **Your role** | babysitter | **owner**: say what you want, approve what matters |

---

## ✨ What you get

<table>
<tr>
<td width="50%" valign="top">

### 👥 A full AI team
**CTO** · **Product Manager** · Engineering Manager · Architect · Builders · Reviewer · Tester · Security · Deployer · Orchestrator · Verifier · UI/UX · Docs · Market Analyst · Sales & Marketing.
Roles have clear ownership and hard limits. Optional roles can be switched off per project.

</td>
<td width="50%" valign="top">

### 🛡️ Guardrails no agent can bypass
Protected branches, no prod/UAT deploys, no secrets, no discarded work. Enforced by **git hooks + CI**. Agents can't change their own guardrails: those changes reach the repo only through **owner scripts** you review and run.

</td>
</tr>
<tr>
<td valign="top">

### ⚖️ Healthy debate
The PM challenges the architect, the reviewer challenges the builder, security red-teams everyone. Evidence only, steelman first, **max 2 rounds**. Technical deadlocks go to the **CTO**; product, cost and risk questions come to **you**.

</td>
<td valign="top">

### 🎚️ Graduated autonomy
Start supervised (Level C: only low-risk work ships automatically). Earn Level B with measured results. **High-risk work is always manual.** Autonomy is capped by the project's safety net: no tests, no auto-merge.

</td>
</tr>
<tr>
<td valign="top">

### 🧠 Learns from its mistakes
A **mistake ledger**, a **scorecard** per agent/model, repeat mistakes → **automatic checks**, and **CTO coaching notes** that struggling agents read before every task. Generic lessons flow back into AgentKit, so every project starts smarter.

</td>
<td valign="top">

### 🧩 Fits the project you have
No CI? No tests? Not on GitHub? A library, CLI, mobile app or data pipeline? AgentKit **discovers what exists**, lets you **build, skip or defer** each missing piece, and picks a **Minimal / Standard / Full** profile.

</td>
</tr>
<tr>
<td valign="top">

### 💡 "I want X" → delivered
```
/feature Customers want delivery reports on WhatsApp
```
Research → debate → a one-page **Feature Decision Brief** → end-to-end delivery if it's a BUILD. You can always override the verdict.

</td>
<td valign="top">

### 📊 Full visibility, controlled cost
Per-task discussion threads, ADRs, decision records, a **morning digest**, a **weekly CTO tech review**, a local dashboard. Model tiers per role, token budgets, and pause/resume on usage limits.

</td>
</tr>
</table>

---

## 🧭 How it works

```mermaid
flowchart LR
    P0["🔍 Phase 0<br/>Assess<br/><i>read-only</i>"] --> P1["❓ Phase 1<br/>Ask<br/><i>one batch, with defaults</i>"]
    P1 --> P2["🗺️ Phase 2<br/>Plan<br/><i>profile · roster · backlog</i>"]
    P2 --> P3["🏗️ Phase 3<br/>Build<br/><i>guardrails · self-test · dry run</i>"]
    P3 --> P4["🚀 Phase 4<br/>Execute<br/><i>until 'sellable'</i>"]
    P0 -. "you approve" .- P1
    P1 -. "you approve" .- P2
    P2 -. "you approve" .- P3
    P3 -. "you approve" .- P4
```

Every phase stops and waits for your approval. After that, a task flows like this:

```mermaid
flowchart LR
    A["💡 Idea / /feature"] --> B["📋 PM triage<br/>RICE"]
    B --> C["📐 Spec +<br/>pre-mortem"]
    C --> D["🔨 Build<br/>isolated worktree"]
    D --> E["🔎 Review · 🛡️ Security<br/>🎨 UI/UX"]
    E --> F["🧪 Test +<br/>evidence"]
    F --> G{"🎚️ Autonomy<br/>gate"}
    G -- "Low risk" --> H["✅ Merge via PR<br/>(all checks green)"]
    G -- "Medium / High" --> I["👤 Waits for you"]
    I --> H
    H --> J["🚦 Verify target<br/>+ rollback"]
    J --> K["📝 Docs · release notes"]
```

### 🏢 Org chart

![AgentKit Org & Live Execution Flow](docs/assets/execution-flow.svg)

<details>
<summary>Mermaid source (text hierarchy)</summary>

```mermaid
flowchart TB
    O["👤 You: Owner / CEO<br/><b>final say</b>"]
    O --> CTO["🧠 CTO<br/>architecture · ADRs · tech debt<br/>coaching · weekly review"]
    O --> PM["📋 Product Manager<br/>what & why · RICE · briefs"]
    PM --> MA["📈 Market Analyst"]
    PM --> SM["📣 Sales & Marketing"]
    CTO --> EM["🧑‍💼 Engineering Manager<br/>queue · risk classes · digest"]
    EM --> AR["📐 Architect"]
    EM --> BU["🔨 Builder"]
    EM --> RV["🔎 Reviewer"]
    EM --> TE["🧪 Tester"]
    EM --> SE["🛡️ Security"]
    AR --> DE["🚀 Deployer"]
    BU --> OR["🤖 Orchestrator"]
    RV --> VE["🚦 Verifier"]
    TE --> UX["🎨 UI/UX"]
    SE --> DO["📚 Docs"]
```

</details>

### 🧠 The learning loop

```mermaid
flowchart LR
    M["❗ Mistake caught<br/>gate · review · CI · owner"] --> L["📒 Mistake ledger"]
    L --> S["📊 Scorecard<br/>per agent & model"]
    L -->|repeats 2+| C["🔒 Automatic check<br/>lint · test · guard · CI"]
    S -->|struggling| K["🧑‍🏫 CTO coaching note<br/>read before every task"]
    S -->|"< 60% first-pass"| B["🚧 Circuit breaker<br/>low-risk work only"]
    L -->|generic lesson| U["⬆️ Upstream to AgentKit<br/>every project learns"]
```

---

## 🧩 Works with the project you actually have

| Profile | You have | Max autonomy |
|---|---|---|
| 🟡 **Minimal** | git, few or no tests | everything waits for you, until a test baseline exists |
| 🔵 **Standard** | git + tests (+ maybe CI) | low-risk changes auto-merge **when tests cover them** |
| 🟢 **Full** | hosted repo + CI + tests + scans + a verify target | earned **Level B** |

**"Deploy to dev" becomes a _verify target_** that fits your project:

| Web app / API | Library / SDK | CLI | Mobile / Desktop | Data / ML | Infra / IaC | Docs |
|---|---|---|---|---|---|---|
| dev environment + smoke | package install test | smoke commands | emulator | sample dataset | sandbox `plan` | site preview |

---

## 🚀 Quick start

**1. Install** (Claude Code; see [all editors](#-install)):

```bash
claude plugin marketplace add iitdeveloper-git/agentkit
claude plugin install agentkit@iitdeveloper
```

**2. Open your repo and say:**

> Use the agent-ecosystem-setup skill to set up a governed agent team for this repo. Start with Phase 0.

**3. Answer one batch of questions.** Most answers have defaults, so you can just reply `default`.

**4. Approve the plan.** The team sets itself up, proves its guardrails work, and starts on your backlog.

**5. From then on, your job is:**

| When | What you do |
|---|---|
| ☀️ Every morning | read the digest (overrides and drift flags are always at the top) |
| ✅ When asked | `approve` / `reject: <reason>` on waiting tasks |
| 🔐 Occasionally | review and run an owner script for guardrail changes |
| 💡 Anytime | `/feature <what you want>` |

---

## 🚀 Ask for a feature

After setup, in Claude Code:

```
/feature Customers want delivery reports on WhatsApp
```

The product manager decides whether to build it. If yes, the team designs it, builds independent tasks in parallel, runs your tests, reviews and tests each change, and merges what your autonomy settings allow into `dev`. You approve what is held back with `feature approve`. Claude Code asks permission to run the engine script, your tests and `git commit`; in a non-interactive run it stops unless you have allowed them. The terminal check on owner commands guards against mistakes, not against a hostile agent with a shell. It does not deploy and never touches `main`; your session must stay open (a stopped run resumes on the same machine).

---

## 📦 Install

<details open>
<summary><b>Claude Code</b> (recommended)</summary>

One step (Claude Code 2.1.275 or later):
```
/plugin install agentkit --marketplace iitdeveloper-git/agentkit
```
Or in two steps:
```bash
claude plugin marketplace add iitdeveloper-git/agentkit
claude plugin install agentkit@iitdeveloper
```
The skill is then available as `/agentkit:agent-ecosystem-setup`. To update: `claude plugin marketplace update iitdeveloper`.
</details>

<details>
<summary><b>Cursor</b> (beta)</summary>

```bash
git clone https://github.com/iitdeveloper-git/agentkit
mkdir -p ~/.cursor/plugins/local
cp -r agentkit/plugins/agentkit ~/.cursor/plugins/local/agentkit
```
Restart Cursor. A team admin can also add this repo to the Cursor team marketplace (Dashboard → Plugins).
</details>

<details>
<summary><b>Google Antigravity</b> (beta)</summary>

```bash
git clone https://github.com/iitdeveloper-git/agentkit
agy plugin validate ./agentkit/plugins/agentkit
agy plugin install ./agentkit/plugins/agentkit
```
Or copy `plugins/agentkit` into `.agents/plugins/` (one workspace) or `~/.gemini/config/plugins/` (all workspaces).
</details>

<details>
<summary><b>Any other AI tool</b></summary>

Point your agent at the skill:
> Read `plugins/agentkit/skills/agent-ecosystem-setup/SKILL.md` and its references, then set up the agent ecosystem in this repo.

To create just the folder skeleton (this never overwrites existing files):
```bash
bash plugins/agentkit/skills/agent-ecosystem-setup/scripts/scaffold.sh --dry-run   # preview
bash plugins/agentkit/skills/agent-ecosystem-setup/scripts/scaffold.sh             # create
```
</details>

---

## 🛡️ Built from real production lessons

AgentKit isn't theoretical. It ships with the failure modes we hit while running it on a real, production-bound SaaS project, and the rules that prevent them:

- 🔐 Agents **can't weaken or self-approve** their own guardrails. Enforcement changes land only through reviewed, self-verified **owner scripts**.
- 🎯 **Hardened push detection**: exact target refs, `+refspec`, `--all`/`--mirror`, `HEAD`, chained commands, global git options.
- ✅ **Non-vacuous CI**: full history, PR-scoped commits, a failure when nothing was checked, bootstrap exemptions pinned to a PR number + SHA.
- 🧰 **No branch protection on your plan?** PR-only merges on fully green checks, a deploy actor lock, and a daily drift audit.
- 🧹 **Never discard work** to "clean" a worktree. Dev runs the production DB engine. A green CI baseline comes before any auto-merge.

See [`lessons-from-production.md`](plugins/agentkit/skills/agent-ecosystem-setup/references/lessons-from-production.md).

---

## 🧰 The IITDeveloper toolkit family

<table>
<tr>
<td width="50%" valign="top">

### 🤖 AgentKit *(this repo)*
Your governed AI engineering team: plan, build, review, test, verify, learn.

</td>
<td width="50%" valign="top">

### 🚀 [DeployKit](https://github.com/iitdeveloper-git/deploykit)
Open-source reusable GitHub Actions for CI, security scans, Docker builds, rollback-guarded deploys, releases and multi-channel notifications. **AgentKit uses DeployKit by default** when your project needs CI.

</td>
</tr>
</table>

---

## 🔒 Optional HQ registration mode

If an organization links the Console to an authoritative issue tracker and a matching work register, the owner may set `hq.required: true` in a project's `ecosystem.yaml` after validating that integration. Standalone installs stay unchanged (`false` by default). Existing configurations are not changed by scaffold upgrades; add the option only after review.

- Use `scripts/agents/feature new --from-inbox <id>` for a registered, dispatchable current-sprint item; direct local starts and old unregistered features are refused. The engine verifies the queued item, authoritative claim response, and live registration before releasing jobs, accepting results, or continuing/merging. If the Console is unavailable or registration is changed/revoked, it fails closed at the next gate; it cannot stop a tool already running inside a job.
- In the default `hq.registration_mode: console`, the Console must supply `hq_registration` with `jira_key`, `task_id`, `placement` (`current` required), positive/nonempty `sprint_id`, `registration_status: registered`, and boolean `dispatch_allowed: true` on the authenticated current item and claim. It must revalidate against authoritative records and permissions. The local engine stores only registration identity in its ignored feature state. The same Jira or work-register ID cannot create another local feature.
- In HQ mode the engine stops a tested change at founder review: neither autonomous merge nor a local terminal approval is sufficient to publish. A separate verified founder-approval and merge-reconciliation integration is required for completion through the engine. Existing repo review/test gates remain intact; do not enable unattended work or grant additional permissions automatically. Any custom runner needs equivalent checks.

### Agent-side registration (no Console Jira or work-register credential)

When receiving team members already have authorized issue-tracker and work-register connectors, select `hq.required: true` and `hq.registration_mode: agent` in the receiving project's local configuration. Upgrade both server and local scripts before enabling this mode. The Console administrator must configure the matching agent registration mode and owner-to-developer routing; old clients cannot claim registration-only requests. No central third-party credential is required in this mode.

Read [the registration protocol and interactive connector workflow](docs/agent-side-registration.md). A connected interactive Claude/Codex plugin is **not necessarily available to a subprocess/headless runner**. An interactive AI can acquire a registration-only lease, register/reconcile using its own authorized plugins, and report evidence without running engineering. For the engine to start or resume, the local owner must configure an independently trusted connector adapter for live source verification. Without one, the request remains parked; never downgrade the gate or treat a prompt or a status report as evidence.

## 🌙 Run it unattended

`scripts/agents/watch-inbox` polls the Console inbox and drives queued requirements through `/feature` with headless `claude -p` runs, so you do not need a session open. It is off by default and costs nothing while the inbox is idle. It needs the **full AgentKit setup** before you enable it: the `agent-ecosystem-setup` skill phase that wires the `guard-check` PreToolUse hook in `.claude/settings.json`. Running `scaffold.sh` alone installs the command but not that hook, so `watch-inbox` exits 2 and prints the reason. Check at any time with `scripts/agents/watch-inbox --status` or `--dry-run --once`: both print the self-check result. For an existing repo, `scaffold.sh --upgrade` installs the watcher files but does not add the `watch:` block (an existing `ecosystem.yaml` is never overwritten): copy it by hand from `templates/ecosystem.yaml`.

**Turn it on safely**

1. Dry run first. It prints what it would start and spends nothing:
   ```
   scripts/agents/watch-inbox --dry-run --once
   ```
2. Review `watch.allowed_tools` in `ecosystem.yaml` (a commented `watch:` block ships with the template; an empty list fails the startup check). A starting point you must review, least privilege (no push, reset, clean, checkout or curl); add your own test command from `commands.test`:
   ```
   allowed_tools:
     - "Bash(scripts/agents/feature:*)"
     - "Bash(git add:*)"
     - "Bash(git commit:*)"
     - "Bash(git status:*)"
     - "Bash(git diff:*)"
     - "Bash(git log:*)"
     - "Read"
     - "Edit"
     - "Write"
     # - "Bash(pytest:*)"
   ```
   Then set `watch.enabled: true`.
3. Start it: `scripts/agents/watch-inbox` (or `--once` for a single poll).

**Control it**

| Command | What it does |
|---|---|
| `watch-inbox --status` | Read-only: pause, spend today, failure count, halted features |
| `watch-inbox --resume` | Owner: clears PAUSE, the failure counter, cooldown and halted features (cannot be combined with other flags) |
| `touch .agentkit/PAUSE` | Kill switch: nothing new starts; `rm .agentkit/PAUSE` resumes |

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | ok (also Ctrl-C) |
| 1 | an `--once` poll errored (for example the Console was unreachable) |
| 2 | startup self-check failed (each problem printed; nothing launched) |
| 3 | already running (single-instance lock held) |
| 4 | config or state error: bad `ecosystem.yaml`, not a git repo, corrupt or busy `watch-state.json`, or a failure that could not be recorded |
| 64 | usage error |
| 129, 143 | stopped by SIGHUP or SIGTERM during a live run: the running `claude` is killed, its reserved cost stays charged, and the next start counts it as one failure (cooldown) |

**Safety.** Every run gets an explicit `--allowedTools` allowlist from `watch.allowed_tools`; `--dangerously-skip-permissions` is never used. An allowlist entry that starts with `-`, or has a `-` after a space (it could become a CLI flag such as `--bare`), is a config error (exit 4): write `Bash(pytest:*)`, not `Bash(pytest -q)`. Every run also gets a fixed `--disallowedTools` list that you cannot configure: `Edit` and `Write` are denied on `.agentkit/**`, `.claude/**`, `ecosystem.yaml` and `scripts/agents/**`. Otherwise one prompt-injected call could rewrite the watcher's state (spend, halted features), a feature's task stages (skip the owner gate), the hook or permission settings, or the enforcement scripts, and the next call would run with the weaker rules. Before every call the watcher also re-runs its self-check and compares `.claude/settings.json`, `.claude/settings.local.json`, `ecosystem.yaml` and `~/.claude/settings.json` with how they were when the watcher process started (one baseline per process, across all runs); any change writes `.agentkit/PAUSE` ("protected config changed during run: ...") and nothing more is launched until you check and run `watch-inbox --resume`. The watcher refuses to start (exit 2) unless `.claude/settings.json` registers a PreToolUse hook whose command runs `scripts/agents/guard-check`, and when `.claude/settings.json`, `.claude/settings.local.json` or `~/.claude/settings.json` sets `disableAllHooks: true`. The prompt carries only the inbox id, never the requirement text. Spend is capped by `budget.daily_usd_soft_cap` and `budget.max_run_hours_per_night`; before each call the watcher reserves that call's full per-call cap in `.agentkit/watch-state.json` (no reservation written, no call), and replaces it with the real cost afterwards; a run whose cost is unknown stays charged its full per-call cap. After `watch.max_consecutive_failures` failures in a row the watcher pauses itself. Medium or High work always stops at the owner gate until you run `feature approve` (there is no `watch.max_risk` setting in v1; if your config has one, the watcher warns that it is not enforced).

**Known limits**
- Budget reached before a feature starts: the item stays `queued` and the UI shows no note (posting `needs_info` would take it off the queue). The reason is in `watch-inbox --status`.
- One watcher per repo. Two machines on one inbox may misattribute an item's status.
- The risk ceiling only stops merges: the product manager classifies risk inside the run, so a High request still costs a PM and architect call before it waits for you.
- A watcher failure halts that feature until `watch-inbox --resume`. A CEO reply to the `needs_info` the watcher posted after such a failure is ignored until then: the feature is halted and still `running` locally, not `waiting-ceo`.
- The watcher never resumes or starts anything while a feature without an inbox id is `running` (an interactive run) or while any feature holds live job claims: `feature next --resume` takes over every feature's jobs. Claims expire after 2 hours. Claims made by a watcher call stay live after the call crashes, times out, stops at the budget, or is halted and later cleared with `--resume`, so in any of those cases the watcher may stay idle for up to 2 hours.
- Allowlisted Bash commands can still write files or run code. `Bash(git log:*)` can write any file with `--output=<path>`, `Bash(git diff:*)` likewise, and test runners run arbitrary project code. The `Edit`/`Write` deny list reduces the risk but does not remove it, and the integrity check only notices a changed config after the fact, before the next call. For production-critical repos, run the watcher in a sandbox or container.
- The budget is per UTC day and is re-read before every call, so a run that crosses 00:00 UTC can spend up to twice `budget.daily_usd_soft_cap` in one night.
- `budget.max_run_hours_per_night` and `watch.max_calls_per_feature` apply per drive (one start or resume of one feature), not per night. A drive that hits either limit counts as a failure and halts the feature, so in practice they are per feature until you run `watch-inbox --resume`.
- The Console inbox list is not paginated today (the server returns every item for the repo, newest first, and the client sends no page or limit). If the Console adds paging later, the watcher reads only the first page and could miss the oldest queued items.
- The headless prompt (plain text, no `/feature` slash command) has not yet been run against a real item; run one small item with `--once` and watch it before leaving the watcher alone.

**Run it as a service** (examples only; setup installs nothing). Replace `/path/to/project`.

Both examples restart the watcher only after a crash (killed by an unexpected signal). They never restart it after an exit code, so the documented codes 2, 3, 4 and 64 (and 0, 1, 129, 143) stay stopped until you look. Restarting after exit 4 would be dangerous: a full disk makes spend unrecordable, and each restart could launch another call whose cost is never recorded. Both wait 60 seconds before a restart.

Keep the Console token out of the unit file: a LaunchAgent plist is world-readable (0644) by default. Put the credentials in a `chmod 600` file (JSON `{"console_url": "...", "tokens": {"<repo>": "<token>"}}`, the same format as `~/.agentkit/credentials`, which is used when you set nothing) and point `AGENTKIT_CREDENTIALS_FILE` at it, or `chmod 600` the plist if you must put the token inline.

launchd, `~/Library/LaunchAgents/com.agentkit.watch-inbox.plist`:
```
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.agentkit.watch-inbox</string>
  <key>ProgramArguments</key><array><string>/path/to/project/scripts/agents/watch-inbox</string></array>
  <key>WorkingDirectory</key><string>/path/to/project</string>
  <key>EnvironmentVariables</key><dict>
    <key>AGENTKIT_CREDENTIALS_FILE</key><string>/Users/you/.agentkit/credentials</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>Crashed</key><true/></dict>
  <key>ThrottleInterval</key><integer>60</integer>
</dict></plist>
```

systemd user unit, `~/.config/systemd/user/watch-inbox.service` (create `~/.agentkit/env` with the two `AGENTKIT_*` variables, `chmod 600`, never in git; or drop the `EnvironmentFile` line if you do not need it):
```
[Unit]
Description=AgentKit inbox watcher

[Service]
WorkingDirectory=/path/to/project
EnvironmentFile=%h/.agentkit/env
ExecStart=/path/to/project/scripts/agents/watch-inbox
Restart=on-abnormal
RestartSec=60
RestartPreventExitStatus=2 3 4 64

[Install]
WantedBy=default.target
```

---

## 🗂️ Repository layout

```
.claude-plugin/marketplace.json            Claude Code marketplace "iitdeveloper"
.cursor-plugin/marketplace.json            Cursor marketplace "iitdeveloper"
scripts/check-manifests.sh                 keeps every manifest on the same name/version
plugins/agentkit/
  .claude-plugin/  .cursor-plugin/  .antigravity-plugin/      one manifest per editor
  skills/agent-ecosystem-setup/
    SKILL.md                               the process + golden rules
    references/                            capability-profiles · lessons-from-production · quality-control
                                           roles · governance · questions · feature-intake
                                           token-management · editor-adapters
    templates/                             ecosystem.yaml · owner-apply.sh · task · discussion · decision
                                           adr · tech-review · coaching-note · feature-brief · sellable · role
    scripts/scaffold.sh                    safe skeleton generator
```

---

## 🛣️ Roadmap

- [x] Phased setup, 12+ roles, debate protocol, 3-layer governance, graduated autonomy
- [x] Plugins for Claude Code, Cursor and Antigravity from one skill source
- [x] Production lessons, `/feature` intake, token management, owner-script template
- [x] Capability profiles, verify targets, DeployKit integration
- [x] CTO role, mistake ledger, scorecard, coaching notes
- [ ] Reference implementations of the core scripts (guard-check, run-loop, drift-audit, dashboard)
- [ ] Ready-made adapters + `install-hooks` + CI templates
- [ ] Multi-project portfolio manager

---

## 🤝 Contributing & releasing

Issues and PRs are welcome. To release: bump `version` in all three plugin manifests, run `bash scripts/check-manifests.sh` and `claude plugin validate .`, and update [`CHANGELOG.md`](CHANGELOG.md).

## 📄 License

[Apache License 2.0](LICENSE)

---

<p align="center">
  <b>Built with ❤️ by <a href="https://iitdeveloper.com">IITDEVELOPER</a></b><br/>
  <sub>From vision to reality, we build what works.</sub>
</p>
