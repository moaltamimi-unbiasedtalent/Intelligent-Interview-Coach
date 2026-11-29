"use client";

import Link from "next/link";

import { useT } from "@/components/i18n/I18nProvider";

const GOV_EVALUATION_URL =
  "https://www.gov.uk/government/publications/stem-recharge-programme-evaluation/stem-recharge-programme-evaluation";
const VIDEO_INTERVIEW_STUDY_URL =
  "https://www.sciencedirect.com/science/article/pii/S0001879123000726";

/**
 * Independent research context, deliberately separated from product claims. The compact editorial treatment
 * borrows the trust-building rhythm of modern coaching sites without presenting another company's outcomes as ours.
 */
export function ResearchEvidence() {
  const t = useT();

  return (
    <section className="border-y border-brand-plum-line bg-brand-lavender text-brand-ink" aria-labelledby="research-evidence-title">
      <div className="mx-auto max-w-content px-4 py-16 md:py-20">
        <div className="grid gap-10 lg:grid-cols-[0.72fr_1.28fr] lg:items-end">
          <div>
            <p className="inline-flex rounded-full border border-border bg-surface-2 px-3 py-1.5 text-sm font-semibold uppercase tracking-[0.16em] text-brand-plum">
              {t("researchEvidence.eyebrow")}
            </p>
            <h2 id="research-evidence-title" className="mt-3 text-3xl font-bold tracking-tight md:text-5xl">
              {t("researchEvidence.title")}
            </h2>
            <p className="mt-5 max-w-xl leading-relaxed text-brand-ink-muted">{t("researchEvidence.lead")}</p>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <article className="rounded-[1.75rem] bg-brand-deep p-6 text-white shadow-soft md:-rotate-1 md:p-8">
              <p className="text-4xl font-bold tabular-nums tracking-tight md:text-5xl">36% → 63%</p>
              <h3 className="mt-4 text-lg font-bold">{t("researchEvidence.confidenceTitle")}</h3>
              <p className="mt-3 text-sm leading-relaxed text-white/75">{t("researchEvidence.confidenceBody")}</p>
              <a
                href={GOV_EVALUATION_URL}
                target="_blank"
                rel="noreferrer"
                className="hit-44 mt-5 inline-flex text-sm font-semibold underline decoration-brand-peach-soft decoration-2 underline-offset-4"
              >
                {t("researchEvidence.govSource")} ↗
              </a>
            </article>

            <article className="rounded-[1.75rem] bg-brand-peach p-6 text-brand-ink shadow-soft md:rotate-1 md:p-8">
              <p className="text-4xl font-bold tabular-nums tracking-tight md:text-5xl">358</p>
              <h3 className="mt-4 text-lg font-bold">{t("researchEvidence.trainingTitle")}</h3>
              <p className="mt-3 text-sm leading-relaxed text-brand-ink-muted">{t("researchEvidence.trainingBody")}</p>
              <a
                href={VIDEO_INTERVIEW_STUDY_URL}
                target="_blank"
                rel="noreferrer"
                className="hit-44 mt-5 inline-flex text-sm font-semibold underline decoration-brand-peach-strong-alt decoration-2 underline-offset-4"
              >
                {t("researchEvidence.studySource")} ↗
              </a>
            </article>
          </div>
        </div>

        <div className="mt-8 flex flex-col gap-4 border-t border-brand-ink/15 pt-6 text-sm text-brand-ink-muted md:flex-row md:items-center md:justify-between">
          <p className="max-w-3xl">{t("researchEvidence.caveat")}</p>
          <Link href="/product#how-it-works" className="hit-44 inline-flex min-h-[24px] shrink-0 items-center font-semibold text-brand-ink underline decoration-brand-peach-strong decoration-2 underline-offset-4">
            {t("researchEvidence.cta")} →
          </Link>
        </div>
      </div>
    </section>
  );
}
