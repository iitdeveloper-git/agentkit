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
import feature_hq as hq
from feature_config import parse_yaml_subset, read_hq_required, read_hq_registration_mode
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
    return console_inbox.is_configured()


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
        config = root / "ecosystem.yaml"
        if not config.exists() and hq.is_agent_state(state):
            raise fs.StateError("HQ policy missing; stop agent-mode reporting")
        if config.exists():
            data = parse_yaml_subset(config.read_text(encoding="utf-8"))
            if read_hq_required(data) or hq.is_agent_state(state):
                hq.verify_state(state, root, agent_mode=read_hq_registration_mode(data) == "agent")
        console_inbox.update_status(state["inbox_id"], status, role=role, note=redact(note)[:MAX_NOTE],
                                   **({"capable": True} if hq.is_agent_state(state) else {}))
        with fs.locked(root):
            fresh = fs.load_feature(root, state["id"])
            fresh["posted"] = status
            fs.save_feature(root, fresh)
    except Exception as exc:
        print(f"warning: could not report {state['id']} to the Console inbox ({exc}); will retry", file=sys.stderr)
        return False
    return True


def pull_reply(state: dict) -> str | None:
    """Return a new CEO reply from the Console inbox if this waiting-ceo feature was answered in the UI."""
    if state.get("status") != "waiting-ceo" or not state.get("inbox_id") or not configured():
        return None
    item = console_inbox.get_item(str(state["inbox_id"]), status="in_progress",
                                  **({"capable": True} if hq.is_agent_state(state) else {}))
    if not item:
        return None
    note = str(item.get("status_note") or "").strip()
    prefix = "CEO reply:"
    if not note.startswith(prefix):
        return None
    reply = note[len(prefix) :].strip()
    if not reply or reply == state.get("last_console_reply"):
        return None
    return reply


def sync_replies(root: Path, answer_fn) -> int:
    """Pull any new CEO replies from the Console inbox and apply them to waiting-ceo features."""
    if not configured():
        return 0
    waiting = [s for s in fs.all_features(root) if s.get("status") == "waiting-ceo" and s.get("inbox_id")]
    if not waiting:
        return 0
    applied = 0
    for state in waiting:
        try:
            reply = pull_reply(state)
        except Exception as exc:
            print(f"warning: could not check Console reply for {state['id']} ({exc})", file=sys.stderr)
            continue
        if not reply:
            continue
        answer_fn(root, state["id"], reply)
        with fs.locked(root):
            fresh = fs.load_feature(root, state["id"])
            fresh["last_console_reply"] = reply
            fresh["posted"] = "in_progress"
            fs.save_feature(root, fresh)
        applied += 1
    return applied


def sync_all(root: Path) -> None:
    for state in fs.all_features(root):
        post_status(root, state)
