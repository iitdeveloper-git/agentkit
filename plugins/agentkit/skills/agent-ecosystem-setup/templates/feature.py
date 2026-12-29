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
import feature_inbox as inbox  # noqa: E402
import feature_hq as hq  # noqa: E402
import console_inbox  # noqa: E402
import urllib.error  # noqa: E402


def require_terminal(what: str) -> None:
    if not sys.stdin.isatty():
        raise fs.StateError(f"'{what}' is for the owner: run it yourself in a terminal")


def claim_from_inbox(wanted: str, hq_required: bool = False) -> dict:
    """Pick a queued Console inbox item (the oldest, or the named one) and claim it."""
    try:
        queued = console_inbox.list_inbox("queued")
        queued.sort(key=lambda i: str(i.get("created_at") or ""))
        if wanted:
            queued = [i for i in queued if str(i.get("inbox_id")) == wanted]
            if not queued:
                raise fs.StateError(f"{wanted} is not a queued item of this repo's inbox")
        if not queued:
            return {}
        if hq_required:
            if wanted:
                hq.registration(queued[0], inbox_id=wanted, status="queued")
            else:
                queued = [i for i in queued if hq.eligible(i)]
                if not queued:
                    raise fs.StateError("no queued requirements have an eligible HQ registration")
        item = queued[0]
        if not str(item.get("requirement") or item.get("title") or "").strip():
            raise fs.StateError(f"inbox item {item.get('inbox_id')} has no text")
        claimed = console_inbox.claim_item(str(item["inbox_id"]))
        if hq_required:
            identity = hq.registration(item, inbox_id=str(item["inbox_id"]), status="queued")
            hq.registration(claimed, inbox_id=str(item["inbox_id"]), status="in_progress", expected=identity)
            if not str(claimed.get("requirement") or claimed.get("title") or "").strip():
                raise fs.StateError("claimed HQ requirement has no text; owner must reconcile")
            return claimed  # authoritative claim, not the earlier list
        return item
    except urllib.error.HTTPError as exc:
        raise fs.StateError(f"the Console refused ({exc.code}); the item may already be claimed") from exc
    except (RuntimeError, urllib.error.URLError) as exc:
        raise fs.StateError(f"cannot reach the Console inbox: {exc}") from exc


def cmd_new(root: Path, args: argparse.Namespace) -> None:
    cfg = load_config(root)
    if args.from_inbox is not None:
        if args.request.strip():
            raise fs.StateError("give either the request text or --from-inbox, not both")
        item = claim_from_inbox(args.from_inbox.strip(), cfg.hq_required)
        if not item:
            print("no queued requirements in the Console inbox")
            return
        text = str(item.get("requirement") or item.get("title")).strip()
        identity = hq.registration(item, inbox_id=str(item["inbox_id"]), status="in_progress") if cfg.hq_required else None
        try:
            print(fs.create_feature(root, text, inbox_id=str(item["inbox_id"]), hq_registration=identity))
        except Exception:
            # Never requeue a failed HQ registration or duplicate local mapping on behalf of its owner.
            if not cfg.hq_required:
                try:  # do not leave the item claimed by nobody
                    console_inbox.update_status(str(item["inbox_id"]), "queued", role="manager", note="could not start")
                except Exception:
                    pass
            raise
        return
    if cfg.hq_required:
        raise fs.StateError("HQ mode disables direct feature start; use an eligible registered Console inbox item")
    request = args.request.strip()
    if not request:
        raise fs.StateError("the request is empty")
    print(fs.create_feature(root, request))


def cmd_status(root: Path, args: argparse.Namespace) -> None:
    if getattr(args, "json", False):
        print(json.dumps(fs.all_features(root)))
        return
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
    p.add_argument("request", nargs="?", default="")
    p.add_argument("--from-inbox", nargs="?", const="", default=None, metavar="ID",
                   help="claim a Console inbox requirement (the oldest queued, or ID) instead of typing one")
    p.set_defaults(func=cmd_new)
    p = sub.add_parser("status", help="list features and tasks")
    p.add_argument("--json", action="store_true", help="print every feature's state as one JSON list")
    p.set_defaults(func=cmd_status)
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
        root = fs.main_root(Path.cwd())
        if args.command in {"status", "next", "new"}:
            try:
                inbox.sync_replies(root, steps.answer)
            except Exception as exc:
                print(f"warning: Console inbox reply check skipped ({exc})", file=sys.stderr)
        args.func(root, args)
    except (ConfigError, fs.StateError, steps.Rejected) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        inbox.sync_all(root)  # report changed statuses to the Console inbox; never affects the result
    except Exception as exc:
        print(f"warning: Console inbox report skipped ({exc})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
