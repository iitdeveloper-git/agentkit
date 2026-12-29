# Vendored by AgentKit and tested there: exempt from this project's lint and format rules.
# ruff: noqa
# flake8: noqa
# fmt: off
"""Read the few ecosystem.yaml keys the feature engine needs (stdlib only, fails closed)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    pass


CORE_ROLES = ("product-manager", "manager", "architect", "builder", "reviewer", "tester", "security")
OPTIONAL_ROLES = ("cto", "market-analyst", "sales-marketing", "ui-ux-designer", "docs-writer")
# Always enforced; a project can add paths but cannot remove these.
ENFORCEMENT_PATHS = (
    "scripts/agents/", ".git/hooks/", ".agents/hooks.json", ".claude/settings.json",
    ".github/workflows/", ".github/CODEOWNERS", "AGENTS.md", "ecosystem.yaml",
    # what tells agents how to behave
    ".claude/", ".cursor/", ".agents/", ".husky/", "docs/agent-ecosystem/roles/", "docs/agent-ecosystem/coaching/",
)
# Matched by file name in any folder.
ENFORCEMENT_NAMES = ("agents.md", "claude.md", "gemini.md", ".cursorrules")
# Files that look like secrets always wait for the owner.
PROTECTED_PATHS = (".env", ".env.*", "*/.env", "*/.env.*", "secrets/*", "*/secrets/*", "*.pem", "*.key")


@dataclass(frozen=True)
class Config:
    integration_branch: str
    default_branch: str
    test_cmd: str
    lint_cmd: str
    typecheck_cmd: str
    level: str
    mode: str
    max_builders: int
    max_retries: int
    roles: frozenset[str]
    has_ci: bool
    hosting: str
    enforcement_paths: tuple[str, ...]
    protected_paths: tuple[str, ...]
    hq_required: bool = False
    hq_registration_mode: str = "console"


def _strip_comment(line: str) -> str:
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def _split_items(body: str) -> list[str]:
    items, depth, quote, cur = [], 0, "", ""
    for ch in body:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append(cur)
            cur = ""
            continue
        cur += ch
    return [s.strip() for s in [*items, cur] if s.strip()]


def _value(raw: str) -> object:
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return [_value(v) for v in _split_items(raw[1:-1])]
    if raw.startswith("{") and raw.endswith("}"):
        pairs = (item.partition(":") for item in _split_items(raw[1:-1]))
        return {k.strip(): _value(v) for k, _, v in pairs}
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        inner = raw[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\") if raw[0] == '"' else inner
    if raw[:1] in ("\"", "'", "[", "{"):
        raise ConfigError(f"ecosystem.yaml: unterminated value {raw!r}")
    return raw


def parse_yaml_subset(text: str) -> dict:
    """Top-level keys, one level of nesting, inline lists/maps and `- item` lists."""
    data: dict = {}
    section = subkey = ""
    for line in text.splitlines():
        body = _strip_comment(line).rstrip()
        if not body.strip():
            continue
        if "\t" in body[: len(body) - len(body.lstrip())]:
            raise ConfigError("ecosystem.yaml: tabs are not valid indentation")
        indent = len(body) - len(body.lstrip())
        body = body.strip()
        if body.startswith("- "):
            if indent > 0 and section and subkey:
                if not isinstance(data[section].get(subkey), list):
                    data[section][subkey] = []
                data[section][subkey].append(_value(body[2:]))
            continue
        key, sep, value = body.partition(":")
        if not sep:
            continue
        if indent == 0:
            section, subkey = key.strip(), ""
            data[section] = _value(value) if value.strip() else {}
        elif indent == 2 and isinstance(data.get(section), dict):
            subkey = key.strip()
            data[section][subkey] = _value(value) if value.strip() else {}
    return data


def read_hq_required(data: dict) -> bool:
    """A malformed HQ policy never silently disables the gate."""
    block = data.get("hq", {})
    if not isinstance(block, dict):
        raise ConfigError("ecosystem.yaml: hq must be a mapping")
    value = block.get("required", "false")
    if not isinstance(value, str) or value.strip().lower() not in ("true", "false"):
        raise ConfigError("ecosystem.yaml: hq.required must be true or false")
    return value.strip().lower() == "true"


def read_hq_registration_mode(data: dict) -> str:
    required = read_hq_required(data)
    mode = data.get("hq", {}).get("registration_mode", "console")
    if not isinstance(mode, str) or mode not in ("console", "agent"):
        raise ConfigError("ecosystem.yaml: hq.registration_mode must be console or agent")
    if mode == "agent" and not required:
        raise ConfigError("ecosystem.yaml: hq.registration_mode: agent requires hq.required: true")
    return mode


def load_config(root: Path) -> Config:
    path = root / "ecosystem.yaml"
    try:
        data = parse_yaml_subset(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read ecosystem.yaml: {exc}") from exc

    def section(name: str, required: bool = False) -> dict:
        value = data.get(name)
        if not isinstance(value, dict):
            if required or value is not None:
                hint = " (pre-v1.3.0 config? Run scaffold.sh --upgrade)" if required else ""
                raise ConfigError(f"ecosystem.yaml: section '{name}' is missing or not a mapping{hint}")
            return {}
        return value

    project, commands = section("project", True), section("commands", True)
    autonomy, hosting, caps = section("autonomy"), section("hosting"), section("capabilities")
    guardrails = section("guardrails")

    def number(key: str, default: int) -> int:
        try:
            value = int(autonomy.get(key, default))
        except (TypeError, ValueError):
            raise ConfigError(f"ecosystem.yaml: autonomy.{key} must be a whole number") from None
        if value < 1:
            raise ConfigError(f"ecosystem.yaml: autonomy.{key} must be at least 1")
        return value

    level = str(autonomy.get("level") or "A")
    mode = str(autonomy.get("mode") or "gated")
    if level not in ("A", "B", "C") or mode not in ("gated", "release-approval"):
        raise ConfigError(f"ecosystem.yaml: unknown autonomy level/mode {level!r}/{mode!r}")

    enabled = data.get("roles_enabled")
    roles = frozenset(enabled if isinstance(enabled, list) else OPTIONAL_ROLES) | frozenset(CORE_ROLES)
    ci = caps.get("ci")
    extra = guardrails.get("enforcement_paths")
    secrets = guardrails.get("protected_paths")

    integration = str(project.get("integration_branch") or "dev")
    default = str(project.get("default_branch") or "main")
    if integration in (default, "main", "master"):
        raise ConfigError(f"ecosystem.yaml: project.integration_branch is '{integration}'; the engine never merges "
                          "into the default branch, so set a separate one such as 'dev'")

    return Config(
        integration_branch=integration,
        default_branch=default,
        test_cmd=str(commands.get("test") or ""),
        lint_cmd=str(commands.get("lint") or ""),
        typecheck_cmd=str(commands.get("typecheck") or ""),
        level=level,
        mode=mode,
        max_builders=number("max_parallel_builders", 3),
        max_retries=number("max_retries_per_task", 3),
        roles=roles,
        has_ci=isinstance(ci, dict) and ci.get("state") == "present",
        hosting=str(hosting.get("provider") or "none"),
        enforcement_paths=tuple(dict.fromkeys([*ENFORCEMENT_PATHS, *(extra if isinstance(extra, list) else [])])),
        protected_paths=tuple(dict.fromkeys([*PROTECTED_PATHS, *(secrets if isinstance(secrets, list) else [])])),
        hq_required=read_hq_required(data),
        hq_registration_mode=read_hq_registration_mode(data),
    )
