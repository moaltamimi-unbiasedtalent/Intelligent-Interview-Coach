"use client";

import { PracticeAttemptRecovery, hasPrevious } from "@/components/interview/PracticeAttemptRecovery";
import Link from "next/link";

import { useRouter } from "next/navigation";
import { useId, useLayoutEffect, useRef, useState } from "react";
import { useAuthOptional } from "@/components/auth/AuthProvider";
import { api } from "@/lib/api/client";
import { practiceErrorKey, usePracticeAttempt } from "@/lib/practiceAttempt";
import { ApiError } from "@/lib/api/errors";
import type { OpportunityOverview, PracticeOperation, PreparationContextInput } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/useResource";
import { Input } from "@/components/ui/Field";
import { ErrorState, LoadingState } from "@/components/ui/States";
import { Button } from "@/components/ui/Button";
import { useT } from "@/components/i18n/I18nProvider";

export interface PrepState {
  targetRole?: string;
  seniority?: string;
  requiredSkills?: string[];
  jobDescription?: string;
  strengths?: string[];
  gaps?: string[];
  priorities?: string[];
  industry?: string;
}

interface Selection {
  opportunity: OpportunityOverview;
  levels: string[];
}

export function OpportunityPractice({ opportunity, prep, onRole }: {
  opportunity: OpportunityOverview;
  prep: PrepState;
  onRole: (role: string) => void;
}) {
  const t = useT();
  const { state, reload } = useResource(async (signal) => {
    const { career_levels: levels } = await api.interviews.options({ signal });
    if (!Array.isArray(levels) || !levels.length || levels.some((x) => typeof x !== "string" || !x.trim())) {
      throw new Error("Invalid career levels");
    }
    return levels;
  });
  if (state.status === "loading") return <LoadingState />;
  if (!state.data) {
    return <ErrorState variant="section" message={t("states.genericError")} onRetry={reload} retrying={state.retrying} />;
  }
  return <StartPracticeButton prep={prep} selection={{ opportunity, levels: state.data }} onRole={onRole} />;
}

/**
 * Real Career → Interview handoff. Builds a PreparationContext from what the user
 * has gathered and creates an interview session via FastAPI, then navigates to
 * /practice?session=<id>. No extra LLM call is made here — the backend owns the
 * session; role precedence is preserved (target role is required and never faked).
 */
type StartProps = {
  prep: PrepState;
  selection?: Selection;
  onRole?: (role: string) => void;
};

export function StartPracticeButton(props: StartProps) {
  const auth = useAuthOptional();
  const owner = auth?.status === "authenticated" ? auth.account?.user_id : undefined;
  // Retire the entire feedback and request lifetime on a context switch, not on edits.
  return <ScopedStart key={owner + ":" + (props.selection?.opportunity.id ?? "none")} {...props} />;
}

