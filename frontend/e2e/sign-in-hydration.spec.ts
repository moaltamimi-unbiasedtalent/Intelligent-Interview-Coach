import { randomUUID } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";

// These tests compare ephemeral synthetic values in memory only. Do not retain
// network bodies, field contents or failure snapshots for the login journey.
test.use({ trace: "off", screenshot: "off", video: "off", serviceWorkers: "block" });
test.afterEach(async ({ page }) => { await page.close(); });

function gate() {
  let release!: () => void;
  const wait = new Promise<void>((resolve) => { release = resolve; });
  return { wait, release };
}

type Holds = { scripts?: boolean; discovery?: boolean; login?: boolean; refuseFirst?: boolean };

async function visit(page: Page, holds: Holds = {}, email = randomUUID() + "@example.invalid") {
  const password = randomUUID(), refused = randomUUID();
  const scripts = gate(), discovery = gate(), login = gate();
  const scriptSeen = gate(), discoverySeen = gate(), loginSeen = gate();
  const recoverySeen = gate();
  const matches: boolean[] = [];
  let signedIn = false, initialRead = true, opened = false, nativeSubmits = 0, posts = 0;
  if (!holds.scripts) scripts.release();
  if (!holds.discovery) discovery.release();
  if (!holds.login) login.release();

  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/auth/login") posts++;
  });
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.resourceType() === "script") {
      scriptSeen.release();
      await scripts.wait;
    }
    if (request.isNavigationRequest() && url.pathname === "/sign-in") {
      if (!opened) {
        opened = true;
        return route.continue();
      }
      nativeSubmits++;
      return route.fulfill({ status: 204 });
    }
    if (!url.pathname.startsWith("/api/v1/")) return route.continue();
    if (request.method() === "OPTIONS") return route.fulfill({ status: 204 });
    if (url.pathname === "/api/v1/auth/me") {
      if (initialRead) {
        initialRead = false;
        discoverySeen.release();
        await discovery.wait;
        return route.fulfill({ status: 401, json: { error: { code: "unauthorized" } } });
      }
      if (signedIn) return route.fulfill({ json: {
        user_id: 71, email, display_name: "Fixture", auth_method: "session",
        capabilities: [], onboarding_completed: true, interface_locale: "en",
      } });
      return route.fulfill({ status: 401, json: { error: { code: "unauthorized" } } });
    }
    if (url.pathname === "/api/v1/auth/login" && request.method() === "POST") {
      const body = request.postDataJSON();
      const refuse = holds.refuseFirst && matches.length === 0;
      const match = body.email === email && body.password === (refuse ? refused : password);
      matches.push(match);
      loginSeen.release();
      if (matches.length === 2) recoverySeen.release();
      await login.wait;
      if (!match || refuse) {
        return route.fulfill({ status: 401, json: { error: { code: "invalid_credentials" } } });
      }
      signedIn = true;
      return route.fulfill({ json: { message: "OK" } });
    }
    return route.fulfill({ json: {} });
  });

  await page.goto("/sign-in?next=%2Faccount", { waitUntil: "domcontentloaded" });
  const user = page.getByLabel("Email", { exact: true });
  const secret = page.getByLabel("Password", { exact: true });
  const submit = page.getByRole("button", { name: /^Sign in$/ });
  async function success(expected: 1 | 2 = 1) {
    // The first refusal has already resolved loginSeen before a deliberate retry.
    await (expected === 2 ? recoverySeen : loginSeen).wait;
    expect(matches).toEqual(Array(expected).fill(true));
    await expect(page).toHaveURL(/\/account$/);
    await expect(page.getByRole("heading", { name: "Your account" })).toBeVisible();
    expect({ nativeSubmits, posts, responses: matches.length }).toEqual({ nativeSubmits: 0, posts: expected, responses: expected });
  }
  return {
    email, password, refused, user, secret, submit, success,
    attempts: () => posts + nativeSubmits,
    scripts, discovery, login, scriptSeen, discoverySeen, loginSeen,
  };
}

test("ordinary document-ready fill submits the displayed pair once", async ({ page }) => {
  const f = await visit(page);
  await f.user.fill(f.email);
  await f.secret.fill(f.password);
  await f.submit.click();
  await f.success();
});

test("delayed hydration has no native target and an early fill waits for ownership", async ({ page }) => {
  const f = await visit(page, { scripts: true });
  try {
    await f.scriptSeen.wait;
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
    expect(await page.locator("form:has(#email), #email, #password").count()).toBe(0);
    await page.keyboard.press("a");
    await page.keyboard.press("Enter");
    expect(f.attempts()).toBe(0);
    // Start the first action with scripts still held, and the second only after hydration.
    const filling = f.user.fill(f.email);
    f.scripts.release();
    await filling;
    await f.secret.fill(f.password);
    await f.submit.click();
    await f.success();
  } finally {
    f.scripts.release();
  }
});

