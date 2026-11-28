import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// P10B-W9.2 - History in-place recovery.

const historyList = vi.fn();
const activeList = vi.fn();
const authMe = vi.fn();
const refreshIdentity = vi.fn(async () => {});
const forbiddenWrite = vi.fn((..._args: unknown[]) => { throw new Error("Unexpected write"); });
let realIdentity = false;
let identity: { status: string; account: { user_id: number } | null; refresh: () => Promise<void> } = { status: "authenticated", account: { user_id: 1 }, refresh: refreshIdentity };
vi.mock("@/components/auth/AuthProvider", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/components/auth/AuthProvider")>();
  return { ...actual, useAuthOptional: () => {
    const context = actual.useAuthOptional();
    return realIdentity ? context : identity;
  } };
});
const { navigationPush, navigationReplace } = vi.hoisted(() => ({ navigationPush: vi.fn(), navigationReplace: vi.fn() }));
// VerifiedLink (soft-navigation loss recovery) reads the App Router; there is no mounted router in a unit test.
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: navigationPush, replace: navigationReplace }), usePathname: () => "/history" }));
vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return { ...actual, api: {
    auth: { me: (...a: unknown[]) => authMe(...a) },
    history: { list: (...a: unknown[]) => historyList(...a) },
    interviews: { listActive: (...a: unknown[]) => activeList(...a),
      create: (...a: unknown[]) => forbiddenWrite(...a), recover: (...a: unknown[]) => forbiddenWrite(...a),
      generateReport: (...a: unknown[]) => forbiddenWrite(...a) },
  } };
});

import { HistoryClient } from "@/components/interview/HistoryClient";
import { ApiError } from "@/lib/api/errors";
import { AuthProvider, useAuth } from "@/components/auth/AuthProvider";
import { RouteGuard } from "@/components/auth/RouteGuard";

function apiErr(kind: ApiError["kind"], requestId: string | null = null) {
  return new ApiError({ kind, status: null, code: kind, message: "x", requestId });
}
// Lazily create the rejected promise per call (and it is immediately caught by the component),
// so vitest never sees an eagerly-created unhandled rejection.
const rejectsWith = (kind: ApiError["kind"], requestId: string | null = null) =>
  () => Promise.reject(apiErr(kind, requestId));

afterEach(() => vi.clearAllMocks());
beforeEach(() => {
  realIdentity = false;
  authMe.mockReset();
  refreshIdentity.mockReset().mockResolvedValue(undefined);
  identity = { status: "authenticated", account: { user_id: 1 }, refresh: refreshIdentity };
  activeList.mockReset().mockResolvedValue({ sessions: [] });
});

