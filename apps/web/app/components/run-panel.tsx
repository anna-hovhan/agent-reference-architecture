"use client";

import Link from "next/link";

import { banner, formatCost, type RunView } from "@/lib/run-state";

const TONES = {
  info: "border-sky-200 bg-sky-50 text-sky-900",
  ok: "border-emerald-200 bg-emerald-50 text-emerald-900",
  warn: "border-amber-200 bg-amber-50 text-amber-900",
  error: "border-red-200 bg-red-50 text-red-900",
};

const STAGES: Record<string, string> = {
  started: "Started",
  screening_input: "Checking the question",
  triage: "Choosing a path",
  retrieving: "Searching the knowledge base",
  answering: "Drafting the answer",
  planning: "Planning",
  researching: "Researching",
  validating: "Reviewing the draft",
  checking_answer: "Checking citations",
  cache_hit: "Answered from cache",
  awaiting_approval: "Waiting for approval",
  finished: "Finished",
};

export function RunPanel({
  view,
  busy,
  onResume,
  showRunLink = true,
}: {
  view: RunView;
  busy: boolean;
  onResume?: () => void;
  showRunLink?: boolean;
}) {
  if (!view.runId && !busy) return null;
  const state = banner(view);
  const waiting = !view.final && view.stage === "awaiting_approval";
  return (
    <section className="mt-6 space-y-4" aria-live="polite" data-testid="run-panel">
      <div className="flex flex-wrap items-center gap-3 text-sm text-slate-600">
        {view.runId && showRunLink ? (
          <Link href={`/runs/${view.runId}`} className="font-mono text-xs underline" data-testid="run-link">
            {view.runId}
          </Link>
        ) : view.runId ? (
          <span className="font-mono text-xs">{view.runId}</span>
        ) : null}
        <span data-testid="run-stage">{busy ? "… " : ""}{STAGES[view.stage ?? ""] ?? view.stage ?? "Starting"}</span>
      </div>

      {state ? (
        <div className={`rounded border px-3 py-2 text-sm ${TONES[state.tone]}`} data-testid="run-banner" role="status">
          {state.text}
          {waiting && onResume ? (
            <button
              type="button"
              className="ml-3 rounded bg-slate-900 px-2 py-0.5 text-white disabled:opacity-50"
              onClick={onResume}
              disabled={busy}
            >
              Resume
            </button>
          ) : null}
        </div>
      ) : null}

      {view.plan.length ? (
        <div>
          <h3 className="text-sm font-medium">Plan</h3>
          <ol className="mt-1 list-decimal pl-5 text-sm text-slate-700">
            {view.plan.map((step, i) => (
              <li key={i}>{step}</li>
            ))}
          </ol>
        </div>
      ) : null}

      {view.tools.length ? (
        <div>
          <h3 className="text-sm font-medium">Tool activity</h3>
          <ul className="mt-1 space-y-0.5 text-sm text-slate-700" data-testid="tool-activity">
            {view.tools.map((t, i) => (
              <li key={i}>
                <code>{t.name}</code> — {t.status}
                {t.reason ? <span className="text-slate-500"> ({t.reason})</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {view.final ? (
        <div className="rounded border border-slate-200 p-4">
          <p className="whitespace-pre-wrap" data-testid="answer">
            {view.final.answer}
          </p>
          {view.final.citations.length ? (
            <p className="mt-3 text-xs text-slate-600">
              Sources:{" "}
              {view.final.citations.map((c) => (
                <code key={c} className="mr-2 rounded bg-slate-100 px-1">
                  {c}
                </code>
              ))}
            </p>
          ) : null}
          {view.final.actions.length ? (
            <table className="mt-3 w-full text-left text-xs" data-testid="actions">
              <thead className="text-slate-500">
                <tr>
                  <th className="py-1">Action</th>
                  <th>Policy</th>
                  <th>Approval</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody>
                {view.final.actions.map((a, i) => (
                  <tr key={i} className="border-t border-slate-100">
                    <td className="py-1 font-mono">{a.tool}</td>
                    <td>{a.decision}</td>
                    <td>{a.approval_status ?? "—"}</td>
                    <td>{a.result_status ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          <p className="mt-3 text-xs text-slate-500" data-testid="usage">
            {view.final.tokens.toLocaleString()} tokens · {formatCost(view.final.costMicroUsd)}
          </p>
        </div>
      ) : null}
    </section>
  );
}
