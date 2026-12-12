# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Report a feature's progress to the Console inbox item it came from. Best effort: never blocks the engine."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import console_inbox
import feature_state as fs
from telemetry_outbox import redact

MAX_NOTE = 500
DONE_NOTE = "All tasks are merged to the integration branch. Releasing to production still needs your approval."


def desired(state: dict) -> tuple[str, str, str] | None:
    """(inbox status, role, note) for the feature's current status, or None when there is nothing to say."""
    status, note = state.get("status"), str(state.get("note") or "")
    if status == "running":
        return "in_progress", "manager", ""
    if status == "waiting-ceo":
        return "needs_info", "product-manager", note
    if status == "ended":
        return "rejected", "product-manager", note
    if status == "stopped":  # the Console has no failed state; the owner has to act
        return "needs_info", "manager", f"stopped: {note}"
    if status == "done":
        return "done", "manager", DONE_NOTE
    return None


def configured() -> bool:
    return bool(os.environ.get("AGENTKIT_CONSOLE_URL", "").strip() and os.environ.get("AGENTKIT_INGEST_TOKEN", "").strip())


def post_status(root: Path, state: dict) -> bool:
    """Post the feature's status if it changed since the last successful post. True when nothing is left to do."""
    if not state.get("inbox_id"):
        return True
    want = desired(state)
    if want is None or want[0] == state.get("posted"):
        return True
    if not configured():
        return False  # no Console here: say nothing, the post waits for one
    status, role, note = want
    try:
        console_inbox.update_status(state["inbox_id"], status, role=role, note=redact(note)[:MAX_NOTE])
        with fs.locked(root):
            fresh = fs.load_feature(root, state["id"])
            fresh["posted"] = status
            fs.save_feature(root, fresh)
    except Exception as exc:
        print(f"warning: could not report {state['id']} to the Console inbox ({exc}); will retry", file=sys.stderr)
        return False
    return True


def sync_all(root: Path) -> None:
    for state in fs.all_features(root):
        post_status(root, state)
