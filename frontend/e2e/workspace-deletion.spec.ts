import { expect, test } from "@playwright/test";

import { expectSharingIllustration, observeDeletionNavigation } from "./fixtures/workspaceDeletionDiagnostics";
import { T } from "./fixtures/journey06b";
import { freshWs, installWorkspaceMock } from "./fixtures/journey06bMocks";

function latch() {
  let release!: () => void;
  const wait = new Promise<void>(resolve => { release = resolve; });
  return { wait, release };
}

const detail = "/api/v1/workspaces/7";
const t = (key: string) => T("es", key);
function owner() {
  const f = freshWs();
  f.ws = { id: 7, name: "Team Alpha", owner: "A", status: "active" };
  f.members = [{ who: "A", role: "workspace_owner" }];
  return f;
}

for (const mode of ["prefetch", "fresh"] as const) {
  test("Workspace deletion with a held " + mode + " list response and late share refresh", async ({ page }) => {
    const f = owner();
    const events: string[] = [];
    const list = latch(), held = latch(), late = latch(), refresh = latch();
    let primary: unknown;
    let navigation: Awaited<ReturnType<typeof observeDeletionNavigation>> | undefined;
    let posts = 0, successes = 0, flights = 0, errors = 0;
    page.on("pageerror", () => errors++);
    page.on("request", r => {
      if (new URL(r.url()).pathname === detail + "/delete" && r.method() === "POST") {
        posts++;
        events.push("post");
      }
      if (new URL(r.url()).pathname === "/workspaces" && r.headers().rsc === "1") {
        flights++;
        events.push("flight");
      }
    });
    page.on("response", r => {
      if (new URL(r.url()).pathname === detail + "/delete" && r.status() === 200) {
        successes++;
        events.push("deleted");
      }
    });
    if (mode === "fresh") {
      // Model a link outside the prefetch viewport. Leave requests, router and navigation untouched.
      await page.addInitScript(() => {
        const observe = IntersectionObserver.prototype.observe;
        IntersectionObserver.prototype.observe = function (element) {
          if (element instanceof HTMLAnchorElement && element.pathname === "/workspaces") return;
          observe.call(this, element);
        };
      });
    }
    await installWorkspaceMock(page, f, "es");
    const deleting = latch(), finishDelete = latch();
    await page.route(url => url.pathname === detail + "/delete", async route => {
      deleting.release();
      await finishDelete.wait;
      await route.fallback();
    });
    await page.route(url => url.pathname === "/workspaces", async route => {
      if (route.request().headers().rsc !== "1") return route.continue();
      const response = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 8500 });
      expect(response.status()).toBe(200);
      events.push("held");
      held.release();
      await list.wait;
      await route.fulfill({ response });
    });
    try {
      const initial = page.waitForResponse(r => new URL(r.url()).pathname === detail && r.status() === 200);
      await page.goto("/workspaces/7");
      // Reuse only the in-memory synthetic owner fixture, never log the body.
      const prior = await (await initial).body();
      await page.route(url => url.pathname === detail, async route => {
        refresh.release();
        await late.wait;
        await route.fulfill({ status: 200, contentType: "application/json", body: prior });
      }, { times: 1 });
      await page.getByLabel(t("wsMgmt.shareItem"), { exact: true }).selectOption("5");
      await page.getByRole("checkbox", { name: t("wsMgmt.shareConsent") }).check();
      await page.getByRole("button", { name: t("wsMgmt.shareAction") }).click();
      await refresh.wait;
      if (mode === "prefetch") await held.wait;
      const opener = page.getByRole("button", { name: t("wsMgmt.deleteAction") });
      await opener.click();
      const dialog = page.getByRole("alertdialog");
      const input = dialog.getByLabel(t("wsMgmt.confirmNameLabel"));
      const confirm = dialog.getByRole("button", { name: t("wsMgmt.deleteConfirm") });
      const original = await confirm.elementHandle();
      await input.fill("wrong");
      await confirm.click();
      await expect(dialog.getByRole("alert")).toHaveText(t("wsMgmt.errValidation"));
      expect(posts).toBe(0);
      await input.fill("Team Alpha");
      navigation = await observeDeletionNavigation(page);
      const success = page.waitForResponse(r => new URL(r.url()).pathname === detail + "/delete" && r.status() === 200);
      await confirm.press("Enter");
      // Repeat while the dialog owns focus. After success, Enter activates the list link.
      await deleting.wait;
      await expect(dialog.locator('button[aria-busy="true"]')).toBeDisabled();
      expect(await dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
      await page.keyboard.press("Enter");
      expect(posts).toBe(1);
      expect(successes).toBe(0);
      finishDelete.release();
      await success;
      // A blocked push may never issue a fresh flight. Check at retirement first.
      await expect(page.getByText(t("wsMgmt.deletedNotice"), { exact: true })).toBeVisible();
      await navigation.verify();
      await held.wait;
      expect(events).toEqual(mode === "prefetch" ? ["flight", "held", "post", "deleted"] : ["post", "deleted", "flight", "held"]);
      const retired = async () => {
        await expect(page.getByText(t("wsMgmt.deletedNotice"), { exact: true })).toBeVisible();
        await expect(page.getByRole("link", { name: t("wsMgmt.backToList"), exact: true })).toHaveAttribute("href", "/workspaces");
        await expect(dialog).toHaveCount(0);
        await expect(opener).toHaveCount(0);
        await expect(page.getByRole("heading", { name: "Team Alpha" })).toHaveCount(0);
        expect(await original.evaluate(button => button.isConnected)).toBe(false);
      };
      await retired();
      const delivered = page.waitForResponse(r => new URL(r.url()).pathname === detail && r.status() === 200);
      late.release();
      expect(await (await delivered).finished()).toBeNull();
      // Cross the render boundary after delivering the stale response, without sleeping.
      await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      await retired();
      expect(f.calls.filter(call => call === "GET /workspaces/7/transfer")).toHaveLength(1);
      expect(f.ws).toBeNull();
      expect(flights).toBe(1);
      const fallback = page.getByRole("link", { name: t("wsMgmt.backToList"), exact: true });
      const heldFocus = await fallback.evaluate(el => el === document.activeElement ? "link" :
        document.activeElement === document.body ? "body" : "other");
      console.log("proof " + JSON.stringify({ mode, heldFocus, posts, successes }));
      expect(heldFocus).toBe("link");
      const counts = await navigation.verify();
      // Recheck after the asynchronous focus and transition observations, immediately before release.
      expect(flights).toBe(1);
      console.log("navigation " + JSON.stringify({ mode, ...counts, flights }));
      events.push("release");
      list.release();
      await expect(page).toHaveURL(/\/workspaces$/);
      await expect(page.getByText(t("workspaces.emptyWorkspaces"))).toBeVisible();
      events.push("list_rendered");
      await navigation.verify();
      await navigation.dispose();
      await expectSharingIllustration(page, t("workspaces.sharingIllustrationAlt"));
      await expect(fallback).toHaveCount(0);
      const field = page.getByLabel(t("workspaces.namePlaceholder"));
      await field.fill("Draft");
      await expect(field).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(page.getByRole("button", { name: t("workspaces.create"), exact: true })).toBeFocused();
      await page.keyboard.press("Shift+Tab");
      await expect(field).toBeFocused();
      await page.goBack();
      await expect(page).toHaveURL(/\/workspaces\/7$/);
      await expect(page.getByText(t("wsMgmt.errNotFound"))).toBeVisible();
      await expect(opener).toHaveCount(0);
      expect(posts).toBe(1);
      expect(successes).toBe(1);
      expect(errors).toBe(0);
    } catch (error) {
      primary = error;
      throw error;
    } finally {
      finishDelete.release();
      late.release();
      list.release();
      console.log("ordering " + JSON.stringify({ mode, events: events.slice(0, 12), posts, successes, errors }));
      try { await navigation?.dispose(); } catch (cleanup) {
        if (primary === undefined) throw cleanup;
        if (cleanup !== primary) throw new AggregateError([primary, cleanup], String(primary) + " / " + String(cleanup));
      }
    }
  });
}