function ScopedStart({ prep, selection, onRole }: StartProps) {
  const t = useT();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{
    message: string; requestId?: string | null; attemptId?: string; handle?: string;
  } | null>(null);
  const startId = useId();
  const verification = useRef<PracticeOperation | null>(null);
  const generation = useRef(0);
  const restoreFocus = useRef(false);
  const [launch, setLaunch] = useState(0);
  const [cancelling, setCancelling] = useState(false);

  const [industry, setIndustry] = useState("");
  const [level, setLevel] = useState("");
  const [count, setCount] = useState("5");
  const request = useRef<{ ctrl: AbortController; attemptId?: string } | null>(null);
  const create = usePracticeAttempt("prepare", selection?.opportunity.id);
  useLayoutEffect(() => () => request.current?.ctrl.abort(), []);

  const recovery = create.recovery;
  const panel = recovery && {
    ...recovery,
    refresh: () => {
      const token = ++generation.current;
      // Discovery supplies a version to check, never the association itself.
      // For a lost admission only its exact server alias can prove the match.
      const candidates = recovery.data?.attempts.filter(a =>
        a.allowed_actions.includes("RETIRE") && (error?.handle || a.attempt_id === error?.attemptId));
      const op = verification.current ?? (candidates?.length === 1 ? candidates[0] : undefined);
      recovery.refresh();
      if (!op || !error || (!error.handle && error.attemptId !== op.attempt_id)) return;
      verification.current = op;
      void recovery.verifyRetirement(op, error.handle).then(ok => {
        if (!ok || token !== generation.current) return;
        verification.current = null;
        restoreFocus.current = true;
        setError(previous => previous === error ? null : previous);
      }).catch(() => { /* An unavailable proof cannot resolve a customer error. */ });
    },
    retire: async (operation: Parameters<typeof recovery.retire>[0]) => {
      // A retry still awaiting admission has no authoritative identity yet.
      if (cancelling || (request.current && !request.current.attemptId)) return false;
      ++generation.current;
      setCancelling(true);
      try {
        const id = operation.attempt_id;
        const ok = await recovery.retire(operation, () => {
          verification.current = operation;
          // Fence a late create response immediately, even while the list refresh is pending.
          if (request.current?.attemptId === id) {
            request.current.ctrl.abort();
            request.current = null;
            setBusy(false);
          }
        });
        if (!ok) return false;
        const linked = error?.handle && await recovery.verifyRetirement(operation, error.handle).catch(() => false);
        setError(previous => previous?.attemptId === id || (linked && previous === error) ? null : previous);
        if (linked || !error?.handle) verification.current = null;
        return true;
      } finally {
        setCancelling(false);
      }
    },
  };

  // Use the same validation for Start and the focus target when Check again disappears.
  function firstIncompleteId() {
    if (!prep.targetRole?.trim()) return startId + (selection ? "-role" : "-hint");
    if (!selection) return null;
    if (!industry.trim()) return startId + "-industry";
    if (!selection.levels.includes(level)) return startId + "-level";
    if (!Number.isInteger(+count) || +count < 1 || +count > 20) return startId + "-count";
    return null;
  }
  const incompleteId = firstIncompleteId();
  const ready = incompleteId === null;
  useLayoutEffect(() => {
    if (error || !restoreFocus.current) return;
    restoreFocus.current = false;
    // The customer may have moved elsewhere while the retirement check was pending.
    if (document.activeElement === document.body) document.getElementById(incompleteId ?? startId)?.focus();
  }, [error, incompleteId, startId]);

  async function start() {
    if (!ready || busy || cancelling || request.current) return;
    const preparation_context: PreparationContextInput = {
      target_role: prep.targetRole!.trim(),
      industry: selection ? industry.trim() : prep.industry,
      company_context: selection?.opportunity.company_name ?? undefined,
      job_description: prep.jobDescription,
      // The server maps seniority before career_level. An explicit choice must win.
      seniority: selection ? undefined : prep.seniority,
      required_skills: prep.requiredSkills ?? [],
      candidate_strengths: prep.strengths ?? [],
      candidate_gaps: prep.gaps ?? [],
      priority_competencies: prep.priorities ?? [],
    };
    const body = {
      preparation_context,
      ...(selection ? {
        opportunity_id: selection.opportunity.id,
        industry_or_sector: industry.trim(),
        career_level: level,
        number_of_questions: +count,
      } : { industry_or_sector: prep.industry || "General", career_level: "senior" }),
    };
    const ctrl = new AbortController();
    const pending: { ctrl: AbortController; attemptId?: string; handle?: string } = { ctrl };
    ++generation.current;
    verification.current = null;
    request.current = pending;
    setLaunch(n => n + 1);
    setBusy(true);
    setError(null);
    try {
      const session = await create(body, ctrl.signal, id => { pending.attemptId = id; },
        handle => { pending.handle = handle; });
      if (ctrl.signal.aborted) return;
      router.push(`/practice?session=${encodeURIComponent(session.session_id)}`);
    } catch (e) {
      if (ctrl.signal.aborted) return;
      request.current = null;
      const message = practiceErrorKey(e);
      setError(message ? { message, requestId: e instanceof ApiError ? e.requestId : null, attemptId: pending.attemptId, handle: pending.handle } : null);
      setBusy(false);
    }
  }

  return (
    <div>
      <PracticeAttemptRecovery key={launch} recovery={panel} keepCheck={!!(error?.attemptId || error?.handle)} />
      {selection ? (
        <fieldset disabled={busy} className="my-4 grid gap-3 rounded-lg border border-border p-4 sm:grid-cols-2">
          <legend className="px-1 font-semibold">{t("prepare.readyWhenYouAre")}</legend>
          <label className="grid gap-1">{t("practice.targetRole")}
            <Input id={startId + "-role"} required maxLength={200} value={prep.targetRole ?? ""} onChange={(e) => onRole?.(e.target.value)} />
          </label>
          <label className="grid gap-1">{t("practice.industry")}
            <Input id={startId + "-industry"} required maxLength={200} value={industry} onChange={(e) => setIndustry(e.target.value)} />
          </label>
          <label className="grid gap-1">{t("practice.careerLevel")}
            <select id={startId + "-level"} required value={level} onChange={(e) => setLevel(e.target.value)}
                    className="min-h-[44px] rounded border border-border-strong bg-surface px-2">
              <option value="">{t("prepctx.noneSelected")}</option>
              {selection.levels.map((v) => <option key={v} value={v}>{v.replace(/_/g, " ")}</option>)}
            </select>
          </label>
          <label className="grid gap-1">{t("practice.numberOfQuestions")}
            <Input id={startId + "-count"} type="number" min={1} max={20} required value={count} onChange={(e) => setCount(e.target.value)} />
          </label>
        </fieldset>
      ) : null}
      <Button id={startId} onClick={start} disabled={!ready || busy || cancelling} className="w-full">
        {busy ? t("prepare.starting") : hasPrevious(create.recovery) ? t("practice.startAnother") : t("prepare.startInterviewPractice")}
      </Button>
      {!prep.targetRole?.trim() ? (
        <p id={startId + "-hint"} tabIndex={-1} className="mt-2 text-xs text-muted">
          {t("prepare.addConfirmRole")}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mt-2 text-xs text-danger">
          {error.message === "support.contactCta" ? <Link prefetch={false} href="/support" className="underline">{t(error.message)}</Link>
            : error.message === "opportunity.viewHistory" ? <Link prefetch={false} href="/history" className="underline">{t(error.message)}</Link>
            : t(error.message)}
          {error.requestId ? <span className="block text-muted">{t("prepare.reference", { id: error.requestId })}</span> : null}
        </p>
      ) : null}
    </div>
  );
}
