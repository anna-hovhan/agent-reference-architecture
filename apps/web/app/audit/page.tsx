"use client";

import { useCallback, useEffect, useState } from "react";

import { apiJson } from "@/lib/api";

import { useAuthState } from "../components/auth";

type Entry = {
  id: number | null;
  at: string;
  run_id: string | null;
  actor_id: string;
  actor_role: string;
  event: string;
  detail: Record<string, unknown>;
};

export default function AuditPage() {
  const { me, getToken } = useAuthState();
  const [runId, setRunId] = useState("");
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    const query = runId.trim() ? `?run_id=${encodeURIComponent(runId.trim())}&limit=200` : "?limit=200";
    apiJson<{ entries: Entry[] }>(`/api/audit${query}`, getToken)
      .then((r) => {
        setEntries(r.entries);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, [runId, getToken]);

  useEffect(() => {
    if (me?.permissions.includes("audit:read")) load();
    // load on sign-in only; the filter applies on submit
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [me]);

  if (!me) return <p className="mt-6 text-sm">Sign in to see the audit log.</p>;
  if (!me.permissions.includes("audit:read")) return <p className="mt-6 text-sm">The audit log is for admins.</p>;
  return (
    <div className="mt-6">
      <form
        className="flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          load();
        }}
      >
        <h1 className="mr-4 text-lg font-semibold">Audit log</h1>
        <input
          className="rounded border border-slate-300 px-2 py-1 text-sm"
          placeholder="Filter by run id"
          aria-label="Run id"
          value={runId}
          onChange={(e) => setRunId(e.target.value)}
        />
        <button type="submit" className="rounded bg-slate-900 px-2 py-1 text-sm text-white">
          Show
        </button>
      </form>
      <p className="mt-1 text-xs text-slate-500">Append-only. Personal data was redacted before each entry was written.</p>
      {error ? <p className="mt-3 text-sm text-red-700">{error}</p> : null}
      <table className="mt-4 w-full text-left text-xs" data-testid="audit-table">
        <thead className="text-slate-500">
          <tr>
            <th className="py-1">Time</th>
            <th>Run</th>
            <th>Actor</th>
            <th>Event</th>
            <th>Detail</th>
          </tr>
        </thead>
        <tbody>
          {entries?.map((e, i) => (
            <tr key={e.id ?? i} className="border-t border-slate-100 align-top">
              <td className="whitespace-nowrap py-1 pr-2">{new Date(e.at).toLocaleTimeString()}</td>
              <td className="pr-2 font-mono">{e.run_id ?? "—"}</td>
              <td className="pr-2">
                {e.actor_id} ({e.actor_role})
              </td>
              <td className="pr-2 font-medium">{e.event}</td>
              <td>
                <code className="break-all">{JSON.stringify(e.detail)}</code>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
