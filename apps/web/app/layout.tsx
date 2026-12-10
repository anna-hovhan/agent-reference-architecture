import { ClerkProvider } from "@clerk/nextjs";
import type { Metadata } from "next";

import { ClerkAuthBridge } from "./components/clerk-auth";
import { DevAuthProvider } from "./components/dev-auth";
import { Header } from "./components/header";
import "./globals.css";

export const metadata: Metadata = {
  title: "Support Ops Copilot",
  description: "Support agent with production controls, over invented seed data",
};

const clerkKey = process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY;
// Clerk when its key is configured; the dev role picker otherwise (or when asked for explicitly).
// The API decides what a token may do: the picker only works against an API in AUTH_MODE=dev.
const mode = process.env.NEXT_PUBLIC_AUTH_MODE === "dev" || !clerkKey ? "dev" : "clerk";

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <>
      <Header mode={mode} />
      <main className="mx-auto max-w-4xl px-6 pb-16 pt-4">{children}</main>
    </>
  );
}

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-white text-slate-900 antialiased">
        {mode === "clerk" && clerkKey ? (
          <ClerkProvider publishableKey={clerkKey}>
            <ClerkAuthBridge>
              <Shell>{children}</Shell>
            </ClerkAuthBridge>
          </ClerkProvider>
        ) : (
          <DevAuthProvider>
            <Shell>{children}</Shell>
          </DevAuthProvider>
        )}
      </body>
    </html>
  );
}
