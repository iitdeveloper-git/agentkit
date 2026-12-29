# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Opt-in registration gate. Only authenticated, fresh Console records authorize HQ work."""

from __future__ import annotations

import re

import console_inbox
from feature_state import StateError

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_JIRA = re.compile(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*\Z")


def _identifier(value: object, label: str, jira: bool = False) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise StateError(f"HQ registration has invalid {label}")
    value = str(value)
    if not (_JIRA if jira else _ID).fullmatch(value):
        raise StateError(f"HQ registration has invalid {label}")
    return value


def registration(item: object, *, inbox_id: str, status: str,
                 expected: dict | None = None) -> dict:
    """Validate a server response and return only an opaque registration identity.

    Never trust a caller-supplied ID or local state as proof of eligibility. The
    Console must validate the live Jira/Tasks records and the current sprint.
    """
    if not isinstance(item, dict) or item.get("inbox_id") != inbox_id or item.get("status") != status:
        raise StateError(f"HQ registration cannot verify {status} inbox item")
    record = item.get("hq_registration")
    if not isinstance(record, dict):
        raise StateError("HQ registration missing; use the Console to register Jira and Tasks records first")
    if (record.get("registration_status") != "registered" or
            record.get("dispatch_allowed") is not True or record.get("placement") != "current"):
        raise StateError("HQ registration is not eligible: both records, current sprint, owner and approvals are required")
    identity = {
        "jira_key": _identifier(record.get("jira_key"), "Jira key", jira=True),
        "task_id": _identifier(record.get("task_id"), "task ID"),
        "sprint_id": _identifier(record.get("sprint_id"), "sprint ID"),
    }
    if identity["sprint_id"] == "0":
        raise StateError("HQ registration has invalid sprint ID")
    if expected is not None and identity != expected:
        raise StateError("HQ registration changed; stop and reconcile with the owner")
    return identity


def eligible(item: object) -> bool:
    """Only used to filter queued items; always revalidate the actual claim."""
    try:
        if not isinstance(item, dict):
            return False
        registration(item, inbox_id=_identifier(item.get("inbox_id"), "inbox ID"), status="queued")
        return True
    except StateError:
        return False


def verify_state(state: dict) -> dict:
    """Re-check the current claimed record against the original local linkage."""
    inbox_id = state.get("inbox_id")
    expected = state.get("hq_registration")
    if not isinstance(inbox_id, str) or not inbox_id or not isinstance(expected, dict):
        raise StateError("HQ mode blocks local or legacy unregistered features; register and claim through Console")
    try:
        item = console_inbox.get_item(inbox_id, status="in_progress")
    except Exception as exc:
        # Never include remote response body, URLs, credentials, or request content in the error.
        raise StateError("HQ registration verification unavailable; do not execute until Console access is restored") from exc
    return registration(item, inbox_id=inbox_id, status="in_progress", expected=expected)
