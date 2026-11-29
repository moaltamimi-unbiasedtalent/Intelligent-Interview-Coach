# UI/UX Compliance Audit - Light and Dark Mode

**Scope:** Next.js 15 (App Router) + React 19 + Tailwind 3.4 frontend, `frontend/`.
**Standards:** WCAG 2.2 Level AA, WAI-ARIA 1.2, Nielsen's 10 heuristics, Core Web Vitals layout stability.
**Date:** 2026-11-29
**Status:** remediation complete for all CRITICAL, HIGH and MEDIUM findings; each item below carries its
verification status. Four findings remain at LOW (reviewed and accepted, each with the WCAG
exception that applies).

## How this audit was produced

| Step | Method |
|---|---|
| Runtime | Production build (`next build` + `next start`) served on `:3101`; FastAPI on `:8000` against an **isolated temporary SQLite database** (`/tmp/iic-audit`) - no development store, no real candidate data, no paid provider call (`ASK4MO_PROVIDER_MODE=offline`). |
| Coverage | 50 routes x 2 themes x 2 viewports (1440x900, 375x812) = 200 rendered pages, plus a 320px reflow pass (100 renders) and a keyboard focus walk. `/billing` is included deliberately: the app has no billing page, so it exercises the 404 path. |
| Contrast | Computed styles read from the live DOM: effective text colour composited over the resolved backdrop, compared with 4.5:1 (normal) / 3:1 (large). Control boundaries compared with 3:1. |
| Structure | Landmark count, heading order, accessible names, label association, duplicate ids, image `alt`. |
| Geometry | Scroll width vs viewport (WCAG 1.4.10), target size (WCAG 2.5.8), 24px minimum. |
| Manual | Source review of focus rules, motion, dialogs, menus, empty/loading/error states, and theme switching. |

Harness: `frontend/scripts/audit-ui.mjs` (read-only).

---

## 1. Executive summary

| Area | Light | Dark |
|---|---|---|
| Text contrast (WCAG 1.4.3) | **PASS** (after fix) | **PASS** (after fix) |
| Non-text contrast, control boundaries (1.4.11) | **PASS** (after fix) | **PASS** (after fix) |
| Focus visible / not obscured (2.4.7, 2.4.11) | **PASS** | **PASS** |
| Target size (2.5.8) | **PASS** with documented inline-link exceptions | **PASS** (same) |
| Semantics, landmarks, headings, names, labels (1.3.1, 4.1.2) | **PASS** | **PASS** |
| Reflow at 320px (1.4.10) | **PASS** (after fix) | **PASS** (after fix) |
| Reduced motion (2.3.3) | **PASS** | **PASS** |
| Theme parity / surface hierarchy | **PASS** | **PASS** (after fix) |

Counts from the final automated run (200 page renders):

| Metric | Before | After |
|---|---|---|
| Text-contrast violations | 83 renders affected (1.14:1 - 1.64:1) | **0** |
| Control-boundary violations (< 3:1) | 400+ instances (1.19:1 - 1.37:1) | **0** |
| Layout overflow (320px / 375px) | 3 admin routes + all authenticated routes at 320px; bottom-nav label collision at 320px | **0** |
| Heading / landmark / label / name defects | 0 | **0** |
| Tab stops without a visible focus indicator | 0 in the walked pages | **0** |

---

## 2. Prioritised issue log

Legend for **Status**: `VERIFIED FIXED` = re-measured in the browser and passed; `FIXED (code)` = code change
verified by tests/build but the visual result needs a state that cannot be produced without a live
provider; `ACCEPTED` = reviewed and intentionally not changed.

### CRITICAL

| ID | Standard | Theme | File / line (before) | Observed defect | Fix | Status |
|---|---|---|---|---|---|---|
| C-01 | 1.4.3 Contrast (minimum) | Dark | `app/` (no `not-found.tsx`) | Next's built-in 404 sets `body{color:#000}` and `h1.next-error-h1{color:#000}`. On `--background: #131414` the page heading rendered at **1.14:1** - effectively invisible - and dropped the app chrome. Any unknown URL was unusable in dark mode. | Added `app/not-found.tsx`: themed, localized (8 locales), inside the normal layout, with the app's landmark structure and two recovery actions. | **VERIFIED FIXED** |
| C-02 | 1.4.3 Contrast (minimum) | Dark | `components/auth/AccountMenu.tsx:89` | Avatar initials used a fixed ink `text-[#3a3324]` on `bg-secondary`, which becomes `#5a5342` in dark mode: **1.64:1**. Present in the header of every authenticated and admin page. | New `--secondary-foreground` design token (`#3a3324` light / `#f4efe6` dark, 6.6:1 and 6.7:1) used by the avatar. | **VERIFIED FIXED** |