test("Workspace deletion busy focus and immediate keyboard recovery after a rejection", async ({ page }) => {
  const f = owner();
  await installWorkspaceMock(page, f, "es");
  const pending = latch(), reply = latch();
  let posts = 0;
  await page.route(url => url.pathname === detail + "/delete", async route => {
    posts++;
    pending.release();
    await reply.wait;
    await route.fulfill({ status: 409, json: { error: { code: "conflict", message: "conflict" } } });
  });
  await page.goto("/workspaces/7");
  const opener = page.getByRole("button", { name: t("wsMgmt.deleteAction") });
  await opener.click();
  const dialog = page.getByRole("alertdialog");
  const cancel = dialog.getByRole("button", { name: t("common.cancel") });
  const input = dialog.getByLabel(t("wsMgmt.confirmNameLabel"));
  const confirm = dialog.getByRole("button", { name: t("wsMgmt.deleteConfirm") });
  await expect(cancel).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(input).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(confirm).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(input).toBeFocused();
  await input.fill("Team Alpha");
  try {
    await confirm.dblclick();
    await pending.wait;
    await expect(dialog.locator('button[aria-busy="true"]')).toBeDisabled();
    await expect(cancel).toBeDisabled();
    for (const key of ["Tab", "Shift+Tab", "Enter", "Escape"]) {
      expect(await dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
      await page.keyboard.press(key);
    }
    await expect(dialog).toBeVisible();
    expect(posts).toBe(1);
  } finally { reply.release(); }
  await expect(dialog.getByRole("alert")).toHaveText(t("wsMgmt.errConflict"));
  await expect(input).toHaveValue("Team Alpha");
  await expect(confirm).toBeEnabled();
  expect(await dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
  await opener.click();
  await expect(input).toHaveValue("");
  await expect(cancel).toBeFocused();
  await cancel.click();
  expect(posts).toBe(1);
});

for (const choice of ["first", "second", "arrow"] as const) {
  test("Ownership Transfer keyboard wrap: " + choice, async ({ page }) => {
    const f = owner();
    f.members.push({ who: "B", role: "workspace_member" });
    await installWorkspaceMock(page, f, "es");
    let writes = 0;
    page.on("request", r => {
      if (new URL(r.url()).pathname.startsWith("/api/") && !["GET", "HEAD", "OPTIONS"].includes(r.method())) writes++;
    });
    await page.route(url => url.pathname === detail + "/transfer" && !url.search, route =>
      route.request().method() === "GET" ? route.fulfill({ json: { transfer: null } }) : route.fallback());
    await page.goto("/workspaces/7");
    const opener = page.getByRole("button", { name: t("wsMgmt.transferAction") + ":" });
    await opener.click();
    const modal = page.getByTestId("transfer-propose");
    const radios = modal.getByRole("radio");
    const submit = modal.getByRole("button", { name: t("wsTransfer.sendProposal") });
    const cancel = modal.getByRole("button", { name: t("common.cancel") });
    await expect(cancel).toBeFocused();
    await expect(radios.first()).toBeChecked();
    if (choice === "second") await radios.nth(1).check();
    else {
      await page.keyboard.press("Shift+Tab"); // password
      await page.keyboard.press("Shift+Tab"); // name
      await page.keyboard.press("Shift+Tab"); // selected radio
      await expect(radios.first()).toBeFocused();
      if (choice === "arrow") await page.keyboard.press("ArrowDown");
    }
    const selected = radios.nth(choice === "first" ? 0 : 1);
    await expect(selected).toBeChecked();
    await expect(selected).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    const reverse = await submit.evaluate(el => el === document.activeElement) ? "submit" :
      await cancel.evaluate(el => el === document.activeElement) ? "cancel" : "other";
    await expect(selected).toBeChecked();
    // Check the forward boundary independently even if the reverse target was wrong.
    if (reverse !== "submit") await submit.focus();
    await page.keyboard.press("Tab");
    const forward = await selected.evaluate(el => el === document.activeElement ? "selected" :
      document.activeElement?.matches('input[type="radio"]') ? "unselected" : "other");
    await expect(selected).toBeChecked();
    await page.keyboard.press("Escape");
    await expect(opener).toBeFocused();
    console.log("proof " + JSON.stringify({ choice, reverse, forward, writes }));
    expect(writes).toBe(0);
    expect([reverse, forward]).toEqual(["submit", "selected"]);
  });
}
