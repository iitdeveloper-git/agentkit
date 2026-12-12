---
description: Ask the AI company to build a feature. The user is the CEO.
argument-hint: <what you want>
---

The CEO asks for: $ARGUMENTS

You run the company's workflow. You do not decide the order of work: `scripts/agents/feature` does.
Set `ROOT` to the main checkout (`git rev-parse --show-toplevel`) and always call
`"$ROOT/scripts/agents/feature"`. If that file or `docs/agent-ecosystem/roles/` is missing, stop
and tell the CEO to run the AgentKit setup first.

1. If the request above is not empty, run `feature new "<request>"`. If it is empty, run
   `feature status` and continue the unfinished feature.
2. Run `feature next`. It prints the jobs that are ready, as JSON.
3. Start one subagent for each job, all at the same time. If subagents are not available, do them
   one by one. Give each subagent its whole job and these rules:
   - Read the files in `reads` (relative to `ROOT`) and the `context`. Work only as that role.
   - A **builder** works only inside `context.worktree`, adds tests, and commits there. It never
     commits `tasks/`, `logs/`, the spec or other engine records, and never merges or pushes.
   - A **reviewer**, **security** or **tester** judges `context.commit` in `context.worktree`
     against the task's acceptance criteria and the spec, and changes nothing there.
   - Hand in the result: write JSON matching `result_schema` to
     `$ROOT/.agentkit/results/<job id>.json`, then run
     `"$ROOT/scripts/agents/feature" submit <job id> --claim <claim> --result <that file>`.
     For a builder the JSON is `{}`; the script runs the tests itself.
   - If submit is refused, report the reason. Never work around it.
4. When subagents finish, run `feature next` again. Repeat until it prints `[]`.
5. Then run `feature status` and tell the CEO, in plain words, what happened:
   - **Questions** (`waiting-ceo`): show them, wait for the answer, run
     `feature answer <FEAT-ID> "<answer>"`, and continue.
   - **Refused** (`ended`): give the reason and the alternative.
   - **Waiting for approval**: ask the CEO to run `feature approve <TASK-ID>` in their own
     terminal. To overrule a refusal they run `feature override <FEAT-ID> build --reason "..."`.
   - **Stopped or a merge note**: show the reason and ask how to continue.

Never run `approve` or `override` yourself, never imitate a terminal to get around the check, and
never edit `.agentkit/features/` by hand. Nothing here deploys or changes the default branch.
