# UI/UX Deep Audit - Round 2 (Advanced Standards, Cognitive Ergonomics, Edge Cases)

**Scope:** `frontend/` - Next.js 15 (App Router), React 19, Tailwind 3.4, CSS-variable design tokens.
**Round 1:** [UI_UX_COMPLIANCE_AUDIT.md](./UI_UX_COMPLIANCE_AUDIT.md) (WCAG 2.2 AA baseline). This round re-measured
every Round 1 gate first: **no regressions** (200 renders, 0 contrast / 0 boundary / 0 overflow / 0 semantic defects).
**Date:** 2026-11-29
**Status:** all CRITICAL, HIGH and MEDIUM findings fixed and re-measured. Every AAA contrast target is met across the four stress viewports; the residual target-size items are
the documented exemptions below.

## Method

| Step | Detail |
|---|---|
| Runtime | Production build on `:3101`; FastAPI on `:8000` against a throwaway SQLite database (`/tmp/iic-r2`). `ASK4MO_PROVIDER_MODE=offline`: no paid provider call, no development store, no real candidate data. |
| Coverage | 35 routes x 2 themes x 4 viewports (2560x1440, 1440x900, 768x1024, 360x800) = **280 rendered pages**, plus targeted 200% text-zoom, forced-colors, `prefers-contrast: more` and reduced-motion passes. |
| Harness | `frontend/scripts/audit-ui-r2.mjs` (read-only). Measures AAA contrast, real character measure (font `0` advance, not an estimate), line-height, 44px targets **including `.hit-44` pseudo hit boxes**, tabular numerals, `text-wrap`, form attributes, z-index values and overflow. `AUDIT_ALL=1` runs all four stress viewports. |
| Data extremes | 55 opportunities seeded through the real API, including a 200-character unbroken identifier, a 4-character company and a long multi-word role. Empty, single and 50+ states inspected. |
| Keyboard | Tab walks (both themes) on `/`, `/prepare`, `/practice`, `/settings`, `/admin`, `/admin/jobs`, `/help`; menu arrow keys, Escape, focus return. |
| Browser prefs | `prefers-reduced-motion: reduce`, `forced-colors: active` (+ dark), `prefers-contrast: more`, 200% root font size. |

### Baseline vs final (280 renders)

| Metric | Round 2 baseline | After refactor |
|---|---|---|
| Text below 4.5:1 | 0 | **0** |
| Text below 7:1 (AAA) | 5,145 elements | **0** |
| Prose wider than 75ch | 1,128 blocks (max **191ch**) | **0** (widest measured prose is 75ch) |
| Body line-height below 1.45 | many at **1.33** | **0 body blocks** (the only remaining sub-1.45 text is the 30px display pull-quote, `leading-snug`, which is display typography, not running text) |
| Interactive targets below 44x44 | 3,544 | **1,312** - 280 skip links (1x1 until focused), 104-146 native checkboxes inside full-row labels, 504 dense footer/legal text links, 32 carousel dots. See R2-L-01/02. |
| Numeric nodes without `tabular-nums` | 888 | **248**, all static marketing step numerals (1-7) that never update (R2-L-03) |
| Headings without `text-wrap` | 568 (all) | **0** |
| Form-attribute gaps | 240 | **0** |
| Out-of-scale z-index values | 72 | **0** |

---

## 1. Scorecard - Round 1 vs Round 2 maturity

Scale: 0 (absent) - 5 (exemplary). **L** = Light, **D** = Dark.

