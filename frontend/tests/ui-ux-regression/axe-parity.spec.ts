import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import {
  ADMIN_ROUTES,
  ALL_ROUTES,
  formatAxeViolations,
  gotoHydrated,
  loadRoute,
  type Role,
  type Theme,
} from "./fixtures";

/**
 * Automated axe scans in both themes.
 *
 * Round 1 fixed WCAG 2.2 AA (landmarks, names, labels, contrast, target floor); Round 2 pushed AAA
 * contrast and forced-colors behaviour. These scans are the permanent tripwire: a single new
 * violation fails CI with the rule, selector and HTML snippet.
 */
const A11Y_TAGS = ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"];
/** The AAA contrast rule remediated in Round 2 (>= 7:1 body, >= 4.5:1 large). */
const AAA_CONTRAST_RULES = ["color-contrast-enhanced"];

const roleFor = (route: string): Role => ((ADMIN_ROUTES as readonly string[]).includes(route) ? "platform_admin" : "user");

/** Auth-only pages redirect a signed-in visitor to /app; scan them signed out so the page is real. */
const AUTH_ONLY = new Set(["/sign-in", "/register", "/forgot-password"]);
const sessionFor = (route: string) => (AUTH_ONLY.has(route) ? "signed-out" : "signed-in") as "signed-in" | "signed-out";

async function scan(page: Page) {
  const aa = await new AxeBuilder({ page }).withTags(A11Y_TAGS).analyze();
  expect(aa.violations, `WCAG A/AA violations:\n${formatAxeViolations(aa.violations)}`).toEqual([]);

  const aaa = await new AxeBuilder({ page }).withRules(AAA_CONTRAST_RULES).analyze();
  // `incomplete` is expected for text over photography/gradients (axe cannot compute it); the
  // deterministic contrast measurements for those pages live in `scripts/audit-ui-r2.mjs`.
  expect(aaa.violations, `WCAG AAA contrast violations:\n${formatAxeViolations(aaa.violations)}`).toEqual([]);
}

async function waitForPageContent(page: Page, route: string) {
  if (route === "/admin/jobs") await expect(page.getByText("Filter the queue")).toBeVisible();
  if (route === "/admin/speech") await expect(page.getByText("Server speech: not active")).toBeVisible();
  if (route === "/opportunities/1") await expect(page.getByRole("heading", { level: 1, name: "Senior Staff Principal Distinguished Engineering Programme Manager International Platforms Reliability" })).toBeVisible();
}

async function load(page: Page, route: string, theme: Theme, role: Role) {
  await loadRoute(page, route, theme, role, [], sessionFor(route));
  await waitForPageContent(page, route);
}

test.describe("axe - both themes", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  for (const route of ALL_ROUTES) {
    test(`${route} has zero WCAG A/AA and AAA-contrast violations`, async ({ page }) => {
      await load(page, route, "light", roleFor(route));

      await test.step("light theme", async () => {
        expect(await page.locator("html").getAttribute("data-theme")).toBe("light");
        await waitForPageContent(page, route);
        await scan(page);
      });

      await test.step("dark theme", async () => {
        await page.evaluate(() => localStorage.setItem("iic-theme", "dark"));
        await page.reload({ waitUntil: "domcontentloaded" });
        await gotoHydrated(page, route);
        expect(await page.locator("html").getAttribute("data-theme")).toBe("dark");
        await waitForPageContent(page, route);
        await scan(page);
      });
    });
  }
});

test.describe("unknown route (404)", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("the not-found page is themed, localized and accessible in both themes", async ({ page }) => {
    await loadRoute(page, "/this-route-does-not-exist", "light");

    for (const theme of ["light", "dark"] as const) {
      if (theme === "dark") {
        await page.evaluate(() => localStorage.setItem("iic-theme", "dark"));
        await page.reload({ waitUntil: "domcontentloaded" });
        await gotoHydrated(page, "/this-route-does-not-exist");
      }
      // Round 1 C-01: the built-in page rendered black-on-dark (1.14:1); this one is themed.
      await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
      await expect(page.getByRole("link", { name: "Go to Ask4Mo" })).toBeVisible();
      await scan(page);
    }
  });
});

test.describe("axe - open overlays", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("header menus (More, account, language) are accessible in both themes", async ({ page }) => {
    await load(page, "/prepare", "light", "user");

    const menus = [
      page.getByRole("button", { name: "More" }),
      page.getByRole("button", { name: "Your account" }),
      page.getByRole("button", { name: "Language" }),
    ];
    const labels = ["More", "account", "language"];

    for (const theme of ["light", "dark"] as const) {
      if (theme === "dark") {
        await page.evaluate(() => localStorage.setItem("iic-theme", "dark"));
        await page.reload({ waitUntil: "domcontentloaded" });
        await gotoHydrated(page, "/prepare");
      }
      for (let i = 0; i < menus.length; i += 1) {
        await menus[i].click();
        await expect(page.getByRole("menu")).toBeVisible();
        await scan(page);
        await page.keyboard.press("Escape");
        await expect(page.getByRole("menu")).toHaveCount(0);
        await test.info().attach(`open-menu-${labels[i]}-${theme}`, { body: "menu scanned", contentType: "text/plain" });
      }
    }
  });

  test("destructive confirmation dialog is accessible in both themes", async ({ page }) => {
    await load(page, "/opportunities/1", "light", "user");

    for (const theme of ["light", "dark"] as const) {
      if (theme === "dark") {
        await page.evaluate(() => localStorage.setItem("iic-theme", "dark"));
        await page.reload({ waitUntil: "domcontentloaded" });
        await gotoHydrated(page, "/opportunities/1");
      }
      await page.getByRole("button", { name: "Delete" }).first().click();
      const dialog = page.getByRole("alertdialog");
      await expect(dialog).toBeVisible();
      await scan(page);
      await page.keyboard.press("Escape");
      await expect(dialog).toHaveCount(0);
    }
  });
});
