#!/usr/bin/env python
"""P10B-W9.8 candidate data-controls evaluation (deterministic, offline, 0 paid/live calls).

Invariants: export_scope_truthful, export_no_secrets_or_storage_keys, delete_routes_owner_scoped,
writes_never_retried, destructive_default_focus_is_cancel, no_window_confirm, no_invented_retention_periods,
no_fabricated_legal_history, no_admin_privacy_surface, no_unreviewed_privacy_schema_change, slogan_not_in_privacy_copy.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# TEST ISOLATION (W10.14): importing the pytest isolation module redirects DATABASE_URL/Chroma to a temp directory, disables .env and makes any non-temp engine FAIL FAST,
# so this evaluator can never write a developer store.
import tests.conftest  # noqa: E402,F401

from sqlalchemy import create_engine  # noqa: E402

from src import persistence as P  # noqa: E402
from src.application.data_export import build_candidate_export  # noqa: E402
from src.persistence import Base, make_session_factory  # noqa: E402
from src.repository import InterviewRepository  # noqa: E402


# Migrations up to and including this revision were reviewed under the earlier "no migration added" rule (W9.8) and are historical. Every LATER migration, whatever its
# number, may not touch a table that holds candidate privacy, export, deletion or ownership data.
PRIVACY_BASELINE_REVISION = 39
PRIVACY_TABLES = frozenset({
    "users", "auth_sessions", "auth_tokens", "account_identities", "password_credentials", "user_preferences", "user_feedback", "legal_acceptances",
    "candidate_documents", "document_versions", "document_claims", "candidate_stories", "story_evidence", "opportunities",
    "interviews", "interview_sessions", "questions", "answers", "reports", "preparation_runs", "preparation_packs", "preparation_memories",
    "privacy_requests", "billing_account_closures", "share_grants", "workspaces", "workspace_memberships", "workspace_invitations",
    "workspace_ownership_transfers",
})


# Reviewed, narrow exceptions (04A): a migration whose file name ends with the key may touch EXACTLY the listed privacy tables and no other (anything else it
# touches, or any other migration touching any privacy table, still fails). Keyed by the stable name suffix, not by number, because migrations are re-chained
# (renumbered) at merge. 04A: archive, Opportunity link, self-confirmation, answer evidence and use attribution for stories (additive, fail-closed downgrade).
REVIEWED_PRIVACY_MIGRATIONS: dict[str, frozenset[str]] = {
    "_story_bank_completion.py": frozenset({"candidate_stories", "answers", "opportunities", "users"}),
    # 04B completion: a NEW table for the two-step ownership transfer (token and address stored only as hashes). It is itself an ownership-data table, so it is
    # protected from now on; this one file may create and drop it and touch nothing else (its foreign keys only reference workspaces and users). Additive, with a
    # fail-closed downgrade (refuses while any transfer row exists).
    "_workspace_ownership_transfers.py": frozenset({"workspace_ownership_transfers"}),
}


def migration_tables_touched(source: str, known_tables: set[str]) -> set[str]:
    """Known table names referenced by a migration's CODE (string literals only; the docstring and comments are ignored)."""
    import ast

    tree = ast.parse(source)
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(getattr(tree.body[0], "value", None), ast.Constant):
        tree.body = tree.body[1:]                                                    # drop the module docstring
    # A ForeignKey / ForeignKeyConstraint TARGET ("users.id") only REFERENCES a table from a NEW child table; it neither alters nor reads it (03E1: an owner FK with ON DELETE CASCADE is how
    # a new table is erased with the account). Only that exact "<table>.<column>" form inside those two constructors is skipped; every other literal (create/alter/drop of the table,
    # op.create_foreign_key, SQL text) still counts.
    fk_targets: set[int] = set()
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        fn = call.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
        if name in ("ForeignKey", "ForeignKeyConstraint"):
            for arg in call.args:
                for node in ast.walk(arg):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[a-z_]+\.[a-z_]+", node.value):
                        fk_targets.add(id(node))
    literals = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in fk_targets]
    touched: set[str] = set()
    for text in literals:
        for table in known_tables:
            if text == table or re.search(rf"\b{re.escape(table)}\b", text):
                touched.add(table)
    return touched


