"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { apiJson, type Me, type TokenSource } from "@/lib/api";

export type AuthMode = "dev" | "clerk";

type AuthState = {
  mode: AuthMode;
  getToken: TokenSource;
  me: Me | null;
  meError: string | null;
  refresh: () => void;
};

const AuthContext = createContext<AuthState | null>(null);

export function useAuthState(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuthState must be used inside an auth provider");
  return value;
}

/** Shared by both providers: who the API says the caller is (role comes from the token only). */
export function AuthStateProvider({
  mode,
  getToken,
  ready,
  children,
}: {
  mode: AuthMode;
  getToken: TokenSource;
  ready: boolean;
  children: React.ReactNode;
}) {
  const [me, setMe] = useState<Me | null>(null);
  const [meError, setMeError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const refresh = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    if (!ready) return;
    (async () => {
      try {
        const token = await getToken();
        if (!token) {
          if (!cancelled) {
            setMe(null);
            setMeError(null);
          }
          return;
        }
        const result = await apiJson<Me>("/api/me", getToken);
        if (!cancelled) {
          setMe(result);
          setMeError(null);
        }
      } catch (error) {
        if (!cancelled) {
          setMe(null);
          setMeError(error instanceof Error ? error.message : "Sign-in failed");
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [getToken, ready, version]);

  const value = useMemo(() => ({ mode, getToken, me, meError, refresh }), [mode, getToken, me, meError, refresh]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
