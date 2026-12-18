import type { AppRouterActionQueue, publicAppRouterInstance } from "next/dist/client/components/app-router-instance";
import type { CDPSession, Page } from "@playwright/test";

type AppRouterInstance = typeof publicAppRouterInstance;

/** Bounded synthetic Workspace navigation observations; never persist event payloads or URLs. */
const events = [
  "confirm_matches", "confirm_mismatch", "delete_request", "delete_200_fake_absent",
  "delete_other", "route_data_request", "route_data_200", "route_data_other",
  "url_list", "url_detail", "url_other", "dialog_visible",
  "dialog_hidden", "detail_visible", "detail_hidden", "console_http_error",
  "console_other", "page_error", "assertion_passed", "assertion_failed",
  "router_push_invoked", "delete_finished", "route_data_finished", "confirm_reenabled",
  "list_rendered",
] as const;
export type WorkspaceEvent = typeof events[number];
const allowed = new Set<WorkspaceEvent>(events);

export class WorkspaceDeletionDiagnostics {
  private readonly start = performance.now();
  private events: Array<{ event: WorkspaceEvent; elapsed_ms: number }> = [];
  private total = 0;
  record(event: WorkspaceEvent) {
    if (!allowed.has(event)) return;
    this.total++;
    if (this.events.length < 100) this.events.push({ event, elapsed_ms: Math.max(0, Math.round(performance.now() - this.start)) });
  }
  snapshot() { return { limit: 100, total: this.total, dropped: this.total - this.events.length, events: this.events.map(e => ({ ...e })) }; }
}

// Leaving the list mid-download can strand later requests to the same Next image
// optimizer process. Require real image readiness, separately from URL success.
export async function expectSharingIllustration(page: Page, alt: string) {
  const image = page.getByRole("img", { name: alt, exact: true });
  await image.scrollIntoViewIfNeeded();
  await image.evaluate(node => (node as HTMLImageElement).decode());
}

// Chrome exposes the hydrated router's closure to Playwright via CDP. Next 15.5
// normally registers this hook at build time through instrumentation-client.
// Use only the unique typed action queue in this test page. Never patch a bundle
// or infer a transition from a request (prefetch can coalesce two pushes).
async function findNavigationQueue(session: CDPSession) {
  const properties = (objectId: string) => session.send("Runtime.getProperties", { objectId, ownProperties: true });
  const { result } = await session.send("Runtime.evaluate", { expression: "window.next?.router?.replace" });
  if (result.type !== "function" || !result.objectId) throw new Error("Missing Next app router");
  const scopes = (await properties(result.objectId)).internalProperties?.find(p => p.name === "[[Scopes]]")?.value;
  if (!scopes?.objectId) throw new Error("Missing Next router scopes");

  const queues: string[] = [];
  for (const { value } of (await properties(scopes.objectId)).result) {
    if (!value?.objectId || !value.description?.startsWith("Closure")) continue;
    for (const { value: candidate } of (await properties(value.objectId)).result) {
      if (!candidate?.objectId || candidate.className !== "Object") continue;
      const fields = (await properties(candidate.objectId)).result;
      if (fields.some(field => field.name === "onRouterTransitionStart")) queues.push(candidate.objectId);
    }
  }
  if (queues.length !== 1) throw new Error("Missing or ambiguous Next transition observer target");
  return queues[0];
}

