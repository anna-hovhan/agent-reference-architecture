/** Same-origin API calls with the caller's bearer token. */

export type TokenSource = () => Promise<string | null>;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

export async function apiFetch(path: string, getToken: TokenSource, init: RequestInit = {}): Promise<Response> {
  const token = await getToken();
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !headers.has("content-type")) headers.set("content-type", "application/json");
  const response = await fetch(path, { ...init, headers, cache: "no-store" });
  if (!response.ok) throw await toError(response);
  return response;
}

export async function apiJson<T>(path: string, getToken: TokenSource, init: RequestInit = {}): Promise<T> {
  return (await (await apiFetch(path, getToken, init)).json()) as T;
}

async function toError(response: Response): Promise<ApiError> {
  try {
    const body = (await response.json()) as { error?: { code?: string; message?: string } };
    return new ApiError(response.status, body.error?.code ?? "error", body.error?.message ?? response.statusText);
  } catch {
    return new ApiError(response.status, "error", response.statusText || `HTTP ${response.status}`);
  }
}

export type Me = { user_id: string; role: "viewer" | "agent" | "approver" | "admin"; permissions: string[] };
