import { expect, test } from "@playwright/test";

import { LAYOUT_ROUTES, gotoHydrated, loadRoute } from "./fixtures";

/**
 * Responsive layout + overflow + target-size regression (Rounds 1-2).
 *
 * Locks in: WCAG 1.4.10 reflow (no horizontal scrolling down to 360px, including a 50+ item list
 * with a 200-character unbroken identifier) and the target-size floors: 24x24 everywhere
 * (2.5.8 AA), 44x44 for the primary mobile chrome and header controls (2.5.5 AAA).
 */
const VIEWPORTS = [
  { name: "mobile", width: 360, height: 800 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "desktop", width: 1440, height: 900 },
] as const;

const THEMES = ["light", "dark"] as const;

for (const viewport of VIEWPORTS) {
  test.describe(`layout @ ${viewport.name} (${viewport.width}x${viewport.height})`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    for (const theme of THEMES) {
      for (const route of LAYOUT_ROUTES) {
        test(`${route} does not scroll horizontally (${theme})`, async ({ page }) => {
          await loadRoute(page, route, theme);

          const overflow = await page.evaluate(() => ({
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth,
            offenders: Array.from(document.querySelectorAll("body *"))
              .filter((el) => {
                const r = el.getBoundingClientRect();
                return r.width > 1 && r.right > window.innerWidth + 1;
              })
              .slice(0, 4)
              .map((el) => `${el.tagName.toLowerCase()}.${(el.className || "").toString().split(/\s+/).slice(0, 3).join(".")}`),
          }));

          expect(
            overflow.scrollWidth,
            `horizontal overflow at ${viewport.width}px (${theme}) on ${route}; widest: ${overflow.offenders.join(", ")}`,
          ).toBeLessThanOrEqual(overflow.innerWidth);
        });
      }
    }
  });
}

test.describe("target sizes", () => {
  test.use({ viewport: { width: 360, height: 800 } });

  for (const theme of THEMES) {
    for (const route of ["/prepare", "/"] as const) {
    test(`all visible controls meet the 24x24 floor on ${route} (${theme})`, async ({ page }) => {
      await loadRoute(page, route, theme);

      const tooSmall = await page.evaluate(() => {
        const controls = Array.from(
          document.querySelectorAll<HTMLElement>(
            "main button, main a[href], header button, header a[href], nav a[href], main input:not([type=hidden]), main select, main textarea, [role=button], [role=tab]",
          ),
        );
        const bad: string[] = [];
        for (const el of controls) {
          const cs = getComputedStyle(el);
          if (cs.display === "none" || cs.visibility === "hidden") continue;
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          // WCAG 2.5.8 exceptions: inline links inside a sentence, and the skip link before focus.
          const inlineInText = cs.display === "inline" && !!el.closest("p, li, blockquote");
          const skipLink = el.classList.contains("sr-only");
          if (inlineInText || skipLink) continue;
          // `.hit-44` expands the pointer target with a centred pseudo-element.
          const after = getComputedStyle(el, "::after");
          const hitW = after.content !== "none" && after.position === "absolute" ? parseFloat(after.width) || 0 : 0;
          const hitH = after.content !== "none" && after.position === "absolute" ? parseFloat(after.height) || 0 : 0;
          const w = Math.max(r.width, hitW);
          const h = Math.max(r.height, hitH);
          if (w < 24 || h < 24) {
            bad.push(`${el.tagName.toLowerCase()} "${(el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 24)}" ${Math.round(w)}x${Math.round(h)}`);
          }
        }
        return bad;
      });

      expect(tooSmall, `controls below 24x24: ${tooSmall.join(" | ")}`).toEqual([]);
    });
    }

    test(`primary mobile chrome meets 44x44 (${theme})`, async ({ page }) => {
      await loadRoute(page, "/prepare", theme);

      // Header controls (logo, More, language, theme, account) and the bottom navigation.
      const controls = [
        page.getByRole("link", { name: "Ask4Mo - home" }),
        page.getByRole("button", { name: "More" }),
        page.getByRole("button", { name: "Language" }),
        page.getByRole("button", { name: /Switch to (dark|light) theme/ }),
        page.getByRole("button", { name: "Your account" }),
      ];
      for (const control of controls) {
        // Measure the POINTER target: `.hit-44` expands a compact control with a centred
        // pseudo-element, so a 36-40px chip still offers a 44x44 hit box (WCAG 2.5.5).
        const hit = await control.evaluate((el) => {
          const r = el.getBoundingClientRect();
          const after = getComputedStyle(el, "::after");
          const w = after.content !== "none" && after.position === "absolute" ? parseFloat(after.width) || 0 : 0;
          const h = after.content !== "none" && after.position === "absolute" ? parseFloat(after.height) || 0 : 0;
          return { width: Math.max(r.width, w), height: Math.max(r.height, h) };
        });
        expect(Math.round(hit.height), "primary control hit height").toBeGreaterThanOrEqual(44);
        expect(Math.round(hit.width), "primary control hit width").toBeGreaterThanOrEqual(44);
      }

      const nav = page.getByRole("navigation", { name: "Primary" }).last();
      for (const link of await nav.getByRole("link").all()) {
        const box = await link.boundingBox();
        expect(box, "nav item has no box").not.toBeNull();
        expect(Math.round(box!.height), "bottom navigation item height").toBeGreaterThanOrEqual(52);
      }
    });
  }

  test("a 200-character unbroken title wraps instead of widening the page", async ({ page }) => {
    await loadRoute(page, "/opportunities", "light");
    const items = page.getByRole("main").getByRole("listitem");
    await expect(items).toHaveCount(2);

    // The mock's first opportunity has a 200-char unbroken identifier.
    const title = items.first().getByText(/Senior Staff Principal/);
    await expect(title).toBeVisible();
    const box = await title.boundingBox();
    expect(box!.width).toBeLessThanOrEqual(360);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    expect(overflow).toBe(true);

    // Reloading keeps the same geometry (no late layout shift from the long string).
    await page.reload({ waitUntil: "domcontentloaded" });
    await gotoHydrated(page, "/opportunities");
    const again = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    expect(again).toBe(true);
  });
});
