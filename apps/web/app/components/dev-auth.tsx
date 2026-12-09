"use client";

import { createContext, useCallback, useContext, useMemo, useState, useSyncExternalStore } from "react";

import { AuthStateProvider } from "./auth";

/**
 * Local sign-in: pick a user id and a role, and the API's dev endpoint signs a short-lived token.
 * The endpoint exists only when the API runs with AUTH_MODE=dev, which it refuses on deployments,
 * so this picker cannot grant a role anywhere but on a developer's machine.
 */
type Identity = { userId: string; role: string; token: string; expiresAt: number };
const KEY = "dev-identity";

type DevAuth = { identity: Identity | null; signIn: (userId: string, role: string) => Promise<void>; signOut: () => void; error: string | null };
const DevAuthContext = createContext<DevAuth | null>(null);

export function useDevAuth(): DevAuth | null {
  return useContext(DevAuthContext);
}

async function issue(userId: string, role: string): Promise<Identity> {
  const response = await fetch("/api/dev/token", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ user_id: userId, role }),
  });
  if (!response.ok) {
    throw new Error(
      response.status === 404
        ? "Dev sign-in is off: start the API with AUTH_MODE=dev."
        : `Dev sign-in failed (${response.status}).`,
    );
  }
  const body = (await response.json()) as { access_token: string; expires_in: number };
  return { userId, role, token: body.access_token, expiresAt: Date.now() + body.expires_in * 1000 };
}

// The identity lives in sessionStorage (per tab), read through an external-store subscription so
// the server render and the first client render agree.
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};
const readStored = () => sessionStorage.getItem(KEY);
const noStored = () => null;
const onClient = () => true;
const onServer = () => false;

function parse(raw: string | null): Identity | null {
  if (!raw) return null;
  try {
    return JSON.parse(raw) as Identity;
  } catch {
    return null;
  }
}

function store(next: Identity | null) {
  if (next) sessionStorage.setItem(KEY, JSON.stringify(next));
  else sessionStorage.removeItem(KEY);
  listeners.forEach((listener) => listener());
}

export function DevAuthProvider({ children }: { children: React.ReactNode }) {
  const raw = useSyncExternalStore(subscribe, readStored, noStored);
  const loaded = useSyncExternalStore(subscribe, onClient, onServer);
  const identity = useMemo(() => parse(raw), [raw]);
  const [error, setError] = useState<string | null>(null);

  const signIn = useCallback(async (userId: string, role: string) => {
    try {
      store(await issue(userId, role));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Dev sign-in failed");
    }
  }, []);

  const signOut = useCallback(() => store(null), []);

  const getToken = useCallback(async () => {
    if (!identity) return null;
    if (identity.expiresAt - Date.now() > 60_000) return identity.token;
    const renewed = await issue(identity.userId, identity.role);
    store(renewed);
    return renewed.token;
  }, [identity]);

  return (
    <DevAuthContext.Provider value={{ identity, signIn, signOut, error }}>
      <AuthStateProvider mode="dev" getToken={getToken} ready={loaded}>
        {children}
      </AuthStateProvider>
    </DevAuthContext.Provider>
  );
}

const ROLES = ["viewer", "agent", "approver", "admin"] as const;

export function DevRolePicker() {
  const dev = useDevAuth();
  if (!dev) return null;
  const key = dev.identity ? `${dev.identity.userId}:${dev.identity.role}` : "none";
  return <PickerForm key={key} dev={dev} />;
}

function PickerForm({ dev }: { dev: DevAuth }) {
  const [userId, setUserId] = useState(dev.identity?.userId ?? "");
  const [role, setRole] = useState<string>(dev.identity?.role ?? "agent");
  return (
    <form
      className="flex flex-wrap items-center gap-2 text-sm"
      onSubmit={(e) => {
        e.preventDefault();
        void dev.signIn(userId.trim() || `dev_${role}`, role);
      }}
      aria-label="Dev sign-in"
    >
      <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-900">dev sign-in</span>
      <input
        className="w-32 rounded border border-slate-300 px-2 py-1"
        placeholder="user id"
        aria-label="User id"
        value={userId}
        onChange={(e) => setUserId(e.target.value.toLowerCase())}
        pattern="[a-z0-9_-]{1,40}"
      />
      <select
        className="rounded border border-slate-300 px-2 py-1"
        aria-label="Role"
        value={role}
        onChange={(e) => setRole(e.target.value)}
      >
        {ROLES.map((r) => (
          <option key={r} value={r}>
            {r}
          </option>
        ))}
      </select>
      <button className="rounded bg-slate-900 px-2 py-1 text-white" type="submit">
        Use
      </button>
      {dev.error ? <span className="text-red-700">{dev.error}</span> : null}
    </form>
  );
}
