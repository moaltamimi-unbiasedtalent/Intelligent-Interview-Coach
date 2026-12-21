import { act, render, screen, waitFor } from "@testing-library/react";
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

const chat = vi.fn();
const get = vi.fn();
const options = vi.fn();
const create = vi.fn();
const push = vi.fn();
let query = "";
let owner = 1;
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams(query),
}));
vi.mock("@/components/auth/AuthProvider", () => ({
  useAuthOptional: () => owner ? { status: "authenticated", account: { user_id: owner } } : { status: "unknown" },
}));
vi.mock("@/lib/api/client", () => ({
  api: { auth: { me: async () => ({ user_id: 1 }) },
    career: {
      chat: (...a: unknown[]) => chat(...a),
      jobAnalysis: vi.fn(),
      gapAnalysis: vi.fn(),
      preparationPlan: vi.fn(),
      questions: vi.fn(),
    },
    opportunities: { get: (...a: unknown[]) => get(...a) },
    interviews: { discover: async () => ({ revision: "a".repeat(64), attempts: [], blocked: false }),
      admit: async ({ request_id }: { request_id: string }) => ({
        attempt_id: request_id.split(":")[1], state: "ADMITTED", version: 1, allowed_actions: ["CONTINUE"],
      }),
       create: (...a: unknown[]) => create(...a), options: () => options(), get: vi.fn() },
  },
}));

import { PrepareWorkspace } from "@/components/preparation/PrepareWorkspace";

const grounded = {
  answer: "Focus on executive communication and commercial ownership.",
  citations: [],
  sources: [{ title: "O*NET Product manager", source_url: "https://onet" }],
  tools: [],
  input_flagged: false,
  has_evidence: true,
  preparation_available: true,
};

afterEach(() => {
  vi.clearAllMocks();
  query = "";
  owner = 1;
});

const product = { id: 1, target_role: "Product manager", company_name: "Northwind" };
const freight = { id: 2, target_role: "Logistics coordinator" };
const levels = { career_levels: ["entry", "senior"] };
const launch = () => screen.getByRole("button", { name: /Start interview practice/i });