test("keyboard submission survives delayed identity and repeated Enter", async ({ page }) => {
  const f = await visit(page, { discovery: true, login: true });
  try {
    await f.discoverySeen.wait;
    await f.user.click();
    await page.keyboard.type(f.email);
    await page.keyboard.press("Tab");
    await expect(f.secret).toBeFocused();
    await page.keyboard.type(f.password);
    await page.keyboard.press("Enter");
    await f.loginSeen.wait;
    await page.keyboard.press("Enter");
    await f.secret.evaluate((input: HTMLInputElement) => input.form!.requestSubmit());
    await expect(page.getByRole("button", { name: "Signing in…" })).toBeDisabled();
    expect(f.attempts()).toBe(1);
    f.login.release();
    await f.success();
    const stale = page.waitForResponse((response) =>
      new URL(response.url()).pathname === "/api/v1/auth/me" && response.status() === 401);
    f.discovery.release();
    await (await stale).finished();
    await expect(page).toHaveURL(/\/account$/);
    expect(f.attempts()).toBe(1);
  } finally {
    f.login.release();
    f.discovery.release();
  }
});

test("silent browser autofill survives account discovery and preserves focus", async ({ page }) => {
  const f = await visit(page, { discovery: true });
  try {
    await f.discoverySeen.wait;
    await expect(f.user).toHaveAttribute("autocomplete", "email");
    await expect(f.secret).toHaveAttribute("autocomplete", "current-password");
    await f.user.evaluate((input: HTMLInputElement, value) => { input.value = value; }, f.email);
    await f.secret.evaluate((input: HTMLInputElement, value) => { input.value = value; input.focus(); }, f.password);
    f.discovery.release();
    await expect(page.getByRole("link", { name: "Sign in", exact: true }).first()).toBeVisible();
    await expect(f.secret).toBeFocused();
    expect((await f.user.inputValue()) === f.email && (await f.secret.inputValue()) === f.password).toBe(true);
    await page.keyboard.press("Enter");
    await f.success();
  } finally {
    f.discovery.release();
  }
});

test("invalid fields stay local and a refused login can be corrected deliberately", async ({ page }) => {
  const f = await visit(page, { refuseFirst: true });
  await f.submit.click();
  await expect(f.user).toBeFocused();
  await f.user.fill(f.email);
  await f.submit.click();
  await expect(f.secret).toBeFocused();
  expect(f.attempts()).toBe(0);
  await f.secret.fill(f.refused);
  await page.keyboard.press("Enter");
  await f.loginSeen.wait;
  await expect(page.locator("main [role=alert]").first()).toBeVisible();
  expect(f.attempts()).toBe(1);
  await expect(f.submit).toBeEnabled();
  await f.secret.fill(f.password);
  await f.submit.click();
  await f.success(2);
});

test("holding Enter through refusal cannot retry until the key is released", async ({ page }) => {
  const f = await visit(page, { refuseFirst: true });
  await f.discoverySeen.wait;
  await f.user.fill(f.email);
  await f.secret.fill(f.refused);
  await page.keyboard.down("Enter");
  await expect(page.locator("main [role=alert]").first()).toBeVisible();
  await expect(f.secret).toBeFocused();
  // A second keydown without keyup is OS auto-repeat, not a new sign-in.
  await page.keyboard.down("Enter");
  await page.keyboard.up("Enter");
  await expect(f.submit).toBeEnabled();
  expect(f.attempts()).toBe(1);
  await f.secret.fill(f.password);
  await page.keyboard.press("Enter");
  await f.success(2);
});

for (const submit of ["Enter", "button"]) {
  for (const [kind, local] of [
    ["ASCII", (id: string) => id],
    ["plus-tagged", (id: string) => id + "+tag"],
    ["Unicode", (id: string) => "é" + id],
    ["quoted", (id: string) => `"${id}"`],
  ] as const) {
    test(`supported ${kind} identifier by ${submit} survives refusal and recovery`, async ({ page }) => {
      const email = local(randomUUID()) + "@example.invalid";
      const f = await visit(page, { refuseFirst: true }, email);
      await f.user.fill(email);
      const send = async (value: string) => {
        await f.secret.fill(value);
        expect((await f.user.inputValue()) === email && (await f.secret.inputValue()) === value).toBe(true);
        if (submit === "Enter") await f.secret.press("Enter");
        else await f.submit.click();
      };
      await send(f.refused);
      await expect(page.locator("form [role=alert]")).toBeVisible();
      // A local validation alert is not an authentication refusal.
      expect(f.attempts()).toBe(1);
      await expect(f.submit).toBeEnabled();
      await send(f.password);
      await f.success(2);
    });
  }
}

test("only the missing field receives focus for a supported Unicode identifier", async ({ page }) => {
  const f = await visit(page, {}, "é" + randomUUID() + "@example.invalid");
  await f.secret.fill(f.password);
  await f.submit.click();
  await expect(f.user).toBeFocused();
  await f.user.fill(f.email);
  await f.secret.clear();
  await f.submit.click();
  await expect(page.locator("form [role=alert]")).toBeVisible();
  expect(await f.secret.evaluate((input) => input === document.activeElement)).toBe(true);
  expect(f.attempts()).toBe(0);
});
