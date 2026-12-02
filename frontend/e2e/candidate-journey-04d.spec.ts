import { expect, test } from "@playwright/test";

import { hydrated, runJourney, T } from "./journey/definition";
import { MockWorld } from "./journey/mockWorld";
import { FIXTURES, MODE, MODE_LABEL, VARIANT, languagesToRun, makeEnv } from "./journey/env";

/**
 * 04D (REQ-CAND-01, DEMO-02, PG-06): the real-browser Candidate journey, once per selectable language, from ONE definition (./journey/definition.ts).
 *
 *   mocked (default, always on in CI):  E2E_PORT=3132 npx playwright test e2e/candidate-journey-04d.spec.ts
 *   real local stack:                   python scripts/e2e/journey_stack.py run          (offline fixtures, unique ports, temporary database)
 *   real hosted staging (NOT RUN):      see the docs at the top of scripts/e2e/journey_stack.py
 *
 * Evidence label for every result: MOCKED NETWORK or REAL STACK. Neither is live-model qualification.
 */

test.describe.configure({ mode: "serial" });

const languages = languagesToRun();

for (const [index, locale] of languages.entries()) {
  test(`candidate journey [${MODE_LABEL}] [${locale}]`, async ({ page, baseURL }) => {
    test.skip(VARIANT !== "healthy", `variant ${VARIANT} is covered by candidate-provider-04d.spec.ts`);
    test.setTimeout(MODE === "real" ? 180_000 : 90_000);
    test.info().annotations.push({ type: "evidence", description: MODE_LABEL });
    const env = makeEnv(locale, index);
    const world = new MockWorld();
    if (MODE === "mocked") await world.install(page);

    const result = await runJourney(page, env, baseURL ?? "http://localhost:3000");

    expect(result.opportunityId).toBeGreaterThan(0);
    expect(result.interviewStartRequests).toBe(1);
    if (MODE === "mocked") {
      // The mock served the journey; anything it had to answer with `{}` is UI drift to look at, so it is listed in the report rather than hidden.
      test.info().annotations.push({ type: "unmodelled-api-calls", description: [...new Set(world.unmocked)].join(", ") || "none" });
      expect(world.consumedInvitations.size).toBe(1);                       // the invitation was single use and consumed by exactly this registration
    }
  });
}

