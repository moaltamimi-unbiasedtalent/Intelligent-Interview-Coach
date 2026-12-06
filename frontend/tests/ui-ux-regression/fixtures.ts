/**
 * Shared fixtures for the UI/UX + accessibility regression suite (Rounds 1-2 lock-in).
 *
 * The suite never needs a Python backend: every `/api/v1/**` call is answered deterministically at
 * the browser's network layer, so a scanned page is always the same page in any environment (local,
 * CI, no network). Payloads are the smallest valid shapes the pages need to render real UI rather
 * than error or loading states.
 */
import { expect, type Page, type Route } from "@playwright/test";

export type Theme = "light" | "dark";
export type Role = "user" | "platform_admin";

/** Marketing + auth + help: fully public, no session needed. */
export const PUBLIC_ROUTES = [
  "/",
  "/product",
  "/pricing",
  "/trust",
  "/about",
  "/getting-started",
  "/help",
  "/sign-in",
  "/register",
  "/forgot-password",
] as const;

/** Authenticated candidate surfaces (session mocked). */
export const APP_ROUTES = [
  "/app",
  "/opportunities",
  "/opportunities/1",
  "/prepare",
  "/practice",
  "/progress",
  "/history",
  "/company",
  "/documents",
  "/workspaces",
  "/sources",
  "/settings",
  "/account",
  "/account/data",
  "/support",
  "/review/agent",
] as const;

/** Operator surfaces (admin permissions mocked). */
export const ADMIN_ROUTES = ["/admin", "/admin/jobs", "/admin/users", "/admin/reports", "/admin/speech"] as const;

export const ALL_ROUTES = [...PUBLIC_ROUTES, ...APP_ROUTES, ...ADMIN_ROUTES] as const;

/** Routes exercised for geometry at every viewport (keeps the matrix bounded and meaningful). */
export const LAYOUT_ROUTES = ["/", "/pricing", "/prepare", "/opportunities", "/history", "/settings", "/admin/jobs"] as const;

const LONG_TITLE = "Senior Staff Principal Distinguished Engineering Programme Manager International Platforms Reliability";

export function account(role: Role) {
  const admin = role === "platform_admin";
  return {
    user_id: 1,
    email: "candidate@example.com",
    display_name: "Alex Morgan",
    platform_role: role,
    // The admin surfaces are gated by these; the API stays authoritative in production.
    admin_permissions: admin
      ? ["platform.overview.read", "platform.jobs.read", "platform.users.read", "platform.reports.read", "platform.speech.read", "platform.flags.read"]
      : [],
    tier: "basic",
    status: "active",
    email_verified: true,
    providers: ["password"],
    auth_method: "session",
    capabilities: [],
    response_detail: "brief",
    interface_locale: "en",
    conversation_language: "en",
    coaching_style: "balanced",
    career_geography: "",
    target_role: "",
    onboarding_completed: true,
    onboarding_step: 0,
  };
}

export const CAPABILITIES = {
  career_intelligence: true,
  interview_practice: true,
  knowledge_base: true,
  evaluation: true,
  live_interview_enabled: false,
  agentic_rag: true,
  agent_memory: true,
  human_in_the_loop: true,
  agent_coach_enabled: false,
  agent_streaming_enabled: false,
  realtime_voice_enabled: false,
  company_research_enabled: true,
  active_candidate_locales: ["en", "de", "fr", "es", "it", "pt", "nl"],
  default_locale: "en",
  ai_provider_mode: "offline",
};

const OPPORTUNITY = {
  id: 1,
  title: LONG_TITLE,
  target_role: "Senior Product Manager",
  company_name: "Unbiased Talent International Holdings",
  company_location: "Berlin, Germany",
  company_country: "DE",
  company_domain: "https://example.com",
  job_description_document_id: null,
  status: "active",
  notes: null,
  created_at: "2026-11-01T09:00:00Z",
  updated_at: "2026-11-02T09:00:00Z",
  archived_at: null,
};

const OPPORTUNITY_OVERVIEW = { ...OPPORTUNITY, jd_available: false, interview_ids: [], interview_count: 0 };

export interface MockOptions {
  role?: Role;
  /** "signed-in" (default) or "signed-out" (auth pages must not bounce to /app). */
  session?: "signed-in" | "signed-out";
  /** Extra per-endpoint overrides: first match wins. */
  overrides?: Array<{ match: string; status?: number; body: unknown; delayMs?: number }>;
  /** Log every unmatched endpoint to the console (development aid). */
  trace?: boolean;
}

