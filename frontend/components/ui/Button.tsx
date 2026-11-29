import Link from "next/link";
import VerifiedLink from "./VerifiedLink";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/utils";

type Variant = "primary" | "ghost";
type Size = "md" | "sm";

const base =
  "inline-flex items-center justify-center gap-2 rounded font-semibold transition-[filter,transform,background-color,color] duration-150 ease-out " +
  // Tactile press feedback (micro-interaction matrix); instant under reduced motion via the global rule.
  "active:scale-[0.985] disabled:cursor-not-allowed disabled:opacity-50 disabled:pointer-events-none " +
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent focus-visible:outline-offset-2";
const variants: Record<Variant, string> = {
  primary: "bg-accent text-accent-foreground hover:brightness-[1.06] active:translate-y-px",
  // `border-strong` is the control boundary token: a decorative hairline (`border-border`)
  // is only ~1.2:1 against the page and would not identify the button (WCAG 1.4.11).
  ghost: "bg-transparent text-foreground border border-border-strong hover:bg-surface-2",
};
const sizes: Record<Size, string> = {
  md: "min-h-[44px] px-[18px] text-[15px]",
  // Visual density stays 36px; `hit-44` supplies the 44x44 touch target (WCAG 2.5.5 AAA).
  sm: "hit-44 min-h-[36px] px-3 text-sm",
};

function classes(variant: Variant, size: Size, className?: string) {
  return cn(base, variants[variant], sizes[size], className);
}

export function Button({
  variant = "primary",
  size = "md",
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: Size }) {
  return <button className={classes(variant, size, className)} {...props} />;
}

export function ButtonLink({
  href,
  verifiedNavigation = false,
  variant = "primary",
  size = "md",
  className,
  children,
}: {
  href: string;
  verifiedNavigation?: boolean;
  variant?: Variant;
  size?: Size;
  className?: string;
  children: ReactNode;
}) {
  const Component = verifiedNavigation ? VerifiedLink : Link;
  return (
    <Component href={href} className={classes(variant, size, className)}>
      {children}
    </Component>
  );
}
