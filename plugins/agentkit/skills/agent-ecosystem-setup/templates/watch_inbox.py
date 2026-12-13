#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Watch-inbox poller: config section (stdlib only, fails closed on any malformed value)."""

from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import console_inbox
import feature_inbox
import feature_state
import watch_runner
import watch_state
from feature_config import ConfigError, parse_yaml_subset

RISKS = ("Low", "Medium", "High")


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
    return tuple(v)


def load_watch_config(root: Path) -> WatchConfig:
    path = root / "ecosystem.yaml"
    if not path.exists():
        return WatchConfig()
    data = parse_yaml_subset(path.read_text(encoding="utf-8"))
    w, b, d = _block(data, "watch"), _block(data, "budget"), WatchConfig()
    risk = w.get("max_risk", d.max_risk)
    if risk not in RISKS:
        raise ConfigError(f"watch.max_risk must be one of {RISKS}, got {risk!r}")
    return WatchConfig(
        enabled=_bool("enabled", w["enabled"]) if "enabled" in w else d.enabled,
        poll_seconds=_int("watch.poll_seconds", w["poll_seconds"], 5) if "poll_seconds" in w else d.poll_seconds,
        max_risk=risk,
        max_consecutive_failures=_int("watch.max_consecutive_failures", w["max_consecutive_failures"], 1) if "max_consecutive_failures" in w else d.max_consecutive_failures,
        max_calls_per_feature=_int("watch.max_calls_per_feature", w["max_calls_per_feature"], 1) if "max_calls_per_feature" in w else d.max_calls_per_feature,
        allowed_tools=_tools(w["allowed_tools"]) if "allowed_tools" in w else d.allowed_tools,
        daily_usd_soft_cap=_number("budget.daily_usd_soft_cap", b["daily_usd_soft_cap"]) if "daily_usd_soft_cap" in b else d.daily_usd_soft_cap,
        max_run_hours=_number("budget.max_run_hours_per_night", b["max_run_hours_per_night"]) if "max_run_hours_per_night" in b else d.max_run_hours,
    )


def _covers_bash(matcher: object) -> bool:
    if matcher is None or matcher in ("", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    try:
        return re.search(matcher, "Bash") is not None
    except re.error:
        return False


def _has_guard_hook(root: Path) -> bool:
    try:
        data = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        for entry in data["hooks"]["PreToolUse"]:
            if not isinstance(entry, dict) or not _covers_bash(entry.get("matcher")):
                continue
            for h in entry.get("hooks", []):
                if isinstance(h, dict) and isinstance(h.get("command"), str) and "guard-check" in h["command"]:
                    return True
        return False
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def self_check(root: Path, claude_bin: str) -> list[str]:
    """Startup problems that make unattended runs unsafe. Empty list = ok."""
    root = Path(root)
    problems = []
    if not _has_guard_hook(root):
        problems.append(".claude/settings.json must register a PreToolUse hook running guard-check")
    if not (shutil.which(claude_bin) or (Path(claude_bin).is_file() and os.access(claude_bin, os.X_OK))):
        problems.append(f"claude binary not found or not executable: {claude_bin}")
    if not (root / "scripts" / "agents" / "feature").is_file():
        problems.append("scripts/agents/feature is missing")
    return problems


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
    features = feature_state.all_features(feature_state.main_root(root))
    for f in features:
        if f.get("status") == "waiting-ceo" and feature_inbox.pull_reply(f):
            return Action("answer", feature_id=str(f["id"]))
    running = [f for f in features if f.get("status") == "running"]
    owned = [f for f in running if f.get("inbox_id")]
    if owned:
        return Action("resume", inbox_id=str(owned[0]["inbox_id"]), feature_id=str(owned[0]["id"]))
    if running:
        return Action("idle", reason=f"interactive feature {running[0]['id']} is running")
    by_inbox = {str(f["inbox_id"]): f for f in features if f.get("inbox_id")}
    items = [i for i in console_inbox.list_inbox("queued") if isinstance(i, dict)]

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
        if not watch_runner.valid_inbox_id(iid):
            return Action("invalid", inbox_id=iid, reason="inbox id has unsafe characters; not starting it")
        return Action("start", inbox_id=iid)
    return Action("idle", reason=skipped)


class _Stop(BaseException):
    """Private: lets tests end a non-once loop cleanly (raised from the injected sleep)."""


_ACT = ("start", "resume", "answer", "invalid")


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


def _default_on_action(action: Action) -> None:
    print(f"watch-inbox: would {action.kind} {action.inbox_id or action.feature_id}", flush=True)


def run_forever(root: Path, cfg: WatchConfig, *, once: bool = False, sleep=time.sleep, now=time.time,
                on_action: Callable[[Action], None] = _default_on_action) -> int:
    """Poll loop. Console/state errors back off and retry; never raises. Returns only for `once` or Ctrl-C.

    on_action exceptions also call watch_state.record_failure (3 in a row trip PAUSE); a failure that cannot be
    recorded (corrupt state, OSError, anything) stops the loop with 2. A normal on_action return does not touch the failure counter (the handler owns it).
    `once=True` runs one iteration and returns 1 if it errored, else 0."""
    root = Path(root)
    attempt = 0
    last: tuple | None = None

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
                if action.kind in _ACT:
                    last = None
                    try:
                        on_action(action)
                        attempt = 0  # NOTE: no record_success here; the handler owns success/failure accounting
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except Exception as exc:
                        error = True
                        attempt += 1
                        try:
                            reason = f"on_action {action.kind} raised {type(exc).__name__}: {_safe_str(exc)}"[:300]
                            print(f"watch-inbox: {reason}; retry {attempt}", file=sys.stderr, flush=True)
                            watch_state.record_failure(root, reason, now(), 300, cfg.max_consecutive_failures)
                        except (KeyboardInterrupt, SystemExit):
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
