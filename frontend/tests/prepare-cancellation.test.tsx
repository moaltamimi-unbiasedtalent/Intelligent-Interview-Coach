import { webcrypto } from "node:crypto";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { StartPracticeButton } from "@/components/preparation/StartPracticeButton";
import { ApiError } from "@/lib/api/errors";

const { auth, push, discover, admit, create, retireAttempt, checkAttempt } = vi.hoisted(() => ({
  auth: { id: 1 }, push: vi.fn(), discover: vi.fn(), admit: vi.fn(), create: vi.fn(),
  retireAttempt: vi.fn(), checkAttempt: vi.fn(),
}));
vi.mock("@/components/auth/AuthProvider", () => ({
  useAuthOptional: () => ({ status: "authenticated", account: { user_id: auth.id } }),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/lib/api/client", () => ({ api: {
  auth: { me: async () => ({ user_id: auth.id }) },
  interviews: { discover, admit, create, retireAttempt, checkAttempt },
} }));

const id = "a".repeat(32);
const other = "b".repeat(32);
const empty = { revision: "c".repeat(64), blocked: false, attempts: [] };
const admitted = { attempt_id: id, version: 1, state: "ADMITTED", allowed_actions: ["CONTINUE"] };
const pending = { ...admitted, state: "ALLOCATED", version: 2, allowed_actions: ["CONTINUE", "RETIRE"] };
const listed = { ...empty, attempts: [pending] };
const marker = { ...pending, state: "RETIRED", version: 3, allowed_actions: [] };
const failure = (requestId: string) => new ApiError({ kind: "server", status: 500, code: "internal", message: "", requestId });
const start = () => screen.getByRole("button", { name: /Start interview practice/ });
const cancel = () => screen.getByRole("button", { name: "Cancel" });
const again = () => screen.getByRole("button", { name: "Check again" });
const prep = { targetRole: "Designer" };
const button = (n?: number) => <StartPracticeButton prep={prep} selection={n ? { levels: ["senior"],
  opportunity: { id: n, status: "active", title: "Design", target_role: "Designer", jd_available: false,
    interview_count: 0, interview_ids: [] } } : undefined} />;

function deferred() {
  let resolve!: (value: object) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<object>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  auth.id = 1;
  vi.stubGlobal("crypto", webcrypto);
  Object.defineProperty(navigator, "locks", { configurable: true, value: {
    request: async (_key: string, _options: object, run: (lock: object) => unknown) => run({}),
  } });
  discover.mockResolvedValueOnce(empty).mockResolvedValue(listed);
  admit.mockResolvedValue(admitted);
  create.mockRejectedValue(failure("original-ref"));
  retireAttempt.mockResolvedValue(marker);
  checkAttempt.mockRejectedValue(new Error("unconfirmed"));
});
afterEach(() => {
  Reflect.deleteProperty(navigator, "locks");
  vi.unstubAllGlobals();
  localStorage.clear();
});

async function interrupted(opportunity?: number) {
  const view = render(button(opportunity));
  if (opportunity) {
    await userEvent.type(screen.getByLabelText("Industry or sector"), "Design");
    await userEvent.selectOptions(screen.getByLabelText("Career level"), "senior");
  }
  await userEvent.click(start());
  expect(await screen.findByRole("alert")).toHaveTextContent("original-ref");
  expect(cancel()).toBeEnabled();
  expect(create.mock.calls[0][1].idempotencyKey).toBe("prepare-setup:" + id);
  return view;
}

it("plain Prepare clears exactly the retired alert and reference, with one write and no storage mutation", async () => {
  await interrupted();
  const slot = "ask4mo.practice.v1:1:none";
  localStorage.setItem(slot, "another tab");
  discover.mockResolvedValue(empty);
  const ack = deferred();
  retireAttempt.mockReturnValueOnce(ack.promise);
  const control = cancel();
  await userEvent.dblClick(control);
  expect(control).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  await act(async () => ack.resolve(marker));
  expect(screen.getByRole("status")).toHaveFocus();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/original-ref/)).toBeNull();
  expect(control).not.toBeInTheDocument();
  expect(localStorage.getItem(slot)).toBe("another tab");
  expect(retireAttempt).toHaveBeenCalledTimes(1);
  expect(retireAttempt).toHaveBeenCalledWith(id, 2);
  expect(admit).toHaveBeenCalledTimes(1);
  expect(create).toHaveBeenCalledTimes(1);
  expect(push).not.toHaveBeenCalled();
});

