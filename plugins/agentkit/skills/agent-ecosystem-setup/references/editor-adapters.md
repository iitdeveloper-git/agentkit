# Editor adapters

Each adapter is configuration only. Every check, log write or action calls a Layer 1 script (`scripts/agents/*`). Before writing any adapter, **read the editor's current official docs** for file locations and hook schemas. These products change often, so don't rely on memory.

## What every adapter must wire
1. A **pre-action hook** → `scripts/agents/guard-check` (it blocks and logs disallowed actions).
2. A **post-action hook** → `scripts/agents/log-event` (it logs tool calls and file changes).
3. **Session start/stop** → `log-event` (records the session ID and runtime so transcripts can be found later, and writes the `session_id` → role map for attribution).
4. **Role definitions**, each pointing at `docs/agent-ecosystem/roles/<role>.md`.
`/feature` ships ready-made for Claude Code (`templates/feature-command.md`); adapt the same text for other editors.

5. **Workflows/commands** for the task flow: `/triage`, `/spec`, `/build-task`, `/review`, `/test-task`, `/verify`, `/feature`, `/daily-digest`, each of which calls `run-task` / `review-task` / `verify` / `status-report`.
6. **Permissions** that mirror the guardrails (deny lists for protected paths and commands).

`run-task`, `review-task`, and `run-loop` must export `AGENT_ROLE`, `AGENT_TASK_ID`, `AGENT_MODEL`, and `AGENT_RUNTIME` for every agent process they start. When those env vars are absent in hook invocations, `log-event` infers `task_id` from `.worktrees/<TASK-ID>/...` in `cwd`/payload and `agent` from the `session_id` → role map (or `"orchestrator"` for the main session) before falling back to `"unknown"`.

## Known editors (verify the details against current docs)
- **Google Antigravity**: workspace hooks file, workspace rules (markdown), workflows (markdown, invoked as slash commands), skills, subagents and permissions. Global rules live in the user's home config.
- **Claude Code**: `.claude/agents/*.md` (subagents), `.claude/settings.json` (permissions + hooks such as PreToolUse, PostToolUse, SessionStart, Stop, SubagentStop), and skills. Headless: `claude -p`.
- **Codex CLI**: reads `AGENTS.md`; has its own config and sandbox/approval modes. Headless execution is available.
- **Cursor / Windsurf / others**: project rules files + `AGENTS.md`. Hook support varies; where an editor has no hooks, rely on Layer 2 enforcement.

## Second-model review
Builder and reviewer should use different models whenever two runtimes are available (for example, one editor builds and another tool's CLI reviews in a fresh headless session inside the task worktree). Set this in `ecosystem.yaml` (`review.builder_runtime`, `review.reviewer_runtime`), not in code. Log both sides in the discussion thread.

## Adding a new editor
Write `docs/agent-ecosystem/ADDING_A_NEW_EDITOR.md` as a checklist: map the roles, wire hooks 1–3, add the workflows, mirror the permissions, then run the 3-level self-test and confirm that "skipped" never appears.
