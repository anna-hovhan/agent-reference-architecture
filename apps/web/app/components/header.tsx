"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useAuthState, type AuthMode } from "./auth";
import { ClerkControls } from "./clerk-auth";
import { DevRolePicker } from "./dev-auth";

export function Header({ mode }: { mode: AuthMode }) {
  const { me, meError } = useAuthState();
  const path = usePathname();
  const links = [
    { href: "/", label: "Ask", show: Boolean(me) },
    { href: "/approvals", label: "Approvals", show: me?.permissions.includes("approvals:read") ?? false },
    { href: "/audit", label: "Audit", show: me?.permissions.includes("audit:read") ?? false },
  ];
  return (
    <header className="border-b border-slate-200">
      <div className="mx-auto flex max-w-4xl flex-wrap items-center gap-x-6 gap-y-2 px-6 py-3">
        <Link href="/" className="font-semibold">
          Support Ops Copilot
        </Link>
        <nav className="flex gap-4 text-sm">
          {links
            .filter((l) => l.show)
            .map((l) => (
              <Link key={l.href} href={l.href} className={path === l.href ? "font-medium underline" : "text-slate-600"}>
                {l.label}
              </Link>
            ))}
        </nav>
        <div className="ml-auto flex flex-wrap items-center gap-3 text-sm">
          {me ? (
            <span className="text-slate-600" data-testid="identity">
              {me.user_id} · <strong>{me.role}</strong>
            </span>
          ) : meError ? (
            <span className="text-red-700">{meError}</span>
          ) : null}
          {mode === "dev" ? <DevRolePicker /> : <ClerkControls />}
        </div>
      </div>
    </header>
  );
}
