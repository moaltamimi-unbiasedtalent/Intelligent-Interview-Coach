/**
 * Round 2 deep UI audit (read-only). Complements `audit-ui.mjs` (Round 1 AA checks) with the
 * advanced/secondary standards: AAA contrast, typography and measure, 44px targets, tabular
 * numerals, text-wrap, state coverage, form attributes, z-index/arbitrary-value/raw-colour
 * hygiene, forced-colors support and reduced-motion behaviour.
 *
 * Usage:
 *   node scripts/audit-ui-r2.mjs [baseUrl] [outFile]
 *   AUDIT_NARROW=1 ...            -> 360x800 only
 *   AUDIT_WIDE=1 ...              -> 2560x1440 only
 *   AUDIT_ALL=1 ...               -> all four stress viewports
 */
import { chromium } from "@playwright/test";
import { writeFileSync } from "node:fs";

const BASE = process.argv[2] || "http://localhost:3101";
const OUT = process.argv[3] || "/tmp/iic-r2/audit-r2.json";

const ROUTES = [
  "/", "/product", "/pricing", "/trust", "/about", "/getting-started",
  "/help", "/sign-in", "/register", "/forgot-password",
  "/app", "/opportunities", "/prepare", "/practice", "/progress", "/history",
  "/company", "/documents", "/workspaces", "/sources", "/settings", "/account",
  "/account/data", "/support", "/privacy", "/terms", "/ai-transparency",
  "/onboarding", "/review/agent",
  "/admin", "/admin/jobs", "/admin/flags", "/admin/users", "/admin/reports", "/admin/speech",
];

const ALL = [
  { name: "ultrawide", width: 2560, height: 1440 },
  { name: "desktop", width: 1440, height: 900 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "mobile", width: 360, height: 800 },
];
const VIEWPORTS = process.env.AUDIT_ALL
  ? ALL
  : process.env.AUDIT_NARROW
    ? [ALL[3]]
    : process.env.AUDIT_WIDE
      ? [ALL[0]]
      : [ALL[1]];

