# Definition of Sellable

Progress: 0 / N (0%) — updated by manager after each batch.
"Sellable" = ready for the owner to launch. The production launch is always the owner's manual decision.

> Tailor this to the project: delete the items whose capability the owner skipped (for example billing for a free library, or E2E for a CLI), and add type-specific items (for example "package installs cleanly on supported versions" for a library). Every remaining item must be verifiable.

## Security & Auth
- [ ] S-01 Zero open critical/high security findings
- [ ] S-02 Secret rotation mechanism implemented; leaked keys rotated (by owner)
- [ ] S-03 Auth/OIDC flows verified end-to-end on dev
- [ ] S-04 Tenant isolation verified by tests
- [ ] S-05 Secret scanning + attribution guards green in CI
- [ ] S-06 0 open critical/high dependency alerts (or each documented as not reachable)
- [ ] S-07 Guardrails verified: 3-level self-test green; enforcement paths owner-only; drift audit clean for 7 days

## Reliability & Scale
- [ ] R-01 Failure handling (retries/circuit breakers/DLQ) — zero silent loss verified
- [ ] R-02 Load test acceptance passing on dev
- [ ] R-03 DB backup + restore drill passed on dev
- [ ] R-04 Alerting rules defined for key failure modes
- [ ] R-05 Observability (metrics/traces/logs) on critical paths
- [ ] R-06 Dev runs the production DB engine; migrations + rollback drill pass on dev

## Billing & Plans
- [ ] B-01 Plans/pricing catalog correct
- [ ] B-02 Quota/usage enforcement correct
- [ ] B-03 Paid upgrade E2E works on dev (payment provider in test mode)

## Quality
- [ ] Q-01 Full gate green (tests, lint, types, builds); coverage floor met
- [ ] Q-04 Default-branch CI green on a nightly schedule for 7 consecutive days (no skipped or disabled checks)
- [ ] Q-02 No dead buttons / silent errors in UI; E2E green
- [ ] Q-03 0 open P0/P1 bugs

## Docs & Onboarding
- [ ] D-01 API/SDK docs in sync with code
- [ ] D-02 Signup → first successful use verified in browser (target time: ___)

## Legal & Support (drafts — require human/legal review)
- [ ] L-01 ToS, Privacy Policy, DPA drafts (marked DRAFT)
- [ ] L-02 Data protection checklist (e.g. DPDP/GDPR as applicable)
- [ ] L-03 Support channel, status page plan, incident runbook
- [ ] L-04 Production deployment checklist PREPARED (not executed)

## Go-to-market (drafts)
- [ ] G-01 Positioning + competitor matrix (cited)
- [ ] G-02 Landing copy, one-pager, demo script, FAQs — only verified claims
- [ ] G-03 Launch plan + launch post drafts