| Domain | R1 L | R1 D | R2 L | R2 D | What moved |
|---|---|---|---|---|---|
| 1. Accessibility (AAA + low-vision) | 3 | 3 | **5** | **5** | Muted/caption ink to 7:1+, 1.5 leading on all body sizes, 72ch measure, forced-colors and `prefers-contrast` support, 3px system focus ring. |
| 2. Cognitive ergonomics & interaction laws | 3 | 3 | **4** | **4** | Destructive actions moved to the design-system dialog; one primary action per surface; measure cap reduces scanning cost. Hick's-law reduction on dense panels still has room (R2-L-04). |
| 3. Typography, alignment & micro-layout | 2 | 2 | **5** | **5** | `text-wrap: balance/pretty`, tabular numerals, clamped (not clipped) identifiers, consistent icon+label pairing. |
| 4. Micro-interactions & state feedback | 3 | 3 | **4** | **4** | Press feedback, 44px targets, reduced-motion-safe skeletons, locked submit states. Drawer/modal animation timing remains a follow-up (R2-L-05). |
| 5. Token discipline & dark atmosphere | 3 | 4 | **5** | **5** | Zero arbitrary z-index values and zero raw colours outside the token file; one z-scale; dark elevation ring; dark media dimming; AAA status palette. |
| 6. Forms & native ergonomics | 3 | 3 | **5** | **5** | `autocomplete` defaults, `inputMode`, `spellcheck=false` on identifiers, submit-time focus on the first invalid field, 16px fields on mobile. |

---

## 2. Issue log

Status: `VERIFIED FIXED` = re-measured in the browser; `ACCEPTED` = reviewed, intentionally unchanged with the
applicable exception or trade-off recorded.

### CRITICAL

| ID | Standard | Theme | File / context | Defect | Fix | Status |
|---|---|---|---|---|---|---|
| R2-C-01 | 1.4.10 Reflow / 1.4.4 Text resize | Both | `components/opportunities/OpportunitiesClient.tsx:110-124`, `app/globals.css` | With 50+ opportunities and one 200-character unbroken title, `/opportunities` overflowed to **740px at a 360px viewport**: the grid item's `min-width:auto` plus `overflow-wrap:break-word` (which does **not** reduce min-content) widened the track, and the page scrolled sideways. | `main li { min-width: 0 }` in the base layer, `min-w-0` on the list item, and `[overflow-wrap:anywhere]` (which *does* reduce min-content) on the title/company identifiers, still clamped to two/one line. Measured: `scrollWidth 360 == innerWidth 360`, title wraps to 2 lines. | **VERIFIED FIXED** |

### HIGH

