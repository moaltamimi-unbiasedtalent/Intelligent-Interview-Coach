"use client";

import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useResource } from "@/lib/hooks/useResource";
import { ErrorState, LoadingState } from "@/components/ui/States";
import { api } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { CareerChatResponse, OpportunityOverview } from "@/lib/api/types";
import type { PrepareDraft } from "@/lib/prepareDraft";
import { CoachActivity, CoachMessage } from "@/components/coach/CoachMessage";
import { Button } from "@/components/ui/Button";
import { Card, CardBody } from "@/components/ui/Card";
import { Input, Textarea } from "@/components/ui/Field";
import { useT } from "@/components/i18n/I18nProvider";
import { useAuthOptional } from "@/components/auth/AuthProvider";
import { CareerAnswer } from "./CareerAnswer";
import { PrepareResponsive } from "./PrepareResponsive";
import { PreparationTools, type PrepContextPatch } from "./PreparationTools";
import { RoleContext } from "./RoleContext";
import { StageProgress } from "./StageProgress";
import { JourneyRail } from "@/components/layout/JourneyRail";
import { OpportunityPractice, StartPracticeButton, type PrepState } from "./StartPracticeButton";

interface Turn {
  id: string;
  question: string;
  status: "loading" | "done" | "error";
  response?: CareerChatResponse;
  error?: string;
  requestId?: string | null;
}

export function PrepareWorkspace({ initialDraft }: { initialDraft?: PrepareDraft | null }) {
  const t = useT();
  const auth = useAuthOptional();
  const values = useSearchParams()?.getAll("opportunity") ?? [];
  const owner = auth?.account?.user_id;
  // A Home goal belongs only to the initial, unscoped visit. Never replay it
  // when a change of identity or selection remounts the workspace.
  const [draft, setDraft] = useState(initialDraft);
  useEffect(() => {
    if (values.length || auth?.status !== "loading") setDraft(null);
  }, [values.length, auth?.status]);

  if (auth?.status === "loading") return <LoadingState />;
  if (!values.length) {
    return <Workspace key={owner ?? auth?.status} initialDraft={!auth || owner ? draft : null} />;
  }
  if (!owner || auth?.status !== "authenticated" || !Number.isSafeInteger(owner) || owner < 1) {
    return <ErrorState message={t("states.checkingSession")} onRetry={auth?.refresh} />;
  }
  const id = Number(values[0]);
  if (values.length !== 1 || !/^[1-9]\d*$/.test(values[0]) || !Number.isSafeInteger(id)) {
    return <ErrorState message={t("opportunity.notFound")} />;
  }
  return <SelectedWorkspace key={`${owner}:${id}`} id={id} />;
}

function SelectedWorkspace({ id }: { id: number }) {
  const t = useT();
  const { state, reload } = useResource(async (signal) => {
    const item = await api.opportunities.get(id, { signal });
    if (item?.id !== id || typeof item.target_role !== "string" || !item.target_role.trim() ||
        item.target_role.length > 200 || (item.company_name != null && typeof item.company_name !== "string")) {
      throw new Error("Invalid opportunity response");
    }
    return item;
  });
  if (state.status === "loading") return <LoadingState />;
  if (!state.data) {
    return <ErrorState message={state.error?.status === 404 ? t("opportunity.notFound") : t("states.genericError")}
                       onRetry={reload} retrying={state.retrying} />;
  }
  return <Workspace opportunity={state.data} />;
}