def post_baseline_privacy_touches(versions_dir: Path, known_tables: set[str], baseline: int = PRIVACY_BASELINE_REVISION, privacy_tables: frozenset[str] = PRIVACY_TABLES) -> dict[str, list[str]]:
    """Migrations after the baseline that touch a privacy table: {file name: [tables]} (empty means the invariant holds)."""
    offenders: dict[str, list[str]] = {}
    for path in sorted(versions_dir.glob("0*.py")):
        number = int(path.name.split("_", 1)[0])
        if number <= baseline:
            continue
        hit = migration_tables_touched(path.read_text(encoding="utf-8"), known_tables) & privacy_tables
        for suffix, allowed in REVIEWED_PRIVACY_MIGRATIONS.items():
            if path.name.endswith(suffix):
                hit = hit - allowed
        if hit:
            offenders[path.name] = sorted(hit)
    return offenders


def _read(rel: str) -> str:
    p = ROOT / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


# CI runs this evaluator without a TS toolchain. This is a closed grammar for the
# dialog module. Consume in execution order, with no gaps for unexamined statements.
# New helpers, effects or JSX shapes require review. The React tests separately
# exercise real rendering, focus movement and callback dispatch.
_DIALOG_TOKEN = re.compile(
    r'''[ \t\r\n\f\v\u2028\u2029]+|//[^\r\n\u2028\u2029]*|/\*.*?\*/|"[^"\\]*"|'[^'\\]*'|'''
    r'''[\w$]+|===|!==|=>|\?\.|\?\?|&&|\|\||\.\.\.|[^\s"'`\\]''', re.DOTALL,
)


def _dialog_tokens(source: str):
    """Match at the cursor. Never search inside a skipped or unsupported literal."""
    pos = 0
    newline = comment = False
    while pos < len(source):
        match = _DIALOG_TOKEN.match(source, pos)
        if not match:
            raise ValueError("unsupported dialog syntax")
        token = match.group()
        pos = match.end()
        if token.isspace() or token.startswith(("//", "/*")):
            if not token.isspace():
                if "@jsx" in token:
                    raise ValueError("unreviewed JSX directive")
                comment = True
            newline |= bool(re.search(r"[\n\r\u2028\u2029]", token))
            continue
        if token.startswith("'"):
            token = '"' + token[1:-1] + '"'
        yield token, newline, comment
        newline = comment = False
    yield "", True, comment


