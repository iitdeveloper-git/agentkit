#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""State for watch-inbox: daily spend, consecutive failures, cooldown and the PAUSE kill switch.

`root` is always the MAIN checkout (resolve it with feature_state.main_root); `.agentkit/` lives there.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

STATE_NAME = "watch-state.json"
PAUSE_NAME = "PAUSE"
EMPTY_REASON = "paused (no reason given)"


class StateCorrupt(Exception):
    """watch-state.json exists but cannot be parsed. Fail closed: never reset the spend counter."""


def agentkit_dir(root: Path) -> Path:
    return Path(root) / ".agentkit"


def _default() -> dict:
    return {"date": "", "spend_usd": 0.0, "consecutive_failures": 0, "cooldown_until": 0.0, "last_error": ""}


def load(root: Path) -> dict:
    path = agentkit_dir(root) / STATE_NAME
    if not path.exists():
        return _default()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state is not an object")
        state = _default()
        state["date"] = str(data.get("date", ""))
        state["spend_usd"] = float(data.get("spend_usd", 0.0))
        if not math.isfinite(state["spend_usd"]) or state["spend_usd"] < 0:
            raise ValueError("spend_usd must be finite and non-negative")
        state["consecutive_failures"] = int(data.get("consecutive_failures", 0))
        state["cooldown_until"] = float(data.get("cooldown_until", 0.0))
        state["last_error"] = str(data.get("last_error", ""))
        return state
    except (ValueError, TypeError, OSError, UnicodeDecodeError) as exc:
        raise StateCorrupt(f"{path}: {exc}") from exc


def _atomic_write(root: Path, name: str, text: str) -> None:
    d = agentkit_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=name + ".", suffix=".tmp", dir=str(d))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, d / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save(root: Path, state: dict) -> None:
    _atomic_write(root, STATE_NAME, json.dumps(state, indent=2, sort_keys=True) + "\n")


def add_spend(root: Path, usd: float, today: str) -> float:
    usd = float(usd)
    if not math.isfinite(usd) or usd < 0:
        raise ValueError("usd must be finite and non-negative")
    state = load(root)
    if state["date"] != today:
        state["date"] = today
        state["spend_usd"] = 0.0
    state["spend_usd"] = float(state["spend_usd"]) + float(usd)
    save(root, state)
    return state["spend_usd"]


def record_failure(root: Path, reason: str, now: float, cooldown_s: int, limit: int) -> bool:
    state = load(root)
    state["consecutive_failures"] += 1
    state["cooldown_until"] = float(now) + cooldown_s
    state["last_error"] = reason
    save(root, state)
    if state["consecutive_failures"] >= limit:
        _atomic_write(root, PAUSE_NAME, (reason.strip() or EMPTY_REASON) + "\n")
        return True
    return False


def record_success(root: Path) -> None:
    state = load(root)
    state["consecutive_failures"] = 0
    state["cooldown_until"] = 0.0
    state["last_error"] = ""
    save(root, state)


def paused(root: Path) -> str | None:
    path = agentkit_dir(root) / PAUSE_NAME
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8", errors="replace").strip() or EMPTY_REASON
