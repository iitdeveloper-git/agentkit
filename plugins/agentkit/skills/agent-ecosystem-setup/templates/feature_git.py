# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Task worktrees, the gate run and merging."""

from __future__ import annotations

import fnmatch
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from feature_config import ENFORCEMENT_NAMES, Config
from feature_state import StateError, exclude_from_git

GATE_TIMEOUT = 30 * 60


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if check and res.returncode != 0:
        raise StateError(f"git {' '.join(args)} failed: {(res.stderr or res.stdout).strip()[:400]}")
    return res


def head(cwd: Path) -> str:
    return git(cwd, "rev-parse", "HEAD").stdout.strip()


def worktree_path(root: Path, tid: str) -> Path:
    return root / ".worktrees" / tid


def ensure_worktree(root: Path, tid: str, base: str) -> Path:
    path = worktree_path(root, tid)
    if path.is_dir():
        return path
    exclude_from_git(root, ".worktrees/")
    branch = f"task/{tid}"
    if git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
        git(root, "worktree", "add", str(path), branch)
    else:
        git(root, "worktree", "add", "-b", branch, str(path), base)
    return path


def dirty(cwd: Path, untracked: bool = True) -> str:
    mode = "--untracked-files=all" if untracked else "--untracked-files=no"
    return git(cwd, "status", "--porcelain", mode).stdout.strip()


def commits_ahead(cwd: Path, base: str) -> int:
    return int(git(cwd, "rev-list", "--count", f"{base}..HEAD").stdout)


@dataclass(frozen=True)
class GateResult:
    ok: bool
    commit: str
    output: str
    tested: bool


def run_gate(worktree: Path, cfg: Config) -> GateResult:
    """Run the project's own commands. An agent's word for the result is never used."""
    commit, lines, ok = head(worktree), [], True
    for name, command in (("test", cfg.test_cmd), ("lint", cfg.lint_cmd), ("typecheck", cfg.typecheck_cmd)):
        if not command:
            lines.append(f"{name}: no command configured")
            continue
        try:
            res = subprocess.run(command, shell=True, cwd=worktree, capture_output=True, text=True,
                                 timeout=GATE_TIMEOUT)
            code, out = res.returncode, (res.stdout + res.stderr)[-1500:]
        except subprocess.TimeoutExpired:
            code, out = 124, "timed out"
        lines.append(f"{name}: exit {code}" + (f"\n{out.strip()}" if code else ""))
        ok = ok and code == 0
    return GateResult(ok=ok, commit=commit, output="\n".join(lines), tested=bool(cfg.test_cmd))


class MergeBlocked(Exception):
    """The merge cannot happen yet; it is retried later."""


def uses_pull_requests(cfg: Config) -> bool:
    return cfg.hosting == "github" and cfg.has_ci


def integration_ref(root: Path, cfg: Config) -> str:
    remote = f"origin/{cfg.integration_branch}"
    if uses_pull_requests(cfg) and git(root, "rev-parse", "--verify", "--quiet", remote, check=False).returncode == 0:
        return remote
    return cfg.integration_branch


def may_auto_merge(cfg: Config, risk: str, changed_files: list[str]) -> bool:
    for path in (f.lower() for f in changed_files):
        if path.rsplit("/", 1)[-1] in ENFORCEMENT_NAMES:
            return False
        for guarded in (g.lower() for g in cfg.enforcement_paths):
            if path == guarded or (guarded.endswith("/") and path.startswith(guarded)):
                return False
        if any(fnmatch.fnmatch(path, pattern.lower().replace("**/", "*")) for pattern in cfg.protected_paths):
            return False
    if not cfg.test_cmd or cfg.level == "A":
        return False
    return cfg.mode == "release-approval" or risk == "Low"


def changed_files(worktree: Path, base: str) -> list[str]:
    # -z: otherwise git quotes non-ASCII names and the path guards would miss them
    out = git(worktree, "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD").stdout
    return [name for name in out.split("\0") if name]