### HIGH

| ID | Standard | Theme | File / line (before) | Observed defect | Fix | Status |
|---|---|---|---|---|---|---|
| H-01 | 1.4.11 Non-text contrast | Light + Dark | `components/ui/Field.tsx:6`, `Button.tsx:13`, `ThemeToggle.tsx`, `LanguageMenu.tsx`, `AccountMenu.tsx`, `admin/ui.tsx:206`, `states`, dialogs, selects | Every input, select, outlined button, theme toggle, language button and sign-in link was bounded by `--border` (light `#e4e4e0`, dark `#2e2f2e`): **1.19:1 light / 1.37:1 dark** against the page. A form control's boundary is required to identify it, so this is a 1.4.11 failure on the primary interaction surface. | New `--border-strong` token (`#86898f` light = 3.0-3.5:1; `#70737a` dark = 3.3-3.9:1), mapped to `border-border-strong` and applied to every interactive boundary (primitives plus 20 bespoke controls). `--border` stays as the decorative hairline. | **VERIFIED FIXED** |
| H-02 | 1.4.3 Contrast (minimum) | Light | `app/globals.css` (tokens) via `components/ui/Badge.tsx` | Status text used `--warning #a66412` and `--success #2e7d4f` on `--surface-2 #efefec`: **4.09:1** and **4.38:1**, both below 4.5:1 for 12px semibold text. `--warning` was also 4.40:1 directly on the page background. | Light-mode `--warning` -> `#8a5209` (5.5:1 on surface-2, 5.9:1 on background) and `--success` -> `#2a7148` (5.1:1 / 5.5:1). Dark tokens already passed and are unchanged. | **VERIFIED FIXED** |
| H-03 | 1.4.10 Reflow | Light + Dark | `components/layout/AppShell.tsx:74-82`, `components/ui/Logo.tsx` | At 320px the authenticated header measured **364px**: brand + More + language + theme + account could not shrink, producing horizontal page scroll on every product route. | Responsive compaction: logo mark/wordmark step down below `sm`, "More" and the language code become icon-only below `sm` (accessible names preserved via `aria-label`), tighter padding/gaps, and `flex-wrap` + `min-w-0` as a safety net for 200% zoom. Header padding was then reduced to 10px so the bar stays a **single row** from 320px up (measured 58px tall at 320/360/375/390). | **VERIFIED FIXED** |
| H-04 | 1.4.10 Reflow | Light + Dark | `components/admin/ui.tsx:206` (`field`), `components/ui/Card.tsx`, `components/admin/FlagsView.tsx` | Admin pages overflowed their viewport: `/admin/jobs` **544px**, `/admin/flags` **398px**, `/admin/knowledge` **386px** at 320px, and at 375px prose was cut off with no way to scroll to it. Root cause: a native `<select>` keeps the intrinsic width of its longest option and forces its grid track wide; a long flag key (`AGENT_EXTERNAL_OBSERVABILITY_ENABLED`) could not wrap. | `min-w-0 max-w-full` on admin fields, `min-w-0` on `Card`/`CardBody`, `[overflow-wrap:anywhere]` on the non-mutable flag list. | **VERIFIED FIXED** |
| H-05 | 2.4.7 Focus visible | Light + Dark | `components/layout/MoreMenu.tsx:117,141`, `components/i18n/LanguageMenu.tsx:113`, `components/auth/AccountMenu.tsx:105-138` | Menu items set `focus:outline-none` and relied on `focus:bg-surface-2`, which is **1.07:1** against the menu surface - effectively no visible indication for keyboard users inside every header dropdown. | Removed the outline suppression on menu items; the global `:focus-visible` ring (`2px` accent, 2px offset; 6.9:1 light / 8.7:1 dark against the page) now applies, with the background tint kept as an additional cue. | **VERIFIED FIXED** |
| H-06 | 2.5.8 Target size (minimum) | Light + Dark | `components/marketing/ProofCarousel.tsx:99-110` | The four carousel position controls were **10x10 CSS px** - far below the 24x24 minimum, and the only way to jump to a specific fact. | 24x24 button wrapping the 10px visual dot, `role="group"` label, and an explicit white focus ring on the dark panel. | **VERIFIED FIXED** |

### MEDIUM