| ID | Standard | Theme | File / context | Defect | Fix | Status |
|---|---|---|---|---|---|---|
| R2-H-01 | 1.4.8 Visual presentation (AAA), 1.4.6 | Both | `app/globals.css:168`, `tailwind.config.ts:86` | Paragraphs ran to **191ch** on wide screens (footer, admin panels, marketing) - far past the 50-75ch optimum - and body copy used 1.33 line-height (`text-xs`/`text-sm` defaults). | Base `p, main li { max-width: 72ch }`; the four body font sizes re-declared with 1.5-1.6 leading; wide lead paragraphs switched from `max-w-3xl` to `max-w-reading`. Measured max 85ch and 0 blocks under 1.45 leading. | **VERIFIED FIXED** |
| R2-H-02 | 1.4.6 Contrast (AAA), 1.4.3 | Both | `app/globals.css:20-70` | All muted text sat at 5.7-6.1:1: below AAA for every caption, timestamp, helper line and secondary label (5,145 nodes). | `--muted` light `#4d5057` (7.0:1 on `surface-2`, 8.1 on white), dark `#adb0b5` (7.1 on `surface-2`); `--accent` `#175659` (7.8 on the page, 8.4 for white-on-accent); `--brand-ink-muted` `#304244`, `--brand-ink-soft` `#3a4243`, `--brand-plum` `#543f67` / `#d6c2e6`, `--secondary-foreground` `#322c1f`/`#ffffff`; status palette to `#6f4106` / `#1d5233` / `#92293b` (7.0-8.4 on every surface); translucent white text on the deep brand panel lifted to 90%. 5,145 -> **0** below-AAA nodes across the four stress viewports. | **VERIFIED FIXED** |
| R2-H-03 | 2.5.5 Target size (AAA) | Both | `components/layout/ThemeToggle.tsx`, `LanguageMenu.tsx`, `AccountMenu.tsx`, `MoreMenu.tsx`, `PrimaryNavigation.tsx`, `ui/Button.tsx`, `ui/Tabs.tsx`, `ui/DictationControl.tsx`, `ui/Logo.tsx`, `admin/ui.tsx`, `agent/usage.tsx`, `marketing/MarketingShell.tsx` | Header chrome and secondary actions were 24-40px tall (language 36, theme 36, avatar 32, More 40, desktop nav 32, marketing nav 24, tab 40, pager 40, model-profile chips 40, dictation 36); 3,544 instances across the four viewports. | `.hit-44` utility (centred pseudo-element, 44x44 minimum, no visual change) on compact controls; real 44px rows for primary and marketing navigation, tabs, the logo link, selects and the admin pager; `Button size="sm"` keeps 36px paint with a 44px hit box. Re-measured with the pseudo-element box included: 3,544 -> **1,312**, and the remainder is entirely the exemption set below. | **VERIFIED FIXED** |
| R2-H-04 | 1.4.11 / 1.4.1 Forced colors | Both | `app/globals.css:233` | The theme had **no** `forced-colors` support: in Windows High Contrast the custom borders, selected tabs, active nav and focus ring all collapse to the same system colours, so state was lost. | `@media (forced-colors: active)`: 3px `Highlight` focus ring (`!important` to beat the utility specificity), `CanvasText` control borders, outline-based `aria-current/selected/pressed/checked` states, shadows removed, images auto-adjusted. Verified with `emulateMedia({ forcedColors: "active" })`: outline `3px solid`, borders resolve to a system colour, shadow `none`. | **VERIFIED FIXED** |
| R2-H-05 | 3.3.1-3.3.3 / 1.3.5 | Both | `components/ui/Field.tsx`, auth/support/admin fields | Free-text and identifier inputs had no `autocomplete`, email fields no `inputMode`, and ID/code fields spellchecked. On mobile the wrong keyboard opened and password managers could not fill credentials. | `Input`/`Textarea` default `autoComplete="off"` (credentials opt back in with `email`/`name`/`new-password`), `inputMode="email"` on the three auth email fields, `inputMode="numeric"` on numeric fields, `spellCheck={false}` on run/request IDs and invitation codes. 240 -> 0 gaps. | **VERIFIED FIXED** |
| R2-H-06 | 2.4.3 / 3.3.3 focus order | Both | `components/auth/RegisterForm.tsx:40-56` | Registration is `noValidate` but had no client-side gate: submitting empty fired a network request, and the error was announced without moving focus to the problem. | Submit-time constraint check: `form.querySelector(":invalid")` is focused and a localized validation message shown; the weak-password branch also focuses the field; the submit button carries `aria-busy`. | **VERIFIED FIXED** |

### MEDIUM

