# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Records people and AgentKit Console read: task files, events, discussion threads."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from feature_state import now
from telemetry_outbox import redact

QUEUES = ("backlog", "in-progress", "review", "waiting-review", "waiting-owner", "done")
# A shared editor session id would let one role overwrite another's attribution.
SESSION_VARS = ("AGENT_ROLE", "AGENT_TASK_ID", "AGENT_SESSION_ID", "AGENT_PARENT_SESSION_ID", "AGENT_PARENT_ROLE")


def log(root: Path, role: str, ref: str, event_type: str, result: str = "ok", summary: str = "") -> None:
    """Record an event under `role`. Logging never blocks the engine."""
    script = root / "scripts" / "agents" / "log-event"
    try:
        env = {k: v for k, v in os.environ.items() if k not in SESSION_VARS}
        res = subprocess.run(
            [sys.executable, "-B", str(script), "--agent", role, "--task-id", ref, "--event-type", event_type,
             "--result", result, "--summary", summary[:200]],
            cwd=root, env=env, capture_output=True, text=True, timeout=20,
        )
        if res.returncode != 0:
            raise OSError(res.stderr.strip()[:200])
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"warning: could not log {event_type} for {ref}: {exc}", file=sys.stderr)


def discuss(root: Path, ref: str, role: str, message: str) -> None:
    path = root / "logs" / "discussions" / f"{ref}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", encoding="utf-8") as fh:
        if new:
            fh.write(f"# {ref}\n\n")
        fh.write(f"- [{now()}] `{role}`: {redact(' '.join(message.split()))[:500]}\n")


def task_files(root: Path) -> list[Path]:
    return [p for q in QUEUES for p in (root / "tasks" / q).glob("TASK-*.md")]


def next_task_number(root: Path) -> int:
    """Also skip numbers that old task branches use, so new work never builds on them."""
    res = subprocess.run(["git", "-C", str(root), "for-each-ref", "--format=%(refname:short)", "refs/heads/task",
                          "refs/remotes/origin/task"], capture_output=True, text=True)
    names = [p.stem for p in task_files(root)] + [r.rsplit("/", 1)[-1] for r in res.stdout.split()]
    found = (re.match(r"TASK-(\d+)", name) for name in names)
    return max((int(m.group(1)) for m in found if m), default=0) + 1


def write_task(root: Path, tid: str, task: dict, feature: str) -> None:
    path = root / "tasks" / "backlog" / f"{tid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    criteria = "\n".join(f"- [ ] {' '.join(c.split())}" for c in task["acceptance"])
    depends = ", ".join(task["depends_on"]) or "none"
    path.write_text(
        f"# {tid}: {task['title']}\n\n"
        f"- Risk: {task['risk']}\n- Status: backlog\n- Owner agent: builder\n- Claimed by: unclaimed\n"
        f"- Depends on: {depends}\n- Feature: {feature}\n- Discussion: logs/discussions/{tid}.md\n"
        f"- Branch/worktree: task/{tid}\n\n## Acceptance criteria\n{criteria}\n",
        encoding="utf-8",
    )


def move_task(root: Path, tid: str, queue: str) -> None:
    for path in task_files(root):
        if path.stem == tid:
            text = re.sub(r"(?m)^- Status: .*$", f"- Status: {queue}", path.read_text(encoding="utf-8"), count=1)
            target = root / "tasks" / queue / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            if target != path:
                path.unlink()
            return


def _feature_doc(root: Path, fid: str, name: str, text: str) -> None:
    path = root / "docs" / "agent-ecosystem" / "features" / fid / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(redact(text), encoding="utf-8")


def write_brief(root: Path, state: dict) -> None:
    results = state["results"]
    intake, decision = results.get("intake", {}), results["decision"]
    research = "\n".join(f"- **{k.partition('.')[2]}:** {v['findings']}" for k, v in results.items()
                         if k.startswith("research."))
    rice = ", ".join(f"{k.upper()}={v}" for k, v in decision["rice"].items())
    _feature_doc(root, state["id"], "brief.md", (
        f"# Feature Decision Brief: {state['id']}\n\n- Request: {state['request']}\n"
        f"- Verdict: **{decision['verdict']}** ({rice})\n\n## Problem\n{intake.get('problem', '')}\n\n"
        f"## User and success metric\n{intake.get('user', '')} | {intake.get('metric', '')}\n\n"
        f"## Research\n{research}\n\n## Reason\n{decision['reason']}\n\n"
        f"## Alternative\n{decision.get('alternative') or 'none'}\n"
    ))


def write_report(root: Path, state: dict, summary: str) -> None:
    tasks = "\n".join(f"- {tid} ({t['risk']}): {t['title']} | {t['stage']}, {t['failures']} failed tries"
                      for tid, t in state["tasks"].items())
    _feature_doc(root, state["id"], "report.md",
                 f"# Report: {state['id']}\n\n{summary}\n\n## Tasks\n{tasks}\n")