// The suite must not be vacuous: with Start Interview failing like the original defect, the very same journey has to fail at exactly that step.
if (MODE === "mocked") {
  test("History continuation: Pause, independent saved sessions and reload without provider operations [MOCKED NETWORK]", async ({ page, baseURL }) => {
    test.setTimeout(180_000);
    const world = new MockWorld();
    await world.install(page);
    const env = makeEnv("en", 101);
    const { opportunityId } = await runJourney(page, env, baseURL ?? "http://localhost:3000", { stopAfter: "opportunity" });
    const otherOpportunity = await page.evaluate(async () => {
      const response = await fetch("/api/v1/opportunities", { method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ target_role: "Second saved role" }) });
      return { status: response.status, body: await response.json() };
    });
    expect(otherOpportunity.status).toBe(201);
    test.info().annotations.push({ type: "evidence", description: "MOCKED NETWORK: immutable owned session snapshots; not backend or provider qualification" });
    const states = new Map([
      ["saved-first", { session_id: "saved-first", target_role: "First saved role", opportunity_id: opportunityId,
        state: "AWAITING_ANSWER", question_number: 1, questions_planned: 3, current_question: { question_id: 1, question: "First saved question", question_type: "behavioural", competency: "judgement", difficulty: "moderate" },
        report_available: false, last_evaluation: null, deep_dive: null, error: null, error_recoverable: false }],
      ["saved-second", { session_id: "saved-second", target_role: "Second saved role", opportunity_id: otherOpportunity.body.id,
        state: "AWAITING_ANSWER", question_number: 2, questions_planned: 4, current_question: { question_id: 2, question: "Second saved question", question_type: "behavioural", competency: "judgement", difficulty: "moderate" },
        report_available: false, last_evaluation: null, deep_dive: null, error: null, error_recoverable: false }],
    ]);
    const before = JSON.stringify([...states]);
    const writes: string[] = [];
    const journeyWrites: string[] = [];
    page.on("request", (request) => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/api/") && !["GET", "HEAD", "OPTIONS"].includes(request.method())) journeyWrites.push(`${request.method()} ${path}`);
    });
    const reads: string[] = [];
    let summaryAttempts = 0;
    await page.route("**/api/v1/interviews**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname.replace(/^.*\/api\/v1/, "");
      if (request.method() !== "GET") {
        writes.push(`${request.method()} ${path}`);
        return route.fulfill({ status: 409, json: { error: { code: "fixture_write_refused", message: "Fixture write refused." } } });
      }
      if (path === "/interviews") {
        summaryAttempts += 1;
        // First show a malformed success. The completed region must survive and
        // Retry must perform only another GET, never reinterpret it as empty.
        if (summaryAttempts === 1) return route.fulfill({ json: { sessions: "invalid fixture" } });
        return route.fulfill({ json: { sessions: [...states.values()].map((s) => ({
          session_id: s.session_id, target_role: s.target_role, state: s.state,
          question_number: s.question_number, questions_planned: s.questions_planned,
        })) } });
      }
      const id = path.replace("/interviews/", "");
      if (states.has(id)) { reads.push(id); return route.fulfill({ json: states.get(id) }); }
      return route.fallback();
    });
    await page.route("**/api/v1/history/interviews", (route) => route.fulfill({ json: {
      interviews: [{ id: 77, target_role: "Completed saved report", questions: 3, created_at: "2026-01-01T00:00:00Z" }],
      access: { restricted: false, window: null, hidden_count: 0 },
    } }));
    await page.route("**/api/v1/progress", (route) => route.fulfill({ json: {
      interviews_completed: 1, answers_evaluated: 3, average_practice_score: null,
      most_common_improvement_area: null, average_answer_seconds: null,
      recent_interviews: [{ id: 77, target_role: "Completed saved report", questions: 3, created_at: "2026-01-01T00:00:00Z" }],
      access: { restricted: false, window: null },
    } }));
    const readProgress = () => page.evaluate(async () => {
      const response = await fetch("/api/v1/progress", { credentials: "include" });
      return { status: response.status, body: await response.json() };
    });
    const progressBefore = await readProgress();
    expect(progressBefore.status).toBe(200);
    expect(progressBefore.body.interviews_completed).toBe(1);
    const readOpportunities = () => page.evaluate(async (ids) => Promise.all(ids.map(async (id) => {
      const response = await fetch(`/api/v1/opportunities/${id}`, { credentials: "include" });
      return { status: response.status, body: await response.json() };
    })), [opportunityId, otherOpportunity.body.id]);
    const opportunitiesBefore = await readOpportunities();
    expect(opportunitiesBefore.every((o) => o.status === 200)).toBe(true);

    await page.goto("/practice?session=saved-first");
    await expect(page.getByRole("heading", { name: "First saved question" })).toBeVisible();
    await page.getByRole("button", { name: T("en", "practice.pause"), exact: true }).click();
    await expect(page).toHaveURL(/\/history$/);
    const panel = page.getByTestId("resumable-practice");
    await expect(page.getByRole("link", { name: /Completed saved report/ })).toHaveAttribute("href", "/history/77");
    await expect(panel.getByText(T("en", "states.empty"))).toHaveCount(0);
    await panel.getByRole("button", { name: /try again/i }).click();
    await expect(panel.getByRole("link")).toHaveCount(2);
    await expect(panel.getByRole("link", { name: /First saved role/ })).toHaveAttribute("href", "/practice?session=saved-first");
    await panel.getByRole("link", { name: /Second saved role/ }).click();
    await expect(page).toHaveURL(/\/practice\?session=saved-second$/);
    await expect(page.getByRole("heading", { name: "Second saved question" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { name: "Second saved question" })).toBeVisible();
    await page.getByRole("button", { name: T("en", "practice.pause"), exact: true }).click();
    await page.getByTestId("resumable-practice").getByRole("link", { name: /First saved role/ }).click();
    await expect(page).toHaveURL(/\/practice\?session=saved-first$/);
    await expect(page.getByRole("heading", { name: "First saved question" })).toBeVisible();
    expect(reads.filter((id) => id === "saved-second").length).toBeGreaterThanOrEqual(2);
    expect(JSON.stringify([...states])).toBe(before); // Opportunity and session association unchanged.
    expect(await readOpportunities()).toEqual(opportunitiesBefore);
    expect(writes).toEqual([]);
    expect(journeyWrites).toEqual([]);
    expect(world.interviewCreateKeys).toEqual([]);
    expect(await readProgress()).toEqual(progressBefore);
    await page.goto("/progress");
    await expect(page.getByText(T("en", "progress.practiceSessions"), { exact: true }).locator("..")).toContainText("1");
    expect(journeyWrites).toEqual([]);
  });

  test("self-check: the journey fails at START INTERVIEW when interview creation is unavailable", async ({ page, baseURL }) => {
    test.setTimeout(120_000);
    const world = new MockWorld();
    world.failInterviewCreate = true;
    await world.install(page);
    await expect(runJourney(page, makeEnv("en", 99), baseURL ?? "http://localhost:3000")).rejects.toThrow();
    expect(world.calls).toContain("POST /interviews");
    expect(world.calls.some((c) => c.endsWith("/answers"))).toBe(false);
  });
}

