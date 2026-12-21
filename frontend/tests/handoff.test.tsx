import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { webcrypto } from "node:crypto";

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("crypto", webcrypto);
  Object.defineProperty(navigator, "locks", {
    configurable: true, value: { request: async (_name: string, _options: object, run: (lock: object) => unknown) => run({}) },
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "locks");
  localStorage.clear();
});

const push = vi.fn();
const create = vi.fn();
vi.mock("@/components/auth/AuthProvider", () => ({
  useAuthOptional: () => ({ status: "authenticated", account: { user_id: 1 } }),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/lib/api/client", () => ({ api: { auth: { me: async () => ({ user_id: 1 }) }, interviews: { discover: async () => ({ revision: "a".repeat(64), attempts: [], blocked: false }),
      admit: async ({ request_id }: { request_id: string }) => ({
        attempt_id: request_id.split(":")[1], state: "ADMITTED", version: 1, allowed_actions: ["CONTINUE"],
      }),
       create: (...a: unknown[]) => create(...a) } } }));

import { StartPracticeButton } from "@/components/preparation/StartPracticeButton";

afterEach(() => vi.clearAllMocks());

describe("Practice handoff", () => {
  it("creates an interview from the PreparationContext and navigates to /practice", async () => {
    create.mockResolvedValue({ session_id: "sess_42", state: "AWAITING_ANSWER", question_number: 1, report_available: false, target_role: "Data Analyst" });
    render(<StartPracticeButton prep={{ targetRole: "Data Analyst", requiredSkills: ["SQL"], jobDescription: "JD" }} />);

    await userEvent.click(screen.getByRole("button", { name: /Start interview practice/i }));

    // The click can finish before request fingerprinting and admission.
    await waitFor(() => expect(push).toHaveBeenCalledTimes(1));
    expect(create).toHaveBeenCalledTimes(1);
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        preparation_context: expect.objectContaining({ target_role: "Data Analyst", required_skills: ["SQL"] }),
      }),
      expect.objectContaining({ idempotencyKey: expect.stringMatching(/^prepare-setup:/), signal: expect.anything() }),
    );
    expect(push).toHaveBeenCalledWith("/practice?session=sess_42");
  });

  it("does not create or navigate without a target role", async () => {
    render(<StartPracticeButton prep={{}} />);
    const btn = screen.getByRole("button", { name: /Start interview practice/i });
    expect(btn).toBeDisabled();
    await userEvent.click(btn);
    expect(create).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  it("reuses the attempt on explicit retry and ignores a late completion after unmount", async () => {
    create.mockRejectedValueOnce(new Error("offline"));
    let finish!: (session: object) => void;
    create.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const view = render(<StartPracticeButton prep={{ targetRole: "PM" }} />);
    const launch = screen.getByRole("button", { name: /Start interview practice/i });
    await userEvent.click(launch);
    await screen.findByRole("alert");
    await userEvent.click(launch);
    await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
    expect(create.mock.calls[1][1].idempotencyKey).toBe(create.mock.calls[0][1].idempotencyKey);
    view.unmount();
    expect(create.mock.calls[1][1].signal.aborted).toBe(true);
    finish({ session_id: "stale" });
    await Promise.resolve();
    expect(push).not.toHaveBeenCalled();
  });

  it("shows a safe error and does not navigate when creation fails", async () => {
    const { ApiError } = await import("@/lib/api/errors");
    create.mockRejectedValue(new ApiError({ kind: "unavailable", status: 503, code: "not_configured", message: "x", requestId: "r9" }));
    render(<StartPracticeButton prep={{ targetRole: "PM" }} />);
    await userEvent.click(screen.getByRole("button", { name: /Start interview practice/i }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
  });

  it("never recovers the first session for a changed request after an uncertain failure", async () => {
    create.mockRejectedValueOnce(new Error("response interrupted"));
    const view = render(<StartPracticeButton prep={{ targetRole: "PM" }} />);
    const launch = screen.getByRole("button", { name: /Start interview practice/i });
    await userEvent.click(launch);
    await screen.findByRole("alert");
    view.rerender(<StartPracticeButton prep={{ targetRole: "Analyst" }} />);
    await userEvent.click(launch);
    await screen.findByRole("alert");
    expect(create).toHaveBeenCalledTimes(1);
    expect(push).not.toHaveBeenCalled();
  });
});
