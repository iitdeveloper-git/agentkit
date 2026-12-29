#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Stdlib-only client for pulling CEO Inbox requirements from AgentKit Console and reporting status."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


def _repo_id_from_cwd() -> str:
    eco = Path.cwd() / "ecosystem.yaml"
    if eco.exists():
        try:
            in_tel = False
            in_proj = False
            tel_id = ""
            proj_name = ""
            for raw in eco.read_text(encoding="utf-8", errors="replace").splitlines():
                s = raw.strip()
                if not s or s.startswith("#"):
                    continue
                if not raw.startswith((" ", "\t")) and s.endswith(":"):
                    sec = s[:-1].strip()
                    in_tel = sec == "telemetry"
                    in_proj = sec == "project"
                    continue
                if ":" in s:
                    k, v = s.split(":", 1)
                    k = k.strip()
                    v = v.split("#", 1)[0].strip().strip("\"'")
                    if in_tel and k == "repo_id" and v:
                        tel_id = v
                    elif in_proj and k == "name" and v:
                        proj_name = v
            if tel_id:
                return tel_id
            if proj_name:
                return proj_name
        except OSError:
            pass
    return Path.cwd().name


DEFAULT_CONSOLE_URL = "https://agentkit.iitdeveloper.com"


def _resolve_credentials() -> tuple[str, str]:
    base = os.environ.get("AGENTKIT_CONSOLE_URL", "").strip().rstrip("/")
    token = os.environ.get("AGENTKIT_INGEST_TOKEN", "").strip()
    if base and token:
        return base, token
    if token and not base:
        return "", token
    creds_env = os.environ.get("AGENTKIT_CREDENTIALS_FILE", "").strip()
    creds_path = Path(creds_env) if creds_env else (Path.home() / ".agentkit" / "credentials")
    if creds_path.exists():
        try:
            data = json.loads(creds_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not base:
                    base = str(data.get("console_url", "")).strip().rstrip("/")
                if not token:
                    tokens = data.get("tokens")
                    if isinstance(tokens, dict):
                        for key in (_repo_id_from_cwd(), Path.cwd().name):
                            if not key:
                                continue
                            entry = tokens.get(key)
                            if isinstance(entry, str) and entry.strip():
                                token = entry.strip()
                                break
                            if isinstance(entry, dict):
                                t = str(entry.get("token", "")).strip()
                                if t:
                                    token = t
                                    break
                if token and not base:
                    base = DEFAULT_CONSOLE_URL
        except (OSError, json.JSONDecodeError):
            pass
    return base, token


def is_configured() -> bool:
    base, token = _resolve_credentials()
    return bool(base and token and _is_safe_url(base))


def _is_safe_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https" and parsed.netloc:
        return True
    if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        return True
    return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(method: str, path: str, body: dict[str, Any] | None = None, *, timeout_s: float = 5.0, capable: bool = False) -> dict[str, Any]:
    base, token = _resolve_credentials()
    if not base or not token:
        raise RuntimeError("AGENTKIT_CONSOLE_URL and AGENTKIT_INGEST_TOKEN must be set (or configured in ~/.agentkit/credentials)")
    if not _is_safe_url(base):
        raise RuntimeError("Refusing non-HTTPS AGENTKIT_CONSOLE_URL")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if capable:
        headers["X-HQ-Capability"] = "agent-registration-v1"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_inbox(status: str = "queued", *, capable: bool = False) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode({"status": status}) if status else ""
    suffix = f"?{qs}" if qs else ""
    res = _request("GET", f"/api/v1/inbox{suffix}", capable=True) if capable else _request("GET", f"/api/v1/inbox{suffix}")
    return list(res.get("items") or [])


def get_item(inbox_id: str, status: str = "", *, capable: bool = False) -> dict[str, Any] | None:
    for item in (list_inbox(status=status, capable=True) if capable else list_inbox(status=status)):
        if str(item.get("inbox_id") or "") == inbox_id:
            return item
    return None


def claim_item(inbox_id: str, *, capable: bool = False) -> dict[str, Any]:
    path = f"/api/v1/inbox/{urllib.parse.quote(inbox_id, safe='')}/claim"
    res = _request("POST", path, {}, capable=True) if capable else _request("POST", path, {})
    return dict(res.get("item") or {})


def update_status(inbox_id: str, status: str, *, role: str = "agent", note: str = "", capable: bool = False) -> dict[str, Any]:
    res = _request(
        "POST",
        f"/api/v1/inbox/{urllib.parse.quote(inbox_id, safe='')}/status",
        {"status": status, "role": role, "note": note},
        **({"capable": True} if capable else {}),
    )
    return dict(res.get("item") or {})


def list_registration() -> list[dict[str, Any]]:
    return list(_request("GET", "/api/v1/inbox/registration", capable=True).get("items") or [])


def claim_registration(inbox_id: str) -> dict[str, Any]:
    path = f"/api/v1/inbox/{urllib.parse.quote(inbox_id, safe='')}/registration/claim"
    return _request("POST", path, {}, capable=True)


def report_registration(inbox_id: str, report: dict[str, Any]) -> dict[str, Any]:
    path = f"/api/v1/inbox/{urllib.parse.quote(inbox_id, safe='')}/registration/report"
    return _request("POST", path, report, capable=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="console-inbox", description="Pull CEO requirements from AgentKit Console.")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List inbox items for this repo")
    p_list.add_argument("--status", default="queued")

    p_claim = sub.add_parser("claim", help="Claim an inbox item (or --next queued item)")
    p_claim.add_argument("inbox_id", nargs="?", default="")
    p_claim.add_argument("--next", action="store_true", help="Claim the oldest queued item")

    p_stat = sub.add_parser("status", help="Update inbox item status")
    p_stat.add_argument("inbox_id")
    p_stat.add_argument("--status", required=True, choices=["in_progress", "needs_info", "rejected", "done"])
    p_stat.add_argument("--role", default="agent")
    p_stat.add_argument("--note", default="")

    args = p.parse_args(argv)
    try:
        if args.cmd == "list":
            print(json.dumps(list_inbox(args.status), indent=2))
            return 0
        if args.cmd == "claim":
            target = args.inbox_id
            if not target and args.next:
                items = list_inbox("queued")
                if not items:
                    print("null")
                    return 0
                target = str(items[-1]["inbox_id"])
            if not target:
                p.error("Provide inbox_id or --next")
            print(json.dumps(claim_item(target), indent=2))
            return 0
        if args.cmd == "status":
            print(json.dumps(update_status(args.inbox_id, args.status, role=args.role, note=args.note), indent=2))
            return 0
    except (RuntimeError, urllib.error.HTTPError, urllib.error.URLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
