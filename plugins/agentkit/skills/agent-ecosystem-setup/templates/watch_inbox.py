#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""watch-inbox: poll the Console inbox and drive features with `claude -p` (stdlib only, fails closed).

Usage: watch-inbox [--once] [--dry-run] | --status | --resume
Exit codes: 0 ok (also Ctrl-C, and a closed stdout in dry-run), 1 an --once poll errored, 2 self-check failed,
3 already running, 4 config/state error (bad ecosystem.yaml, not a git repo, corrupt or busy watch-state.json,
or a failure that could not be recorded), 64 usage error, 129/143 stopped by SIGHUP/SIGTERM during a live run
(claude's process group is killed; its reserved cost stays charged and the next start counts it as a failure).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True  # never leave __pycache__ in the user's project

import console_inbox
import feature_inbox
import feature_hq as hq
import feature_state
import watch_runner
import watch_state
from feature_config import ConfigError, parse_yaml_subset, read_hq_required, read_hq_registration_mode

@dataclass(frozen=True)
class WatchConfig:
    enabled: bool = False
    poll_seconds: int = 30
    max_risk: str = "Low"
    max_consecutive_failures: int = 3
    max_calls_per_feature: int = 20
    allowed_tools: tuple = ()
    daily_usd_soft_cap: float = 10.0
    max_run_hours: float = 3.0
    hq_required: bool = False
    hq_registration_mode: str = "console"


def _block(data: dict, name: str) -> dict:
    block = data.get(name, {})
    if not isinstance(block, dict):
        raise ConfigError(f"ecosystem.yaml: {name} must be a block")
    return block


def _bool(key: str, v: object) -> bool:
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    raise ConfigError(f"watch.{key} must be true or false, got {v!r}")


def _int(key: str, v: object, minimum: int) -> int:
    if not isinstance(v, str) or not re.fullmatch(r"-?[0-9]+", v.strip()):
        raise ConfigError(f"{key} must be an integer, got {v!r}")
    n = int(v.strip())
    if n < minimum:
        raise ConfigError(f"{key} must be >= {minimum}, got {n}")
    return n


def _number(key: str, v: object) -> float:
    try:
        n = float(v) if isinstance(v, str) else math.nan
    except ValueError:
        n = math.nan
    if not math.isfinite(n) or n < 0:
        raise ConfigError(f"{key} must be a finite number >= 0, got {v!r}")
    return n


def _tools(v: object) -> tuple:
    if v == {}:
        return ()
    if not isinstance(v, list) or not all(isinstance(t, str) and t for t in v):
        raise ConfigError(f"watch.allowed_tools must be a list of strings, got {v!r}")
    for t in v:
        problem = watch_runner.tool_problem(t)
        if problem:
            raise ConfigError(f"watch.{problem}")
    return tuple(v)


def load_watch_config(root: Path) -> WatchConfig:
    path = root / "ecosystem.yaml"
    if not path.exists():
        return WatchConfig()
    data = parse_yaml_subset(path.read_text(encoding="utf-8"))
    w, b, d = _block(data, "watch"), _block(data, "budget"), WatchConfig()
    risk = w.get("max_risk", d.max_risk)  # tolerated, not enforced (I4): see MAX_RISK_WARNING
    return WatchConfig(
        enabled=_bool("enabled", w["enabled"]) if "enabled" in w else d.enabled,
        poll_seconds=_int("watch.poll_seconds", w["poll_seconds"], 5) if "poll_seconds" in w else d.poll_seconds,
        max_risk=str(risk),
        max_consecutive_failures=_int("watch.max_consecutive_failures", w["max_consecutive_failures"], 1) if "max_consecutive_failures" in w else d.max_consecutive_failures,
        max_calls_per_feature=_int("watch.max_calls_per_feature", w["max_calls_per_feature"], 1) if "max_calls_per_feature" in w else d.max_calls_per_feature,
        allowed_tools=_tools(w["allowed_tools"]) if "allowed_tools" in w else d.allowed_tools,
        daily_usd_soft_cap=_number("budget.daily_usd_soft_cap", b["daily_usd_soft_cap"]) if "daily_usd_soft_cap" in b else d.daily_usd_soft_cap,
        max_run_hours=_number("budget.max_run_hours_per_night", b["max_run_hours_per_night"]) if "max_run_hours_per_night" in b else d.max_run_hours,
        hq_required=read_hq_required(data),
        hq_registration_mode=read_hq_registration_mode(data),
    )


def _covers_bash(matcher: object) -> bool:
    if matcher is None or matcher in ("", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    try:
        return re.fullmatch(matcher, "Bash") is not None
    except re.error:
        return False


def _runs_guard_check(command: str) -> bool:
    """A whitespace-separated token (quotes stripped) whose path ends with scripts/agents/guard-check.
    `echo guard-check` or a comment mentioning it does not count."""
    for token in command.split():
        if token.startswith("#"):
            return False
        token = token.replace('"', "").replace("'", "")
        if token == "scripts/agents/guard-check" or token.endswith("/scripts/agents/guard-check"):
            return True
    return False


def _has_guard_hook(root: Path) -> bool:
    try:
        data = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        for entry in data["hooks"]["PreToolUse"]:
            if not isinstance(entry, dict) or not _covers_bash(entry.get("matcher")):
                continue
            for h in entry.get("hooks", []):
                if isinstance(h, dict) and isinstance(h.get("command"), str) and _runs_guard_check(h["command"]):
                    return True
        return False
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _settings_files(root: Path) -> list[tuple[str, Path]]:
    """Settings that can turn hooks off for a headless run in this repo (label, path)."""
    return [(".claude/settings.json", root / ".claude" / "settings.json"),
            (".claude/settings.local.json", root / ".claude" / "settings.local.json"),
            ("~/.claude/settings.json", Path.home() / ".claude" / "settings.json")]


def _hooks_disabled(root: Path) -> list[str]:
    """Problems for settings files that set disableAllHooks: true (that turns guard-check off under claude -p).
    An unreadable or non-object file fails closed."""
    problems = []
    for label, path in _settings_files(root):
        try:
            if not path.exists():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except (OSError, ValueError) as exc:
            problems.append(f"{label} cannot be read ({type(exc).__name__}); cannot confirm hooks are on")
            continue
        if data.get("disableAllHooks") is True:
            problems.append(f"{label} sets disableAllHooks: true, which turns guard-check off: remove it")
    return problems


def self_check(root: Path, claude_bin: str, allowed_tools: tuple) -> list[str]:
    """Startup problems that make unattended runs unsafe. Empty list = ok."""
    root = Path(root)
    problems = []
    if not allowed_tools:
        problems.append("watch.allowed_tools is empty: set the allowlist in ecosystem.yaml")
    if not _has_guard_hook(root):
        problems.append(".claude/settings.json has no PreToolUse hook running scripts/agents/guard-check: run the agent-ecosystem-setup skill to wire it")
    problems += _hooks_disabled(root)
    if not (shutil.which(claude_bin) or (Path(claude_bin).is_file() and os.access(claude_bin, os.X_OK))):
        problems.append(f"claude binary not found or not executable: {claude_bin}")
    if not (root / "scripts" / "agents" / "feature").is_file():
        problems.append("scripts/agents/feature is missing")
    return problems


def _has_live_claims(state: dict) -> bool:
    """True when any job claim of this feature is still live (feature_steps.claimed). Garbled claims: True (fail
    closed: something may be working on it)."""
    import feature_steps
    try:
        claims = state.get("claims") or {}
        return any(feature_steps.claimed(state, job_id) for job_id in list(claims))
    except Exception:
        return True


@dataclass(frozen=True)
class Action:
    kind: str  # idle | paused | budget | cooldown | answer | resume | start | invalid
    inbox_id: str = ""
    feature_id: str = ""
    reason: str = ""


def next_action(root: Path, cfg: WatchConfig, now: float, today: str) -> Action:
    """Pure decision (no writes, no Console posts). First match wins; fails closed on unreadable state."""
    root = Path(root)
    try:
        reason = watch_state.paused(root)
    except Exception as exc:
        return Action("paused", reason=f"cannot read PAUSE file: {exc}")
    if reason is not None:
        return Action("paused", reason=reason)
    try:
        state = watch_state.load(root)
    except watch_state.StateCorrupt as exc:
        return Action("paused", reason=f"watch-state.json is corrupt: {exc}")
    spend = state["spend_usd"] if state["date"] == today else 0.0
    if spend >= cfg.daily_usd_soft_cap:
        return Action("budget", reason=f"spent ${spend:.2f} of ${cfg.daily_usd_soft_cap:.2f} today")
    until = state["cooldown_until"]
    if not (isinstance(until, (int, float)) and math.isfinite(until)) or until > now:
        return Action("cooldown", reason=f"cooling down until {until}")
    agent_mode = cfg.hq_registration_mode == "agent"
    if agent_mode:
        try:
            hq.local_adapter(feature_state.main_root(root))
        except feature_state.StateError:
            return Action("idle", reason="HQ local verification connector unavailable; use feature register --list / --claim-only in authorized AI session; execution remains blocked")
    features = feature_state.all_features(feature_state.main_root(root))
    for f in features:
        if f.get("status") == "waiting-ceo" and feature_inbox.pull_reply(f):
            if cfg.hq_required or hq.is_agent_state(f):
                try:
                    hq.verify_state(f, feature_state.main_root(root), agent_mode=agent_mode)
                except feature_state.StateError as exc:
                    return Action("idle", reason=str(exc))
            return Action("answer", feature_id=str(f["id"]))
    running = [f for f in features if f.get("status") == "running"]
    # C1: `feature next --resume` clears the claims of EVERY feature, so the watcher must never resume or start while
    # an interactive run may exist: a running feature without inbox_id, or live job claims on any feature.
    for f in running:
        if not f.get("inbox_id"):
            return Action("idle", reason=f"interactive feature {f['id']} is running")
    for f in features:
        if _has_live_claims(f):
            return Action("idle", reason=f"{f.get('id')} has live job claims (a session may be working on it); "
                                         "waiting until they are submitted or expire")
    owned = [f for f in running if f.get("inbox_id")]
    halted = state["halted"]
    for f in owned:
        if str(f["id"]) not in halted and not waiting_for_owner(f):
            if cfg.hq_required or hq.is_agent_state(f):
                try:
                    hq.verify_state(f, feature_state.main_root(root), agent_mode=agent_mode)
                except feature_state.StateError as exc:
                    return Action("idle", reason=str(exc))
            return Action("resume", inbox_id=str(f["inbox_id"]), feature_id=str(f["id"]))
    for f in owned:  # nothing resumable: say why; these still block `start` (one run at a time)
        fid = str(f["id"])
        if fid in halted:
            return Action("idle", reason=f"{fid} halted by watch-inbox ({halted[fid]}); owner: run 'watch-inbox --resume'")
        return Action("idle", reason=f"{fid} waits for owner approval: run 'feature approve <task>'")
    by_inbox = {str(f["inbox_id"]): f for f in features if f.get("inbox_id")}
    items = [i for i in console_inbox.list_inbox("queued", **({"capable": True} if agent_mode else {})) if isinstance(i, dict)]

    def key(i: dict) -> tuple:
        c = i.get("created_at")
        good = isinstance(c, str) and c != ""
        return (0 if good else 1, c if good else "", str(i.get("inbox_id") or ""))

    skipped = ""
    for item in sorted(items, key=key):
        iid = str(item.get("inbox_id") or "")
        f = by_inbox.get(iid)
        if f is not None:
            skipped = skipped or f"item {iid} already has {f['id']} (status {f.get('status')}); owner: feature retry"
            continue
        if cfg.hq_required and not hq.eligible(item, agent_mode=agent_mode):
            skipped = skipped or "HQ registration not eligible; no agent run started"
            continue
        if not watch_runner.valid_inbox_id(iid):
            return Action("invalid", inbox_id=iid, reason="inbox id has unsafe characters; not starting it")
        return Action("start", inbox_id=iid)
    if agent_mode:
        pending = sorted((i for i in console_inbox.list_registration() if isinstance(i, dict)), key=key)
        for item in pending:
            iid = str(item.get("inbox_id") or "")
            if not watch_runner.valid_inbox_id(iid):
                continue  # never mutate an unsafe identifier
            try:
                hq.registration_request(item, inbox_id=iid)
            except feature_state.StateError:
                continue
            return Action("register", inbox_id=iid)
    return Action("idle", reason=skipped)


class _Stop(BaseException):
    """Private: lets tests end a non-once loop cleanly (raised from the injected sleep)."""


class _Signalled(BaseException):
    """SIGTERM/SIGHUP during a live run: the claude children are already killed; main exits 128 + signum."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


_ACT = ("start", "resume", "answer", "invalid", "register")


def backoff_seconds(attempt: int, base: int, cap: int = 300, jitter: Callable[[], float] = random.random) -> float:
    """Exponential backoff base*2**(attempt-1), capped, plus up to 20% jitter, never above cap."""
    if base <= 0:
        raise ValueError("base must be > 0")
    if attempt <= 0:
        return float(base)
    raw = float(min(cap, base * 2 ** min(attempt - 1, 32)))
    return min(float(cap), raw * (1 + 0.2 * jitter()))


def _safe_str(exc: BaseException) -> str:
    """Never raises: str(exc), else repr(exc), else the type name."""
    for fn in (str, repr):
        try:
            return fn(exc)
        except Exception:
            pass
    return type(exc).__name__


# ---------------------------------------------------------------- telemetry (Task 9a)

_EMIT_TIMEOUT_S = 2.0
HEARTBEAT_S = 300.0
_FALLBACK_LOGGER = Path(__file__).resolve().with_name("log_event.py")
_STATE_KIND = {"idle": "idle", "paused": "paused", "budget": "budget", "cooldown": "cooldown"}


def _summary(event_type: str, fields: dict) -> str:
    parts = []
    for k, v in fields.items():
        if v is None:
            continue
        if isinstance(v, float):
            v = round(v, 4)
        if k == "cost_usd":
            k = "cost"
        parts.append(f"{k}={_clean_note(' '.join(str(v).split()), 120)}")
    return _clean_note(" ".join([event_type, *parts]), 200)


def emit(root: Path, event_type: str, **fields) -> None:
    """Best effort telemetry for the Console Activity feed. Never raises, never waits more than 2 s."""
    try:
        root = Path(root)
        logger = root / "scripts" / "agents" / "log-event"
        if not logger.is_file():
            logger = _FALLBACK_LOGGER
        if not logger.is_file():
            return
        cmd = [sys.executable, str(logger), "--event-type", event_type, "--agent", "watcher",
               "--summary", _summary(event_type, fields)]
        # No --cost-usd: a drive's cost may be a conservative charge (per-call cap), not a measurement; it goes in
        # the summary text only, so Console cost totals are never inflated or double counted.
        subprocess.run(cmd, cwd=root, env={**os.environ, "AGENT_ROLE": "watcher", "AGENTKIT_DISABLE_BG": "1"}, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=_EMIT_TIMEOUT_S)
    except Exception:
        pass


_LAST_PAUSED: list = [None]  # reason of the last watch_paused emitted in this process (dedupe)


def _safe_emit(emit_fn, root: Path, event_type: str, **fields) -> None:
    """Never raises (an injected emit_fn included); KeyboardInterrupt/SystemExit still propagate."""
    if event_type == "watch_paused":
        _LAST_PAUSED[0] = fields.get("reason")
    try:
        (emit_fn or emit)(root, event_type, **fields)
    except Exception:
        pass


def _default_on_action(action: Action) -> None:
    print(f"watch-inbox: would {action.kind} {action.inbox_id or action.feature_id}", flush=True)


def run_forever(root: Path, cfg: WatchConfig, *, once: bool = False, sleep=time.sleep, now=time.time,
                on_action: Callable[[Action], None] = _default_on_action, emit_fn=None) -> int:
    """Poll loop. Console/state errors back off and retry; never raises. Returns only for `once` or Ctrl-C.

    on_action exceptions also call watch_state.record_failure (3 in a row trip PAUSE); a failure that cannot be
    recorded (corrupt state, OSError, anything) stops the loop with 2. A normal on_action return does not touch the failure counter (the handler owns it).
    `once=True` runs one iteration and returns 1 if it errored, else 0."""
    root = Path(root)
    attempt = 0
    last: tuple | None = None
    hb_kind, hb_t = None, 0.0
    _LAST_PAUSED[0] = None
    _safe_emit(emit_fn, root, "watch_started", poll_seconds=cfg.poll_seconds)

    def beat(kind: str, t: float, today: str) -> None:
        nonlocal hb_kind, hb_t
        if kind == hb_kind and 0 <= t - hb_t < HEARTBEAT_S:
            return
        hb_kind, hb_t = kind, t
        try:
            st = watch_state.load(root)
            spend, fails = (st["spend_usd"] if st["date"] == today else 0.0), st["consecutive_failures"]
        except Exception:
            spend, fails = None, None
        _safe_emit(emit_fn, root, "watch_heartbeat", state=kind, spend=spend, failures=fails)

    def pause() -> None:
        sleep(cfg.poll_seconds * (1 + 0.1 * random.random()))

    try:
        while True:
            error = False
            try:
                t = now()
                today = datetime.fromtimestamp(t, timezone.utc).date().isoformat()
                action = next_action(root, cfg, t, today)
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:  # Console/transport/StateError: back off only, never counts toward PAUSE
                error = True
                attempt += 1
                print(f"watch-inbox: error ({type(exc).__name__}): {_safe_str(exc)[:300]}; retry {attempt}", file=sys.stderr, flush=True)
            else:
                if action.kind != "paused":
                    _LAST_PAUSED[0] = None  # the pause cleared: a later pause with the same text is news again
                if action.kind == "paused" and hb_kind != "paused" and _clean_note(action.reason, MAX_REASON) != _LAST_PAUSED[0]:
                    _safe_emit(emit_fn, root, "watch_paused", reason=_clean_note(action.reason, MAX_REASON))
                beat(_STATE_KIND.get(action.kind, "running"), t, today)
                if action.kind in _ACT:
                    last = None
                    try:
                        on_action(action)
                        attempt = 0  # NOTE: no record_success here; the handler owns success/failure accounting
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except SpendUnrecordable:  # a paid call's cost is unrecorded and PAUSE unwritable: fail closed
                        return 2
                    except Exception as exc:
                        error = True
                        attempt += 1
                        try:
                            reason = _clean_note(f"on_action {action.kind} raised {type(exc).__name__}: {_safe_str(exc)}",
                                                 MAX_REASON)
                            print(f"watch-inbox: {reason}; retry {attempt}", file=sys.stderr, flush=True)
                            if watch_state.record_failure(root, reason, now(), 300, cfg.max_consecutive_failures):
                                _safe_emit(emit_fn, root, "watch_paused", reason=reason)
                        except (KeyboardInterrupt, SystemExit, _Signalled):
                            raise
                        except BaseException as rec:  # unrecordable failure: fail closed, never relaunch unaccounted
                            try:
                                print(f"watch-inbox: cannot record failure ({type(rec).__name__}): "
                                      f"{_safe_str(rec)[:300]}; stopping", file=sys.stderr, flush=True)
                            except Exception:
                                pass
                            return 2
                else:
                    attempt = 0
                    key = (action.kind, action.reason)
                    if key != last:
                        last = key
                        print(f"watch-inbox: {action.kind}" + (f": {action.reason}" if action.reason else ""), flush=True)
            if once:
                return 1 if error else 0
            if error:
                sleep(backoff_seconds(attempt, cfg.poll_seconds))
            else:
                pause()
    except (KeyboardInterrupt, _Stop):
        return 0


# ---------------------------------------------------------------- continuation loop and handler (Task 8)

TERMINAL = ("done", "ended", "stopped", "waiting-ceo")
SUCCESS = TERMINAL + ("waiting-owner",)  # outcomes that reset the failure counter; budget/paused do not
MAX_NOTE = 500
MAX_REASON = 300
COOLDOWN_S = 300
PRE_FEATURE_NOTE = "watcher run failed before the feature started; requeue to retry"
INVALID_NOTE = "inbox item id is not valid for the watcher; requeue after fixing"

Runner = Callable[[str, float, float], watch_runner.RunResult]


def _utc_day(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).date().isoformat()


def _require_tools(cfg: WatchConfig) -> None:
    if not cfg.allowed_tools:
        raise ValueError("watch.allowed_tools is empty")


def claude_runner(root: Path, cfg: WatchConfig) -> Runner:
    """Production runner: one `claude -p` call in the MAIN checkout with the configured allowlist.

    Binary from $AGENTKIT_CLAUDE_BIN (default "claude"). Empty allowlist raises before any call."""
    _require_tools(cfg)
    main = feature_state.main_root(Path(root))
    claude_bin = _claude_bin()
    tools = list(cfg.allowed_tools)

    def run(prompt: str, budget_usd: float, timeout_s: float) -> watch_runner.RunResult:
        return watch_runner.run_claude(watch_runner.build_command(claude_bin, prompt, tools, budget_usd), main, timeout_s)

    return run


def _claude_bin() -> str:
    return os.environ.get("AGENTKIT_CLAUDE_BIN") or "claude"


def _clean_note(text: str, limit: int) -> str:
    """Redacted and trimmed. Never raises: if redaction itself fails, the text is dropped, not leaked."""
    try:
        from telemetry_outbox import redact
        return redact(str(text))[:limit]
    except Exception:
        return "[text dropped: redaction failed]"[:limit]


def waiting_for_owner(state: dict) -> bool:
    """Pure: the running feature can only move after the owner runs `feature approve <task>`.

    True when at least one task is `waiting-owner` and every unfinished task is either `waiting-owner` or a
    `build` task that still has an unfinished dependency (it cannot start before the gated task merges)."""
    if not isinstance(state, dict) or state.get("status") != "running":
        return False
    tasks = state.get("tasks")
    if not isinstance(tasks, dict) or not tasks or not all(isinstance(t, dict) for t in tasks.values()):
        return False
    open_tasks = {tid: t for tid, t in tasks.items() if t.get("stage") != "done"}
    if not any(t.get("stage") == "waiting-owner" for t in open_tasks.values()):
        return False
    for t in open_tasks.values():
        deps = t.get("depends_on") if isinstance(t.get("depends_on"), list) else []
        if t.get("stage") == "waiting-owner" or (t.get("stage") == "build" and any(d in open_tasks for d in deps)):
            continue
        return False
    return True


def _task_head(main: Path, tid: str) -> str:
    """HEAD of the task worktree .worktrees/<tid> (feature_git.worktree_path), or "" if absent/broken. Never raises."""
    if not watch_runner.valid_inbox_id(tid):
        return ""
    path = Path(main) / ".worktrees" / tid
    try:
        if not (path / ".git").exists():
            return ""
        res = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=30, stdin=subprocess.DEVNULL)
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def progress_signature(main: Path, state: dict | None) -> str | None:
    """Fingerprint for no-progress detection; `main` is the main checkout.

    Leaves out `claims` (fresh uuid/expiry on every `feature next --resume`) and `posted` (reporter bookkeeping),
    and adds the HEAD of each unfinished task's worktree so commits not yet submitted count as progress."""
    if state is None:
        return None
    body = {k: v for k, v in state.items() if k not in ("claims", "posted")}
    tasks = state.get("tasks") if isinstance(state.get("tasks"), dict) else {}
    heads = {str(tid): _task_head(main, str(tid)) for tid, t in tasks.items()
             if not (isinstance(t, dict) and t.get("stage") == "done")}
    return json.dumps({"state": body, "heads": heads}, sort_keys=True, default=str)


def _find_feature(root: Path, inbox_id: str, feature_id: str) -> dict | None:
    """The local feature this drive is about: by feature id when known, else by inbox id."""
    for f in feature_state.all_features(feature_state.main_root(root)):
        if feature_id and f.get("id") == feature_id:
            return f
        if not feature_id and inbox_id and str(f.get("inbox_id") or "") == inbox_id:
            return f
    return None


def _spent_today(root: Path, today: str) -> float:
    state = watch_state.load(root)
    return float(state["spend_usd"]) if state["date"] == today else 0.0


CHARGE_RETRIES = 3
CHARGE_RETRY_S = 0.5


class SpendUnrecordable(Exception):
    """A paid call's cost could not be recorded and PAUSE could not be written either: run_forever returns 2."""


def _charge(root: Path, write: Callable[[], object], what: str, sleep: Callable[[float], None]) -> str | None:
    """Run one spend write (the reservation before a call, or its reconciliation after): one try plus
    CHARGE_RETRIES retries. None when written.

    If it still fails, writes PAUSE and returns its reason (the caller stops driving: never a call on an
    under-counted budget). If PAUSE cannot be written either, raises SpendUnrecordable."""
    err: Exception | None = None
    for attempt in range(CHARGE_RETRIES + 1):
        try:
            write()
            return None
        except Exception as exc:
            err = exc
            if attempt < CHARGE_RETRIES:
                sleep(CHARGE_RETRY_S)
    reason = _clean_note(f"{what}: {type(err).__name__}: {_safe_str(err)}", MAX_REASON)
    try:
        watch_state.pause(root, reason)
    except Exception as exc:
        print(f"watch-inbox: {reason}; PAUSE could not be written either ({type(exc).__name__}); stopping",
              file=sys.stderr, flush=True)
        raise SpendUnrecordable(reason) from exc
    print(f"watch-inbox: {reason}; paused", file=sys.stderr, flush=True)
    return reason


def _is_paused(root: Path) -> bool:
    try:
        return watch_state.paused(root) is not None
    except Exception:
        return True  # unreadable PAUSE: fail closed


def _post_needs_info(inbox_id: str, note: str, *, agent_mode: bool = False) -> bool:
    """Best effort: a Console error here must never hide the failure accounting. True when posted."""
    if not inbox_id:
        return False
    try:
        console_inbox.update_status(inbox_id, "needs_info", role="manager", note=_clean_note(note, MAX_NOTE), **({"capable": True} if agent_mode else {}))
        return True
    except Exception as exc:
        print(f"watch-inbox: could not post needs_info to {inbox_id} ({type(exc).__name__}: {_safe_str(exc)[:200]})",
              file=sys.stderr, flush=True)
        return False


def _mark_posted(root: Path, feature_id: str, status: str) -> None:
    """Update only the reporter's bookkeeping field `posted` (never status/stage/tasks), so the next successful
    feature_inbox.post_status re-posts in_progress. Never raises."""
    try:
        main = feature_state.main_root(root)
        with feature_state.locked(main):
            fresh = feature_state.load_feature(main, feature_id)
            fresh["posted"] = status
            feature_state.save_feature(main, fresh)
    except Exception as exc:
        print(f"watch-inbox: could not record posted={status} on {feature_id} ({type(exc).__name__})",
              file=sys.stderr, flush=True)


def _post_for_feature(root: Path, feature: dict, inbox_id: str, note: str) -> None:
    if _post_needs_info(str(feature.get("inbox_id") or inbox_id), note, agent_mode=hq.is_agent_state(feature)):
        _mark_posted(root, str(feature["id"]), "needs_info")


def _item_status(inbox_id: str, *, agent_mode: bool = False) -> str:
    """'queued', 'in_progress' or '' (not found among those, or the Console is unreachable)."""
    for status in ("queued", "in_progress"):
        try:
            if console_inbox.get_item(inbox_id, status=status, **({"capable": True} if agent_mode else {})):
                return status
        except Exception as exc:
            print(f"watch-inbox: cannot read inbox item {inbox_id} ({type(exc).__name__}: {_safe_str(exc)[:200]})",
                  file=sys.stderr, flush=True)
            return ""
    return ""


def _report_failure(root: Path, inbox_id: str, feature_id: str, reason: str) -> dict | None:
    """Tell the Console why (spec failure cases a/b/c). Returns the local feature for case (a), else None.
    Changes only the feature's `posted` bookkeeping field; never raises."""
    try:
        feature = _find_feature(root, inbox_id, feature_id)
    except Exception:
        feature = None
    if feature is not None:  # (a) a crashed run leaves the feature "running": the reporter would say in_progress
        _post_for_feature(root, feature, inbox_id, f"stopped: {reason}")
        return feature
    if not inbox_id:
        return None
    agent_mode = load_watch_config(feature_state.main_root(root)).hq_registration_mode == "agent"
    if _item_status(inbox_id, agent_mode=agent_mode) == "in_progress":  # (c) claimed, but no feature was written
        _post_needs_info(inbox_id, PRE_FEATURE_NOTE, agent_mode=agent_mode)
    # (b) still queued (no claim made), or unknown: leave the item alone
    return None


def _fail(root: Path, cfg: WatchConfig, now: Callable[[], float], inbox_id: str, feature_id: str, reason: str,
          emit_fn=None) -> str:
    reason = _clean_note(reason or "claude call failed", MAX_REASON)
    print(f"watch-inbox: run for {inbox_id or feature_id} failed: {reason}", file=sys.stderr, flush=True)
    feature = _report_failure(root, inbox_id, feature_id, reason)
    if feature is not None:  # never resumed again until the owner says so (watch-inbox --resume)
        watch_state.halt(root, str(feature["id"]), reason)
    if watch_state.record_failure(root, reason, now(), COOLDOWN_S, cfg.max_consecutive_failures):
        _safe_emit(emit_fn, root, "watch_paused", reason=reason)
    return "failed"


def _budget_stop(root: Path, inbox_id: str, feature_id: str, spent: float, cap: float, emit_fn=None) -> str:
    """Not a failure. Says why on the item only when a local feature exists (a queued item stays queued)."""
    _safe_emit(emit_fn, root, "watch_budget_stop", spend=spent, cap=cap)
    try:
        feature = _find_feature(root, inbox_id, feature_id)
    except Exception:
        feature = None
    if feature is not None:
        _post_for_feature(root, feature, inbox_id,
                          f"daily budget reached (spent ${spent:.2f} of ${cap:.2f}); resumes tomorrow or raise "
                          "budget.daily_usd_soft_cap")
    return "budget"


PROTECTED_FILES = (".claude/settings.json", ".claude/settings.local.json", "ecosystem.yaml")
PROTECTED_REASON = "protected config changed during run"


def _protected_paths(main: Path) -> list[tuple[str, Path]]:
    return [(rel, Path(main) / rel) for rel in PROTECTED_FILES] + \
        [("~/.claude/settings.json", Path.home() / ".claude" / "settings.json")]


def _protected_digest(main: Path) -> dict:
    """sha256 of each protected file (None when absent), the user's ~/.claude/settings.json included. Never raises."""
    out: dict = {}
    for label, path in _protected_paths(main):
        try:
            out[label] = hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            out[label] = None
        except OSError as exc:
            out[label] = f"unreadable ({type(exc).__name__})"
    return out


def _integrity_problem(main: Path, cfg: WatchConfig, baseline: dict) -> str | None:
    """C2: before every claude call. A protected file that changed since the drive started, or a failing
    self_check (hook removed, disableAllHooks, ...), means the next call could run with weaker guards."""
    current = _protected_digest(main)
    for label, value in current.items():
        if value != baseline.get(label):
            return label
    problems = self_check(main, _claude_bin(), cfg.allowed_tools)
    return f"self-check failed: {problems[0]}" if problems else None


def _protected_stop(root: Path, what: str, emit_fn=None) -> str:
    """Not an ordinary failure: write PAUSE (the owner must look) and stop. PAUSE unwritable -> SpendUnrecordable
    (run_forever returns 2), so nothing is ever launched on top of changed protections."""
    reason = _clean_note(f"{PROTECTED_REASON}: {what}", MAX_REASON)
    try:
        watch_state.pause(root, reason)
    except Exception as exc:
        print(f"watch-inbox: {reason}; PAUSE could not be written ({type(exc).__name__}); stopping",
              file=sys.stderr, flush=True)
        raise SpendUnrecordable(reason) from exc
    print(f"watch-inbox: {reason}; paused, nothing launched", file=sys.stderr, flush=True)
    _safe_emit(emit_fn, root, "watch_paused", reason=reason)
    return "paused"


def drive_feature(root: Path, cfg: WatchConfig, runner: Runner, first_prompt: str, *, now: Callable[[], float],
                  inbox_id: str = "", feature_id: str = "", emit_fn=None,
                  sleep: Callable[[float], None] = time.sleep, baseline: dict | None = None) -> str:
    """Telemetry wrapper around _drive: watch_run_started, then watch_run_finished (even when _drive raises)."""
    _require_tools(cfg)
    tally = {"calls": 0, "cost": 0.0}
    _safe_emit(emit_fn, root, "watch_run_started", inbox_id=inbox_id, feature_id=feature_id)
    status = "error"
    try:
        status = _drive(root, cfg, runner, first_prompt, now=now, inbox_id=inbox_id, feature_id=feature_id,
                        emit_fn=emit_fn, tally=tally, sleep=sleep, baseline=baseline)
        return status
    finally:
        _safe_emit(emit_fn, root, "watch_run_finished", inbox_id=inbox_id, feature_id=feature_id, ok=status in SUCCESS, calls=tally["calls"], cost_usd=tally["cost"], status=status)


def _drive(root: Path, cfg: WatchConfig, runner: Runner, first_prompt: str, *, now: Callable[[], float],
           inbox_id: str, feature_id: str, emit_fn, tally: dict, sleep: Callable[[float], None],
           baseline: dict | None = None) -> str:
    """Run `claude -p` calls for one feature until it stops.
    Returns done|ended|stopped|waiting-ceo|waiting-owner|failed|budget|paused.

    Every failure records exactly one watch_state.record_failure; success accounting is the caller's (make_handler)."""
    _require_tools(cfg)
    root = Path(root)
    main = feature_state.main_root(root)
    deadline = now() + cfg.max_run_hours * 3600
    feature = _find_feature(root, inbox_id, feature_id)
    if waiting_for_owner(feature):
        return "waiting-owner"
    sig, stale, calls, prompt = progress_signature(main, feature), 0, 0, first_prompt
    if baseline is None:  # direct callers only; make_handler passes its once-per-process baseline (N1)
        baseline = _protected_digest(main)
    while True:
        if _is_paused(root):
            return "paused"
        today = _utc_day(now())
        spent = _spent_today(root, today)
        budget = cfg.daily_usd_soft_cap - spent
        if budget <= 0:
            return _budget_stop(root, inbox_id, feature_id, spent, cfg.daily_usd_soft_cap, emit_fn)
        remaining = deadline - now()
        if remaining <= 0:
            return _fail(root, cfg, now, inbox_id, feature_id, f"exceeded max_run_hours ({cfg.max_run_hours} h)", emit_fn)
        changed = _integrity_problem(main, cfg, baseline)
        if changed is not None:
            return _protected_stop(root, changed, emit_fn)
        if cfg.hq_required or (feature is not None and hq.is_agent_state(feature)):
            agent_mode = cfg.hq_registration_mode == "agent"
            try:
                if feature is None:
                    item = console_inbox.get_item(inbox_id, status="queued", **({"capable": True} if agent_mode else {}))
                    identity = hq.registration(item, inbox_id=inbox_id, status="queued", agent_mode=agent_mode)
                    if agent_mode:
                        hq.verify_local(main, identity, phase="start")
                else:
                    hq.verify_state(feature, main, agent_mode=agent_mode)
            except Exception:
                print("watch-inbox: HQ registration not eligible or unavailable; nothing launched", file=sys.stderr)
                return "paused"
        # I2: charge the per-call cap BEFORE launching (in_flight), so an interrupted watcher never leaves a paid
        # call unaccounted; no launch when the reservation cannot be written.
        unreserved = _charge(root, lambda: watch_state.reserve(root, budget, today, now()),
                             f"could not reserve ${budget:.2f} before a call", sleep)
        if unreserved is not None:
            _safe_emit(emit_fn, root, "watch_paused", reason=unreserved)
            return "paused"
        result = runner(prompt, budget, remaining)
        calls += 1
        if result.denied_tools:  # spec: log permission denials (tool names only: arguments may hold secrets)
            print(f"watch-inbox: denied: {', '.join(result.denied_tools)}", file=sys.stderr, flush=True)
        # Ruling 5: an unknown cost is charged as the full per-call cap (conservative, not measured)
        cost = result.cost_usd if result.cost_known else budget
        unrecorded = _charge(root, lambda: watch_state.reconcile_spend(root, budget, cost, today),
                             f"could not record spend of ${cost:.2f}", sleep)
        tally["calls"], tally["cost"] = calls, tally["cost"] + cost
        if unrecorded is not None:  # spend not counted: PAUSE is written, never make another call
            _safe_emit(emit_fn, root, "watch_paused", reason=unrecorded)
            return "paused"
        if not result.ok:
            return _fail(root, cfg, now, inbox_id, feature_id, result.error, emit_fn)
        feature = _find_feature(root, inbox_id, feature_id)
        if feature is None:
            return _fail(root, cfg, now, inbox_id, feature_id, "call finished but no local feature exists for the item", emit_fn)
        feature_id = feature_id or str(feature["id"])
        feature_inbox.post_status(main, feature)
        status = feature.get("status")
        if status in TERMINAL:
            return str(status)
        if waiting_for_owner(feature):
            return "waiting-owner"
        if status != "running":
            return _fail(root, cfg, now, inbox_id, feature_id, f"unexpected feature status {status!r}", emit_fn)
        new_sig = progress_signature(main, feature)
        stale = stale + 1 if new_sig == sig else 0
        sig = new_sig
        if stale >= 2:
            return _fail(root, cfg, now, inbox_id, feature_id, "no progress in two calls in a row", emit_fn)
        if calls >= cfg.max_calls_per_feature:
            return _fail(root, cfg, now, inbox_id, feature_id, f"exceeded {cfg.max_calls_per_feature} calls", emit_fn)
        prompt = watch_runner.RESUME_PROMPT(feature_id)


def make_handler(root: Path, cfg: WatchConfig, runner: Runner | None = None, *,
                 now: Callable[[], float] = time.time, emit_fn=None,
                 sleep: Callable[[float], None] = time.sleep) -> Callable[[Action], None]:
    """The real on_action for run_forever. runner=None means claude_runner(root, cfg).
    Unexpected exceptions propagate (run_forever counts them)."""
    root = Path(root)
    _require_tools(cfg)
    run = runner if runner is not None else claude_runner(root, cfg)
    # N1: ONE baseline per process (make_handler is built once, at start), compared before every call of every
    # drive, so a change made by the last call of one drive is still caught at the first call of the next.
    baseline = _protected_digest(feature_state.main_root(root))

    def finish(status: str) -> None:
        if status in SUCCESS:  # failures were recorded inside drive_feature; budget/paused change nothing
            watch_state.record_success(root)

    def handle(action: Action) -> None:
        if action.kind == "register":
            if not cfg.hq_required or cfg.hq_registration_mode != "agent":
                raise feature_state.StateError("registration handler requires explicit HQ agent mode")
            if _is_paused(root):
                return
            changed = _integrity_problem(feature_state.main_root(root), cfg, baseline)
            if changed is not None:
                _protected_stop(root, changed, emit_fn)
                return
            hq.registration_only(feature_state.main_root(root), action.inbox_id)
            print("watch-inbox: registration-only evidence reported; no engineering call launched", flush=True)
        elif action.kind == "start":
            finish(drive_feature(root, cfg, run, watch_runner.START_PROMPT(action.inbox_id), now=now,
                                 inbox_id=action.inbox_id, emit_fn=emit_fn, sleep=sleep, baseline=baseline))
        elif action.kind == "resume":
            finish(drive_feature(root, cfg, run, watch_runner.RESUME_PROMPT(action.feature_id), now=now,
                                 inbox_id=action.inbox_id, feature_id=action.feature_id, emit_fn=emit_fn,
                                 sleep=sleep, baseline=baseline))
        elif action.kind == "answer":
            import feature_steps
            feature_inbox.sync_replies(feature_state.main_root(root), feature_steps.answer)
        elif action.kind == "invalid":
            console_inbox.update_status(action.inbox_id, "needs_info", role="manager", note=INVALID_NOTE, **({"capable": True} if cfg.hq_registration_mode == "agent" else {}))
        else:
            raise ValueError(f"unknown action {action.kind!r}")

    return handle


# ---------------------------------------------------------------- CLI (Task 9)

EXIT_SELF_CHECK, EXIT_RUNNING, EXIT_CONFIG, EXIT_USAGE = 2, 3, 4, 64
DISABLED_LINE = ("watch.enabled is false: running in dry-run; set watch.enabled: true in ecosystem.yaml "
                 "to run for real")
_STDOUT_GONE = [False]  # set by the dry-run printer when stdout is closed (e.g. `| head -1`)


def _err(msg: str) -> None:
    print(f"watch-inbox: {msg}", file=sys.stderr, flush=True)


def _budget_block_keys(lines: list[str]) -> list[str]:
    """Keys written on the lines inside the top-level `budget:` block (up to the next column-0 line)."""
    keys, inside = [], False
    for line in lines:
        body = line.split("#", 1)[0].rstrip()
        if not body.strip():
            continue
        if not body[0].isspace():
            inside = re.match(r"budget\s*:", body) is not None
            continue
        m = re.match(r"\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", body)
        if inside and m:
            keys.append(m.group(1))
    return keys


def budget_warnings(root: Path) -> list[str]:
    """Budget settings the shared YAML parser ignored silently (the default cap then applies). Never raises.

    Warns for an indented `budget:` when there is no top-level one, and for a key inside the top-level `budget:`
    block that the parser did not read (wrong indentation). An indented `budget:` in another section is fine."""
    try:
        text = (Path(root) / "ecosystem.yaml").read_text(encoding="utf-8")
        parsed = parse_yaml_subset(text).get("budget")
    except Exception:
        return []
    lines = text.splitlines()
    if not any(re.match(r"budget\s*:", line) for line in lines):
        indented = any(re.match(r"[ \t]+budget\s*:", line) for line in lines)
        return ["budget: is indented; it must start at column 0 or its values are ignored"] if indented else []
    read = parsed if isinstance(parsed, dict) else {}
    out: list[str] = []
    for key in _budget_block_keys(lines):
        w = f"budget.{key} was not read (indent it exactly 2 spaces under budget:); the default applies"
        if key not in read and w not in out:
            out.append(w)
    return out


MAX_RISK_WARNING = "watch.max_risk is not enforced in v1 (Medium/High work always stops at the owner gate)"


def _sets_max_risk(root: Path) -> bool:
    try:
        w = parse_yaml_subset((Path(root) / "ecosystem.yaml").read_text(encoding="utf-8")).get("watch")
        return isinstance(w, dict) and "max_risk" in w
    except Exception:
        return False


def _load_cfg(root: Path) -> WatchConfig:
    """Raises ConfigError (or OSError/UnicodeDecodeError) for a bad ecosystem.yaml; warns about ignored budget keys
    and the unenforced watch.max_risk."""
    cfg = load_watch_config(root)
    for w in budget_warnings(root) + ([MAX_RISK_WARNING] if _sets_max_risk(root) else []):
        print(f"warning: {w}", file=sys.stderr, flush=True)
    return cfg


def cmd_status(root: Path) -> int:
    """Read-only: never takes the lock, never writes. 4 on a corrupt state file or a bad ecosystem.yaml."""
    rc, cap, enabled = 0, "unknown", "unknown"
    try:
        cfg = _load_cfg(root)
        cap, enabled = f"${cfg.daily_usd_soft_cap:.2f}", str(cfg.enabled).lower()
    except (ConfigError, OSError, UnicodeDecodeError) as exc:
        rc = EXIT_CONFIG
        print(f"config error: {exc}")
    print(f"enabled: {enabled}")
    try:
        reason = watch_state.paused(root)
    except Exception as exc:  # unreadable PAUSE counts as paused (fail closed), as in next_action
        reason = f"cannot read PAUSE file ({exc})"
    print(f"paused: {reason}" if reason is not None else "not paused")
    try:
        st = watch_state.load(root)
    except watch_state.StateCorrupt as exc:
        print(f"state corrupt: {exc}")
        return EXIT_CONFIG
    t = time.time()
    spend = st["spend_usd"] if st["date"] == _utc_day(t) else 0.0
    print(f"spend today (UTC): ${spend:.2f} of {cap}")
    print(f"consecutive failures: {st['consecutive_failures']}")
    until = st["cooldown_until"]
    if not math.isfinite(until):
        print("cooling down until n/a")
    elif until > t:
        print(f"cooling down until {datetime.fromtimestamp(until, timezone.utc).isoformat(timespec='seconds')}")
    if st["last_error"]:
        print(f"last error: {st['last_error']}")
    print("halted features:" + ("" if st["halted"] else " none"))
    for fid, why in sorted(st["halted"].items()):
        print(f"  {fid}: {why}")
    return rc


def cmd_resume(root: Path) -> int:
    """Owner command (Ruling 12): clear PAUSE, the failure counter, cooldown and every halted feature.

    Everything is cleared under ONE hold of the state lock (StateBusy after its timeout -> exit 4).
    Never resets the spend counter; a corrupt state file is left alone (StateCorrupt -> exit 4)."""
    with watch_state.state_lock(root):
        st = watch_state.load(root)
        pause = watch_state.agentkit_dir(root) / watch_state.PAUSE_NAME
        reason = watch_state.paused(root) if (pause.exists() or pause.is_symlink()) else None
        cleared = []
        if reason is not None:
            cleared.append(f"cleared PAUSE ({reason})")
        if st["consecutive_failures"]:
            cleared.append(f"cleared {st['consecutive_failures']} consecutive failures")
        if st["cooldown_until"] > time.time() or not math.isfinite(st["cooldown_until"]):
            cleared.append("cleared cooldown")
        cleared += [f"cleared halt on {fid} ({why})" for fid, why in sorted(st["halted"].items())]
        st.update(consecutive_failures=0, cooldown_until=0.0, last_error="", halted={})
        watch_state.save(root, st)
        if reason is not None:  # last: if removing PAUSE fails, the watcher stays paused (fail closed)
            pause.unlink()
    for line in cleared or ["nothing to clear"]:
        print(line)
    return 0


def _answerable(root: Path, first: str) -> list[str]:
    """Every waiting-ceo feature with a CEO reply (dry-run only; reads the Console). Falls back to `first`."""
    try:
        ids = [str(f["id"]) for f in feature_state.all_features(feature_state.main_root(root))
               if f.get("status") == "waiting-ceo" and feature_inbox.pull_reply(f)]
    except Exception:
        ids = []
    return ids or [first]


def _dry_line(root: Path, a: Action) -> str:
    if a.kind == "start":
        return f"would start feature for {a.inbox_id}"
    if a.kind == "resume":
        return f"would resume {a.feature_id}"
    if a.kind == "answer":
        return "\n".join(f"would answer {fid}" for fid in _answerable(root, a.feature_id))
    return f"would mark {a.inbox_id} needs_info ({a.reason})"


def _dry_run_printer(root: Path) -> Callable[[Action], None]:
    """on_action for dry-run: prints what a live run would do; never posts, never launches claude.
    A closed stdout stops the loop cleanly (raises _Stop, so run_forever returns 0 and records no failure)."""
    last = [""]

    def show(a: Action) -> None:
        line = _dry_line(root, a)
        if line == last[0]:
            return
        last[0] = line
        try:
            print(line, flush=True)
        except OSError:
            _STDOUT_GONE[0] = True
            raise _Stop() from None

    return show


def _silence_stdout() -> None:
    """After a broken pipe: point fd 1 at /dev/null so the interpreter's exit flush cannot complain."""
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except Exception:
        pass


def _no_emit(*_a, **_k) -> None:
    pass


def _on_signal(signum: int, _frame) -> None:
    """SIGTERM/SIGHUP (launchd/systemd stop, closed terminal): kill claude's process group, keep the reservation
    charged (in_flight stays, so the next start counts the call as a failure) and stop."""
    watch_runner.kill_active()
    raise _Signalled(signum)


def _install_signal_handlers() -> dict:
    return {sig: signal.signal(sig, _on_signal) for sig in (signal.SIGTERM, signal.SIGHUP)}


def _recover_in_flight(root: Path, cfg: WatchConfig) -> None:
    """Live start, lock held: a call left in flight by an unclean exit is one failure (cooldown, maybe PAUSE)."""
    old = watch_state.recover_in_flight(root, time.time(), COOLDOWN_S, cfg.max_consecutive_failures)
    if old is not None:
        print(f"watch-inbox: previous run was interrupted during a claude call (reservation of "
              f"${old['reserved_usd']:.2f} stays charged); counted as a failure, cooling down", flush=True)


def cmd_watch(root: Path, cfg: WatchConfig, once: bool, dry_run: bool) -> int:
    """Live only with watch.enabled and no --dry-run: self-check (2) -> lock (3) -> loop. Dry-run takes no lock."""
    if dry_run or not cfg.enabled:
        if not dry_run:
            print(DISABLED_LINE, flush=True)
        for p in self_check(root, _claude_bin(), cfg.allowed_tools):
            print(f"warning: a live run would refuse to start: {p}", file=sys.stderr, flush=True)
        return run_forever(root, cfg, once=once, on_action=_dry_run_printer(root), emit_fn=_no_emit)
    problems = self_check(root, _claude_bin(), cfg.allowed_tools)
    if problems:
        _err("self-check failed; not starting:")
        for p in problems:
            print(f"  - {p}", file=sys.stderr, flush=True)
        return EXIT_SELF_CHECK
    fd = watch_state.acquire_lock(root)  # AlreadyRunning -> 3, before any Console call
    old_handlers: dict = {}
    try:
        _recover_in_flight(root, cfg)
        old_handlers = _install_signal_handlers()
        rc = run_forever(root, cfg, once=once, on_action=make_handler(root, cfg, claude_runner(root, cfg)))
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        os.close(fd)
    if rc == 2:  # run_forever: a failure could not be recorded; state is the problem, not the self-check
        _err("stopped: a failure or a spend could not be recorded in .agentkit/watch-state.json")
        return EXIT_CONFIG
    return rc


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # usage errors exit 64, never 2 (2 means "self-check failed")
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr, flush=True)
        raise SystemExit(EXIT_USAGE)


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="watch-inbox", description="Run queued Console inbox items with claude -p.")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="print pause, spend, failures and halted features")
    mode.add_argument("--resume", action="store_true",
                      help="owner: clear PAUSE, the failure counter, cooldown and halted features")
    p.add_argument("--once", action="store_true", help="one poll, then exit")
    p.add_argument("--dry-run", action="store_true", help="print what would run; spend nothing")
    return p


