export type Health = {
  status: "ok";
  service: string;
  version: string;
  environment: string;
};

export type HealthResult = { ok: true; health: Health } | { ok: false; error: string };

/** Validate the JSON body of GET /api/health. Anything unexpected becomes an error result. */
export function parseHealth(body: unknown): HealthResult {
  if (typeof body !== "object" || body === null) {
    return { ok: false, error: "Health response was not a JSON object" };
  }
  const record = body as Record<string, unknown>;
  const { status, service, version, environment } = record;
  if (
    status !== "ok" ||
    typeof service !== "string" ||
    typeof version !== "string" ||
    typeof environment !== "string"
  ) {
    return { ok: false, error: "Health response did not match the expected shape" };
  }
  return { ok: true, health: { status, service, version, environment } };
}

/** Fetch the same-origin health endpoint. The path is relative on purpose: no CORS, no API base URL. */
export async function fetchHealth(fetchImpl: typeof fetch = fetch): Promise<HealthResult> {
  try {
    const response = await fetchImpl("/api/health", { cache: "no-store" });
    if (!response.ok) {
      return { ok: false, error: `GET /api/health returned ${response.status}` };
    }
    return parseHealth(await response.json());
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : "Network error" };
  }
}
