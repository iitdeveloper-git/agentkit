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
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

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


def _has_guard_hook(root: Path) -> bool:
    try:
        data = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
        entries = data["hooks"]["PreToolUse"]
        return any("guard-check" in str(h.get("command", "")) for e in entries for h in e.get("hooks", []))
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
    if not (root / "scripts" / "agents" / "feature").exists():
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
    if running:
        return Action("resume", inbox_id=str(running[0].get("inbox_id", "")), feature_id=str(running[0]["id"]))
    queued = sorted(console_inbox.list_inbox("queued"), key=lambda i: str(i.get("created_at") or ""))
    if queued:
        iid = str(queued[0].get("inbox_id") or "")
        if not watch_runner.valid_inbox_id(iid):
            return Action("invalid", inbox_id=iid, reason="inbox id has unsafe characters; not starting it")
        return Action("start", inbox_id=iid)
    return Action("idle")
