#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Reference self-contained local HTML dashboard builder (<1s @ 10k events)."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from telemetry_outbox import is_telemetry_type, resolve_main_root  # noqa: E402

REPO_ROOT = resolve_main_root(Path(__file__).resolve().parents[2])
EVENTS_FILE = REPO_ROOT / "logs" / "events.jsonl"
DISCUSSIONS_DIR = REPO_ROOT / "logs" / "discussions"
CI_HEALTH_FILE = REPO_ROOT / "logs" / "ci-health.json"
OUT_HTML = REPO_ROOT / "logs" / "dashboard.html"
DASH_LOCK = REPO_ROOT / ".agentkit" / ".dash_build.lock"


def read_jsonl_safe(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out: list[dict] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
    return out


def render_rows(items: list[dict], extra_cls: str = "") -> str:
    return "\n".join(
        f"<tr class='{extra_cls}'><td>{html.escape(str(e.get('ts','')))}</td>"
        f"<td>{html.escape(str(e.get('agent') or 'unknown'))}</td>"
        f"<td>{html.escape(str(e.get('task_id') or 'unassigned'))}</td>"
        f"<td>{html.escape(str(e.get('event_type') or ''))}</td>"
        f"<td>{html.escape(str(e.get('summary') or ''))}</td>"
        f"<td>{html.escape(str(e.get('result') or ''))}</td></tr>"
        for e in reversed(items[-200:])
    )


def main() -> int:
    argparse.ArgumentParser(description="Build local HTML dashboard.").parse_args()
    try:
        events = read_jsonl_safe(EVENTS_FILE)
        action_events = [e for e in events if not is_telemetry_type(str(e.get("event_type", "")))]
        telemetry_events = [e for e in events if is_telemetry_type(str(e.get("event_type", "")))]
        by_agent = Counter(str(e.get("agent") or "unknown") for e in action_events)
        blocked = [e for e in events if e.get("event_type") in {"guardrail_blocked", "guardrail_block"}]
        blocks_by_agent = Counter(str(e.get("agent") or "unknown") for e in blocked)
        overrides = [e for e in events if e.get("event_type") == "enforcement_override"]
        discussions = sorted(DISCUSSIONS_DIR.glob("*.md")) if DISCUSSIONS_DIR.exists() else []

        tasks_dir = REPO_ROOT / "tasks"
        queue_counts = {
            b: len(list((tasks_dir / b).glob("*.md"))) if (tasks_dir / b).exists() else 0
            for b in ("backlog", "in-progress", "review", "waiting-owner", "done")
        }
        waiting_owner_tasks = sorted(p.stem for p in (tasks_dir / "waiting-owner").glob("*.md")) if (tasks_dir / "waiting-owner").exists() else []

        sellable_path = REPO_ROOT / "docs" / "product" / "definition-of-sellable.md"
        sellable_done, sellable_total = 0, 0
        if sellable_path.exists():
            stxt = sellable_path.read_text(encoding="utf-8")
            sellable_done = len(re.findall(r"^- \[x\] ", stxt, flags=re.MULTILINE))
            sellable_total = sellable_done + len(re.findall(r"^- \[ \] ", stxt, flags=re.MULTILINE))
        sellable_pct = (sellable_done * 100 // sellable_total) if sellable_total else 0

        mistakes = read_jsonl_safe(REPO_ROOT / "logs" / "mistakes.jsonl")
        mistake_cats = Counter(str(m.get("category") or "unknown") for m in mistakes)

        reviews_by_task: dict[str, list[str]] = defaultdict(list)
        tokens_by_role: Counter[str] = Counter()
        gate_fails_by_role: Counter[str] = Counter()
        for e in action_events:
            role = str(e.get("agent") or "unknown")
            try:
                tokens_by_role[role] += int(e.get("tokens_estimate") or 0)
            except (TypeError, ValueError):
                pass
            if e.get("event_type") == "review_verdict" and e.get("task_id"):
                reviews_by_task[str(e["task_id"])].append(str(e.get("result", "")).lower())
            if e.get("event_type") == "gate" and str(e.get("result", "")).lower() not in {"ok", "pass", "passed"}:
                gate_fails_by_role[role] += 1

        role_model_stats: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"mistakes": 0, "repeats": 0, "escapes": 0})
        seen_rm_cat: Counter[tuple[str, str, str]] = Counter()
        for m in mistakes:
            rm = (str(m.get("agent") or "unknown"), str(m.get("model") or "unknown"))
            role_model_stats[rm]["mistakes"] += 1
            cat = str(m.get("category") or "unknown")
            seen_rm_cat[(rm[0], rm[1], cat)] += 1
            if seen_rm_cat[(rm[0], rm[1], cat)] >= 2:
                role_model_stats[rm]["repeats"] += 1
            if m.get("caught_by") == "post-merge":
                role_model_stats[rm]["escapes"] += 1

        all_tasks = len(reviews_by_task)
        first_pass = sum(1 for v in reviews_by_task.values() if v and v[0] == "approved")
        first_pass_pct = (first_pass * 100 // all_tasks) if all_tasks else 0
        rework_rounds = sum(max(0, len(v) - 1) for v in reviews_by_task.values())

        score_rows = "\n".join(
            f"<tr><td>{html.escape(role)}</td><td>{html.escape(model)}</td>"
            f"<td>{st['mistakes']}</td><td>{st['repeats']}</td><td>{st['escapes']}</td>"
            f"<td>{gate_fails_by_role.get(role, 0)}</td><td>{tokens_by_role.get(role, 0)}</td></tr>"
            for (role, model), st in sorted(role_model_stats.items())
        ) or "<tr><td colspan='7'>No role/model mistakes logged yet.</td></tr>"

        ci_html = "<p>No cached CI status yet.</p>"
        if CI_HEALTH_FILE.exists():
            try:
                ci_data = json.loads(CI_HEALTH_FILE.read_text(encoding="utf-8"))
                ci_items = "".join(
                    f"<li><b>{html.escape(str(repo_name))}</b>: {html.escape(str(info.get('conclusion') or info.get('status')))} ({html.escape(str(info.get('branch','')))})</li>"
                    for repo_name, info in ci_data.items()
                )
                ci_html = f"<ul>{ci_items}</ul>"
            except Exception:
                pass

        agent_html = "".join(f"<li><b>{html.escape(k)}</b>: {v}</li>" for k, v in by_agent.most_common()) or "<li>none</li>"
        blocks_html = "".join(f"<li><b>{html.escape(k)}</b>: {v}</li>" for k, v in blocks_by_agent.most_common()) or "<li>0 blocks</li>"
        override_html = "".join(
            f"<li><code>{html.escape(str(o.get('ts','')))}</code> — {html.escape(str(o.get('summary','')))}</li>"
            for o in reversed(overrides[-15:])
        ) or "<li>0 overrides</li>"
        waiting_html = "".join(f"<li>{html.escape(t)}</li>" for t in waiting_owner_tasks) or "<li>none</li>"
        scorecard_html = "".join(f"<li><b>{html.escape(k)}</b>: {v}</li>" for k, v in mistake_cats.most_common())
        disc_html = "\n".join(
            f"<details><summary>{html.escape(d.name)}</summary><pre>{html.escape(d.read_text(encoding='utf-8'))}</pre></details>"
            for d in discussions
        )
        action_rows = render_rows(action_events)
        telemetry_rows = render_rows(telemetry_events, "telemetry-row")

        doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Agent Ecosystem Dashboard</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;background:#0b0f14;color:#e6edf3}}
table{{border-collapse:collapse;width:100%;margin-top:1rem}}th,td{{border:1px solid #30363d;padding:6px 8px;text-align:left;font-size:13px}}
th{{background:#161b22}}pre{{background:#161b22;padding:12px;overflow:auto;border-radius:6px}}
.telemetry-row{{display:none;opacity:0.75}}body.show-telemetry .telemetry-row{{display:table-row}}
button{{background:#21262d;color:#e6edf3;border:1px solid #30363d;padding:6px 12px;border-radius:6px;cursor:pointer}}</style></head>
<body><h1>Agent Ecosystem Dashboard</h1>
<p>Agent actions: <b>{len(action_events)}</b> | Hook telemetry: <b>{len(telemetry_events)}</b> | Guardrail blocks: <b>{len(blocked)}</b> | Owner overrides: <b>{len(overrides)}</b> | Discussions: <b>{len(discussions)}</b></p>
<p><b>Task Queue</b>: backlog=<b>{queue_counts['backlog']}</b>, in-progress=<b>{queue_counts['in-progress']}</b>, review=<b>{queue_counts['review']}</b>, waiting-owner=<b>{queue_counts['waiting-owner']}</b>, done=<b>{queue_counts['done']}</b> | <b>Definition of Sellable</b>: <b>{sellable_done}/{sellable_total} ({sellable_pct}%)</b></p>
<p><b>Review First-Pass</b>: <b>{first_pass}/{all_tasks} ({first_pass_pct}%)</b> | <b>Rework rounds</b>: <b>{rework_rounds}</b></p>
<h2>Open Waiting-Owner Tasks</h2><ul>{waiting_html}</ul>
<h2>CI Health per Repo</h2>{ci_html}
<h2>Activity by Agent</h2><ul>{agent_html}</ul>
<h2>Guardrail Blocks by Agent</h2><ul>{blocks_html}</ul>
<h2>Owner Overrides</h2><ul>{override_html}</ul>
<h2>Per Role / Model Scorecard (Mistakes: {len(mistakes)})</h2>
<table><thead><tr><th>Role</th><th>Model</th><th>Mistakes</th><th>Repeats</th><th>Escapes</th><th>Gate Fails</th><th>Tokens</th></tr></thead><tbody>{score_rows}</tbody></table>
<h3>Mistakes by Category</h3><ul>{scorecard_html}</ul>
<h2>Discussions</h2>{disc_html}
<h2>Recent Events</h2>
<button onclick="document.body.classList.toggle('show-telemetry')">Toggle Hook Telemetry ({len(telemetry_events)})</button>
<table><thead><tr><th>Time</th><th>Agent</th><th>Task</th><th>Type</th><th>Summary</th><th>Result</th></tr></thead><tbody>{action_rows}{telemetry_rows}</tbody></table>
</body></html>"""
        OUT_HTML.parent.mkdir(parents=True, exist_ok=True)
        tmp_html = OUT_HTML.with_name(f"{OUT_HTML.name}.tmp.{os.getpid()}")
        tmp_html.write_text(doc, encoding="utf-8")
        os.replace(tmp_html, OUT_HTML)
        print(f"Wrote {OUT_HTML}")
        return 0
    finally:
        if os.environ.get("AGENTKIT_RELEASE_DASH_LOCK") == "1":
            DASH_LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
