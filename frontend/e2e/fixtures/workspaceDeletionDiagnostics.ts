import type { Page } from "@playwright/test";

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
