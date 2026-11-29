import { expect, test, type Page } from "@playwright/test";

import { gotoHydrated, loadRoute } from "./fixtures";

/**
 * Design-token, typography and native-form lock-ins for Rounds 1-2.
 *
 * These assertions cover the fixes an axe scan cannot see: control-boundary contrast, reading
 * measure and leading, tabular figures, the z-index scale, forced-colors / increased-contrast
 * behaviour, mobile field sizing and the form attributes that drive native keyboards.
 */

const resolveBackdrop = async (page: Page, selector: string) =>
  page.evaluate((sel) => {
    const parse = (value: string) => {
      const m = value.match(/rgba?\(([^)]+)\)/);
      if (!m) return null;
      const p = m[1].split(/[,\s/]+/).filter(Boolean).map(Number);
      return { r: p[0], g: p[1], b: p[2], a: p[3] ?? 1 };
    };
    const mix = (fg: { r: number; g: number; b: number; a: number }, bg: { r: number; g: number; b: number; a: number }) => ({
      r: fg.r * fg.a + bg.r * (1 - fg.a),
      g: fg.g * fg.a + bg.g * (1 - fg.a),
      b: fg.b * fg.a + bg.b * (1 - fg.a),
      a: 1,
    });
    const lum = (c: { r: number; g: number; b: number }) => {
      const ch = (v: number) => {
        const s = v / 255;
        return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
      };
      return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
    };
    const ratio = (a: { r: number; g: number; b: number }, b: { r: number; g: number; b: number }) => {
      const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
      return (hi + 0.05) / (lo + 0.05);
    };

    const el = document.querySelector(sel);
    if (!el) return null;
    const cs = getComputedStyle(el);
    const border = parse(cs.borderTopColor);
    const width = parseFloat(cs.borderTopWidth) || 0;
    if (!border || width === 0 || border.a === 0) return { skipped: true as const };

    let node: Element | null = el.parentElement;
    let bg = null as ReturnType<typeof parse> | null;
    while (node) {
      const candidate = parse(getComputedStyle(node).backgroundColor);
      if (candidate && candidate.a > 0) {
        bg = bg ? mix(bg, candidate) : candidate;
        if (bg.a >= 0.999) break;
      }
      node = node.parentElement;
    }
    bg = bg ?? { r: 255, g: 255, b: 255, a: 1 };
    const composited = border.a >= 0.999 ? border : mix(border, bg);
    return { skipped: false as const, ratio: ratio(composited, bg), color: cs.borderTopColor };
  }, selector);

test.describe("control boundaries (WCAG 1.4.11)", () => {
  for (const theme of ["light", "dark"] as const) {
    test(`form controls and outlined buttons keep a >= 3:1 boundary (${theme})`, async ({ page }) => {
      await loadRoute(page, "/prepare", theme);

      const targets = [
        "textarea",
        "select",
        'button[type="button"].hit-44',
        "header button.hit-44",
      ];
      for (const selector of targets) {
        const result = await resolveBackdrop(page, selector);
        if (!result || result.skipped) continue;
        expect(result.ratio, `${selector} border ${result.color} (${theme})`).toBeGreaterThanOrEqual(3);
      }
    });
  }
});

test.describe("typography", () => {
  for (const theme of ["light", "dark"] as const) {
    test(`prose stays within 75 characters and 1.5 leading (${theme})`, async ({ page }) => {
      await loadRoute(page, "/pricing", theme);

      const violations = await page.evaluate(() => {
        const bad: string[] = [];
        for (const el of Array.from(document.querySelectorAll<HTMLElement>("p, li, dd, blockquote"))) {
          const text = el.textContent?.trim() ?? "";
          if (text.length < 80) continue;
          const cs = getComputedStyle(el);
          const size = parseFloat(cs.fontSize);
          const probe = document.createElement("span");
          probe.textContent = "0000000000";
          probe.style.cssText = `position:absolute;visibility:hidden;font:${cs.font};letter-spacing:${cs.letterSpacing}`;
          document.body.appendChild(probe);
          const zero = probe.getBoundingClientRect().width / 10 || size * 0.55;
          probe.remove();
          const ch = el.getBoundingClientRect().width / zero;
          const leading = parseFloat(cs.lineHeight) / size;
          // Display pull-quotes are exempt from the running-text leading rule.
          const display = size >= 24;
          if (ch > 75) bad.push(`measure ${Math.round(ch)}ch: "${text.slice(0, 30)}"`);
          if (!display && leading < 1.45) bad.push(`leading ${leading.toFixed(2)}: "${text.slice(0, 30)}"`);
        }
        return bad;
      });

      expect(violations, violations.join(" | ")).toEqual([]);
    });
  }

  test("headings use balanced wrapping and body copy uses pretty wrapping", async ({ page }) => {
    await loadRoute(page, "/pricing", "light");
    const wrapping = await page.evaluate(() => {
      const heading = document.querySelector("h1");
      const paragraph = Array.from(document.querySelectorAll("p")).find((p) => (p.textContent?.trim().length ?? 0) > 120);
      return {
        heading: heading ? getComputedStyle(heading).textWrap || getComputedStyle(heading).textWrapMode : "",
        paragraph: paragraph ? getComputedStyle(paragraph).textWrap || getComputedStyle(paragraph).textWrapMode : "",
      };
    });
    expect(wrapping.heading).toBe("balance");
    expect(wrapping.paragraph).toBe("pretty");
  });

  test("numeric table cells and definitions use tabular figures", async ({ page }) => {
    await loadRoute(page, "/admin/reports", "light", "platform_admin");
    const nonTabular = await page.evaluate(() =>
      Array.from(document.querySelectorAll<HTMLElement>("table td, table th, dd, time, [data-numeric]"))
        .filter((el) => /\d/.test(el.textContent ?? ""))
        .filter((el) => !getComputedStyle(el).fontVariantNumeric.includes("tabular-nums"))
        .map((el) => el.textContent?.trim().slice(0, 20)),
    );
    expect(nonTabular, `numeric cells without tabular figures: ${nonTabular.join(", ")}`).toEqual([]);
  });
});

