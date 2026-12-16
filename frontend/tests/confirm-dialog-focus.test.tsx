import { createRef, useState, type ReactNode, type RefObject } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { ActionDialog } from "@/components/admin/ActionDialog";
import { useStepUp } from "@/components/admin/StepUp";
import { ApiError } from "@/lib/api/errors";
import { ConfirmDialogBase } from "@/components/ui/ConfirmDialogBase";

const cancel = vi.fn();
function dialog(busy: boolean, content = true) {
  return <ConfirmDialogBase open title="Review" confirmLabel="Confirm" cancelLabel="Cancel"
    busyLabel="Saving" busy={busy} onCancel={cancel} onConfirm={vi.fn()}>
    {content && <>
      <input hidden /><input type="hidden" /><button disabled>Disabled</button>
      <input aria-label="Name" />
      <a href="/help">Help</a>
      <textarea aria-label="Notes" />
      <select aria-label="Options"><option>One</option></select>
      <button tabIndex={-1}>Skip</button>
      <div style={{ display: "none" }}><input /></div>
      <fieldset disabled><input /></fieldset>
    </>}
  </ConfirmDialogBase>;
}

it("cycles through native inputs, links and buttons, skipping hidden and disabled controls", async () => {
  const user = userEvent.setup();
  const page = render(dialog(false));
  const inside = within(screen.getByRole("alertdialog", { name: "Review" }));
  const first = inside.getByLabelText("Name");
  expect(inside.getByText("Cancel")).toHaveFocus();
  for (const target of [inside.getByText("Confirm"), first, inside.getByText("Help"), inside.getByLabelText("Notes"), inside.getByLabelText("Options"), inside.getByText("Cancel")]) {
    await user.tab();
    expect(target).toHaveFocus();
  }
  first.focus();
  await user.tab({ shift: true });
  expect(inside.getByText("Confirm")).toHaveFocus();
  page.rerender(dialog(true));
  expect(inside.getByLabelText("Options").closest('[role="alertdialog"]')).toContainElement(document.activeElement as HTMLElement);
  first.focus();
  await user.tab({ shift: true });
  expect(inside.getByLabelText("Options")).toHaveFocus();
  await user.tab();
  expect(first).toHaveFocus();
  page.rerender(dialog(false));
  expect(first).toHaveFocus();
});

it("keeps keyboard focus and refuses dismissal without any enabled buttons", async () => {
  const user = userEvent.setup();
  const page = render(dialog(false, false));
  screen.getByText("Confirm").focus();
  page.rerender(dialog(true, false));
  const panel = screen.getByRole("alertdialog");
  expect(panel).toHaveFocus();
  await user.tab();
  await user.tab({ shift: true });
  await user.keyboard("{Escape}");
  expect(panel).toHaveFocus();
  expect(cancel).not.toHaveBeenCalled();
  page.rerender(dialog(false, false));
  expect(screen.getByText("Cancel")).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(cancel).toHaveBeenCalledTimes(1);
});

function restoration(open: boolean, mode: "connected" | "removed" | "disabled", fallback: RefObject<HTMLAnchorElement | null>) {
  return <>
    {mode !== "removed" && <button disabled={mode === "disabled"}>Opener</button>}
    {!open && <a href="/list" ref={fallback}>List</a>}
    <ConfirmDialogBase open={open} title="Review" confirmLabel="Confirm" cancelLabel="Cancel"
      busyLabel="Saving" onConfirm={vi.fn()} onCancel={vi.fn()} restoreFocusFallback={fallback} />
  </>;
}

it.each(["connected", "removed", "disabled"] as const)("restores a safe target for a %s opener", mode => {
  const fallback = createRef<HTMLAnchorElement>();
  const view = render(restoration(false, "connected", fallback));
  screen.getByText("Opener").focus();
  view.rerender(restoration(true, "connected", fallback));
  expect(screen.getByText("Cancel")).toHaveFocus();
  view.rerender(restoration(false, mode, fallback));
  expect(mode === "connected" ? screen.getByText("Opener") : screen.getByText("List")).toHaveFocus();
});

