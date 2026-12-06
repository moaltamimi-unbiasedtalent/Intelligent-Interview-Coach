import { expect, test, type Page } from "@playwright/test";
import type { ActiveSessionSummary } from "@/lib/api/types";

// P10B-W9.2 - Progress/History outage recovery (E2E). Proves the Pilot failure is closed:
// during a backend outage the candidate sees ONE truthful, recoverable error (never the duplicate
// "Couldn't load practice progress." + big "Something went wrong / check your connection"), and a
// single Retry recovers in place - same route, no full reload, no re-login.
//
// The outage is simulated with deterministic request interception (no flaky sleeps); this proves
// FRONTEND recovery behaviour, not real process supervision. Auth stays valid throughout, proving a
// temporary outage never forces sign-in.

function account() {
  return {
    user_id: 1, email: "u@example.com", display_name: null, platform_role: "user", tier: "basic",
    status: "active", email_verified: true, providers: ["password"], auth_method: "session",
    capabilities: [], response_detail: "brief", interface_locale: "en",
    conversation_language: "en", coaching_style: "balanced", career_geography: "", target_role: "",
    onboarding_completed: true, onboarding_step: 0,
  };
}
const PRACTICE = {
  interviews_completed: 2, answers_evaluated: 5, average_practice_score: 70,
  most_common_improvement_area: null, average_answer_seconds: 60, recent_interviews: [],
};
const RESUMABLE_SESSION = {
  session_id: "resume-recovery-e2e", state: "AWAITING_ANSWER", question_number: 1,
  questions_planned: 5, target_role: "Test Recovery Role", updated_at: "2026-11-30T12:00:00Z",
} satisfies ActiveSessionSummary;

async function mock(page: Page, ctrl: { down: boolean }) {
  await page.route("**/api/v1/**", async (route) => {
    const url = route.request().url();
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", headers: { "x-request-id": "rid-1" }, body: JSON.stringify(body) });
    if (url.includes("/auth/me")) return json(account()); // auth ALWAYS valid (no forced logout)
    if (url.includes("/capabilities")) return json({ agent_coach_enabled: false, realtime_voice_enabled: false, company_research_enabled: false });
    if (route.request().method() === "GET" && new URL(url).pathname === "/api/v1/interviews") {
      if (ctrl.down) return route.abort("failed");
      return json({ sessions: [RESUMABLE_SESSION] });
    }
    // Read data regions honour the outage switch.
    if (url.includes("/progress") || url.includes("/memory") || url.includes("/history")) {
      if (ctrl.down) return route.abort("failed");
      if (url.includes("/progress")) return json(PRACTICE);
      if (url.includes("/memory")) return json({ memories: [] });
      if (url.includes("/history")) return json({ interviews: [] });
    }
    return json({});
  });
}

test("Progress: outage shows ONE truthful recoverable error, then Retry recovers in place", async ({ page }) => {
  const ctrl = { down: true };
  await mock(page, ctrl);

  await page.goto("/progress");

  // Exactly ONE page-level catastrophic error - never the Pilot's duplicate pattern.
  const alert = page.getByRole("alert").filter({ hasText: /something went wrong/i });
  await expect(alert).toHaveCount(1);
  await expect(alert).not.toContainText(/check your (internet|connection)/i);
  await expect(page.getByText(/Couldn.t load practice progress\./i)).toHaveCount(0);
  const retry = page.getByRole("button", { name: /try again/i });
  await expect(retry).toHaveCount(1);

  // Restore the backend and retry in place.
  ctrl.down = false;
  await retry.click();

  // Recovered content appears; the error is gone; still on /progress; auth intact (no sign-in).
  await expect(page.getByRole("heading", { name: "Practice progress" })).toBeVisible();
  await expect(page.getByText(/Nothing saved yet\./i)).toBeVisible(); // memory empty state, not an error
  await expect(page.getByRole("alert").filter({ hasText: /something went wrong/i })).toHaveCount(0);
  expect(new URL(page.url()).pathname).toBe("/progress");
});

test("Progress: one region can fail while the other stays usable (memory ok, practice fails)", async ({ page }) => {
  // Practice fails, memory succeeds (empty) -> memory region usable, a compact section error for
  // practice with Retry, and NO page-level catastrophic card.
  await page.route("**/api/v1/**", async (route) => {
    const url = route.request().url();
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", headers: { "x-request-id": "r" }, body: JSON.stringify(body) });
    if (url.includes("/auth/me")) return json(account());
    if (url.includes("/capabilities")) return json({ agent_coach_enabled: false, realtime_voice_enabled: false, company_research_enabled: false });
    if (url.includes("/progress")) return route.abort("failed");
    if (url.includes("/memory")) return json({ memories: [] });
    return json({});
  });

  await page.goto("/progress");
  await expect(page.getByText(/Nothing saved yet\./i)).toBeVisible(); // memory region usable
  await expect(page.getByRole("button", { name: /try again/i })).toHaveCount(1); // practice section retry
  await expect(page.getByText("Something went wrong")).toHaveCount(0); // not the giant page card
});

