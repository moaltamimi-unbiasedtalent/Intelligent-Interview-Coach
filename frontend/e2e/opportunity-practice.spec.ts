import { expect, test, type Page } from "@playwright/test";

// P10B Wave 8 - integrated candidate journey (the one seam not yet covered end-to-end in the
// browser): launch Practice FROM an Opportunity and prove the Wave 6 governed association survives
// the whole UI path - the opportunity context prefills the setup, and the create request carries
// the owner-scoped `opportunity_id`. Backend/unit/evaluators already prove the server contract;
// this proves the client actually wires the opportunity through to the create call. Mocked at the
// network layer (no backend, no paid calls). Deterministic: client navigations are awaited with
// waitForURL, and the create request is captured directly rather than inferred.

function account(over: Record<string, unknown> = {}) {
  return {
    user_id: 1, email: "u@example.com", display_name: null, platform_role: "user", tier: "basic",
    status: "active", email_verified: true, providers: ["password"], auth_method: "session",
    capabilities: ["current_market_research"], response_detail: "brief", interface_locale: "en",
    conversation_language: "en", coaching_style: "balanced", career_geography: "", target_role: "",
    onboarding_completed: true, onboarding_step: 0, ...over,
  };
}

const OPPORTUNITY = {
  id: 1,
  title: "Staff Engineer - Acme GmbH",
  target_role: "Staff Engineer",
  company_name: "Acme GmbH",
  company_location: "Berlin",
  company_country: "DE",
  company_domain: null,
  job_description_document_id: null,
  status: "active",
  notes: null,
  jd_available: false,
  interview_ids: [] as number[],
  interview_count: 0,
};

async function mock(page: Page) {
  await page.route("**/api/v1/**", async (route) => {
    const url = route.request().url();
    const method = route.request().method();
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", headers: { "x-request-id": "r" }, body: JSON.stringify(body) });
    if (url.includes("/auth/me")) return json(account());
    if (url.includes("/capabilities")) return json({ agent_coach_enabled: false, realtime_voice_enabled: false, company_research_enabled: true });
    if (url.match(/\/opportunities\/1$/) && method === "GET") return json(OPPORTUNITY);
    if (url.includes("/opportunities") && method === "GET") return json({ opportunities: [OPPORTUNITY] });
    if (new URL(route.request().url()).pathname.endsWith("/interviews/creation-attempts")) {
      if (route.request().method() === "GET") return json({ attempts: [], blocked: false, revision: "a".repeat(64) });
      if (route.request().method() === "POST") return json({
        attempt_id: route.request().postDataJSON().request_id.split(":")[1], version: 1,
        state: "ADMITTED", allowed_actions: ["CONTINUE"],
      });
    }
    if (url.includes("/interviews/options")) return json({ career_levels: ["senior", "staff"], interview_types: [], difficulty_levels: [] });
    if (url.includes("/interviews") && method === "POST") return json({ session_id: "sess_w8", status: "in_progress" }, 201);
    if (url.includes("/documents")) return json({ documents: [] });
    return json({});
  });
}

test("integrated journey: launching Practice from an Opportunity carries its governed context", async ({ page }) => {
  await mock(page);

  // Opportunity home renders the Practice launch that targets ?opportunity=<id>.
  await page.goto("/opportunities/1");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  const startPractice = page.getByRole("link", { name: "Start practice" });
  await expect(startPractice).toBeVisible();

  // Client-side navigation into Practice with the opportunity in the URL (never candidate content).
  await Promise.all([
    page.waitForURL(/\/practice\?opportunity=1$/),
    startPractice.click(),
  ]);
  await expect(page).toHaveURL(/\/practice\?opportunity=1$/);

  // Setup prefills from the opportunity: the "preparing for this opportunity" note and the role.
  await expect(page.getByText("Preparing for this opportunity")).toBeVisible();
  const roleField = page.getByLabel("Target role");
  await expect(roleField).toHaveValue("Staff Engineer");

  // The candidate still supplies the remaining required field; the role is not overridden.
  await page.getByLabel("Industry or sector").fill("fintech");
  await expect(roleField).toHaveValue("Staff Engineer");

  // The create request carries the owner-scoped opportunity_id and the prefilled configuration.
  const [createReq] = await Promise.all([
    page.waitForRequest((r) => new URL(r.url()).pathname === "/api/v1/interviews" && r.method() === "POST"),
    page.getByRole("button", { name: "Start interview" }).click(),
  ]);
  const body = createReq.postDataJSON() as { opportunity_id?: number; configuration?: Record<string, unknown> };
  expect(body.opportunity_id).toBe(1);
  expect(body.configuration?.target_role).toBe("Staff Engineer");
  expect(body.configuration?.industry_or_sector).toBe("fintech");
});

