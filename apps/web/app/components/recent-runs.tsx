"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { apiJson, type TokenSource } from "@/lib/api";

type RunSummary = {
  run_id: string;
  created_at: string;
  question: string | null;
  status: string;
  stop_reason: string | null;
};

const STATUS: Record<string, { label: string; tone: string }> = {
  awaiting_approval: { label: "Waiting for approval", tone: "bg-amber-100 text-amber-900" },
  completed: { label: "Completed", tone: "bg-emerald-100 text-emerald-900" },
  stopped: { label: "Stopped", tone: "bg-red-100 text-red-900" },
  blocked: { label: "Blocked", tone: "bg-red-100 text-red-900" },
  running: { label: "Running", tone: "bg-slate-100 text-slate-700" },
};

/**
 * The caller's own recent runs (GET /api/runs), each linking to its run page, where the
 * requester resumes a run after an approver decided. `refreshKey` changes when a run starts or
 * finishes on this page, so the list follows along.
 */
export function RecentRuns({ getToken, refreshKey }: { getToken: TokenSource; refreshKey: string }) {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);

  useEffect(() => {
    let current = true;
    apiJson<{ runs: RunSummary[] }>("/api/runs?limit=5", getToken)
      .then((body) => current && setRuns(body.runs))
      .catch(() => current && setRuns(null));
    return () => {
      current = false;
    };
  }, [getToken, refreshKey]);

  if (!runs?.length) return null;
  return (
    <section className="mt-8" data-testid="recent-runs">
      <h2 className="text-sm font-medium">Your runs</h2>
      <ul className="mt-2 divide-y divide-slate-100 rounded border border-slate-200 text-sm">
        {runs.map((run) => {
          const status = STATUS[run.status] ?? { label: run.status, tone: "bg-slate-100 text-slate-700" };
          return (
            <li key={run.run_id}>
              <Link href={`/runs/${run.run_id}`} className="flex items-center gap-3 px-3 py-2 hover:bg-slate-50">
                <span className={`shrink-0 rounded px-1.5 py-0.5 text-xs ${status.tone}`}>{status.label}</span>
                <span className="min-w-0 flex-1 truncate text-slate-700">{run.question ?? run.run_id}</span>
                <span className="shrink-0 font-mono text-xs text-slate-400">{run.run_id}</span>
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
