import type { InputHTMLAttributes, TextareaHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

const fieldBase =
  // `border-strong` keeps the field boundary at >= 3:1 in both themes (WCAG 1.4.11).
  // 16px on the smallest screens prevents iOS Safari from zooming the viewport on focus.
  "w-full min-w-0 rounded-lg border border-border-strong bg-surface px-3.5 py-3 text-base text-foreground placeholder:text-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent focus-visible:outline-offset-1 disabled:cursor-not-allowed disabled:opacity-60 aria-[invalid=true]:border-danger sm:text-[15px]";

/**
 * `autoComplete="off"` is the default: almost every field here is free text, an identifier or a
 * coaching goal, where a browser's saved-address autofill is wrong. Credential fields opt back in
 * explicitly (`email`, `name`, `new-password`).
 */
export function Input({ className, autoComplete = "off", ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cn(fieldBase, className)} autoComplete={autoComplete} {...props} />;
}

export function Textarea({
  className,
  autoComplete = "off",
  ...props
}: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea className={cn(fieldBase, "min-h-[150px] resize-y", className)} autoComplete={autoComplete} {...props} />
  );
}