| ID | Standard | Theme | File / line (before) | Observed defect | Fix | Status |
|---|---|---|---|---|---|---|
| M-01 | 2.5.8 Target size | Light + Dark | `components/ui/States.tsx:146`, all `details > summary`; footer/nav links; `components/marketing/MarketingHome.tsx` CTAs | Disclosure summaries rendered **16px** tall, footer link targets **17px**, standalone marketing CTAs **20px**. | Base-layer rule: `details > summary { padding-block: 4px }`; `footer li > a` and `header nav > a` get `min-height:24px`; the three standalone marketing CTAs use `inline-flex min-h-[24px] items-center`. | **VERIFIED FIXED** |
| M-02 | 1.4.3 / 1.4.11 / theme parity | Dark | `components/marketing/*.tsx` (100 hardcoded hex utilities) | The public pages used literal hex colours (`#f2ebe4`, `#173f42`, `#183f42`, `#e9e2f0`, `#f4cdb9`, ...). In dark mode the hero stayed a **full-brightness cream panel** (halation) beside dark chrome, and none of those surfaces could respond to the theme. | Introduced a theme-aware `brand-*` token family (light values byte-identical to the previous literals, plus dark counterparts) and replaced every literal. Chips that had assumed a fixed dark ink on `bg-white/65` were moved to `bg-surface-2 text-foreground`; text on always-dark panels uses fixed `brand-*-on-deep` tokens. | **VERIFIED FIXED** |
| M-03 | WAI-ARIA 1.2 (menu pattern) | Light + Dark | `components/auth/AccountMenu.tsx:96-140` | `role="menu"` exposed `menuitem`s but only Escape/outside-click worked; Arrow Up/Down/Home/End did nothing, unlike the other two header menus. | Added roving arrow/Home/End handling identical to `MoreMenu` and `LanguageMenu`. | **VERIFIED FIXED** |
| M-04 | 1.4.3 (component states) | Light + Dark | `components/ui/Tabs.tsx:50` | The selected tab differed from the unselected ones by a `bg-surface` pill on `bg-surface-2` (**1.13:1**) plus weight - state identification leaned on a nearly invisible fill. | Selected tab also gets `ring-1 ring-border-strong` (>= 3:1 boundary) - state is now visible without relying on colour alone. | **VERIFIED FIXED** |
| M-05 | 1.4.11 / system status | Light + Dark | `components/admin/ui.tsx:177` | The active admin form panel was framed with `border-2 border-border` (**1.19:1**) and `focus:outline-none`, so "a form opened here" was not perceptible. | Frame uses `border-accent` (7:1 light / 8.7:1 dark) and no longer suppresses focus. | **VERIFIED FIXED** |

| M-06 | Token discipline / 1.4.11 | Light + Dark | `components/admin/*.tsx` (18 files), `components/feedback/FeedbackControl.tsx` | Table row separators used `border-default`, a colour that does not exist in the theme. The utility emitted no CSS, so the border fell back to `currentColor` - a full-contrast line in both themes, and an unstated dependency on text colour. | Replaced with `border-border` (the decorative hairline token), and the feedback `select` now uses `border-border-strong`. | **VERIFIED FIXED** |
| M-07 | 1.4.10 Reflow / 1.4.12 Text spacing | Light + Dark | `components/layout/MobileNavigation.tsx:44-50` | At 320px the five bottom-bar labels were 11px in 56px columns: "Opportunities" needed 72px and visibly collided with "Prepare". | Labels render at 10px with tighter tracking below `sm` (11px from `sm` up), column padding reduced to 2px; measured label width 59px inside a 64px column - no collision, no truncation. | **VERIFIED FIXED** |

### LOW

| ID | Standard | Theme | File / line | Observation | Decision |
|---|---|---|---|---|---|
| L-01 | 1.4.3 (exception) | Both | `components/marketing/ResearchEvidence.tsx` citation links, footer legal links | Inline citation/legal links render 17px tall. | **ACCEPTED** - WCAG 2.5.8 explicitly exempts targets "in a sentence or otherwise constrained by the line-height of non-target text". List-style page links were enlarged (M-01). |
| L-02 | 1.4.3 (exception) | Both | `Button` `disabled:opacity-50` | Disabled primary buttons composite to ~2.4:1 (light) / ~2.9:1 (dark). | **ACCEPTED** - inactive components are exempt from 1.4.3; the disabled state is also conveyed by `pointer-events-none` and `aria-disabled` semantics from the native element. |
| L-03 | 1.4.11 | Light | `--border` decorative hairline on cards/table rules | 1.19:1. | **ACCEPTED** - purely decorative separation, not required to identify a control; interactive boundaries moved to `--border-strong`. |
| L-04 | 2.5.8 (exception) | Both | Checkbox inputs 13x13 | The `<input>` itself is 13px but is wrapped by a full-row `<label>`. | **ACCEPTED** - the effective target is the label. |

---

## 3. Checks that passed first time (no change required)

