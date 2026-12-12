"""Task worktrees, the gate run and merging."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from feature_config import Config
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
