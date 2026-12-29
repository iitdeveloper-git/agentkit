#!/usr/bin/env bash
# scaffold.sh — create or upgrade the agent-ecosystem skeleton in the CURRENT repo.
# Safe: by default never overwrites existing files and never touches git state.
# Usage: bash <skill-dir>/scripts/scaffold.sh [--dry-run] [--upgrade]
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRY=0
UPGRADE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --upgrade) UPGRADE=1 ;;
    *) echo "error: unknown flag: $arg" >&2; exit 2 ;;
  esac
done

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
BACKUP_DIR=".agentkit/upgrade-backup/$(date -u +%Y%m%dT%H%M%SZ)"
cp_upgrade() { # src dst [executable]
  local src="$1" dst="$2" is_exe="${3:-0}"
  if [[ ! -e "$dst" ]]; then
    cp_safe "$src" "$dst"
    if [[ "$is_exe" == "1" ]] && ((!DRY)); then chmod +x "$dst"; fi
    return
  fi
  if cmp -s "$src" "$dst"; then
    echo "up-to-date       $dst"
    return
  fi
  if ((DRY)); then
    echo "would upgrade    $dst (backup -> $BACKUP_DIR/$dst)"
  else
    mkdir -p "$BACKUP_DIR/$(dirname "$dst")" "$(dirname "$dst")"
    cp "$dst" "$BACKUP_DIR/$dst"
    cp "$src" "$dst"
    if [[ "$is_exe" == "1" ]]; then chmod +x "$dst"; fi
    echo "upgraded         $dst (backup -> $BACKUP_DIR/$dst)"
  fi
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
engine=(feature_config feature_state feature_steps feature_git feature_records feature_inbox feature_hq console_inbox watch_state watch_runner watch_inbox)
if ((UPGRADE)); then
  for m in "${engine[@]}" telemetry_outbox; do cp_upgrade "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py" 0; done
  cp_upgrade "$SKILL_DIR/templates/feature.py" scripts/agents/feature 1
  cp_upgrade "$SKILL_DIR/templates/log_event.py" scripts/agents/log-event 1
  cp_upgrade "$SKILL_DIR/templates/console_inbox.py" scripts/agents/console-inbox 1
  cp_upgrade "$SKILL_DIR/templates/log_mistake.py" scripts/agents/log-mistake 1
  cp_upgrade "$SKILL_DIR/templates/watch_inbox.py" scripts/agents/watch-inbox 1
  cp_upgrade "$SKILL_DIR/templates/feature-command.md" .claude/commands/feature.md 0
  if [[ -f ecosystem.yaml ]]; then
    python3 - "$ROOT" "$DRY" <<'PY'
import pathlib, sys
root, dry = pathlib.Path(sys.argv[1]), sys.argv[2] == "1"
eco = root / "ecosystem.yaml"
text = eco.read_text(encoding="utf-8")
has_key = lambda k: any(ln.startswith(f"{k}:") for ln in text.splitlines())
added = []
additions = []
if not has_key("project"):
    added.append("project")
    additions.append(
        f"\nproject:\n  name: {root.name}\n  default_branch: main\n  integration_branch: dev\n"
    )
if not has_key("commands"):
    added.append("commands")
    additions.append(
        '\ncommands:\n  test: ""\n  lint: ""\n  typecheck: ""\n'
    )
if added:
    if dry:
        print(f"would upgrade    ecosystem.yaml (add missing sections: {', '.join(added)})")
    else:
        eco.write_text(text.rstrip() + "\n" + "".join(additions), encoding="utf-8")
        print(f"upgraded         ecosystem.yaml (added missing sections: {', '.join(added)})")
else:
    print("up-to-date       ecosystem.yaml")
PY
  fi
else
  clash=""
  differs() { [[ -e "$2" ]] && ! cmp -s "$1" "$2" && clash="$clash $2"; return 0; }
  differs "$SKILL_DIR/templates/feature.py" scripts/agents/feature
  differs "$SKILL_DIR/templates/watch_inbox.py" scripts/agents/watch-inbox
  differs "$SKILL_DIR/templates/feature-command.md" .claude/commands/feature.md
  for m in "${engine[@]}"; do differs "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py"; done
  # the logger may already be there from an earlier setup: keep it
  for m in telemetry_outbox; do cp_safe "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py"; done
  exe "$SKILL_DIR/templates/log_event.py" scripts/agents/log-event
  exe "$SKILL_DIR/templates/console_inbox.py" scripts/agents/console-inbox
  exe "$SKILL_DIR/templates/log_mistake.py" scripts/agents/log-mistake
  if [[ -n "$clash" ]]; then
    echo "feature engine NOT installed: these files exist and differ:$clash"
    echo "  move them (or run with --upgrade after reviewing) and run this script again"
  else
    for m in "${engine[@]}"; do cp_safe "$SKILL_DIR/templates/$m.py" "scripts/agents/$m.py"; done
    exe "$SKILL_DIR/templates/feature.py" scripts/agents/feature
    exe "$SKILL_DIR/templates/watch_inbox.py" scripts/agents/watch-inbox
    cp_safe "$SKILL_DIR/templates/feature-command.md" .claude/commands/feature.md
  fi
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

# Ensure .claude/commands/feature.md is not hidden by a host repo's .gitignore
if [[ -e .claude/commands/feature.md ]] && git check-ignore -q .claude/commands/feature.md 2>/dev/null; then
  if ((DRY)); then
    echo "would un-ignore .claude/commands/feature.md in .gitignore"
  else
    for pat in "!.claude/" ".claude/*" "!.claude/commands/" ".claude/commands/*" "!.claude/commands/feature.md"; do
      if ! grep -qxF "$pat" .gitignore 2>/dev/null; then
        echo "$pat" >> .gitignore
      fi
    done
    echo "un-ignored .claude/commands/feature.md in .gitignore"
  fi
fi

echo
echo "Skeleton ready. Next: fill ecosystem.yaml, then build scripts/agents/* per references/governance.md."