class _DialogReader:
    def __init__(self, source: str):
        self.token = ""
        self.in_view = False
        self.tokens = _dialog_tokens(source)
        self.advance()

    def advance(self):
        previous = self.token
        self.token, self.newline, self.comment = next(self.tokens)
        # JS-style comments in JSX children can contain live markup.
        # A comment alone inside an expression container is inert. Consume it
        # only at a reviewed child position, never as the supplied content.
        if self.in_view and self.comment and not (previous == "{" and self.token == "}"):
            raise ValueError("ambiguous comment inside dialog markup")

    def require(self, pattern: str, reason: str):
        """Match a production at the cursor. Only omit safe statement terminators."""
        for expected, _, _ in _dialog_tokens(pattern):
            if not expected:
                break
            if expected == ";" and self.token != ";":
                if self.token in ("}", "") or (self.newline and self.token in {
                    "const", "if", "return", "document", "useEffect", "useLayoutEffect",
                    "busyRef", "import", "function", "export", "target", "e", "for", "restore", "opener",
                }):
                    continue
            if self.token != expected:
                raise ValueError(reason)
            self.advance()
            if expected == "return" and self.newline and self.token not in (";", "}"):
                raise ValueError("line break changes the return value")

    def child(self, binding: str, reason: str):
        self.require("{", reason)
        if self.token == "}" and self.comment:
            self.require("}{", reason)
        self.require(binding + "}", reason)

    def tag(self, name: str, layout: str, **attributes: str):
        """Accept each named prop exactly once, in any order. Never merge spreads."""
        reason = f"missing or conflicting {layout} attributes"
        self.require("<" + name, reason)
        remaining = {key.replace("_", "-"): value for key, value in attributes.items()}
        remaining["className"] = ""
        while self.token != ">":
            key = self.token
            self.advance_if_attribute(reason)
            while self.token == "-":
                self.advance()
                key += "-" + self.token
                self.advance_if_attribute(reason)
            if key not in remaining:
                raise ValueError(reason)
            value = remaining.pop(key)
            self.require("=", reason)
            if key == "className":
                # Only HTML class separators count. A non-breaking space, for
                # instance, joins two utilities into a different class name.
                if not self.token.startswith('"'):
                    raise ValueError(f"{layout} needs a static className")
                classes = re.findall(r"[^ \t\r\n\f]+", self.token[1:-1])
                if sorted(classes) != sorted(_DIALOG_LAYOUT[layout].split()):
                    raise ValueError(f"unreviewed {layout} layout")
                self.advance()
            elif key == "onClick":
                self.require("{", reason)
                callback = value[1:-1]
                self.require(f"({callback})" if self.token == "(" else callback, reason)
                self.require("}", reason)
            else:
                self.require(value, reason)
        if remaining:
            raise ValueError(reason)
        self.advance()

    def advance_if_attribute(self, reason: str):
        if not re.fullmatch(r"[a-zA-Z]+", self.token):
            raise ValueError(reason)
        self.advance()


# Reviewed static utilities by structural role. A valid backdrop class can make
# a button cover its siblings. Compare the entire multiset for each role, so
# reordering is harmless but transfers, omissions and duplicates fail closed.
_BUTTON_CLASSES = (
    "min-h-[44px] rounded px-4 text-sm text-foreground hover:bg-surface-2 "
    "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent "
    "focus-visible:outline-offset-2 disabled:opacity-50"
)
_DIALOG_LAYOUT = {
    "backdrop": "fixed inset-0 z-modal flex items-end justify-center bg-black/50 p-3 sm:items-center",
    "panel": "max-h-[90vh] w-full max-w-[480px] overflow-y-auto rounded-lg border border-border bg-surface p-5 shadow-lg",
    "title": "text-lg font-semibold text-foreground",
    "description": "mt-3 space-y-3 text-sm text-muted [overflow-wrap:anywhere]",
    "alert": "mt-3 rounded border border-danger px-3 py-2 text-sm text-foreground",
    "actions": "mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end",
    "cancel": f"{_BUTTON_CLASSES} border border-border-strong font-semibold",
    "confirm": f"{_BUTTON_CLASSES} border-2 border-danger bg-surface font-semibold",
}


def _focus_helpers(reader: _DialogReader):
    # These are the only executable dependencies of traversal and restoration.
    reader.require("""
        "use client";
        import { useEffect, useLayoutEffect, useId, useRef } from "react";
        import type { ReactNode, RefObject } from "react";
    """, "unexpected dialog imports")
    reader.require("""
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
    """, "eligible controls or tab order changed")
    reader.require("""
        function namedRadio(el: Element | null): el is HTMLInputElement {
          return el instanceof HTMLInputElement && el.type === "radio" && el.name !== "";
        }
        function sameGroup(a: Element, b: Element | null) {
          return namedRadio(a) && namedRadio(b) && a.name === b.name &&
            a.form === b.form && a.getRootNode() === b.getRootNode();
        }
        function tabStops(panel: HTMLElement, reverse: boolean) {
          const controls = eligibleControls(panel);
          return controls.filter(el => {
            if (!namedRadio(el)) return true;
            const group = controls.filter((member): member is HTMLInputElement => sameGroup(el, member));
            return el === (group.find(member => member.checked) ?? group[reverse ? group.length - 1 : 0]);
          });
        }
    """, "radio grouping or traversal changed")
    reader.require("""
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
          if (document.activeElement === document.body) restore(fallback?.current);
        }
    """, "unsafe focus restoration")