def main(argv: list[str] | None = None) -> int:
    _STDOUT_GONE[0] = False
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.resume and (args.once or args.dry_run):
        parser.error("--resume cannot be combined with --once or --dry-run")
    try:
        root = feature_state.main_root(Path.cwd())
        if args.resume:
            return cmd_resume(root)
        if args.status:
            return cmd_status(root)
        rc = cmd_watch(root, _load_cfg(root), args.once, args.dry_run)
        if _STDOUT_GONE[0]:
            _silence_stdout()
        return rc
    except KeyboardInterrupt:
        return 0
    except _Signalled as sig:
        _err(f"stopped by signal {sig.signum}; claude was killed, its reserved cost stays charged")
        return 128 + sig.signum
    except BrokenPipeError:  # stdout closed by the reader (e.g. `| head -1`): nothing ran unrecorded
        _silence_stdout()
        return 0
    except watch_state.AlreadyRunning as exc:
        _err(str(exc))
        return EXIT_RUNNING
    except watch_state.StateBusy as exc:
        _err(f"{exc}; another watch-inbox process is writing it, try again")
        return EXIT_CONFIG
    except watch_state.StateCorrupt as exc:
        _err(f"state corrupt: {exc}")
        return EXIT_CONFIG
    except feature_state.StateError as exc:
        _err(f"{exc}: run watch-inbox from inside the project's git checkout")
        return EXIT_CONFIG
    except (ConfigError, OSError, UnicodeDecodeError) as exc:
        _err(f"config error: {exc}")
        return EXIT_CONFIG


if __name__ == "__main__":
    sys.exit(main())
