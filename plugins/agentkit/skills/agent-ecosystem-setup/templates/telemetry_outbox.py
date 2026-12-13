#!/usr/bin/env python3
# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Stdlib-only telemetry outbox, redaction, attribution, and locking helpers for AgentKit."""

from __future__ import annotations

import fcntl
import functools
import json
import math
import os
import re
import socket
import sqlite3
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SECRET_PATTERNS = [
    re.compile(r"\b(?:sk|pk|ak|tok|key)_[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_.-]{6,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?i)(api_key|secret|password|token|pepper|fernet)([\"'\s:=]+)[^\s\"']{6,}"),
]


MAX_PROJECT_PATTERNS = 20
MAX_PATTERN_LENGTH = 200
_REPO_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _yaml_scalar(text: str) -> str:
    """One YAML scalar: single-quoted, double-quoted or plain, with a trailing ' # comment' dropped."""
    t = text.strip()
    if t.startswith("'"):
        out, i = "", 1
        while i < len(t):
            if t[i] == "'":
                if t[i + 1:i + 2] == "'":
                    out, i = out + "'", i + 2
                    continue
                return out
            out, i = out + t[i], i + 1
        return out
    if t.startswith('"'):
        end = 1
        while end < len(t) and not (t[end] == '"' and t[end - 1] != "\\"):
            end += 1
        try:
            return str(json.loads(t[:end + 1]))
        except ValueError:
            return t[1:end]
    return t.split(" #", 1)[0].strip()


def parse_project_telemetry(text: str) -> dict[str, Any]:
    """Read telemetry.repo_id and telemetry.extra_secret_patterns from ecosystem.yaml text (stdlib, no YAML library)."""
    repo_id, patterns = "", []
    in_block = in_list = False
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace():
            in_block, in_list = raw.split(":", 1)[0].strip() == "telemetry" and ":" in raw, False
            continue
        if not in_block:
            continue
        line = raw.strip()
        if in_list and line.startswith("- "):
            patterns.append(_yaml_scalar(line[2:]))
            continue
        in_list = False
        key, _, value = line.partition(":")
        if key.strip() == "repo_id":
            candidate = _yaml_scalar(value)
            repo_id = candidate if _REPO_ID_RE.match(candidate) else ""
        elif key.strip() == "extra_secret_patterns" and not value.split("#", 1)[0].strip():
            in_list = True
    return {"repo_id": repo_id, "patterns": patterns}


@functools.lru_cache(maxsize=1)
def project_telemetry() -> dict[str, Any]:
    """Per-project settings from the main checkout's ecosystem.yaml; empty when absent or unreadable."""
    try:
        root = resolve_main_root(Path(__file__).resolve().parents[2])
        return parse_project_telemetry((root / "ecosystem.yaml").read_text(encoding="utf-8"))
    except Exception:
        return {"repo_id": "", "patterns": []}


def default_repo_id(fallback: str) -> str:
    """AGENT_REPO, else telemetry.repo_id from ecosystem.yaml, else the given fallback (the folder name)."""
    return os.environ.get("AGENT_REPO") or project_telemetry()["repo_id"] or fallback


def _compile_all(items: list[str]) -> list[re.Pattern[str]]:
    out: list[re.Pattern[str]] = []
    for pat in items:
        pat = pat.strip()
        if pat and len(pat) <= MAX_PATTERN_LENGTH:
            try:
                out.append(re.compile(pat))
            except re.error:
                continue
    return out


def _extra_secret_patterns() -> list[re.Pattern[str]]:
    raw = os.environ.get("AGENTKIT_EXTRA_SECRET_PATTERNS", "").strip()
    from_env = raw.split(";;") if raw else []
    return _compile_all(from_env) + _compile_all(project_telemetry()["patterns"][:MAX_PROJECT_PATTERNS])


TELEMETRY_TYPES = {"hook_pretooluse", "hook_posttooluse", "session_start", "session_stop", "subagent_stop"}
SAFE_TASK_RE = re.compile(r"^[A-Za-z0-9._-]+$")
ALLOWED_EVENT_FIELDS = (
    "schema_version",
    "event_id",
    "ts",
    "repo",
    "machine_id",
    "session_id",
    "parent_session_id",
    "runtime",
    "model",
    "agent",
    "parent_agent",
    "task_id",
    "event_type",
    "tool",
    "summary",
    "files",
    "result",
    "tokens_estimate",
    "tokens_status",
    "cost_usd",
)


