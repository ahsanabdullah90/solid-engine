// End-to-end tests against the running app: start it first (start.ps1 or start.sh).
// Not part of `npm test`; CI runs them in the full run only.
import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  testMatch: "**/*.e2e.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0, // an unstable test must show itself
  timeout: 180_000, // the app reads new files in the background
  expect: { timeout: 60_000 },
  outputDir: "../.solid_logs/e2e",
  reporter: [["list"]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.APP_URL ?? "http://localhost:5173",
    screenshot: "only-on-failure",
  },
});
