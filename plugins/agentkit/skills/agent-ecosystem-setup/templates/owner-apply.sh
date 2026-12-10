#!/usr/bin/env bash
# owner-apply.sh: TEMPLATE for owner-applied changes to enforcement paths.
# Follows the Owner Script Standard (references/lessons-from-production.md §3).
#
# The agent copies this to /tmp/owner-apply-N.sh, fills in the EDITS section,
# and self-verifies it BEFORE showing it to the owner:
#   1. bash -n /tmp/owner-apply-N.sh && shellcheck /tmp/owner-apply-N.sh
#   2. Two-pass dry run in a clone with no remote:
#        git clone -q "$REPO" /tmp/owner-dryrun && git -C /tmp/owner-dryrun remote remove origin
#        git -C /tmp/owner-dryrun checkout -q "$BRANCH"
#        OWNER_REPO_DIR=/tmp/owner-dryrun OWNER_AUTO_YES=1 bash /tmp/owner-apply-N.sh   # pass 1
#        OWNER_REPO_DIR=/tmp/owner-dryrun OWNER_AUTO_YES=1 bash /tmp/owner-apply-N.sh   # pass 2 = idempotency
#   3. Show the owner: the script, the shellcheck result and both dry-run outputs.
#
# Rules: quoted heredocs only; values reach Python via env vars; checked
# replacements; idempotent; no --force; never push to protected branches;
# never read .env; owner identity for commits.
set -euo pipefail

REPO_DIR="${OWNER_REPO_DIR:-/path/to/repo}"
EXPECTED_BRANCH="${OWNER_BRANCH:-chore/agent-ecosystem}"
OWNER_EMAIL="${OWNER_EMAIL:-you@example.com}"
AUTO_YES="${OWNER_AUTO_YES:-0}"
CHANGE_REASON="owner: <describe why>"
COMMIT_MSG="chore(ecosystem): <describe change>"
# Files this script is allowed to change and commit (explicit list, no `git add -A`).
FILES=(
  "path/to/file"
)

confirm() {
  local prompt="$1"
  if [[ "$AUTO_YES" == "1" ]]; then
    echo "$prompt Proceed? (y/N) y [auto]"
    return 0
  fi
  local ans
  read -r -p "$prompt Proceed? (y/N) " ans
  case "$ans" in
    [yY]|[yY][eE][sS]) ;;
    *) echo "Aborted by user."; exit 1 ;;
  esac
}

cd "$REPO_DIR"
current_branch="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$current_branch" != "$EXPECTED_BRANCH" ]]; then
  echo "ERROR: expected branch $EXPECTED_BRANCH, got $current_branch" >&2
  exit 1
fi
case "$current_branch" in
  main|dev) echo "ERROR: refusing to run on protected branch $current_branch" >&2; exit 1 ;;
esac

echo "=== STEP 1: apply edits to the working tree ==="
echo "Will change: ${FILES[*]}"
confirm "Apply edits?"

PYTHON_BIN="python3"
[[ -x .venv/bin/python ]] && PYTHON_BIN=".venv/bin/python"
"$PYTHON_BIN" - <<'PY'
import os
import subprocess
from pathlib import Path


def must_replace(txt: str, old: str, new: str, label: str) -> str:
    """Exact, checked, idempotent replacement. Deletions use new=''."""
    if new and new in txt:
        return txt  # already applied
    if old not in txt:
        if not new:
            return txt  # deletion already applied
        raise SystemExit(f"ERROR: [{label}] target text not found; refusing silent no-op.")
    return txt.replace(old, new, 1)


# ---------------- EDITS (fill in) ----------------
# Example:
# p = Path("path/to/file")
# s = p.read_text(encoding="utf-8")
# s = must_replace(s, "old text", "new text", "describe edit")
# p.write_text(s, encoding="utf-8")

# ---------------- VERIFY (fill in) ----------------
# Real-result checks, e.g.:
# subprocess.run(["python3", "-m", "py_compile", "scripts/agents/guard-check"], check=True)
# r = subprocess.run(["scripts/agents/guard-check", "--command", "git push origin main"],
#                    capture_output=True, text=True)
# assert r.returncode != 0 and "protected branch 'main'" in r.stderr, r.stderr
print("edits + verification passed")
PY

echo "=== STEP 2: review the diff ==="
git --no-pager diff --stat
git --no-pager diff
if [[ -z "$(git status --porcelain -- "${FILES[@]}")" ]]; then
  echo "Nothing to commit (already applied). Idempotent re-run OK."
  exit 0
fi

actual_email="$(git config user.email || true)"
if [[ "$actual_email" != "$OWNER_EMAIL" ]]; then
  echo "ERROR: git user.email is '$actual_email', expected owner '$OWNER_EMAIL'" >&2
  exit 1
fi

confirm "Commit these changes as the owner?"
export AGENT_ENFORCEMENT_APPROVED=1
export AGENT_ENFORCEMENT_REASON="$CHANGE_REASON"
git add -- "${FILES[@]}"
git commit -m "$COMMIT_MSG"

if git remote get-url origin >/dev/null 2>&1; then
  confirm "Push $current_branch to origin?"
  git push origin "$current_branch"
else
  echo "No origin remote (dry-run clone); skipping push."
fi
echo "Done."
