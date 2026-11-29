import { expect, test } from "@playwright/test";

import { gotoHydrated, loadRoute } from "./fixtures";

/**
 * Dark-mode quality and resilience (Rounds 1-2).
 *
 * Locks in: theme persistence, no pure-white glare on dark surfaces, a real loading state for slow
 * reads, an announced recoverable error, a submit button that locks while a request is in flight,
 * and no horizontal reflow or significant layout shift in any of those states.
 */

const PROGRESS_BODY = {
  interviews_completed: 0,
  answers_evaluated: 0,
  average_practice_score: null,
  most_common_improvement_area: null,
  average_answer_seconds: null,
  recent_interviews: [],
  access: { restricted: false, window: null },
};

test.describe("theme persistence", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("the chosen theme survives a reload and the toggle flips it back", async ({ page }) => {
    await loadRoute(page, "/prepare", "dark");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

    await page.reload({ waitUntil: "domcontentloaded" });
    await gotoHydrated(page, "/prepare");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

    await page.getByRole("button", { name: /Switch to light theme/ }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.reload({ waitUntil: "domcontentloaded" });
    await gotoHydrated(page, "/prepare");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  });
});

test.describe("dark surfaces", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  for (const route of ["/", "/pricing", "/prepare", "/settings", "/admin/jobs"] as const) {
    test(`${route} has no pure-white container background in dark mode`, async ({ page }) => {
      await loadRoute(page, route, "dark", route.startsWith("/admin") ? "platform_admin" : "user");
      if (route === "/admin/jobs") await expect(page.getByText("Filter the queue")).toBeVisible();

      const whites = await page.evaluate(() => {
        const offenders: string[] = [];
        const selectors = "body, main, header, section, article, aside, div, nav, form, li, table, td, th";
        for (const el of Array.from(document.querySelectorAll<HTMLElement>(selectors))) {
          const bg = getComputedStyle(el).backgroundColor;
          if (bg === "rgb(255, 255, 255)") {
            offenders.push(`${el.tagName.toLowerCase()}.${(el.className || "").toString().split(/\s+/).slice(0, 3).join(".")}`);
            if (offenders.length >= 5) break;
          }
        }
        return offenders;
      });

      expect(whites, `pure white surfaces in dark mode: ${whites.join(", ")}`).toEqual([]);
    });
  }
});

test.describe("slow and failing API", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("a slow read shows a labelled loading state, then the page, without overflow", async ({ page }) => {
    // The preparation-memory region renders a labelled `role=status` skeleton while it loads.
    await loadRoute(page, "/progress", "light", "user", [{ match: "/memory", delayMs: 1200, body: { memories: [] } }]);

    const loading = page.locator("main [role='status']").first();
    await expect(loading).toBeVisible();

    await expect(page.getByRole("heading", { level: 1, name: "Progress" })).toBeVisible();
    await expect(loading).toHaveCount(0, { timeout: 10_000 });
    const fits = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    expect(fits).toBe(true);
  });

  test("a failed read is announced, keeps the page heading, and does not shift the layout", async ({ page }) => {
    await page.addInitScript(() => {
      (window as unknown as { __cls: number }).__cls = 0;
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries() as unknown as Array<{ hadRecentInput: boolean; value: number }>) {
          if (!entry.hadRecentInput) (window as unknown as { __cls: number }).__cls += entry.value;
        }
      }).observe({ type: "layout-shift", buffered: true });
    });

    await loadRoute(page, "/progress", "light", "user", [
      { match: "/progress", status: 500, body: { error: { code: "server_error", message: "That request could not be processed." } } },
    ]);

    const alert = page.locator("main [role='alert']").first();
    await expect(alert).toBeVisible();
    await expect(page.getByRole("heading", { level: 1, name: "Progress" })).toBeVisible();

    const [fits, cls] = await page.evaluate(() => [
      document.documentElement.scrollWidth <= window.innerWidth + 1,
      (window as unknown as { __cls?: number }).__cls ?? 0,
    ]);
    expect(fits).toBe(true);
    // A failing read must not reflow the page (Core Web Vitals "good" threshold is 0.1).
    expect(cls).toBeLessThan(0.1);
  });

  test("the sign-in submit locks while the request is in flight and reports a safe error", async ({ page }) => {
    await loadRoute(page, "/sign-in", "light", "user", [
      { match: "/auth/login", status: 401, delayMs: 1500, body: { error: { code: "invalid_credentials", message: "Email or password is incorrect." } } },
    ], "signed-out");

    await page.getByLabel("Email").fill("candidate@example.com");
    await page.getByLabel("Password").fill("correct horse battery staple");
    // The accessible name changes to "Signing in…" while pending, so match the stable stem.
    const submit = page.getByRole("button", { name: /^Sign(ing)? in/ });
    await submit.click();

    // While the request is pending the control is disabled and labelled (no duplicate submits).
    await expect(submit).toBeDisabled();
    await expect(submit).toHaveText(/Signing in/);

    const error = page.locator("main [role='alert']").first();
    await expect(error).toBeVisible();
    await expect(page.getByRole("button", { name: /^Sign in/ })).toBeEnabled();
    const fits = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    expect(fits).toBe(true);
  });
});
