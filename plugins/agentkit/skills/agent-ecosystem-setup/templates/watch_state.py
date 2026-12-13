#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""State for watch-inbox: daily spend, consecutive failures, cooldown and the PAUSE kill switch.

`root` is always the MAIN checkout (resolve it with feature_state.main_root); `.agentkit/` lives there.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import tempfile
import time
from pathlib import Path

STATE_NAME = "watch-state.json"
PAUSE_NAME = "PAUSE"
STATE_LOCK_NAME = "watch-state.lock"
STATE_LOCK_TIMEOUT_S = 5.0
EMPTY_REASON = "paused (no reason given)"


class StateCorrupt(Exception):
    """watch-state.json exists but cannot be parsed. Fail closed: never reset the spend counter."""


class StateBusy(StateCorrupt):
    """The state lock stayed held past the timeout. A subclass of StateCorrupt so every caller fails closed."""


class AlreadyRunning(Exception):
    """Another watch-inbox process holds the single-instance lock."""


def acquire_lock(root: Path) -> int:
    """Take the single-instance lock on the MAIN checkout's .agentkit/ and return the open fd.

    `root` may be any path inside the repo (worktrees resolve to the main checkout). The caller keeps the
    fd for the process lifetime; the OS frees the lock when it is closed or the process dies. The fd is
    non-inheritable so `claude -p` children never hold the lock.
    """
    import feature_state

    d = agentkit_dir(feature_state.main_root(Path(root)))
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / "watch-inbox.lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        os.set_inheritable(fd, False)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise AlreadyRunning("watch-inbox is already running (lock .agentkit/watch-inbox.lock)") from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def agentkit_dir(root: Path) -> Path:
    return Path(root) / ".agentkit"


@contextlib.contextmanager
def state_lock(root: Path, timeout: float = STATE_LOCK_TIMEOUT_S):
    """Short-lived exclusive lock around one load-modify-save of watch-state.json (and PAUSE).

    Lives next to the file it guards (agentkit_dir(root), the same `root` load/save use; callers pass the main
    checkout). Separate from the single-instance lock. Not re-entrant: never nest it, and never hold it across a
    claude or network call. Raises StateBusy after `timeout` seconds."""
    d = agentkit_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / STATE_LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        os.set_inheritable(fd, False)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise StateBusy(f"{d / STATE_NAME} is busy (lock {STATE_LOCK_NAME} held for over {timeout:g} s)") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)  # closing releases the flock


def _default() -> dict:
    return {"date": "", "spend_usd": 0.0, "consecutive_failures": 0, "cooldown_until": 0.0, "last_error": "",
            "halted": {}, "in_flight": None}


def _finite_nonneg(v: object, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{name} must be a number")
    f = float(v)
    if not math.isfinite(f) or f < 0:
        raise ValueError(f"{name} must be finite and non-negative")
    return f


def _in_flight(v: object) -> dict | None:
    """None, or {"reserved_usd": >=0, "since": >=0} for a claude call that was launched and not yet reconciled."""
    if v is None:
        return None
    if not isinstance(v, dict) or "reserved_usd" not in v or "since" not in v:
        raise ValueError("in_flight must be null or an object with reserved_usd and since")
    return {"reserved_usd": _finite_nonneg(v["reserved_usd"], "in_flight.reserved_usd"),
            "since": _finite_nonneg(v["since"], "in_flight.since")}


def _halted(v: object) -> dict:
    """feature id -> reason. Anything but a dict of str -> str is corrupt (fail closed)."""
    if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(r, str) for k, r in v.items()):
        raise ValueError("halted must be an object of feature id -> reason")
    return dict(v)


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
        if state["consecutive_failures"] < 0:
            raise ValueError("consecutive_failures must be >= 0")
        state["cooldown_until"] = float(data.get("cooldown_until", 0.0))
        state["last_error"] = str(data.get("last_error", ""))
        state["halted"] = _halted(data.get("halted", {}))
        state["in_flight"] = _in_flight(data.get("in_flight"))
        return state
    except (ValueError, TypeError, OSError, UnicodeDecodeError, OverflowError) as exc:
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
    with state_lock(root):
        state = load(root)
        if state["date"] != today:
            state["date"] = today
            state["spend_usd"] = 0.0
        state["spend_usd"] = float(state["spend_usd"]) + float(usd)
        save(root, state)
    return state["spend_usd"]