test.describe("z-index scale", () => {
  test("no element uses a z-index outside the documented scale", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const allowed = new Set(["auto", "0", "10", "20", "30", "40", "50", "60"]);
    const offenders = await page.evaluate((values) => {
      const allow = new Set(values);
      const bad: string[] = [];
      for (const el of Array.from(document.querySelectorAll<HTMLElement>("body *"))) {
        const cs = getComputedStyle(el);
        if (cs.position === "static") continue;
        if (!allow.has(cs.zIndex)) bad.push(`${el.tagName.toLowerCase()}.${(el.className || "").toString().split(/\s+/)[0]} z=${cs.zIndex}`);
      }
      return bad.slice(0, 5);
    }, Array.from(allowed));
    expect(offenders, offenders.join(", ")).toEqual([]);
  });
});

test.describe("native form ergonomics", () => {
  test("auth fields declare their purpose and keyboard type", async ({ page }) => {
    await loadRoute(page, "/register", "light", "user", [], "signed-out");

    const email = page.getByLabel("Email");
    await expect(email).toHaveAttribute("type", "email");
    await expect(email).toHaveAttribute("inputmode", "email");
    await expect(email).toHaveAttribute("autocomplete", "email");

    const password = page.getByLabel("Password");
    await expect(password).toHaveAttribute("autocomplete", "new-password");

    const invitation = page.getByLabel(/Invitation/);
    await expect(invitation).toHaveAttribute("autocomplete", "off");
    await expect(invitation).toHaveAttribute("spellcheck", "false");
  });

  test("free-text goals opt out of browser autofill", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const goal = page.getByRole("textbox").first();
    await expect(goal).toHaveAttribute("autocomplete", "off");
  });

  test("registering with empty required fields focuses the first invalid field", async ({ page }) => {
    await loadRoute(page, "/register", "light", "user", [], "signed-out");
    await page.getByRole("button", { name: /Create account/ }).click();

    await expect(page.getByLabel("Email")).toBeFocused();
    await expect(page.locator("main [role='alert']").first()).toBeVisible();
  });

  test("mobile fields render at 16px so iOS does not zoom on focus", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await loadRoute(page, "/sign-in", "light", "user", [], "signed-out");
    const size = await page.getByLabel("Email").evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
    expect(size).toBeGreaterThanOrEqual(16);
  });
});

test.describe("browser preferences", () => {
  test("forced colors: focus ring is a 3px system outline and shadows are removed", async ({ page }) => {
    await page.emulateMedia({ forcedColors: "active" });
    await loadRoute(page, "/prepare", "light");

    for (let i = 0; i < 20; i += 1) {
      await page.keyboard.press("Tab");
      const state = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        if (!el || el === document.body) return null;
        const cs = getComputedStyle(el);
        return { outlineWidth: cs.outlineWidth, outlineStyle: cs.outlineStyle };
      });
      if (state?.outlineStyle === "solid") {
        expect(parseFloat(state.outlineWidth), "system focus ring width").toBeGreaterThanOrEqual(3);
        const shadow = await page.evaluate(() => {
          const card = document.querySelector("main .shadow-soft, main .rounded-lg.border");
          return card ? getComputedStyle(card).boxShadow : "none";
        });
        expect(shadow, "shadows are removed in forced colors").toBe("none");
        return;
      }
    }
    throw new Error("no focusable control produced a system focus ring");
  });

  test("increased contrast strengthens borders and secondary ink", async ({ page }) => {
    await loadRoute(page, "/prepare", "light");
    const before = await page.evaluate(() => {
      const cs = getComputedStyle(document.documentElement);
      return { border: cs.getPropertyValue("--border-strong").trim(), muted: cs.getPropertyValue("--muted").trim() };
    });

    await page.emulateMedia({ contrast: "more" });
    const after = await page.evaluate(() => {
      const cs = getComputedStyle(document.documentElement);
      return { border: cs.getPropertyValue("--border-strong").trim(), muted: cs.getPropertyValue("--muted").trim() };
    });

    expect(after.border).not.toBe(before.border);
    expect(after.muted).not.toBe(before.muted);
    await gotoHydrated(page, "/prepare");
  });
});
