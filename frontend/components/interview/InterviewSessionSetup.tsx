"use client";

import { useEffect, useRef, useState } from "react";

import { api } from "@/lib/api/client";
import { ApiError, stateKeyForError } from "@/lib/api/errors";
import { Button } from "@/components/ui/Button";
import { Card, CardBody } from "@/components/ui/Card";
import { Input } from "@/components/ui/Field";
import { ErrorState } from "@/components/ui/States";
import { useI18n } from "@/components/i18n/I18nProvider";
import { useAuthOptional } from "@/components/auth/AuthProvider";
import { useResource } from "@/lib/hooks/useResource";
import { toActiveLocale, type AppLocale, DEFAULT_APP_LOCALE } from "@/lib/i18n/locales";
import { DocumentPicker } from "@/components/documents/DocumentPicker";
import { StoryPicker } from "@/components/stories/StoryPicker";
import { ConversationLanguageField } from "@/components/i18n/ConversationLanguageField";

const labelize = (id: string) => id.charAt(0).toUpperCase() + id.slice(1).replace(/_/g, " ");

/**
 * Standalone interview setup — start Practice WITHOUT an Agent Coach handoff (P10B Wave 4).
 * Reads coherently as Target role → Your evidence → Interview, reuses the ONE governed document
 * system for JD/CV selection, and exposes the interview (conversation) language in-flow. The
 * backend-owned taxonomies (career levels) stay the single source of truth; the server resolves
 * any selected document/evidence, so no raw candidate text is held in the browser.
 */