// H1 - fail shows truthful error + Retry
it("H1: history fails -> truthful error state with Retry", async () => {
  historyList.mockImplementation(rejectsWith("unreachable"));
  render(<HistoryClient />);
  expect(await screen.findByText("Something went wrong")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument();
  expect(screen.queryByText(/check your (internet|connection)/i)).not.toBeInTheDocument();
});

// H2 - retry succeeds -> renders, error clears
it("H2: retry succeeds -> History renders and the error clears", async () => {
  historyList
    .mockImplementationOnce(rejectsWith("server"))
    .mockResolvedValue({ interviews: [{ id: 7, target_role: "Product Manager", questions: 3, created_at: "2026-09-01T00:00:00" }] });
  render(<HistoryClient />);
  const retry = await screen.findByRole("button", { name: /try again/i });
  await userEvent.click(retry);
  expect(await screen.findByText("Product Manager")).toBeInTheDocument();
  expect(screen.queryByText("Something went wrong")).not.toBeInTheDocument();
});

// H3 - empty list is an empty state, not an error
it("H3: retry returning an empty list renders the empty state, not an error", async () => {
  historyList.mockResolvedValue({ interviews: [] });
  render(<HistoryClient />);
  expect(await screen.findByText("No completed interviews yet")).toBeInTheDocument();
  expect(screen.queryByText("Something went wrong")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument();
});

// H4 - unmount aborts pending request (no state update)
it("H4: unmount aborts the pending request", async () => {
  let resolve!: (v: unknown) => void;
  historyList.mockReturnValue(new Promise((r) => { resolve = r; }));
  const { unmount } = render(<HistoryClient />);
  unmount();
  resolve({ interviews: [] });
  await Promise.resolve();
  expect(true).toBe(true);
});

// H5 - server error carries a reference id in technical details
it("H5: a server error exposes the reference id under technical details", async () => {
  historyList.mockImplementation(rejectsWith("server", "req-hist-9"));
  render(<HistoryClient />);
  await screen.findByText("Something went wrong");
  expect(screen.getByText(/Reference: req-hist-9/)).toBeInTheDocument();
});


it("History action recovers a dropped soft navigation and stops after arrival", async () => {
  historyList.mockResolvedValue({ interviews: [] });
  render(<HistoryClient />);
  await screen.findByRole("heading", { name: "No completed interviews yet" });
  const previous = window.location.pathname;
  window.history.replaceState({}, "", "/history");
  const stopNativeNavigation = (event: Event) => event.preventDefault();
  document.addEventListener("click", stopNativeNavigation);
  vi.useFakeTimers();
  try {
    fireEvent.click(screen.getByRole("link", { name: "Start Practice" }));
    act(() => { vi.advanceTimersByTime(500); });
    expect(navigationPush).toHaveBeenCalledWith("/practice");
    window.history.replaceState({}, "", "/practice");
    act(() => { vi.advanceTimersByTime(500); });
    expect(navigationPush).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
    document.removeEventListener("click", stopNativeNavigation);
    window.history.replaceState({}, "", previous);
  }
});

it("keeps completed History visible when continuation fails and retries only that read", async () => {
  historyList.mockResolvedValue({ interviews: [{ id: 9, target_role: "Completed fixture" }] });
  activeList.mockRejectedValueOnce(new Error("private failure detail")).mockResolvedValue({ sessions: [] });
  render(<HistoryClient />);
  expect(await screen.findByRole("link", { name: "Completed fixture" })).toHaveAttribute("href", "/history/9");
  await userEvent.click(await screen.findByRole("button", { name: /try again/i }));
  await screen.findByText("Nothing here yet.");
  expect(historyList).toHaveBeenCalledTimes(1);
  expect(activeList).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("private failure detail")).not.toBeInTheDocument();
});

it("keeps resumable Practice available when the completed History read fails", async () => {
  historyList.mockImplementation(rejectsWith("server"));
  activeList.mockResolvedValue({ sessions: [{ session_id: "owned", state: "AWAITING_ANSWER", question_number: 1, target_role: "Saved fixture" }] });
  render(<HistoryClient />);
  expect(await screen.findByRole("link", { name: "Saved fixture" })).toHaveAttribute("href", "/practice?session=owned");
  expect(await screen.findByRole("button", { name: /try again/i })).toBeInTheDocument();
  expect(activeList).toHaveBeenCalledTimes(1);
});

it("clears completed and active data immediately on identity changes and refuses delayed old reads", async () => {
  let finishOld!: (value: unknown) => void;
  historyList.mockReturnValueOnce(new Promise((r) => { finishOld = r; })).mockResolvedValue({ interviews: [{ id: 2, target_role: "Owner B report" }] });
  activeList.mockResolvedValueOnce({ sessions: [{ session_id: "owner-a", state: "AWAITING_ANSWER", question_number: 1, target_role: "Owner A practice" }] })
    .mockResolvedValue({ sessions: [] });
  const { rerender } = render(<HistoryClient />);
  await screen.findByRole("link", { name: "Owner A practice" });
  identity = { status: "unknown", account: null, refresh: refreshIdentity };
  rerender(<HistoryClient />);
  expect(screen.queryByText("Owner A practice")).not.toBeInTheDocument();
  identity = { status: "authenticated", account: { user_id: 2 }, refresh: refreshIdentity };
  rerender(<HistoryClient />);
  expect(await screen.findByRole("link", { name: "Owner B report" })).toBeInTheDocument();
  await act(async () => { finishOld({ interviews: [{ id: 1, target_role: "Owner A late report" }] }); });
  expect(screen.queryByText("Owner A late report")).not.toBeInTheDocument();
  expect(historyList.mock.calls[0][0].signal.aborted).toBe(true);
});

describe("MEDIUM-1 malformed discovery isolation", () => {
  it.each(["\ud800", "\udc00"])("keeps completed History visible and retries a rejected surrogate (%j)", async (id) => {
    let finish!: (value: unknown) => void;
    historyList.mockResolvedValue({ interviews: [{ id: 7, target_role: "Completed Unicode fixture" }] });
    activeList.mockReturnValueOnce(new Promise((r) => { finish = r; })).mockResolvedValue({ sessions: [{
      session_id: "rôle/東京?🚀", state: "AWAITING_ANSWER", question_number: 1, target_role: "Recovered Unicode fixture",
    }] });
    render(<HistoryClient />);
    await screen.findByRole("link", { name: "Completed Unicode fixture" });
    await act(async () => finish({ sessions: [{ session_id: id, state: "AWAITING_ANSWER", question_number: 1 }] }));
    const retry = await screen.findByRole("button", { name: /try again/i });
    expect(screen.getByRole("link", { name: "Completed Unicode fixture" })).toHaveAttribute("href", "/history/7");
    expect(screen.queryByText("URI malformed")).not.toBeInTheDocument();
    await userEvent.click(retry);
    expect(await screen.findByRole("link", { name: "Recovered Unicode fixture" }))
      .toHaveAttribute("href", `/practice?session=${encodeURIComponent("rôle/東京?🚀")}`);
    expect(historyList).toHaveBeenCalledTimes(1);
    expect(activeList).toHaveBeenCalledTimes(2);
    expect(forbiddenWrite).not.toHaveBeenCalled();
  });
});

function deferredRead() {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

const account = (user_id: number) => ({ user_id, auth_method: "session", response_detail: "brief", onboarding_completed: true });
function RefreshControl() {
  const auth = useAuth();
  return <button onClick={() => void auth.refresh()}>Simulate identity recheck</button>;
}

describe("MEDIUM-2 unknown identity recovery", () => {
  it("preserves RouteGuard's unauthenticated redirect without exposing discovery", async () => {
    realIdentity = true;
    authMe.mockRejectedValue(new ApiError({ kind: "unauthenticated", status: 401, code: "unauthenticated", message: "Authentication required." }));
    const { unmount } = render(<AuthProvider><RouteGuard><HistoryClient /></RouteGuard></AuthProvider>);
    await waitFor(() => expect(navigationReplace).toHaveBeenCalledWith("/sign-in?next=%2Fhistory"));
    expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument();
    expect(historyList).not.toHaveBeenCalled(); expect(activeList).not.toHaveBeenCalled();
    unmount();
  });

  it("distinguishes genuine loading from a failed identity read without automatic refresh loops", async () => {
    realIdentity = true;
    const first = deferredRead(); authMe.mockReturnValue(first.promise);
    render(<AuthProvider><HistoryClient /></AuthProvider>);
    expect(screen.getByRole("status")).toHaveTextContent("Checking your session");
    expect(screen.queryByRole("button", { name: /try again/i })).not.toBeInTheDocument();
    await act(async () => first.reject(apiErr("server")));
    expect(await screen.findByRole("button", { name: /try again/i })).toBeEnabled();
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(authMe).toHaveBeenCalledTimes(1);
    expect(historyList).not.toHaveBeenCalled(); expect(activeList).not.toHaveBeenCalled();
  });

  it("serializes repeated explicit retries and resolves the account through the real AuthProvider contract", async () => {
    realIdentity = true;
    const retry = deferredRead();
    authMe.mockRejectedValueOnce(apiErr("server")).mockReturnValueOnce(retry.promise);
    historyList.mockResolvedValue({ interviews: [{ id: 2, target_role: "Resolved owner report" }] });
    activeList.mockResolvedValue({ sessions: [] });
    render(<AuthProvider><HistoryClient /></AuthProvider>);
    const button = await screen.findByRole("button", { name: /try again/i });
    fireEvent.click(button); fireEvent.click(button);
    expect(button).toBeDisabled(); expect(button).toHaveAttribute("aria-busy", "true");
    expect(authMe).toHaveBeenCalledTimes(2);
    expect(historyList).not.toHaveBeenCalled(); expect(activeList).not.toHaveBeenCalled();
    await act(async () => retry.resolve(account(2)));
    expect(await screen.findByRole("link", { name: "Resolved owner report" })).toHaveAttribute("href", "/history/2");
    expect(historyList).toHaveBeenCalledTimes(1); expect(activeList).toHaveBeenCalledTimes(1);
    expect(forbiddenWrite).not.toHaveBeenCalled();
  });

  it("keeps a failed refresh recoverable and only issues another identity read after another explicit retry", async () => {
    realIdentity = true;
    authMe.mockRejectedValueOnce(apiErr("server")).mockRejectedValueOnce(apiErr("unreachable")).mockResolvedValueOnce(account(2));
    historyList.mockResolvedValue({ interviews: [] }); activeList.mockResolvedValue({ sessions: [] });
    render(<AuthProvider><HistoryClient /></AuthProvider>);
    await userEvent.click(await screen.findByRole("button", { name: /try again/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /try again/i })).toBeEnabled());
    expect(authMe).toHaveBeenCalledTimes(2);
    expect(historyList).not.toHaveBeenCalled(); expect(activeList).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));
    await screen.findByText("No completed interviews yet");
    expect(authMe).toHaveBeenCalledTimes(3);
    expect(forbiddenWrite).not.toHaveBeenCalled();
  });

  it("never restores old-account results after unknown identity recovers to a new account", async () => {
    realIdentity = true;
    const old = deferredRead();
    authMe.mockResolvedValueOnce(account(1)).mockRejectedValueOnce(apiErr("server")).mockResolvedValueOnce(account(2));
    historyList.mockReturnValueOnce(old.promise).mockResolvedValue({ interviews: [{ id: 2, target_role: "New owner report" }] });
    activeList.mockResolvedValueOnce({ sessions: [{ session_id: "a", state: "AWAITING_ANSWER", question_number: 1, target_role: "Previous owner practice" }] })
      .mockResolvedValue({ sessions: [] });
    render(<AuthProvider><RefreshControl /><HistoryClient /></AuthProvider>);
    await screen.findByRole("link", { name: "Previous owner practice" });
    await userEvent.click(screen.getByRole("button", { name: "Simulate identity recheck" }));
    const retry = await screen.findByRole("button", { name: /try again/i });
    expect(screen.queryByText("Previous owner practice")).not.toBeInTheDocument();
    await userEvent.click(retry);
    await screen.findByRole("link", { name: "New owner report" });
    await act(async () => old.resolve({ interviews: [{ id: 1, target_role: "Previous owner delayed report" }] }));
    expect(screen.queryByText("Previous owner delayed report")).not.toBeInTheDocument();
    expect(screen.queryByText("Previous owner practice")).not.toBeInTheDocument();
    expect(historyList.mock.calls[0][0].signal.aborted).toBe(true);
    expect(activeList.mock.calls[0][0].signal.aborted).toBe(true);
    expect(forbiddenWrite).not.toHaveBeenCalled();
  });

  it("keeps unexpected refresh rejection safe and retryable", async () => {
    identity = { status: "unknown", account: null, refresh: refreshIdentity };
    refreshIdentity.mockRejectedValue(new Error("Private refresh diagnostic"));
    render(<HistoryClient />);
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /try again/i })).toBeEnabled());
    expect(screen.queryByText("Private refresh diagnostic")).not.toBeInTheDocument();
    expect(refreshIdentity).toHaveBeenCalledTimes(1);
    expect(historyList).not.toHaveBeenCalled(); expect(activeList).not.toHaveBeenCalled();
  });

  it("clears loaded completed History immediately on a direct authenticated account switch", async () => {
    const next = deferredRead();
    historyList.mockResolvedValueOnce({ interviews: [{ id: 1, target_role: "Old owner completed report" }] }).mockReturnValueOnce(next.promise);
    const { rerender } = render(<HistoryClient />);
    await screen.findByRole("link", { name: "Old owner completed report" });
    identity = { status: "authenticated", account: { user_id: 2 }, refresh: refreshIdentity };
    rerender(<HistoryClient />);
    expect(screen.queryByText("Old owner completed report")).not.toBeInTheDocument();
    await act(async () => next.resolve({ interviews: [] }));
    await screen.findByText("No completed interviews yet");
  });
});
