"use client";

import { useCallback, useEffect, useState } from "react";

import { apiJson } from "@/lib/api";

import { useAuthState } from "../components/auth";

type Approval = {
  id: string;
  run_id: string;
  tool: string;
  args: Record<string, unknown>;
  reason: string;
  evidence: string[];
  requester_id: string;
  requester_role: string;
  status: "pending" | "approved" | "rejected" | "expired";
  approver_id: string | null;
  comment: string | null;
  created_at: string;
  expires_at: string;
};

const STATUSES = ["pending", "approved", "rejected", "expired"] as const;

export default function ApprovalsPage() {
  const { me, getToken } = useAuthState();
  const [status, setStatus] = useState<(typeof STATUSES)[number]>("pending");
  const [items, setItems] = useState<Approval[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    apiJson<{ approvals: Approval[] }>(`/api/approvals?status=${status}`, getToken)
      .then((r) => {
        setItems(r.approvals);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, [status, getToken]);

  useEffect(() => {
    if (me?.permissions.includes("approvals:read")) load();
  }, [me, load]);

  if (!me) return <p className="mt-6 text-sm">Sign in to see approvals.</p>;
  if (!me.permissions.includes("approvals:read")) {
    return <p className="mt-6 text-sm">The approvals inbox is for approvers and admins.</p>;
  }
  return (
    <div className="mt-6">
      <div className="flex items-center gap-3">
        <h1 className="text-lg font-semibold">Approvals</h1>
        {STATUSES.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => setStatus(s)}
            className={`rounded px-2 py-0.5 text-sm ${s === status ? "bg-slate-900 text-white" : "text-slate-600"}`}
          >
            {s}
          </button>
        ))}
        <button type="button" onClick={load} className="ml-auto text-sm text-slate-600 underline">
          Refresh
        </button>
      </div>
      {error ? <p className="mt-3 text-sm text-red-700">{error}</p> : null}
      {items && items.length === 0 ? <p className="mt-4 text-sm text-slate-600">Nothing {status}.</p> : null}
      <ul className="mt-4 space-y-3">
        {items?.map((a) => (
          <ApprovalCard key={a.id} approval={a} onDecided={load} />
        ))}
      </ul>
    </div>
  );
}

function ApprovalCard({ approval, onDecided }: { approval: Approval; onDecided: () => void }) {
  const { getToken, me } = useAuthState();
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const own = me?.user_id === approval.requester_id;

  const decide = async (decision: "approve" | "reject") => {
    setBusy(true);
    try {
      await apiJson(`/api/approvals/${encodeURIComponent(approval.id)}/decision`, getToken, {
        method: "POST",
        body: JSON.stringify({ decision, comment: comment.trim() || null }),
      });
      setError(null);
      onDecided();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The decision failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="rounded border border-slate-200 p-4 text-sm" data-testid="approval-card">
      <div className="flex flex-wrap items-baseline gap-2">
        <code className="font-semibold">{approval.tool}</code>
        <span className="text-slate-600">{approval.reason.replaceAll("_", " ")}</span>
        <span className="ml-auto text-xs text-slate-500">
          requested by {approval.requester_id} ({approval.requester_role})
        </span>
      </div>
      <pre className="mt-2 overflow-x-auto rounded bg-slate-50 p-2 text-xs">{JSON.stringify(approval.args, null, 2)}</pre>
      <p className="mt-2 text-xs text-slate-600">
        Evidence:{" "}
        {approval.evidence.length
          ? approval.evidence.map((e) => (
              <code key={e} className="mr-1 rounded bg-slate-100 px-1">
                {e}
              </code>
            ))
          : "none"}
      </p>
      <p className="mt-1 text-xs text-slate-500">
        Run <span className="font-mono">{approval.run_id}</span> · expires {new Date(approval.expires_at).toLocaleString()}
      </p>
      {approval.status === "pending" ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input
            className="min-w-60 flex-1 rounded border border-slate-300 px-2 py-1"
            placeholder="Comment (optional)"
            aria-label="Comment"
            value={comment}
            maxLength={1000}
            onChange={(e) => setComment(e.target.value)}
          />
          <button type="button" disabled={busy} onClick={() => void decide("approve")} className="rounded bg-emerald-700 px-3 py-1 text-white disabled:opacity-50">
            Approve
          </button>
          <button type="button" disabled={busy} onClick={() => void decide("reject")} className="rounded bg-red-700 px-3 py-1 text-white disabled:opacity-50">
            Reject
          </button>
          {own ? <span className="text-xs text-amber-800">This is your own request; someone else must decide it.</span> : null}
        </div>
      ) : (
        <p className="mt-2 text-xs">
          {approval.status} by {approval.approver_id ?? "—"}
          {approval.comment ? `: ${approval.comment}` : ""}
        </p>
      )}
      {error ? <p className="mt-2 text-red-700">{error}</p> : null}
    </li>
  );
}
