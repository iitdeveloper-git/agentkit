#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Watch-inbox poller: config section (stdlib only, fails closed on any malformed value)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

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