def resolve_main_root(script_root: Path) -> Path:
    """Resolve shared main repository root from cwd (root/subdir/worktree) or git-common-dir."""
    for start in (Path.cwd().resolve(), script_root.resolve()):
        for cur in (start, *start.parents):
            dot_git = cur / ".git"
            if dot_git.is_dir():
                return cur
            if dot_git.is_file():
                try:
                    line = dot_git.read_text(encoding="utf-8").strip()
                    if line.startswith("gitdir:"):
                        gitdir = Path(line.split(":", 1)[1].strip())
                        if not gitdir.is_absolute():
                            gitdir = (cur / gitdir).resolve()
                        cf = gitdir / "commondir"
                        if cf.is_file():
                            return (gitdir / cf.read_text(encoding="utf-8").strip()).resolve().parent
                except Exception:
                    pass
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if out:
            return Path(out).resolve().parent
    except Exception:
        pass
    return script_root


def is_telemetry_type(event_type: str) -> bool:
    return event_type in TELEMETRY_TYPES or event_type.startswith("hook_")


def redact(text: str) -> str:
    out = text
    for pat in SECRET_PATTERNS:
        if pat.groups == 2:  # keyword pattern: keep the field name
            out = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    for pat in _extra_secret_patterns():
        out = pat.sub("[REDACTED]", out)
    return out


def sanitize_event(raw_event: dict[str, Any]) -> dict[str, Any]:
    """Enforce metadata allowlist and redact strings before storing to JSONL or SQLite."""
    clean: dict[str, Any] = {}
    for k in ALLOWED_EVENT_FIELDS:
        v = raw_event.get(k)
        if k == "cost_usd":
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and float(v) >= 0.0:
                clean[k] = float(v)
            else:
                clean[k] = None
        elif isinstance(v, str):
            clean[k] = redact(v)
        elif isinstance(v, list):
            clean[k] = [redact(str(x)) for x in v[:20]]
        else:
            clean[k] = v
    return clean


def machine_id() -> str:
    return os.environ.get("AGENT_MACHINE_ID") or socket.gethostname().split(".")[0]


