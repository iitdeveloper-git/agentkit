# Capability profiles: fit the ecosystem to the project you actually have

Projects differ. Some have no CI, no tests, no dev environment and no GitHub. Some are libraries, CLIs, mobile apps or data pipelines rather than web apps, and some are solo hobby projects. The ecosystem must **adapt to what exists** and must not assume a particular stack.

The rule: **autonomy never exceeds the safety net.** When something is missing, the ecosystem either offers to build it (an optional setup task the owner chooses) or works without it, and caps autonomy to match.

## Step 1: Discover (Phase 0, read-only)
Record each capability as **present / partial / absent**, with evidence (file paths, the latest run):

| Capability | What to look for |
|---|---|
| **Project type** | web app, API/service, library/SDK, CLI, mobile app, desktop app, data/ML pipeline, infra/IaC, docs/content, monorepo mix |
| **VCS hosting** | GitHub / GitLab / Bitbucket / Azure DevOps / self-hosted / local-only git / no git |
| **Hosting features** | PRs/MRs, branch protection, CODEOWNERS, protected environments, dependency alerts (all depend on the plan) |
| **CI** | none / exists (which system) / its latest default-branch status |
| **Tests** | none / unit / integration / E2E; how long they take; flakiness |
| **Quality tools** | linters, formatters, type checkers |
| **Security tools** | secret scanning, dependency audit, SAST, container scan |
| **Verify target** | where a change can be proven to work (see Step 3) |
| **Environments** | local only / dev / staging/UAT / prod (prod is never touched) |
| **Data** | database engine(s), migrations, seed data |
| **Related repos** | shared services, SDKs, infra |
| **Runtimes available** | the AI editors/CLIs installed, which can run headless, plan limits |
| **Team** | solo / small team / org; who approves |

If there is **no git at all**, stop and ask: the ecosystem needs git (worktrees, history, hooks). Offer `git init`, plus an initial commit of the current state, as the first step.

## Step 2: Ask (Phase 1, section K)
For each **absent or partial** capability, ask the owner to choose one of:
- **Build it**: add a setup task (suggested defaults: Low/Medium risk, done early)
- **Skip it**: the ecosystem works without it, with the limits below
- **Later**: put it on the roadmap

Offer a recommendation with each choice. Never build CI, deployment or hosting changes without the owner choosing to.

### When the owner chooses "build it": use a toolkit before writing CI from scratch
Prefer a maintained, reusable toolkit over hand-written pipelines. That way there is less code for agents to own and fewer guardrail surfaces.
- **GitHub repos: default to [DeployKit](https://github.com/iitdeveloper-git/deploykit)** (open source, MIT). It provides reusable workflows `python-ci`, `node-ci`, `security-scan`, `docker-build`, `deploy-ssh-docker` (health checks + automatic rollback), `release` and `notify` (Telegram/Slack/Teams/Discord/webhooks), referenced as `iitdeveloper-git/deploykit/.github/workflows/<name>.yml@v1`. If its `iitdeveloper-autodeploy` agent skill is installed, let that skill do the detection and wiring.
- **Pin the version.** For enforcement-grade CI, pin reusable workflows to a full commit SHA (or at least a release tag), never to a moving branch. Toolkit upgrades are Medium-risk tasks.
- **Other hosts** (GitLab, Bitbucket, Azure DevOps, self-hosted): use that host's native CI with its official templates, or an equivalent reusable library the owner names.
- The owner can name a different toolkit in `ecosystem.yaml` → `toolkits`.

Toolkit guardrails:
- CI/CD workflow files are **enforcement paths**: agents prepare them, and they land through an **owner script** (`lessons-from-production.md` §3).
- Agents may wire **CI, security scans and verify-target jobs** freely. **Deployment jobs for UAT/production** (e.g. `deploy-ssh-docker`) may only be generated when the owner asks for them, must be locked to the owner (actor lock / environment reviewers), and are never run by agents (golden rule 3).
- Secrets (SSH keys, registry and notification tokens) are configured by the owner in the host's secret store. Agents list the secret names that are needed; they never handle the values.

## Step 3: Pick the verify target (generalizing "dev deploy")
"Deploy to dev" is one case of **"prove the change works somewhere safe"**. Choose per project type:

| Project type | Verify target (default) | Rollback |
|---|---|---|
| Web app / API | dev environment (local compose or a dev server) + smoke/health checks | previous SHA/image |
| Library / SDK | build + install the package into a throwaway project + run an example; optionally publish to a **test/pre-release channel** only | n/a (nothing published) |
| CLI | build + run smoke commands against fixtures | n/a |
| Mobile / desktop | build + run on emulator/simulator; tests on device farm if available | n/a |
| Data / ML | run the pipeline on a sample or staging dataset; validate outputs/metrics | n/a |
| Infra / IaC | `plan` / dry-run against a sandbox account; **never apply** outside the sandbox | n/a |
| Docs / content | build the site + link check + preview | n/a |
| No safe target exists | local build + tests only, and say so in every report | n/a |

The `deployer` role becomes **verifier/deployer**: it runs the chosen verify target and never touches production, UAT or real publish channels.

## Step 4: Assign a profile and cap autonomy

| Profile | Typical capabilities | Enforcement used | Max autonomy |
|---|---|---|---|
| **Minimal** | git only; few or no tests; no CI | local git hooks + `guard-check` + local gate | **Level A** (everything waits) until a test baseline exists |
| **Standard** | git + tests + local gate; CI may be missing or basic | hooks + local gate; CI added if the owner chose to build it | **Level C** (Low-risk tasks auto-merge only if tests cover the changed area) |
| **Full** | hosted repo with PRs + CI + tests + security scans + a verify target | hooks + CI + hosting protection (or compensating controls) | C → **B** (with the usual promotion criteria) |

Hard caps regardless of profile:
- **No tests covering the change → no auto-merge.** The task waits for the owner.
- **No CI** → no Level B; auto-merge only after the full local gate passes in a clean worktree.
- **No hosted PRs (local-only git)** → integration happens by local `--no-ff` merges to the integration branch, after the gate, and the drift audit runs on local branches.
- **No hosting protection** → use the compensating controls (`lessons-from-production.md` §5) where they apply; otherwise rely on local enforcement and say so in the plan.
- **No security scanning** → secret scanning (e.g. gitleaks) is always installed locally as part of the hooks, because it is cheap and essential. Other scanners are optional.

## Step 5: Record it
- Save the result in `ecosystem.yaml` → `capabilities` + `profile`, and summarize it in `PLAN.md` as a table: capability, state, decision (build/skip/later), and its effect on autonomy.
- **Only generate what applies.** Don't create CI workflows, deploy scripts, E2E jobs, drift audits or Sellable items for capabilities the project doesn't have and the owner chose to skip. Scripts read `ecosystem.yaml` and skip disabled steps with a clear message ("verify target: none configured").
- Re-evaluate the profile whenever a capability is added (for example, CI is built), and propose an autonomy upgrade if the caps allow it.

## Lessons apply conditionally
`lessons-from-production.md` describes failure modes of a Full-profile setup. Apply each lesson **when its capability exists**: CI lessons when there is CI, hosting lessons when there is a hosting provider, DB-parity lessons when there is a database. The universal ones (enforcement self-protection, no self-approval, owner scripts, never discarding changes, push detection, progress output) always apply.
