"use client";

import Link from "@/components/ui/VerifiedLink";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";
import { useT } from "@/components/i18n/I18nProvider";
import { PRIMARY_NAV } from "./nav-items";

/**
 * Compact bottom navigation for mobile — a deliberate pattern, not a compressed
 * desktop header. Hidden on lg+ (1024px) where the header nav is used; tablet widths keep this bar. 44px touch targets.
 */
export function MobileNavigation() {
  const pathname = usePathname();
  const t = useT();
  return (
    <nav
      aria-label={t("nav.primary")}
      className="fixed inset-x-0 bottom-0 z-nav grid border-t border-border bg-surface lg:hidden"
      style={{ gridTemplateColumns: `repeat(${PRIMARY_NAV.length}, minmax(0, 1fr))` }}
    >
      {PRIMARY_NAV.map((item) => {
        const active = pathname === item.href || pathname.startsWith(item.href + "/");
        const label = t(item.labelKey);
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            // Explicit accessible name = the full concept label, so it is never ambiguous even if the
            // visible text is tight at ~390px (P10B-W9.4 / H).
            aria-label={label}
            className={cn(
              "flex min-h-[52px] flex-col items-center justify-center gap-0.5 px-0.5 py-2 font-medium transition-colors sm:px-1",
              // Inactive uses a legible default (not muted grey) so Opportunities is discoverable.
              active ? "text-accent" : "text-foreground/85",
            )}
          >
            <span
              aria-hidden="true"
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                active ? "bg-accent" : "bg-transparent",
              )}
            />
            {/* Full word kept (no ambiguous ellipsis); slightly smaller + tighter so "Opportunities"
                fits a 5-column bar at ~390px. */}
            {/* 10px + tighter tracking below `sm` keeps "Opportunities" inside its 64px column at 320px,
                so adjacent labels never collide (WCAG 1.4.10). */}
            <span className="max-w-full text-center text-[10px] leading-tight tracking-tighter sm:text-[11px] sm:tracking-tight">{label}</span>
          </Link>
        );
      })}
    </nav>
  );
}