it.each([
  ["mismatched attempt", { ...marker, attempt_id: other }],
  ["stale version", { ...marker, version: 2 }],
  ["skipped version", { ...marker, version: 4 }],
  ["invalid version", { ...marker, version: "3" }],
  ["nonterminal", pending],
  ["conflicting actions", { ...marker, allowed_actions: ["RETIRE"] }],
] as const)("preserves the alert for a %s acknowledgement", async (_, response) => {
  await interrupted();
  retireAttempt.mockResolvedValue(response);
  checkAttempt.mockResolvedValue(marker);
  await userEvent.click(cancel());
  expect(screen.getByRole("status")).toHaveTextContent(/connect/i);
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  expect(cancel()).toBeEnabled();
  expect(checkAttempt).not.toHaveBeenCalled();
});

it.each(["refused", "lost", "different", "held"])("requires exact positive readback when cancellation is %s", async mode => {
  await interrupted();
  retireAttempt.mockRejectedValue(failure("unavailable"));
  if (mode === "lost") checkAttempt.mockResolvedValue(marker);
  if (mode === "different") checkAttempt.mockResolvedValue({ ...marker, attempt_id: other });
  if (mode === "held") checkAttempt.mockResolvedValue({ ...marker, state: "HELD" });
  discover.mockResolvedValue(empty);
  await userEvent.click(cancel());
  expect(checkAttempt).toHaveBeenCalledWith(id);
  expect(retireAttempt).toHaveBeenCalledTimes(1);
  if (mode === "lost") {
    expect(screen.getByRole("status")).toHaveFocus();
    expect(screen.queryByRole("alert")).toBeNull();
  } else {
    expect(screen.getByRole("status")).toHaveTextContent(/connect/i);
    await userEvent.click(again());
    expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
    expect(screen.queryByText("Continue practice")).toBeNull();
  }
});

it.each(["HELD", "DISPATCHING"])("preserves %s guidance and reference on refresh", async state => {
  await interrupted();
  discover.mockResolvedValue({ ...empty, blocked: state === "HELD", attempts: [
    { ...pending, state, allowed_actions: [state === "HELD" ? "SUPPORT" : "CHECK"] },
  ] });
  await userEvent.click(again());
  expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  if (state === "HELD") expect(screen.getByRole("link")).toHaveAttribute("href", "/support");
  else expect(screen.getByRole("status")).not.toBeEmptyDOMElement();
});

it("retiring a different operation keeps the current failure, History and Resume links", async () => {
  const history = { ...marker, attempt_id: "d".repeat(32), state: "COMPLETED", report_id: 8, allowed_actions: ["HISTORY"] };
  const ready = { ...marker, attempt_id: "e".repeat(32), state: "READY", session_id: "saved", allowed_actions: ["RESUME"] };
  discover.mockResolvedValue({ ...empty, attempts: [history, { ...pending, attempt_id: other }, ready] });
  await interrupted();
  discover.mockResolvedValue({ ...empty, attempts: [history, ready] });
  retireAttempt.mockResolvedValue({ ...marker, attempt_id: other });
  await userEvent.click(cancel());
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  expect(screen.getAllByRole("link").map(a => a.getAttribute("href"))).toEqual(["/history/8", "/practice?session=saved"]);
});

it.each(["failure", "success"])("fences late creation %s even during the retirement refresh", async mode => {
  await interrupted();
  const late = deferred();
  create.mockReturnValueOnce(late.promise);
  await userEvent.click(start());
  await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
  const read = deferred();
  discover.mockReturnValueOnce(read.promise);
  await userEvent.click(cancel());
  await waitFor(() => expect(create.mock.calls[1][1].signal.aborted).toBe(true));
  await act(async () => {
    if (mode === "failure") late.reject(failure("late-ref"));
    else late.resolve({ session_id: "stale" });
  });
  await act(async () => read.resolve(empty));
  expect(screen.getByRole("status")).toHaveFocus();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(push).not.toHaveBeenCalled();
  expect(start()).toBeEnabled();
});

