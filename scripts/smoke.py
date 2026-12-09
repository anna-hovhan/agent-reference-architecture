#!/usr/bin/env python3
"""Smoke test a deployment. Standard library only, so it runs anywhere with Python 3.10+.

    python3 scripts/smoke.py https://<deployment-url>
    VERCEL_AUTOMATION_BYPASS_SECRET=... python3 scripts/smoke.py https://<preview-url>
    SMOKE_TOKEN=<session token> python3 scripts/smoke.py https://<url> --signed-in

Checks that cost nothing and change nothing:
- the web page and the API health endpoint answer, with the security headers;
- the API refuses a request without a token (401) and a garbage token (401);
- the dev sign-in endpoint and the API docs do not exist on a deployment (404);
- the edge rules deny scanner paths (403), unless --no-edge (for a bare API without the edge).
With --signed-in and SMOKE_TOKEN: /api/me answers with a role. No check starts a run, so no
model is called and nothing is billed.

Deployment Protection: preview and production *.vercel.app URLs need Vercel sign-in. Set
VERCEL_AUTOMATION_BYPASS_SECRET (Protection Bypass for Automation) to send the
x-vercel-protection-bypass header; without it the script stops at the first protected response
and says so. Exit code 0 when every check passes, 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "strict-transport-security": "max-age=",
}


class Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


def request(
    base: str, path: str, *, method: str = "GET", token: str | None = None, body: Any = None
) -> Response:
    headers = {"user-agent": "smoke-test/1", "accept": "application/json, text/html"}
    bypass = os.environ.get("VERCEL_AUTOMATION_BYPASS_SECRET")
    if bypass:
        headers["x-vercel-protection-bypass"] = bypass
    if token:
        headers["authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["content-type"] = "application/json"
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - URL given by the operator
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
    except urllib.error.HTTPError as err:
        return Response(err.code, {k.lower(): v for k, v in err.headers.items()}, err.read())


def protected(resp: Response) -> bool:
    """Vercel's Deployment Protection answers 401 with its own login page, not our JSON."""
    return resp.status == 401 and "text/html" in resp.headers.get("content-type", "") and resp.json() is None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="deployment URL, e.g. https://example.vercel.app")
    parser.add_argument("--signed-in", action="store_true", help="also call /api/me with SMOKE_TOKEN")
    parser.add_argument("--no-edge", action="store_true", help="skip the web page and edge-rule checks")
    args = parser.parse_args(argv)
    base = args.url
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"{'ok  ' if ok else 'FAIL'} {name}{(' - ' + detail) if detail and not ok else ''}")
        if not ok:
            failures.append(name)

    health = request(base, "/api/health")
    if protected(health):
        print("The deployment is behind Vercel Deployment Protection. Set VERCEL_AUTOMATION_BYPASS_SECRET.")
        return 1
    body = health.json() or {}
    check(
        "GET /api/health is 200 ok",
        health.status == 200 and body.get("status") == "ok",
        f"{health.status} {body}",
    )
    print(f"     environment={body.get('environment')} version={body.get('version')}")
    for name, value in SECURITY_HEADERS.items():
        check(
            f"health has {name}", value in health.headers.get(name, ""), health.headers.get(name, "missing")
        )
    check("health has x-request-id", bool(health.headers.get("x-request-id")))

    me = request(base, "/api/me")
    check("GET /api/me without a token is 401", me.status == 401, str(me.status))
    check(
        "the 401 is a JSON error",
        isinstance(me.json(), dict) and "error" in me.json(),
        me.body[:120].decode(errors="replace"),
    )
    junk = request(base, "/api/me", token="not-a-jwt")  # noqa: S106 - a deliberately invalid token
    check("GET /api/me with a garbage token is 401", junk.status == 401, str(junk.status))
    runs = request(base, "/api/runs", method="POST", body={"question": "hello"})
    check("POST /api/runs without a token is 401", runs.status == 401, str(runs.status))
    dev = request(base, "/api/dev/token", method="POST", body={"user_id": "smoke", "role": "admin"})
    check("dev sign-in does not exist (404)", dev.status == 404, str(dev.status))
    docs = request(base, "/api/docs")
    check("API docs are not served (404)", docs.status == 404, str(docs.status))

    if not args.no_edge:
        page = request(base, "/")
        check(
            "GET / (web) is 200 HTML",
            page.status == 200 and "text/html" in page.headers.get("content-type", ""),
            str(page.status),
        )
        for path in ("/wp-login.php", "/.env", "/backup.sql"):
            blocked = request(base, path)
            check(f"edge denies {path} (403)", blocked.status == 403, str(blocked.status))

    if args.signed_in:
        token = os.environ.get("SMOKE_TOKEN")
        if not token:
            check("SMOKE_TOKEN is set for --signed-in", False)
        else:
            me = request(base, "/api/me", token=token)
            role = (me.json() or {}).get("role")
            check(
                "GET /api/me with SMOKE_TOKEN answers with a role",
                me.status == 200 and bool(role),
                f"{me.status}",
            )
            print(f"     role={role}")

    print(f"\n{'All checks passed.' if not failures else f'{len(failures)} check(s) failed.'}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