def load_session_roles(roles_file: Path) -> dict[str, dict[str, Any]]:
    if not roles_file.exists():
        return {}
    try:
        data = json.loads(roles_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_session_role(
    roles_file: Path,
    lock_file: Path,
    session_id: str,
    role: str,
    task_id: str,
    model: str,
    runtime: str,
    parent_session_id: str | None,
    parent_role: str | None,
) -> None:
    if not session_id or role in {"", "unknown"}:
        return
    try:
        roles_file.parent.mkdir(parents=True, exist_ok=True)
        with lock_file.open("a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            try:
                roles = load_session_roles(roles_file)
                roles[session_id] = {
                    "role": role,
                    "task_id": task_id,
                    "model": model,
                    "runtime": runtime,
                    "parent_session_id": parent_session_id,
                    "parent_role": parent_role,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                if len(roles) > 200:
                    sorted_items = sorted(roles.items(), key=lambda kv: str(kv[1].get("updated_at", "")))
                    roles = dict(sorted_items[-200:])
                tmp_path = roles_file.with_name(f"{roles_file.name}.tmp.{os.getpid()}")
                tmp_path.write_text(json.dumps(roles, indent=2), encoding="utf-8")
                os.replace(tmp_path, roles_file)
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass


def open_wal_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=0.05)
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=50;")
    return conn


MISTAKE_CATEGORIES = (
    "untested-output", "wrong-contract", "unsafe-shortcut", "vacuous-check",
    "process-violation", "scope-creep", "security", "regression",
)
MISTAKE_SEVERITIES = ("low", "medium", "high", "critical")
MISTAKES_SCHEMA = """
CREATE TABLE IF NOT EXISTS mistakes (
    mistake_id TEXT PRIMARY KEY, schema_version TEXT NOT NULL, ts TEXT NOT NULL, repo TEXT NOT NULL,
    machine_id TEXT NOT NULL, agent TEXT NOT NULL, model TEXT NOT NULL, runtime TEXT NOT NULL,
    task_id TEXT NOT NULL, category TEXT NOT NULL, severity TEXT NOT NULL, files_json TEXT,
    caught_by TEXT NOT NULL, description TEXT NOT NULL, check_added TEXT,
    synced INTEGER NOT NULL DEFAULT 0, synced_at TEXT)
"""
# Console limits (agentkit-console ingest.py); anything longer would make it reject the whole request.
_MISTAKE_CAPS = {"agent": 64, "model": 128, "task": 128, "caught_by": 128, "check_added": 256, "description": 2000}
MAX_MISTAKES_PER_REQUEST = 50


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY,
            schema_version TEXT NOT NULL,
            ts TEXT NOT NULL,
            repo TEXT NOT NULL,
            machine_id TEXT NOT NULL,
            session_id TEXT,
            parent_session_id TEXT,
            runtime TEXT,
            model TEXT,
            agent TEXT NOT NULL,
            parent_agent TEXT,
            task_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            tool TEXT,
            summary TEXT,
            files_json TEXT,
            result TEXT,
            tokens_estimate INTEGER DEFAULT 0,
            tokens_status TEXT,
            cost_usd REAL,
            synced INTEGER NOT NULL DEFAULT 0,
            synced_at TEXT
        )
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
    for col, col_type in (("tokens_status", "TEXT"), ("cost_usd", "REAL")):
        if col not in cols:
            try:
                conn.execute(f"ALTER TABLE events ADD COLUMN {col} {col_type}")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise


def insert_event_row(conn: sqlite3.Connection, clean: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO events (
            event_id, schema_version, ts, repo, machine_id, session_id, parent_session_id,
            runtime, model, agent, parent_agent, task_id, event_type, tool, summary,
            files_json, result, tokens_estimate, tokens_status, cost_usd, synced
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (
            clean["event_id"],
            clean["schema_version"],
            clean["ts"],
            clean["repo"],
            clean["machine_id"],
            clean["session_id"],
            clean["parent_session_id"],
            clean["runtime"],
            clean["model"],
            clean["agent"],
            clean["parent_agent"],
            clean["task_id"],
            clean["event_type"],
            clean["tool"],
            clean["summary"],
            json.dumps(clean["files"]),
            clean["result"],
            int(clean.get("tokens_estimate") or 0),
            clean.get("tokens_status"),
            clean.get("cost_usd"),
        ),
    )


def append_event(events_file: Path, db_path: Path, raw_event: dict[str, Any]) -> dict[str, Any]:
    clean = sanitize_event(raw_event)
    events_file.parent.mkdir(parents=True, exist_ok=True)
    with events_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(clean, ensure_ascii=False) + "\n")
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with open_wal_db(db_path) as conn:
            init_db(conn)
            insert_event_row(conn, clean)
    except (sqlite3.OperationalError, Exception):
        pass
    return clean


def prune_old_rows(conn: sqlite3.Connection, retention_days: int = 14, remote_configured: bool = False) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    if remote_configured:
        cur = conn.execute("DELETE FROM events WHERE synced = 1 AND synced_at < ?", (cutoff,))
    else:
        cur = conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
    return cur.rowcount or 0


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


def resolve_console_credentials(repo_hint: str = "") -> tuple[str, str]:
    url = os.environ.get("AGENTKIT_CONSOLE_URL", "").strip().rstrip("/")
    token = os.environ.get("AGENTKIT_INGEST_TOKEN", "").strip()
    if url and token:
        return url, token
    if token and not url:
        return "", token
    creds_env = os.environ.get("AGENTKIT_CREDENTIALS_FILE", "").strip()
    creds_path = Path(creds_env) if creds_env else (Path.home() / ".agentkit" / "credentials")
    if creds_path.exists():
        try:
            data = json.loads(creds_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not url:
                    url = str(data.get("console_url", "")).strip().rstrip("/")
                if not token:
                    tokens = data.get("tokens")
                    if isinstance(tokens, dict):
                        candidates = [c for c in (repo_hint, _repo_id_from_cwd(), Path.cwd().name) if c]
                        for key in candidates:
                            entry = tokens.get(key)
                            if isinstance(entry, str) and entry.strip():
                                token = entry.strip()
                                break
                            if isinstance(entry, dict):
                                t = str(entry.get("token", "")).strip()
                                if t:
                                    token = t
                                    break
                if token and not url:
                    url = DEFAULT_CONSOLE_URL
        except (OSError, json.JSONDecodeError):
            pass
    return url, token


def reconcile_jsonl(events_file: Path, db_path: Path, retention_days: int = 14, default_repo: str = "app") -> int:
    if not events_file.exists():
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    url, token = resolve_console_credentials(default_repo)
    remote_configured = bool(url and token)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    inserted = 0
    with open_wal_db(db_path) as conn:
        init_db(conn)
        for line in events_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict) or not rec.get("event_id"):
                continue
            ts_val = str(rec.get("ts", ""))
            if not remote_configured and ts_val and ts_val < cutoff:
                continue
            clean = sanitize_event({
                "schema_version": rec.get("schema_version", "1.0"),
                "event_id": rec["event_id"],
                "ts": ts_val,
                "repo": rec.get("repo", default_repo),
                "machine_id": rec.get("machine_id", machine_id()),
                "session_id": rec.get("session_id", ""),
                "parent_session_id": rec.get("parent_session_id"),
                "runtime": rec.get("runtime", ""),
                "model": rec.get("model", ""),
                "agent": rec.get("agent", "unknown"),
                "parent_agent": rec.get("parent_agent"),
                "task_id": rec.get("task_id", "unassigned"),
                "event_type": rec.get("event_type", "tool_call"),
                "tool": rec.get("tool", ""),
                "summary": rec.get("summary", ""),
                "files": rec.get("files") or [],
                "result": rec.get("result", "ok"),
                "tokens_estimate": rec.get("tokens_estimate", 0),
                "tokens_status": rec.get("tokens_status"),
                "cost_usd": rec.get("cost_usd"),
            })
            try:
                before = conn.total_changes
                insert_event_row(conn, clean)
                if conn.total_changes > before:
                    inserted += 1
                elif clean.get("tokens_status") is not None or clean.get("cost_usd") is not None:
                    conn.execute(
                        """
                        UPDATE events
                        SET tokens_status = COALESCE(tokens_status, ?),
                            cost_usd = COALESCE(cost_usd, ?)
                        WHERE event_id = ? AND (tokens_status IS NULL OR cost_usd IS NULL)
                        """,
                        (clean.get("tokens_status"), clean.get("cost_usd"), clean["event_id"]),
                    )
            except (sqlite3.Error, ValueError, TypeError):
                continue
    return inserted


def is_safe_console_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https" and parsed.netloc:
        return True
    if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        return True
    return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def flush_outbox(
    db_path: Path,
    lock_file: Path,
    batch_size: int = 50,
    timeout_s: float = 1.5,
    retention_days: int = 14,
) -> int:
    if not db_path.exists():
        return 0
    url, token = resolve_console_credentials()
    remote_ok = bool(url and token and is_safe_console_url(url))
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with lock_file.open("a+", encoding="utf-8") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with open_wal_db(db_path) as conn:
                    conn.row_factory = sqlite3.Row
                    init_db(conn)
                    if not remote_ok:
                        prune_old_rows(conn, retention_days=retention_days, remote_configured=False)
                        return 0
                    rows = conn.execute(
                        "SELECT * FROM events WHERE synced = 0 ORDER BY ts ASC LIMIT ?",
                        (batch_size,),
                    ).fetchall()
                    mrows = _mistakes_for_sync(conn, min(batch_size, MAX_MISTAKES_PER_REQUEST))
                    if not rows and not mrows:
                        prune_old_rows(conn, retention_days=retention_days, remote_configured=True)
                        return 0
                    payload = {
                        "schema_version": "1.0",
                        "repo": (rows or mrows)[0]["repo"],
                        "machine_id": machine_id(),
                        "events": [
                            {
                                "schema_version": r["schema_version"],
                                "event_id": r["event_id"],
                                "ts": r["ts"],
                                "repo": r["repo"],
                                "machine_id": r["machine_id"],
                                "session_id": r["session_id"],
                                "parent_session_id": r["parent_session_id"],
                                "runtime": r["runtime"],
                                "model": r["model"],
                                "agent": r["agent"],
                                "parent_agent": r["parent_agent"],
                                "task_id": r["task_id"],
                                "event_type": r["event_type"],
                                "tool": r["tool"],
                                "summary": r["summary"],
                                "files": json.loads(r["files_json"] or "[]"),
                                "result": r["result"],
                                "tokens_estimate": r["tokens_estimate"],
                                "tokens_status": r["tokens_status"],
                                "cost_usd": r["cost_usd"],
                            }
                            for r in rows
                        ],
                        "mistakes": [_mistake_payload(r) for r in mrows],
                    }
                    req = urllib.request.Request(
                        f"{url}/api/v1/ingest",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": f"Bearer {token}",
                        },
                        method="POST",
                    )
                    opener = urllib.request.build_opener(_NoRedirectHandler())
                    with opener.open(req, timeout=timeout_s) as resp:
                        if 200 <= resp.status < 300:
                            now = datetime.now(timezone.utc).isoformat()
                            confirmed = _confirmed_mistakes(resp)
                            ids = [(now, r["event_id"]) for r in rows]
                            conn.executemany("UPDATE events SET synced = 1, synced_at = ? WHERE event_id = ?", ids)
                            if mrows and confirmed >= len(mrows):
                                conn.executemany("UPDATE mistakes SET synced = 1, synced_at = ? WHERE mistake_id = ?",
                                                 [(now, r["mistake_id"]) for r in mrows])
                            prune_old_rows(conn, retention_days=retention_days, remote_configured=True)
                            return len(rows)
            finally:
                fcntl.flock(lk.fileno(), fcntl.LOCK_UN)
    except Exception:
        return 0
    return 0