def _focus_effects(reader: _DialogReader):
    reader.require("""
        export function ConfirmDialogBase({
          open, title, children, confirmLabel, cancelLabel, busyLabel, busy = false,
          error, onConfirm, onCancel, testId, restoreFocusFallback,
        }: {
    """, "unexpected export or incoming control bindings")
    # Skip only the inline prop type. No defaults, nested bodies or executable
    # expressions are accepted between the binding pattern and the function body.
    while reader.token != "}":
        if not re.fullmatch(r"[a-zA-Z]+|[?:;|<>()]|=>", reader.token):
            raise ValueError("unsupported dialog prop type")
        reader.advance()
    reader.require("""
        }) {
          const titleId = useId();
          const descId = useId();
          const panelRef = useRef<HTMLDivElement>(null);
          const cancelRef = useRef<HTMLButtonElement>(null);
          const opener = useRef<Element | null>(null);
          const busyRef = useRef(busy);
          busyRef.current = busy;
    """, "unexpected dialog initialization")
    reader.require("""
        useLayoutEffect(() => {
          if (!open) return;
          const panel = panelRef.current!;
          if (!panel.contains(document.activeElement)) opener.current = document.activeElement;
          const keepInside = (event: FocusEvent) => {
            if (event.target instanceof HTMLElement && !event.target.closest('[role="alertdialog"], [role="dialog"]')) {
              (busyRef.current ? panel : cancelRef.current)?.focus();
            }
          }
    """, "unexpected containment handler")
    # Only this block-bodied arrow declaration can omit its terminator
    # before the next parenthesized expression at a line break.
    if reader.token == ";" or not reader.newline:
        reader.require(";", "missing containment handler terminator")
    reader.require("""
          (busyRef.current ? panel : cancelRef.current)?.focus();
          document.addEventListener("focusin", keepInside);
          const previousOverflow = document.body.style.overflow;
          document.body.style.overflow = "hidden";
          return () => {
            document.removeEventListener("focusin", keepInside);
            document.body.style.overflow = previousOverflow;
          };
        }, [open]);
    """, "unexpected opening focus, containment or cleanup")
    reader.require("""
        useEffect(() => {
          if (!open) return;
          const trigger = opener.current;
          return () => restoreFocus(trigger, restoreFocusFallback);
        }, [open, restoreFocusFallback]);
        useLayoutEffect(() => {
          const panel = panelRef.current;
          if (!open || !panel) return;
          if (eligibleControls(panel).some(el => el === document.activeElement)) return;
          (busy ? panel : cancelRef.current)?.focus();
        }, [open, busy]);
        if (!open) return null;
    """, "unexpected recovery, refusal or close behavior")
    reader.require("""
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
    """, "unexpected Escape or Tab behavior")


def _dialog_view(reader: _DialogReader):
    reader.require("return (", "dialog must be returned directly")
    reader.in_view = True
    reader.tag("div", "backdrop", onMouseDown="""{(e) => {
        if (e.target === e.currentTarget) {
          e.preventDefault();
          if (!busy) onCancel();
        }
    }}""")
    reader.tag("div", "panel", ref="{panelRef}", tabIndex="{-1}", role='"alertdialog"', aria_modal='"true"',
               aria_labelledby="{titleId}", aria_describedby="{descId}", data_testid="{testId}",
               onKeyDown="{onKeyDown}", onMouseDown="""{e => {
                   if (busy && !(e.target instanceof HTMLElement && eligibleControls(e.currentTarget).includes(e.target))) e.preventDefault();
               }}""")
    reader.tag("h2", "title", id="{titleId}")
    reader.child("title", "missing accessible title")
    reader.require("</h2>", "missing accessible title")
    reader.tag("div", "description", id="{descId}")
    reader.child("children", "missing accessible description")
    reader.require("</div>", "missing accessible description")
    reader.require("{error ? (", "refusal must render feedback")
    reader.tag("p", "alert", role='"alert"')
    reader.child("error", "missing visible refusal feedback")
    reader.require("</p>) : null}", "missing visible refusal feedback")
    reader.tag("div", "actions")
    reader.tag("button", "cancel", ref="{cancelRef}", type='"button"', onClick="{onCancel}", disabled="{busy}")
    reader.require("{cancelLabel}</button>", "missing idle Cancel")
    reader.tag("button", "confirm", type='"button"', onClick="{onConfirm}", disabled="{busy}", aria_busy="{busy}")
    reader.require("{busy ? busyLabel : confirmLabel}</button></div></div></div>);", "unexpected dialog action or return")
    reader.in_view = False
    reader.require("}", "unexpected code after dialog return")
    if reader.token:
        raise ValueError("unexpected code outside dialog")


