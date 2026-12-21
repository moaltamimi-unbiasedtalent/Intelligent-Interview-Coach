import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { api } from "@/lib/api/client";
import { ApiError, stateKeyForError } from "@/lib/api/errors";
import type { CreateInterviewRequest, PracticeOperation, PracticeSnapshot } from "@/lib/api/types";
import { useAuthOptional } from "@/components/auth/AuthProvider";

type RecordState = "pending" | "held" | "rejected" | "done";
type Attempt = { key: string; digest: string; state: RecordState };
type Entry = "prepare" | "practice";

export class PracticeBlocked extends Error {
  constructor(readonly reason: "held" | "different" | "storage" | "account" | "busy" | "reported") {
    super(reason);
  }
}

export function practiceErrorKey(error: unknown) {
  if (error instanceof PracticeBlocked) {
    if (error.reason === "reported") return ""; // The recovery panel owns this operation-specific alert.
    if (error.reason === "account") return "states.sessionExpired";
    if (error.reason === "busy") return "states.conflict";
    if (error.reason === "different") return "opportunity.viewHistory";
    return "support.contactCta";
  }
  if (error instanceof ApiError) {
    if (error.code === "practice_setup_outcome_uncertain") return "support.contactCta";
    return stateKeyForError(error.kind);
  }
  return "states.networkError";
}

function read(slot: string): Attempt | null {
  const value = localStorage.getItem(slot);
  if (value === null) return null;
  const item = JSON.parse(value);
  if (!item || typeof item.key !== "string" || !/^(practice|prepare)-setup:[0-9a-f]{32}$/.test(item.key)
    || typeof item.digest !== "string" || !/^[0-9a-f]{64}$/.test(item.digest)
    || !["pending", "held", "rejected", "done"].includes(item.state)) {
    throw new PracticeBlocked("storage");
  }
  return item;
}

function write(slot: string, attempt: Attempt) {
  const value = JSON.stringify(attempt);
  localStorage.setItem(slot, value);
  if (localStorage.getItem(slot) !== value) throw new PracticeBlocked("storage");
}

const hex = (bytes: Uint8Array) => Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join("");

// The builders supply a fixed field order. Bind to the actual JSON wire body,
// including explicit consent and ordered lists. Never store that body.
async function fingerprint(key: string, body: CreateInterviewRequest) {
  const input = new TextEncoder().encode(key + "\n" + JSON.stringify(body));
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", input)));
}

// Only a FIRST response from a known pre-allocation guard is safe to release.
// An invalid replay can be rejected before the server looks up an existing key.
function refused(e: unknown) {
  return e instanceof ApiError && (
    (e.status === 422 && e.code === "validation_error") ||
    (e.status === 503 && e.code === "ai_not_configured") ||
    (e.status === 404 && e.code === "not_found")
  );
}

function validate(snapshot: PracticeSnapshot) {
  if (!snapshot || !/^[0-9a-f]{64}$/.test(snapshot.revision) || typeof snapshot.blocked !== "boolean" ||
      !Array.isArray(snapshot.attempts) || snapshot.attempts.some((a) =>
        !a || !/^[0-9a-f]{32}$/.test(a.attempt_id) || !Number.isSafeInteger(a.version) || a.version < 1 ||
        !Array.isArray(a.allowed_actions) ||
        !["ADMITTED", "ALLOCATED", "DISPATCHING", "HELD", "READY", "COMPLETED"].includes(a.state) ||
        (a.state === "READY" && !/^[a-zA-Z0-9_-]{1,64}$/.test(a.session_id ?? "")) ||
        (a.state === "COMPLETED" && (!Number.isSafeInteger(a.report_id) || !a.report_id || a.report_id < 1)))) {
    throw new PracticeBlocked("storage");
  }
  return snapshot;
}

async function retirementHandle(key: string) {
  const nonce = new TextEncoder().encode("admit:" + key);
  return "retired-" + hex(new Uint8Array(await crypto.subtle.digest("SHA-256", nonce)));
}

function retired(a: PracticeOperation, version = 1) {
  return a?.state === "RETIRED" && /^[0-9a-f]{32}$/.test(a.attempt_id) &&
    Number.isSafeInteger(a.version) && a.version > version &&
    Array.isArray(a.allowed_actions) && !a.allowed_actions.length &&
    a.session_id == null && a.report_id == null;
}

type View = { slot: string; initial: string | null; snapshot: Promise<PracticeSnapshot | null>; serial: number; confirmed?: PracticeOperation };
type Display = { view: View; data: PracticeSnapshot | null };