# Files that can change what the project's own test or lint command does.
GATE_FILES = ("package.json", "makefile", "conftest.py", "pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg",
              "noxfile.py", "jest.config.js", "jest.config.ts", "vitest.config.ts", "cargo.toml", "go.mod")


def gate_files(worktree: Path, base: str) -> list[str]:
    return [f for f in changed_files(worktree, base) if f.rsplit("/", 1)[-1].lower() in GATE_FILES]


def is_ancestor(cwd: Path, old: str, new: str) -> bool:
    return git(cwd, "merge-base", "--is-ancestor", old, new, check=False).returncode == 0


def merge_base_into_task(worktree: Path, base: str) -> str:
    """Bring the task branch up to date. Returns the conflict text, or '' when clean."""
    res = git(worktree, "merge", "--no-edit", base, check=False)
    if res.returncode == 0:
        return ""
    files = git(worktree, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
    git(worktree, "merge", "--abort", check=False)
    return f"merge conflict with {base} in {', '.join(files) or res.stderr.strip()[:200]}"


def _checkout_of(root: Path, branch: str) -> Path | None:
    current = None
    for line in git(root, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree "):])
        elif line == f"branch refs/heads/{branch}":
            return current
    return None


def merge_local(root: Path, branch: str, commit: str, integration: str) -> None:
    """Fast-forward the integration branch; never overwrites uncommitted work."""
    checkout = _checkout_of(root, integration)
    if checkout:
        res = git(checkout, "merge", "--ff-only", commit, check=False)
        if res.returncode != 0:
            raise MergeBlocked(f"commit or move your own changes in {checkout}: {res.stderr.strip()[:300]}")
        return
    old = git(root, "rev-parse", f"refs/heads/{integration}").stdout.strip()
    if not is_ancestor(root, old, commit):
        raise MergeBlocked(f"{integration} moved; the task will be updated first")
    git(root, "update-ref", "-m", f"feature: merge {branch}", f"refs/heads/{integration}", commit, old)


def _gh(worktree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["gh", *args], cwd=worktree, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MergeBlocked(f"cannot run gh: {exc}") from exc


def merge_pull_request(worktree: Path, branch: str, commit: str, integration: str, title: str) -> str:
    """Returns 'merged' or 'failed'; raises MergeBlocked while checks are pending."""
    git(worktree, "push", "origin", branch)  # before reading: results must be for what we would merge
    view = _gh(worktree, "pr", "view", branch, "--json", "state,headRefOid,statusCheckRollup")
    if view.returncode != 0:
        made = _gh(worktree, "pr", "create", "--base", integration, "--head", branch, "--title", title,
                   "--body", "Opened by the feature engine after its gate, review and test passed.")
        if made.returncode != 0:
            raise MergeBlocked(f"could not open the pull request: {made.stderr.strip()[:300]}")
        raise MergeBlocked("pull request opened; waiting for its checks")
    data = json.loads(view.stdout)
    if data.get("headRefOid") != commit:
        raise MergeBlocked("waiting for the pull request to show the latest commit")
    if data.get("state") == "MERGED":
        git(worktree, "fetch", "origin", integration)
        return "merged"
    if data.get("state") != "OPEN":
        raise MergeBlocked(f"the pull request is {data.get('state')}; reopen it or merge by hand")
    checks = data.get("statusCheckRollup") or []
    results = [c.get("conclusion") or c.get("state") or "" for c in checks]
    if any(r in ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR") for r in results):
        return "failed"
    if not results or not all(r in ("SUCCESS", "NEUTRAL", "SKIPPED") for r in results):
        raise MergeBlocked("waiting for the pull request checks")
    done = _gh(worktree, "pr", "merge", branch, "--merge", "--match-head-commit", commit)
    if done.returncode != 0:
        raise MergeBlocked(f"could not merge the pull request: {done.stderr.strip()[:300]}")
    git(worktree, "fetch", "origin", integration)
    return "merged"
