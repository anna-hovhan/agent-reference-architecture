"""The edge rules in infra/firewall/rules.json and vercel.json stay in step."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
RULES = json.loads((REPO / "infra/firewall/rules.json").read_text())
VERCEL = json.loads((REPO / "vercel.json").read_text())


def test_vercel_json_routes_mirror_the_rules() -> None:
    expected = [{"src": r["src"], "mitigate": {"action": r["action"]}} for r in RULES["vercel_json_routes"]]
    assert VERCEL["routes"] == expected


def test_vercel_json_mitigations_use_supported_actions() -> None:
    assert {r["mitigate"]["action"] for r in VERCEL["routes"]} <= {"deny", "challenge"}


@pytest.mark.parametrize(
    "path", ["/wp-admin", "/wp-login.php", "/.env", "/.git/config", "/xmlrpc.php", "/index.php", "/db.sql"]
)
def test_junk_paths_are_denied(path: str) -> None:
    assert any(re.fullmatch(r["src"], path) for r in VERCEL["routes"])


@pytest.mark.parametrize(
    "path",
    ["/", "/api/health", "/api/runs", "/api/approvals/apr_1/decision", "/_next/static/a.js", "/approvals"],
)
def test_app_paths_are_not_denied(path: str) -> None:
    assert not any(re.fullmatch(r["src"], path) for r in VERCEL["routes"])


def test_only_the_rewrites_are_public() -> None:
    assert VERCEL["rewrites"] == [
        {"source": "/api/(.*)", "destination": {"service": "api"}},
        {"source": "/(.*)", "destination": {"service": "web"}},
    ]


def test_api_runs_next_to_the_database() -> None:
    assert VERCEL["regions"] == ["fra1"]


def test_apply_script_dry_run_changes_nothing() -> None:
    result = subprocess.run(
        [sys.executable, str(REPO / "infra/firewall/apply.py")], capture_output=True, text=True, check=True
    )
    lines = result.stdout.splitlines()
    assert "dry run" in result.stdout
    assert any(
        "firewall rules add api-rate-limit" in line and "--action rate_limit" in line for line in lines
    )
    assert any("managed-rulesets update bot-protection --action challenge" in line for line in lines)
    assert not any("firewall publish" in line for line in lines)