/**
 * One deterministic mock of the whole `/api/v1` surface used by the audited routes.
 * Unknown endpoints answer `{}` so a page can still render its own empty state.
 */
export async function installApiMocks(page: Page, options: MockOptions = {}): Promise<void> {
  const { role = "user", session = "signed-in", overrides = [], trace = false } = options;

  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", headers: { "x-request-id": "req_uiux" }, body: JSON.stringify(body) });

  await page.route("**/api/v1/**", async (route) => {
    const url = route.request().url();

    const override = overrides.find((o) => url.includes(o.match));
    if (override) {
      if (override.delayMs) await new Promise((resolve) => setTimeout(resolve, override.delayMs));
      return json(route, override.body, override.status ?? 200);
    }

    const hit = (path: string) => url.includes(path);

    if (hit("/auth/me")) {
      return session === "signed-out"
        ? route.fulfill({
            status: 401,
            contentType: "application/json",
            headers: { "x-request-id": "req_uiux" },
            body: JSON.stringify({ error: { code: "unauthenticated", message: "Not signed in." } }),
          })
        : json(route, account(role));
    }
    if (hit("/capabilities")) return json(route, CAPABILITIES);

    if (hit("/opportunities/1")) return json(route, OPPORTUNITY_OVERVIEW);
    if (hit("/opportunities"))
      return json(route, { opportunities: [OPPORTUNITY, { ...OPPORTUNITY, id: 2, title: "Product Lead", status: "interviewing" }] });

    if (hit("/history")) return json(route, { interviews: [], access: { restricted: false, window: null, hidden_count: 0 } });
    if (hit("/progress"))
      return json(route, {
        interviews_completed: 0,
        answers_evaluated: 0,
        average_practice_score: null,
        most_common_improvement_area: null,
        average_answer_seconds: null,
        recent_interviews: [],
        access: { restricted: false, window: null },
      });

    if (hit("/interviews/options")) return json(route, { roles: [], levels: [], interview_types: [], languages: [] });
    if (route.request().method() === "GET" && new URL(url).pathname === "/api/v1/interviews") return json(route, { sessions: [] });
    if (hit("/interviews")) return json(route, { interviews: [] });

    if (hit("/documents")) return json(route, { documents: [] });
    if (hit("/workspaces")) return json(route, { workspaces: [], invitations: [] });
    if (hit("/sources")) return json(route, { sources: [], total: 0 });
    if (hit("/support/tickets")) return json(route, { items: [], total: 0, page: 1, page_size: 20 });
    if (hit("/support")) return json(route, { items: [], total: 0, page: 1, page_size: 20 });

    if (hit("/memory/preview")) return json(route, { target_role: null, load_limit: 10, items: [] });
    if (hit("/memory")) return json(route, { memories: [] });

    if (hit("/admin/readiness"))
      return json(route, { capabilities: [], summary: {}, vocabulary: { statuses: [], qualifiers: [] }, boundary: "" });
    if (hit("/admin/jobs/diagnostics"))
      return json(route, {
        queue: { queued: 0, running: 0, failed: 0, succeeded: 0, cancelled: 0, retry_waiting: 0, stale_leases: 0, oldest_ready_age_seconds: null },
        by_type: [],
        workers: { seen_recently: 0, last_seen_at: null, stale_after_seconds: 60, items: [] },
      });
    if (hit("/admin/jobs/types"))
      return json(route, [{ job_type: "diagnostic_noop", label: "Operational diagnostic", max_attempts: 2, manual_retry: true, cancellable_when_queued: true, idempotency: "diagnostic_noop" }]);
    if (hit("/admin/jobs"))
      return json(route, { items: [], total: 0, page: 1, page_size: 25 });
    if (hit("/admin/speech"))
      return json(route, {
        environment: "test",
        config: { stt_provider: "whisper", tts_provider: "kyutai", stt_enabled: false, tts_enabled: false, languages: ["en"], browser_stt_allowed: true, browser_tts_allowed: true, stt_timeout_seconds: 30, tts_timeout_seconds: 30, revision: 1, persisted: true },
        stt: { provider: "whisper", configured: false, dependency_available: false, model_available: false, ready_for_offline_execution: false, validated_with_fixture: true, validated_with_genuine_model: "Not verified", live_authorized: false, operational: false, deployment: "test", blockers: ["Server providers are not active"], note: "" },
        tts: { provider: "kyutai", configured: false, dependency_available: false, model_available: false, ready_for_offline_execution: false, validated_with_fixture: true, validated_with_genuine_model: "Not verified", live_authorized: false, operational: false, deployment: "test", blockers: ["Server providers are not active"], note: "" },
        language_matrix: {
          en: { product_authorized: true, stt_provider_supports: true, tts_provider_supports: true, tts_provider_unverified: false, admin_selected: true, effective_stt: false, effective_tts: false },
        },
        provider_facts: {}, authorization: {}, note: "Server speech is not active.",
      });

    if (trace) console.log("[ui-ux mocks] unmatched:", new URL(url).pathname);
    return json(route, {});
  });
}

