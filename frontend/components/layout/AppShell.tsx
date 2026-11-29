"use client";

import { Suspense, type ReactNode } from "react";
import { usePathname } from "next/navigation";

import { Brand } from "./Brand";
import { MobileNavigation } from "./MobileNavigation";
import { MoreMenu } from "./MoreMenu";
import { PrimaryNavigation } from "./PrimaryNavigation";
import { ProviderModeIndicator } from "./ProviderModeIndicator";
import { ThemeToggle } from "./ThemeToggle";
import { TutorialController } from "@/components/tutorial/TutorialController";
import { AccountMenu } from "@/components/auth/AccountMenu";
import { RouteGuard } from "@/components/auth/RouteGuard";
import { MarketingShell } from "@/components/marketing/MarketingShell";
import { LanguageMenu } from "@/components/i18n/LanguageMenu";
import { Logo } from "@/components/ui/Logo";
import { useT } from "@/components/i18n/I18nProvider";
import { isMarketingRoute } from "@/lib/auth/routes";

/**
 * Chrome router (Capstone P8 §3). Public marketing routes render the marketing chrome
 * (its own header/footer, no app nav, no RouteGuard); everything else renders the
 * restrained product shell — a quiet top header (wordmark · primary nav · theme · account)
 * and a guarded content region, with a mobile bottom nav.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() || "/";
  const t = useT();
  if (isMarketingRoute(pathname)) {
    return <MarketingShell>{children}</MarketingShell>;
  }
  // Focused first-run onboarding chrome (P10B Wave 2): auth-gated (RouteGuard) but without the app
  // nav/bottom-bar/tutorial, so setup reads as configuring a coach — not a page inside the product.
  // The interface-language control stays available so the candidate can localize setup in-flow.
  if (pathname === "/onboarding") {
    return (
      <div className="min-h-dvh">
        <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-3 focus:z-modal focus:rounded-[8px] focus:bg-surface focus:px-3 focus:py-2 focus:shadow-soft">
          {t("common.skipToContent")}
        </a>
        <header className="border-b border-border bg-surface">
          <div className="mx-auto flex max-w-content items-center justify-between gap-3 px-4 py-3 sm:px-5">
            <Logo href="/onboarding" />
            <div className="flex items-center gap-2">
              <LanguageMenu />
              <ThemeToggle />
            </div>
          </div>
        </header>
        <main id="main" tabIndex={-1} className="mx-auto max-w-content px-5 py-8 focus:outline-none">
          {/* No Suspense here: its fallback would be a second, independent copy of the onboarding page, and swapping copies after the candidate acted lost their step (04D). */}
          <RouteGuard>{children}</RouteGuard>
        </main>
      </div>
    );
  }
  return (
    <div className="app-shell-surface min-h-dvh">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-3 focus:z-modal focus:rounded-[8px] focus:bg-surface focus:px-3 focus:py-2 focus:shadow-soft"
      >
        {t("common.skipToContent")}
      </a>
      <header className="sticky top-0 z-sticky px-2 pt-2 sm:px-3 sm:pt-3 md:px-4">
        {/* `flex-wrap` + `min-w-0` are a reflow safety net: at 320px (or 200% text zoom) the
            controls may take a second line instead of pushing the page sideways (WCAG 1.4.10). */}
        <div className="mx-auto flex min-w-0 max-w-content flex-wrap items-center gap-x-2 gap-y-1 rounded-2xl border border-border bg-surface/90 px-2.5 py-2 shadow-sm backdrop-blur-xl sm:gap-x-4 sm:px-5 sm:py-3">
          <Brand />
          <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-1.5 sm:gap-2 md:gap-3">
            <PrimaryNavigation />
            {/* Supporting destinations (Sources, Review & Diagnostics) — available on
                desktop and mobile without crowding the primary nav / bottom bar. */}
            <MoreMenu />
            {/* Global interface-language control (P10B Wave 1). */}
            <LanguageMenu />
            <ThemeToggle />
            <AccountMenu />
          </div>
        </div>
      </header>
      <ProviderModeIndicator />
      <main id="main" tabIndex={-1} className="mx-auto max-w-content px-5 pb-28 pt-8 focus:outline-none lg:pb-20">
        {/* RouteGuard no longer suspends (it reads the location in an effect); the boundary stays for pages that call useSearchParams, so static prerender
            (e.g. /_not-found) does not bail the whole page to CSR. */}
        <Suspense fallback={children}>
          <RouteGuard>{children}</RouteGuard>
        </Suspense>
      </main>
      <MobileNavigation />
      <TutorialController />
    </div>
  );
}
