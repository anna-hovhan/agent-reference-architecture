"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { apiJson } from "@/lib/api";
import { emptyRun, type ActionSummary, type RunView } from "@/lib/run-state";

import { useAuthState } from "../../components/auth";
import { RunPanel } from "../../components/run-panel";
import { useRun } from "../../components/use-run";

type RunRecord = {
  run_id: string;
  status: string;
  stop_reason: string | null;
  question: string | null;
  plan: { steps: { description: string }[] } | null;
  actions: (ActionSummary & { args: Record<string, unknown> })[];
  final: { answer: string; citations: string[]; verified: boolean } | null;
  usage: { tokens: number; cost_micro_usd: number };
};

function toView(run: RunRecord): RunView {
  return {
    ...emptyRun,
    runId: run.run_id,
    stage: run.status === "awaiting_approval" ? "awaiting_approval" : run.final ? "finished" : run.status,
    plan: run.plan?.steps.map((s) => s.description) ?? [],
    approvalIds: run.actions.filter((a) => a.approval_status === "pending").map((a) => a.approval_id ?? ""),
    final:
      run.final || run.status === "stopped" || run.status === "blocked"
        ? {
            status: run.status,
            stop_reason: run.stop_reason,
            answer: run.final?.answer ?? "",
            citations: run.final?.citations ?? [],
            verified: run.final?.verified ?? false,
            actions: run.actions,
            tokens: run.usage.tokens,
            costMicroUsd: run.usage.cost_micro_usd,
          }
        : null,
  };
}

export default function RunPage() {
  const { id } = useParams<{ id: string }>();
  const { me, getToken } = useAuthState();
  const { view, busy, problem, resume, reset } = useRun(getToken);
  const [question, setQuestion] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (!me) return;
    apiJson<RunRecord>(`/api/runs/${encodeURIComponent(id)}`, getToken)
      .then((run) => {
        setQuestion(run.question);
        reset(toView(run));
      })
      .catch((e: Error) => setLoadError(e.message));
  }, [id, me, getToken, reset]);

  if (!me) return <p className="mt-6 text-sm">Sign in to see this run.</p>;
  if (loadError) return <p className="mt-6 text-sm text-red-700">{loadError}</p>;
  return (
    <div className="mt-6">
      <h1 className="text-lg font-semibold">Run</h1>
      {question ? <p className="mt-1 text-sm text-slate-600">“{question}”</p> : null}
      {problem ? <p className="mt-3 text-sm text-red-700" data-testid="run-problem">{problem}</p> : null}
      <RunPanel view={view} busy={busy} onResume={() => void resume(id)} showRunLink={false} />
    </div>
  );
}