export function usePracticeAttempt(entry: Entry, opportunityId?: number | null) {
  const auth = useAuthOptional();
  const owner = auth?.status === "authenticated" ? auth.account?.user_id : undefined;
  const slot = "ask4mo.practice.v1:" + owner + ":" + (opportunityId ?? "none");
  const current = useRef<View | null>(null);
  const [interruption, setInterruption] = useState<{ view: View; id: string; message: string }>();
  const [shown, show] = useState<Display | null>(null);
  const refresh = useCallback((view: View) => {
    const serial = ++view.serial;
    view.snapshot = api.interviews.discover(opportunityId).then(validate).catch(() => null);
    void view.snapshot.then((data) => {
      if (current.current === view && serial === view.serial) show({ view, data });
    });
  }, [opportunityId]);

  useLayoutEffect(() => {
    if (!owner || !Number.isSafeInteger(owner) || owner < 1) return;
    let initial = null;
    try {
      const observed = read(slot);
      if (observed?.state === "done") initial = observed.key;
    } catch { /* Server discovery remains available without browser storage. */ }
    const view = { slot, initial, snapshot: Promise.resolve(null), serial: 0 };
    current.current = view;
    refresh(view);
    return () => { current.current = null; };
  }, [owner, slot, refresh]);

  const create = async (body: CreateInterviewRequest, signal?: AbortSignal, onAdmitted?: (id: string) => void,
    onAmbiguous?: (handle: string) => void) => {
    const view = current.current;
    if (!owner || !Number.isSafeInteger(owner) || owner < 1 ||
        (body.opportunity_id ?? null) !== (opportunityId ?? null)) throw new PracticeBlocked("account");
    if (!view || view.slot !== slot || !navigator.locks || !crypto.subtle) throw new PracticeBlocked("storage");
    const active = () => current.current === view && !signal?.aborted;
    try {
      return await navigator.locks.request(slot, { ifAvailable: true }, async (lock) => {
        if (!lock) throw new PracticeBlocked("busy");
        const observed = view.snapshot;
        const snapshot = await observed;
        if (!snapshot || !active() || observed !== view.snapshot) throw new PracticeBlocked("storage");
        if (snapshot.blocked) throw new PracticeBlocked("held");
        let old: Attempt | null = null;
        let unavailable = false;
        try { old = read(slot); } catch (e) {
          if (!(e instanceof DOMException) || e.name !== "SecurityError") throw e;
          unavailable = true;
        }
        if (old?.state === "held") throw new PracticeBlocked("held");
        if (old?.state === "done" && old.key !== view.initial) throw new PracticeBlocked("different");
        // A lost response can leave the browser pending after the server has
        // finished. Only a deliberate repeat on the displayed revision may
        // replace it. A click made before discovery completed is not consent.
        const repeat = snapshot.attempts.some(a => a.allowed_actions.includes("START_ANOTHER")) &&
          snapshot.attempts.every(a => a.state === "READY" || a.state === "COMPLETED");
        if (repeat && (shown?.view !== view || shown.data !== snapshot)) throw new PracticeBlocked("different");
        // Older pending records predate the server response and contain no
        // attempt id. Only an exact owner-scoped tombstone can release one.
        // Never clear a slot during cancellation (another tab may own it).
        if (old?.state === "pending" && !snapshot.attempts.length) {
          const handle = await retirementHandle(old.key);
          if (!active() || (await api.auth.me({ signal })).user_id !== owner || !active()) {
            throw new PracticeBlocked("account");
          }
          let marker: PracticeOperation | undefined;
          try { marker = await api.interviews.checkAttempt(handle, { signal }); }
          catch { /* No positive proof. Preserve the existing exact-input replay fence. */ }
          if (marker && retired(marker)) old = null;
        }
        const replay = !repeat && old?.state === "pending" ? old : null;
        const key = replay ? replay.key : entry + "-setup:" + hex(crypto.getRandomValues(new Uint8Array(16)));
        const digest = await fingerprint(key, body);
        if (replay && replay.digest !== digest) throw new PracticeBlocked("different");
        const wire = new TextEncoder().encode(JSON.stringify(body));
        const fingerprintHex = hex(new Uint8Array(await crypto.subtle.digest("SHA-256", wire)));
        const verify = async () => {
          if (!active() || (await api.auth.me({ signal })).user_id !== owner || !active()) {
            throw new PracticeBlocked("account");
          }
        };
        await verify();
        if (observed !== view.snapshot) throw new PracticeBlocked("different");
        const save = (state: RecordState) => { if (!unavailable) write(slot, { key, digest, state }); };
        save("pending");
        let admitted: string | undefined;
        try {
          const operation = await api.interviews.admit({
            request_id: key, origin: entry, fingerprint: fingerprintHex, revision: snapshot.revision,
            ...(opportunityId != null ? { opportunity_id: opportunityId } : {}),
          }, { signal });
          await verify();
          if (!/^[0-9a-f]{32}$/.test(operation.attempt_id)) throw new PracticeBlocked("storage");
          if (operation.state === "READY" && operation.allowed_actions.includes("RESUME") &&
              /^[a-zA-Z0-9_-]{1,64}$/.test(operation.session_id ?? "")) {
            save("done");
            return { session_id: operation.session_id! };
          }
          if (operation.state === "HELD") throw new PracticeBlocked("held");
          if (!["ADMITTED", "ALLOCATED"].includes(operation.state) ||
              !operation.allowed_actions.includes("CONTINUE")) throw new PracticeBlocked("busy");
          admitted = operation.attempt_id;
          // The server-issued identity, never the tab's admission nonce or a list position.
          onAdmitted?.(admitted);
          const idempotencyKey = entry + "-setup:" + operation.attempt_id;
          const result = await api.interviews.create(body, signal ? { idempotencyKey, signal } : { idempotencyKey });
          await verify();
          if (!result?.session_id) throw new PracticeBlocked("account");
          save("done");
          return result;
        } catch (e) {
          if (active()) {
            if (e instanceof ApiError && e.code === "practice_setup_outcome_uncertain") save("held");
            else if (!replay && refused(e)) save("rejected");
            else if (!admitted && !replay && e instanceof ApiError && e.status === 409) save("rejected");
            else if (!admitted && onAmbiguous && e instanceof ApiError &&
                ["unreachable", "offline", "server", "unavailable"].includes(e.kind)) {
              // No server id was returned. Keep only a read-only, one-way lookup handle.
              const handle = await retirementHandle(key);
              if (active()) onAmbiguous(handle);
            }
            refresh(view);
            // Keep a recoverable Practice error with its Cancel control, so
            // retirement removes the alert even without leaving this page.
            if (entry === "practice" && admitted && e instanceof ApiError &&
                (e.kind === "server" || e.kind === "unreachable" || e.kind === "offline" || e.kind === "unavailable")) {
              const pending = (await view.snapshot)?.attempts.find(a => a.attempt_id === admitted);
              if (active() && pending?.state === "ALLOCATED" && pending.allowed_actions.includes("RETIRE")) {
                setInterruption({ view, id: admitted, message: practiceErrorKey(e) });
                throw new PracticeBlocked("reported");
              }
            }
          }
          throw e;
        }
      });
    } catch (e) {
      if (e instanceof ApiError || e instanceof PracticeBlocked) throw e;
      throw new PracticeBlocked("storage");
    }
  };

  const sameOwner = async (view: View) => current.current === view && !!owner &&
    (await api.auth.me()).user_id === owner && current.current === view;

  const recovery = shown && shown.view.slot === slot && shown.view === current.current ? {
    data: shown.data,
    refresh: () => { if (shown.view === current.current) refresh(shown.view); },
    // A list can exclude an operation for several reasons. Require separate
    // terminal proof, scoped to the same customer and discovery generation.
    verifyRetirement: async (operation: PracticeOperation, handle?: string) => {
      const view = shown.view;
      const snapshot = view.snapshot;
      const data = await snapshot;
      if (!data || data.attempts.some(a => a.attempt_id === operation.attempt_id) ||
          view.snapshot !== snapshot || !await sameOwner(view)) return false;
      const proof = !handle && view.confirmed?.attempt_id === operation.attempt_id
        ? view.confirmed : await api.interviews.checkAttempt(handle ?? operation.attempt_id);
      return retired(proof, operation.version) && proof.attempt_id === operation.attempt_id &&
        proof.version === operation.version + 1 && await sameOwner(view) && view.snapshot === snapshot;
    },
    view: shown.view,
    interruption: interruption?.view === shown.view ? interruption : undefined,
    retire: async (operation: PracticeOperation, onConfirmed?: () => void) => {
      const view = shown.view;
      if (!await sameOwner(view)) return false;
      const id = operation.attempt_id;
      // Retirement is one journal transition. Only a lost acknowledgement
      // permits readback. A contradictory acknowledgement is not proof.
      let response: PracticeOperation;
      try {
        response = await api.interviews.retireAttempt(id, operation.version);
      } catch {
        // Lost acknowledgement or a concurrent cancellation. Read only.
        if (!await sameOwner(view)) return false;
        response = await api.interviews.checkAttempt(id);
      }
      if (!retired(response, operation.version) || response.attempt_id !== id ||
          response.version !== operation.version + 1 || !await sameOwner(view)) return false;
      view.confirmed = response;
      onConfirmed?.();
      refresh(view);
      const refreshed = view.snapshot;
      const data = await refreshed;
      return current.current === view && view.snapshot === refreshed && !!data &&
        !data.attempts.some(a => a.attempt_id === id);
    },
  } : null;
  return Object.assign(create, { recovery });
}
