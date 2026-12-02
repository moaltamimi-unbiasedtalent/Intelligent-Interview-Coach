"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "@/components/ui/VerifiedLink"; // soft-navigation loss recovery (see lib/navigation/verified.ts)
import { api } from "@/lib/api/client";
import { ApiError, stateKeyForError } from "@/lib/api/errors";
import { useI18n } from "@/components/i18n/I18nProvider";
import { PageHeader } from "@/components/layout/PageHeader";
import { Card, CardBody } from "@/components/ui/Card";
import { ButtonLink } from "@/components/ui/Button";
import { EmptyState, EmptyStateIllustration, ErrorState, LoadingState } from "@/components/ui/States";
import { HistoryAccessNotice } from "@/components/plan/HistoryAccessNotice";
import type { HistoryAccess } from "@/lib/api/types";
import { useAuthOptional } from "@/components/auth/AuthProvider";
import { ResumablePractice } from "./ResumablePractice";

/** User-scoped interview history from /history/interviews. In-place recoverable (P10B-W9.2). */
export function HistoryClient() {
  const auth = useAuthOptional();
  const { t } = useI18n();
  // Remount both read resources on an identity change. Old-account content must
  // disappear during render, before effect cleanup or the next read completes.
  if (auth?.status === "unknown") {
    return <IdentityRecovery refresh={auth.refresh} />;
  }
  if (auth?.status !== "authenticated" || !auth.account) {
    return <LoadingState label={t("states.checkingSession")} />;
  }
  return <HistoryForOwner key={auth.account.user_id} />;
}

function IdentityRecovery({ refresh }: { refresh: () => Promise<void> }) {
  const { t } = useI18n();
  const [retrying, setRetrying] = useState(false);
  const pending = useRef(false);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const retry = () => {
    if (pending.current) return;
    pending.current = true;
    setRetrying(true);
    void (async () => {
      try {
        // AuthProvider owns the result: refresh resolves even when it leaves
        // identity unknown. Only an explicit click retries this read.
        await refresh();
      } catch {
        // Unexpected rejection remains the same safe, recoverable state.
      } finally {
        pending.current = false;
        if (mounted.current) setRetrying(false);
      }
    })();
  };

  return (
    <section>
      <PageHeader eyebrow={t("history.eyebrow")} title={t("history.title")} description={t("history.description")} />
      <ErrorState message={t("states.genericError")} retrying={retrying} onRetry={retry} />
    </section>
  );
}

function HistoryForOwner() {
  const { t, formatDate } = useI18n();
  const [rows, setRows] = useState<Array<Record<string, unknown>> | null>(null);
  const [access, setAccess] = useState<HistoryAccess | undefined>(undefined);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [error, setError] = useState<ApiError | null>(null);
  const [retrying, setRetrying] = useState(false);
  const ctrlRef = useRef<AbortController | null>(null);

  // Safe re-runnable GET: aborts any in-flight load (latest wins; a stale response can never
  // overwrite a newer success), and never replays a write.
  const load = useCallback((isRetry = false) => {
    ctrlRef.current?.abort();
    const ctrl = new AbortController();
    ctrlRef.current = ctrl;
    if (isRetry) setRetrying(true);
    else setStatus("loading");
    api.history
      .list({ signal: ctrl.signal })
      .then((r) => {
        if (ctrl.signal.aborted) return;
        setRows(r.interviews);
        setAccess(r.access);
        setError(null);
        setStatus("ready");
        setRetrying(false);
      })
      .catch((e) => {
        if (ctrl.signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
        setError(e as ApiError);
        setStatus("error");
        setRetrying(false);
      });
  }, []);

  useEffect(() => {
    load();
    return () => ctrlRef.current?.abort();
  }, [load]);

  return (
    <section data-tour="history">
      <PageHeader eyebrow={t("history.eyebrow")} title={t("history.title")} description={t("history.description")} />
      <p className="-mt-2 mb-4 text-sm">
        <a href="/help#history" className="font-medium text-accent underline">{t("history.whatAppears")}</a>
      </p>
      <ResumablePractice />
      {status === "loading" ? <LoadingState label={t("history.loading")} /> : null}
      {status === "error" && error ? (
        <ErrorState
          message={t(stateKeyForError(error.kind))}
          requestId={error.requestId}
          retrying={retrying}
          onRetry={() => load(true)}
        />
      ) : null}
      {status === "ready" ? <HistoryAccessNotice access={access} shown={rows?.length ?? 0} /> : null}
      {status === "ready" ? (
        rows && rows.length ? (
          <div className="grid gap-3">
            {rows.map((row, i) => {
              const id = row.id as number | undefined;
              const role = (row.target_role as string | undefined) ?? null;
              const questions = row.questions as number | undefined;
              const created = row.created_at
                ? formatDate(String(row.created_at))
                : null;
              // The role is already the row title; repeating it in the metadata line is noise.
              const meta = [
                typeof questions === "number" ? t("history.questionCount", { n: questions }) : null,
                created,
              ]
                .filter(Boolean)
                .join(" · ");
              const body = (
                <CardBody>
                  <p className="font-medium">
                    {role ? role : t("history.interviewNumber", { n: String(id ?? i + 1) })}
                  </p>
                  {meta ? <p className="mt-1 text-sm text-muted">{meta}</p> : null}
                </CardBody>
              );
              return id != null ? (
                <Link
                  key={id}
                  href={`/history/${id}`}
                  className="block rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
                >
                  <Card className="transition-colors hover:bg-surface-2">{body}</Card>
                </Link>
              ) : (
                <Card key={i}>{body}</Card>
              );
            })}
          </div>
        ) : (
          <EmptyState
            title={t("history.emptyTitle")}
            description={t("history.emptyDescription")}
            illustration={
              <EmptyStateIllustration
                src="/images/ask4mo/ask4mo-empty-history-ink.png"
                alt={t("history.emptyAlt")}
              />
            }
            action={
              <div className="flex flex-wrap gap-2">
                <ButtonLink href="/practice" verifiedNavigation>{t("history.startPractice")}</ButtonLink>
                <ButtonLink href="/help#history" variant="ghost" verifiedNavigation>{t("history.learnAbout")}</ButtonLink>
              </div>
            }
          />
        )
      ) : null}
    </section>
  );
}