describe("Selected preparation", () => {
  it("keeps plain Prepare available but never reads a selection with unknown identity", async () => {
    owner = 0;
    const view = render(<PrepareWorkspace />);
    expect(screen.getByLabelText("Ask the coach")).toBeVisible();
    query = "opportunity=1";
    view.rerender(<PrepareWorkspace />);
    expect(screen.queryByLabelText("Ask the coach")).toBeNull();
    expect(get).not.toHaveBeenCalled();
    owner = 1;
    get.mockResolvedValueOnce(product);
    options.mockResolvedValue(levels);
    view.rerender(<PrepareWorkspace />);
    expect(await screen.findByLabelText("Target role")).toHaveValue(product.target_role);
    owner = 0;
    view.rerender(<PrepareWorkspace />);
    expect(screen.queryByText(product.target_role)).toBeNull();
    expect(screen.queryByLabelText("Target role")).toBeNull();
  });

  it("consumes the Home goal once and never carries it to a new selection or owner", async () => {
    chat.mockResolvedValueOnce(grounded);
    const draft = { source: "home", action: "start", goal: "Prepare my launch" } as const;
    const view = render(<PrepareWorkspace initialDraft={draft} />);
    await screen.findByText(/executive communication/i);
    query = "opportunity=1";
    get.mockResolvedValueOnce(product);
    options.mockResolvedValue(levels);
    view.rerender(<PrepareWorkspace initialDraft={draft} />);
    await screen.findByLabelText("Target role");
    owner = 2;
    query = "";
    view.rerender(<PrepareWorkspace initialDraft={draft} />);
    expect(chat).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Ask the coach")).toHaveValue("");
    expect(screen.queryByText(draft.goal)).toBeNull();
  });

  it("discards a late coach response when the selected account changes", async () => {
    let finish!: (value: typeof grounded) => void;
    chat.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    query = "opportunity=1";
    get.mockResolvedValueOnce(product).mockRejectedValueOnce({ status: 404 });
    options.mockResolvedValue(levels);
    const view = render(<PrepareWorkspace />);
    await userEvent.type(await screen.findByLabelText("Ask the coach"), "Help?");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(JSON.parse(JSON.stringify(chat.mock.calls[0][0]))).toEqual({ question: "Help?" });
    owner = 2;
    view.rerender(<PrepareWorkspace />);
    await act(async () => finish(grounded));
    expect(await screen.findByText("This opportunity could not be found.")).toBeVisible();
    expect(screen.queryByText(/executive communication/i)).toBeNull();
    expect(screen.queryByText("Help?")).toBeNull();
  });

  it("discards out-of-order reads, edits and chat state across selections and accounts", async () => {
    let finish!: (value: typeof product) => void;
    get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; })).mockResolvedValueOnce(freight);
    options.mockResolvedValue(levels);
    query = "opportunity=1";
    const view = render(<PrepareWorkspace />);
    const signal = get.mock.calls[0][1].signal;
    query = "opportunity=2";
    view.rerender(<PrepareWorkspace />);
    expect(signal.aborted).toBe(true);
    const role = await screen.findByLabelText("Target role");
    expect(role).toHaveValue(freight.target_role);
    await userEvent.type(role, " II");
    await userEvent.type(screen.getByLabelText("Ask the coach"), "Private draft");
    await act(async () => finish(product));
    expect(role).toHaveValue("Logistics coordinator II");
    expect(screen.getByTestId("journey-rail").querySelector('a[href="/practice?opportunity=2"]')).toBeTruthy();
    get.mockRejectedValueOnce({ status: 404 });
    owner = 2;
    view.rerender(<PrepareWorkspace />);
    expect(screen.queryByDisplayValue("Private draft")).toBeNull();
    expect(screen.queryByText(/Logistics/)).toBeNull();
    expect(await screen.findByText("This opportunity could not be found.")).toBeVisible();
    expect(get).toHaveBeenCalledTimes(3);
    expect(create).not.toHaveBeenCalled();
    expect(chat).not.toHaveBeenCalled();
  });

  it.each(["", "0", "-1", "1.5", "1e2", "02", "9007199254740992", "1&opportunity=2"])(
    "rejects ambiguous or invalid selection %s without loading or submitting", (id) => {
      query = "opportunity=" + id;
      render(<PrepareWorkspace initialDraft={{ source: "home", action: "start", goal: "Earlier goal" }} />);
      expect(screen.getByText("This opportunity could not be found.")).toBeVisible();
      expect(get).not.toHaveBeenCalled();
      expect(chat).not.toHaveBeenCalled();
      expect(create).not.toHaveBeenCalled();
    },
  );

  it("refuses a mismatched response and retries only the read", async () => {
    query = "opportunity=1";
    get.mockResolvedValueOnce(freight).mockResolvedValueOnce(product);
    options.mockResolvedValue(levels);
    render(<PrepareWorkspace />);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("Target role")).toHaveValue(product.target_role);
    expect(get).toHaveBeenCalledTimes(2);
    expect(chat).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
  });

  it("keeps candidate edits, sends only explicit chat context and refuses invalid launch options", async () => {
    query = "opportunity=1";
    get.mockResolvedValueOnce(product);
    options.mockResolvedValueOnce({ career_levels: [""] }).mockResolvedValueOnce(levels);
    chat.mockResolvedValueOnce(grounded);
    render(<PrepareWorkspace />);
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByRole("button", { name: /Start interview practice/i })).toBeNull();
    await userEvent.click(retry);
    const role = await screen.findByLabelText("Target role");
    await userEvent.type(role, " II");
    await userEvent.click(screen.getByRole("button", { name: /Add context/ }));
    await userEvent.type(document.getElementById("ctx-jd")!, "Actual supplied JD");
    await userEvent.type(document.getElementById("ctx-bg")!, "Candidate input");
    await userEvent.type(screen.getByLabelText("Ask the coach"), "What matters?");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(chat.mock.calls[0][0]).toEqual({
      question: "What matters?", job_description: "Actual supplied JD", candidate_background: "Candidate input",
    });
    expect(role).toHaveValue("Product manager II");
    expect(launch()).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Industry or sector"), "Software");
    expect(launch()).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("Career level"), "entry");
    let finish!: (value: object) => void;
    create.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await userEvent.dblClick(launch());
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0][0]).toMatchObject({
      opportunity_id: 1, career_level: "entry", industry_or_sector: "Software",
      preparation_context: { target_role: "Product manager II", job_description: "Actual supplied JD", company_context: "Northwind" },
    });
    expect(create.mock.calls[0][0]).not.toHaveProperty("use_candidate_evidence");
    expect(create.mock.calls[0][0].preparation_context.seniority).toBeUndefined();
    expect(create.mock.calls[0][1].idempotencyKey).toMatch(/^prepare-setup:/);
    await act(async () => finish({ session_id: "one" }));
    expect(push).toHaveBeenCalledWith("/practice?session=one");
  });
});

