"use client";

import { useEffect, useLayoutEffect, useId, useRef } from "react";
import type { ReactNode, RefObject } from "react";

// Include native tab stops without requiring an explicit tabindex. Recompute on
// each boundary crossing because controls can change while a request is pending.
function eligibleControls(panel: HTMLElement) {
  const candidates = panel.querySelectorAll<HTMLElement>(
    'button, input, select, textarea, a[href], summary, [contenteditable], [tabindex]',
  );
  return Array.from(candidates).filter(el => {
    if (el.matches(':disabled, input[type="hidden"]') || el.closest('[hidden], [inert], [aria-hidden="true"]')) return false;
    if (el.tabIndex < 0 && !(el.isContentEditable && !el.hasAttribute("tabindex"))) return false;
    if (getComputedStyle(el).visibility !== "visible") return false;
    for (let node: HTMLElement | null = el; node && node !== panel; node = node.parentElement) {
      if (getComputedStyle(node).display === "none") return false;
    }
    return true;
  }).sort((a, b) => (a.tabIndex || Infinity) - (b.tabIndex || Infinity));
}

function namedRadio(el: Element | null): el is HTMLInputElement {
  return el instanceof HTMLInputElement && el.type === "radio" && el.name !== "";
}

function sameGroup(a: Element, b: Element | null) {
  return namedRadio(a) && namedRadio(b) && a.name === b.name &&
    a.form === b.form && a.getRootNode() === b.getRootNode();
}

// A group contributes one stop. With no eligible selection, enter from the
// direction of travel. Leave selection itself (including arrows) to the browser.
function tabStops(panel: HTMLElement, reverse: boolean) {
  const controls = eligibleControls(panel);
  return controls.filter(el => {
    if (!namedRadio(el)) return true;
    const group = controls.filter((member): member is HTMLInputElement => sameGroup(el, member));
    return el === (group.find(member => member.checked) ?? group[reverse ? group.length - 1 : 0]);
  });
}

function restore(target: Element | null | undefined) {
  if (!(target instanceof HTMLElement) || !target.isConnected || target === document.body ||
      target.matches(':disabled, [aria-disabled="true"]') || target.closest('[inert], [hidden], [aria-hidden="true"]')) return;
  const modal = document.querySelector('[aria-modal="true"]');
  if (modal && !modal.contains(target)) return;
  if (getComputedStyle(target).visibility !== "visible") return;
  for (let node: HTMLElement | null = target; node; node = node.parentElement) {
    if (getComputedStyle(node).display === "none") return;
  }
  target.focus();
}

function restoreFocus(trigger: Element | null, fallback?: RefObject<HTMLElement | null>) {
  if (document.activeElement !== document.body) return;
  restore(trigger);
  // Read at close, since the replacement link does not exist when the dialog opens.
  if (document.activeElement === document.body) restore(fallback?.current);
}

/**
 * Label-agnostic base (no i18n import, so operator-only screens do not pull the locale catalogues into their
 * bundle). Candidate screens use `ConfirmDialog`, which supplies localized default labels.
 *
 * Accessible confirmation dialog for destructive or access-changing actions (P10B-W9.8).
 *
 * - `role="alertdialog"` + `aria-modal`, labelled by its title and described by its body.
 * - Initial focus lands on **Cancel** (the safe default), never on the destructive button.
 * - Focus is trapped inside while open; Escape and the backdrop cancel (unless an action is running).
 * - Focus returns to the element that opened it. Background scrolling is locked while open.
 * - While `busy` both buttons are disabled so a destructive write cannot be fired twice; a failed action
 *   shows `error` inside the dialog (role="alert") and leaves it open. Writes are never auto-retried.
 * Destructive intent is conveyed by text + the danger-bordered confirm button, not by colour alone.
 */