if (MODE === "real" && process.env.JOURNEY_LINKED_HANDOFF === "1") {
  test("keeps the selected Opportunity through a reloaded Mo handoff, Practice and History", async ({ page, baseURL }) => {
    test.skip(VARIANT !== "healthy", "the linked handoff uses the healthy offline fixtures");
    test.setTimeout(180_000);
    const env = makeEnv("en", languages.length);
    env.email = `handoff-${env.email}`;
    const web = baseURL ?? "http://localhost:3000";
    const api = process.env.JOURNEY_API_URL;
    if (!api) throw new Error("The isolated journey API URL is required.");
    const result = await runJourney(page, env, web, { stopAfter: "opportunity" });
    const selected = result.opportunityId;
    const other = await page.request.post(`${api}/opportunities`, {
      data: { target_role: "Unselected fixture role" }, headers: { Origin: web },
    });
    expect(other.status()).toBe(201);
    const otherId = (await other.json()).id;

    await page.goto(`/prepare?opportunity=${selected}`);
    await hydrated(page, "#agent-goal");
    await expect(page.locator("#agent-role")).toHaveValue(FIXTURES.opportunity.role);
    await page.locator("#agent-goal").fill("Prepare the offline linked Practice fixture.");
    await page.getByRole("button", { name: T("en", "prepare.startPreparing") }).click();
    await expect(page).toHaveURL(/\/prepare\?run=/);
    const runId = new URL(page.url()).searchParams.get("run");
    expect(runId).toBeTruthy();
    await expect(page.getByRole("button", { name: T("en", "prepare.startPractice") })).toBeVisible();
    await page.goto(`/prepare?run=${runId}&opportunity=${otherId}`);
    await page.reload();
    await page.getByRole("button", { name: T("en", "prepare.startPractice") }).click();
    await page.getByLabel(T("en", "prepare.industrySector")).fill(FIXTURES.interview.industry);
    await page.getByRole("combobox", { name: T("en", "prepare.careerLevel") }).selectOption("senior");
    const [created] = await Promise.all([
      page.waitForResponse((response) => response.url() === `${api}/interviews` && response.request().method() === "POST" && response.ok()),
      page.getByRole("button", { name: T("en", "prepare.startPractice") }).click(),
    ]);
    expect(created.request().postDataJSON().opportunity_id).toBe(selected);
    const key = created.request().headers()["idempotency-key"];
    expect(key).toBe(`agent-handoff:${runId}`);
    const sid = (await created.json()).session_id;
    const retry = await page.request.post(`${api}/interviews`, {
      data: created.request().postDataJSON(), headers: { Origin: web, "Idempotency-Key": key },
    });
    expect(retry.ok()).toBe(true);
    expect((await retry.json()).session_id).toBe(sid);

    await expect(page).toHaveURL(new RegExp(`/practice\\?session=${sid}&from=coach$`));
    const [reopened] = await Promise.all([
      page.waitForResponse((response) => response.url() === `${api}/interviews` && response.request().method() === "POST"),
      page.goto(`/prepare?run=${runId}&opportunity=${otherId}`),
    ]);
    expect(reopened.ok()).toBe(true);
    expect((await reopened.json()).session_id).toBe(sid);
    expect(reopened.request().postDataJSON()).toMatchObject({ opportunity_id: selected });
    expect(reopened.request().postDataJSON()).not.toHaveProperty("career_level");
    expect(reopened.request().postDataJSON()).not.toHaveProperty("industry_or_sector");
    await expect(page).toHaveURL(new RegExp(`/practice\\?session=${sid}&from=coach$`));
    await hydrated(page, "#answer");
    await page.locator("#answer").fill(FIXTURES.interview.answer);
    await page.getByRole("button", { name: T("en", "practice.submitAnswer") }).click();
    await expect(page.getByTestId("answer-score-value")).toBeVisible();
    await page.getByRole("button", { name: T("en", "practice.endInterview") }).click();
    await page.getByRole("button", { name: T("en", "practice.endYes") }).click();
    const [report] = await Promise.all([
      page.waitForResponse((response) => response.url() === `${api}/interviews/${sid}/report` && response.request().method() === "POST" && response.ok()),
      page.getByRole("button", { name: T("en", "practice.generateReport") }).click(),
    ]);
    const reportId = (await report.json()).saved_report_id;
    expect(reportId).toBeGreaterThan(0);
    const selectedOverview = await page.request.get(`${api}/opportunities/${selected}`);
    const otherOverview = await page.request.get(`${api}/opportunities/${otherId}`);
    expect((await selectedOverview.json()).interview_ids).toEqual([reportId]);
    expect((await otherOverview.json()).interview_ids).toEqual([]);
    await page.goto("/history");
    await page.locator(`a[href="/history/${reportId}"]`).click();
    await expect(page.getByText(FIXTURES.interview.report.performance_summary)).toBeVisible();
    await page.goto("/progress");
    await expect(page.getByText(T("en", "progress.practiceSessions"), { exact: true }).locator("..")).toContainText("1");
  });
}
