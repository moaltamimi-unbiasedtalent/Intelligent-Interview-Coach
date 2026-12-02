import { StrictMode, useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const me = vi.fn();
const login = vi.fn();
const logout = vi.fn();
const preferences = vi.fn();
const history = vi.fn();
const active = vi.fn();
const { router } = vi.hoisted(() => ({ router: { replace: vi.fn(), push: vi.fn() } }));
vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return { ...actual, api: {
    auth: { me: (...a: unknown[]) => me(...a), login: (...a: unknown[]) => login(...a),
      logout: (...a: unknown[]) => logout(...a), updatePreferences: (...a: unknown[]) => preferences(...a) },
    history: { list: (...a: unknown[]) => history(...a) },
    interviews: { listActive: (...a: unknown[]) => active(...a) },
  } };
});
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/history", useSearchParams: () => new URLSearchParams("next=/history") }));

import { AuthProvider, useAuth } from "@/components/auth/AuthProvider";
import { AccountMenu } from "@/components/auth/AccountMenu";
import { HistoryClient } from "@/components/interview/HistoryClient";
import { SignInForm } from "@/components/auth/SignInForm";
import { ApiError } from "@/lib/api/errors";
import { DEFAULT_RETRY_POLICY } from "@/lib/api/retry";
import type { AccountResponse } from "@/lib/api/types";

const person = (id: number): AccountResponse => ({ user_id: id, display_name: `Synthetic owner ${id}`, email: `owner-${id}@example.invalid`,
  platform_role: "user", tier: "basic", status: "active", email_verified: true, providers: ["password"], auth_method: "session",
  capabilities: [], admin_permissions: [], response_detail: "brief", interface_locale: "en", conversation_language: "en",
  coaching_style: "balanced", career_geography: "DE", target_role: "Synthetic role", onboarding_completed: true, onboarding_step: 5 });
const failure = (status = 503) => new ApiError({ kind: status === 401 ? "unauthenticated" : "server", status,
  code: "synthetic", message: "Synthetic identity failure" });
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
let control: ReturnType<typeof useAuth>;
function Observer() {
  control = useAuth();
  return <output data-testid="identity">{JSON.stringify({ status: control.status, account: control.account })}</output>;
}
function state() { return JSON.parse(screen.getByTestId("identity").textContent!) as { status: string; account: AccountResponse | null }; }
function expectOwner(account: AccountResponse | null, status = "authenticated") { expect(state()).toEqual({ status, account }); }
async function mountedOwner() {
  const rendered = render(<AuthProvider><Observer /></AuthProvider>);
  await waitFor(() => expectOwner(person(1)));
  expect(me).toHaveBeenCalledTimes(1);
  return rendered;
}
function Journey() {
  const [page, setPage] = useState("history");
  return <>
    <button onClick={() => setPage("signin")}>Go to sign-in</button>
    <button onClick={() => setPage("history")}>Back to History</button>
    {page === "history" ? <HistoryClient /> : <SignInForm />}
  </>;
}

beforeEach(() => {
  me.mockReset().mockResolvedValue(person(1));
  login.mockReset().mockResolvedValue({ message: "Synthetic sign-in complete." });
  logout.mockReset().mockResolvedValue({ message: "Synthetic sign-out complete." });
  preferences.mockReset().mockResolvedValue({ ...person(1), response_detail: "detailed" });
  history.mockReset().mockResolvedValue({ interviews: [{ id: 2, target_role: "Current owner report" }] });
  active.mockReset().mockResolvedValue({ sessions: [] });
  vi.clearAllMocks();
});