export function ConfirmDialogBase({
  open,
  title,
  children,
  confirmLabel,
  cancelLabel,
  busyLabel,
  busy = false,
  error,
  onConfirm,
  onCancel,
  testId,
  restoreFocusFallback,
}: {
  open: boolean;
  title: string;
  children?: ReactNode;
  confirmLabel: string;
  cancelLabel: string;
  busyLabel: string;
  busy?: boolean;
  error?: string | null;
  onConfirm: () => void;
  onCancel: () => void;
  testId?: string;
  restoreFocusFallback?: RefObject<HTMLElement | null>;
}) {
  const titleId = useId();
  const descId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const opener = useRef<Element | null>(null);
  const busyRef = useRef(busy);
  busyRef.current = busy;

  useLayoutEffect(() => {
    if (!open) return;
    const panel = panelRef.current!;
    if (!panel.contains(document.activeElement)) opener.current = document.activeElement;
    const keepInside = (event: FocusEvent) => {
      if (event.target instanceof HTMLElement && !event.target.closest('[role="alertdialog"], [role="dialog"]')) {
        (busyRef.current ? panel : cancelRef.current)?.focus();
      }
    };
    (busyRef.current ? panel : cancelRef.current)?.focus();
    document.addEventListener("focusin", keepInside);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("focusin", keepInside);
      document.body.style.overflow = previousOverflow;
    };
  }, [open]);

  // Passive cleanup runs after the replacement UI has attached its refs.
  // Never move focus away from a destination, another dialog or a user choice.
  useEffect(() => {
    if (!open) return;
    const trigger = opener.current;
    return () => restoreFocus(trigger, restoreFocusFallback);
  }, [open, restoreFocusFallback]);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (!open || !panel) return;
    if (eligibleControls(panel).some(el => el === document.activeElement)) return;
    // A native disabled button can drop focus to the document. Park on the
    // named panel during the write and return to Cancel on refusal.
    (busy ? panel : cancelRef.current)?.focus();
  }, [open, busy]);

  if (!open) return null;

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      if (!busyRef.current) onCancel();
      return;
    }
    if (e.key !== "Tab") return;
    const panel = e.currentTarget as HTMLElement;
    const stops = tabStops(panel, e.shiftKey);
    const active = document.activeElement;
    const index = stops.findIndex(el => el === active || sameGroup(el, active));
    const next = index < 0 ? undefined : stops[index + (e.shiftKey ? -1 : 1)];
    if (!next || namedRadio(active) || namedRadio(next)) {
      e.preventDefault();
      (next ?? stops[e.shiftKey ? stops.length - 1 : 0] ?? panel).focus();
    }
  };

  return (
    <div
      className="fixed inset-0 z-modal flex items-end justify-center bg-black/50 p-3 sm:items-center"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          e.preventDefault();
          if (!busy) onCancel();
        }
      }}
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        onMouseDown={e => {
          if (busy && !(e.target instanceof HTMLElement && eligibleControls(e.currentTarget).includes(e.target))) e.preventDefault();
        }}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
        data-testid={testId}
        onKeyDown={onKeyDown}
        className="max-h-[90vh] w-full max-w-[480px] overflow-y-auto rounded-lg border border-border bg-surface p-5 shadow-lg"
      >
        <h2 id={titleId} className="text-lg font-semibold text-foreground">
          {title}
        </h2>
        <div id={descId} className="mt-3 space-y-3 text-sm text-muted [overflow-wrap:anywhere]">
          {children}
        </div>
        {error ? (
          <p role="alert" className="mt-3 rounded border border-danger px-3 py-2 text-sm text-foreground">
            {error}
          </p>
        ) : null}
        <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="min-h-[44px] rounded border border-border-strong px-4 text-sm font-semibold text-foreground hover:bg-surface-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent focus-visible:outline-offset-2 disabled:opacity-50"
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={busy}
            aria-busy={busy}
            className="min-h-[44px] rounded border-2 border-danger bg-surface px-4 text-sm font-semibold text-foreground hover:bg-surface-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent focus-visible:outline-offset-2 disabled:opacity-50"
          >
            {busy ? busyLabel : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
