#!/usr/bin/env python3
"""Apply infra/firewall/rules.json to the linked Vercel project through the Vercel CLI.

Dry run by default: prints the commands. `--apply` runs them (changes are staged as drafts
and do not affect traffic), and `--publish` then runs `firewall publish`, which shows the staged
changes and asks for confirmation (`firewall diff` shows them too). Both need a linked project and a
logged-in CLI, which this repository never sets up on its own.

    python3 infra/firewall/apply.py            # print commands
    python3 infra/firewall/apply.py --apply    # stage rules
    python3 infra/firewall/apply.py --apply --publish
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

RULES = Path(__file__).with_name("rules.json")
CLI = ["npx", "vercel@latest"]


def commands(rules: dict[str, object]) -> list[list[str]]:
    out: list[list[str]] = []
    for rule in rules.get("cli_rules", []):  # type: ignore[union-attr]
        assert isinstance(rule, dict)
        cmd = [*CLI, "firewall", "rules", "add", rule["name"]]
        for condition in rule["conditions"]:
            cmd += ["--condition", json.dumps(condition, separators=(",", ":"))]
        cmd += ["--action", rule["action"]]
        limit = rule.get("rate_limit")
        if limit:
            cmd += [
                "--rate-limit-window", str(limit["window_seconds"]),
                "--rate-limit-requests", str(limit["requests"]),
                "--rate-limit-keys", ",".join(limit["keys"]),
                "--rate-limit-action", limit["action"],
            ]
        cmd.append("--yes")
        out.append(cmd)
    for ruleset in rules.get("managed_rulesets", []):  # type: ignore[union-attr]
        assert isinstance(ruleset, dict)
        out.append([*CLI, "firewall", "managed-rulesets", "update", ruleset["id"], "--action", ruleset["action"], "--yes"])
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="run the commands (stages the changes)")
    parser.add_argument("--publish", action="store_true", help="publish staged changes after applying")
    args = parser.parse_args()

    planned = commands(json.loads(RULES.read_text()))
    if args.publish:
        # No --confirm-name: the CLI lists the staged changes and a person confirms them.
        planned.append([*CLI, "firewall", "publish"])
    for cmd in planned:
        print(shlex.join(cmd))
        if args.apply:
            result = subprocess.run(cmd, check=False, env={**os.environ, "VERCEL_TELEMETRY_DISABLED": "1"})
            if result.returncode != 0:
                print(f"failed with exit code {result.returncode}", file=sys.stderr)
                return result.returncode
    if not args.apply:
        print("\n(dry run: nothing was changed; add --apply to run these)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
