import { expect, test, type Page } from "@playwright/test";

import { loadRoute } from "./fixtures";

/**
 * Keyboard navigation, focus visibility and motion hygiene (Rounds 1-2).
 *
 * Locks in: the skip link, a visible `:focus-visible` ring on every control, WAI-ARIA menu
 * behaviour (Enter/Space opens, Arrow keys rove, Escape closes and returns focus) and the
 * reduced-motion collapse.
 */

const FOCUS_RING = async (page: Page) => {
  return page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body) return null;
    const cs = getComputedStyle(el);
    const outlined = cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0;
    const shadowed = cs.boxShadow !== "none" && cs.boxShadow.trim() !== "";
    // Is the control actually the topmost element at its own centre (nothing covers it)?
    const r = el.getBoundingClientRect();
    const topmost = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    const covered = !topmost || !(topmost === el || el.contains(topmost));
    return {
      label: (el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 40),
      outlined,
      shadowed,
      covered,
      width: Math.round(r.width),
      height: Math.round(r.height),
    };
  });
};

test.describe("keyboard", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("skip link is the first stop, becomes visible, and moves focus to main", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");

    await page.keyboard.press("Tab");
    const skip = page.getByRole("link", { name: "Skip to content" });
    await expect(skip).toBeFocused();
    const box = await skip.boundingBox();
    expect(box, "skip link must become visible when focused").not.toBeNull();
    expect(box!.width).toBeGreaterThan(40);
    expect(box!.height).toBeGreaterThan(24);

    await page.keyboard.press("Enter");
    await expect
      .poll(() => page.evaluate(() => (document.activeElement as HTMLElement | null)?.id ?? ""), { timeout: 5_000 })
      .toBe("main");
  });

  test("every header control shows a visible, unobscured focus ring", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");

    const seen: string[] = [];
    for (let i = 0; i < 12; i += 1) {
      await page.keyboard.press("Tab");
      const state = await FOCUS_RING(page);
      expect(state, `tab stop ${i} has no focused element`).not.toBeNull();
      expect(state!.covered, `"${state!.label}" is covered by another layer`).toBe(false);
      expect(state!.outlined || state!.shadowed, `"${state!.label}" has no visible focus indicator`).toBe(true);
      seen.push(state!.label);
      if (seen.includes("Your account")) break;
    }
    expect(seen.length, "walked less than the header chrome").toBeGreaterThan(3);
  });

  test("More menu: Enter opens, ArrowDown roves, Escape closes and restores focus", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const trigger = page.getByRole("button", { name: "More" });
    await trigger.focus();
    await page.keyboard.press("Enter");

    const menu = page.getByRole("menu");
    await expect(menu).toBeVisible();
    await expect(page.getByRole("menuitem").first()).toBeFocused();

    await page.keyboard.press("ArrowDown");
    const second = page.getByRole("menuitem").nth(1);
    await expect(second).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(menu).toHaveCount(0);
    await expect(trigger).toBeFocused();
  });

  test("account menu: Escape closes and restores focus", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const trigger = page.getByRole("button", { name: "Your account" });
    await trigger.click();
    await expect(page.getByRole("menu")).toBeVisible();
    await expect(page.getByRole("menuitem").first()).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(page.getByRole("menu")).toHaveCount(0);
    await expect(trigger).toBeFocused();
  });

  test("language menu: arrow keys move the selection, Escape restores focus", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const trigger = page.getByRole("button", { name: "Language" });
    await trigger.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("menu")).toBeVisible();
    await expect(page.getByRole("menuitemradio").first()).toBeFocused();

    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("menuitemradio").nth(1)).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(page.getByRole("menu")).toHaveCount(0);
    await expect(trigger).toBeFocused();
  });

  test("confirmation dialog: focus starts on Cancel, Escape cancels and returns to the trigger", async ({ page }) => {
    await loadRoute(page, "/opportunities/1", "light");
    const trigger = page.getByRole("button", { name: "Delete" }).first();
    await trigger.click();

    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(trigger).toBeFocused();
  });

  test("Tab is trapped inside the confirmation dialog", async ({ page }) => {
    await loadRoute(page, "/opportunities/1", "light");
    await page.getByRole("button", { name: "Delete" }).first().click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toBeVisible();

    for (let i = 0; i < 6; i += 1) {
      await page.keyboard.press("Tab");
      const inside = await page.evaluate(() => {
        const active = document.activeElement;
        const dlg = document.querySelector('[role="alertdialog"]');
        return !!dlg && !!active && dlg.contains(active);
      });
      expect(inside, `focus escaped the dialog on Tab ${i + 1}`).toBe(true);
    }
  });
});

test.describe("keyboard - 360px", () => {
  test.use({ viewport: { width: 360, height: 800 } });

  test("the mobile tab set follows the WAI-ARIA tabs pattern", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const tablist = page.getByRole("tablist");
    await expect(tablist).toBeVisible();
    const tabs = page.getByRole("tab");
    await expect(tabs).toHaveCount(2);

    await tabs.first().focus();
    await expect(tabs.first()).toHaveAttribute("aria-selected", "true");
    await page.keyboard.press("ArrowRight");
    await expect(tabs.nth(1)).toBeFocused();
    await expect(tabs.nth(1)).toHaveAttribute("aria-selected", "true");
    await page.keyboard.press("ArrowLeft");
    await expect(tabs.first()).toBeFocused();
  });

  test("the bottom navigation is reachable and shows focus rings", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    await page.getByRole("navigation", { name: "Primary" }).last().getByRole("link", { name: "Progress" }).focus();
    const state = await FOCUS_RING(page);
    expect(state).not.toBeNull();
    expect(state!.outlined || state!.shadowed).toBe(true);
    expect(state!.covered).toBe(false);
  });
});

test.describe("reduced motion", () => {
  test.use({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });

  test("animations and transitions collapse to ~0s", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const timings = await page.evaluate(() => {
      const button = document.querySelector("main button");
      const cs = button ? getComputedStyle(button) : null;
      const toSeconds = (value: string) =>
        value
          .split(",")
          .map((part) => part.trim())
          .map((part) => (part.endsWith("ms") ? parseFloat(part) / 1000 : parseFloat(part)))
          .reduce((max, v) => Math.max(max, Number.isFinite(v) ? v : 0), 0);
      return {
        transition: cs ? toSeconds(cs.transitionDuration) : 0,
        animation: cs ? toSeconds(cs.animationDuration) : 0,
      };
    });
    expect(timings.transition, "transition duration under reduced motion").toBeLessThanOrEqual(0.05);
    expect(timings.animation, "animation duration under reduced motion").toBeLessThanOrEqual(0.05);
  });
});