function radios(children: ReactNode) {
  return <ConfirmDialogBase open title="Review" confirmLabel="Confirm" cancelLabel="Cancel"
    busyLabel="Saving" onConfirm={vi.fn()} onCancel={vi.fn()}>{children}</ConfirmDialogBase>;
}

it("recomputes directional group entry when the checked radio is unavailable", async () => {
  const user = userEvent.setup();
  const options = (single: boolean) => radios(<>
    <input type="radio" name="role" disabled defaultChecked />
    <input type="radio" name="role" hidden />
    <input type="radio" name="role" aria-label="First" />
    <input type="radio" name="role" aria-label="Last" disabled={single} />
    <span inert><input type="radio" name="role" /></span>
    <input type="radio" name="role" tabIndex={-1} />
    <span style={{ display: "none" }}><input type="radio" name="role" /></span>
  </>);
  const view = render(options(false));
  const first = screen.getByLabelText("First");
  await user.tab({ shift: true });
  expect(screen.getByLabelText("Last")).toHaveFocus();
  await user.tab({ shift: true });
  expect(screen.getByText("Confirm")).toHaveFocus();
  await user.tab();
  expect(first).toHaveFocus();
  await user.tab();
  expect(screen.getByText("Cancel")).toHaveFocus();
  view.rerender(options(true));
  await user.tab({ shift: true });
  expect(first).toHaveFocus();
  expect(first).not.toBeChecked();
  await user.tab({ shift: true });
  await user.tab();
  expect(first).toHaveFocus();
});

it("keeps explicit form owners and unnamed radios independent", async () => {
  const user = userEvent.setup();
  render(radios(<>
    <form id="a" /><form id="b" />
    <input type="radio" form="a" name="role" />
    <input type="radio" form="a" name="role" defaultChecked aria-label="A" />
    <input type="radio" form="b" name="role" defaultChecked aria-label="B" />
    <input type="radio" aria-label="C" /><input type="radio" aria-label="D" />
  </>));
  await user.tab();
  for (const label of ["A", "B", "C", "D"]) {
    await user.tab();
    expect(screen.getByLabelText(label)).toHaveFocus();
  }
  for (const label of ["C", "B", "A"]) {
    await user.tab({ shift: true });
    expect(screen.getByLabelText(label)).toHaveFocus();
  }
});

it("leaves a replacement destination's focus intact", () => {
  const fallback = createRef<HTMLAnchorElement>();
  const view = render(restoration(false, "connected", fallback));
  screen.getByText("Opener").focus();
  view.rerender(restoration(true, "connected", fallback));
  view.rerender(<><button ref={el => { el?.focus(); }}>Destination</button><a ref={fallback} href="/list">List</a></>);
  expect(screen.getByText("Destination")).toHaveFocus();
});

function AdminPair() {
  const [open, setOpen] = useState(false);
  const step = useStepUp(async () => undefined);
  return <>
    <button onClick={() => setOpen(true)}>Outer opener</button>
    <ActionDialog open={open} title="Outer review" confirmLabel="Continue" onClose={() => setOpen(false)}
      onConfirm={async () => {
        await step.run(async () => {
          throw new ApiError({ kind: "forbidden", code: "step_up_required", status: 403, message: "required" });
        });
      }}>
      <p>Outer</p>
    </ActionDialog>
    {step.dialog}
  </>;
}

it("keeps password step-up above Admin confirmation and restores focus on each Escape", async () => {
  const user = userEvent.setup();
  const previous = document.body.style.overflow;
  render(<AdminPair />);
  const opener = screen.getByText("Outer opener");
  await user.click(opener);
  await user.click(screen.getByText("Continue"));
  const top = await screen.findByTestId("step-up-dialog");
  expect(within(top).getByText("Cancel")).toHaveFocus();
  opener.focus();
  expect(top).toContainElement(document.activeElement as HTMLElement);
  await user.keyboard("{Escape}");
  expect(screen.queryByTestId("step-up-dialog")).toBeNull();
  expect(document.body.style.overflow).toBe("hidden");
  expect(screen.getByText("Cancel")).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(opener).toHaveFocus();
  expect(document.body.style.overflow).toBe(previous);
});