def reserve(root: Path, usd: float, today: str, now: float) -> None:
    """Before a claude call: charge the per-call cap to today's spend and record the call as in flight, in one
    write. Raises on any failure; the caller must then not launch (fail closed)."""
    usd = _finite_nonneg(usd, "usd")
    with state_lock(root):
        state = load(root)
        if state["date"] != today:
            state["date"] = today
            state["spend_usd"] = 0.0
        state["spend_usd"] = float(state["spend_usd"]) + usd
        state["in_flight"] = {"reserved_usd": usd, "since": float(now)}
        save(root, state)


def reconcile_spend(root: Path, reserved: float, actual: float, today: str) -> float:
    """After the call: replace the reservation by the real cost (the caller passes the cap when the cost is
    unknown) and clear in_flight. Returns today's spend."""
    reserved, actual = _finite_nonneg(reserved, "reserved"), _finite_nonneg(actual, "actual")
    with state_lock(root):
        state = load(root)
        if state["in_flight"] is None:  # already reconciled (e.g. a retry after a write that did land): no-op
            return float(state["spend_usd"]) if state["date"] == today else 0.0
        if state["date"] == today:
            state["spend_usd"] = max(0.0, float(state["spend_usd"]) - reserved + actual)
        else:  # the day rolled over since the reservation: never under-count, add only an overshoot
            state["date"] = today
            state["spend_usd"] = max(0.0, actual - reserved)
        state["in_flight"] = None
        save(root, state)
    return state["spend_usd"]


def _fail_locked(root: Path, state: dict, reason: str, now: float, cooldown_s: int, limit: int) -> bool:
    """Caller holds the state lock and has loaded `state`."""
    state["consecutive_failures"] += 1
    state["cooldown_until"] = float(now) + cooldown_s
    state["last_error"] = reason
    save(root, state)
    if state["consecutive_failures"] >= limit:
        _atomic_write(root, PAUSE_NAME, (reason.strip() or EMPTY_REASON) + "\n")
        return True
    return False


def record_failure(root: Path, reason: str, now: float, cooldown_s: int, limit: int) -> bool:
    with state_lock(root):
        return _fail_locked(root, load(root), reason, now, cooldown_s, limit)


def recover_in_flight(root: Path, now: float, cooldown_s: int, limit: int) -> dict | None:
    """At live startup (single-instance lock held): a call left in flight by an unclean exit counts as one failure
    (cooldown applies, may trip PAUSE); in_flight is cleared and its reservation stays charged. Returns the old
    in_flight, or None when there was none."""
    with state_lock(root):
        state = load(root)
        old = state["in_flight"]
        if old is None:
            return None
        state["in_flight"] = None
        reason = (f"previous run was interrupted during a claude call; its reservation of "
                  f"${old['reserved_usd']:.2f} stays charged")
        _fail_locked(root, state, reason, now, cooldown_s, limit)
    return old


def pause(root: Path, reason: str) -> None:
    """Write the PAUSE kill switch (under the state lock, so a concurrent --resume cannot unlink it unseen)."""
    with state_lock(root):
        _atomic_write(root, PAUSE_NAME, (reason.strip() or EMPTY_REASON) + "\n")


def record_success(root: Path) -> None:
    with state_lock(root):
        state = load(root)
        state["consecutive_failures"] = 0
        state["cooldown_until"] = 0.0
        state["last_error"] = ""
        save(root, state)


def halt(root: Path, feature_id: str, reason: str) -> None:
    """The watcher stops driving this feature until the owner resumes it (unhalt_all)."""
    with state_lock(root):
        state = load(root)
        state["halted"][str(feature_id)] = str(reason)
        save(root, state)


def unhalt_all(root: Path) -> None:
    with state_lock(root):
        state = load(root)
        state["halted"] = {}
        save(root, state)


def paused(root: Path) -> str | None:
    path = agentkit_dir(root) / PAUSE_NAME
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8", errors="replace").strip() or EMPTY_REASON
