# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Opt-in HQ gate: legacy Console validation or owner-configured local connector validation."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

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


def lease_identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise StateError("HQ registration has invalid lease")
    return value


def _repo_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or not value.isprintable():
        raise StateError("HQ registration has invalid repo ID")
    return value


def _owner(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or not value.isprintable():
        raise StateError("HQ registration has invalid owner")
    return value


def registration(item: object, *, inbox_id: str, status: str,
                 expected: dict | None = None, agent_mode: bool = False) -> dict:
    """Validate a server response and return only an opaque registration identity.

    Never trust a caller-supplied ID or local state as proof of eligibility. The
    Console mode requires server validation; agent mode requires a separate
    authorized local live verifier even when the server reports eligibility.
    """
    if not isinstance(item, dict) or item.get("inbox_id") != inbox_id or item.get("status") != status:
        raise StateError(f"HQ registration cannot verify {status} inbox item")
    record = item.get("hq_registration")
    if not isinstance(record, dict):
        raise StateError("HQ registration missing; use the Console to register Jira and Tasks records first")
    if (record.get("registration_status") != "registered" or
            record.get("dispatch_allowed") is not True or record.get("placement") != "current"):
        raise StateError("HQ registration is not eligible: both records, current sprint, owner and approvals are required")
    mode = record.get("registration_mode", "console")
    if mode not in ("console", "direct", "agent") or (mode == "agent") != agent_mode:
        raise StateError("HQ registration mode mismatch; do not use legacy dispatch for agent registration")
    identity = {
        "jira_key": _identifier(record.get("jira_key"), "Jira key", jira=True),
        "task_id": _identifier(record.get("task_id"), "task ID"),
        "sprint_id": _identifier(record.get("sprint_id"), "sprint ID"),
    }
    if agent_mode:
        identity.update(registration_mode="agent",
                        request_id=_identifier(record.get("request_id"), "request ID"),
                        owner=_owner(record.get("owner")),
                        assigned_developer=_owner(record.get("assigned_developer")),
                        repo_id=_repo_id(item.get("repo_id")))
        if identity["request_id"] != inbox_id:
            raise StateError("HQ request ID does not match authenticated inbox ID")
    if identity["sprint_id"] == "0":
        raise StateError("HQ registration has invalid sprint ID")
    if expected is not None and identity != expected:
        raise StateError("HQ registration changed; stop and reconcile with the owner")
    return identity


def eligible(item: object, *, agent_mode: bool = False) -> bool:
    """Only used to filter queued items; always revalidate the actual claim."""
    try:
        if not isinstance(item, dict):
            return False
        registration(item, inbox_id=_identifier(item.get("inbox_id"), "inbox ID"), status="queued", agent_mode=agent_mode)
        return True
    except StateError:
        return False



def is_agent_state(state: dict) -> bool:
    record = state.get("hq_registration")
    return isinstance(record, dict) and record.get("registration_mode") == "agent"


def local_adapter(root: Path) -> Path:
    """An explicitly owner-installed executable, never a request-supplied command.

    Keep it outside the target checkout, including resolved symlinks, and refuse
    writable-by-others paths. This executable is part of the local trust boundary.
    """
    raw = os.environ.get("AGENTKIT_HQ_REGISTRATION_ADAPTER", "").strip()
    try:
        if not hasattr(os, "getuid") or not raw or not Path(raw).is_absolute():
            raise ValueError()
        path = Path(raw).resolve(strict=True)
        if path.is_relative_to(Path(root).resolve()):
            raise ValueError()
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
            raise ValueError()
        for candidate in (path, *path.parents):
            info = candidate.stat()
            if info.st_uid not in (0, os.getuid()):
                raise ValueError()
            # A sticky system temp directory is not itself a substitutable parent
            # if the immediate child is privately owned; all other writable parents fail.
            if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not (
                    stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and info.st_uid == 0):
                raise ValueError()
        return path
    except (OSError, ValueError):
        raise StateError("HQ local connector adapter unavailable; configure the owner-reviewed adapter or register from the authorized AI session; no execution") from None


def _call_adapter(root: Path, operation: str, payload: dict) -> dict:
    path = local_adapter(root)
    try:
        # Never run a command specified in the request, via shell or in the
        # untrusted checkout. The adapter uses its existing authorized connectors.
        env = dict(os.environ)
        env.pop("AGENTKIT_INGEST_TOKEN", None)
        env.pop("AGENTKIT_CREDENTIALS_FILE", None)
        env.pop("PYTHONPATH", None)
        result = subprocess.run([str(path)], input=json.dumps({
            "protocol": "agent-registration-v1", "operation": operation, **payload
        }), cwd=path.parent, env=env, text=True, capture_output=True, timeout=120, check=True)
        if len(result.stdout) > 65536:
            raise ValueError()
        record = json.loads(result.stdout)
        if not isinstance(record, dict):
            raise ValueError()
        return record
    except (OSError, ValueError, subprocess.SubprocessError):
        # Do not include stderr/stdout, private request text or credentials.
        raise StateError("HQ local connector operation failed; do not execute; reconcile registration via authorized connectors") from None


def registration_request(item: object, *, inbox_id: str) -> dict:
    """Extract routing intent from authenticated Console, not caller-supplied task data."""
    if not isinstance(item, dict) or item.get("inbox_id") != inbox_id:
        raise StateError("HQ registration request does not match the claimed inbox")
    record = item.get("hq_registration")
    if not isinstance(record, dict) or record.get("registration_mode") != "agent":
        raise StateError("HQ registration-only handoff missing")
    request_id = _identifier(record.get("request_id"), "request ID")
    if request_id != inbox_id:
        raise StateError("HQ request ID does not match authenticated inbox ID")
    placement = record.get("placement")
    if placement not in ("backlog", "current", "future"):
        raise StateError("HQ request placement is invalid")
    sprint = record.get("requested_sprint_id", record.get("sprint_id")) or ""
    if sprint:
        sprint = _identifier(sprint, "requested sprint")
        if not sprint.isdecimal() or int(sprint) <= 0:
            raise StateError("HQ requested sprint is invalid")
    if placement == "future" and not sprint:
        raise StateError("HQ future placement needs an explicit sprint ID")
    if placement == "backlog" and sprint:
        raise StateError("HQ backlog must not target a sprint")
    title = item.get("title") or ""
    requirement = item.get("requirement") or title
    if not isinstance(requirement, str) or not requirement.strip() or not isinstance(title, str):
        raise StateError("HQ request text is missing")
    return {"request_id": request_id, "owner": _owner(record.get("owner")),
            "assigned_developer": _owner(record.get("assigned_developer")),
            "placement": placement, "requested_sprint_id": sprint, "title": title,
            "requirement": requirement, "priority": str(item.get("priority") or ""),
            "repo_id": _repo_id(item.get("repo_id"))}


def _reported_evidence(request: dict, record: dict) -> dict:
    """Validate only structure and identity; adapter must independently read actual source records."""
    for key in ("request_id", "owner", "assigned_developer", "placement"):
        if record.get(key) != request.get(key):
            raise StateError("HQ connector returned mismatched request evidence")
    if record.get("registration_status") != "registered" or record.get("verified") is not True:
        raise StateError("HQ connector has not verified both source records")
    sprint = record.get("sprint_id") or ""
    if sprint:
        sprint = _identifier(sprint, "sprint ID")
    placement = request["placement"]
    if ((placement == "backlog" and sprint) or (placement != "backlog" and (not sprint.isdecimal() or int(sprint) <= 0))
            or (request.get("requested_sprint_id") and sprint != request["requested_sprint_id"])):
        raise StateError("HQ registration sprint does not match requested placement")
    ready = record.get("ready")
    if not isinstance(ready, bool):
        raise StateError("HQ connector missing Ready evidence")
    if placement == "current" and ready and any(record.get(k) is not True for k in ("active_sprint", "approvals_ok")):
        raise StateError("HQ connector missing active-sprint or approval evidence")
    if placement != "current" and ready:
        # Park non-current placements, regardless of sheet status or report.
        ready = False
    return {"jira_key": _identifier(record.get("jira_key"), "Jira key", jira=True),
            "task_id": _identifier(record.get("task_id"), "task ID"),
            "placement": placement, "sprint_id": sprint, "registration_status": "registered",
            "verified": True, "ready": ready}


def acquire_registration(inbox_id: str) -> tuple[dict, str]:
    claim = console_inbox.claim_registration(inbox_id)
    request = registration_request(claim.get("item"), inbox_id=inbox_id)
    lease = lease_identifier(claim.get("lease_id"))
    return request, lease


def registration_only(root: Path, inbox_id: str) -> dict:
    """A registration-only lease is never an execution claim or a feature."""
    local_adapter(root)  # do not lease if no connector is available
    request, lease = acquire_registration(inbox_id)
    try:
        report = _reported_evidence(request, _call_adapter(root, "register", {"request": request}))
    except StateError:
        # If a connector created one record but failed on the other it must
        # reconcile by durable request ID instead of allocating a second.
        console_inbox.report_registration(inbox_id, {
            "lease_id": lease, "registration_status": "failed", "placement": request["placement"],
            "sprint_id": request["requested_sprint_id"], "ready": False, "verified": False,
        })
        raise
    response = console_inbox.report_registration(inbox_id, {"lease_id": lease, **report})
    if response.get("status") != "ok":
        raise StateError("HQ registration evidence was not accepted; no execution")
    return response


def verify_local(root: Path, identity: dict, *, phase: str) -> None:
    """Agent-mode Console reports are *not* authoritative; re-read via local connector.

    The trusted executable must be configured by the local owner, independently
    check both records, exact linkage/owner/current active sprint/Ready (or
    allowed ongoing status), and the founder approval/prerequisite policy.
    """
    record = _call_adapter(root, "verify", {"identity": identity, "phase": phase})
    if any(record.get(k) != v for k, v in identity.items()) or any(
        record.get(k) is not True for k in ("verified", "ready", "active_sprint", "approvals_ok")
    ):
        raise StateError("HQ local live verification denied or mismatched; no execution")


def verify_state(state: dict, root: Path | None = None, *, agent_mode: bool | None = None) -> dict:
    """Re-check the current claimed record against the original local linkage."""
    inbox_id = state.get("inbox_id")
    expected = state.get("hq_registration")
    mode = is_agent_state(state)
    if agent_mode is not None and mode != agent_mode:
        raise StateError("HQ registration mode mismatch; reconcile with owner")
    if not isinstance(inbox_id, str) or not inbox_id or not isinstance(expected, dict):
        raise StateError("HQ mode blocks local or legacy unregistered features; register and claim through Console")
    try:
        item = console_inbox.get_item(inbox_id, status="in_progress", **({"capable": True} if mode else {}))
    except Exception as exc:
        raise StateError("HQ registration verification unavailable; do not execute until Console access is restored") from exc
    identity = registration(item, inbox_id=inbox_id, status="in_progress", expected=expected, agent_mode=mode)
    if mode:
        verify_local(root or Path.cwd(), identity, phase="continue")
    return identity