describe("authentication generation ordering", () => {
  it("keeps a newer real sign-in after a delayed History retry succeeds", async () => {
    const old = deferred<AccountResponse>();
    me.mockRejectedValueOnce(failure()).mockReturnValueOnce(old.promise).mockResolvedValueOnce(person(2));
    render(<AuthProvider><Observer /><Journey /></AuthProvider>);
    fireEvent.click(await screen.findByRole("button", { name: /try again/i }));
    expect(me).toHaveBeenCalledTimes(2);
    await userEvent.click(screen.getByRole("button", { name: "Go to sign-in" }));
    await userEvent.type(screen.getByLabelText("Email"), "owner-2@example.invalid");
    await userEvent.type(screen.getByLabelText("Password"), "Synthetic-password-only-42!");
    await userEvent.click(screen.getByRole("button", { name: /^Sign in$/ }));
    await waitFor(() => expectOwner(person(2)));
    expect(router.replace).toHaveBeenCalledWith("/history");
    await userEvent.click(screen.getByRole("button", { name: "Back to History" }));
    await screen.findByRole("link", { name: "Current owner report" });
    await act(async () => old.resolve(person(1)));
    expectOwner(person(2));
    expect(login).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(3);
    expect(history).toHaveBeenCalledTimes(1); expect(active).toHaveBeenCalledTimes(1);
  });

  it.each([401, 503])("refuses an older failure (%s) after account adoption", async (status) => {
    await mountedOwner();
    const old = deferred<AccountResponse>(); me.mockReturnValueOnce(old.promise);
    let pending!: Promise<void>;
    act(() => { pending = control.refresh(); });
    act(() => control.applyAccount(person(2)));
    expectOwner(person(2));
    await act(async () => { old.reject(failure(status)); await pending; });
    expectOwner(person(2)); expect(me).toHaveBeenCalledTimes(2);
  });

  it("preserves the positive control: an account write invalidates an older success", async () => {
    await mountedOwner();
    const old = deferred<AccountResponse>(); me.mockReturnValueOnce(old.promise);
    let pending!: Promise<void>; act(() => { pending = control.refresh(); });
    act(() => control.applyAccount(person(2)));
    await act(async () => { old.resolve(person(1)); await pending; });
    expectOwner(person(2)); expect(me).toHaveBeenCalledTimes(2);
  });

  it.each(["success", "401", "503"])("keeps refresh B when older refresh A later returns %s", async (outcome) => {
    await mountedOwner();
    const a = deferred<AccountResponse>(); const b = deferred<AccountResponse>();
    me.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise);
    let first!: Promise<void>; let second!: Promise<void>;
    act(() => { first = control.refresh(); second = control.refresh(); });
    await act(async () => { b.resolve(person(2)); await second; });
    expectOwner(person(2));
    await act(async () => { if (outcome === "success") a.resolve(person(3)); else a.reject(failure(Number(outcome))); await first; });
    expectOwner(person(2)); expect(me).toHaveBeenCalledTimes(3);
  });

  it.each([401, 503])("retains the latest failure (%s) even when an older read later succeeds", async (status) => {
    await mountedOwner();
    const a = deferred<AccountResponse>(); const b = deferred<AccountResponse>();
    me.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise);
    let first!: Promise<void>; let second!: Promise<void>;
    act(() => { first = control.refresh(); second = control.refresh(); });
    await act(async () => { b.reject(failure(status)); await second; });
    expectOwner(null, status === 401 ? "unauthenticated" : "unknown");
    await act(async () => { a.resolve(person(3)); await first; });
    expectOwner(null, status === 401 ? "unauthenticated" : "unknown");
    expect(me).toHaveBeenCalledTimes(3);
  });

  it.each([401, 503])("a current failed refresh (%s) still resolves void with the correct state", async (status) => {
    await mountedOwner(); me.mockRejectedValueOnce(failure(status));
    let result: unknown;
    await act(async () => { result = await control.refresh(); });
    expect(result).toBeUndefined(); expectOwner(null, status === 401 ? "unauthenticated" : "unknown");
    expect(me).toHaveBeenCalledTimes(2); expect(login).not.toHaveBeenCalled();
  });
});

