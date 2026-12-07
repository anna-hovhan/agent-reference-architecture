import path from "node:path";
import { fileURLToPath } from "node:url";

import type { NextConfig } from "next";

const appDir = path.dirname(fileURLToPath(import.meta.url));

// In production and under `vercel dev`, the top-level rewrites in vercel.json send
// /api/* to the FastAPI service before Next.js sees the request. This rewrite is only
// the local fallback for running `next dev` and uvicorn side by side: set
// API_DEV_ORIGIN=http://127.0.0.1:8000 to enable it.
const apiDevOrigin = process.env.API_DEV_ORIGIN;

const nextConfig: NextConfig = {
  poweredByHeader: false,
  reactStrictMode: true,
  // Keep Turbopack inside this app; otherwise it walks up and picks a lockfile outside the repo.
  turbopack: { root: appDir },
  // `vercel dev` proxies the page from 127.0.0.1:<port>; without this, Next.js blocks its own
  // dev resources (HMR, chunks) for that origin and the page never hydrates. Dev only.
  allowedDevOrigins: ["127.0.0.1", "localhost"],
  // Do not write AGENTS.md / upgrade notes into the repo during `next dev`.
  agentRules: false,
  experimental: { agentUpgrade: false },
  async rewrites() {
    if (!apiDevOrigin || process.env.NODE_ENV === "production") {
      return [];
    }
    return [{ source: "/api/:path*", destination: `${apiDevOrigin}/api/:path*` }];
  },
};

export default nextConfig;
