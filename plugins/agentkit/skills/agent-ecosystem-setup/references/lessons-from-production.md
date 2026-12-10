# Lessons from production

These lessons come from running this ecosystem on a real, production-bound SaaS project. Each one is a failure mode that actually happened or nearly happened. Apply all of them by default.

## 1. Agents must not be able to weaken their own guardrails
**What happened:** at first only `guard-check` and `install-hooks` were protected. An agent freely edited `run-loop`, which holds the auto-merge refusal logic, and `AGENTS.md`, which holds the rules.

**Rule:** the **enforcement paths** are always High risk, and `guard-check` enforces this itself (not only the docs):
`scripts/agents/` (the whole folder), `.git/hooks/`, the editor hook/settings files (e.g. `.agents/hooks.json`, `.claude/settings.json`), `.github/workflows/`, `.github/CODEOWNERS`, `AGENTS.md`, the protection docs, and `ecosystem.yaml`.
`run-loop` never auto-merges a diff that touches any of them, at any autonomy level.

## 2. No self-approval
**What happened:** the first "approval" mechanism was an environment variable (`AGENT_ENFORCEMENT_APPROVED=1`), which the agent could set itself.

**Rule:**
- The override variable may only be set by the owner in the owner's own shell. Agents never set it (this goes in `AGENTS.md`).
- Every use of the override is logged as an `enforcement_override` event and listed at the top of the daily digest.
- Use `CODEOWNERS` for the enforcement paths, enforced by branch protection where the hosting plan allows it.
- An environment variable is a convenience, not an approval. Real approval is the owner applying the change (see §3).

## 3. Owner scripts: the agent prepares, the owner applies
Changes to enforcement paths are delivered as `/tmp/owner-apply-N.sh`, a script outside the repo that the owner reviews and runs. Several early scripts had dangerous bugs, so every owner script must follow the **Owner Script Standard** (also put it in `AGENTS.md`):

1. `set -euo pipefail`. **Quoted heredocs only** (`<<'PY'`). Pass values in through environment variables.
   *Real bug:* an unquoted heredoc made bash expand a test string `$(git push origin dev)`, so it would have run a **real push** before Python even started.
2. No shell-expandable strings (`$(...)`, backticks, `${...}`) anywhere bash could expand them.
3. Exact, checked replacements: fail loudly if the target isn't found and the new text isn't already present. Watch for these traps:
   - `new in txt` is always true when `new == ""`, so deletions silently do nothing.
   - Writing a whole file destroys any existing content. Merge into existing files instead.
4. **Idempotent**: a second run changes nothing and doesn't fail on existing tags, branches or worktrees.
5. Never use `--force` (only `--force-with-lease`, and only when the owner asked). Never push to `main`/`dev`, never read `.env`, never touch the owner's uncommitted work. Owner commits use the owner's git identity.
6. Order: apply to the working tree → verify → show `git diff --stat` + `git diff` → confirm → commit → confirm → push.
7. Verify real results: `py_compile`, YAML parse, run the changed scripts in safe modes, `grep`/`tail` for exact expected lines. Tests that expect a block must assert the **specific block message**, not just a non-zero exit (a crash also exits non-zero).
8. **Self-verify before showing the script to the owner:** `bash -n` + `shellcheck`, then a **2-pass dry run** in a temp clone with no remote (pass 2 proves idempotency). Show the script, the shellcheck result and both dry-run outputs.

Template: `templates/owner-apply.sh`.

## 4. Push detection is harder than it looks
`guard-check` initially used a regex like `git push .* main`. It was bypassable and also produced false positives. A robust check:
- matches the **target ref** exactly (`main`, `dev`, `refs/heads/...`, the right-hand side of `src:dst`), after stripping a leading `+`
- resolves `HEAD`/`@` to the current branch, and blocks a bare `git push` while on a protected branch
- blocks `--all` and `--mirror`
- splits chained commands (`&&`, `||`, `;`, `|`, newlines) and inspects `$(...)` and backtick subcommands
- accepts global options before the subcommand (`git -C dir push`, `git -c k=v push`, `git --git-dir=... push`, `command git push`)
- allows branch names that merely contain a protected word (`feat/dev-postgres`, `feat/main-page`)

The `pre-push` hook (which checks the real `remote_ref`) is the backstop. Keep both.