- **Landmarks and headings:** exactly one `<main>`, `<header>`, `<footer>` per page; no skipped heading levels; every page has one `h1` (verified live after the fix for `/progress` and `/admin/flags`, whose `h1` comes from `PageHeader`).
- **Forms:** every visible `input`/`select`/`textarea` has a `<label for>`, a wrapping label, or `aria-label`; zero unlabelled fields across 200 renders.
- **Names:** zero unnamed buttons/links; icon-only controls (theme, language, account, carousel) all carry `aria-label`.
- **Status messages:** 29 `aria-live` regions and 150 `role="status"/"alert"` usages; the error taxonomy renders `role="alert"` with an actionable Retry.
- **Dialogs:** `ConfirmDialogBase` uses `alertdialog` + `aria-modal`, focuses Cancel, traps Tab, closes on Escape, restores focus to the opener, locks background scroll, disables both buttons while busy, and does not colour-code destructive intent.
- **Motion:** `@media (prefers-reduced-motion: reduce)` forces ~0 durations globally; the carousel additionally stops auto-rotation under reduced motion; the marketing header uses `motion-reduce:transition-none`.
- **Keyboard:** 28-step tab walk on `/`, `/prepare`, `/practice`, `/settings`, `/admin`, `/admin/jobs`, `/help` in both themes found **0 tab stops without a visible indicator**, no keyboard trap, and logical order (skip link first).
- **Images:** all `next/image` uses have descriptive `alt`.
- **Layout stability:** fixed aspect/size attributes on images (`fill` inside sized containers, explicit width/height elsewhere); no CLS source found in the audited states.

---

## 4. Design-token changes

`frontend/app/globals.css` (single definition of the theme; dark block defined once and mirrored in the
`prefers-color-scheme` media query):

| Token | Light | Dark | Purpose |
|---|---|---|---|
| `--border-strong` | `#86898f` | `#70737a` | Interactive control boundary, >= 3:1 (new) |
| `--secondary-foreground` | `#3a3324` | `#f4efe6` | Ink on `--secondary` (new) |
| `--warning` | `#8a5209` (was `#a66412`) | `#e0a758` | AA on all surfaces |
| `--success` | `#2a7148` (was `#2e7d4f`) | `#6fbf8e` | AA on `--surface-2` |
| `--brand-*` (18 tokens) | original brand literals | dark counterparts | Marketing surfaces now theme-aware (new) |

`frontend/tailwind.config.ts` maps each token to a semantic utility. The shared `token()` helper now
coerces `opacityValue` to a string - gradient utilities (`from-*`, `via-*`, `to-*`) pass a **number**, which
previously threw and failed the CSS build.

---

## 5. Verification run

| Check | Command | Result |
|---|---|---|
| Production build | `npm run build` | PASS |
| Type check | `npx tsc --noEmit` | PASS |
| Lint | `npm run lint` | PASS (0 warnings, 0 errors) |
| Unit tests | `npm test` | PASS - 148 files, 1805 tests |
| i18n scanner | `node scripts/scan-i18n.mjs` | PASS - 0 hardcoded candidate-facing literals |
| Browser audit (desktop 1440x900 + mobile 375x812) | `node scripts/audit-ui.mjs http://localhost:3101` | 200 renders: **0** text-contrast, **0** control-boundary, **0** overflow, **0** semantic defects |
| Browser audit (320px reflow) | `AUDIT_NARROW=1 node scripts/audit-ui.mjs http://localhost:3101` | 100 renders: **0** text-contrast, **0** control-boundary, **0** overflow, **0** semantic defects |

---

## 6. Explicitly UNVERIFIED

| Item | Reason |
|---|---|
| Live model-driven Coach conversation UI (streaming text, tool chips, usage line) | Requires a paid provider. The audit ran with `ASK4MO_PROVIDER_MODE=offline`; the conversation surface was reviewed in its *AI not configured / offline* state only. No paid call was made. |
| Google OIDC sign-in screens | Requires a live identity provider; not enabled by default and not validated live by the project. |
| Real screen-reader pass (NVDA/JAWS/VoiceOver) | Automated DOM/ARIA checks and source review only; no human AT session was performed. |
| `prefers-color-scheme` OS-level switching | Themes were exercised via the in-app toggle (`data-theme`) and the CSS media-query block was reviewed; the media query itself was not emulated in the browser session. |
| 200% text zoom | Approximated by the 320px reflow sweep (equivalent narrow-viewport constraint) plus `flex-wrap` safety nets; not tested with a real zoom setting. |
| Admin destructive flows (role change, billing recovery) | Requires two-person approval and step-up credentials; the surfaces were reviewed read-only under a temporary local admin fixture. |
| Email rendering | Not a browser surface; out of scope for this audit. |
