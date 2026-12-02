import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const listActive = vi.fn();
const forbiddenWrite = vi.fn((..._args: unknown[]) => { throw new Error("A discovery view must never write"); });
let identity: { status: string; account: { user_id: number } | null };
vi.mock("@/components/auth/AuthProvider", () => ({ useAuthOptional: () => identity }));
vi.mock("@/lib/api/client", () => ({ api: { interviews: {
  listActive: (...args: unknown[]) => listActive(...args), create: (...args: unknown[]) => forbiddenWrite(...args),
  recover: (...args: unknown[]) => forbiddenWrite(...args), generateReport: (...args: unknown[]) => forbiddenWrite(...args),
} } }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }), usePathname: () => "/history" }));

import { ResumablePractice, parseResumableSessions } from "@/components/interview/ResumablePractice";
import { ApiError } from "@/lib/api/errors";

const saved = (id = "saved-a", role = "Saved role") => ({ session_id: id, target_role: role,
  state: "AWAITING_ANSWER", question_number: 2, questions_planned: 5, updated_at: "2026-11-27T08:00:00Z" });
function deferred() {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  identity = { status: "authenticated", account: { user_id: 1 } };
  listActive.mockReset();
  forbiddenWrite.mockClear();
});

describe("resumable summary boundary", () => {
  it.each([
    null, {}, { sessions: null }, { sessions: {} }, { sessions: [null] },
    { sessions: [{ ...saved(), session_id: "" }] }, { sessions: [{ ...saved(), session_id: "bad\nvalue" }] },
    { sessions: [{ ...saved(), session_id: "\ud800" }] }, { sessions: [{ ...saved(), session_id: "\udc00" }] },
    { sessions: [{ ...saved(), state: "REPORT_READY" }] }, { sessions: [{ ...saved(), state: "SETUP" }] },
    // Unsupported state syntax only. Real holds use active_operation, which the
    // server excludes; mocked summaries do not qualify database hold filtering.
    { sessions: [{ ...saved(), state: "create@1:hold" }] }, { sessions: [{ ...saved(), state: "UNKNOWN" }] },
    { sessions: [{ ...saved(), question_number: -1 }] }, { sessions: [{ ...saved(), question_number: "2" }] },
    { sessions: [{ ...saved(), questions_planned: 0 }] }, { sessions: [{ ...saved(), target_role: {} }] },
    { sessions: [{ ...saved(), updated_at: "not a date" }] }, { sessions: [saved(), saved()] },
  ])("refuses malformed, terminal or ambiguous summaries: %j", (value) => {
    expect(parseResumableSessions(value)).toBeNull();
  });

  it("accepts an empty list and copies only safe metadata without coercion", () => {
    expect(parseResumableSessions({ sessions: [] })).toEqual([]);
    const parsed = parseResumableSessions({ sessions: [{ ...saved(), answers: "private", active_operation: "private" }] });
    expect(parsed).toEqual([saved()]);
    expect(JSON.stringify(parsed)).not.toContain("private");
  });

  it("preserves valid Unicode and distinct normalization forms as exact identities", () => {
    const ids = ["rôle/東京?🚀", "Caf\u00e9", "Cafe\u0301"];
    expect(parseResumableSessions({ sessions: ids.map((id) => saved(id)) })?.map((s) => s.session_id)).toEqual(ids);
  });
});

it("shows loading, then two independently selectable exact saved URLs with no writes", async () => {
  const wait = deferred(); listActive.mockReturnValue(wait.promise);
  render(<ResumablePractice />);
  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  await act(async () => wait.resolve({ sessions: [saved("first", "First role"), saved("odd /?id", "Second role")] }));
  expect(screen.getByRole("link", { name: /First role/ })).toHaveAttribute("href", "/practice?session=first");
  expect(screen.getByRole("link", { name: /Second role/ })).toHaveAttribute("href", "/practice?session=odd%20%2F%3Fid");
  expect(screen.getAllByText("2 of 5 questions")).toHaveLength(2);
  expect(listActive).toHaveBeenCalledTimes(1);
  expect(listActive.mock.calls[0][0].signal).toBeInstanceOf(AbortSignal);
  expect(forbiddenWrite).not.toHaveBeenCalled();
});

it("renders a valid Unicode identifier through its exact encoded saved URL", async () => {
  const id = "rôle/東京?🚀";
  listActive.mockResolvedValue({ sessions: [saved(id)] });
  render(<ResumablePractice />);
  expect(await screen.findByRole("link", { name: /Saved role/ })).toHaveAttribute("href", `/practice?session=${encodeURIComponent(id)}`);
  expect(forbiddenWrite).not.toHaveBeenCalled();
});