/**
 * Persist the theme with the same key the app's ThemeScript reads, and mirror it in the media
 * emulation so `prefers-color-scheme` matches. Requires an existing document (call after a first
 * navigation or `loadRoute`); the theme is applied on the NEXT document load, exactly as a real
 * toggle would.
 */
export async function applyTheme(page: Page, theme: Theme): Promise<void> {
  await page.evaluate((value) => {
    try {
      localStorage.setItem("iic-theme", value);
    } catch {
      /* storage unavailable */
    }
  }, theme);
  await page.emulateMedia({ colorScheme: theme });
}

/**
 * Load a route in a known theme with the API mocked. The first navigation establishes the origin,
 * then the theme is stored and the route is loaded again so `ThemeScript` paints it before first
 * paint (no flash, no late attribute).
 */
export async function loadRoute(
  page: Page,
  route: string,
  theme: Theme,
  role: Role = "user",
  overrides: MockOptions["overrides"] = [],
  session: MockOptions["session"] = "signed-in",
): Promise<void> {
  await installApiMocks(page, { role, overrides, session });
  if (!page.url().startsWith("http")) await page.goto("/", { waitUntil: "domcontentloaded" });
  await applyTheme(page, theme);
  await gotoHydrated(page, route);
}

/** Navigate and wait until React has hydrated the page (props attached to <main>). */
export async function gotoHydrated(page: Page, route: string): Promise<void> {
  await page.goto(route, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("main", { state: "attached" });
  await page.waitForFunction(() => {
    const el = document.querySelector("main");
    return !!el && Object.keys(el).some((k) => k.startsWith("__reactProps$"));
  });
  await expect(page.locator("html")).toHaveAttribute("data-theme", /light|dark/);
  await waitForAnimations(page);
}

/**
 * Wait for finite CSS animations/transitions to finish before measuring or scanning.
 *
 * Entrance animations (`animate-enter`) start at opacity 0, and a scanner that runs mid-fade
 * composites text against the page and reports a false contrast failure. Infinite animations
 * (skeleton pulse, carousel) are skipped so this never hangs on a loading state.
 */
export async function waitForAnimations(page: Page): Promise<void> {
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter((animation) => {
      const timing = animation.effect && "getComputedTiming" in animation.effect ? animation.effect.getComputedTiming() : null;
      return !timing || timing.iterations !== Infinity;
    });
    await Promise.all(finite.map((animation) => animation.finished.catch(() => undefined)));
  });
}

export interface AxeIssue {
  id: string;
  impact?: string | null;
  help: string;
  nodes: Array<{ target: unknown; html: string; failureSummary?: string | null }>;
}

/** Render a readable, copy-pasteable axe failure message (rule + selector + HTML snippet). */
export function formatAxeViolations(violations: AxeIssue[]): string {
  return violations
    .map((v) => {
      const nodes = v.nodes
        .slice(0, 5)
        .map(
          (n) => {
            const target = Array.isArray(n.target) ? (n.target as unknown[]).flat().join(" ") : String(n.target);
            return `      ${target}\n        ${n.html.slice(0, 160)}\n        ${(n.failureSummary ?? "").split("\n").join("\n        ")}`;
          },
        )
        .join("\n");
      return `  [${v.impact ?? "unknown"}] ${v.id}: ${v.help}\n${nodes}`;
    })
    .join("\n");
}