def _dialog_failure(source: str) -> str:
    try:
        reader = _DialogReader(source)
        _focus_helpers(reader)
        _focus_effects(reader)
        _dialog_view(reader)
    except ValueError as exc:
        return str(exc)
    return ""


def destructive_default_focus_is_cancel(source: str) -> bool:
    return not _dialog_failure(source)




def delete_routes_owner_scoped() -> bool:
    """Exercise the actual route and atomic helper, rather than a method-name spelling.

    Identity is supplied only by this isolated evaluator's dependency. No provider
    or existing application database participates in this behavioral gate.
    """
    from fastapi import Header, HTTPException
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.pool import StaticPool

    from src.api import dependencies as deps
    from src.api.main import create_app
    from src.application.sharing_service import SharingService
    from src.auth_repository import AuditRepository
    from src.interview.session_repository import DurableInterviewSessionStore
    from src.workspace_repository import WorkspaceRepository

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    client = None
    try:
        Base.metadata.create_all(engine)
        sf = make_session_factory(engine)
        repo, store = InterviewRepository(sf), DurableInterviewSessionStore(sf)
        with sf() as db:
            owner, other = P.User(subject="delete-owner", provider="test"), P.User(subject="delete-other", provider="test")
            db.add_all([owner, other]); db.flush()
            owner_id, other_id = owner.id, other.id
            db.commit()
        owner_sid, other_sid = store.create(owner_id), store.create(other_id)
        payload = {"configuration": {"target_role": "Synthetic role"}, "status": "completed", "questions": []}
        owner_report = repo.save_interview(owner_id, payload, source_session_id=owner_sid)
        other_report = repo.save_interview(other_id, payload, source_session_id=other_sid)
        audit = AuditRepository(sf)
        sharing = SharingService(workspaces=WorkspaceRepository(sf), audit=audit)
        app = create_app()
        def identity(x_evaluator_user: str | None = Header(default=None)):
            if x_evaluator_user not in (str(owner_id), str(other_id)):
                raise HTTPException(401, "Authentication required.")
            return int(x_evaluator_user)
        def dependency(value):
            return lambda: value
        for dep, value in ((deps.get_repository, repo), (deps.get_session_store, store),
                           (deps.get_sharing_service, sharing), (deps.get_audit_repository, audit)):
            app.dependency_overrides[dep] = dependency(value)
        app.dependency_overrides[deps.get_current_user_id] = identity
        client = TestClient(app, raise_server_exceptions=False)
        def snapshot():
            with sf() as db:
                return {name: [repr(tuple(row)) for row in db.execute(
                    select(Base.metadata.tables[name]).order_by(*Base.metadata.tables[name].primary_key.columns))]
                    for name in ("interviews", "interview_sessions", "audit_events")}
        path = f"/api/v1/history/interviews/{owner_report}"
        before = snapshot()
        if client.delete(path, headers={"X-Evaluator-User": str(other_id)}).status_code != 404 or snapshot() != before:
            return False
        if client.delete(path).status_code != 401 or snapshot() != before:
            return False
        accepted = client.delete(path, headers={"X-Evaluator-User": str(owner_id)})
        if accepted.status_code != 200 or accepted.json() != {"deleted": True}:
            return False
        with sf() as db:
            events = db.scalars(select(P.AuditEvent).where(P.AuditEvent.event_type == "interview.deleted")).all()
            intact = (db.get(P.Interview, owner_report) is None and db.get(P.InterviewSession, owner_sid) is None
                      and db.get(P.Interview, other_report) is not None and db.get(P.InterviewSession, other_sid) is not None
                      and len(events) == 1 and events[0].actor_user_id == owner_id
                      and events[0].event_type == "interview.deleted" and events[0].target_id == str(owner_report))
        after = snapshot()
        return bool(intact
                    and all(len(after[name]) == len(before[name]) - 1 and set(after[name]).issubset(before[name])
                            for name in ("interviews", "interview_sessions"))
                    and len(after["audit_events"]) == len(before["audit_events"]) + 1
                    and set(before["audit_events"]).issubset(after["audit_events"])
                    and client.delete(path, headers={"X-Evaluator-User": str(owner_id)}).status_code == 404
                    and snapshot() == after)
    finally:
        if client is not None:
            client.close()
        engine.dispose()