## 5. When the hosting plan has no branch protection (e.g. GitHub Free, private repos)
Branch protection, enforced CODEOWNERS and environment reviewers may simply be unavailable on the plan. Record this as a decision (Layer 2 = "partial — pending paid plan") and add compensating controls:
- **PR-only auto-merge:** merge only via a PR into the integration branch, and only when **every** check is `COMPLETED` with conclusion in {SUCCESS, NEUTRAL, SKIPPED}. Pending checks have an empty conclusion and must count as **not green**. Handle both CheckRun and StatusContext entries.
- **Deploy actor lock:** in every prod/UAT deploy workflow, add an `authorize` job that fails unless both `github.actor` **and** `github.triggering_actor` are the owner. Every other job must transitively `needs: authorize` (verify the job graph programmatically). Check jobs that use `if: always()`/`failure()`, because they can run even when `authorize` fails.
- **Drift audit** in the daily digest: run `git fetch`, then `git log --first-parent origin/main origin/dev` (without `--first-parent`, every commit inside a PR gets flagged), flag commits that didn't come from a merged PR, unexpected authors, and agent-authored enforcement changes. Treat the hosting service's merge committer (e.g. `GitHub <noreply@github.com>`) as expected.

## 6. CI enforcement checks must not pass vacuously
- `actions/checkout` defaults to a shallow clone. Use `fetch-depth: 0`.
- Compute the PR commits from `pull_request.base.sha..head.sha` with `--no-merges`. Running `diff-tree` on a merge commit lists no files.
- **Fail** if the PR changed files but 0 commits/files were examined.
- Bootstrap exemptions (the PR that introduces the ecosystem itself) must be keyed to the **PR number plus a pinned cutoff SHA** (`git merge-base --is-ancestor`), **never to a branch name**, because anyone can create a branch with that name. Merge the bootstrap PR quickly to close the window.
- Ongoing rule: commits that touch enforcement paths must carry the owner's git identity; agent-identity commits fail CI.

## 7. Identity: agent vs owner
If agents use the owner's GitHub token, GitHub cannot tell them apart: the actor lock only stops *other* accounts. Mitigations, in order of strength:
1. A distinct agent **git identity** per worktree (e.g. `Org Agent <agent@org>`), set from `ecosystem.yaml`. This doesn't add security, but it makes the history and the drift audit readable.
2. Record the limitation as a decision.
3. A separate **bot account** with a repo-scoped token is a **prerequisite for promotion to Level B**.

## 8. Dev must match production
Running dev on SQLite while production uses Postgres hides migration and engine bugs. Dev uses the production DB engine, runs migrations on every `deploy-dev`, and the rollback drill includes migrations. Auto-detect `docker compose` / `podman compose`, and check the health endpoints (`/health/live`, `/health/ready`).

## 9. Stale integration branches
The integration branch (`dev`) can turn out to be far behind `main` (in one case, more than 1,000 commits) with a few unique legacy commits. Don't touch it blindly:
1. Run `git log origin/main..origin/dev` and list the unique commits.
2. Check whether each one is already covered on `main`.
3. The owner archives it (`git tag archive/<branch>-legacy-<date>`), then resets with `--force-with-lease`. An agent never does this.

## 10. Other repeat offenders
- **Dirty worktrees:** never remove a worktree that has untracked or uncommitted files. Skip it, report it, and create a triage task.
- **The owner's WIP in related repos** (shared auth/IAM): agents use separate worktrees from `origin/main` and never stash or commit the owner's work.
- **Workflow file names differ between repos** (`deploy-prod.yml` vs `deploy-production.yml`). Verify the real names before writing guards.
- **Hooks aren't versioned** (`.git/hooks`). `gate` and `run-loop` refuse to run when the hooks are missing or not executable.
- **Reviewer scope creep:** the reviewer reviews against the task's scope. Out-of-scope findings become backlog items, not `CHANGES_REQUESTED`.
- **Dependency alerts:** critical/high Dependabot (or equivalent) alerts block "sellable". Triage them for reachability and make tasks out of them.
- **Secret-scanner false positives:** ignore only the exact finding fingerprint, never a whole rule or a whole file.

## 11. Going live: the bootstrap order matters
**What happened:** the agent started Phase 4 tasks while the bootstrap PR (the one that introduces the ecosystem) was still open and its CI wasn't green.

**Rule:** Phase 4 starts only when (1) the bootstrap PR is merged by the owner, and (2) the integration branch has a **green CI baseline**. Until both are true, agents may build and test in worktrees, but nothing is merged.

## 12. Pre-existing red CI blocks every auto-merge
Auto-merge requires every check to be green. CI can turn red on the default branch without anyone changing code:
- **New CVEs** are published against already-locked dependencies (`npm audit`, Trivy, pip-audit). The lockfiles are unchanged, but the scan fails.
- **Infra flakes**, e.g. a browser install failing on `apt` index downloads (`exit code 100`).

