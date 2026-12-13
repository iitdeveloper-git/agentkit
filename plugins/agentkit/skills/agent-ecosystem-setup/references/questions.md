# Phase 1 question bank

Ask all of these in one numbered batch, grouped by letter. Give a suggested default for each question, based on the Phase 0 assessment, so the owner can reply "default". Skip any question the code already answers, and say what you found instead.

## A. Scope and goal
1. What does "project complete" mean? List the remaining features/modules you found (from TODOs, trackers, docs, worktrees) and ask the owner to confirm, add or remove items.
2. What are the priorities and order? Are there any hard deadlines?
3. What is out of scope (production deploys, certain channels, big refactors)?

## B. Quality bar
4. Which kinds of tests are needed (unit / integration / API / E2E browser / load)? What is the coverage floor (keep any existing CI floor)?
5. Are there performance and security requirements? Which scanners are already in use (gitleaks, audits, linters, type checkers)?
6. What is the Definition of Done per task (default: spec + acceptance criteria, code + tests, full gate, independent review, PM acceptance, discussion thread logged, dev deploy + smoke test)?

## C. Dev deployment
7. Where is "dev" (local Docker/Podman Compose, a VM, k8s, cloud)? Give URLs and ports.
8. How do deployments happen (a script after merging to dev, a CI pipeline)?
9. How are secrets provided (a git-ignored env file, a secret manager, CI secrets)? Never ask for secret values.
10. What is the rollback method (record the previous SHA/image; migration downgrade only if it is safe)?

## D. Agent ecosystem
11. Which AI tools are installed (Antigravity, Claude Code, Codex, Cursor, others)? Which one is the primary editor? Which can run headless?
12. What is the maximum number of parallel builders (default 3)?
13. Should a second model review the work (default: yes, a different model from the builder; otherwise a fresh isolated session)?
14. Which existing skills/agent configs should be reused?

## E. Workflow
15. What is the branching strategy (default: one branch + worktree per task, merged into `dev`, never directly into `main`)?
16. How should approvals happen (default: a batch report in the morning digest; the owner replies `approve` or `reject: <reason>` per item)?
17. Are there company/compliance rules (naming, attribution, licensing, data residency)?

## F. Product, market and go-to-market
18. Who is the target customer (persona, company size, region), and what problem does the product solve?
19. What is the business goal, and which 2–3 KPIs define success?
20. Which competitors or alternatives do you know about?
21. What is the pricing/monetisation model?
22. What are the launch channels and the brand voice?
23. Is web research allowed for market analysis (every claim cited or marked `[assumption]`)?

## G. Logs and observability
24. Should discussion logs be committed to git or kept local (default: discussions, digests and decisions committed; raw events git-ignored)?
25. What is the retention period (default: 30 days for raw events)?
26. Should there be a local HTML dashboard (default: yes)?

## H. Autonomy and "sellable"
27. Confirm or edit the proposed **Definition of Sellable** (security, reliability, billing, quality, docs/onboarding, legal drafts, support, prod-readiness checklist, GTM drafts).
28. What is the daily budget and the maximum run time per night (suggest a lower cap for the first week)?
29. How should the owner be notified (a report file, a desktop notification, or another channel)?

## I. Related repos and shared services
30. Which other repos does this project depend on (auth/IAM, billing, SDKs, infra)? May agents change them?
31. Who else consumes those shared services? (Shared services stay generic and multi-product, use versioned contracts, and keep backward compatibility.)
32. Is there uncommitted work in any of these repos that agents must not touch?
33. Will this ecosystem be reused in other projects later? (Default: yes. Keep everything project-specific in `ecosystem.yaml`.)

## J. Hosting, identity and security posture
34. Which hosting plan are the repos on? Are branch protection, enforced CODEOWNERS and deployment environment reviewers available? (If not, use the compensating controls in `lessons-from-production.md` §5.)
35. What is the owner's exact git identity (name/email) used for owner-applied enforcement changes?
36. Will agents use the owner's hosting token for now, or a separate bot account (required before Level B)? What git identity should agent commits use?
37. Are there open dependency/security alerts (e.g. Dependabot) in these repos? (Critical/high alerts become tasks and block "sellable".)
38. Does dev run the same database engine as production? If not, add a task to switch it early.
39. What are the exact deploy workflow file names in each repo?
40. What is the state of the latest default-branch CI run? Which checks fail and why (new CVEs, infra flakes, real bugs)? Is there a nightly scheduled run?

## K. Capabilities (ask for each one that is absent or partial)
For each item, offer **build / skip / later** with a recommendation, and state what skipping costs in autonomy (`capability-profiles.md`).
41. Project type(s) in this repo (web app, API, library, CLI, mobile, desktop, data/ML, infra, docs)?
42. Git: is the repo hosted (GitHub/GitLab/Bitbucket/other) or local-only? If there's no git, may I `git init` and commit the current state first?
43. CI: none / existing (which)? If none, should agents set it up? Default for GitHub: DeployKit reusable workflows pinned to a release or SHA; otherwise the host's native CI. Or work with local gates only?
44. Tests: what exists, and what is the minimum safety net before any auto-merge (default: tests covering the changed area)? Should agents add a test baseline first?
45. Verify target: where can a change safely be proven to work (dev environment, package install test, emulator, sample dataset, sandbox `plan`, docs preview, or none)?
46. Security tooling: which scanners exist? (Local secret scanning is always installed.) Add a dependency audit / container scan (e.g. DeployKit `security-scan`)?
47. Which of the go-to-market, legal and market-analysis roles do you want for this project (default: all for products; none for internal tools/libraries)?
48. Notifications: should approvals, failures and digests also be sent to a channel (e.g. Telegram/Slack via DeployKit `notify`)? The owner configures the secrets.

## L. Telemetry & Multi-Developer Team (optional)
49. Is this solo (1 developer) or a multi-developer team (multiple laptops / remote runners)? If team, who are the `owners` allowed to approve High-risk work and enforcement changes?
50. Do you want local-only telemetry (`.agentkit/state.db` SQLite + `logs/dashboard.html`) or also live remote sync to **AgentKit Console** (just paste your workspace **Ingest Token** into `~/.agentkit/credentials` or `AGENTKIT_INGEST_TOKEN`; defaults to `https://agentkit.iitdeveloper.com`, or override `AGENTKIT_CONSOLE_URL` for self-hosted)?
51. **Connect to AgentKit Console? [y/N] (default: No):** Register this project's display name, product name, setup level (`Basic` / `Standard` / `Full`), owner, and local path in `~/.agentkit/registry.json` (and `display_name`/`product`/`console.connected` in `ecosystem.yaml`, keeping local filesystem paths out of Git) so `agentkit-console` watches it automatically?
52. For multiple developers, confirm git-native task claiming (`Claimed by` in the task file / branch before starting `run-task`) so two laptops never duplicate the same task.