export function InterviewSessionSetup({ onCreated, opportunityId = null }: {
  onCreated: (sessionId: string) => void;
  opportunityId?: number | null;
}) {
  const { t } = useI18n();
  const account = useAuthOptional()?.account;
  const [role, setRole] = useState("");
  const [industry, setIndustry] = useState("");
  const [selectedCareerLevel, setSelectedCareerLevel] = useState("");
  const [count, setCount] = useState(5);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 04D: ONE idempotency key per setup attempt-series. A failed start (provider down) leaves nothing started; pressing Start again re-sends the SAME key, so the server resumes that one
  // setup instead of creating a second interview. The browser never retries a create on its own (POSTs are never auto-retried).
  const attemptKey = useRef<string>("practice-setup:" + newAttemptId());
  // Wave 4 governed context + language.
  const [jdDocId, setJdDocId] = useState<number | null>(null);
  const [useEvidence, setUseEvidence] = useState(false);
  // 04A: stories chosen one by one + the explicit consent to give their text to the model for this session.
  const [storyIds, setStoryIds] = useState<number[]>([]);
  const [storyConsent, setStoryConsent] = useState(false);
  const [conversationLanguage, setConversationLanguage] = useState<AppLocale>(
    toActiveLocale(account?.conversation_language ?? null) ?? DEFAULT_APP_LOCALE,
  );
  // Optional customisation (backend-owned taxonomies; empty = backend default).
  const [showCustomise, setShowCustomise] = useState(false);
  const [interviewTypes, setInterviewTypes] = useState<string[]>([]);
  const [difficulty, setDifficulty] = useState("");

  // Keep the language default in sync once the account preference loads.
  useEffect(() => {
    const pref = toActiveLocale(account?.conversation_language ?? null);
    if (pref) setConversationLanguage(pref);
  }, [account?.conversation_language]);

  // P10B Wave 6: when started from an Opportunity, pre-populate role + JD (the candidate can still
  // edit them). Opportunity context is an initial value, never an override of an explicit choice.
  const [savedNote, setSavedNote] = useState(false);
  useEffect(() => {
    if (opportunityId == null) return;
    let alive = true;
    api.opportunities.get(opportunityId)
      .then((o) => {
        if (!alive) return;
        setSavedNote(true);
        setRole((cur) => cur || o.target_role || "");
        if (o.jd_available && o.job_description_document_id) {
          setJdDocId((cur) => cur ?? o.job_description_document_id ?? null);
        }
      })
      .catch(() => { /* foreign/unknown id: prefill nothing */ });
    return () => { alive = false; };
  }, [opportunityId]);

  const options = useResource(async (signal) => {
    const data = await api.interviews.options({ signal });
    if (!Array.isArray(data?.career_levels) || !data.career_levels.length ||
        data.career_levels.some((level) => typeof level !== "string" || !level.trim())) {
      throw new Error("Interview options did not include usable career levels.");
    }
    return data;
  });
  const careerLevels = options.state.data?.career_levels ?? [];
  const careerLevel = careerLevels.includes(selectedCareerLevel) ? selectedCareerLevel : careerLevels[0] ?? "";
  const interviewTypeOptions = options.state.data?.interview_types ?? [];
  const difficultyOptions = options.state.data?.difficulty_levels ?? [];

  const canSubmit = role.trim() && industry.trim() && careerLevel && !busy && (storyIds.length === 0 || storyConsent);

  function toggleType(ty: string) {
    setInterviewTypes((prev) => (prev.includes(ty) ? prev.filter((x) => x !== ty) : [...prev, ty]));
  }

  async function submit() {
    if (!canSubmit) return;
    setBusy(true);
    setError(null);
    try {
      const state = await api.interviews.create({
        configuration: {
          target_role: role.trim(),
          industry_or_sector: industry.trim(),
          career_level: careerLevel,
          number_of_questions: count,
          conversation_language: conversationLanguage,
          ...(jdDocId ? { job_description_document_id: jdDocId } : {}),
          ...(useEvidence ? { use_candidate_evidence: true } : {}),
          ...(storyIds.length ? { story_ids: storyIds, confirm_story_use: true } : {}),
          ...(interviewTypes.length ? { interview_types: interviewTypes } : {}),
          ...(difficulty ? { difficulty } : {}),
        },
        // Owner-scoped organising link (P10B Wave 6); server verifies ownership.
        ...(opportunityId != null ? { opportunity_id: opportunityId } : {}),
      }, { idempotencyKey: attemptKey.current });
      onCreated(state.session_id);
    } catch (e) {
      const err = e as ApiError;
      // 04D: an accurate, localized cause for the two AI failure kinds ("not configured" vs "the service failed this time"); anything else keeps the existing message.
      setError(err.kind === "aiNotConfigured" || err.kind === "aiUnavailable" ? t(stateKeyForError(err.kind)) : err.userMessage ?? t("practice.startError"));
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardBody>
        <h1 className="text-lg font-semibold">{t("practice.title")}</h1>
        <p className="mt-1 text-sm text-muted">{t("practice.setupSubtitle")}</p>
        {savedNote ? (
          <p className="mt-2 rounded border border-border bg-surface-2 px-3 py-2 text-sm text-muted">
            {t("opportunity.savedNote")}
          </p>
        ) : null}

        {/* TARGET ROLE */}
        <section className="mt-5 grid gap-3">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">{t("prepctx.targetRoleSection")}</h2>
          <Labeled label={t("practice.targetRole")}>
            <Input value={role} onChange={(e) => setRole(e.target.value)}
                   placeholder={t("practice.targetRolePlaceholder")} disabled={busy} />
          </Labeled>
          <Labeled label={t("practice.industry")}>
            <Input value={industry} onChange={(e) => setIndustry(e.target.value)}
                   placeholder={t("practice.industryPlaceholder")} disabled={busy} />
          </Labeled>
          <DocumentPicker category="job_description" value={jdDocId} onChange={setJdDocId}
                          label={t("prepctx.jobDescriptionDoc")} disabled={busy} />
          <p className="text-xs text-muted">{t("prepctx.jobDescriptionDocHelp")}</p>
        </section>

        {/* YOUR EVIDENCE */}
        <section className="mt-6 grid gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">{t("prepctx.yourEvidence")}</h2>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1 h-4 w-4" checked={useEvidence}
                   onChange={(e) => setUseEvidence(e.target.checked)} disabled={busy} />
            <span>
              <span className="font-medium text-foreground">{t("prepctx.useEvidence")}</span>
              <span className="mt-0.5 block text-xs text-muted">{t("prepctx.useEvidenceHelp")}</span>
            </span>
          </label>
          <StoryPicker roleText={role} opportunityId={opportunityId} value={storyIds} onChange={setStoryIds}
                       consent={storyConsent} onConsent={setStoryConsent} disabled={busy} />
        </section>

        {/* INTERVIEW */}
        <section className="mt-6 grid gap-3">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">{t("prepctx.interviewSection")}</h2>
          {options.state.status === "error" ? (
            <ErrorState
              variant="section"
              message={t(stateKeyForError(options.state.error instanceof ApiError ? options.state.error.kind : "unknown"))}
              onRetry={options.reload}
              retrying={options.state.retrying}
            />
          ) : (
            <Labeled label={t("practice.careerLevel")}>
              <select
                value={careerLevel}
                onChange={(e) => setSelectedCareerLevel(e.target.value)}
                disabled={busy || options.state.status === "loading"}
                className="min-h-[44px] rounded border border-border-strong bg-surface px-2 text-sm"
                aria-label={t("practice.careerLevel")}
              >
                {options.state.status === "loading" ? <option value="">{t("common.loading")}</option> : null}
                {careerLevels.map((lvl) => <option key={lvl} value={lvl}>{labelize(lvl)}</option>)}
              </select>
            </Labeled>
          )}
          <Labeled label={t("practice.numberOfQuestions")}>
            <Input type="number" min={1} max={20} value={count}
                   onChange={(e) => setCount(Math.max(1, Math.min(20, Number(e.target.value) || 1)))}
                   disabled={busy} />
          </Labeled>
          <ConversationLanguageField value={conversationLanguage} onChange={setConversationLanguage} disabled={busy} />
        </section>

        <button
          type="button"
          onClick={() => setShowCustomise((s) => !s)}
          aria-expanded={showCustomise}
          className="mt-3 inline-flex min-h-[24px] items-center text-sm font-medium text-accent"
        >
          {showCustomise ? `− ${t("practice.hideOptions")}` : `＋ ${t("practice.customise")}`}
        </button>

        {showCustomise ? (
          <div className="mt-3 grid gap-4 rounded-lg border border-border bg-surface-2 p-4">
            {interviewTypeOptions.length ? (
              <fieldset className="grid gap-2">
                <legend className="text-sm font-medium">{t("practice.questionTypes")}</legend>
                <p className="text-xs text-muted">{t("practice.questionTypesHelp")}</p>
                <div className="flex flex-wrap gap-x-4 gap-y-2">
                  {interviewTypeOptions.map((ty) => (
                    <label key={ty} className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={interviewTypes.includes(ty)}
                        onChange={() => toggleType(ty)}
                        disabled={busy}
                        className="h-4 w-4"
                      />
                      {labelize(ty)}
                    </label>
                  ))}
                </div>
              </fieldset>
            ) : null}
            {difficultyOptions.length ? (
              <Labeled label={t("practice.difficulty")}>
                <select
                  value={difficulty}
                  onChange={(e) => setDifficulty(e.target.value)}
                  disabled={busy}
                  className="min-h-[44px] rounded border border-border-strong bg-surface px-2 text-sm"
                  aria-label={t("practice.difficulty")}
                >
                  <option value="">{t("practice.difficultyDefault")}</option>
                  {difficultyOptions.map((d) => <option key={d} value={d}>{labelize(d)}</option>)}
                </select>
              </Labeled>
            ) : null}
          </div>
        ) : null}

        {error ? <p className="mt-3 text-sm text-danger" role="alert">{error}</p> : null}

        <div className="mt-5 flex justify-end">
          <Button onClick={submit} disabled={!canSubmit} aria-busy={busy}>
            {busy ? t("practice.starting") : t("practice.start")}
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}

/** A random id for one setup attempt-series (crypto when available, otherwise a time-and-random fallback; it only has to be unique per browser tab). */
function newAttemptId(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  } catch { /* fall through */ }
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
}

function Labeled({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="grid gap-1">
      <span className="text-sm font-medium">{label}</span>
      {children}
    </label>
  );
}