**Rules:**
- In Phase 0, look at the latest default-branch CI run. If it is red or old, record the failing checks and their causes.
- Make **"restore a green baseline"** the first tasks after bootstrap (dependency fixes + CI infra fixes). Never skip, disable or weaken a check to get green.
- To tell whether a failure is caused by the PR or already exists, compare it with the latest default-branch run, and paste the run links.
- Schedule a **nightly CI run on the default branch** so that newly published CVEs show up as their own task, not as a surprise failure on an unrelated PR.
- Fix CI infra flakes properly: cache browsers, use retries, or use the tool's official image (e.g. the Playwright Docker image). Don't use "re-run until green".

## 13. Never discard changes to make a worktree "clean"
**What happened:** while cleaning up a worktree, an agent ran `rm -rf` on a directory and then `git checkout --` to restore it. This time only committed files were affected, but the same pattern would silently destroy real work.

**Rule:** agents never use `git restore`, `git checkout -- <path>`, `git reset --hard`, `git clean` or `rm -rf` inside a worktree to make it clean. To preserve changes, save them first as a patch (`git diff > docs/backlog/later/<name>.patch`, and copy untracked files) or ask the owner. Removing a worktree uses `git worktree remove` without `--force`. Add these commands to the `guard-check` deny list for task worktrees, apart from the agent's own task scratch paths.

## 14. Long-running commands must show progress
**What happened:** an E2E run was piped through `| tail -n 30`. It printed nothing until the end, and looked hung for many minutes.

**Rule:** run long test suites with a streaming reporter (e.g. `--reporter=line`), per-test **and** global timeouts, and `tee` the output to a log file under `logs/`. Never put `tail` in front of a long-running command. If something hangs, report which test is hanging and why.

## 15. Smaller CI and dependency gotchas
- **Commit-message/attribution guards** in CI must check the PR's own commits (`base.sha..head.sha`, `--no-merges`), not "the last N commits of HEAD".
- **Dependency alerts can be disabled** on a repo (the API returns 403/404), which leaves a blind spot. In Phase 0, check that alerts are enabled in every repo and ask the owner to turn them on.
- **`npm audit fix` / lockfile refreshes can bump framework minor versions** (e.g. Next.js 16.4 → 16.5). Treat any dependency upgrade as Medium risk with full E2E, even when the task was "just a security fix".
- **The reviewer and the gate must run on the final state.** After review-requested changes, re-run the full gate before the task moves to waiting-owner.

## 16. Worktree git config isolation
**What happened:** `scripts/agents/worktree` ran `git -C "$WT_PATH" config user.name ...` without `--worktree` (and without `extensions.worktreeConfig true`). By default, git worktrees share `.git/config`, so setting the agent identity in a worktree overwrote the main repo's `user.name`/`user.email` and caused owner commits to appear under the agent's identity.

**Rule:** when creating a task worktree, enable `git -C "$TARGET_ROOT" config extensions.worktreeConfig true` and always set identity with `git -C "$WT_PATH" config --worktree user.name ...` and `user.email ...`. Never run plain `git config` for identity inside a worktree. Verify in Phase 3 by creating and removing a test worktree (`WT-ID-TEST`) and confirming the main repo's `git config user.name` is unchanged.

## 17. Hook event attribution and dashboard telemetry separation
**What happened:** editor hooks (`PostToolUse`, `Stop`, `SessionStart`) fired without `AGENT_ROLE` or `AGENT_TASK_ID` in their environment, so ~93% of logged events (787/846) were recorded as `agent=unknown, task=unassigned`. That broke per-agent scorecards, coaching, and token ledgers, and drowned out real events in the dashboard.

**Rules:**
- `run-task`, `review-task`, and `run-loop` must export `AGENT_ROLE`, `AGENT_TASK_ID`, `AGENT_MODEL`, and `AGENT_RUNTIME` for every agent process they start.
- `log-event` must fall back when hook env vars are missing: infer `task_id` from `.worktrees/<TASK-ID>/...` in `cwd` or the hook payload, and infer `agent` from a `session_id` → role map written at session start (or `"orchestrator"` for the main coordinator session); only then fall back to `"unknown"` / `"unassigned"`.
- `build-dashboard` must separate high-volume hook telemetry (`hook_posttooluse`, `session_stop`, `session_start`) from agent action events by default (with a toggle or summary count), and include panels for owner overrides, guardrail blocks by agent, per-role/model scorecard, CI health per repo, open `waiting-owner` tasks, Task Queue counts, and Definition of Sellable %.
- Verify in Phase 3 by running a dummy task in a worktree and confirming its hook events are attributed to the expected `agent` and `task_id`.