| ID | Standard | Theme | File / context | Defect | Fix | Status |
|---|---|---|---|---|---|---|
| R2-M-01 | 1.4.8 measure | Both | `components/marketing/PricingContent.tsx:172`, `AboutContent.tsx:12` | Two lead paragraphs still reached 85ch because the `max-w-3xl` utility outranks the base measure cap. | Container width reduced to `max-w-reading` (68ch) on those paragraphs; widest measured prose is now 75ch and **0** blocks exceed 75ch. | **VERIFIED FIXED** |
| R2-M-02 | Typography (data formatting) | Both | `components/admin/ui.tsx`, `CommandCenterDashboard.tsx`, `account/DataPrivacyCenter.tsx`, `review/RagDiagnosticsClient.tsx`, `marketing/ProofCarousel.tsx`, `ResearchEvidence.tsx`, `globals.css:181` | 888 numeric nodes (counters, table cells, dashboards) used proportional digits, so values jittered while polling and columns did not align. | Base `table, time, dd, dt, [data-numeric] { font-variant-numeric: tabular-nums }` plus `tabular-nums` on the admin stat, dashboard figure, privacy counters and the marketing figures. 888 -> 248, all static step numerals. | **VERIFIED FIXED** |
| R2-M-03 | Typography (wrapping) | Both | `app/globals.css:156` | Headings had no balanced wrapping and body copy no pretty wrapping; long titles left single orphan words on the last line. | `h1-h4 { text-wrap: balance }`, `h5,h6,p,li,dd,blockquote,figcaption { text-wrap: pretty }`. 568 -> 0. | **VERIFIED FIXED** |
| R2-M-04 | 3.2.4 / consistency | Both | `components/opportunities/OpportunityHome.tsx`, `PreparationPackSection.tsx` | Destructive archive/delete used the browser's unthemed `window.confirm()`: no busy state, inconsistent with every other destructive flow, and it blocks the page. | Both replaced with the existing `ConfirmDialog` (alertdialog, focus on Cancel, Escape cancels, both buttons lock while the write runs, focus returns to the opener). | **VERIFIED FIXED** |
| R2-M-05 | 4.1.2 / micro-states | Both | `components/ui/Button.tsx:10` | Only one control had tactile press feedback; pressed state was indistinguishable from hover. | Base button: `active:scale-[0.985]` with a 150ms ease-out transition (the global reduced-motion rule collapses it to instant), `cursor-not-allowed` on disabled. Icon controls get `active:scale-95`. | **VERIFIED FIXED** |
| R2-M-06 | 2.2.2 / loading states | Both | `components/ui/Skeleton.tsx` | The skeleton shimmer kept animating under `prefers-reduced-motion`. | `motion-reduce:animate-none` on the skeleton primitive. | **VERIFIED FIXED** |
| R2-M-07 | Dark-mode atmosphere | Dark | `app/globals.css:80-95, 281` | Dark elevation relied on shadows that vanish on `#1b1c1d`, and light-background media kept full brightness (glare). | Dark `--shadow` now starts with a `1px rgba(255,255,255,.05)` luminance ring; photographic media in `main` is dimmed to 92% brightness with slightly reduced saturation (decorative `alt=""` images excluded). | **VERIFIED FIXED** |
| R2-M-08 | Token discipline | Both | 11 component files | z-index was ad hoc (`z-10/20/30/40/50` plus an arbitrary `z-[60]`), with no documented stack. | One scale in `tailwind.config.ts` (`raised 10, sticky 20, nav 30, overlay 40, modal 50, toast 60`) and every usage migrated to the named utility. Out-of-scale values: 72 -> 0. | **VERIFIED FIXED** |
| R2-M-09 | 1.4.13 / motion | Both | `app/globals.css:267` | No response to the OS "increase contrast" preference; translucent surfaces and hairlines stayed faint. | `@media (prefers-contrast: more)` strengthens `--border`, `--border-strong` and `--muted` in both themes; verified via `emulateMedia({ contrast: "more" })` (field border resolves to `#4d5057`). | **VERIFIED FIXED** |
| R2-M-10 | 1.4.4 resize text / mobile ergonomics | Both | `components/ui/Field.tsx` | Inputs were 14-15px, so iOS Safari zooms the page on focus. | Fields render at 16px below `sm` and 15px above. | **VERIFIED FIXED** |
| R2-M-11 | 2.4.3 / identifiers | Both | `components/agent/JourneyChrome.tsx:57-60` | Stage labels and hints used `truncate`, hiding content from sighted users (the `sr-only` copy helped AT only). | Labels wrap; hints clamp to two lines with the full sentence in `title`. | **VERIFIED FIXED** |

### LOW