// Serialized into the isolated browser. Keep only counters, never event data.
function bindNavigation(this: AppRouterActionQueue) {
  const currentRouter = () => (window as Window & { next?: { router?: AppRouterInstance } }).next?.router;
  const router = currentRouter();
  if (!router || typeof router.push !== "function" || typeof this.dispatch !== "function" ||
      typeof this.action !== "function" || !this.state || this.onRouterTransitionStart !== null) {
    throw new Error("Invalid or occupied Next transition hook");
  }
  let pushes = 0, activations = 0, starts = 0, unexpected = 0;
  const original = router.push;
  const push: AppRouterInstance["push"] = function (this: AppRouterInstance, ...args) {
    if (args[0] === "/workspaces") pushes++;
    else unexpected++;
    return Reflect.apply(original, this, args);
  };
  const start: NonNullable<AppRouterActionQueue["onRouterTransitionStart"]> = (href, kind) => {
    if (href === "/workspaces" && kind === "push") starts++;
    else unexpected++;
  };
  // Next announces a transition before forwarding the action. Count actual
  // dispatches even for a saved push reference or a temporarily displaced hook.
  const forward = this.dispatch;
  let dispatches = 0;
  const dispatch: AppRouterActionQueue["dispatch"] = function (this: AppRouterActionQueue, action, setState) {
    if (action.type === "navigate") {
      if (action.navigateType === "push" && action.url.href === location.origin + "/workspaces") dispatches++;
      else unexpected++;
    }
    return Reflect.apply(forward, this, [action, setState]);
  };

  // Independent capture targets. A single event crossing both is one activation.
  const seen = new WeakSet<Event>();
  const click = (event: Event) => {
    if (seen.has(event)) return;
    seen.add(event);
    if (event.composedPath().some(el => el instanceof HTMLAnchorElement && el.pathname === "/workspaces")) activations++;
  };
  const remove = EventTarget.prototype.removeEventListener;
  const active = () => currentRouter() === router && router.push === push &&
    this.onRouterTransitionStart === start && this.dispatch === dispatch;

  // Return a cleanup handle before touching the page, including for partial installs.
  return (operation: "install" | "read" | "dispose") => {
    const failures: string[] = [];
    if (operation === "install") {
      router.push = push;
      this.onRouterTransitionStart = start;
      this.dispatch = dispatch;
      document.addEventListener("click", click, true);
      window.addEventListener("click", click, true);
    }
    if (operation === "dispose") {
      const attempt = (name: string, restore: () => void) => {
        try { restore(); } catch { failures.push(name); }
      };
      // The DOM primitive also removes a listener if a page wrapper throws or silently ignores removal.
      attempt("window removal interrupted", () => window.removeEventListener("click", click, true));
      attempt("window listener", () => remove.call(window, "click", click, true));
      attempt("document listener", () => remove.call(document, "click", click, true));
      attempt("dispatch", () => {
        if (this.dispatch === dispatch) this.dispatch = forward;
        if (this.dispatch !== forward) failures.push(this.dispatch === dispatch ? "dispatch retained" : "foreign dispatch preserved");
      });
      attempt("transition hook", () => {
        if (this.onRouterTransitionStart === start) this.onRouterTransitionStart = null;
        if (this.onRouterTransitionStart !== null) failures.push(this.onRouterTransitionStart === start ? "hook retained" : "foreign hook preserved");
      });
      attempt("push", () => {
        if (router.push === push) router.push = original;
        if (router.push !== original) failures.push(router.push === push ? "push retained" : "foreign push preserved");
      });
    }
    return { active: operation !== "dispose" && active(), pushes, activations, starts, dispatches, unexpected, failures };
  };
}

export async function observeDeletionNavigation(page: Page) {
  const session = await page.context().newCDPSession(page);
  let objectId: string | undefined;
  const read = async (operation: "install" | "read" | "dispose") => {
    const snapshot = await session.send("Runtime.callFunctionOn", {
      objectId, functionDeclaration: "function(operation) { return this(operation); }",
      arguments: [{ value: operation }], returnByValue: true,
    });
    const counts = snapshot.result.value as ReturnType<ReturnType<typeof bindNavigation>> | undefined;
    if (snapshot.exceptionDetails || !counts) {
      throw new Error(operation === "install" ? "Cannot install Workspace navigation observer" : "Workspace observation unavailable");
    }
    return counts;
  };
  const cleanup = async () => {
    const issues: string[] = [];
    try {
      if (objectId) issues.push(...(await read("dispose")).failures);
    } catch { issues.push("restoration unverified"); }
    finally {
      try { await session.detach(); } catch { issues.push("DevTools detach unverified"); }
    }
    if (issues.length) throw new Error("Workspace observer cleanup incomplete: " + issues.join(", "));
  };
  let disposal: Promise<void> | undefined;
  const dispose = () => disposal ??= cleanup();
  try {
    const target = await findNavigationQueue(session);
    const bound = await session.send("Runtime.callFunctionOn", {
      objectId: target, functionDeclaration: bindNavigation.toString(),
    });
    if (bound.exceptionDetails || bound.result.type !== "function" || !bound.result.objectId) {
      throw new Error("Cannot install Workspace navigation observer");
    }
    objectId = bound.result.objectId;
    if (!(await read("install")).active) throw new Error("Inactive Workspace navigation observer");
    return {
      async verify() {
        const { active, pushes, activations, starts, dispatches, unexpected } = await read("read");
        if (!active) throw new Error("Inactive Workspace navigation observer");
        if (activations !== 0) throw new Error("Unintended Workspace fallback activation");
        if (unexpected !== 0) throw new Error("Unexpected router destination or navigation type");
        if (pushes !== 1) throw new Error("Expected one automatic Workspace push, received " + pushes);
        if (starts !== 1) throw new Error("Expected one Next Workspace transition, received " + starts);
        if (dispatches !== 1) throw new Error("Expected one Next Workspace dispatch, received " + dispatches);
        return { pushes, activations, starts, dispatches };
      },
      dispose,
    };
  } catch (primary) {
    try { await dispose(); } catch (failure) {
      throw new AggregateError([primary, failure], String(primary) + " / " + String(failure));
    }
    throw primary;
  }
}
