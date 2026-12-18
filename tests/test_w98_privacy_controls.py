"""P10B-W9.8 - candidate data controls (deterministic, 0 paid/live calls).

Covers the backend capabilities the Data & Privacy Center relies on:
  * export (P11/P12): owner-scoped, broad, truthful scope, no secrets/storage keys;
  * completed-interview delete (P6/P13/P14): cascade, source-session discard, share revocation, 404 on
    foreign/repeat, metadata-only audit;
  * story delete revokes share grants (no dangling active grant);
  * document / memory / opportunity / share semantics (P3-P5, P8, P13);
  * account deletion cascade and audit anonymisation (P9/P10);
  * writes are never transport-retried (P15, source-level).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

os.environ.setdefault("DOCUMENT_STORAGE_DIR", tempfile.mkdtemp(prefix="ask4mo_w98_test_"))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src import persistence as P
from tests._auth_factories import build_auth_app, cookies_for, login_token, register, verify_email

PW = "correcthorsebattery"
ROOT = Path(__file__).resolve().parent.parent


def _payload(role="Registered Nurse"):
    return {
        "configuration": {"target_role": role}, "mode": "Record", "status": "completed",
        "questions": [{
            "position": 0, "canonical_question": "Tell me about a challenge.",
            "question_type": "behavioural", "difficulty": "moderate",
            "timing_guidance": {"recommended_seconds": 100},
            "answer": {"text": "SECRET-ANSWER-TEXT", "evaluation": {"overall_score": 70},
                       "timing_metrics": {}, "visual_metrics": {}},
        }],
    }


_OPEN: list[TestClient] = []


@pytest.fixture(autouse=True)
def _close_clients():
    yield
    while _OPEN:
        _OPEN.pop().__exit__(None, None, None)


def _setup():
    app, repo, mail = build_auth_app()
    c = TestClient(app)
    c.__enter__()
    _OPEN.append(c)
    register(c, "a@example.com", PW)
    register(c, "b@example.com", PW)
    verify_email(repo, "a@example.com", "b@example.com")
    a = login_token(c, "a@example.com", PW)
    b = login_token(c, "b@example.com", PW)
    ida = c.get("/api/v1/auth/me", cookies=cookies_for(a)).json()["user_id"]
    idb = c.get("/api/v1/auth/me", cookies=cookies_for(b)).json()["user_id"]
    return c, repo, mail, a, b, ida, idb


def _seed(c, repo, token, uid):
    ck = cookies_for(token)
    opp = c.post("/api/v1/opportunities", json={"target_role": "PM", "company_name": "Acme"}, cookies=ck).json()["id"]
    doc = c.post("/api/v1/documents", files={"file": ("cv.txt", b"Led a team of five engineers.", "text/plain")},
                 data={"category": "cv"}, cookies=ck)
    assert doc.status_code in (200, 201), doc.text
    mem = c.post("/api/v1/memory", json={"category": "preparation_goal", "summary": "Prepare for PM interviews"},
                 cookies=ck)
    assert mem.status_code in (200, 201), mem.text
    iid = repo.save_interview(uid, _payload())
    return {"opp": opp, "doc": doc.json()["id"], "mem": mem.json()["id"], "iid": iid}


# ---- P11 / P12: export ----------------------------------------------------------------------------
def test_export_contains_owner_data_with_truthful_scope_and_headers():
    c, repo, _m, a, _b, ida, _idb = _setup()
    ids = _seed(c, repo, a, ida)
    r = c.get("/api/v1/auth/account/export", cookies=cookies_for(a))
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["format"] == "ask4mo.candidate-export.v1"
    assert body["account"]["email"] == "a@example.com"
    assert [o["id"] for o in body["opportunities"]] == [ids["opp"]]
    assert [d["id"] for d in body["documents"]] == [ids["doc"]]
    assert [m["id"] for m in body["memories"]] == [ids["mem"]]
    assert [i["id"] for i in body["interviews"]] == [ids["iid"]]
    assert body["legal_acceptance"] == {"recorded": False}  # never fabricated
    assert body["scope"]["included"] and body["scope"]["not_included"]


def test_export_excludes_secrets_storage_keys_and_other_users_data():
    c, repo, _m, a, b, ida, idb = _setup()
    _seed(c, repo, a, ida)
    ids_b = _seed(c, repo, b, idb)
    text = c.get("/api/v1/auth/account/export", cookies=cookies_for(a)).text
    assert '"storage_key"' not in text and "password_hash" not in text
    assert "token_hash" not in text
    body = c.get("/api/v1/auth/account/export", cookies=cookies_for(a)).json()
    assert ids_b["iid"] not in [i["id"] for i in body["interviews"]] or ids_b["iid"] == ida  # distinct owner rows
    assert all(o["id"] != ids_b["opp"] for o in body["opportunities"])
    assert "b@example.com" not in text


def test_privacy_endpoints_require_authentication_in_production():
    app, _repo, _mail = build_auth_app(env="production")
    with TestClient(app) as c:
        assert c.get("/api/v1/auth/account/export").status_code == 401
        assert c.delete("/api/v1/history/interviews/1").status_code == 401
        assert c.delete("/api/v1/shares/1").status_code == 401


# ---- P6 / P13 / P14: interview delete ----------------------------------------------------------------
def test_delete_interview_cascades_and_is_idempotent_safe():
    c, repo, _m, a, _b, ida, _idb = _setup()
    iid = repo.save_interview(ida, _payload())
    r = c.delete(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a))
    assert r.status_code == 200 and r.json() == {"deleted": True}
    sf = repo.session_factory
    with sf() as s:
        assert s.scalars(select(P.Interview).where(P.Interview.id == iid)).first() is None
        assert s.scalars(select(P.Question).where(P.Question.interview_id == iid)).first() is None
        assert s.scalars(select(P.Report)).first() is None
        assert s.scalars(select(P.Answer)).first() is None
    assert c.get(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a)).status_code == 404
    assert c.delete(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a)).status_code == 404  # not 5xx


def test_delete_interview_foreign_is_404_and_leaves_data():
    c, repo, _m, a, b, ida, _idb = _setup()
    iid = repo.save_interview(ida, _payload())
    assert c.delete(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(b)).status_code == 404
    assert repo.get_interview(ida, iid) is not None


def test_delete_interview_audit_is_metadata_only():
    c, repo, _m, a, _b, ida, _idb = _setup()
    iid = repo.save_interview(ida, _payload())
    c.delete(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a))
    with repo.session_factory() as s:
        ev = s.scalars(select(P.AuditEvent).where(P.AuditEvent.event_type == "interview.deleted")).all()
    assert len(ev) == 1 and ev[0].target_id == str(iid)
    assert "SECRET-ANSWER-TEXT" not in repr((ev[0].context, ev[0].target_id, ev[0].target_type))


# ---- share revocation on source deletion ------------------------------------------------------------
def _workspace_with_member(c, mail, a, b):
    wid = c.post("/api/v1/workspaces", json={"name": "Alpha"}, cookies=cookies_for(a)).json()["id"]
    c.post(f"/api/v1/workspaces/{wid}/invite", json={"email": "b@example.com"}, cookies=cookies_for(a))
    tok = mail.sent[-1].body.split("token=")[1].split()[0]
    assert c.post("/api/v1/workspaces/invitations/accept", json={"token": tok},
                  cookies=cookies_for(b)).status_code in (200, 201)
    return wid


def test_deleting_a_shared_interview_revokes_its_grant():
    c, repo, mail, a, b, ida, _idb = _setup()
    wid = _workspace_with_member(c, mail, a, b)
    iid = repo.save_interview(ida, _payload())
    sh = c.post("/api/v1/shares", json={"workspace_id": wid, "consent": True, "resource_type": "interview_report",
                                         "resource_id": str(iid), "expected_report_generation":
            c.get(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a)).json()["interview"]["share_generation"]}, cookies=cookies_for(a))
    assert sh.status_code in (200, 201), sh.text
    assert len(c.get("/api/v1/shares/mine", cookies=cookies_for(a)).json()["shares"]) == 1
    assert c.delete(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a)).status_code == 200
    assert c.get("/api/v1/shares/mine", cookies=cookies_for(a)).json()["shares"] == []
    assert c.get(f"/api/v1/shares/resource/interview_report/{iid}", cookies=cookies_for(b)).status_code == 404


def test_revoke_share_removes_member_access_and_foreign_revoke_fails():
    c, repo, mail, a, b, ida, _idb = _setup()
    wid = _workspace_with_member(c, mail, a, b)
    iid = repo.save_interview(ida, _payload())
    assert c.post("/api/v1/shares", json={"workspace_id": wid, "consent": True, "resource_type": "interview_report",
                                           "resource_id": str(iid), "expected_report_generation":
            c.get(f"/api/v1/history/interviews/{iid}", cookies=cookies_for(a)).json()["interview"]["share_generation"]}, cookies=cookies_for(a)).status_code in (200, 201)
    sid = c.get("/api/v1/shares/mine", cookies=cookies_for(a)).json()["shares"][0]["id"]
    assert c.get(f"/api/v1/shares/resource/interview_report/{iid}", cookies=cookies_for(b)).status_code == 200
    assert c.delete(f"/api/v1/shares/{sid}", cookies=cookies_for(b)).status_code in (403, 404)  # not owner
    assert c.delete(f"/api/v1/shares/{sid}", cookies=cookies_for(a)).status_code == 200
    assert c.get(f"/api/v1/shares/resource/interview_report/{iid}", cookies=cookies_for(b)).status_code == 404


# ---- P3 / P4 / P5 / P13: documents, memory, opportunities -------------------------------------------
def test_document_delete_cascades_versions_claims_and_foreign_is_denied():
    c, repo, _m, a, b, ida, idb = _setup()
    ids = _seed(c, repo, a, ida)
    assert c.delete(f"/api/v1/documents/{ids['doc']}", cookies=cookies_for(b)).status_code == 404
    assert c.delete(f"/api/v1/documents/{ids['doc']}", cookies=cookies_for(a)).status_code == 200
    with repo.session_factory() as s:
        assert s.scalars(select(P.CandidateDocument)).first() is None
        assert s.scalars(select(P.DocumentVersion)).first() is None
        assert s.scalars(select(P.DocumentClaim)).first() is None
    assert c.delete(f"/api/v1/documents/{ids['doc']}", cookies=cookies_for(a)).status_code == 404


def test_memory_delete_leaves_history_and_foreign_is_denied():
    c, repo, _m, a, b, ida, _idb = _setup()
    ids = _seed(c, repo, a, ida)
    assert c.delete(f"/api/v1/memory/{ids['mem']}", cookies=cookies_for(b)).status_code == 404
    assert c.delete(f"/api/v1/memory/{ids['mem']}", cookies=cookies_for(a)).status_code in (200, 204)
    assert repo.get_interview(ida, ids["iid"]) is not None  # unrelated history untouched
    assert c.delete(f"/api/v1/memory/{ids['mem']}", cookies=cookies_for(a)).status_code == 404


def test_opportunity_archive_is_not_delete_and_delete_keeps_history():
    c, repo, _m, a, b, ida, _idb = _setup()
    ids = _seed(c, repo, a, ida)
    arch = c.post(f"/api/v1/opportunities/{ids['opp']}/archive", cookies=cookies_for(a)).json()
    assert arch["status"] == "archived"  # still exists
    assert c.get(f"/api/v1/opportunities/{ids['opp']}", cookies=cookies_for(a)).status_code == 200
    assert c.delete(f"/api/v1/opportunities/{ids['opp']}", cookies=cookies_for(b)).status_code == 404
    assert c.delete(f"/api/v1/opportunities/{ids['opp']}", cookies=cookies_for(a)).status_code == 200
    assert c.get(f"/api/v1/opportunities/{ids['opp']}", cookies=cookies_for(a)).status_code == 404
    assert repo.get_interview(ida, ids["iid"]) is not None


def test_story_delete_revokes_shared_grants():
    c, repo, mail, a, b, ida, _idb = _setup()
    wid = _workspace_with_member(c, mail, a, b)
    st = c.post("/api/v1/stories", json={"title": "S", "status": "user_created", "situation": "x", "task": "y",
                                          "action": "z", "result": "r", "competencies": [], "claim_ids": []},
                cookies=cookies_for(a))
    assert st.status_code == 201, st.text
    sid = st.json()["id"]
    assert c.post("/api/v1/shares", json={"workspace_id": wid, "consent": True, "resource_type": "story",
                                           "resource_id": str(sid)}, cookies=cookies_for(a)).status_code in (200, 201)
    assert c.delete(f"/api/v1/stories/{sid}", cookies=cookies_for(a)).status_code == 200
    assert c.get("/api/v1/shares/mine", cookies=cookies_for(a)).json()["shares"] == []


# ---- P1 / P2: owner-scoped inventory reads ------------------------------------------------------------
def test_inventory_reads_are_owner_scoped():
    c, repo, _m, a, b, ida, idb = _setup()
    _seed(c, repo, a, ida)
    ckb = cookies_for(b)
    assert c.get("/api/v1/opportunities", cookies=ckb).json()["opportunities"] == []
    assert c.get("/api/v1/documents", cookies=ckb).json()["documents"] == []
    assert c.get("/api/v1/history/interviews", cookies=ckb).json()["interviews"] == []
    assert c.get("/api/v1/memory", cookies=ckb).json()["memories"] == []


# ---- P9 / P10: account deletion -----------------------------------------------------------------------
def test_account_deletion_cascades_and_anonymises_audit():
    c, repo, _m, a, b, ida, idb = _setup()
    _seed(c, repo, a, ida)
    ids_b = _seed(c, repo, b, idb)
    assert c.post("/api/v1/auth/account/delete", cookies=cookies_for(a)).status_code in (200, 204)
    with repo.session_factory() as s:
        for model, col in ((P.Opportunity, P.Opportunity.user_id), (P.CandidateDocument, P.CandidateDocument.user_id),
                           (P.PreparationMemory, P.PreparationMemory.user_id), (P.Interview, P.Interview.user_id)):
            assert s.scalars(select(model).where(col == ida)).first() is None
        assert s.get(P.User, ida) is None
        # other user's data intact
        assert s.scalars(select(P.Opportunity).where(P.Opportunity.user_id == idb)).first() is not None
        assert s.scalars(select(P.AuditEvent).where(P.AuditEvent.actor_user_id == ida)).first() is None
    assert c.get("/api/v1/auth/me", cookies=cookies_for(a)).status_code == 401  # session gone
    assert ids_b["iid"]


# ---- P15: writes are never transport-retried ----------------------------------------------------------
def test_frontend_never_auto_retries_writes():
    src = (ROOT / "frontend/lib/api/retry.ts").read_text()
    body = src.split("function isIdempotent")[1].split("}")[0]
    assert '"GET"' in body and '"HEAD"' in body
    for verb in ("POST", "PATCH", "PUT", "DELETE"):
        assert verb not in body
    assert "if (!isIdempotent(method)) return false;" in src


# ---- opportunity delete unlinks history explicitly (SQLite has no SET NULL FK) -------------------------
def test_opportunity_delete_unlinks_interviews_but_keeps_them():
    c, repo, _m, a, _b, ida, _idb = _setup()
    oid = c.post("/api/v1/opportunities", json={"target_role": "PM"}, cookies=cookies_for(a)).json()["id"]
    iid = repo.save_interview(ida, _payload(), opportunity_id=oid)
    assert c.delete(f"/api/v1/opportunities/{oid}", cookies=cookies_for(a)).status_code == 200
    with repo.session_factory() as s:
        row = s.get(P.Interview, iid)
        assert row is not None and row.opportunity_id is None


@pytest.mark.parametrize("fault", [None, "unscoped", "false_success", "refuse_owner"])
def test_deletion_evaluator_exercises_real_ownership_and_mutation(fault, monkeypatch):
    from scripts import eval_privacy_controls as evaluator
    from src.application import history_deletion

    original = history_deletion.delete_completed_interview
    if fault == "unscoped":
        def unscoped(**kwargs):
            # Deliberately break the application boundary only in this fixture.
            # Every fresh evaluator database creates the target owner first.
            kwargs["user_id"] = 1
            return original(**kwargs)
        monkeypatch.setattr(history_deletion, "delete_completed_interview", unscoped)
    elif fault == "false_success":
        monkeypatch.setattr(history_deletion, "delete_completed_interview", lambda **kwargs: True)
    elif fault == "refuse_owner":
        monkeypatch.setattr(history_deletion, "delete_completed_interview", lambda **kwargs: False)
    assert evaluator.delete_routes_owner_scoped() is (fault is None)


_DIALOG = ROOT / "frontend/components/ui/ConfirmDialogBase.tsx"
_INITIAL = "(busyRef.current ? panel : cancelRef.current)?.focus();"
_RECOVERY = "(busy ? panel : cancelRef.current)?.focus();"


def test_dialog_focus_contract_reviewed_and_reformatted():
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    assert destructive_default_focus_is_cancel(source)
    formatted = source.replace(_INITIAL, "(busyRef.current\n ? panel /* busy */ : cancelRef.current ) ?.focus( );")
    formatted = formatted.replace('\n        role="alertdialog"', "\n        role = 'alertdialog'")
    assert formatted != source and destructive_default_focus_is_cancel(formatted)


@pytest.mark.parametrize("replacement", [
    "confirmRef.current?.focus();",
    "(busyRef.current ? cancelRef.current : panel)?.focus();",
    "",
    "/* " + _INITIAL + " */",
    "// " + _INITIAL,
    'const example = "' + _INITIAL + '";',
    "(busyRef.current ? null : cancelRef.current)?.focus();",
    "cancelRef.current?.focus();",
    "if (false) " + _INITIAL,
    _INITIAL + " confirmRef.current?.focus();",
], ids=["destructive", "reversed", "absent", "block-comment", "line-comment", "string",
        "null-busy", "disabled-busy", "unreachable", "overridden"])
def test_dialog_requires_real_opening_focus(replacement):
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    # Change only the opening statement. Keep the matching containment call and
    # the separate busy/refusal effect intact so neither can mask a regression.
    before, opening, after = _DIALOG.read_text(encoding="utf-8").rpartition(_INITIAL)
    assert opening and _INITIAL in before and _RECOVERY in after
    assert not destructive_default_focus_is_cancel(before + replacement + after)


def test_dialog_later_recovery_alone_cannot_prove_opening():
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    mutated = source.replace(_INITIAL, "").replace(_RECOVERY, _INITIAL)
    assert mutated.count(_INITIAL) == 1
    assert not destructive_default_focus_is_cancel(mutated)


def test_dialog_rejects_cancel_ref_moved_to_confirmation():
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    mutated = source.replace("ref={cancelRef}", "").replace("onClick={onConfirm}", "ref={cancelRef} onClick={onConfirm}")
    assert mutated != source and mutated.count("ref={cancelRef}") == 1
    assert not destructive_default_focus_is_cancel(mutated)


@pytest.mark.parametrize(("original", "replacement"), [
    ('\n        role="alertdialog"', '\n        role="dialog"'),
    ('tabIndex={-1}', 'tabIndex={-1} hidden'),
    ('ref={cancelRef}', 'ref={cancelRef} inert'),
    ('aria-modal="true"', ''),
    ('aria-labelledby={titleId}', ''),
    ('aria-describedby={descId}', ''),
    ('tabIndex={-1}', ''),
    ('busyRef.current = busy;', 'busyRef.current = false;'),
    ('disabled={busy}', 'disabled={false}'),
    ('onClick={onCancel}', 'onClick={onConfirm}'),
    ('onClick={onConfirm}', 'autoFocus onClick={onConfirm}'),
    ('onKeyDown={onKeyDown}', ''),
    ('if (!busyRef.current) onCancel();', 'onCancel();'),
    ('document.addEventListener("focusin", keepInside);', ''),
    (_RECOVERY, ''),
    (_RECOVERY, '(busy ? cancelRef.current : panel)?.focus();'),
    ('role="alert"', ''),
])
def test_dialog_requires_accessible_containment_and_refusal(original, replacement):
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    assert original in source
    assert not destructive_default_focus_is_cancel(source.replace(original, replacement))


_LISTENER = 'document.addEventListener("focusin", keepInside);'
_ESCAPE = 'if (e.key === "Escape")'
_WRAP = "if (!next || namedRadio(active) || namedRadio(next))"
_BINDINGS = "  onConfirm,\n  onCancel,"


def test_dialog_export_cannot_delegate_the_contract_to_an_unused_sibling():
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    binding = "export function ConfirmDialogBase("
    signature = source.split(binding, 1)[1].split("}) {", 1)[0] + "}) {"
    fake = binding + signature + "\n  return <button onClick={onConfirm}>Confirm</button>;\n}\nfunction UnusedDialog("
    assert not destructive_default_focus_is_cancel(source.replace(binding, fake, 1))


def test_dialog_cancel_must_render_when_idle():
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    mutated = source.replace("<button", "{busy && <button", 1).replace("</button>", "</button>}", 1)
    assert not destructive_default_focus_is_cancel(mutated)


@pytest.mark.parametrize(("original", "replacement"), [
    (_LISTENER, _LISTENER + ' restore(panel.querySelector("button:last-child"));'),
    (_BINDINGS, "  onConfirm: onCancel,\n  onCancel: onConfirm,"),
    ("aria-busy={busy}", "aria-busy={busy} {...(busy ? {disabled: false} : {})}"),
    ('className="fixed', 'hidden className="fixed'),
    (_ESCAPE, 'if (busy && e.key === "Escape") onCancel();\n    ' + _ESCAPE),
    (_ESCAPE, "if (busy) return;\n    " + _ESCAPE),
    (_WRAP, "if (false)"),
    ("if (!open) return null;", "if (!open || error) return null;"),
    ("{title}", "{null}"),
    ("{children}", "{null}"),
    # Independent variations exercise the contract at other execution points.
    (_LISTENER, _LISTENER + " restore(eligibleControls(panel).at(-1));"),
    ("const titleId =", "onCancel = onConfirm;\n  const titleId ="),
    ("disabled={busy}", "disabled={busy} disabled={false}"),
    ("if (!open) return null;", "if (!open || !busy) return null;"),
    ("onKeyDown={onKeyDown}", "onKeyDown={busy ? undefined : onKeyDown}"),
    ("{error ? (", "{false ? ("),
    ("{error}", "{null}"),
    ("{title}", '{""}'),
    ("{children}", "{/* description */}"),
    ("document.removeEventListener", "if (false) document.removeEventListener"),
    ("member.checked", "!member.checked"),
    ("?? panel).focus()", "?? cancelRef.current).focus()"),
    ("}, [open]);", "}, []);"),
    ('className="fixed', 'className="invisible fixed'),
    ("return (\n    <div", "return\n    (\n    <div"),
    ("return (\n    <div", "return /*\n*/ (\n    <div"),
    ("{title}", "/*<button onClick={onConfirm}>unexpected</button>*/{title}"),
    (_INITIAL, "void `" + _INITIAL + "`;"),
], ids=[
    "helper", "swapped-props", "busy-spread", "ancestor", "busy-escape", "busy-tab", "dead-wrap",
    "closed-refusal", "null-title", "null-description", "last-eligible", "rebound-callback",
    "duplicate-disabled", "no-idle-dialog", "conditional-handler", "dead-alert", "empty-alert",
    "empty-title", "comment-description", "dead-cleanup", "wrong-radio", "no-panel-fallback",
    "stale-effect", "invisible", "return-asi", "comment-asi", "jsx-text-is-live", "template",
])
def test_dialog_rejects_unsafe_control_flow_and_rendering(original, replacement):
    from scripts.eval_privacy_controls import _dialog_failure, destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    assert original in source
    mutated = source.replace(original, replacement, 1)
    assert _dialog_failure(mutated)
    assert not destructive_default_focus_is_cancel(mutated)


@pytest.mark.parametrize(("original", "replacement"), [
    ("const titleId = useId();", "const /* title */ titleId  =\n useId( );"),
    ("ref={cancelRef}", "ref = {\n cancelRef\n }"),
    ('role="alertdialog"', "role='alertdialog'"),
    ("const titleId = useId();", "const titleId = useId()"),
    ('id={titleId} className="text-lg font-semibold text-foreground"',
     'className="text-lg font-semibold text-foreground" id={titleId}'),
    ("onClick={onCancel}\n            disabled={busy}", "disabled={busy} onClick={onCancel}"),
    ('e.key === "Escape"', "e.key === 'Escape'"),
    (_LISTENER, _LISTENER.rstrip(";")),
])
def test_dialog_allows_equivalent_presentation(original, replacement):
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    assert original in source
    assert destructive_default_focus_is_cancel(source.replace(original, replacement, 1))


@pytest.mark.parametrize(("before", "after"), [
    ("min-h-[44px] rounded border-2", "fixed inset-0 z-modal w-full min-h-[44px] rounded border-2"),
    ("border-2 border-danger", "border-danger z-modal inset-0 border-2 fixed"),
    ("border-border-strong", "border-border-strong pointer-events-none"),
    ("border-border-strong", "border-border-strong disabled:opacity-50"),
    ("mt-5 flex flex-col-reverse", "mt-5 flex flex-col-reverse fixed"),
    ("sm:flex-row sm:justify-end", "sm:justify-end"),
    ("fixed inset-0 z-modal", "fixed z-modal"),
    ("overflow-y-auto rounded-lg", "overflow-hidden rounded-lg"),
    ("text-lg font-semibold", "text-lg font-semibold w-full"),
    ("space-y-3 text-sm", "space-y-3 text-sm z-modal"),
    ("rounded border border-danger", "rounded border border-danger inset-0"),
    ("px-4 text-sm font-semibold", "px-4\u00a0text-sm font-semibold"),
    ('aria-busy={busy}', 'aria-busy={busy} className="fixed"'),
    ('aria-busy={busy}', 'aria-busy={busy} style={{ position: "fixed" }}'),
    ('aria-busy={busy}', 'aria-busy={busy} {...extraProps}'),
    ('className="text-lg font-semibold text-foreground"', 'className={headingClasses}'),
    ('onClick={onCancel}', 'onClick={(onConfirm)}'),
    ('onClick={onCancel}', 'onClick={(onCancel, onConfirm)}'),
    ('{title}', '{/* heading */}{null}'),
    ('{title}', '{/* heading */}<button onClick={onConfirm}>Cancel</button>{title}'),
    ('{title}', '{}{title}'),
    ('return (\n    <div', 'return /*\u2028*/ (\n    <div'),
], ids=[
    "confirm-overlay", "reordered-overlay", "cancel-interception", "duplicate-class",
    "displaced-actions", "responsive-removal", "backdrop-gap", "panel-clipping",
    "title-transfer", "description-transfer", "alert-transfer", "nonbreaking-space",
    "duplicate-className", "style", "spread", "dynamic", "parenthesized-confirm",
    "comma-callback", "comment-null", "comment-live-child", "empty-expression", "return-asi",
])
def test_dialog_rejects_unreviewed_layout_or_overrides(before, after):
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    assert before in source
    assert not destructive_default_focus_is_cancel(source.replace(before, after, 1))


@pytest.mark.parametrize(("before", "after"), [
    ("min-h-[44px] rounded border-2", "border-2\t rounded  min-h-[44px]"),
    ("fixed inset-0 z-modal", " z-modal\n  fixed inset-0"),
    ("{title}", "{/* heading */}{title}"),
    ("onClick={onCancel}", "onClick={(onCancel)}"),
    ("};\n    (busyRef.current", "}\n    (busyRef.current"),
    ("</div>\n  );\n}", "</div>\n  );\n}\n// end"),
])
def test_dialog_preserves_equivalent_layout_and_syntax(before, after):
    from scripts.eval_privacy_controls import destructive_default_focus_is_cancel

    source = _DIALOG.read_text(encoding="utf-8")
    assert before in source
    assert destructive_default_focus_is_cancel(source.replace(before, after, 1))