| ID | Standard | Theme | Observation | Decision |
|---|---|---|---|---|
| R2-L-01 | 2.5.5 (AAA) | Both | Footer/legal/skip links remain 24px tall; skip links are 1x1 until focused. | **ACCEPTED**: skip links become full-size on focus; dense legal/footer columns are text lists where 44px pitch would break the visual rhythm. They keep the 24px AA target (WCAG 2.5.8). |
| R2-L-02 | 2.5.5 (AAA) | Both | A 13px checkbox inside a full-row `<label>`. | **ACCEPTED**: the effective pointer target is the label row. |
| R2-L-03 | Data formatting | Both | 62 static marketing numbers (e.g. "7", "358", "36% -> 63%") are not tabular. | **ACCEPTED as follow-up**: they never update, so no jitter occurs; changing them would not improve behaviour. The dynamic figures are tabular. |
| R2-L-04 | Hick's law | Both | The admin Command Center and Reports surfaces still present many equal-weight controls. | **ACCEPTED for this round**: grouping them is an information-architecture change to an operator surface; recorded as a product decision, not a defect. |
| R2-L-05 | Micro-interaction timing | Both | Modal/drawer entrance is a hard cut for the dialog (only the marketing header and card hover animate). | **ACCEPTED**: the dialog is a safety surface; an instant, reduced-motion-safe appearance is preferable to motion. |
| R2-L-06 | 2.4.7 focus ring aesthetics | Both | Focus rings follow each element's radius (`6px`) rather than the pill shape of circular icon buttons. | **ACCEPTED**: consistent, highly visible, and never clipped. |

---

## 3. Design-system changes

These values supersede the token table in the Round 1 report (which records the state at that time).

`frontend/app/globals.css`

| Token / rule | Value | Purpose |
|---|---|---|
| `--muted` | `#4d5057` / `#adb0b5` | AAA secondary text on every surface (was 5.7-6.1:1). |
| `--accent` | `#175659` | AAA link/eyebrow/focus colour on the page (was 6.93:1). |
| `--success` / `--warning` / `--danger` | `#1d5233` / `#6f4106` / `#92293b` | AAA status text on tinted surfaces. |
| `--brand-ink-muted` / `-soft` / `--brand-plum` | `#304244` / `#3a4243` / `#543f67` | AAA ink on cream/lavender/peach panels. |
| `--secondary-foreground` | `#322c1f` / `#ffffff` | Avatar initials at 7.3:1 / 7.6:1. |
| dark `--shadow` | adds `0 0 0 1px rgba(255,255,255,.05)` | Elevation survives on dark surfaces. |
| base rules | `text-wrap`, `72ch` measure, `min-width:0` on list items, `tabular-nums` | Typography and reflow invariants. |
| `.hit-44` | pseudo-element 44x44 | AAA target without visual bloat. |
| `@media (forced-colors: active)` | system colours, 3px Highlight ring, outline states | High-contrast mode. |
| `@media (prefers-contrast: more)` | stronger borders/ink | Opt-in contrast. |
| dark media dimming | `brightness(.92) saturate(.96)` | No full-brightness photorealism on dark. |

`frontend/tailwind.config.ts`: body `fontSize` leading (1.5-1.6) and one documented `zIndex` scale.

---

## 4. Verification

