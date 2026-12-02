"use client";

/**
 * Client-side authentication context (Capstone P1/E1).
 *
 * Resolves the current account from `GET /auth/me` (the session travels in an
 * HttpOnly cookie sent automatically — never read by JS). Exposes the account, a
 * coarse status and a `refresh()` so pages can update the header after sign-in/out.
 * A 401 means "not signed in" (production); development returns an anonymous or
 * dev-header identity, which we treat as a usable session so local work is friction-free.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api, ApiError } from "@/lib/api/client";
import type { AccountResponse, ResponseDetail } from "@/lib/api/types";

// "unknown" = identity could not be determined (backend unreachable / non-401 error).
// It is deliberately distinct from "unauthenticated" (a definitive 401): the route
// guard must NOT bounce a user to sign-in just because a request failed transiently.
type AuthStatus = "loading" | "authenticated" | "unauthenticated" | "unknown";

interface AuthContextValue {
  account: AccountResponse | null;
  status: AuthStatus;
  /** True when the identity is a real signed-in session (not the dev fallback). */
  isRealSession: boolean;
  /** Presentation depth preference (defaults to brief until the account resolves). */
  responseDetail: ResponseDetail;
  refresh: () => Promise<void>;
  /** Adopt an account the server just returned from a write (e.g. an onboarding step). Newer than any /auth/me still in flight, so a late read cannot revert it. */
  applyAccount: (next: AccountResponse) => void;
  signOut: () => Promise<void>;
  setResponseDetail: (value: ResponseDetail) => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

type AuthIdentity = { userId: number | null };
type PreferenceUpdate = { identity: AuthIdentity; value: ResponseDetail; pending: boolean };

export function AuthProvider({ children }: { children: ReactNode }) {
  const [account, setAccount] = useState<AccountResponse | null>(null);
  const [status, setStatus] = useState<AuthStatus>("loading");

  // Order all identity operations, not just writes. A result may update context
  // only while its generation is current, including failures and effect cleanup.
  const generation = useRef(0);
  // A new identity object invalidates writes even across a same-user re-adoption
  // or logout/sign-in cycle. Same-owner reads do not invalidate preference saves.
  const identity = useRef<AuthIdentity>({ userId: null });
  const preference = useRef<PreferenceUpdate | null>(null);

  const applyAccount = useCallback((next: AccountResponse) => {
    generation.current += 1;
    identity.current = { userId: next.user_id };
    preference.current = null;
    setAccount(next);
    setStatus("authenticated");
  }, []);

  const refresh = useCallback(async () => {
    const operation = ++generation.current;
    // Capture pendingness now: a read overlapping a save must preserve its
    // acknowledgement in either completion order. A later read reconciles freely.
    const overlapsPreference = preference.current?.pending === true;
    try {
      const me = await api.auth.me();
      if (operation !== generation.current) return;
      if (identity.current.userId !== me.user_id) {
        identity.current = { userId: me.user_id };
        preference.current = null;
      }
      const saved = preference.current;
      setAccount(overlapsPreference && saved?.identity === identity.current
        ? { ...me, response_detail: saved.value }
        : me);
      if (!overlapsPreference) preference.current = null;
      setStatus("authenticated");
    } catch (err) {
      if (operation !== generation.current) return;
      identity.current = { userId: null };
      preference.current = null;
      setAccount(null);
      if (err instanceof ApiError && err.status === 401) {
        // Definitive: not signed in → the guard may redirect to sign in.
        setStatus("unauthenticated");
      } else {
        // Transient/network/unknown: do NOT lock the user out. The server still
        // enforces authorization on every protected call, so rendering is safe.
        setStatus("unknown");
      }
    }
  }, []);

  const setResponseDetail = useCallback(async (value: ResponseDetail) => {
    if (identity.current.userId === null) return;
    generation.current += 1;
    const operation: PreferenceUpdate = { identity: identity.current, value, pending: true };
    preference.current = operation;
    // Optimistic local update, then persist server-side; refresh reconciles on error.
    setAccount((prev) => (prev ? { ...prev, response_detail: value } : prev));
    try {
      const updated = await api.auth.updatePreferences({ response_detail: value });
      if (preference.current !== operation || identity.current !== operation.identity) return;
      if (updated.user_id !== operation.identity.userId) throw new Error("Preference owner mismatch.");
      operation.pending = false;
      operation.value = updated.response_detail;
      // A preference acknowledgement owns this field only, not newer account
      // metadata obtained by a same-owner refresh. It never establishes identity.
      setAccount((prev) => prev && prev.user_id === operation.identity.userId
        ? { ...prev, response_detail: updated.response_detail }
        : prev);
    } catch {
      if (preference.current !== operation || identity.current !== operation.identity) return;
      preference.current = null;
      await refresh();
    }
  }, [refresh]);

  const signOut = useCallback(async () => {
    // Invalidate reads immediately, before the logout request can settle. Clear
    // locally now; its completion must not erase a subsequently adopted identity.
    generation.current += 1;
    identity.current = { userId: null };
    preference.current = null;
    setAccount(null);
    setStatus("unauthenticated");
    try {
      await api.auth.logout();
    } catch {
      // Ignore — a failed logout still clears local state; the cookie is server-managed.
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => {
      generation.current += 1;
      identity.current = { userId: null };
      preference.current = null;
    };
  }, [refresh]);

  const value = useMemo<AuthContextValue>(
    () => ({
      account,
      status,
      isRealSession: account?.auth_method === "session",
      responseDetail: account?.response_detail ?? "brief",
      refresh,
      applyAccount,
      signOut,
      setResponseDetail,
    }),
    [account, status, refresh, applyAccount, signOut, setResponseDetail],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return ctx;
}

/**
 * Non-throwing accessor for components that can render outside a provider (e.g. an
 * agent message rendered in isolation in a unit test). In the running app the shell
 * always provides the context, so this returns the real value there. Returns null
 * when no provider is mounted — callers supply their own safe default.
 */
export function useAuthOptional(): AuthContextValue | null {
  return useContext(AuthContext);
}
