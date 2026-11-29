import { defineConfig, devices } from "@playwright/test";

/**
 * UI/UX + accessibility regression suite (Rounds 1-2 lock-in).
 *
 * Separate from `playwright.config.ts` (the product E2E suite in `./e2e`) so the two can run
 * independently: this suite is deterministic, backend-free (all `/api/v1` calls are fulfilled at
 * the network layer) and scans both themes.
 *
 *   npm run test:ui-ux            # headless, starts a production build on :3102
 *   npm run test:ui-ux:headed     # same, with a visible browser
 *   BASE_URL=http://localhost:3101 npm run test:ui-ux   # reuse an already-running server
 */
const PORT = process.env.UI_UX_PORT || "3102";
const BASE_URL = process.env.BASE_URL || `http://localhost:${PORT}`;
const useExistingServer = Boolean(process.env.BASE_URL) || !process.env.CI;

export default defineConfig({
  testDir: "./tests/ui-ux-regression",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  // Deterministic: one worker, no retries, no parallel theme/viewport races.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never", outputFolder: "playwright-report-ui-ux" }]] : [["list"]],
  use: {
    baseURL: BASE_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    colorScheme: "light",
  },
  projects: [{ name: "ui-ux", use: { ...devices["Desktop Chrome"] } }],
  ...(process.env.BASE_URL
    ? {}
    : {
        webServer: {
          command: `npm run build && npm run start -- --port ${PORT}`,
          url: BASE_URL,
          reuseExistingServer: useExistingServer,
          timeout: 180_000,
        },
      }),
});