test("History: outage shows a truthful recoverable error, then Retry recovers in place", async ({ page }) => {
  const ctrl = { down: true };
  await mock(page, ctrl);
  let resumableReads = 0;
  let completedReads = 0;
  let authReads = 0;
  const writes: string[] = [];
  const authRecovery: string[] = [];
  const interviewRequests: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) writes.push(`${request.method()} ${path}`);
    if (path.startsWith("/api/v1/auth/") && path !== "/api/v1/auth/me") authRecovery.push(path);
    if (path.startsWith("/api/v1/interviews")) interviewRequests.push(`${request.method()} ${path}`);
    if (request.method() !== "GET") return;
    if (path === "/api/v1/auth/me") authReads += 1;
    if (path === "/api/v1/interviews") resumableReads += 1;
    if (path === "/api/v1/history/interviews") completedReads += 1;
  });

  await page.goto("/history");
  const alert = page.getByRole("alert").filter({ hasText: /something went wrong/i });
  await expect(alert).toBeVisible();
  await expect(alert).not.toContainText(/check your (internet|connection)/i);

  const resumable = page.getByTestId("resumable-practice");
  const resumableRetry = resumable.getByRole("button", { name: /try again/i });
  await expect(resumable.getByRole("alert")).toBeVisible();
  await expect(resumableRetry).toBeVisible();
  await expect(resumableRetry).toHaveCount(1);
  await expect(alert.getByRole("button", { name: /try again/i })).toHaveCount(1);
  expect(resumableReads).toBeGreaterThan(0);
  expect(authReads).toBeGreaterThan(0);
  const initialResumableReads = resumableReads;
  const initialAuthReads = authReads;

  ctrl.down = false;
  await alert.getByRole("button", { name: /try again/i }).click();

  await expect(page.getByText(/No completed interviews yet/i)).toBeVisible(); // empty state, not an error
  await expect(page.getByRole("alert").filter({ hasText: /something went wrong/i })).toHaveCount(0);
  expect(resumableReads).toBe(initialResumableReads);
  await expect(resumableRetry).toBeVisible();
  await expect(resumable.getByRole("alert")).toBeVisible();

  // Each region owns its retry; the resumable read must not reload completed History.
  const recoveredCompletedReads = completedReads;
  const [response] = await Promise.all([
    page.waitForResponse((response) => response.request().method() === "GET" &&
      new URL(response.url()).pathname === "/api/v1/interviews"),
    resumableRetry.click(),
  ]);
  await expect.poll(() => resumableReads).toBe(initialResumableReads + 1);
  await expect(resumable.getByRole("alert")).toHaveCount(0);
  await expect(resumableRetry).toHaveCount(0);
  await expect(resumable.getByRole("status")).toHaveCount(0);
  const resumeLink = resumable.getByRole("link", { name: /Test Recovery Role/ });
  await expect(resumeLink).toBeVisible();
  await expect(resumeLink).toHaveAttribute("href", "/practice?session=resume-recovery-e2e");
  expect(response.status()).toBe(200);
  expect(await response.json()).toEqual({ sessions: [RESUMABLE_SESSION] });
  expect(completedReads).toBe(recoveredCompletedReads);
  expect(authReads).toBe(initialAuthReads);
  expect(writes).toEqual([]);
  expect(authRecovery).toEqual([]);
  expect(interviewRequests).toEqual(Array.from({ length: initialResumableReads + 1 }, () => "GET /api/v1/interviews"));
  await expect(page.getByText(/No completed interviews yet/i)).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/history");
});

test("History: resumable recovery cannot hide a completed-History failure", async ({ page }) => {
  const ctrl = { down: true };
  await mock(page, ctrl);
  let resumableReads = 0;
  let completedReads = 0;
  const writes: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) writes.push(`${request.method()} ${path}`);
    if (request.method() !== "GET") return;
    if (path === "/api/v1/interviews") resumableReads += 1;
    if (path === "/api/v1/history/interviews") completedReads += 1;
  });
  await page.goto("/history");
  const alert = page.getByRole("alert").filter({ hasText: /something went wrong/i });
  const resumable = page.getByTestId("resumable-practice");
  await expect(alert).toBeVisible();
  await expect(resumable.getByRole("alert")).toBeVisible();
  const initialCompletedReads = completedReads;

  ctrl.down = false;
  await resumable.getByRole("button", { name: /try again/i }).click();
  await expect(resumable.getByRole("link", { name: /Test Recovery Role/ })).toHaveAttribute("href", "/practice?session=resume-recovery-e2e");
  await expect(resumable.getByRole("alert")).toHaveCount(0);
  await expect(resumable.getByRole("button", { name: /try again/i })).toHaveCount(0);
  await expect(resumable.getByRole("status")).toHaveCount(0);
  await expect(alert).toBeVisible();
  expect(completedReads).toBe(initialCompletedReads);

  const recoveredResumableReads = resumableReads;
  await alert.getByRole("button", { name: /try again/i }).click();
  await expect(page.getByText(/No completed interviews yet/i)).toBeVisible();
  await expect(alert).toHaveCount(0);
  await expect(resumable.getByRole("link", { name: /Test Recovery Role/ })).toBeVisible();
  expect(resumableReads).toBe(recoveredResumableReads);
  expect(writes).toEqual([]);
  expect(new URL(page.url()).pathname).toBe("/history");
});

test("Progress recovery error/retry renders at mobile width (390px)", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 780 });
  const ctrl = { down: true };
  await mock(page, ctrl);
  await page.goto("/progress");
  const retry = page.getByRole("button", { name: /try again/i });
  await expect(retry).toBeVisible();
  // The Retry control is reachable and not clipped off-screen at phone width.
  // The two Progress resources settle independently (a section error can be replaced by the single page-level error),
  // so read the CURRENT rectangle from the live locator inside a retrying assertion instead of one point-in-time read.
  await expect
    .poll(async () => {
      const box = await retry.boundingBox();
      return box !== null && box.x >= 0 && box.x + box.width <= 390;
    })
    .toBe(true);
});