it("distinguishes a legitimate empty result from a malformed success and recovers on explicit GET retry", async () => {
  listActive.mockResolvedValueOnce({ sessions: "private malformed response" }).mockResolvedValue({ sessions: [] });
  render(<ResumablePractice />);
  const retry = await screen.findByRole("button", { name: /try again/i });
  expect(screen.queryByText("Nothing here yet.")).not.toBeInTheDocument();
  expect(screen.queryByText(/private malformed/)).not.toBeInTheDocument();
  expect(listActive).toHaveBeenCalledTimes(1);
  await userEvent.click(retry);
  expect(await screen.findByText("Nothing here yet.")).toBeInTheDocument();
  expect(listActive).toHaveBeenCalledTimes(2);
  expect(forbiddenWrite).not.toHaveBeenCalled();
});

it("disables duplicate retries while a read is pending and never prints arbitrary failure text", async () => {
  const wait = deferred();
  listActive.mockRejectedValueOnce(new Error("credential-like private details")).mockReturnValue(wait.promise);
  render(<ResumablePractice />);
  const retry = await screen.findByRole("button", { name: /try again/i });
  fireEvent.click(retry); fireEvent.click(retry);
  expect(listActive).toHaveBeenCalledTimes(2);
  expect(retry).toBeDisabled();
  expect(screen.queryByText(/credential-like/)).not.toBeInTheDocument();
  await act(async () => wait.resolve({ sessions: [saved()] }));
  expect(await screen.findByRole("link", { name: /Saved role/ })).toBeInTheDocument();
});

it("preserves the truthful API failure category without automatically retrying", async () => {
  listActive.mockRejectedValue(new ApiError({ kind: "unreachable", status: null, code: "unreachable", message: "internal detail" }));
  render(<ResumablePractice />);
  await screen.findByRole("button", { name: /try again/i });
  expect(screen.queryByText(/check your (internet|connection)/i)).not.toBeInTheDocument();
  expect(listActive).toHaveBeenCalledTimes(1);
  expect(forbiddenWrite).not.toHaveBeenCalled();
});

it.each(["loading", "unauthenticated", "unknown"])("issues no discovery read with %s identity", (status) => {
  identity = { status, account: null }; render(<ResumablePractice />);
  expect(listActive).not.toHaveBeenCalled();
  expect(screen.queryByTestId("resumable-practice")).not.toBeInTheDocument();
});

it("clears rendered account A sessions synchronously when switching directly to B", async () => {
  const next = deferred();
  listActive.mockResolvedValueOnce({ sessions: [saved("a", "Owner A")] }).mockReturnValue(next.promise);
  const { rerender } = render(<ResumablePractice />);
  await screen.findByRole("link", { name: /Owner A/ });
  identity = { status: "authenticated", account: { user_id: 2 } }; rerender(<ResumablePractice />);
  expect(screen.queryByText("Owner A")).not.toBeInTheDocument();
  await act(async () => next.resolve({ sessions: [saved("b", "Owner B")] }));
  expect(screen.getByRole("link", { name: /Owner B/ })).toHaveAttribute("href", "/practice?session=b");
});

it.each(["success", "failure"])("ignores an old-account delayed %s even when transport ignores abort", async (outcome) => {
  const old = deferred();
  listActive.mockReturnValueOnce(old.promise).mockResolvedValue({ sessions: [saved("b", "Owner B")] });
  const { rerender } = render(<ResumablePractice />);
  const firstSignal = listActive.mock.calls[0][0].signal;
  identity = { status: "authenticated", account: { user_id: 2 } }; rerender(<ResumablePractice />);
  await screen.findByRole("link", { name: /Owner B/ });
  await act(async () => { if (outcome === "success") old.resolve({ sessions: [saved("a", "Owner A")] }); else old.reject(new Error("old failure")); });
  expect(firstSignal.aborted).toBe(true);
  expect(screen.queryByText("Owner A")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("resumable-practice")).queryByRole("button")).not.toBeInTheDocument();
  expect(forbiddenWrite).not.toHaveBeenCalled();
});

it("aborts a read on unmount without applying its delayed result", async () => {
  const old = deferred(); listActive.mockReturnValue(old.promise);
  const { unmount } = render(<ResumablePractice />);
  const signal = listActive.mock.calls[0][0].signal; unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => old.resolve({ sessions: [saved()] }));
  expect(forbiddenWrite).not.toHaveBeenCalled();
});