it.each(["account", "opportunity"])("drops a late cancellation across an %s switch without clearing newer errors", async mode => {
  const view = await interrupted(1);
  const old = deferred();
  retireAttempt.mockReturnValueOnce(old.promise);
  await userEvent.click(cancel());
  await waitFor(() => expect(retireAttempt).toHaveBeenCalledTimes(1));
  if (mode === "account") auth.id++;
  discover.mockResolvedValueOnce(empty).mockResolvedValue({ ...empty, attempts: [{ ...pending, attempt_id: other }] });
  view.rerender(button(mode === "account" ? 1 : 2));
  expect(screen.queryByRole("alert")).toBeNull();
  await userEvent.type(screen.getByLabelText("Industry or sector"), "Engineering");
  await userEvent.selectOptions(screen.getByLabelText("Career level"), "senior");
  admit.mockResolvedValue({ ...admitted, attempt_id: other });
  create.mockRejectedValueOnce(failure("new-ref"));
  await userEvent.click(start());
  expect(await screen.findByRole("alert")).toHaveTextContent("new-ref");
  await act(async () => old.resolve(marker));
  expect(screen.getByRole("alert")).toHaveTextContent("new-ref");
  expect(screen.queryByRole("status")).toBeNull();
  expect(cancel()).toBeEnabled();
  expect(push).not.toHaveBeenCalled();
});

it("ignores an older discovery after cancellation", async () => {
  await interrupted();
  const old = deferred();
  discover.mockReturnValueOnce(old.promise).mockResolvedValue(empty);
  await userEvent.click(again());
  await userEvent.click(cancel());
  expect(screen.getByRole("status")).toHaveFocus();
  await act(async () => old.resolve(listed));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
});

it("keeps an unrelated validation failure when retiring the earlier interrupted attempt", async () => {
  await interrupted();
  admit.mockRejectedValueOnce(failure("admission-ref"));
  await userEvent.click(start());
  expect(await screen.findByRole("alert")).toHaveTextContent("admission-ref");
  discover.mockResolvedValue(empty);
  await userEvent.click(cancel());
  expect(screen.getByRole("alert")).toHaveTextContent("admission-ref");
  expect(create).toHaveBeenCalledTimes(1);
});

it("does not erase an alert on empty discovery or failed retirement confirmation", async () => {
  await interrupted();
  discover.mockResolvedValueOnce(empty);
  await userEvent.click(again());
  expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  expect(retireAttempt).not.toHaveBeenCalled();
});

it.each(["account", "opportunity"])("ignores a delayed creation after an %s switch", async mode => {
  const request = deferred();
  create.mockReturnValueOnce(request.promise);
  const old = render(button(1));
  await userEvent.type(screen.getByLabelText("Industry or sector"), "Design");
  await userEvent.selectOptions(screen.getByLabelText("Career level"), "senior");
  await userEvent.click(start());
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  if (mode === "account") auth.id++;
  discover.mockResolvedValue(empty);
  old.rerender(button(mode === "account" ? 1 : 2));
  expect(create.mock.calls[0][1].signal.aborted).toBe(true);
  await act(async () => request.resolve({ session_id: "stale" }));
  expect(push).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.getByLabelText("Industry or sector")).toHaveValue("");
});

it("refuses cancellation after the server account changes without a local remount", async () => {
  await interrupted();
  auth.id = 2;
  await userEvent.click(cancel());
  expect(retireAttempt).not.toHaveBeenCalled();
  expect(push).not.toHaveBeenCalled();
});

it("preserves failure and reference if the refreshed server list still shows the attempt", async () => {
  await interrupted();
  await userEvent.click(cancel());
  expect(screen.getByRole("status")).toHaveTextContent(/connect/i);
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  expect(cancel()).toBeEnabled();
  expect(retireAttempt).toHaveBeenCalledTimes(1);
});

it("drops a prior confirmation when the customer explicitly starts again", async () => {
  await interrupted();
  discover.mockResolvedValue(empty);
  await userEvent.click(cancel());
  expect(screen.getByRole("status")).toHaveFocus();
  checkAttempt.mockResolvedValue(marker);
  admit.mockResolvedValue({ ...admitted, attempt_id: other });
  create.mockRejectedValueOnce(failure("fresh-ref"));
  discover.mockResolvedValue({ ...empty, attempts: [{ ...pending, attempt_id: other }] });
  await userEvent.click(start());
  expect(await screen.findByRole("alert")).toHaveTextContent("fresh-ref");
  expect(screen.queryByText("Continue practice")).toBeNull();
  expect(create).toHaveBeenCalledTimes(2);
  expect(create.mock.calls[1][1].idempotencyKey).toBe("prepare-setup:" + other);
});

