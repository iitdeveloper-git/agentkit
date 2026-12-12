#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Reference AgentKit Layer-1 event logger with attribution, WAL outbox, and debounced dashboard."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from telemetry_outbox import (  # noqa: E402
    SAFE_TASK_RE,
    acquire_dash_lock,
    append_event,
    flush_outbox,
    is_telemetry_type,
    load_session_roles,
    default_repo_id,
    machine_id,
    reconcile_jsonl,
    redact,
    resolve_main_root,
    save_session_role,
)

SCRIPT_ROOT = Path(__file__).resolve().parents[2]
MAIN_ROOT = resolve_main_root(SCRIPT_ROOT)
EVENTS_FILE = MAIN_ROOT / "logs" / "events.jsonl"
# Discussions stay in the active worktree (SCRIPT_ROOT) so they can be committed in the task PR.
DISCUSSIONS_DIR = SCRIPT_ROOT / "logs" / "discussions"
AGENTKIT_DIR = MAIN_ROOT / ".agentkit"
STATE_DB = AGENTKIT_DIR / "state.db"
SESSION_ROLES_FILE = AGENTKIT_DIR / "session-roles.json"
SESSION_ROLES_LOCK = AGENTKIT_DIR / "session-roles.lock"
DASH_STAMP = AGENTKIT_DIR / ".dash_last_build"
DASH_LOCK = AGENTKIT_DIR / ".dash_build.lock"
FLUSH_LOCK = AGENTKIT_DIR / ".flush.lock"
PRUNE_STAMP = AGENTKIT_DIR / ".db_last_prune"
BUILD_DASHBOARD = MAIN_ROOT / "scripts" / "agents" / "build-dashboard"
if not BUILD_DASHBOARD.exists():
    BUILD_DASHBOARD = SCRIPT_ROOT / "scripts" / "agents" / "build-dashboard"


def append_discussion(task_id: str, agent: str, role: str, message: str, outcome: str = "") -> None:
    if not SAFE_TASK_RE.fullmatch(task_id) or ".." in task_id:
        return
    DISCUSSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = DISCUSSIONS_DIR / f"{task_id}.md"
    if not path.exists():
        path.write_text(f"# Discussion Thread — {task_id}\n\n", encoding="utf-8")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = f"- **[{ts}] `{agent}` ({role})**: {redact(message)}"
    if outcome:
        entry += f" — **Outcome:** {redact(outcome)}"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(entry + "\n")


