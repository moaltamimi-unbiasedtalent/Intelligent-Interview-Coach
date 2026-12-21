import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { webcrypto } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// P10B Wave 4 — Prepare/Practice integration: the standalone Practice setup carries the
// conversation language + governed document/evidence context into the create request, and
// selecting/uploading never auto-submits.

const listDocuments = vi.fn();
const account = vi.hoisted(() => ({ user_id: 1, conversation_language: "de" }));
const createInterview = vi.fn();
const options = vi.fn();

vi.mock("@/lib/api/client", () => ({
  api: {
    auth: { me: async () => account },
    documents: { list: (...a: unknown[]) => listDocuments(...a) },
    interviews: { discover: async () => ({ revision: "a".repeat(64), attempts: [], blocked: false }),
      admit: async ({ request_id }: { request_id: string }) => ({
        attempt_id: request_id.split(":")[1], state: "ADMITTED", version: 1, allowed_actions: ["CONTINUE"],
      }),

      create: (...a: unknown[]) => createInterview(...a),
      options: (...a: unknown[]) => options(...a),
    },
  },
}));

// German account preference → the setup should default the interview language to German.
vi.mock("@/components/auth/AuthProvider", () => ({
  useAuthOptional: () => ({ account, status: "authenticated" }),
}));

import { InterviewSessionSetup } from "@/components/interview/InterviewSessionSetup";
import { DocumentPicker } from "@/components/documents/DocumentPicker";

const originalLocks = Object.getOwnPropertyDescriptor(navigator, "locks");

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("crypto", webcrypto);
  const held = new Set<string>();
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: {
      async request<T>(name: string, options: LockOptions, run: LockGrantedCallback<T>) {
        if (!options.ifAvailable) throw new Error("Expected a nonblocking lock");
        if (held.has(name)) return run(null);
        held.add(name);
        try {
          return await run({ name, mode: "exclusive" });
        } finally {
          held.delete(name);
        }
      },
    },
  });
});

afterEach(() => {
  if (originalLocks) Object.defineProperty(navigator, "locks", originalLocks);
  else Reflect.deleteProperty(navigator, "locks");
  vi.unstubAllGlobals();
  localStorage.clear();
  vi.clearAllMocks();
});

describe("Wave 4 — Practice setup carries language + governed context", () => {
  it.each([
    ["a rejected options request", () => Promise.reject(new Error("PRIVATE-UPSTREAM-DETAIL"))],
    ["an empty career-level list", () => Promise.resolve({ career_levels: [] })],
  ] as const)("recovers from %s without losing form input or starting an interview", async (_failure, firstLoad) => {
    const user = userEvent.setup();
    let resolveRetry!: (value: { career_levels: string[] }) => void;
    const retry = new Promise<{ career_levels: string[] }>((resolve) => { resolveRetry = resolve; });
    options.mockImplementationOnce(firstLoad).mockReturnValueOnce(retry);
    listDocuments.mockResolvedValue({ documents: [] });
    createInterview.mockResolvedValue({ session_id: "recovered" });
    const onCreated = vi.fn();
    render(<InterviewSessionSetup onCreated={onCreated} />);

    const role = screen.getByPlaceholderText(/Senior Product Manager/i);
    const industry = screen.getByPlaceholderText(/fintech/i);
    await user.type(role, "Registered Nurse");
    await user.type(industry, "healthcare");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/couldn’t be processed/i);
    expect(alert).not.toHaveTextContent("PRIVATE-UPSTREAM-DETAIL");
    expect(screen.queryByRole("option", { name: /loading/i })).not.toBeInTheDocument();
    const start = screen.getByRole("button", { name: "Start interview" });
    expect(start).toBeDisabled();
    await user.click(start);
    expect(createInterview).not.toHaveBeenCalled();
    expect(options).toHaveBeenCalledTimes(1);

    const retryButton = screen.getByRole("button", { name: "Try again" });
    await user.click(retryButton);
    expect(retryButton).toBeDisabled();
    expect(retryButton).toHaveAttribute("aria-busy", "true");
    await user.click(retryButton);
    expect(options).toHaveBeenCalledTimes(2);
    expect(createInterview).not.toHaveBeenCalled();
    expect(start).toBeDisabled();

    resolveRetry({ career_levels: ["senior", "mid"] });
    const level = await screen.findByRole("combobox", { name: "Career level" });
    expect(level).toHaveValue("senior");
    await user.selectOptions(level, "mid");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(role).toHaveValue("Registered Nurse");
    expect(industry).toHaveValue("healthcare");
    expect(createInterview).not.toHaveBeenCalled();

    await user.click(start);
    await waitFor(() => expect(createInterview).toHaveBeenCalledTimes(1));
    expect(createInterview).toHaveBeenCalledWith(
      { configuration: expect.objectContaining({ target_role: "Registered Nurse", industry_or_sector: "healthcare", career_level: "mid" }) },
      { idempotencyKey: expect.stringMatching(/^practice-setup:/) },
    );
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("recovered"));
  });

  it("defaults the interview language from the account and sends the full config", async () => {
    options.mockResolvedValue({ career_levels: ["senior"], interview_types: [], difficulty_levels: [] });
    listDocuments.mockResolvedValue({
      documents: [{ id: 9, category: "job_description", title: "nurse-jd.txt", status: "ready", current_version: 1 }],
    });
    createInterview.mockResolvedValue({ session_id: "s1" });
    const onCreated = vi.fn();

    render(<InterviewSessionSetup onCreated={onCreated} />);

    await userEvent.type(screen.getByPlaceholderText(/Senior Product Manager/i), "Registered Nurse");
    await userEvent.type(screen.getByPlaceholderText(/fintech/i), "healthcare");
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Career level" })).toBeInTheDocument());

    // Select the existing JD document (governed picker) — this must NOT submit anything.
    const jdSelect = await screen.findByRole("combobox", { name: "Select a saved job description" });
    await userEvent.selectOptions(jdSelect, "9");
    expect(createInterview).not.toHaveBeenCalled();

    // Opt into approved evidence.
    await userEvent.click(screen.getByRole("checkbox", { name: /approved CV evidence/i }));

    await userEvent.click(screen.getByRole("button", { name: "Start interview" }));

    await waitFor(() => expect(createInterview).toHaveBeenCalledTimes(1));
    const payload = createInterview.mock.calls[0][0].configuration;
    expect(payload.conversation_language).toBe("de");           // defaulted from the account
    expect(payload.job_description_document_id).toBe(9);         // selected JD document id
    expect(payload.use_candidate_evidence).toBe(true);          // approved-evidence opt-in
    expect(payload.target_role).toBe("Registered Nurse");
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("s1"));
  });
});

describe("Wave 4 — DocumentPicker reuses the governed system", () => {
  it("lists only the given category and emits the selected id without submitting", async () => {
    listDocuments.mockResolvedValue({
      documents: [
        { id: 1, category: "job_description", title: "jd.txt", status: "ready", current_version: 1 },
        { id: 2, category: "cv", title: "cv.txt", status: "ready", current_version: 1 },
      ],
    });
    const onChange = vi.fn();
    render(<DocumentPicker category="job_description" value={null} onChange={onChange} label="JD" />);
    const select = await screen.findByRole("combobox", { name: "JD" });
    // Only the job_description document is offered (not the CV).
    expect(screen.getByRole("option", { name: "jd.txt" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "cv.txt" })).not.toBeInTheDocument();
    await userEvent.selectOptions(select, "1");
    expect(onChange).toHaveBeenCalledWith(1);
  });
});