it("reconciles an acknowledged cancellation after discovery fails without repeating the write", async () => {
  await interrupted();
  discover.mockRejectedValueOnce(failure("offline"));
  await userEvent.click(cancel());
  expect(screen.getByRole("status")).toHaveFocus();
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  discover.mockResolvedValue(empty);
  await userEvent.click(again());
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(start()).toHaveFocus();
  expect(checkAttempt).not.toHaveBeenCalled();
  expect(retireAttempt).toHaveBeenCalledTimes(1);
  expect(create).toHaveBeenCalledTimes(1);
  expect(push).not.toHaveBeenCalled();
});

it("requires the exact tombstone after another context cancels and can recheck missing proof", async () => {
  await interrupted();
  discover.mockResolvedValue(empty);
  checkAttempt.mockResolvedValueOnce({ ...marker, attempt_id: other }).mockResolvedValue(marker);
  await userEvent.click(again());
  expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
  await userEvent.click(again());
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(start()).toHaveFocus();
  expect(checkAttempt.mock.calls).toEqual([[id], [id]]);
  expect(retireAttempt).not.toHaveBeenCalled();
  expect(create).toHaveBeenCalledTimes(1);
});

it.each(["matching", "mismatch", "unavailable", "skipped", "storage denied"])(
  "correlates a lost admission only by its original retired alias (%s)", async mode => {
    const blocked = mode === "storage denied" ? vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Denied", "SecurityError");
    }) : null;
    try {
      admit.mockRejectedValueOnce(new ApiError({ kind: "unreachable", status: null, code: "lost", message: "" }));
      discover.mockResolvedValue({ ...empty, attempts: [{ ...admitted, allowed_actions: ["RETIRE"] }] });
      render(button());
      await userEvent.click(start());
      await screen.findByRole("alert");
      const key = admit.mock.calls[0][0].request_id;
      const hash = new Uint8Array(await webcrypto.subtle.digest("SHA-256", new TextEncoder().encode("admit:" + key)));
      const handle = "retired-" + Array.from(hash, b => b.toString(16).padStart(2, "0")).join("");
      const terminal = { ...marker, version: 2 };
      retireAttempt.mockResolvedValue(terminal);
      discover.mockResolvedValue(empty);
      if (mode !== "unavailable") checkAttempt.mockResolvedValue({
        ...terminal, attempt_id: mode === "mismatch" ? other : id, version: mode === "skipped" ? 3 : 2,
      });
      await userEvent.click(cancel());
      await waitFor(() => expect(checkAttempt).toHaveBeenCalledWith(handle));
      expect(retireAttempt).toHaveBeenCalledWith(id, 1);
      expect(retireAttempt).toHaveBeenCalledTimes(1);
      expect(create).not.toHaveBeenCalled();
      expect(push).not.toHaveBeenCalled();
      if (mode === "matching" || mode === "storage denied") {
        expect(screen.queryByRole("alert")).toBeNull();
        expect(screen.getByRole("status")).toHaveFocus();
      } else {
        expect(screen.getByRole("alert")).not.toBeEmptyDOMElement();
      }
    } finally { blocked?.mockRestore(); }
  },
);

it("a late retirement lookup cannot remove a newer request failure", async () => {
  await interrupted();
  const proof = deferred();
  discover.mockResolvedValue(empty);
  checkAttempt.mockReturnValueOnce(proof.promise).mockResolvedValue(marker);
  await userEvent.click(again());
  await waitFor(() => expect(checkAttempt).toHaveBeenCalledWith(id));
  admit.mockResolvedValueOnce({ ...admitted, attempt_id: other });
  create.mockRejectedValueOnce(failure("new-ref"));
  await userEvent.click(start());
  await screen.findByText(/new-ref/);
  await act(async () => proof.resolve(marker));
  expect(screen.getByRole("alert")).toHaveTextContent("new-ref");
  expect(push).not.toHaveBeenCalled();
});

