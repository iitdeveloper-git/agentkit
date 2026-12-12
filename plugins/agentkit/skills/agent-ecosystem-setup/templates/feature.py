#!/usr/bin/env python3
"""AgentKit feature engine: what is next, is the proof good, may it merge."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # never leave __pycache__ in the user's project

from feature_config import ConfigError, load_config  # noqa: E402
import feature_state as fs  # noqa: E402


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
        for tid, task in state["tasks"].items():
            print(f"          {tid}  {task['stage']:<13} {task['risk']:<6} {task['title'][:60]}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="feature", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("new", help="start a feature from the owner's request")
    p.add_argument("request")
    p.set_defaults(func=cmd_new)
    sub.add_parser("status", help="list features and tasks").set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(fs.main_root(Path.cwd()), args)
    except (ConfigError, fs.StateError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
