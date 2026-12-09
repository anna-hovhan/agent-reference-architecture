"use client";

import { SignInButton, UserButton, useAuth } from "@clerk/nextjs";
import { useCallback } from "react";

import { AuthStateProvider } from "./auth";

/**
 * Clerk sign-in. The API verifies the session token itself and reads the role from its `role`
 * claim (set in Clerk from `public_metadata.role`); a token without one is refused, so a
 * signed-in user with no role sees an error, never a default role.
 */
export function ClerkAuthBridge({ children }: { children: React.ReactNode }) {
  const { isLoaded, getToken } = useAuth();
  const token = useCallback(async () => (isLoaded ? await getToken() : null), [isLoaded, getToken]);
  return (
    <AuthStateProvider mode="clerk" getToken={token} ready={isLoaded}>
      {children}
    </AuthStateProvider>
  );
}

export function ClerkControls() {
  const { isLoaded, isSignedIn } = useAuth();
  if (!isLoaded) return null;
  return isSignedIn ? (
    <UserButton />
  ) : (
    <SignInButton mode="modal">
      <button className="rounded bg-slate-900 px-2 py-1 text-sm text-white" type="button">
        Sign in
      </button>
    </SignInButton>
  );
}