it.each(["matching", "mismatched", "ambiguous"])(
  "checks a lost admission retired elsewhere against the alias and discovered version (%s)", async mode => {
    admit.mockRejectedValueOnce(new ApiError({ kind: "unreachable", status: null, code: "lost", message: "" }));
    const first = { ...admitted, allowed_actions: ["RETIRE"] };
    discover.mockResolvedValue({ ...empty, attempts: mode === "ambiguous" ? [first, { ...first, attempt_id: other }] : [first] });
    render(button());
    await userEvent.click(start());
    await screen.findByRole("alert");
    checkAttempt.mockResolvedValue({ ...marker, attempt_id: mode === "mismatched" ? other : id, version: 2 });
    discover.mockResolvedValue(empty);
    await userEvent.click(again());
    await waitFor(() => expect(screen.queryAllByRole("button", { name: "Cancel" })).toHaveLength(0));
    if (mode === "matching") {
      await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
      expect(start()).toHaveFocus();
    } else {
      expect(screen.getByRole("alert")).not.toBeEmptyDOMElement();
    }
    if (mode === "ambiguous") expect(checkAttempt).not.toHaveBeenCalled();
    else expect(checkAttempt).toHaveBeenCalledWith(expect.stringMatching(/^retired-[0-9a-f]{64}$/));
    expect(retireAttempt).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  },
);

it.each(["industry", "whitespace", "level", "count", "fractional", "multiple"])(
  "returns focus to the first incomplete preparation field after Check again (%s)", async mode => {
    await interrupted(1);
    const industry = screen.getByLabelText("Industry or sector");
    const level = screen.getByLabelText("Career level");
    const count = screen.getByRole("spinbutton");
    if (mode === "industry" || mode === "multiple") await userEvent.clear(industry);
    if (mode === "whitespace") {
      await userEvent.clear(industry);
      await userEvent.type(industry, "   ");
    }
    if (mode === "level" || mode === "multiple") await userEvent.selectOptions(level, "");
    if (mode === "count" || mode === "fractional" || mode === "multiple") await userEvent.clear(count);
    if (mode === "fractional") await userEvent.type(count, "1.5");
    expect(start()).toBeDisabled();

    discover.mockRejectedValueOnce(failure("offline"));
    await userEvent.click(cancel());
    expect(screen.getByRole("status")).toHaveFocus();
    expect(screen.getByRole("alert")).toHaveTextContent("original-ref");
    discover.mockResolvedValue(empty);
    await userEvent.click(again());
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(start()).toBeDisabled();
    const expected = mode === "level" ? level : mode === "count" || mode === "fractional" ? count : industry;
    expect(expected).toHaveFocus();
    expect(retireAttempt).toHaveBeenCalledTimes(1);
    expect(create).toHaveBeenCalledTimes(1);
    expect(push).not.toHaveBeenCalled();
  },
);

it("preserves customer focus when another context's retirement is confirmed late", async () => {
  await interrupted(1);
  const proof = deferred();
  discover.mockResolvedValue(empty);
  checkAttempt.mockReturnValueOnce(proof.promise);
  await userEvent.click(again());
  await waitFor(() => expect(checkAttempt).toHaveBeenCalledWith(id));
  const industry = screen.getByLabelText("Industry or sector");
  await userEvent.clear(industry);
  const count = screen.getByRole("spinbutton");
  await userEvent.click(count);
  expect(count).toHaveFocus();
  await act(async () => proof.resolve(marker));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(count).toHaveFocus();
  expect(industry).toHaveValue("");
  expect(start()).toBeDisabled();
  expect(retireAttempt).not.toHaveBeenCalled();
  expect(create).toHaveBeenCalledTimes(1);
  expect(push).not.toHaveBeenCalled();
});

it("focuses the role guidance when plain Prepare has no editable role or enabled Start", async () => {
  const view = await interrupted();
  view.rerender(<StartPracticeButton prep={{}} />);
  discover.mockResolvedValue(empty);
  checkAttempt.mockResolvedValue(marker);
  await userEvent.click(again());
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(start()).toBeDisabled();
  expect(screen.getByText(/Add or confirm a target role/)).toHaveFocus();
  expect(create).toHaveBeenCalledTimes(1);
  expect(push).not.toHaveBeenCalled();
});