test("Prepare retains the selected opportunity without generating until explicit launch", async ({ page }) => {
  await mock(page);
  const writes: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
  });
  await page.goto("/opportunities/1");
  await page.getByRole("link", { name: "Open Prepare" }).press("Enter");
  const role = page.getByLabel("Target role", { exact: true });
  await expect(role).toHaveValue(OPPORTUNITY.target_role);
  await page.reload();
  await expect(role).toHaveValue(OPPORTUNITY.target_role);
  await expect(page.getByTestId("journey-rail").locator('a[href^="/practice"]')).toHaveAttribute("href", "/practice?opportunity=1");
  const launch = page.getByRole("button", { name: "Start interview practice →", exact: true });
  await expect(launch).toBeDisabled();
  await role.fill("Platform Engineer");
  await page.getByLabel("Industry or sector").fill("Software");
  await expect(launch).toBeDisabled();
  await page.getByLabel("Career level").selectOption("staff");
  expect(writes).toEqual([]);
  const [request] = await Promise.all([
    page.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/interviews")),
    launch.press("Enter"),
  ]);
  expect(request.headers()["idempotency-key"]).toMatch(/^prepare-setup:/);
  expect(request.postDataJSON()).toMatchObject({
    opportunity_id: 1, industry_or_sector: "Software", career_level: "staff",
    preparation_context: { target_role: "Platform Engineer", company_context: OPPORTUNITY.company_name },
  });
  await expect(page).toHaveURL(/\/practice\?session=sess_w8$/);
  expect(writes).toEqual(["/api/v1/interviews/creation-attempts", "/api/v1/interviews"]);
});

test("a lost response retains the original creation identity on explicit restart after reload", async ({ page }) => {
  await mock(page);
  const keys: string[] = [];
  await page.route("**/api/v1/interviews", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    keys.push(route.request().headers()["idempotency-key"]);
    if (keys.length === 1) return route.abort("failed");
    return route.fallback();
  });
  const start = async () => {
    await page.getByLabel("Industry or sector").fill("Software");
    await page.getByLabel("Career level").selectOption("staff");
    await page.getByRole("button", { name: /Start interview practice/ }).press("Enter");
  };
  await page.goto("/prepare?opportunity=1");
  await start();
  await expect(page.locator('section [role="alert"]')).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Target role", { exact: true })).toHaveValue(OPPORTUNITY.target_role);
  expect(keys).toHaveLength(1);
  await start();
  await expect(page).toHaveURL(/\/practice\?session=sess_w8$/);
  expect(keys[0]).toMatch(/^prepare-setup:/);
  expect(keys).toEqual([keys[0], keys[0]]);
});

test("Prepare rechecks an expired pre-dispatch lease before explicit same-attempt retry", async ({ page }) => {
  await mock(page);
  const id = "b".repeat(32);
  const allocated = { attempt_id: id, version: 2, state: "ALLOCATED", allowed_actions: ["CONTINUE", "RETIRE"] };
  const writes: string[] = [];
  let expired = false;
  let admission: { request_id: string; fingerprint: string } | undefined;
  await page.route(/\/api\/v1\/interviews(?:[/?]|$)/, async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice("/api/v1/interviews".length);
    if (path === "/creation-attempts" && req.method() === "GET") {
      const blocked = !!admission && !expired;
      const held = { attempt_id: id, version: 2, state: "HELD", allowed_actions: ["SUPPORT"] };
      return route.fulfill({ json: { revision: (admission ? "d" : "a").repeat(64), blocked,
        attempts: admission ? [blocked ? held : allocated] : [] } });
    }
    if (req.method() !== "POST") return route.fallback();
    writes.push(path);
    expect(req.postDataJSON().opportunity_id).toBe(1);
    if (path === "/creation-attempts") {
      const body = req.postDataJSON();
      if (admission) {
        expect(expired).toBe(true);
        expect(body).toMatchObject(admission);
        return route.fulfill({ json: allocated });
      }
      admission = { request_id: body.request_id, fingerprint: body.fingerprint };
      return route.fulfill({ json: { attempt_id: id, version: 1, state: "ADMITTED", allowed_actions: ["CONTINUE"] } });
    }
    expect(path).toBe("");
    expect(req.headers()["idempotency-key"]).toBe("prepare-setup:" + id);
    if (!expired) return route.abort("failed");
    return route.fulfill({ json: { session_id: "resumed" } });
  });
  await page.goto("/prepare?opportunity=1");
  await page.getByLabel("Industry or sector").fill("Software");
  await page.getByLabel("Career level").selectOption("staff");
  const start = page.getByRole("button", { name: /Start interview practice/ });
  await start.press("Enter");
  await expect(page.locator('main a[href="/support"]')).toBeVisible();
  expect(writes).toEqual(["/creation-attempts", ""]);
  expired = true;
  await page.getByRole("button", { name: "Check again", exact: true }).press("Enter");
  await expect(page.getByRole("button", { name: "Cancel", exact: true })).toBeVisible();
  expect(writes).toEqual(["/creation-attempts", ""]);
  await start.press("Enter");
  await expect(page).toHaveURL(/\/practice\?session=resumed$/);
  expect(writes).toEqual(["/creation-attempts", "", "/creation-attempts", ""]);
});

