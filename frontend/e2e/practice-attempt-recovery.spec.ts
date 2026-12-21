import { expect, test } from "@playwright/test";

test("recovery works without browser metadata or resubmitting preparation", async ({ page }) => {
  const writes: string[] = [];
  let reads = 0;
  await page.addInitScript(() => Object.defineProperty(window, "localStorage", {
    configurable: true, get() { throw new DOMException("Denied", "SecurityError"); },
  }));
  await page.route("**/api/v1/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (req.method() === "POST") writes.push(path);
    const ok = (json: unknown) => route.fulfill({ json });
    if (path.endsWith("/auth/me")) return ok({
      user_id: 1, email: "fixture@example.com", status: "active", display_name: null, providers: ["password"],
      email_verified: true, auth_method: "session", platform_role: "user", tier: "basic", capabilities: [],
      interface_locale: "en", conversation_language: "en", coaching_style: "balanced",
      response_detail: "brief", career_geography: "", target_role: "", onboarding_completed: true, onboarding_step: 0,
    });
    if (path.endsWith("/interviews/options")) return ok({ career_levels: ["senior"], interview_types: [], difficulty_levels: [] });
    if (path.endsWith("/documents")) return ok({ documents: [] });
    if (path.endsWith("/stories")) return ok({ stories: [] });
    if (path.endsWith("/interviews/creation-attempts")) {
      expect(req.method()).toBe("GET");
      expect(req.postData()).toBeNull();
      const state = ["DISPATCHING", "HELD", "READY", "COMPLETED"][reads++];
      const operation = { attempt_id: "a".repeat(32), version: reads, state };
      const details = state === "READY" ? { allowed_actions: ["RESUME"], session_id: "owned" } :
        state === "COMPLETED" ? { allowed_actions: ["HISTORY"], report_id: 44 } :
          { allowed_actions: [state === "HELD" ? "SUPPORT" : "CHECK"] };
      return ok({ revision: "b".repeat(64), blocked: state === "HELD", attempts: [{ ...operation, ...details }] });
    }
    return ok({});
  });
  await page.goto("/practice");
  const check = page.getByRole("button", { name: "Check again" });
  await expect(page.getByText(/already being processed/)).toBeVisible();
  await check.press("Enter");
  await expect(page.locator('a[href="/support"]').filter({ hasText: /contact support/i }).first()).toBeVisible();
  await check.press("Enter");
  await expect(page.getByRole("link", { name: "Resume interview" })).toHaveAttribute("href", "/practice?session=owned");
  await check.press("Enter");
  await expect(page.locator('a[href="/history/44"]')).toBeVisible();
  expect(reads).toBe(4);
  expect(writes).toEqual([]);
});

test("keyboard cancellation reconciles a lost response by status only with storage denied", async ({ page }) => {
  const id = "c".repeat(32);
  const calls: string[] = [];
  let retired = false;
  await page.addInitScript(() => Object.defineProperty(window, "localStorage", {
    configurable: true, get() { throw new DOMException("Denied", "SecurityError"); },
  }));
  await page.route("**/api/v1/**", async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const ok = (json: unknown) => route.fulfill({ json });
    if (path.endsWith("/auth/me")) return ok({
      user_id: 1, email: "fixture@example.com", status: "active", display_name: null, providers: ["password"],
      email_verified: true, auth_method: "session", platform_role: "user", tier: "basic", capabilities: [],
      interface_locale: "en", conversation_language: "en", coaching_style: "balanced",
      response_detail: "brief", career_geography: "", target_role: "", onboarding_completed: true, onboarding_step: 0,
    });
    if (path.endsWith("/interviews/options")) return ok({ career_levels: ["senior"], interview_types: [], difficulty_levels: [] });
    if (path.endsWith("/documents")) return ok({ documents: [] });
    if (path.endsWith("/stories")) return ok({ stories: [] });
    if (req.method() === "POST") {
      calls.push("cancel");
      expect(path).toBe("/api/v1/interviews/creation-attempts/" + id + "/retire");
      expect(req.postDataJSON()).toEqual({ version: 2 });
      retired = true;
      return route.abort("failed");
    }
    if (path.endsWith("/creation-attempts/" + id)) {
      expect(retired).toBe(true);
      calls.push("status");
      return ok({ attempt_id: id, version: 3, state: "RETIRED", allowed_actions: [] });
    }
    if (path.endsWith("/creation-attempts")) {
      calls.push("list");
      return ok({ revision: "a".repeat(64), blocked: false, attempts: retired ? [] : [
        { attempt_id: id, state: "ALLOCATED", version: 2, allowed_actions: ["RETIRE"] },
      ] });
    }
    return ok({});
  });
  await page.goto("/practice");
  const button = page.getByRole("button", { name: "Cancel", exact: true });
  await button.press("Enter");
  await expect(page.locator("main p[role=status]").filter({ hasText: "Continue practice" })).toBeFocused();
  await expect(button).toHaveCount(0);
  expect(calls).toEqual(["list", "cancel", "status", "list"]);
});
