#!/usr/bin/env bash
# Verify all editor manifests are valid JSON and share the same name + version.
set -euo pipefail
cd "$(dirname "$0")/.."
P=plugins/agentkit
files=("$P/.claude-plugin/plugin.json" "$P/.cursor-plugin/plugin.json" "$P/.antigravity-plugin/plugin.json")
python3 - "${files[@]}" <<'PY'
import json, sys
vals = {}
for f in sys.argv[1:]:
    d = json.load(open(f))
    vals[f] = (d.get("name"), d.get("version"))
    print(f"{f}: name={d.get('name')} version={d.get('version')}")
if len(set(vals.values())) != 1:
    print("ERROR: manifests disagree on name/version"); sys.exit(1)
for m in [".claude-plugin/marketplace.json", ".cursor-plugin/marketplace.json"]:
    json.load(open(m)); print(f"{m}: valid JSON")
print("OK")
PY
