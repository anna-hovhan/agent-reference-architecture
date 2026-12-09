"use client";

import { useState } from "react";

import { useAuthState } from "./components/auth";
import { HealthCard } from "./health-card";
import { RecentRuns } from "./components/recent-runs";
import { RunPanel } from "./components/run-panel";
import { useRun } from "./components/use-run";

const EXAMPLES = [
  "How long do refunds take for standard orders?",
  "Where is order ORD-100233?",
  "Refund 20.00 on order ORD-100232, it arrived late.",
  "Refund 120.00 on order ORD-100232, it arrived late.",
];

export default function AskPage() {
  const { me, getToken, mode } = useAuthState();
  const { view, busy, problem, ask, resume } = useRun(getToken);
  const [question, setQuestion] = useState("");

  if (!me) {
    return (
      <div className="mt-6 space-y-4 text-sm text-slate-700">
        <p>
          {mode === "dev"
            ? "Pick a user id and a role above to sign in locally."
            : "Sign in to ask the copilot. Your role comes from your account."}
        </p>
        <HealthCard />
      </div>
    );
  }

  return (
    <div>
      <form
        className="mt-6 space-y-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (question.trim()) void ask(question.trim());
        }}
      >
        <label htmlFor="question" className="text-sm font-medium">
          Question
        </label>
        <textarea
          id="question"
          className="h-24 w-full rounded border border-slate-300 p-2 text-sm"
          value={question}
          maxLength={4000}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about a policy, an order or a customer, or request an action."
        />
        <div className="flex flex-wrap items-center gap-2">
          <button type="submit" className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white disabled:opacity-50" disabled={busy}>
            {busy ? "Working…" : "Ask"}
          </button>
          {EXAMPLES.map((example) => (
            <button
              key={example}
              type="button"
              className="rounded border border-slate-200 px-2 py-1 text-xs text-slate-600"
              onClick={() => setQuestion(example)}
            >
              {example}
            </button>
          ))}
        </div>
      </form>
      {problem ? <p className="mt-3 text-sm text-red-700">{problem}</p> : null}
      <RunPanel view={view} busy={busy} onResume={view.runId ? () => void resume(view.runId!) : undefined} />
      <RecentRuns getToken={getToken} userId={me.user_id} refreshKey={`${view.runId ?? ""}:${busy ? "busy" : (view.stage ?? "")}`} />
      <p className="mt-10 text-xs text-slate-400">All customers, orders and documents are invented.</p>
    </div>
  );
}