def run() -> dict[str, tuple[bool, str]]:
    out: dict[str, tuple[bool, str]] = {}

    def check(name: str, ok: bool, detail: str = "") -> None:
        out[name] = (bool(ok), detail)

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sf = make_session_factory(engine)
    repo = InterviewRepository(sf)
    with sf() as s:
        u = P.User(subject="a", provider="password", email="a@ex.com", display_name="A")
        v = P.User(subject="b", provider="password", email="b@ex.com", display_name="B")
        s.add_all([u, v])
        s.flush()
        doc = P.CandidateDocument(user_id=u.id, title="CV")
        s.add(doc)
        s.flush()
        s.add(P.DocumentVersion(document_id=doc.id, version=1, original_filename="cv.txt",
                                mime_type="text/plain", size_bytes=3, storage_key="SECRET-KEY",
                                status="ready"))
        s.add(P.PreparationMemory(user_id=u.id, category="strength", summary="mine"))
        s.add(P.PreparationMemory(user_id=v.id, category="strength", summary="theirs"))
        s.commit()
        uid = u.id

    class _Acct:
        email, tier, status, email_verified = "a@ex.com", "basic", "active", True

    ex = build_candidate_export(user_id=uid, session_factory=sf, repo=repo, account=_Acct())
    text = repr(ex)
    check("export_scope_truthful",
          ex["format"] == "ask4mo.candidate-export.v1" and ex["scope"]["included"] and ex["scope"]["not_included"]
          and [m["summary"] for m in ex["memories"]] == ["mine"],
          "scope stated in the file; only the owner's rows")
    check("export_no_secrets_or_storage_keys",
          "SECRET-KEY" not in text and "storage_key" not in text and "password_hash" not in text and "theirs" not in text,
          "no storage keys, hashes or other users' rows")
    check("no_fabricated_legal_history", ex["legal_acceptance"] == {"recorded": False},
          "acceptance history is reported as not recorded, never invented")

    check("delete_routes_owner_scoped", delete_routes_owner_scoped(),
          "real route: foreign/anonymous refusal without mutation; owned atomic deletion; other owner preserved; repeat 404")

    retry = _read("frontend/lib/api/retry.ts")
    idem = retry.split("function isIdempotent")[1].split("}")[0] if "function isIdempotent" in retry else ""
    check("writes_never_retried",
          '"GET"' in idem and all(v not in idem for v in ("POST", "PATCH", "PUT", "DELETE")),
          "only GET/HEAD are retried")

    # W10.2: the behaviour lives in ConfirmDialogBase (label-agnostic); ConfirmDialog adds localized labels.
    dialog = _read("frontend/components/ui/ConfirmDialogBase.tsx")
    failure = _dialog_failure(dialog)
    check("destructive_default_focus_is_cancel", not failure,
          failure or "Cancel on idle open and refusal, focusable panel while busy, contained alertdialog")

    center = _read("frontend/components/account/DataPrivacyCenter.tsx")
    check("no_window_confirm", "window.confirm" not in center and "confirm(" not in center.replace("onConfirm", "").replace("const confirm", "").replace("confirm =", ""),
          "uses the accessible ConfirmDialog")

    en = _read("frontend/lib/i18n/messages/w98/en.ts")
    check("no_invented_retention_periods",
          not re.search(r"\b\d+\s*(day|days|month|months|year|years)\b", en, re.I),
          "no numeric retention periods in candidate copy")
    check("slogan_not_in_privacy_copy", "Ask More" not in en, "slogan is not re-stated or translated here")

    admin = _read("src/api/routes/admin.py")
    check("no_admin_privacy_surface", "/privacy/data" not in admin and "export_candidate" not in admin,
          "W10 owns admin privacy operations")

    offenders = post_baseline_privacy_touches(ROOT / "migrations/versions", set(Base.metadata.tables))
    check("no_unreviewed_privacy_schema_change", not offenders,
          "no migration after the W9.8 baseline touches a candidate privacy, export, deletion or ownership table" if not offenders else f"privacy tables touched: {offenders}")

    # --- 05E: deletion completeness, audit allow-list, acceptance history (deterministic, in-memory) ---
    from types import SimpleNamespace

    from src import audit_allowlist as AL
    from src.application.account_deletion_service import AccountDeletionService
    from src.privacy import erasure
    from tests._erasure_world_05e import STATE_OVERRIDES, make_row

    check("erasure_inventory_is_complete", erasure.unclassified_user_like_columns() == [] and len(erasure.user_references()) >= 55,
          f"{len(erasure.user_references())} user-referencing columns derived from the schema; none unclassified")
    e2 = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(e2)
    sf2 = make_session_factory(e2)
    with sf2() as s:
        victim, bystander = P.User(subject="v", provider="password", email="v@ex.com"), P.User(subject="b", provider="password", email="b@ex.com")
        s.add_all([victim, bystander])
        s.flush()
        refs = [r for r in erasure.user_references() if r.table != "preparation_runs"]
        for ref in refs:
            for owner in (victim.id, bystander.id):
                make_row(s.connection(), Base.metadata.tables[ref.table], **{ref.column: owner}, **STATE_OVERRIDES.get(ref.table, {}))
        s.commit()
        vid, bid = victim.id, bystander.id
    summary = AccountDeletionService(sf2, document_store=SimpleNamespace(delete=lambda k: True)).delete_account(vid)
    with sf2() as s:
        left = erasure.residual_references(s, vid)
        bystander_ok = all((s.execute(Base.metadata.tables[r.table].select().where(Base.metadata.tables[r.table].c[r.column] == bid)).first() is not None) for r in refs)
    check("account_deletion_leaves_no_reference_to_the_account", summary.sql_complete and not left and bystander_ok,
          f"every reference column swept; another account untouched; residual={left or 'none'}")
    try:
        AL.sanitize({"free_text_note": "x"}, strict=True)
        rejected = False
    except AL.AuditContextRejected:
        rejected = True
    clean, problems = AL.sanitize({"count": 1, "note": "x"}, strict=False)
    check("audit_context_is_allow_list_enforced", rejected and clean == {"count": 1, "dropped_keys": 1}, "an unlisted key is rejected in strict mode and dropped (never stored) otherwise")
    legal_src = _read("src/privacy/legal.py")
    check("acceptance_history_is_never_backfilled_or_consent", "optional_processing_consent_recorded" in legal_src and '"back_filled": False' in legal_src,
          "history states it is a version acknowledgement only, not consent, not back-filled")
    return out


def main() -> int:
    print("ASK4MO - P10B-W9.8 PRIVACY CONTROLS EVALUATION\n")
    res = run()
    failed = False
    for name in sorted(res):
        ok, detail = res[name]
        failed |= not ok
        print(f"  {name:40s} {'PASS' if ok else 'FAIL'}  {detail}")
    print("\nPaid LLM calls: 0   Live calls: 0")
    print("\nRESULT: " + ("FAIL" if failed else "PASS"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
