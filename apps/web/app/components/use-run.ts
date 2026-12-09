"use client";

import { useCallback, useReducer, useState } from "react";

import { apiFetch, ApiError, type TokenSource } from "@/lib/api";
import { emptyRun, reduceRun, type RunView } from "@/lib/run-state";
import { readEvents, type SseEvent } from "@/lib/sse";

type Action = { type: "reset"; view?: RunView } | { type: "event"; event: SseEvent };

function reducer(state: RunView, action: Action): RunView {
  return action.type === "reset" ? (action.view ?? emptyRun) : reduceRun(state, action.event);
}

/** Starts or resumes a run and folds its server-sent events into a view. */
export function useRun(getToken: TokenSource, initial: RunView = emptyRun) {
  const [view, dispatch] = useReducer(reducer, initial);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  const stream = useCallback(
    async (path: string, body?: object, keep = false) => {
      setBusy(true);
      setProblem(null);
      if (!keep) dispatch({ type: "reset" });
      try {
        const response = await apiFetch(path, getToken, {
          method: "POST",
          body: body ? JSON.stringify(body) : undefined,
          headers: { accept: "text/event-stream" },
        });
        await readEvents(response, (event) => dispatch({ type: "event", event }));
      } catch (error) {
        setProblem(
          error instanceof ApiError && error.code === "approval_pending"
            ? "Still waiting for a decision on the approval."
            : error instanceof Error
              ? error.message
              : "The request failed.",
        );
      } finally {
        setBusy(false);
      }
    },
    [getToken],
  );

  const ask = useCallback((question: string) => stream("/api/runs", { question }), [stream]);
  const resume = useCallback(
    (runId: string) => stream(`/api/runs/${encodeURIComponent(runId)}/resume`, undefined, true),
    [stream],
  );
  const reset = useCallback((next?: RunView) => dispatch({ type: "reset", view: next }), []);
  return { view, busy, problem, ask, resume, reset };
}