describe("logout and lifecycle ordering", () => {
  it.each(["success", "401", "503"])("invalidates a pre-logout refresh before logout finishes (%s)", async (outcome) => {
    await mountedOwner(); const old = deferred<AccountResponse>(); const stop = deferred<unknown>();
    me.mockReturnValueOnce(old.promise); logout.mockReturnValueOnce(stop.promise);
    let read!: Promise<void>; let leaving!: Promise<void>;
    act(() => { read = control.refresh(); leaving = control.signOut(); });
    expectOwner(null, "unauthenticated");
    await act(async () => { if (outcome === "success") old.resolve(person(1)); else old.reject(failure(Number(outcome))); await read; });
    expectOwner(null, "unauthenticated");
    await act(async () => { stop.resolve({}); await leaving; });
    expectOwner(null, "unauthenticated");
    expect(logout).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(2);
  });

  it("an older logout completion cannot erase a subsequently adopted account", async () => {
    await mountedOwner(); const stop = deferred<unknown>(); logout.mockReturnValueOnce(stop.promise);
    let leaving!: Promise<void>; act(() => { leaving = control.signOut(); });
    act(() => control.applyAccount(person(2)));
    await act(async () => { stop.resolve({}); await leaving; });
    expectOwner(person(2)); expect(logout).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(1);
  });

  it("logout failure remains locally signed out and performs no automatic refresh", async () => {
    await mountedOwner(); logout.mockRejectedValueOnce(failure());
    await act(async () => { await control.signOut(); });
    expectOwner(null, "unauthenticated"); expect(logout).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(1);
  });

  it("permits a newer explicit refresh after completed logout", async () => {
    await mountedOwner(); await act(async () => { await control.signOut(); });
    me.mockResolvedValueOnce(person(2));
    await act(async () => { await control.refresh(); });
    expectOwner(person(2)); expect(logout).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(2);
  });

  it("preserves AccountMenu sign-out navigation", async () => {
    render(<AuthProvider><Observer /><AccountMenu /></AuthProvider>);
    await userEvent.click(await screen.findByRole("button", { name: "Your account" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Sign out" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/sign-in"));
    expectOwner(null, "unauthenticated"); expect(logout).toHaveBeenCalledTimes(1);
  });

  it("invalidates the first effect's pending read during StrictMode cleanup", async () => {
    const old = deferred<AccountResponse>(); me.mockReturnValueOnce(old.promise).mockResolvedValueOnce(person(2));
    render(<StrictMode><AuthProvider><Observer /></AuthProvider></StrictMode>);
    await waitFor(() => expectOwner(person(2)));
    await act(async () => old.resolve(person(1)));
    expectOwner(person(2)); expect(me).toHaveBeenCalledTimes(2);
  });
});

describe("existing preference adoption and operation counts", () => {
  it("keeps a current preference save and its optimistic value ahead of an older read", async () => {
    await mountedOwner(); const old = deferred<AccountResponse>(); const save = deferred<AccountResponse>();
    me.mockReturnValueOnce(old.promise); preferences.mockReturnValueOnce(save.promise);
    let read!: Promise<void>; let writing!: Promise<void>;
    act(() => { read = control.refresh(); writing = control.setResponseDetail("detailed"); });
    expectOwner({ ...person(1), response_detail: "detailed" });
    await act(async () => { old.resolve(person(1)); await read; });
    expectOwner({ ...person(1), response_detail: "detailed" });
    await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await writing; });
    expectOwner({ ...person(1), response_detail: "detailed" });
    expect(preferences).toHaveBeenCalledTimes(1);
    expect(preferences).toHaveBeenCalledWith({ response_detail: "detailed" }); expect(me).toHaveBeenCalledTimes(2);
  });

  it.each(["success", "failure"])("a stale preference result (%s) cannot restore an older account or request another refresh", async (outcome) => {
    await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let writing!: Promise<void>; act(() => { writing = control.setResponseDetail("detailed"); });
    act(() => control.applyAccount(person(2)));
    await act(async () => { if (outcome === "success") save.resolve(person(1)); else save.reject(failure()); await writing; });
    expectOwner(person(2)); expect(preferences).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(1);
  });

  it("a current preference failure retains its existing single refresh fallback", async () => {
    await mountedOwner(); preferences.mockRejectedValueOnce(failure()); me.mockResolvedValueOnce(person(1));
    await act(async () => { await control.setResponseDetail("detailed"); });
    expectOwner(person(1)); expect(preferences).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(2);
  });

  it("unmount invalidates a failed preference save without starting its fallback read", async () => {
    const { unmount } = await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let writing!: Promise<void>; act(() => { writing = control.setResponseDetail("detailed"); });
    unmount();
    await act(async () => { save.reject(failure()); await writing; });
    expect(preferences).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(1);
  });

  it("preserves the bounded safe-GET transport policy", () => {
    expect(DEFAULT_RETRY_POLICY).toEqual({ maxRetries: 2, baseDelayMs: 300, maxDelayMs: 4000 });
  });
});