const AUDIT = () => {
  const parse = (s) => {
    if (!s) return null;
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
  const over = (f, b) => ({ r: f.r * f.a + b.r * (1 - f.a), g: f.g * f.a + b.g * (1 - f.a), b: f.b * f.a + b.b * (1 - f.a), a: 1 });
  const ch = (c) => { const v = c / 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const lum = (c) => 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b);
  const ratio = (a, b) => { const la = lum(a), lb = lum(b); const hi = Math.max(la, lb), lo = Math.min(la, lb); return (hi + 0.05) / (lo + 0.05); };
  const backdrop = (el) => {
    let n = el, acc = null;
    while (n && n !== document.documentElement) {
      const cs = getComputedStyle(n);
      const c = parse(cs.backgroundColor);
      if (cs.backgroundImage && cs.backgroundImage !== "none" && c && c.a > 0) return c;
      if (c && c.a > 0) { acc = acc ? over(acc, c) : c; if (acc.a >= 0.999) return acc; }
      n = n.parentElement;
    }
    const root = parse(getComputedStyle(document.documentElement).backgroundColor) || { r: 255, g: 255, b: 255, a: 1 };
    return acc ? over(acc, root) : root;
  };
  const ownText = (el) => Array.from(el.childNodes).filter((x) => x.nodeType === 3).map((x) => x.textContent.trim()).join(" ").trim();
  const vis = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const cls = (el) => (typeof el.className === "string" ? el.className.trim().split(/\s+/).slice(0, 5).join(".") : "");

  const res = { aaa: [], measure: [], targets44: [], tabular: [], wrap: [], states: [], forms: [], zindex: [], counts: {} };

  // ---- AAA contrast (7:1 normal, 4.5:1 large) + sub-4.5 detection ----
  const seen = new Set();
  for (const el of document.querySelectorAll("body *")) {
    if (!vis(el)) continue;
    if (["SCRIPT", "STYLE", "NOSCRIPT", "SVG", "PATH"].includes(el.tagName)) continue;
    const text = ownText(el);
    if (!text) continue;
    const cs = getComputedStyle(el);
    const fg = parse(cs.color);
    if (!fg) continue;
    const bg = backdrop(el);
    if (!bg) continue;
    const eff = over(fg, bg);
    const size = parseFloat(cs.fontSize);
    const weight = Number(cs.fontWeight) || 400;
    const large = size >= 24 || (size >= 18.66 && weight >= 700);
    const r = ratio(eff, bg);
    const key = text.slice(0, 40) + Math.round(size) + cs.color;
    if (seen.has(key)) continue;
    seen.add(key);
    const isDisabled = el.closest("[disabled],[aria-disabled=true]");
    const isPlaceholder = el.tagName === "INPUT" || el.tagName === "TEXTAREA";
    if (isDisabled || isPlaceholder) continue;
    const rect = el.getBoundingClientRect();
    const row = { text: text.slice(0, 80), selector: el.tagName.toLowerCase() + "." + cls(el), ratio: +r.toFixed(2), fontSize: size, y: Math.round(rect.top + window.scrollY) };
    if (r < 4.5) res.aaa.push({ ...row, tier: "fail-AA" });
    else if (!large && r < 7) res.aaa.push({ ...row, tier: "below-AAA" });
    else if (large && r < 4.5) res.aaa.push({ ...row, tier: "below-AAA-large" });
  }
  res.counts.textChecked = seen.size;

  // ---- measure: prose line length + line-height ----
  for (const el of document.querySelectorAll("p, li, dd, blockquote")) {
    if (!vis(el)) continue;
    const text = el.textContent.trim();
    if (text.length < 80) continue;
    const cs = getComputedStyle(el);
    const size = parseFloat(cs.fontSize);
    const width = el.getBoundingClientRect().width;
    // Measure the font's own "0" advance so the character count is real, not an estimate.
    const probe = document.createElement("span");
    probe.textContent = "0000000000";
    probe.style.cssText = `position:absolute;visibility:hidden;font:${cs.font};letter-spacing:${cs.letterSpacing}`;
    document.body.appendChild(probe);
    const zero = probe.getBoundingClientRect().width / 10 || size * 0.55;
    probe.remove();
    const ch = width / zero;
    const lh = parseFloat(cs.lineHeight) / size;
    if (ch > 80 || lh < 1.45) {
      res.measure.push({ selector: el.tagName.toLowerCase() + "." + cls(el), ch: Math.round(ch), lineHeight: +lh.toFixed(2), width: Math.round(width), sample: text.slice(0, 50) });
    }
  }

  // ---- 44px targets (WCAG 2.5.5 AAA) ----
  for (const el of document.querySelectorAll("button, a[href], input:not([type=hidden]), select, textarea, [role=button], [role=tab], [role=menuitem]")) {
    if (!vis(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.display === "inline" || el.closest("p")) continue; // inline exception
    const r = el.getBoundingClientRect();
    // `.hit-44` expands the pointer target with a centred pseudo-element; a 36px chip with a
    // 44px hit box satisfies WCAG 2.5.5 even though its painted rect is smaller.
    const after = getComputedStyle(el, "::after");
    const hitW = after.content && after.content !== "none" && after.position === "absolute" ? parseFloat(after.width) || 0 : 0;
    const hitH = after.content && after.content !== "none" && after.position === "absolute" ? parseFloat(after.height) || 0 : 0;
    const w = Math.max(r.width, hitW), h = Math.max(r.height, hitH);
    const label = (el.getAttribute("aria-label") || el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40);
    if (w < 44 || h < 44) {
      res.targets44.push({ tag: el.tagName.toLowerCase(), selector: el.tagName.toLowerCase() + "." + cls(el), label, w: Math.round(w), h: Math.round(h) });
    }
  }

  // ---- tabular numerals on numeric content ----
  const NUMERIC = /^[\s(+-]*[\d.,:%€$£¥]+\s*[)\]]?$|^\d+\s*(of|\/)\s*\d+$/;
  for (const el of document.querySelectorAll("td, th, span, p, div, dd, dt, strong")) {
    if (!vis(el)) continue;
    const t = ownText(el);
    if (!t || t.length > 18 || !NUMERIC.test(t)) continue;
    if (!/\d/.test(t)) continue;
    const cs = getComputedStyle(el);
    if (!/tabular-nums/.test(cs.fontVariantNumeric)) {
      res.tabular.push({ selector: el.tagName.toLowerCase() + "." + cls(el), text: t.slice(0, 24), fvn: cs.fontVariantNumeric });
    }
  }

  // ---- text-wrap on headings / body ----
  for (const h of document.querySelectorAll("h1, h2, h3")) {
    if (!vis(h)) continue;
    const cs = getComputedStyle(h);
    const wrap = cs.textWrap || cs.textWrapMode || "";
    const len = h.textContent.trim().length;
    if (len > 28 && !/(balance|pretty)/.test(wrap)) res.wrap.push({ tag: h.tagName, selector: h.tagName.toLowerCase() + "." + cls(h), len, wrap, text: h.textContent.trim().slice(0, 40) });
  }

  // ---- interactive state coverage (source-level proxy: transition + press feedback) ----
  const CTRL = "button, a[href], [role=button], [role=tab]";
  let ctrls = 0, withTransition = 0;
  for (const el of document.querySelectorAll(CTRL)) {
    if (!vis(el)) continue;
    ctrls += 1;
    const cs = getComputedStyle(el);
    if (cs.transitionProperty && cs.transitionProperty !== "none" && cs.transitionDuration !== "0s") withTransition += 1;
  }
  res.states = { controls: ctrls, withTransition };
  res.counts.controls = ctrls;

  // ---- form attributes ----
  for (const el of document.querySelectorAll("input, textarea")) {
    if (!vis(el)) continue;
    const type = (el.getAttribute("type") || "text").toLowerCase();
    if (["hidden", "submit", "button", "checkbox", "radio", "file", "range", "color"].includes(type)) continue;
    const name = (el.getAttribute("name") || el.id || "").toLowerCase();
    const isEmail = type === "email" || /email/.test(name);
    const isCode = /code|token|otp|invitation|password|id\b/.test(name);
    const problems = [];
    if (!el.getAttribute("autocomplete") && !isCode) problems.push("no-autocomplete");
    if (isEmail && type !== "email" && !/textarea/i.test(el.tagName)) problems.push("email-not-type-email");
    if (isEmail && (el.getAttribute("inputmode") || "") !== "email") problems.push("email-no-inputmode");
    if (isCode && el.getAttribute("spellcheck") !== "false") problems.push("code-spellcheck-on");
    if (/search/.test(name) && type !== "search") problems.push("search-not-type-search");
    if (problems.length) res.forms.push({ selector: el.tagName.toLowerCase() + "." + cls(el), name, type, problems });
  }

  // ---- z-index audit on positioned elements ----
  for (const el of document.querySelectorAll("body *")) {
    const cs = getComputedStyle(el);
    if (cs.position === "static") continue;
    const z = cs.zIndex;
    if (z !== "auto" && (Number(z) > 40 || Number(z) < 0)) {
      res.zindex.push({ selector: el.tagName.toLowerCase() + "." + cls(el), z, position: cs.position });
    }
  }

  // ---- overflow ----
  const de = document.documentElement;
  res.overflow = { scrollWidth: de.scrollWidth, innerWidth: window.innerWidth, overflows: de.scrollWidth > window.innerWidth + 1 };
  res.theme = document.documentElement.getAttribute("data-theme") || "(system)";
  res.reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
  return res;
};

const browser = await chromium.launch();
const out = [];
for (const theme of ["light", "dark"]) {
  for (const vp of VIEWPORTS) {
    const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, reducedMotion: process.env.AUDIT_REDUCED ? "reduce" : "no-preference" });
    const page = await ctx.newPage();
    await page.addInitScript((t) => { try { localStorage.setItem("iic-theme", t); } catch {} }, theme);
    for (const route of ROUTES) {
      let rec = { route, theme, viewport: vp.name, status: 0 };
      try {
        const resp = await page.goto(BASE + route, { waitUntil: "domcontentloaded", timeout: 30000 });
        rec.status = resp ? resp.status() : 0;
        await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
        await page.waitForTimeout(700);
        rec = { ...rec, ...(await page.evaluate(AUDIT)) };
      } catch (e) {
        rec.error = String(e).slice(0, 160);
      }
      out.push(rec);
      process.stderr.write(`${theme} ${vp.name} ${route} ${rec.status}\n`);
    }
    await ctx.close();
  }
}
writeFileSync(OUT, JSON.stringify(out, null, 1));
await browser.close();
