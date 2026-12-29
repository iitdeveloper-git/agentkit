# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Feature state files, locking and main-checkout resolution."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt


class StateError(Exception):
    pass


def main_root(start: Path) -> Path:
    """The main checkout, even when called from a task worktree."""
    res = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise StateError("not inside a git repository")
    return Path(res.stdout.strip()).parent


def exclude_from_git(root: Path, pattern: str) -> None:
    """Keep engine folders out of `git status` without touching tracked files."""
    exclude = root / ".git" / "info" / "exclude"
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if pattern not in text.splitlines():
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(text + ("" if not text or text.endswith("\n") else "\n") + pattern + "\n", encoding="utf-8")


def state_dir(root: Path) -> Path:
    path = root / ".agentkit" / "features"
    if not path.is_dir():
        exclude_from_git(root, ".agentkit/")
        path.mkdir(parents=True, exist_ok=True)
    return path


def _try_lock(fd: int) -> bool:
    try:
        if fcntl:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:  # Windows
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


@contextlib.contextmanager
def locked(root: Path, name: str = "state", wait: float = 30.0) -> Iterator[None]:
    """An operating-system lock: it is freed even if the holder is killed."""
    lock = state_dir(root) / f".{name}.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    try:
        deadline = time.monotonic() + wait
        while not _try_lock(fd):
            if time.monotonic() > deadline:
                raise StateError(f"another feature command holds the {name} lock ({lock})")
            time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def load_feature(root: Path, fid: str) -> dict:
    path = state_dir(root) / f"{fid}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise StateError(f"unknown feature {fid}") from None
    except (OSError, ValueError) as exc:
        raise StateError(f"cannot read state of {fid} ({path}): {exc}") from exc
    if not isinstance(data, dict) or data.get("id") != fid:
        raise StateError(f"state of {fid} is not valid ({path})")
    return data


def all_features(root: Path) -> list[dict]:
    return [load_feature(root, p.stem) for p in sorted(state_dir(root).glob("FEAT-*.json"))]


def save_feature(root: Path, state: dict) -> None:
    path = state_dir(root) / f"{state['id']}.json"
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_feature(root: Path, request: str, inbox_id: str = "", hq_registration: dict | None = None) -> str:
    with locked(root):
        if hq_registration is not None:
            if not inbox_id:
                raise StateError("HQ registration requires a Console inbox item")
            for existing in all_features(root):
                previous = existing.get("hq_registration")
                if existing.get("inbox_id") == inbox_id or (
                    isinstance(previous, dict) and (
                        previous.get("jira_key") == hq_registration["jira_key"] or
                        previous.get("task_id") == hq_registration["task_id"]
                    )
                ):
                    raise StateError("HQ registration already has a local feature; reconcile instead of duplicating it")
        numbers = [int(p.stem.split("-")[1]) for p in state_dir(root).glob("FEAT-*.json")]
        fid = f"FEAT-{max(numbers, default=0) + 1:03d}"
        save_feature(root, {
            "id": fid, "request": request, "created": now(), "status": "running", "stage": "intake",
            "results": {}, "claims": {}, "questions": [], "answers": [], "tasks": {}, "note": "",
            **({"inbox_id": inbox_id, "posted": "in_progress"} if inbox_id else {}),
            **({"hq_registration": hq_registration} if hq_registration is not None else {}),
        })
    return fid
