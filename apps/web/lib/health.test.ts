import assert from "node:assert/strict";
import { test } from "node:test";

import { fetchHealth, parseHealth } from "./health.ts";

test("parseHealth accepts the API shape", () => {
  const result = parseHealth({ status: "ok", service: "agent-api", version: "0.1.0", environment: "development" });
  assert.equal(result.ok, true);
});

test("parseHealth rejects other shapes", () => {
  assert.equal(parseHealth(null).ok, false);
  assert.equal(parseHealth({ status: "down" }).ok, false);
});

test("fetchHealth calls the same-origin path and reports HTTP errors", async () => {
  const calls: string[] = [];
  const fake = (async (input: string | URL | Request) => {
    calls.push(String(input));
    return new Response("nope", { status: 502 });
  }) as typeof fetch;
  const result = await fetchHealth(fake);
  assert.deepEqual(calls, ["/api/health"]);
  assert.deepEqual(result, { ok: false, error: "GET /api/health returned 502" });
});
