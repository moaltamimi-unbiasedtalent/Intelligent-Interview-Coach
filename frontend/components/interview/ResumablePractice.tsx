"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useAuthOptional } from "@/components/auth/AuthProvider";
import { useI18n } from "@/components/i18n/I18nProvider";
import { ErrorState, LoadingState } from "@/components/ui/States";
import Link from "@/components/ui/VerifiedLink";
import { api } from "@/lib/api/client";
import { ApiError, stateKeyForError } from "@/lib/api/errors";
import type { ActiveSessionSummary } from "@/lib/api/types";

// The server alone decides resumability and excludes unresolved setup holds.
// Validate the existing metadata contract; never infer recovery from a payload.
const STATES = new Set([
  "STRATEGY_READY", "INTERVIEW_IN_PROGRESS", "AWAITING_ANSWER", "EVALUATING",
  "INTERVIEW_COMPLETE", "ERROR", "BRANCH_AWAITING_ANSWER", "BRANCH_EVALUATING",
]);

export function parseResumableSessions(value: unknown): ActiveSessionSummary[] | null {
  if (!value || typeof value !== "object" || !Array.isArray((value as { sessions?: unknown }).sessions)) return null;
  const result: ActiveSessionSummary[] = [];
  const ids = new Set<string>();
  for (const item of (value as { sessions: unknown[] }).sessions) {
    if (!item || typeof item !== "object") return null;
    const s = item as Partial<ActiveSessionSummary>;
    if (typeof s.session_id !== "string" || !s.session_id.trim() || s.session_id.length > 512 ||
        /[\u0000-\u001f\u007f]/.test(s.session_id) || ids.has(s.session_id) ||
        typeof s.state !== "string" || !STATES.has(s.state) ||
        !Number.isSafeInteger(s.question_number) || (s.question_number ?? -1) < 0 ||
        (s.questions_planned != null && (!Number.isSafeInteger(s.questions_planned) || s.questions_planned < 1)) ||
        (s.target_role != null && typeof s.target_role !== "string") ||
        (s.updated_at != null && (typeof s.updated_at !== "string" || !Number.isFinite(Date.parse(s.updated_at))))) return null;
    try {
      // Reject unencodable UTF-16 before rendering. Never replace or normalize
      // an identifier: the exact saved identity must survive navigation.
      encodeURIComponent(s.session_id);
    } catch {
      return null;
    }
    ids.add(s.session_id);
    // Copy only approved summary fields, even if a malformed API adds content.
    result.push({ session_id: s.session_id, state: s.state, question_number: s.question_number!,
      questions_planned: s.questions_planned, target_role: s.target_role, updated_at: s.updated_at });
  }
  return result;
}

export function ResumablePractice() {
  const auth = useAuthOptional();
  if (auth?.status !== "authenticated" || !auth.account) return null;
  return <OwnedSessions key={auth.account.user_id} />;
}

function OwnedSessions() {
  const { t, formatDate } = useI18n();
  const [sessions, setSessions] = useState<ActiveSessionSummary[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);

  const load = useCallback(() => {
    // All requests here are GETs. A retry invalidates the prior read even if its
    // transport ignores abort. No POST, recovery or generation path is exposed.
    if (inFlight.current && !controller.current?.signal.aborted) return;
    controller.current?.abort();
    const next = new AbortController();
    controller.current = next;
    inFlight.current = true;
    setLoading(true);
    void (async () => {
      try {
        const data = parseResumableSessions(await api.interviews.listActive({ signal: next.signal }));
        if (next.signal.aborted) return;
        if (data === null) throw new ApiError({ kind: "server", status: 200, code: "invalid_session_summary", message: "invalid_session_summary" });
        setSessions(data);
        setError(null);
      } catch (e) {
        if (next.signal.aborted) return;
        setSessions(null);
        setError(e instanceof ApiError ? e : new ApiError({ kind: "unknown", status: null, code: "unknown", message: "session_summary_read_failed" }));
      } finally {
        if (!next.signal.aborted) {
          inFlight.current = false;
          setLoading(false);
        }
      }
    })();
  }, []);

  useEffect(() => {
    load();
    return () => controller.current?.abort();
  }, [load]);

  return (
    <section className="mb-6 space-y-3" aria-label={t("home.continuePractice")} data-testid="resumable-practice">
      <h2 className="text-lg font-semibold">{t("home.continuePractice")}</h2>
      {loading ? <LoadingState label={t("common.loading")} /> : null}
      {error ? <ErrorState variant="section" message={t(stateKeyForError(error.kind))} requestId={error.requestId}
        retrying={loading} onRetry={load} /> : null}
      {!loading && !error && sessions?.length === 0 ? <p className="text-sm text-muted">{t("states.empty")}</p> : null}
      {!loading && !error && sessions && sessions.length > 0 ? (
        <ul className="grid gap-3">
          {sessions.map((s) => (
            <li key={s.session_id}>
              <Link href={`/practice?session=${encodeURIComponent(s.session_id)}`} prefetch={false}
                className="block rounded-lg border border-border bg-surface p-4 hover:bg-surface-2">
                <span className="font-medium">{s.target_role || t("practice.interviewPracticeTitle")}</span>
                {s.questions_planned != null ? <span className="ml-2 text-sm text-muted">
                  {t("home.questionsProgress", { done: Math.min(s.question_number, s.questions_planned), total: s.questions_planned })}
                </span> : null}
                {s.updated_at ? <span className="ml-2 text-sm text-muted">{formatDate(s.updated_at)}</span> : null}
              </Link>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
