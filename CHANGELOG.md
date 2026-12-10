# Changelog

## v0.4.0 — 2026-12-10
Lessons from the first production rollout, plus owner-facing workflows.
- **New** `references/lessons-from-production.md`: enforcement self-protection, no self-approval, the Owner Script Standard, hardened push detection, a fallback for plans without branch protection (PR-only merges on completed green checks, deploy actor lock, drift audit), non-vacuous CI checks and pinned bootstrap exemptions, agent vs owner identity, dev/prod DB parity, stale integration branches, dependency alerts.
- **New** `references/feature-intake.md` + `templates/feature-brief.md`: `/feature` → PM research and debate → BUILD / LATER / REJECT verdict with owner override.
- **New** `references/token-management.md`: model tiers per role, context hygiene, token ledger and outlier flags, usage-limit pause/resume.
- **New** `templates/owner-apply.sh`: a self-verifying owner script template (shellcheck-clean; idempotency tested).
- Governance: enforcement paths are always High risk; promotion to Level B requires a bot account; identity section; digest shows overrides and drift flags first.
- `ecosystem.yaml` template: owner/agent identity, hosting capabilities, enforcement paths, model tiers, intake settings.
- Question bank section J (hosting plan, identity, dependency alerts, DB parity, workflow names); Definition of Sellable S-06, S-07, R-06.

## v0.3.0 — 2026-12-10
- Cursor plugin manifest + Cursor marketplace file.
- Google Antigravity plugin manifest.
- One shared skill source for all three editors; `scripts/check-manifests.sh` keeps names and versions in sync.
- README: install steps for Cursor and Antigravity.

## v0.2.0 — 2026-12-10
- Packaged as a Claude Code plugin (`agentkit`) in the `iitdeveloper` marketplace. Skill moved to `plugins/agentkit/skills/agent-ecosystem-setup/`.
- README: plugin install instructions.

## v0.1.0 — 2026-12-10
- Initial release of the `agent-ecosystem-setup` skill: phased process (assess → ask → plan → build → execute), 12-role roster with debate protocol, 3-layer editor-agnostic governance, graduated autonomy (C → B), full logging/audit trail, templates and a safe scaffold script.