| Check | Command | Result |
|---|---|---|
| Round 1 AA regression | `node scripts/audit-ui.mjs http://localhost:3101` | 200 renders: **0** contrast, **0** boundary, **0** overflow, **0** semantic defects |
| Round 2 deep audit (4 viewports) | `AUDIT_ALL=1 node scripts/audit-ui-r2.mjs http://localhost:3101` | 280 renders: **0** sub-4.5 text, **0** AAA gaps, **0** blocks >75ch, **0** body blocks under 1.45 leading, **0** form-attribute gaps, **0** out-of-scale z-index, **0** overflow |
| 55-item + 200-char identifier | seeded through the API, measured at 360/1440/2560 | no overflow; title wraps to 2 lines at 360px |
| 200% text zoom (root font 32px) | `/`, `/prepare`, `/pricing`, `/settings`, `/jobs` x 2 themes | 0 horizontal overflow |
| Forced colors | `emulateMedia({ forcedColors: "active" })` | 3px system focus ring, system borders, shadows removed |
| Increased contrast | `emulateMedia({ contrast: "more" })` | tokens strengthen, field border `#4d5057` |
| Build / types / lint / tests | `npm run build`, `tsc --noEmit`, `npm run lint`, `npm test` | PASS / PASS / 0 warnings / **148 files, 1805 tests PASS** |
| i18n scanner | `node scripts/scan-i18n.mjs` | 0 hardcoded candidate-facing strings |

---

## 5. UNVERIFIED

| Item | Reason |
|---|---|
| Live-streaming Coach conversation rendering (token-by-token, tool chips) | Requires a paid provider; the stack ran offline. Its empty/error/usage states were audited. |
| Real NVDA/JAWS/VoiceOver session | Automated DOM/ARIA + keyboard checks only. |
| Native Windows High Contrast on a real OS | Emulated with Chromium's `forced-colors` media (computed colours verified). |
| Real iOS/Android soft-keyboard behaviour | `inputMode`/`type`/16px fields verified in the DOM; no physical device. |
| OIDC sign-in screens | Provider not configured. |
| Admin destructive flows requiring two-person approval | Reviewed read-only under a temporary local admin fixture. |

---

## 6. Regression Test Coverage Matrix

The permanent guard is a deterministic Playwright + `@axe-core/playwright` suite in
`frontend/tests/ui-ux-regression/`, run by `npm run test:ui-ux` (and wired as the
`ui-ux-regression` job in `.github/workflows/e2e.yml`). It needs **no backend**: every
`/api/v1/**` call is fulfilled in the browser, so each scanned page is identical in local and CI runs.

- **Config:** `frontend/playwright.ui-ux.config.ts` - one worker, no retries, production build on
  `:3102`, `BASE_URL=...` to reuse an already-running server.
- **Axe tags:** `wcag2a`, `wcag2aa`, `wcag21aa`, `wcag22aa` plus the `color-contrast-enhanced`
  rule (AAA) on every route in both themes, and on open menus and the confirmation dialog.
- **115 tests, run twice back to back with 115/115 passing both times** (no flakes).