for (const mobile of [false, true]) {
  test("Prepare retires only the interrupted setup and preserves edits " + (mobile ? "mobile" : "desktop"), async ({ page }) => {
    await page.setViewportSize(mobile ? { width: 375, height: 812 } : { width: 1400, height: 900 });
    if (mobile) await page.addInitScript(() => Object.defineProperty(window, "localStorage", {
      configurable: true, get() { throw new DOMException("Denied", "SecurityError"); },
    }));
    await mock(page);
    const id = "c".repeat(32);
    const pending = { attempt_id: id, version: 2, state: "ALLOCATED", allowed_actions: ["RETIRE"] };
    const marker = { attempt_id: id, version: 3, state: "RETIRED", allowed_actions: [] };
    const writes: string[] = [];
    let interrupted = false;
    let retired = false;
    let readbacks = 0;
    await page.route(/\/api\/v1\/interviews(?:[/?]|$)/, async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname.slice("/api/v1/interviews".length);
      if (request.method() === "GET") {
        if (path === "/creation-attempts") return route.fulfill({ json: {
          revision: "a".repeat(64), blocked: false, attempts: interrupted && !retired ? [pending] : [],
        } });
        if (path === "/creation-attempts/" + id || path.startsWith("/creation-attempts/retired-")) {
          expect(retired).toBe(true);
          readbacks++;
          return route.fulfill({ json: marker });
        }
        return route.fallback();
      }
      if (request.method() !== "POST") return route.fallback();
      if (interrupted) expect(request.postData()).not.toContain("Withdrawn role");
      if (path === "/creation-attempts") {
        writes.push("admit");
        expect(request.postDataJSON().opportunity_id).toBe(1);
        return route.fulfill({ json: { attempt_id: retired ? "d".repeat(32) : id,
          version: 1, state: "ADMITTED", allowed_actions: ["CONTINUE"] } });
      }
      if (path === "/creation-attempts/" + id + "/retire") {
        writes.push("cancel");
        expect(request.postDataJSON()).toEqual({ version: 2 });
        retired = true;
        return mobile ? route.abort("failed") : route.fulfill({ json: marker });
      }
      expect(path).toBe("");
      writes.push("create");
      expect(request.headers()["idempotency-key"]).toBe("prepare-setup:" + (retired ? "d".repeat(32) : id));
      expect(request.postDataJSON()).toMatchObject({ opportunity_id: 1,
        preparation_context: { target_role: retired ? "Current role" : "Withdrawn role" } });
      if (retired) return route.fulfill({ json: { session_id: "fresh" } });
      interrupted = true;
      return route.fulfill({ status: 500, json: { error: { code: "internal", request_id: "ref-interrupted" } } });
    });
    await page.goto("/opportunities/1");
    await page.getByRole("link", { name: "Open Prepare" }).press("Enter");
    const role = page.getByLabel("Target role", { exact: true });
    await expect(role).toHaveValue(OPPORTUNITY.target_role);
    await role.fill("Withdrawn role");
    await page.getByLabel("Industry or sector").fill("Software");
    await page.getByLabel("Career level").selectOption("staff");
    const launch = page.getByRole("button", { name: /Start interview practice/ });
    await launch.press("Enter");
    const alert = page.locator("main [role=alert]");
    await expect(alert).toHaveCount(1);
    await expect(alert).toContainText("ref-interrupted");
    await role.fill("Current role");
    const cancel = page.getByRole("button", { name: "Cancel", exact: true });
    await cancel.focus();
    await expect(cancel).toBeFocused();
    if (mobile) await cancel.click();
    else await cancel.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: "Continue practice" })).toBeFocused();
    await expect(cancel).toHaveCount(0);
    await expect(alert).toHaveCount(0);
    await expect(page.getByText(/ref-interrupted/)).toHaveCount(0);
    await expect(role).toHaveValue("Current role");
    await expect(page).toHaveURL(/\/prepare\?opportunity=1$/);
    expect(writes).toEqual(["admit", "create", "cancel"]);
    expect(readbacks).toBe(mobile ? 1 : 0);
    if (mobile) {
      await page.reload();
      await expect(role).toHaveValue(OPPORTUNITY.target_role);
      await expect(alert).toHaveCount(0);
      await expect(cancel).toHaveCount(0);
      expect(writes).toEqual(["admit", "create", "cancel"]);
    } else {
      await launch.press("Enter");
      await expect(page).toHaveURL(/\/practice\?session=fresh$/);
      expect(writes).toEqual(["admit", "create", "cancel", "admit", "create"]);
    }
  });
}

