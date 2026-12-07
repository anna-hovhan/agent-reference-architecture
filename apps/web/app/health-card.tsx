"use client";

import { useEffect, useState } from "react";

import { fetchHealth, type HealthResult } from "@/lib/health";

export function HealthCard() {
  const [result, setResult] = useState<HealthResult | null>(null);

  useEffect(() => {
    let active = true;
    fetchHealth().then((value) => {
      if (active) setResult(value);
    });
    return () => {
      active = false;
    };
  }, []);

  if (result === null) {
    return <p className="text-slate-500">Checking /api/health ...</p>;
  }
  if (!result.ok) {
    return (
      <p role="alert" className="text-red-700">
        API unreachable: {result.error}
      </p>
    );
  }
  return (
    <dl data-testid="health" className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
      <dt className="font-medium">status</dt>
      <dd>{result.health.status}</dd>
      <dt className="font-medium">service</dt>
      <dd>{result.health.service}</dd>
      <dt className="font-medium">version</dt>
      <dd>{result.health.version}</dd>
      <dt className="font-medium">environment</dt>
      <dd>{result.health.environment}</dd>
    </dl>
  );
}