def _mistakes_for_sync(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    try:
        conn.execute(MISTAKES_SCHEMA)
        rows = conn.execute("SELECT * FROM mistakes WHERE synced = 0 ORDER BY ts ASC LIMIT ?", (limit,)).fetchall()
    except sqlite3.Error:
        return []
    # Rows the Console would refuse (unknown category/severity) are never sent, so they cannot block the rest.
    return [r for r in rows if r["category"] in MISTAKE_CATEGORIES and r["severity"] in MISTAKE_SEVERITIES]


def _mistake_payload(r: sqlite3.Row) -> dict:
    out = {
        "mistake_id": r["mistake_id"], "schema_version": r["schema_version"], "ts": r["ts"], "repo": r["repo"],
        "machine_id": r["machine_id"], "runtime": r["runtime"], "category": r["category"],
        "severity": r["severity"], "files": [str(f)[:300] for f in json.loads(r["files_json"] or "[]")[:20]],
        "agent": r["agent"], "model": r["model"], "task": r["task_id"], "caught_by": r["caught_by"],
        "description": r["description"], "check_added": r["check_added"] or "",
    }
    for key, cap in _MISTAKE_CAPS.items():
        out[key] = str(out[key] or "")[:cap]
    return out


def _confirmed_mistakes(resp: object) -> int:
    """How many mistakes the Console says it stored; 0 for a Console that predates mistakes."""
    try:
        body = json.loads(resp.read().decode("utf-8"))  # type: ignore[attr-defined]
        value = body.get("mistakes_accepted")
        return value if isinstance(value, int) and not isinstance(value, bool) else 0
    except Exception:
        return 0


def acquire_dash_lock(lock_path: Path, stale_seconds: float = 120.0) -> bool:
    """Acquire atomic O_EXCL lock for debounced dashboard rebuilds."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            return True
        except FileExistsError:
            try:
                st = lock_path.stat()
                if time.time() - st.st_mtime > stale_seconds:
                    lock_path.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            except Exception:
                return False
            return False
        except Exception:
            return False
    return False
