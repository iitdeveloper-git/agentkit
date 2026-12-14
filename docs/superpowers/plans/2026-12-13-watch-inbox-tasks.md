# Watch-inbox: tasks

Plan: `2026-12-13-watch-inbox.md` · Spec: `../specs/2026-12-13-watch-inbox-design.md`
Rule: one task at a time, test first, tick `[x]` only after its tests pass and the output is shown.

- [ ] T1 `watch_state.py`: state file, spend by UTC date, failure counter, PAUSE, corrupt-file fail-closed
- [ ] T2 single-instance lock (`fcntl.flock`, shared across worktrees)
- [ ] T3 `WatchConfig` + `load_watch_config` (defaults, validation)
- [ ] T4 `watch_runner.py`: build/run/parse one `claude -p` call, inbox-id validation
- [ ] T5 `scripts/watch_fakes.py`: FakeConsole + fake `claude`
- [ ] T6 self-check (guard hook, binary, feature script) + `next_action` decision
- [ ] T7 poll loop with injectable sleep/now and backoff
- [ ] T8 continuation loop, no-progress detection, three failure cases, circuit breaker, budget stop
- [ ] T9a `emit()` watcher telemetry events (`watch_*`) so the Console Activity feed shows the watcher
- [ ] T9 CLI (`--once --dry-run --status`), `feature status --json`
- [ ] T10 scaffold install, `ecosystem.yaml` block, CI step, README, CHANGELOG, v1.4.0
- [ ] T11 opt-in live guard-check smoke test (run once, paste output in PR)
- [ ] Rollout (owner): dry-run on sendrin, then `watch.enabled: true` at Low risk, one night, review digest
- [ ] Follow-up (agentkit-console repo, own spec): Watcher status card from `watch_*` events
