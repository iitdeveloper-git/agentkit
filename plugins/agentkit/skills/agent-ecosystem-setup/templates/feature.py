#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""AgentKit feature engine: what is next, is the proof good, may it merge."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # never leave __pycache__ in the user's project

from feature_config import ConfigError, load_config  # noqa: E402
import feature_state as fs  # noqa: E402
import feature_steps as steps  # noqa: E402


def require_terminal(what: str) -> None:
    if not sys.stdin.isatty():
        raise fs.StateError(f"'{what}' is for the owner: run it yourself in a terminal")


def cmd_new(root: Path, args: argparse.Namespace) -> None:
    load_config(root)
    request = args.request.strip()
    if not request:
        raise fs.StateError("the request is empty")
    print(fs.create_feature(root, request))


def cmd_status(root: Path, args: argparse.Namespace) -> None:
    for state in fs.all_features(root):
        print(f"{state['id']}  {state['status']:<12} {state['stage']:<9} {state['request'][:70]}")
        if state["note"]:
            print(f"          {state['note']}")
        busy = [job for job in state["claims"] if steps.claimed(state, job)]
        if busy:
            print(f"          in progress: {', '.join(busy)} (if that session is gone: feature next --resume)")
        for tid, task in state["tasks"].items():
            print(f"          {tid}  {task['stage']:<13} {task['risk']:<6} {task['title'][:60]}")
            if task.get("note"):
                print(f"                    {task['note']}")


def cmd_next(root: Path, args: argparse.Namespace) -> None:
    print(json.dumps(steps.ready_jobs(root, resume=args.resume), indent=2))


def cmd_submit(root: Path, args: argparse.Namespace) -> None:
    try:
        result = json.loads(Path(args.result).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise steps.Rejected(f"cannot read the result file: {exc}") from exc
    steps.submit(root, args.job, args.claim, result)
    print(f"accepted {args.job}")


def cmd_answer(root: Path, args: argparse.Namespace) -> None:
    steps.answer(root, args.feature, args.text)


def cmd_approve(root: Path, args: argparse.Namespace) -> None:
    require_terminal("approve")
    steps.approve(root, args.task)


def cmd_retry(root: Path, args: argparse.Namespace) -> None:
    require_terminal("retry")
    steps.retry(root, args.task)


def cmd_override(root: Path, args: argparse.Namespace) -> None:
    require_terminal("override")
    steps.override(root, args.feature, args.reason)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="feature", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("new", help="start a feature from the owner's request")
    p.add_argument("request")
    p.set_defaults(func=cmd_new)
    sub.add_parser("status", help="list features and tasks").set_defaults(func=cmd_status)
    p = sub.add_parser("next", help="print and claim every job that is ready")
    p.add_argument("--resume", action="store_true", help="take over jobs of a session that stopped")
    p.set_defaults(func=cmd_next)
    p = sub.add_parser("retry", help="owner: try a stopped task again")
    p.add_argument("task")
    p.set_defaults(func=cmd_retry)
    p = sub.add_parser("submit", help="hand in the result of a job")
    p.add_argument("job")
    p.add_argument("--claim", required=True)
    p.add_argument("--result", required=True, help="JSON file")
    p.set_defaults(func=cmd_submit)
    p = sub.add_parser("answer", help="answer the product manager's questions")
    p.add_argument("feature")
    p.add_argument("text")
    p.set_defaults(func=cmd_answer)
    p = sub.add_parser("approve", help="owner: allow one task to merge")
    p.add_argument("task")
    p.set_defaults(func=cmd_approve)
    p = sub.add_parser("override", help="owner: overrule a refusal")
    p.add_argument("feature")
    p.add_argument("verdict", choices=["build"])
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_override)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(fs.main_root(Path.cwd()), args)
    except (ConfigError, fs.StateError, steps.Rejected) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
