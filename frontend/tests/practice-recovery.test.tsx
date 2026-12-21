import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { usePracticeAttempt } from "@/lib/practiceAttempt";
import { PracticeAttemptRecovery } from "@/components/interview/PracticeAttemptRecovery";

const { auth, discover, create, retireAttempt, checkAttempt } = vi.hoisted(() => ({
  auth: { id: 1 as number | undefined }, discover: vi.fn(), create: vi.fn(), retireAttempt: vi.fn(), checkAttempt: vi.fn(),
}));
vi.mock("@/lib/api/client", () => ({ api: { auth: { me: async () => ({ user_id: auth.id }) }, interviews: { discover, create, retireAttempt, checkAttempt } } }));
vi.mock("@/components/auth/AuthProvider", () => ({
  useAuthOptional: () => auth.id ? { status: "authenticated", account: { user_id: auth.id } } : { status: "unknown" },
}));

const empty = { revision: "a".repeat(64), blocked: false, attempts: [] };
const ready = { ...empty, attempts: [{ attempt_id: "b".repeat(32), state: "READY",
  allowed_actions: ["RESUME"], session_id: "owned-session", version: 4 }] };

function Panel() {
  const request = usePracticeAttempt("practice");
  return <PracticeAttemptRecovery recovery={request.recovery} />;
}

beforeEach(() => {
  auth.id = 1;
  retireAttempt.mockReset();
  checkAttempt.mockReset();
  discover.mockReset().mockResolvedValue(empty);
});
afterEach(() => vi.restoreAllMocks());

it("ignores delayed discovery across logout and account replacement", async () => {
  let finish!: (x: typeof ready) => void;
  discover.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  const view = render(<Panel />);
  auth.id = undefined;
  view.rerender(<Panel />);
  auth.id = 2;
  view.rerender(<Panel />);
  await act(async () => finish(ready));
  expect(discover).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("link")).toBeNull();
  expect(create).not.toHaveBeenCalled();
});

it("retains read-only ownership recovery when storage is denied", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("Denied", "SecurityError"); });
  discover.mockResolvedValue(ready);
  render(<Panel />);
  expect(await screen.findByRole("link", { name: "Resume interview" })).toHaveAttribute("href", "/practice?session=owned-session");
  expect(create).not.toHaveBeenCalled();
});

it("rejects malformed or unavailable discovery and permits a read-only refresh", async () => {
  discover.mockResolvedValueOnce({ ...ready, attempts: [{ ...ready.attempts[0], session_id: "../bad" }] })
    .mockResolvedValueOnce(ready);
  render(<Panel />);
  const button = await screen.findByRole("button", { name: "Check again" });
  expect(screen.queryByRole("link")).toBeNull();
  await act(async () => button.click());
  await waitFor(() => expect(screen.getByRole("link")).toHaveAttribute("href", "/practice?session=owned-session"));
  expect(create).not.toHaveBeenCalled();
});

const pending = { attempt_id: "c".repeat(32), state: "ALLOCATED", version: 2, allowed_actions: ["RETIRE"] };
const marker = { ...pending, state: "RETIRED", version: 3, allowed_actions: [] };

it("reconciles a lost cancellation once and retains an unrelated resume link without storage", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("Denied", "SecurityError"); });
  discover.mockResolvedValueOnce({ ...empty, attempts: [pending] }).mockResolvedValue(ready);
  retireAttempt.mockRejectedValueOnce(new Error("lost"));
  checkAttempt.mockResolvedValueOnce(marker);
  render(<Panel />);
  const button = await screen.findByRole("button", { name: "Cancel" });
  await act(async () => button.click());
  expect(retireAttempt).toHaveBeenCalledTimes(1);
  expect(retireAttempt).toHaveBeenCalledWith(pending.attempt_id, 2);
  expect(checkAttempt).toHaveBeenCalledTimes(1);
  expect(checkAttempt).toHaveBeenCalledWith(pending.attempt_id);
  expect(screen.getByRole("status")).toHaveFocus();
  expect(screen.getByRole("status")).toHaveTextContent("Continue practice");
  expect(screen.getByRole("link")).toHaveAttribute("href", "/practice?session=owned-session");
  expect(create).not.toHaveBeenCalled();
});

it("refuses a different operation's acknowledgement and offers a read-only refresh", async () => {
  discover.mockResolvedValue({ ...empty, attempts: [pending] });
  retireAttempt.mockRejectedValueOnce(new Error("lost"));
  checkAttempt.mockResolvedValueOnce({ ...marker, attempt_id: "a".repeat(32) });
  render(<Panel />);
  const button = await screen.findByRole("button", { name: "Cancel" });
  await act(async () => button.click());
  expect(screen.getByRole("status")).toHaveTextContent(/connect/i);
  await act(async () => screen.getByRole("button", { name: "Check again" }).click());
  expect(discover).toHaveBeenCalledTimes(2);
  expect(retireAttempt).toHaveBeenCalledTimes(1);
  expect(create).not.toHaveBeenCalled();
});

it("drops a stale cancellation callback after an account switch", async () => {
  let finish!: (value: typeof marker) => void;
  retireAttempt.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  discover.mockResolvedValueOnce({ ...empty, attempts: [pending] }).mockResolvedValue(ready);
  const view = render(<Panel />);
  const button = await screen.findByRole("button", { name: "Cancel" });
  await act(async () => button.click());
  expect(button).toBeDisabled();
  auth.id = 2;
  view.rerender(<Panel />);
  await screen.findByRole("link");
  await act(async () => finish(marker));
  expect(screen.queryByRole("status")).toBeNull();
  expect(discover).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/practice?session=owned-session");
});