for (const path of ["failed refresh", "retired elsewhere"] as const) {
  for (const field of ["role", "industry", "level", "count", "valid"] as const) {
    test("Prepare restores keyboard focus after Check again — " + path + ", " + field, async ({ page }) => {
      const remote = path === "retired elsewhere";
      await page.setViewportSize(remote ? { width: 375, height: 812 } : { width: 1400, height: 900 });
      await mock(page);
      const id = "e".repeat(32);
      const pending = { attempt_id: id, version: 2, state: "ALLOCATED", allowed_actions: ["RETIRE"] };
      const marker = { attempt_id: id, version: 3, state: "RETIRED", allowed_actions: [] };
      const writes: string[] = [];
      let interrupted = false;
      let retired = false;
      let offline = false;
      let proofs = 0;
      await page.route(/\/api\/v1\/interviews(?:[/?]|$)/, async route => {
        const request = route.request();
        const endpoint = new URL(request.url()).pathname.slice("/api/v1/interviews".length);
        if (request.method() === "GET") {
          if (endpoint === "/creation-attempts") {
            if (offline) return route.abort("failed");
            return route.fulfill({ json: { revision: "a".repeat(64), blocked: false,
              attempts: interrupted && !retired ? [pending] : [] } });
          }
          if (endpoint === "/creation-attempts/" + id) {
            expect(retired).toBe(true);
            proofs++;
            return route.fulfill({ json: marker });
          }
          return route.fallback();
        }
        if (request.method() !== "POST") return route.fallback();
        writes.push(endpoint);
        if (endpoint === "/creation-attempts") return route.fulfill({ json: {
          attempt_id: id, version: 1, state: "ADMITTED", allowed_actions: ["CONTINUE"],
        } });
        if (endpoint === "/creation-attempts/" + id + "/retire") {
          expect(request.postDataJSON()).toEqual({ version: 2 });
          retired = true;
          offline = true;
          return route.fulfill({ json: marker });
        }
        expect(endpoint).toBe("");
        interrupted = true;
        return route.fulfill({ status: 500, json: { error: { code: "internal", request_id: "ref-focus" } } });
      });

      await page.goto("/prepare?opportunity=1");
      const controls = {
        role: page.getByLabel("Target role", { exact: true }),
        industry: page.getByLabel("Industry or sector"),
        level: page.getByLabel("Career level"),
        count: page.locator("fieldset input[type=number]"),
        valid: page.getByRole("button", { name: /Start interview practice/ }),
      };
      await expect(controls.role).toHaveValue(OPPORTUNITY.target_role);
      await controls.industry.fill("Software");
      await controls.level.selectOption("staff");
      await controls.valid.press("Enter");
      const alert = page.locator("main [role=alert]");
      await expect(alert).toContainText("ref-focus");
      await controls.role.fill(field === "role" ? "" : "Edited role");
      if (field === "level") await controls.level.selectOption("");
      if (field === "industry" || field === "count") await controls[field].fill("");
      const cancel = page.getByRole("button", { name: "Cancel", exact: true });
      await expect(cancel).toBeEnabled();
      if (remote) {
        retired = true;
      } else {
        await cancel.press("Enter");
        await expect(page.locator("main p[role=status]")).toBeFocused();
        offline = false;
      }
      await expect(alert).toContainText("ref-focus");
      const check = page.getByRole("button", { name: "Check again", exact: true });
      await check.press("Enter");
      await expect(check).toHaveCount(0);
      await expect(alert).toHaveCount(0);
      await expect(controls[field]).toBeFocused();
      await expect(controls[field]).toBeEnabled();
      await expect(controls.valid).toBeEnabled({ enabled: field === "valid" });
      await expect(controls.role).toHaveValue(field === "role" ? "" : "Edited role");
      await expect(controls.industry).toHaveValue(field === "industry" ? "" : "Software");
      await expect(controls.level).toHaveValue(field === "level" ? "" : "staff");
      await expect(controls.count).toHaveValue(field === "count" ? "" : "5");
      await expect(page).toHaveURL(/\/prepare\?opportunity=1$/);
      expect(proofs).toBe(remote ? 1 : 0);
      expect(writes).toEqual(["/creation-attempts", "", ...(remote ? [] : ["/creation-attempts/" + id + "/retire"])]);
    });
  }
}
