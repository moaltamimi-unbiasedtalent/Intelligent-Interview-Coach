/**
 * One-off UI/UX compliance auditor (Phase 1-2 evidence capture).
 * Run: node scripts/audit-ui.mjs [baseUrl] [outFile]
 *
 * Measures, per route x theme x viewport:
 *  - WCAG 1.4.3 text contrast (effective colour over the resolved backdrop)
 *  - WCAG 1.4.11 non-text contrast for control borders
 *  - WCAG 2.5.8 / 2.5.5 target sizes
 *  - 1.4.10 horizontal reflow overflow
 *  - 1.3.1 / 4.1.2 semantics: heading order, accessible names, label association, landmark regions
 *  - duplicate ids
 * Read-only: no writes, no network mutation.
 */
import { chromium } from "@playwright/test";
import { writeFileSync } from "node:fs";

const BASE = process.argv[2] || "http://localhost:3101";
const OUT = process.argv[3] || "/tmp/iic-audit/audit.json";

const ROUTES = [
  "/", "/product", "/pricing", "/trust", "/about", "/getting-started",
  "/help", "/sign-in", "/register", "/forgot-password",
  "/app", "/opportunities", "/prepare", "/practice", "/progress", "/history",
  "/company", "/documents", "/workspaces", "/sources", "/settings", "/account",
  "/account/data", "/support", "/privacy", "/terms", "/ai-transparency", "/billing",
  "/onboarding",
  "/review/agent",
  "/admin", "/admin/ai", "/admin/audit", "/admin/billing", "/admin/configuration",
  "/admin/flags", "/admin/integrations", "/admin/jobs", "/admin/knowledge", "/admin/legal",
  "/admin/plans", "/admin/privacy", "/admin/providers", "/admin/reports", "/admin/review",
  "/admin/security", "/admin/speech", "/admin/support", "/admin/users", "/admin/workspaces",
];

// `AUDIT_NARROW=1` runs the same checks at the WCAG 1.4.10 reflow width (320px) only.
const VIEWPORTS = process.env.AUDIT_NARROW
  ? [{ name: "narrow", width: 320, height: 640 }]
  : [
      { name: "desktop", width: 1440, height: 900 },
      { name: "mobile", width: 375, height: 812 },
    ];

