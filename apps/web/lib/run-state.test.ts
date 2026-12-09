import assert from "node:assert/strict";
import { test } from "node:test";

import { banner, emptyRun, formatCost, reduceRun, type RunView } from "./run-state.ts";
import { SseParser } from "./sse.ts";

function fold(text: string): RunView {
  const parser = new SseParser();
  return parser.push(text).reduce(reduceRun, emptyRun);
}

test("SSE events split across chunks are parsed once complete", () => {
  const parser = new SseParser();
  assert.deepEqual(parser.push('event: status\ndata: {"run_id": "r1", "st'), []);
  assert.deepEqual(parser.push('age": "triage"}\n\n'), [{ event: "status", data: { run_id: "r1", stage: "triage" } }]);
});

test("malformed data is skipped", () => {
  assert.deepEqual(new SseParser().push("event: status\ndata: {nope\n\n"), []);
});

test("a run waiting for approval shows the approval banner", () => {
  const view = fold(
    'event: status\ndata: {"run_id": "r1", "stage": "started"}\n\n' +
      'event: plan\ndata: {"run_id": "r1", "steps": ["Check", "Refund"]}\n\n' +
      'event: tool\ndata: {"run_id": "r1", "name": "issue_refund", "status": "proposed"}\n\n' +
      'event: approval_required\ndata: {"run_id": "r1", "approval_ids": ["apr_1"]}\n\n',
  );
  assert.equal(view.runId, "r1");
  assert.deepEqual(view.plan, ["Check", "Refund"]);
  assert.deepEqual(view.approvalIds, ["apr_1"]);
  assert.equal(banner(view)?.tone, "warn");
  assert.match(banner(view)?.text ?? "", /Waiting for approval/);
});

test("final states map to clear banners", () => {
  const final = (extra: string) =>
    fold(`event: final\ndata: {"run_id": "r1", "answer": "x", "citations": [], "verified": true, "actions": [], ${extra}}\n\n`);
  assert.match(banner(final('"status": "stopped", "stop_reason": "budget_exceeded"'))?.text ?? "", /spending limit/);
  assert.match(banner(final('"status": "blocked", "stop_reason": "input_blocked"'))?.text ?? "", /Blocked/);
  assert.equal(banner(final('"status": "completed", "stop_reason": null'))?.tone, "ok");
  const rejected = fold(
    'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [{"tool": "issue_refund", "decision": "needs_approval", "reason": "refund_above_threshold", "approval_id": "a", "approval_status": "rejected", "result_status": "not_executed"}], "usage": {"tokens": 1200, "cost_micro_usd": 2500}}\n\n',
  );
  assert.match(banner(rejected)?.text ?? "", /Rejected/);
  assert.equal(rejected.final?.tokens, 1200);
  assert.equal(formatCost(rejected.final?.costMicroUsd ?? 0), "$0.0025");
});

test("an approved action the backend refused turns the banner red and says why", () => {
  const view = fold(
    'event: tool\ndata: {"run_id": "r1", "name": "issue_refund", "status": "error", "reason": "At most 109.00 can still be refunded on ORD-100232"}\n\n' +
      'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [{"tool": "issue_refund", "decision": "needs_approval", "reason": "refund_above_threshold", "approval_id": "a", "approval_status": "approved", "result_status": "error", "result_reason": "At most 109.00 can still be refunded on ORD-100232"}]}\n\n',
  );
  assert.equal(view.tools[0]?.reason, "At most 109.00 can still be refunded on ORD-100232");
  assert.deepEqual(banner(view), {
    tone: "error",
    text: "Completed, but issue_refund failed: At most 109.00 can still be refunded on ORD-100232.",
  });
});

test("a failed action without a reason still says it failed", () => {
  const view = fold(
    'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [{"tool": "close_account", "decision": "allow", "reason": "policy_allows", "approval_id": null, "approval_status": null, "result_status": "error"}]}\n\n',
  );
  assert.equal(banner(view)?.text, "Completed, but close_account failed.");
});

test("an approved action the gate refused on resume is reported as not run", () => {
  const view = fold(
    'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [{"tool": "issue_refund", "decision": "needs_approval", "reason": "refund_above_threshold", "approval_id": "a", "approval_status": "approved", "result_status": "denied", "result_reason": "role_lacks_tool"}]}\n\n',
  );
  assert.deepEqual(banner(view), { tone: "error", text: "Completed, but issue_refund did not run: role_lacks_tool." });
});

test("a replayed action counts as done", () => {
  const view = fold(
    'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [{"tool": "issue_refund", "decision": "allow", "reason": "policy_allows", "approval_id": null, "approval_status": null, "result_status": "replayed"}]}\n\n',
  );
  assert.equal(banner(view)?.text, "Completed.");
});

test("an action another request is still processing is not reported as failed", () => {
  const view = fold(
    'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [{"tool": "issue_refund", "decision": "needs_approval", "reason": "refund_above_threshold", "approval_id": "a", "approval_status": "approved", "result_status": "in_progress", "result_reason": "this action is already being processed"}]}\n\n',
  );
  assert.equal(banner(view)?.tone, "warn");
  assert.match(banner(view)?.text ?? "", /still being processed/);
  assert.doesNotMatch(banner(view)?.text ?? "", /failed|did not run/);
});

test("mixed outcomes are all named in one banner", () => {
  const view = fold(
    'event: final\ndata: {"status": "completed", "answer": "x", "verified": true, "actions": [' +
      '{"tool": "issue_refund", "decision": "needs_approval", "reason": "r", "approval_id": "a", "approval_status": "approved", "result_status": "error", "result_reason": "At most 9.00 can still be refunded on ORD-1"},' +
      '{"tool": "close_account", "decision": "needs_approval", "reason": "r", "approval_id": "b", "approval_status": "rejected", "result_status": "not_executed"}' +
      "]}\n\n",
  );
  assert.deepEqual(banner(view), {
    tone: "error",
    text: "Completed, but issue_refund failed: At most 9.00 can still be refunded on ORD-1. Rejected by an approver: close_account was not run.",
  });
});