describe("Prepare workspace", () => {
  it("submits a typed request and renders the grounded response + sources", async () => {
    chat.mockResolvedValue(grounded);
    render(<PrepareWorkspace />);
    await userEvent.type(
      screen.getByLabelText("Ask the coach"),
      "What should I focus on?",
    );
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));

    expect(chat).toHaveBeenCalledWith(
      expect.objectContaining({ question: "What should I focus on?" }),
      expect.objectContaining({ signal: expect.anything() }),
    );
    expect(await screen.findByText(/executive communication/i)).toBeInTheDocument();
    // Citations/sources render (candidate-facing "Career evidence").
    expect(screen.getByText(/Career evidence: 1 source/i)).toBeInTheDocument();
  });

  it("renders the insufficient-evidence state without fabricating an answer", async () => {
    chat.mockResolvedValue({ ...grounded, has_evidence: false, sources: [] });
    render(<PrepareWorkspace />);
    await userEvent.type(screen.getByLabelText("Ask the coach"), "obscure question");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(
      await screen.findByText(/don’t have enough reliable evidence/i),
    ).toBeInTheDocument();
  });

  it("shows no fabricated readiness score and no chain-of-thought", async () => {
    chat.mockResolvedValue(grounded);
    const { container } = render(<PrepareWorkspace />);
    await userEvent.type(screen.getByLabelText("Ask the coach"), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    await screen.findByText(/executive communication/i);
    const text = container.textContent || "";
    expect(text).not.toMatch(/\b\d{1,3}\s*%/); // no fake percentage readiness
    expect(text.toLowerCase()).not.toContain("thinking");
    expect(text.toLowerCase()).not.toContain("chain-of-thought");
    expect(text.toLowerCase()).not.toContain("reasoning");
  });

  it("Start practice is disabled until a target role exists", () => {
    render(<PrepareWorkspace />);
    expect(
      screen.getByRole("button", { name: /Start interview practice/i }),
    ).toBeDisabled();
  });

  it("uses safe observable activity text while waiting (never 'thinking')", async () => {
    let resolve: (v: unknown) => void = () => {};
    chat.mockImplementation(() => new Promise((r) => (resolve = r)));
    render(<PrepareWorkspace />);
    await userEvent.type(screen.getByLabelText("Ask the coach"), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(screen.getByText(/Mo is checking relevant career evidence/i)).toBeInTheDocument();
    resolve(grounded);
    await waitFor(() => expect(screen.queryByText(/Mo is checking relevant career evidence/i)).not.toBeInTheDocument());
  });
});

it("withdraws superseded context even if the earlier coaching response finishes late", async () => {
  query = "opportunity=1";
  get.mockResolvedValue(product);
  options.mockResolvedValue(levels);
  let deliver!: (value: typeof grounded) => void;
  chat.mockReturnValueOnce(new Promise((resolve) => { deliver = resolve; }));
  create.mockResolvedValueOnce({ session_id: "edited" });
  render(<PrepareWorkspace />);
  await userEvent.type(await screen.findByLabelText("Target role"), " II");
  await userEvent.click(screen.getByRole("button", { name: /Add context/ }));
  const jd = document.getElementById("ctx-jd")!;
  await userEvent.type(jd, "Original");
  await userEvent.type(screen.getByLabelText("Ask the coach"), "Prepare");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await userEvent.clear(jd);
  await userEvent.type(jd, "Replacement");
  await act(async () => deliver(grounded));
  await userEvent.type(screen.getByLabelText("Industry or sector"), "Software");
  await userEvent.selectOptions(screen.getByLabelText("Career level"), "entry");
  await userEvent.click(launch());
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  expect(create.mock.calls[0][0].preparation_context.job_description).toBeUndefined();
  expect(create.mock.calls[0][0].preparation_context.target_role).toBe("Product manager II");
});