def maybe_trigger_background(event_type: str) -> None:
    if os.environ.get("AGENTKIT_DISABLE_BG") == "1":
        return
    try:
        now = time.time()
        if (not is_telemetry_type(event_type) or event_type == "session_stop") and BUILD_DASHBOARD.exists():
            last = DASH_STAMP.stat().st_mtime if DASH_STAMP.exists() else 0.0
            if now - last >= 60.0 and acquire_dash_lock(DASH_LOCK):
                DASH_STAMP.touch()
                env_bd = os.environ.copy()
                env_bd["AGENTKIT_RELEASE_DASH_LOCK"] = "1"
                subprocess.Popen(
                    [sys.executable, str(BUILD_DASHBOARD)],
                    env=env_bd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        if event_type in {"session_stop", "subagent_stop"}:
            remote_ok = bool(os.environ.get("AGENTKIT_CONSOLE_URL") and os.environ.get("AGENTKIT_INGEST_TOKEN"))
            last_prune = PRUNE_STAMP.stat().st_mtime if PRUNE_STAMP.exists() else 0.0
            if remote_ok or (now - last_prune >= 3600.0):
                AGENTKIT_DIR.mkdir(parents=True, exist_ok=True)
                PRUNE_STAMP.touch()
                subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "--flush-outbox"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Append redacted ecosystem event log.")
    parser.add_argument("--event-type", default="")
    parser.add_argument("--agent", default=os.environ.get("AGENT_ROLE", "unknown"))
    parser.add_argument("--task-id", default=os.environ.get("AGENT_TASK_ID", "unassigned"))
    parser.add_argument("--repo", default=default_repo_id(MAIN_ROOT.name))
    parser.add_argument("--model", default=os.environ.get("AGENT_MODEL", ""))
    parser.add_argument("--runtime", default=os.environ.get("AGENT_RUNTIME", ""))
    parser.add_argument("--tool", default="")
    parser.add_argument("--summary", default="")
    parser.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--result", default="ok")
    parser.add_argument("--tokens-estimate", type=int, default=0)
    parser.add_argument("--tokens-status", default="", choices=["", "recorded", "unavailable"])
    parser.add_argument("--cost-usd", type=float, default=None)
    parser.add_argument("--discussion", default="")
    parser.add_argument("--outcome", default="")
    parser.add_argument("--from-hook", action="store_true")
    parser.add_argument("--flush-outbox", action="store_true")
    parser.add_argument("--reconcile-jsonl", action="store_true")
    parser.add_argument("--retention-days", type=int, default=int(os.environ.get("AGENTKIT_RETENTION_DAYS", "14")))
    args = parser.parse_args()

    if args.reconcile_jsonl:
        reconcile_jsonl(EVENTS_FILE, STATE_DB, retention_days=args.retention_days, default_repo=args.repo)
        return 0
    if args.flush_outbox:
        flush_outbox(STATE_DB, FLUSH_LOCK, retention_days=args.retention_days)
        return 0

    session_id = os.environ.get("AGENT_SESSION_ID", "")
    parent_session_id = os.environ.get("AGENT_PARENT_SESSION_ID") or None
    parent_agent = os.environ.get("AGENT_PARENT_ROLE") or None
    hook_event = args.event_type
    tool = args.tool
    summary = args.summary
    raw = ""
    payload_agent = ""  # a subagent names itself in the hook payload (Claude Code: agent_type)

    if args.from_hook and not sys.stdin.isatty():
        raw = sys.stdin.read().strip()
        if raw:
            try:
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    sid = payload.get("session_id") or payload.get("conversationId")
                    if isinstance(sid, str) and sid:
                        session_id = sid
                    declared = payload.get("agent_type")
                    if isinstance(declared, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", declared.strip()):
                        payload_agent = declared.strip().lower()
                    hook_name = payload.get("hookEventName") or payload.get("hook_event_name") or ""
                    if isinstance(hook_name, str) and hook_name and not hook_event:
                        hook_event = f"hook_{hook_name.lower()}"
                    tc = payload.get("toolCall")
                    if isinstance(tc, dict) and isinstance(tc.get("name"), str):
                        tool = tool or tc["name"]
                    elif isinstance(payload.get("tool_name"), str):
                        tool = tool or payload["tool_name"]
                    if not summary:
                        summary = f"{hook_name} {tool}".strip()
            except Exception:
                hook_event = hook_event or "hook_raw"
                summary = summary or redact(raw)[:160]

    # A placeholder model must not block (or overwrite) the one recorded for this session.
    if args.model.strip().lower() in {"unknown", "default"}:
        args.model = ""

    # Precedence: explicit flag/env > the subagent's own declaration > session map > worktree > orchestrator.
    from_payload = args.agent == "unknown" and bool(payload_agent)
    if from_payload:
        args.agent = payload_agent

    roles_map = load_session_roles(SESSION_ROLES_FILE)
    if session_id and session_id in roles_map and isinstance(roles_map[session_id], dict):
        mapped = roles_map[session_id]
        if args.agent == "unknown":
            args.agent = str(mapped.get("role") or args.agent)
        if args.task_id == "unassigned":
            args.task_id = str(mapped.get("task_id") or args.task_id)
        if not args.model:
            args.model = str(mapped.get("model") or "")
        if not args.runtime:
            args.runtime = str(mapped.get("runtime") or "")
        parent_session_id = parent_session_id or mapped.get("parent_session_id")
        parent_agent = parent_agent or mapped.get("parent_role")

    if args.task_id == "unassigned":
        m_wt = re.search(r"/\.worktrees/([A-Za-z0-9._-]+)", raw + " " + os.getcwd())
        if m_wt:
            args.task_id = m_wt.group(1)

    if args.agent == "unknown" and args.from_hook:
        args.agent = "orchestrator"

    model_norm = args.model.strip().lower()
    if model_norm in {"", "unknown", "default"}:
        rt_norm = args.runtime.strip().lower()
        if rt_norm and rt_norm not in {"unknown", "default"}:
            args.model = {"claude": "claude-sonnet", "antigravity": "gemini", "codex": "gpt-codex"}.get(rt_norm, args.runtime.strip())
        else:
            args.model = ""

    # A subagent shares its parent's session id: never record that id as the subagent's role.
    if session_id and not from_payload and args.agent not in {"", "unknown", "orchestrator"}:
        save_session_role(
            SESSION_ROLES_FILE,
            SESSION_ROLES_LOCK,
            session_id=session_id,
            role=args.agent,
            task_id=args.task_id,
            model=args.model,
            runtime=args.runtime,
            parent_session_id=parent_session_id,
            parent_role=parent_agent,
        )

    final_event_type = hook_event or "tool_call"
    if summary:
        summary = redact(summary)[:240]

    event = {
        "schema_version": "1.0",
        "event_id": str(uuid.uuid4()),
        "ts": datetime.now(timezone.utc).isoformat(),
        "repo": args.repo,
        "machine_id": machine_id(),
        "session_id": session_id,
        "parent_session_id": parent_session_id,
        "runtime": args.runtime,
        "model": args.model,
        "agent": args.agent,
        "parent_agent": parent_agent,
        "task_id": args.task_id,
        "event_type": final_event_type,
        "tool": tool,
        "summary": summary,
        "files": args.files,
        "result": args.result,
        "tokens_estimate": args.tokens_estimate,
        "tokens_status": args.tokens_status or None,
        "cost_usd": args.cost_usd,
    }
    append_event(EVENTS_FILE, STATE_DB, event)

    if args.discussion and args.task_id and args.task_id != "unassigned":
        append_discussion(args.task_id, args.agent, args.agent, args.discussion, args.outcome)

    maybe_trigger_background(final_event_type)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
