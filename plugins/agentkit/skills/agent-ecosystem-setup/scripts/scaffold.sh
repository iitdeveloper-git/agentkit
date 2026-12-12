#!/usr/bin/env bash
# scaffold.sh — create the agent-ecosystem skeleton in the CURRENT repo.
# Safe: never overwrites existing files, never touches git state.
# Usage: bash <skill-dir>/scripts/scaffold.sh [--dry-run]
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRY=0; [[ "${1:-}" == "--dry-run" ]] && DRY=1

if ! git rev-parse --show-toplevel >/dev/null 2>&1; then
  echo "error: run this from inside a git repository" >&2; exit 1
fi
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

mk() { [[ -d "$1" ]] && return; ((DRY)) && echo "would create dir  $1" || { mkdir -p "$1"; echo "created dir  $1"; }; }
cp_safe() { # src dst
  if [[ -e "$2" ]]; then echo "exists, skipped  $2"; return; fi
  ((DRY)) && echo "would create file $2" || { mkdir -p "$(dirname "$2")"; cp "$1" "$2"; echo "created file $2"; }
}

for d in docs/agent-ecosystem/roles docs/product marketing/drafts scripts/agents \
         tasks/backlog tasks/in-progress tasks/review tasks/waiting-owner tasks/done \
         logs/discussions logs/digest; do mk "$d"; done

cp_safe "$SKILL_DIR/templates/ecosystem.yaml"            ecosystem.yaml
cp_safe "$SKILL_DIR/templates/definition-of-sellable.md" docs/product/definition-of-sellable.md
cp_safe "$SKILL_DIR/templates/task.md"                   tasks/_TEMPLATE.md
cp_safe "$SKILL_DIR/templates/discussion.md"             logs/discussions/_TEMPLATE.md
cp_safe "$SKILL_DIR/templates/role.md"                   docs/agent-ecosystem/roles/_TEMPLATE.md

# Feature engine (/feature) and the telemetry it logs through
exe() { local had=0; [[ -e "$2" ]] && had=1; cp_safe "$1" "$2"; if ((!had && !DRY)); then chmod +x "$2"; fi; }
engine=(feature_config feature_state feature_steps feature_git feature_records)
clash=""
differs() { [[ -e "$2" ]] && ! cmp -s "$1" "$2" && clash="$clash $2"; return 0; }
differs "$SKILL_DIR/templates/feature.py" scripts/agents/feature
differs "$SKILL_DIR/templates/feature-command.md" .claude/commands/feature.md
for m in "${engine[@]}"; do differs "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py"; done
# the logger may already be there from an earlier setup: keep it
for m in telemetry_outbox; do cp_safe "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py"; done
exe "$SKILL_DIR/templates/log_event.py" scripts/agents/log-event
if [[ -n "$clash" ]]; then
  echo "feature engine NOT installed: these files exist and differ:$clash"
  echo "  move them (or compare with $SKILL_DIR/templates/) and run this script again"
else
  for m in "${engine[@]}"; do cp_safe "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py"; done
  exe "$SKILL_DIR/templates/feature.py" scripts/agents/feature
  cp_safe "$SKILL_DIR/templates/feature-command.md" .claude/commands/feature.md
fi

if [[ ! -e docs/agent-ecosystem/decisions.md ]]; then
  ((DRY)) && echo "would create file docs/agent-ecosystem/decisions.md" || {
    { echo "# Decisions log (append-only)"; echo; cat "$SKILL_DIR/templates/decision.md"; } > docs/agent-ecosystem/decisions.md
    echo "created file docs/agent-ecosystem/decisions.md"; }
fi
if [[ ! -e docs/agent-ecosystem/lessons.md ]]; then
  ((DRY)) && echo "would create file docs/agent-ecosystem/lessons.md" || {
    printf '# Lessons log (append-only)\n\n' > docs/agent-ecosystem/lessons.md; echo "created file docs/agent-ecosystem/lessons.md"; }
fi

# git-ignore raw logs and local telemetry outbox (append only if missing)
for pat in "logs/events.jsonl" "logs/dashboard.html" "logs/.checkpoints/" ".agentkit/" ".worktrees/" "__pycache__/"; do
  if ! grep -qxF "$pat" .gitignore 2>/dev/null; then
    ((DRY)) && echo "would add to .gitignore: $pat" || { echo "$pat" >> .gitignore; echo "added to .gitignore: $pat"; }
  fi
done

echo
echo "Skeleton ready. Next: fill ecosystem.yaml, then build scripts/agents/* per references/governance.md."