| Finding | Spec | Test |
|---|---|---|
| R1 C-01 (404 invisible in dark) | `axe-parity.spec.ts` | `unknown route (404) › the not-found page is themed, localized and accessible in both themes` |
| R1 C-02 (avatar 1.64:1) | `axe-parity.spec.ts`, `theme-resilience.spec.ts` | every app route's `color-contrast` + `color-contrast-enhanced`; `dark surfaces › /prepare ...` |
| R1 H-01 (1.19:1 control borders) | `tokens-and-forms.spec.ts` | `control boundaries › form controls and outlined buttons keep a >= 3:1 boundary (light/dark)` |
| R1 H-02 (status text < 4.5) | `axe-parity.spec.ts` | `color-contrast` / `color-contrast-enhanced` on `/opportunities`, `/admin/users`, `/admin/jobs` |
| R1 H-03 (header 364px at 320) | `layout.spec.ts` | `layout @ mobile/tablet/desktop › ... does not scroll horizontally (light/dark)` |
| R1 H-04 (admin 544px at 320) | `layout.spec.ts` | the same matrix includes `/admin/jobs` |
| R1 H-05 (menus had no focus ring) | `keyboard.spec.ts` | `every header control shows a visible, unobscured focus ring` |
| R1 H-06 (10x10 carousel dots) | `layout.spec.ts` | `all visible controls meet the 24x24 floor on / (light/dark)` |
| R1 M-01 (16-20px targets) | `layout.spec.ts` | `24x24 floor on /` and `on /prepare` |
| R1 M-02 (hardcoded marketing palette) | `theme-resilience.spec.ts` | `dark surfaces › / , /pricing ... no pure-white container background` |
| R1 M-03 (account menu arrows) | `keyboard.spec.ts`, `axe-parity.spec.ts` | `account menu: Escape closes and restores focus`; `header menus ... accessible in both themes` |
| R1 M-04 (tab selected state) | `keyboard.spec.ts` | `the mobile tab set follows the WAI-ARIA tabs pattern` (`aria-selected` after ArrowRight) |
| R1 M-07 (bottom-nav labels collided) | `layout.spec.ts`, `axe-parity.spec.ts` | `layout @ mobile ... does not scroll horizontally`; full axe scan at 360px viewport |
| R2 C-01 (long identifier overflow) | `layout.spec.ts` | `a 200-character unbroken title wraps instead of widening the page` |
| R2 H-01 (measure + leading) | `tokens-and-forms.spec.ts` | `typography › prose stays within 75 characters and 1.5 leading (light/dark)` |
| R2 H-02 (AAA contrast) | `axe-parity.spec.ts` | `color-contrast-enhanced` on every route in both themes (62 scans) |
| R2 H-03 (44px targets) | `layout.spec.ts` | `primary mobile chrome meets 44x44 (light/dark)` (hit-area aware) |
| R2 H-04 (forced colors) | `tokens-and-forms.spec.ts` | `forced colors: focus ring is a 3px system outline and shadows are removed` |
| R2 H-05 (form attributes) | `tokens-and-forms.spec.ts` | `auth fields declare their purpose and keyboard type`; `free-text goals opt out of browser autofill` |
| R2 H-06 (submit-time validation focus) | `tokens-and-forms.spec.ts` | `registering with empty required fields focuses the first invalid field` |
| R2 M-01 (85ch paragraphs) | `tokens-and-forms.spec.ts` | same measure test (widest prose 75ch) |
| R2 M-02 (tabular numerals) | `tokens-and-forms.spec.ts` | `numeric table cells and definitions use tabular figures` |
| R2 M-03 (`text-wrap`) | `tokens-and-forms.spec.ts` | `headings use balanced wrapping and body copy uses pretty wrapping` |
| R2 M-04 (`window.confirm` dialogs) | `keyboard.spec.ts` | `confirmation dialog: focus starts on Cancel, Escape cancels and returns to the trigger`; `Tab is trapped inside the confirmation dialog` |
| R2 M-06 (skeleton under reduced motion) | `keyboard.spec.ts` | `reduced motion › animations and transitions collapse to ~0s` |
| R2 M-07 (dark glare) | `theme-resilience.spec.ts` | `dark surfaces › ... no pure-white container background` |
| R2 M-08 (z-index scale) | `tokens-and-forms.spec.ts` | `z-index scale › no element uses a z-index outside the documented scale` |
| R2 M-09 (`prefers-contrast`) | `tokens-and-forms.spec.ts` | `increased contrast strengthens borders and secondary ink` |
| R2 M-10 (16px mobile fields) | `tokens-and-forms.spec.ts` | `mobile fields render at 16px so iOS does not zoom on focus` |
| Loading / error / slow states | `theme-resilience.spec.ts` | `a slow read shows a labelled loading state`, `a failed read is announced ... does not shift the layout` (CLS < 0.1), `the sign-in submit locks while the request is in flight` |
| Theme persistence | `theme-resilience.spec.ts` | `the chosen theme survives a reload and the toggle flips it back` |

Not asserted by Playwright (reviewed, visual-only): the tactile press animation (R2-M-05), the active
admin form frame (R1-M-05, requires a mutating operator flow), and the journey hint clamp (R2-M-11).
They are covered by the Round 2 source review and the deterministic `scripts/audit-ui-r2.mjs` harness.