function Workspace({ initialDraft, opportunity }: { initialDraft?: PrepareDraft | null; opportunity?: OpportunityOverview }) {
  // Named `tr` (not `t`) because the turns array is mapped with a `t` element below.
  const tr = useT();
  const conversationLanguage = useAuthOptional()?.account?.conversation_language;
  const activityLabel = tr("prepare.activityChecking");
  const goalDraft = initialDraft?.action === "start" ? (initialDraft.goal?.trim() ?? "") : "";
  const draftOpensContext =
    initialDraft?.action === "job_description" || initialDraft?.action === "candidate_background";

  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState(goalDraft);
  const [showContext, setShowContext] = useState(!!draftOpensContext);
  const [jd, setJd] = useState("");
  const [bg, setBg] = useState("");
  const [prep, setPrep] = useState<PrepState>({ targetRole: opportunity?.target_role });
  const [editedRole, setEditedRole] = useState<string>();
  const revision = useRef(0);
  const [versionId, setVersionId] = useState(0);
  const [includeDescription, setIncludeDescription] = useState(true);
  // Only successful explicit submissions select a description. Editing either
  // draft withdraws the selection, including evidence derived from that version.
  function withdraw() {
    setVersionId(++revision.current);
    setPrep({});
    setIncludeDescription(true);
  }
  const selected = includeDescription ? prep : {};
  const role = editedRole ?? selected.targetRole ?? opportunity?.target_role;
  const handoff = { ...selected, targetRole: role };
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const autoAsked = useRef(false);

  function patchPrep(p: PrepContextPatch) {
    if (p.jobDescription) setIncludeDescription(true);
    setPrep((prev) => ({ ...prev, ...p }));
  }

  async function runQuestion(q: string) {
    if (!q || busy) return;
    const sent = jd.trim();
    const version = revision.current;
    setBusy(true);
    const id =
      typeof crypto !== "undefined" && crypto.randomUUID ? crypto.randomUUID() : String(Date.now());
    setTurns((t) => [...t, { id, question: q, status: "loading" }]);
    setQuestion("");
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      const res = await api.career.chat(
        {
          question: q,
          job_description: jd.trim() || undefined,
          candidate_background: bg.trim() || undefined,
          // Mo's prose follows the CONVERSATION language (never the interface language or geography).
          conversation_language: conversationLanguage || undefined,
        },
        { signal: ctrl.signal },
      );
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, status: "done", response: res } : x)));
      if (revision.current === version && sent !== (prep.jobDescription ?? "")) {
        withdraw();
        if (sent) patchPrep({ jobDescription: sent });
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      const err = e as ApiError;
      setTurns((t) =>
        t.map((x) =>
          x.id === id
            ? { ...x, status: "error", error: err.userMessage ?? tr("prepare.requestFailed"), requestId: err.requestId }
            : x,
        ),
      );
    } finally {
      setBusy(false);
    }
  }

  function ask(e: React.FormEvent) {
    e.preventDefault();
    void runQuestion(question.trim());
  }

  // Home → Prepare handoff (deterministic fallback §14): a "start" draft submits the
  // transferred goal automatically (once); a shortcut opens + focuses the right field.
  useEffect(() => {
    if (autoAsked.current) return;
    autoAsked.current = true;
    if (goalDraft) {
      void runQuestion(goalDraft);
    } else if (initialDraft?.action === "job_description") {
      window.document.getElementById("ctx-jd")?.focus();
    } else if (initialDraft?.action === "candidate_background") {
      window.document.getElementById("ctx-bg")?.focus();
    }
    // Run once on mount for the initial handoff.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const lastResponse = [...turns].reverse().find((t) => t.status === "done")?.response;

  const coach = (
    <div className="animate-enter">
      {turns.length === 0 ? (
        <Card>
          <CardBody>
            <h2 className="text-lg font-semibold">{tr("prepare.tellMoPreparing")}</h2>
            <p className="mt-1 text-muted">{tr("prepare.askAboutRole")}</p>
          </CardBody>
        </Card>
      ) : (
        <div className="grid gap-3.5" aria-live="polite">
          {turns.map((t) => (
            <div key={t.id} className="grid gap-3.5">
              <CoachMessage from="you">{t.question}</CoachMessage>
              {t.status === "loading" ? <CoachActivity label={activityLabel} /> : null}
              {t.status === "done" && t.response ? <CareerAnswer response={t.response} /> : null}
              {t.status === "error" ? (
                <div role="alert" className="rounded-lg border border-danger bg-surface px-4 py-3 text-sm">
                  <p className="text-foreground">{t.error}</p>
                  {t.requestId ? <p className="mt-1 text-xs text-muted">{tr("prepare.reference", { id: t.requestId })}</p> : null}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      )}

      <form onSubmit={ask} className="mt-4">
        <div className="flex items-center gap-2 rounded-lg border border-border bg-surface p-2 pl-3.5 shadow-soft">
          <label htmlFor="prep-q" className="sr-only">{tr("prepare.askTheCoach")}</label>
          <Input
            id="prep-q"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            maxLength={4000}
            placeholder={tr("prepare.whatPreparingFor")}
            className="border-0 bg-transparent px-1 py-1 shadow-none focus-visible:outline-none"
          />
          <Button type="submit" size="sm" disabled={busy || !question.trim()}>
            {busy ? tr("prepare.sending") : tr("prepare.ask")}
          </Button>
        </div>
        <button
          type="button"
          onClick={() => setShowContext((s) => !s)}
          aria-expanded={showContext}
          className="mt-2 inline-flex min-h-[24px] items-center text-sm text-muted hover:text-foreground"
        >
          {showContext ? tr("prepare.hideContext") : tr("prepare.addContext")}
        </button>
        {showContext ? (
          <div className="mt-3 grid gap-3 rounded-lg border border-border bg-surface p-4">
            <div>
              <label htmlFor="ctx-jd" className="text-sm font-medium">{tr("prepare.jobDescription")} <span className="text-muted">{tr("prepare.optional")}</span></label>
              <Textarea id="ctx-jd" value={jd} onChange={(e) => { withdraw(); setJd(e.target.value); }} placeholder={tr("prepare.pasteJobDescription")} className="mt-1 min-h-[90px]" />
            </div>
            <div>
              <label htmlFor="ctx-bg" className="text-sm font-medium">{tr("prepare.aboutYou")} <span className="text-muted">{tr("prepare.optional")}</span></label>
              <Textarea id="ctx-bg" value={bg} onChange={(e) => setBg(e.target.value)} placeholder={tr("prepare.experiencePlaceholderLong")} className="mt-1 min-h-[80px]" />
              <p className="mt-1 text-xs text-muted">{tr("prepare.usedToPersonalise")}</p>
            </div>
          </div>
        ) : null}
      </form>
    </div>
  );

  const context = (
    <>
      <Card>
        <CardBody>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{tr("prepare.targetRole")}</h3>
          <p className="mt-1 text-sm">{role ? role : <span className="text-muted">{tr("prepare.notSetYetAnalyze")}</span>}</p>
        </CardBody>
      </Card>
      {prep.strengths?.length ? (
        <Card><CardBody>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{tr("prepare.yourStrengths")}</h3>
          <ul className="mt-1.5 space-y-1 text-sm">{prep.strengths.slice(0, 6).map((s, i) => <li key={i}>{s}</li>)}</ul>
        </CardBody></Card>
      ) : null}
      {prep.priorities?.length ? (
        <Card><CardBody>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{tr("prepare.prioritiesToPrepare")}</h3>
          <ul className="mt-1.5 space-y-1 text-sm">{prep.priorities.slice(0, 6).map((s, i) => <li key={i}>{s}</li>)}</ul>
        </CardBody></Card>
      ) : null}
      {lastResponse && lastResponse.sources.length ? (
        <Card><CardBody>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{tr("prepare.careerEvidence")}</h3>
          <p className="mt-1.5 text-sm text-muted">{tr(lastResponse.sources.length === 1 ? "prepare.sourcesBehind_one" : "prepare.sourcesBehind_other", { count: lastResponse.sources.length })}</p>
        </CardBody></Card>
      ) : null}
      {!opportunity ? <Card>
        <CardBody className="grid gap-2.5">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{tr("prepare.readyWhenYouAre")}</h3>
          <StartPracticeButton prep={handoff} />
        </CardBody>
      </Card> : null}
    </>
  );

  return (
    <section>
      <div className="mb-4 space-y-3"><JourneyRail current="prepare" opportunityId={opportunity?.id} /><StageProgress current="Prepare" /></div>
      {role ? (
        <div className="mb-5"><RoleContext data={{ role, company: opportunity?.company_name ?? undefined, seniority: selected.seniority || undefined }} /></div>
      ) : null}
      {prep.jobDescription ? (
        <label className="mb-4 flex min-w-0 items-start gap-2 text-sm">
          <input type="checkbox" checked={includeDescription} onChange={(e) => setIncludeDescription(e.target.checked)} />
          <span className="min-w-0 break-words">
            {tr("practice.title")} · {tr("prepare.jobDescription")}
            <span className="block max-h-32 overflow-auto whitespace-pre-wrap">{prep.jobDescription}</span>
          </span>
        </label>
      ) : null}
      <PrepareResponsive coach={coach} context={context} />
      {/* Keep the attempt and explicit choices mounted across mobile tab and viewport changes. */}
      {opportunity ? (
        <OpportunityPractice opportunity={opportunity} prep={handoff} onRole={setEditedRole} />
      ) : null}
      <details className="mt-8 rounded-lg border border-border bg-surface">
        <summary className="cursor-pointer px-5 py-4 font-semibold">{tr("prepare.preparationTools")}</summary>
        <div className="border-t border-border p-5">
          <PreparationTools onContext={patchPrep} onWithdraw={() => { withdraw(); setJd(""); }} revision={versionId}
            isCurrent={(value) => revision.current === value} />
        </div>
      </details>
    </section>
  );
}