describe("owner-bound preference reconciliation", () => {
  it.each(["read_before_save", "save_before_read"])("P2: preserves optimism and the confirmed value across a pre-write snapshot (%s)", async (order) => {
    await mountedOwner();
    const save = deferred<AccountResponse>(); const read = deferred<AccountResponse>();
    preferences.mockReturnValueOnce(save.promise); me.mockReturnValueOnce(read.promise);
    let saving!: Promise<void>; let reading!: Promise<void>;
    act(() => { saving = control.setResponseDetail("detailed"); });
    expectOwner({ ...person(1), response_detail: "detailed" });
    act(() => { reading = control.refresh(); });
    if (order === "read_before_save") {
      await act(async () => { read.resolve(person(1)); await reading; });
      expectOwner({ ...person(1), response_detail: "detailed" });
      await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
    } else {
      await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
      expectOwner({ ...person(1), response_detail: "detailed" });
      await act(async () => { read.resolve(person(1)); await reading; });
    }
    expectOwner({ ...person(1), response_detail: "detailed" });
    expect(preferences).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(2);
  });

  it.each(["read_before_save", "save_before_read"])("merges only the preference into fresh same-owner metadata (%s)", async (order) => {
    await mountedOwner(); const save = deferred<AccountResponse>(); const read = deferred<AccountResponse>();
    preferences.mockReturnValueOnce(save.promise); me.mockReturnValueOnce(read.promise);
    const latest = { ...person(1), display_name: "Updated synthetic name", email: "updated@example.invalid" };
    let saving!: Promise<void>; let reading!: Promise<void>;
    act(() => { saving = control.setResponseDetail("detailed"); reading = control.refresh(); });
    if (order === "read_before_save") {
      await act(async () => { read.resolve(latest); await reading; });
      await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
    } else {
      await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
      await act(async () => { read.resolve(latest); await reading; });
    }
    expectOwner({ ...latest, response_detail: "detailed" });
    expect(preferences).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(2);
  });

  it("a refresh begun after acknowledgement can observe later server-side preference changes", async () => {
    await mountedOwner();
    await act(async () => { await control.setResponseDetail("detailed"); });
    expectOwner({ ...person(1), response_detail: "detailed" });
    await act(async () => { await control.refresh(); });
    expectOwner(person(1)); expect(me).toHaveBeenCalledTimes(2); expect(preferences).toHaveBeenCalledTimes(1);
  });

  it("a failed save reconciles once and invalidates its overlapping pre-failure snapshot", async () => {
    await mountedOwner(); const save = deferred<AccountResponse>(); const old = deferred<AccountResponse>();
    preferences.mockReturnValueOnce(save.promise); me.mockReturnValueOnce(old.promise).mockResolvedValueOnce(person(1));
    let saving!: Promise<void>; let reading!: Promise<void>;
    act(() => { saving = control.setResponseDetail("detailed"); reading = control.refresh(); });
    await act(async () => { save.reject(failure()); await saving; });
    expectOwner(person(1));
    await act(async () => { old.resolve({ ...person(1), response_detail: "detailed" }); await reading; });
    expectOwner(person(1)); expect(me).toHaveBeenCalledTimes(3); expect(preferences).toHaveBeenCalledTimes(1);
  });

  it("a failure's pending reconciliation cannot replace a subsequently adopted identity", async () => {
    await mountedOwner(); const save = deferred<AccountResponse>(); const reconcile = deferred<AccountResponse>();
    preferences.mockReturnValueOnce(save.promise); me.mockReturnValueOnce(reconcile.promise);
    let saving!: Promise<void>; act(() => { saving = control.setResponseDetail("detailed"); });
    await act(async () => { save.reject(failure()); await Promise.resolve(); });
    expect(me).toHaveBeenCalledTimes(2);
    act(() => control.applyAccount(person(2)));
    await act(async () => { reconcile.resolve(person(1)); await saving; });
    expectOwner(person(2)); expect(me).toHaveBeenCalledTimes(2);
  });

  it.each(["success", "failure"])("a preference result (%s) cannot cross an identity established by a newer refresh", async (outcome) => {
    await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let saving!: Promise<void>; act(() => { saving = control.setResponseDetail("detailed"); });
    me.mockResolvedValueOnce({ ...person(2), response_detail: "detailed" });
    await act(async () => { await control.refresh(); });
    await act(async () => { if (outcome === "success") save.resolve({ ...person(1), response_detail: "detailed" }); else save.reject(failure()); await saving; });
    expectOwner({ ...person(2), response_detail: "detailed" });
    expect(me).toHaveBeenCalledTimes(2); expect(preferences).toHaveBeenCalledTimes(1);
  });

  it.each([401, 503])("a confirmed save cannot resurrect identity after a current refresh failure (%s)", async (status) => {
    await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let saving!: Promise<void>; act(() => { saving = control.setResponseDetail("detailed"); });
    me.mockRejectedValueOnce(failure(status));
    await act(async () => { await control.refresh(); });
    await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
    expectOwner(null, status === 401 ? "unauthenticated" : "unknown"); expect(me).toHaveBeenCalledTimes(2);
  });

  it.each(["success", "failure"])("a pending preference result (%s) cannot undo logout", async (outcome) => {
    await mountedOwner(); const save = deferred<AccountResponse>(); const stop = deferred<unknown>();
    preferences.mockReturnValueOnce(save.promise); logout.mockReturnValueOnce(stop.promise);
    let saving!: Promise<void>; let leaving!: Promise<void>;
    act(() => { saving = control.setResponseDetail("detailed"); leaving = control.signOut(); });
    expectOwner(null, "unauthenticated");
    await act(async () => { if (outcome === "success") save.resolve({ ...person(1), response_detail: "detailed" }); else save.reject(failure()); await saving; });
    expectOwner(null, "unauthenticated");
    await act(async () => { stop.resolve({}); await leaving; });
    expectOwner(null, "unauthenticated"); expect(me).toHaveBeenCalledTimes(1); expect(logout).toHaveBeenCalledTimes(1);
  });

  it("a pre-logout write cannot modify the same numeric user in a newer sign-in lifecycle", async () => {
    await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let saving!: Promise<void>; act(() => { saving = control.setResponseDetail("detailed"); });
    await act(async () => { await control.signOut(); });
    const latest = { ...person(1), display_name: "New sign-in lifecycle" };
    act(() => control.applyAccount(latest));
    await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
    expectOwner(latest); expect(me).toHaveBeenCalledTimes(1);
  });

  it("explicit account adoption supersedes a pending preference even for the same numeric owner", async () => {
    await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let saving!: Promise<void>; act(() => { saving = control.setResponseDetail("detailed"); });
    const latest = { ...person(1), display_name: "Authoritative adopted account" };
    act(() => control.applyAccount(latest));
    await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
    expectOwner(latest); expect(me).toHaveBeenCalledTimes(1);
  });

  it("an acknowledged write after unmount cannot affect a remounted provider", async () => {
    const { unmount } = await mountedOwner(); const save = deferred<AccountResponse>(); preferences.mockReturnValueOnce(save.promise);
    let saving!: Promise<void>; act(() => { saving = control.setResponseDetail("detailed"); });
    unmount(); me.mockResolvedValueOnce(person(2));
    render(<AuthProvider><Observer /></AuthProvider>); await waitFor(() => expectOwner(person(2)));
    await act(async () => { save.resolve({ ...person(1), response_detail: "detailed" }); await saving; });
    expectOwner(person(2)); expect(me).toHaveBeenCalledTimes(2); expect(preferences).toHaveBeenCalledTimes(1);
  });

  it("refuses a different-owner preference acknowledgement and uses the existing reconciliation read", async () => {
    await mountedOwner(); preferences.mockResolvedValueOnce({ ...person(2), response_detail: "detailed" });
    await act(async () => { await control.setResponseDetail("detailed"); });
    expectOwner(person(1)); expect(me).toHaveBeenCalledTimes(2); expect(preferences).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["older_first", "success"], ["older_first", "failure"],
    ["newer_first", "success"], ["newer_first", "failure"],
  ])("an older acknowledgement cannot replace the latest selected preference (%s, %s)", async (order, outcome) => {
    await mountedOwner(); const a = deferred<AccountResponse>(); const b = deferred<AccountResponse>();
    preferences.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise);
    let first!: Promise<void>; let second!: Promise<void>;
    act(() => { first = control.setResponseDetail("detailed"); second = control.setResponseDetail("brief"); });
    expectOwner(person(1));
    const older = async () => { if (outcome === "success") a.resolve({ ...person(1), response_detail: "detailed" }); else a.reject(failure()); await first; };
    const newer = async () => { b.resolve(person(1)); await second; };
    if (order === "older_first") { await act(older); expectOwner(person(1)); await act(newer); }
    else { await act(newer); expectOwner(person(1)); await act(older); }
    expectOwner(person(1)); expect(preferences).toHaveBeenCalledTimes(2); expect(me).toHaveBeenCalledTimes(1);
  });

  it("an older successful save cannot overwrite the latest failed save's reconciled server state", async () => {
    await mountedOwner(); const a = deferred<AccountResponse>(); const b = deferred<AccountResponse>();
    preferences.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise);
    let first!: Promise<void>; let second!: Promise<void>;
    act(() => { first = control.setResponseDetail("detailed"); second = control.setResponseDetail("brief"); });
    await act(async () => { b.reject(failure()); await second; });
    await act(async () => { a.resolve({ ...person(1), response_detail: "detailed" }); await first; });
    expectOwner(person(1)); expect(preferences).toHaveBeenCalledTimes(2); expect(me).toHaveBeenCalledTimes(2);
  });

  it("does not send a preference write without a resolved identity", async () => {
    await mountedOwner(); await act(async () => { await control.signOut(); });
    await act(async () => { await control.setResponseDetail("detailed"); });
    expectOwner(null,"unauthenticated"); expect(preferences).not.toHaveBeenCalled(); expect(me).toHaveBeenCalledTimes(1);
  });

  it("uses the server-confirmed preference value rather than permanently pinning the optimistic choice", async () => {
    await mountedOwner(); preferences.mockResolvedValueOnce(person(1));
    await act(async () => { await control.setResponseDetail("detailed"); });
    expectOwner(person(1)); expect(preferences).toHaveBeenCalledTimes(1); expect(me).toHaveBeenCalledTimes(1);
  });
});
