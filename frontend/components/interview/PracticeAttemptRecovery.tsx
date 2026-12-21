"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useT } from "@/components/i18n/I18nProvider";
import type { usePracticeAttempt } from "@/lib/practiceAttempt";

type Recovery = ReturnType<typeof usePracticeAttempt>["recovery"];

export function hasPrevious(recovery: Recovery) {
  return recovery?.data?.attempts.some((a) => a.allowed_actions.includes("START_ANOTHER"));
}

export function PracticeAttemptRecovery({ recovery, keepCheck }: { recovery: Recovery; keepCheck?: boolean }) {
  const t = useT();
  const [notice, setNotice] = useState<{ view: NonNullable<Recovery>["view"]; state: "busy" | "failed" | "done" }>();
  const status = notice?.view === recovery?.view ? notice?.state : undefined;
  const message = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (status === "done" || status === "failed") message.current?.focus();
  }, [status]);
  if (!recovery) return null;
  const { data } = recovery;
  if (data && !data.blocked && !data.attempts.length && !status && !keepCheck) return null;
  return (
    <section className="my-3 grid gap-2" aria-label={t("home.continuePractice")}>
      {(!data || status === "failed") && <p role="status" tabIndex={-1} ref={message}>{t("states.networkError")}</p>}
      {data && status === "done" && !data.blocked && !data.attempts.some(a => a.allowed_actions.includes("RETIRE")) &&
        <p role="status" tabIndex={-1} ref={message}><span aria-hidden="true">✓ </span>{t("home.continuePractice")}</p>}
      {data?.blocked && <Link prefetch={false} href="/support" className="underline">{t("support.contactCta")}</Link>}
      {data?.attempts.map((a, index) => (
        <div key={a.attempt_id} role="group" aria-label={t("home.continuePractice") + " " + (index + 1)} className="flex flex-wrap items-center gap-2">
          {recovery.interruption?.id === a.attempt_id && a.allowed_actions.includes("RETIRE") &&
            <p role="alert" className="text-sm text-danger">{t(recovery.interruption.message)}</p>}
          {data.attempts.length > 1 && <span>{index + 1}.</span>}
          {a.state === "READY" && a.allowed_actions.includes("RESUME") &&
            <Link prefetch={false} href={`/practice?session=${encodeURIComponent(a.session_id!)}`} className="underline">
              {t("practice.resumeInterview")}
            </Link>}
          {a.state === "COMPLETED" && a.allowed_actions.includes("HISTORY") &&
            <Link prefetch={false} href={`/history/${a.report_id}`} className="underline">{t("opportunity.viewHistory")}</Link>}
          {a.state === "DISPATCHING" && <p role="status">{t("states.conflict")}</p>}
          {(a.state === "ADMITTED" || a.state === "ALLOCATED") && a.allowed_actions.includes("RETIRE") &&
            <button type="button" className="min-h-[44px] underline"
                    disabled={status === "busy"}
                    onClick={async () => {
                      const view = recovery.view;
                      setNotice({ view, state: "busy" });
                      const ok = await recovery.retire(a).catch(() => false);
                      setNotice(current => current?.view === view ? { view, state: ok ? "done" : "failed" } : current);
                    }}>
              {t("common.cancel")}
            </button>}
        </div>
      ))}
      <button type="button" className="min-h-[44px] underline"
              disabled={status === "busy"} onClick={() => { setNotice(undefined); recovery.refresh(); }}>{t("practice.checkAgain")}</button>
    </section>
  );
}
