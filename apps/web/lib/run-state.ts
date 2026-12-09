/** Folds a run's events into what the chat view shows. Pure, so it is unit-tested. */

import type { SseEvent } from "./sse.ts";

export type ToolActivity = { name: string; status: string; reason?: string };
export type ActionSummary = {
  tool: string;
  decision: string;
  reason: string;
  approval_id: string | null;
  approval_status: string | null;
  result_status: string | null;
  /** Why an executed action failed, in the backend's words. */
  result_reason: string | null;
};

export type FinalAnswer = {
  status: string;
  stop_reason: string | null;
  answer: string;
  citations: string[];
  verified: boolean;
  actions: ActionSummary[];
  tokens: number;
  costMicroUsd: number;
};

export type RunView = {
  runId: string | null;
  stage: string | null;
  plan: string[];
  tools: ToolActivity[];
  approvalIds: string[];
  message: string | null;
  final: FinalAnswer | null;
  error: string | null;
};

export const emptyRun: RunView = {
  runId: null,
  stage: null,
  plan: [],
  tools: [],
  approvalIds: [],
  message: null,
  final: null,
  error: null,
};

const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

function actions(v: unknown): ActionSummary[] {
  if (!Array.isArray(v)) return [];
  return v
    .filter((a): a is Record<string, unknown> => typeof a === "object" && a !== null)
    .map((a) => ({
      tool: str(a.tool) ?? "",
      decision: str(a.decision) ?? "",
      reason: str(a.reason) ?? "",
      approval_id: str(a.approval_id),
      approval_status: str(a.approval_status),
      result_status: str(a.result_status),
      result_reason: str(a.result_reason),
    }));
}

export function reduceRun(state: RunView, { event, data }: SseEvent): RunView {
  const runId = str(data.run_id) ?? state.runId;
  switch (event) {
    case "status":
      return { ...state, runId, stage: str(data.stage) ?? state.stage };
    case "plan":
      return { ...state, runId, plan: strings(data.steps) };
    case "tool":
      return {
        ...state,
        runId,
        tools: [...state.tools, { name: str(data.name) ?? "", status: str(data.status) ?? "", reason: str(data.reason) ?? undefined }],
      };
    case "approval_required":
      return { ...state, runId, stage: "awaiting_approval", approvalIds: strings(data.approval_ids) };
    case "message":
      return { ...state, runId, message: str(data.text) };
    case "final": {
      const usage = (typeof data.usage === "object" && data.usage !== null ? data.usage : {}) as Record<string, unknown>;
      return {
        ...state,
        runId,
        stage: "finished",
        final: {
          status: str(data.status) ?? "completed",
          stop_reason: str(data.stop_reason),
          answer: str(data.answer) ?? "",
          citations: strings(data.citations),
          verified: data.verified === true,
          actions: actions(data.actions),
          tokens: typeof usage.tokens === "number" ? usage.tokens : 0,
          costMicroUsd: typeof usage.cost_micro_usd === "number" ? usage.cost_micro_usd : 0,
        },
      };
    }
    case "error":
      return { ...state, runId, error: `The server reported an error (request ${str(data.request_id) ?? "unknown"}).` };
    default:
      return state;
  }
}

/**
 * An action the policy let through that then failed or was stopped: an error from the backend, a grant
 * that did not match, or the gate refusing it on resume. A policy "deny" and a rejected or expired
 * approval ("not_executed") have their own sentences; "in_progress" may still happen.
 */
export function actionNotDone(a: ActionSummary): boolean {
  if (a.result_status === "error" || a.result_status === "needs_approval") return true;
  return a.result_status === "denied" && a.decision !== "deny";
}

export type Banner = { tone: "info" | "warn" | "error" | "ok"; text: string };

/** The one-line state shown above the answer. */
export function banner(view: RunView): Banner | null {
  if (view.error) return { tone: "error", text: view.error };
  const final = view.final;
  if (!final) {
    if (view.stage === "awaiting_approval") {
      return { tone: "warn", text: "Waiting for approval. A team lead decides in the approvals inbox; then resume the run." };
    }
    return null;
  }
  if (final.status === "blocked") return { tone: "error", text: "Blocked by the input guard. The request was not processed." };
  if (final.status === "stopped") {
    const reasons: Record<string, string> = {
      budget_exceeded: "Stopped: the run reached its spending limit.",
      deadline_exceeded: "Stopped: the run reached its time limit.",
      max_tool_calls: "Stopped: the run used its maximum number of tool calls.",
      recursion_limit: "Stopped: the run took too many steps.",
      model_refused: "Stopped: the model declined this request.",
      provider_budget_reached: "Stopped: the AI Gateway budget or credit is used up.",
      model_auth_error: "Stopped: the model provider refused the request (credentials or account verification).",
      client_disconnected: "Stopped: the connection closed before the run finished.",
    };
    return { tone: "error", text: reasons[final.stop_reason ?? ""] ?? `Stopped (${final.stop_reason ?? "unknown reason"}).` };
  }
  // Every action that did not happen as asked gets a sentence, in this order; a failure makes the banner red.
  const notes: string[] = [];
  const reason = (a: ActionSummary) => (a.result_reason ? `: ${a.result_reason.replace(/\.$/, "")}` : "");
  const failed = final.actions.filter(actionNotDone);
  if (failed.length) {
    const what = failed.map((a) => `${a.tool} ${a.result_status === "error" ? "failed" : "did not run"}${reason(a)}`);
    notes.push(`Completed, but ${what.join("; ")}.`);
  }
  const pending = final.actions.filter((a) => a.result_status === "in_progress");
  if (pending.length) notes.push(`${pending.map((a) => a.tool).join(", ")} is still being processed; open the run again shortly.`);
  const rejected = final.actions.filter((a) => a.approval_status === "rejected");
  if (rejected.length) notes.push(`Rejected by an approver: ${rejected.map((a) => a.tool).join(", ")} was not run.`);
  const expired = final.actions.filter((a) => a.approval_status === "expired");
  if (expired.length) notes.push(`Approval expired: ${expired.map((a) => a.tool).join(", ")} was not run.`);
  const denied = final.actions.filter((a) => a.decision === "deny");
  if (denied.length) notes.push(`Not allowed for your role: ${denied.map((a) => a.tool).join(", ")}.`);
  if (notes.length) return { tone: failed.length ? "error" : "warn", text: notes.join(" ") };
  if (!final.verified) return { tone: "warn", text: "Completed, but the answer could not be verified against the knowledge base." };
  return { tone: "ok", text: "Completed." };
}

export function formatCost(microUsd: number): string {
  return `$${(microUsd / 1_000_000).toFixed(4)}`;
}
