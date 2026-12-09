import { defineConfig } from "@playwright/test";

// Runs the whole local stack: uvicorn with dev sign-in and the demo model (no keys, no cost) and
// `next dev` with its dev rewrite to the API. Uses the installed Google Chrome, so no browser
// download is needed.
const API_PORT = 8010;
const WEB_PORT = 3010;

export default defineConfig({
  testDir: "./e2e",
  timeout: 120_000,
  expect: { timeout: 20_000 },
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    channel: "chrome",
    headless: true,
    trace: "off",
  },
  webServer: [
    {
      command: `uv run uvicorn main:app --port ${API_PORT}`,
      cwd: "../api",
      url: `http://127.0.0.1:${API_PORT}/api/health`,
      env: {
        AUTH_MODE: "dev",
        APP_ENV: "development",
        MODEL_TRANSPORT: "fake",
        LOG_LEVEL: "WARNING",
      },
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: `npx next dev --port ${WEB_PORT} --hostname 127.0.0.1`,
      url: `http://127.0.0.1:${WEB_PORT}`,
      env: {
        API_DEV_ORIGIN: `http://127.0.0.1:${API_PORT}`,
        NEXT_PUBLIC_AUTH_MODE: "dev",
        NEXT_TELEMETRY_DISABLED: "1",
      },
      reuseExistingServer: false,
      timeout: 180_000,
    },
  ],
});
