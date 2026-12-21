import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { usePracticeAttempt } from "@/lib/practiceAttempt";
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

const check = vi.fn();
const discover = vi.fn();
const create = vi.fn();
const owner = vi.fn();
vi.mock("@/lib/api/client", () => ({
  api: { auth: { me: () => owner() }, interviews: { checkAttempt: (id: string) => check(id), discover: () => discover(),
      admit: async ({ request_id }: { request_id: string }) => ({
        attempt_id: request_id.split(":")[1], state: "ADMITTED", version: 1, allowed_actions: ["CONTINUE"],
      }),
       create: (...args: unknown[]) => create(...args) } },
}));
vi.mock("@/components/auth/AuthProvider", () => ({
  useAuthOptional: () => ({ status: "authenticated", account: { user_id: 7 } }),
}));

const body = { opportunity_id: 5, preparation_context: { target_role: "Analyst", job_description: "Private input" } };
const changed = { opportunity_id: 5, preparation_context: { target_role: "Analyst" } };
const mount = () => renderHook(() => usePracticeAttempt("prepare", 5));
const validation = new ApiError({ status: 422, kind: "validation", code: "validation_error", message: "" });
const success = { session_id: "one" };

beforeEach(() => {
  check.mockReset();
  discover.mockReset().mockResolvedValue({ revision: "a".repeat(64), attempts: [], blocked: false });
  create.mockReset();
  owner.mockReset().mockResolvedValue({ user_id: 7 });
});

it("retains a pending key across remount and a subsequent validation error", async () => {
  create.mockRejectedValueOnce(new Error()).mockRejectedValueOnce(validation).mockResolvedValueOnce(success);
  const a = mount();
  await expect(a.result.current(body)).rejects.toThrow();
  a.unmount();
  const b = mount();
  expect(JSON.stringify(localStorage)).not.toContain("Private input");
  await expect(b.result.current(body)).rejects.toBe(validation);
  await expect(b.result.current(changed)).rejects.toMatchObject({ reason: "different" });
  await expect(b.result.current(body)).resolves.toEqual(success);
  expect(new Set(create.mock.calls.map((c) => c[1].idempotencyKey)).size).toBe(1);
});

it.each([validation, new ApiError({ status: 503, kind: "aiNotConfigured", code: "ai_not_configured", message: "" })])(
  "allows a corrected request after a first definitive refusal", async (failure) => {
    create.mockRejectedValueOnce(failure).mockResolvedValueOnce(success);
    const hook = mount();
    await expect(hook.result.current(body)).rejects.toBe(failure);
    await expect(hook.result.current(changed)).resolves.toEqual(success);
    expect(create.mock.calls[1][1].idempotencyKey).not.toEqual(create.mock.calls[0][1].idempotencyKey);
  },
);

it("does not submit even an identical body for a known uncertain hold", async () => {
  create.mockRejectedValueOnce(new ApiError({ status: 409, kind: "conflict", code: "practice_setup_outcome_uncertain", message: "" }));
  await expect(mount().result.current(body)).rejects.toThrow();
  await expect(mount().result.current(body)).rejects.toMatchObject({ reason: "held" });
  await expect(mount().result.current(changed)).rejects.toMatchObject({ reason: "held" });
  expect(create).toHaveBeenCalledTimes(1);
});

it("blocks stale tabs but permits a deliberate new interview after success", async () => {
  create.mockResolvedValue(success);
  const first = mount(), stale = mount();
  await first.result.current(body);
  await expect(stale.result.current(body)).rejects.toMatchObject({ reason: "different" });
  await mount().result.current(body);
  expect(create).toHaveBeenCalledTimes(2);
  expect(create.mock.calls[1][1].idempotencyKey).not.toEqual(create.mock.calls[0][1].idempotencyKey);
});

it("refuses dispatch when persistence silently fails", async () => {
  const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {});
  try {
    await expect(mount().result.current(body)).rejects.toMatchObject({ reason: "storage" });
    expect(create).not.toHaveBeenCalled();
  } finally { write.mockRestore(); }
});

it("refuses a stale identity before submit", async () => {
  owner.mockResolvedValueOnce({ user_id: 9 });
  await expect(mount().result.current(body)).rejects.toMatchObject({ reason: "account" });
  expect(create).not.toHaveBeenCalled();
});

it("requires a displayed repeat decision after a lost response and never resends withdrawn content", async () => {
  create.mockRejectedValueOnce(new Error()).mockResolvedValueOnce(success);
  const first = mount();
  await expect(first.result.current(body)).rejects.toThrow();
  first.unmount();
  discover.mockResolvedValue({ revision: "b".repeat(64), blocked: false, attempts: [{
    attempt_id: "c".repeat(32), version: 4, state: "READY", session_id: "saved",
    allowed_actions: ["RESUME", "START_ANOTHER"],
  }] });
  const next = mount();
  const early = next.result.current;
  await waitFor(() => expect(next.result.current.recovery?.data?.attempts[0].state).toBe("READY"));
  await expect(early(changed)).rejects.toMatchObject({ reason: "different" });
  expect(create).toHaveBeenCalledTimes(1);
  await next.result.current(changed);
  expect(create).toHaveBeenCalledTimes(2);
  expect(create.mock.calls[1][0]).toEqual(changed);
  expect(create.mock.calls[1][1].idempotencyKey).not.toEqual(create.mock.calls[0][1].idempotencyKey);
});

it("reconciles an obsolete nonce after another device cancels, without replaying preparation", async () => {
  create.mockRejectedValueOnce(new Error()).mockResolvedValueOnce(success);
  const first = mount();
  await expect(first.result.current(body)).rejects.toThrow();
  first.unmount();
  const original = JSON.parse(localStorage.getItem("ask4mo.practice.v1:7:5")!);
  check.mockResolvedValue({ state: "RETIRED", version: 3, attempt_id: "a".repeat(32), allowed_actions: [] });
  const next = mount();
  await expect(next.result.current(changed)).resolves.toEqual(success);
  const bytes = await webcrypto.subtle.digest("SHA-256", new TextEncoder().encode("admit:" + original.key));
  expect(check).toHaveBeenCalledWith("retired-" + Buffer.from(bytes).toString("hex"));
  expect(create.mock.calls[1][0]).toEqual(changed);
  expect(create.mock.calls[1][1].idempotencyKey).not.toEqual(create.mock.calls[0][1].idempotencyKey);
});

it.each(["HELD", "ALLOCATED", "RETIRED"])("never releases pending input on ambiguous %s evidence", async state => {
  create.mockRejectedValueOnce(new Error());
  const first = mount();
  await expect(first.result.current(body)).rejects.toThrow();
  first.unmount();
  const original = JSON.stringify(localStorage);
  check.mockResolvedValue({ state, version: 2, attempt_id: "a".repeat(32), allowed_actions: ["SUPPORT"] });
  await expect(mount().result.current(changed)).rejects.toMatchObject({ reason: "different" });
  expect(create).toHaveBeenCalledTimes(1);
  expect(JSON.stringify(localStorage)).toEqual(original);
});
