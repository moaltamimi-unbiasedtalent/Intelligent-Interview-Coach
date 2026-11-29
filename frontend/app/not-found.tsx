"use client";

import Link from "next/link";

import { useT } from "@/components/i18n/I18nProvider";
import { ButtonLink } from "@/components/ui/Button";
import { APP_HOME } from "@/lib/auth/routes";

/**
 * Themed, localized 404 (WCAG 1.4.3 / visual consistency).
 *
 * Before this file Next rendered its built-in error page, which sets `color:#000` on the body and on
 * its `h1`: on the dark background that made the whole page ~1.1:1 (unreadable) and dropped the app
 * chrome. This route renders inside the normal layout, so it keeps the token theme, the landmark
 * structure and the candidate's own language, and offers one clear recovery path.
 */
export default function NotFound() {
  const t = useT();
  return (
    <div className="mx-auto max-w-content px-5 py-16">
      <div className="mx-auto max-w-reading rounded-lg border border-border bg-surface px-6 py-10 text-center shadow-soft">
        <p className="text-sm font-semibold uppercase tracking-[0.16em] text-accent">404</p>
        <h1 className="mt-2 text-2xl md:text-3xl">{t("states.pageNotFoundTitle")}</h1>
        <p className="mt-3 text-muted">{t("states.notFound")}</p>
        <div className="mt-6 flex flex-wrap justify-center gap-2">
          <ButtonLink href={APP_HOME}>{t("states.backToApp")}</ButtonLink>
          <Link
            href="/help"
            className="inline-flex min-h-[44px] items-center rounded border border-border-strong px-4 text-sm font-semibold text-foreground hover:bg-surface-2"
          >
            {t("nav.help")}
          </Link>
        </div>
      </div>
    </div>
  );
}