const AUDIT_FN = () => {
  const parseColor = (s) => {
    if (!s) return null;
    // `rgba()` and the `color(srgb r g b / a)` form Chrome returns for `color-mix(...)`.
    const srgb = s.match(/^color\(srgb\s+([^)]+)\)$/);
    if (srgb) {
      const p = srgb[1].split(/[\s/]+/).filter(Boolean).map(Number);
      return { r: p[0] * 255, g: p[1] * 255, b: p[2] * 255, a: p[3] === undefined ? 1 : p[3] };
    }
    const m = s.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[,\s/]+/).filter(Boolean).map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p[3] === undefined ? 1 : p[3] };
  };
  const over = (fg, bg) => ({
    r: fg.r * fg.a + bg.r * (1 - fg.a),
    g: fg.g * fg.a + bg.g * (1 - fg.a),
    b: fg.b * fg.a + bg.b * (1 - fg.a),
    a: 1,
  });
  const chan = (c) => {
    const v = c / 255;
    return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  const lum = (c) => 0.2126 * chan(c.r) + 0.7152 * chan(c.g) + 0.0722 * chan(c.b);
  const ratio = (a, b) => {
    const la = lum(a), lb = lum(b);
    const hi = Math.max(la, lb), lo = Math.min(la, lb);
    return (hi + 0.05) / (lo + 0.05);
  };
  const backdrop = (el) => {
    let node = el;
    let acc = null;
    let sawImage = false;
    while (node && node !== document.documentElement) {
      const cs = getComputedStyle(node);
      const c = parseColor(cs.backgroundColor);
      const hasImg = cs.backgroundImage && cs.backgroundImage !== "none";
      if (hasImg) {
        // A gradient sits on top of this node's solid background colour; the solid
        // colour is the best available approximation of the painted backdrop.
        const solidUnderImage = c && c.a > 0 ? c : null;
        if (solidUnderImage) return { ...(over(acc || solidUnderImage, solidUnderImage)), approx: true };
        sawImage = true;
      }
      if (c && c.a > 0) {
        acc = acc ? over(acc, c) : c;
        if (acc.a >= 0.999) return acc;
      }
      node = node.parentElement;
    }
    const root = parseColor(getComputedStyle(document.documentElement).backgroundColor) || { r: 255, g: 255, b: 255, a: 1 };
    acc = acc ? over(acc, root) : root;
    return sawImage ? { ...acc, approx: true } : acc;
  };
  const ownText = (el) =>
    Array.from(el.childNodes)
      .filter((n) => n.nodeType === 3)
      .map((n) => n.textContent.trim())
      .join(" ")
      .trim();

  const visible = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };

  const results = { contrast: [], controlContrast: [], targets: [], a11y: [], overflow: null, landmarks: {}, counts: {} };

  // ---- text contrast ----
  const all = document.querySelectorAll("body *");
  const seen = new Set();
  for (const el of all) {
    if (!visible(el)) continue;
    if (["SCRIPT", "STYLE", "NOSCRIPT", "SVG", "PATH"].includes(el.tagName)) continue;
    const txt = ownText(el);
    if (!txt) continue;
    const cs = getComputedStyle(el);
    const fg = parseColor(cs.color);
    if (!fg) continue;
    const bg = backdrop(el);
    if (!bg || bg.unknown) continue;
    const eff = over(fg, bg);
    const size = parseFloat(cs.fontSize);
    const weight = Number(cs.fontWeight) || 400;
    const large = size >= 24 || (size >= 18.66 && weight >= 700);
    const need = large ? 3 : 4.5;
    const r = ratio(eff, bg);
    const key = txt.slice(0, 60) + "|" + Math.round(size) + "|" + cs.color;
    if (seen.has(key)) continue;
    seen.add(key);
    if (r < need) {
      const rect = el.getBoundingClientRect();
      results.contrast.push({
        text: txt.slice(0, 90),
        selector:
          el.tagName.toLowerCase() +
          (el.id ? "#" + el.id : "") +
          (typeof el.className === "string" && el.className ? "." + el.className.trim().split(/\s+/).slice(0, 4).join(".") : ""),
        ratio: Number(r.toFixed(2)),
        need,
        fontSize: size,
        weight,
        fg: cs.color,
        bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
        y: Math.round(rect.top + window.scrollY),
      });
    }
  }

  // ---- non-text contrast: control boundaries ----
  const controls = document.querySelectorAll(
    "input:not([type=hidden]), textarea, select, button, a[class], [role=button], hr, fieldset",
  );
  const seenCtl = new Set();
  for (const el of controls) {
    if (!visible(el)) continue;
    const cs = getComputedStyle(el);
    const bg = backdrop(el.parentElement || el);
    if (!bg || bg.unknown) continue;
    const borderColor = cs.borderTopColor;
    const bw = parseFloat(cs.borderTopWidth) || 0;
    if (bw > 0) {
      const bc = parseColor(borderColor);
      if (bc && bc.a > 0) {
        const effB = over(bc, bg);
        const r = ratio(effB, bg);
        if (r < 3) {
          const rect = el.getBoundingClientRect();
          const key = (el.tagName + (el.className || "") + Math.round(rect.width)).slice(0, 120);
          if (seenCtl.has(key)) continue;
          seenCtl.add(key);
          results.controlContrast.push({
            tag: el.tagName.toLowerCase(),
            selector:
              el.tagName.toLowerCase() +
              (typeof el.className === "string" && el.className ? "." + el.className.trim().split(/\s+/).slice(0, 4).join(".") : ""),
            label: (el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 50),
            ratio: Number(r.toFixed(2)),
            border: borderColor,
            bg: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
            y: Math.round(rect.top + window.scrollY),
          });
        }
      }
    }
  }

  // ---- target sizes ----
  const interactive = document.querySelectorAll(
    "a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=tab], [role=menuitem], summary, [tabindex]:not([tabindex='-1'])",
  );
  for (const el of interactive) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    const w = Math.round(r.width), h = Math.round(r.height);
    if (w < 24 || h < 24) {
      results.targets.push({
        tag: el.tagName.toLowerCase(),
        selector:
          el.tagName.toLowerCase() +
          (typeof el.className === "string" && el.className ? "." + el.className.trim().split(/\s+/).slice(0, 4).join(".") : ""),
        label: (el.getAttribute("aria-label") || el.textContent || el.getAttribute("title") || "").trim().replace(/\s+/g, " ").slice(0, 60),
        w, h,
        y: Math.round(r.top + window.scrollY),
      });
    }
  }

  results.counts = { textChecked: seen.size, controlsChecked: controls.length, interactive: interactive.length };

  // ---- semantics ----
  const a11y = results.a11y;
  const main = document.querySelectorAll("main");
  if (main.length !== 1) a11y.push({ kind: "landmark-main", detail: `main elements: ${main.length}` });

  const headings = Array.from(document.querySelectorAll("h1,h2,h3,h4,h5,h6"));
  const h1s = headings.filter((h) => h.tagName === "H1");
  if (h1s.length === 0 && location.pathname !== "/") a11y.push({ kind: "no-h1", detail: "page has no h1" });
  if (h1s.length > 1) a11y.push({ kind: "multiple-h1", detail: `${h1s.length} h1 elements` });
  let prev = 0;
  for (const h of headings) {
    const lvl = Number(h.tagName[1]);
    if (prev && lvl > prev + 1) {
      a11y.push({ kind: "heading-skip", detail: `h${prev} -> h${lvl}: "${h.textContent.trim().slice(0, 60)}"` });
    }
    prev = lvl;
  }

  const nameOf = (el) => {
    const aria = el.getAttribute("aria-label");
    if (aria && aria.trim()) return aria.trim();
    const labelledby = el.getAttribute("aria-labelledby");
    if (labelledby) {
      const t = labelledby.split(/\s+/).map((id) => document.getElementById(id)?.textContent || "").join(" ").trim();
      if (t) return t;
    }
    const t = (el.textContent || "").trim();
    if (t) return t;
    const title = el.getAttribute("title");
    if (title) return title;
    const img = el.querySelector("img[alt]");
    if (img && img.getAttribute("alt").trim()) return img.getAttribute("alt").trim();
    return "";
  };
  for (const el of document.querySelectorAll("button, a[href], [role=button], [role=menuitem], [role=tab]")) {
    if (!visible(el)) continue;
    if (!nameOf(el)) {
      a11y.push({
        kind: "unnamed-control",
        detail: `${el.tagName.toLowerCase()}.${(el.className || "").toString().trim().split(/\s+/).slice(0, 3).join(".")}`,
      });
    }
  }

  for (const el of document.querySelectorAll("input:not([type=hidden]), select, textarea")) {
    if (!visible(el)) continue;
    const id = el.id;
    const byFor = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : null;
    const wrapped = el.closest("label");
    const aria = el.getAttribute("aria-label") || el.getAttribute("aria-labelledby");
    if (!byFor && !wrapped && !aria) {
      a11y.push({
        kind: "unlabelled-field",
        detail: `${el.tagName.toLowerCase()}[type=${el.getAttribute("type") || "text"}] name=${el.getAttribute("name") || "?"} placeholder=${el.getAttribute("placeholder") || "?"}`,
      });
    }
  }

  for (const img of document.querySelectorAll("img")) {
    if (!img.hasAttribute("alt")) {
      a11y.push({ kind: "img-no-alt", detail: (img.getAttribute("src") || "").slice(0, 80) });
    }
  }

  const ids = new Map();
  for (const el of document.querySelectorAll("[id]")) {
    ids.set(el.id, (ids.get(el.id) || 0) + 1);
  }
  for (const [id, n] of ids) if (n > 1) a11y.push({ kind: "duplicate-id", detail: `${id} x${n}` });

  // ---- overflow / reflow ----
  const de = document.documentElement;
  results.overflow = {
    scrollWidth: de.scrollWidth,
    innerWidth: window.innerWidth,
    overflows: de.scrollWidth > window.innerWidth + 1,
  };
  if (results.overflow.overflows) {
    const offenders = [];
    for (const el of document.querySelectorAll("body *")) {
      const r = el.getBoundingClientRect();
      if (r.right > window.innerWidth + 1 && r.width > 1) {
        offenders.push({
          tag: el.tagName.toLowerCase(),
          selector: (el.className || "").toString().trim().split(/\s+/).slice(0, 4).join("."),
          right: Math.round(r.right),
          width: Math.round(r.width),
        });
        if (offenders.length > 6) break;
      }
    }
    results.overflow.offenders = offenders;
  }

  results.landmarks = {
    header: document.querySelectorAll("header").length,
    nav: document.querySelectorAll("nav").length,
    main: main.length,
    footer: document.querySelectorAll("footer").length,
  };
  return results;
};

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: VIEWPORTS[0] });
const page = await context.newPage();
const out = [];

for (const theme of ["light", "dark"]) {
  for (const vp of VIEWPORTS) {
    for (const route of ROUTES) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      // Set the theme before any app script runs so the paint is already themed.
      await page.addInitScript((t) => {
        try { localStorage.setItem("iic-theme", t); } catch {}
      }, theme);
      let status = 0;
      let err = null;
      try {
        const resp = await page.goto(BASE + route, { waitUntil: "domcontentloaded", timeout: 30000 });
        status = resp ? resp.status() : 0;
        await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
        await page.waitForTimeout(650);
        const data = await page.evaluate(AUDIT_FN);
        out.push({ route, theme, viewport: vp.name, status, url: page.url(), ...data });
      } catch (e) {
        err = String(e).slice(0, 200);
        out.push({ route, theme, viewport: vp.name, status, error: err });
      }
      process.stderr.write(`${theme} ${vp.name} ${route} ${status}${err ? " ERR" : ""}\n`);
    }
  }
}
writeFileSync(OUT, JSON.stringify(out, null, 1));
await browser.close();
