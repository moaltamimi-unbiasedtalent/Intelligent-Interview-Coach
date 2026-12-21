"""Candidate data export (P10B-W9.8): one owner-scoped, bounded JSON document.

Everything here is read with the caller's authenticated ``user_id`` (never a browser-supplied id) and
projected through an explicit column policy: private-file storage keys, token hashes, provider secrets,
prompts and internal telemetry are never included. The result is plain JSON-serialisable data.

Scope is truthful and stated IN the document (``scope.included`` / ``scope.not_included``) so the
candidate can see what a download does and does not contain. Nothing is persisted or cached: the file is
built on demand, so there is no export artefact to expire or leak. W10 (admin GDPR operations) can reuse
:func:`build_candidate_export` as the single export seam.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select

from src import persistence as P

EXPORT_FORMAT = "ask4mo.candidate-export.v1"

INCLUDED = (
    "account", "preferences", "opportunities", "documents (metadata, extracted claims; not the files)",
    "stories", "memories", "interviews (questions, your answers, evaluations, reports)",
    "feedback you submitted", "workspace memberships", "ownership transfers you proposed or were offered (never the acceptance token)", "items you share",
    "support tickets you opened and the messages in them that you can see",
    "your plan and its assignment history (access assignments only; Ask4Mo has no payment records)",
    "your recorded acceptances of the Terms, Privacy notice and AI transparency versions",
    "the privacy requests you submitted (type, status and result category; not internal handling records)",
    "an index of your preparation-chat runs (identifiers and status only)",
    "simulated (mock) billing records linked to your account, if any (no live payments are processed)",
    "metadata of your own AI usage (workflow, model, token counts and cost where known; never prompts or answers)",
    "when the private-beta invitation you registered with was redeemed (never the code)",
)
NOT_INCLUDED = (
    "the original uploaded files (download them from Documents)",
    "security and audit records kept by the platform",
    "other people's data, including content shared with you",
    "internal prompts, model reasoning and provider secrets",
    "internal notes written by support staff (they are operational records, not part of your visible conversation)",
    "the content of your preparation-chat runs (only identifiers and status are listed; extracting chat content is not yet supported)",
    "acceptances from before acceptance recording existed (none were recorded)",
)

# Columns that must never leave the server even though they sit on a user-owned row.
_EXCLUDE = {"storage_key", "content_hash", "token_hash", "password_hash", "checksum"}


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _row(obj: Any, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    skip = _EXCLUDE | set(exclude)
    return {c.name: _jsonable(getattr(obj, c.name)) for c in obj.__table__.columns if c.name not in skip}


def build_candidate_export(*, user_id: int, session_factory, repo, account: Any) -> dict[str, Any]:
    """Assemble the caller's export. ``repo`` is the InterviewRepository (completed history)."""
    with session_factory() as s:
        from src.persistence import PracticeCreateAttempt
        practice_status = [{"state": state, "created_at": _jsonable(created)}
                           for state, created in s.execute(select(
                               PracticeCreateAttempt.state, PracticeCreateAttempt.created_at
                           ).where(PracticeCreateAttempt.user_id == user_id))]
        def mine(model, order=None, col="user_id"):
            stmt = select(model).where(getattr(model, col) == user_id)
            if order is not None:
                stmt = stmt.order_by(order)
            return s.scalars(stmt).all()

        prefs = s.scalar(select(P.UserPreference).where(P.UserPreference.user_id == user_id))
        docs = mine(P.CandidateDocument, P.CandidateDocument.id)
        doc_ids = [d.id for d in docs]
        versions = (s.scalars(select(P.DocumentVersion).where(P.DocumentVersion.document_id.in_(doc_ids))
                              .order_by(P.DocumentVersion.id)).all() if doc_ids else [])
        claims = (s.scalars(select(P.DocumentClaim).where(P.DocumentClaim.document_id.in_(doc_ids))
                            .order_by(P.DocumentClaim.id)).all() if doc_ids else [])
        stories = mine(P.CandidateStory, P.CandidateStory.id)
        # 04A: the links and use records of the caller's own stories (ids only; a deleted story has none left to export).
        story_ids = [st.id for st in stories]
        claim_links = (s.scalars(select(P.StoryEvidence).where(P.StoryEvidence.story_id.in_(story_ids))).all() if story_ids else [])
        answer_links = (s.scalars(select(P.StoryAnswerLink).where(P.StoryAnswerLink.story_id.in_(story_ids))).all() if story_ids else [])
        story_uses = (s.scalars(select(P.StoryUse).where(P.StoryUse.story_id.in_(story_ids), P.StoryUse.user_id == user_id)).all() if story_ids else [])
        memberships = s.execute(
            select(P.WorkspaceMembership, P.Workspace.name)
            .join(P.Workspace, P.Workspace.id == P.WorkspaceMembership.workspace_id)
            .where(P.WorkspaceMembership.user_id == user_id)
        ).all()
        shares = mine(P.ShareGrant, P.ShareGrant.id, col="owner_user_id")
        # 04B: the caller's own ownership transfers (their side, the state and the times; never the token hash or the bound address hash).
        transfers = s.execute(
            select(P.WorkspaceOwnershipTransfer, P.Workspace.name)
            .join(P.Workspace, P.Workspace.id == P.WorkspaceOwnershipTransfer.workspace_id)
            .where((P.WorkspaceOwnershipTransfer.proposer_user_id == user_id) | (P.WorkspaceOwnershipTransfer.recipient_user_id == user_id))
            .order_by(P.WorkspaceOwnershipTransfer.id)
        ).all()
        data = {
            "preferences": _row(prefs, ("id", "user_id")) if prefs else None,
            "opportunities": [_row(o, ("user_id",)) for o in mine(P.Opportunity, P.Opportunity.id)],
            "documents": [
                {**_row(d, ("user_id",)),
                 "versions": [_row(v) for v in versions if v.document_id == d.id],
                 "claims": [_row(c) for c in claims if c.document_id == d.id]}
                for d in docs
            ],
            "stories": [
                {**_row(st, ("user_id",)),
                 "evidence_claim_ids": [lk.claim_id for lk in claim_links if lk.story_id == st.id],
                 "evidence_answer_ids": [lk.answer_id for lk in answer_links if lk.story_id == st.id],
                 "practice_uses": [{"session_id": u.session_id, "used_at": _jsonable(u.created_at)} for u in story_uses if u.story_id == st.id]}
                for st in stories
            ],
            "preparation_packs": [_row(pk, ("user_id", "op_key")) for pk in mine(P.PreparationPack, P.PreparationPack.id)],
            "memories": [_row(m, ("user_id",)) for m in mine(P.PreparationMemory, P.PreparationMemory.id)],
            "feedback": [_row(f, ("user_id",)) for f in mine(P.UserFeedback, P.UserFeedback.id)],
            "workspace_memberships": [
                {"workspace": name, "role": m.role, "status": m.status,
                 "joined": _jsonable(m.created_at)} for m, name in memberships
            ],
            "workspace_ownership_transfers": [
                {"workspace": name, "your_side": "proposer" if t.proposer_user_id == user_id else "recipient", "status": t.status,
                 "former_owner_role": t.former_owner_role, "proposed": _jsonable(t.created_at), "expires": _jsonable(t.expires_at),
                 "decided": _jsonable(t.decided_at)} for t, name in transfers
            ],
            "shares": [_row(g, ("owner_user_id",)) for g in shares],
        }
    # W10.4: the candidate's own plan and subscription history (access assignments only: no payment data exists).
    from src.plans_repository import PlanRepository

    data["practice_attempts"] = practice_status
    data["plan"] = PlanRepository(session_factory).subject_plan(user_id=user_id)
    # W10.3: the candidate-visible support conversation. Admin-only internal notes are NEVER exported here.
    from src.support_repository import SupportRepository

    data["support_tickets"] = SupportRepository(session_factory).export_for_owner(user_id)
    # W10.10: recorded legal acceptances, the candidate-visible privacy requests and the preparation-run index (ids/status only).
    from src.privacy.legal import LegalService
    from src.privacy.requests import PrivacyRequestService

    data["legal_acceptances"] = LegalService(session_factory).export_for_user(user_id)
    data["privacy_requests"] = PrivacyRequestService(session_factory).export_for_owner(user_id)
    with session_factory() as s2:
        data["preparation_runs"] = [{"run_id": r.run_id, "state": r.state, "source": r.source, "created_at": _jsonable(r.created_at)}
                                    for r in s2.scalars(select(P.PreparationRun).where(P.PreparationRun.owner_user_id == user_id)
                                                        .order_by(P.PreparationRun.id)).all()]
    # W10.12: the candidate's OWN canonical AI usage metadata (no prompt, answer or context; unknown tokens/cost stay null). Never Admin aggregates.
    with session_factory() as s3:
        data["ai_usage"] = [{"workflow": f.workflow, "operation": f.operation, "model_profile": f.model_profile, "model_id": f.model_id, "model_calls": f.model_calls,
                             "input_tokens": f.input_tokens, "output_tokens": f.output_tokens, "total_tokens": f.total_tokens,
                             "cost_usd": None if f.cost_usd_micros is None else f.cost_usd_micros / 1_000_000, "cost_source": f.cost_source,
                             "occurred_at": _jsonable(f.occurred_at)}
                            for f in s3.scalars(select(P.AIUsageFact).where(P.AIUsageFact.user_id == user_id).order_by(P.AIUsageFact.id)).all()]
    from src.invitations.repository import redeemed_at_for_user

    with session_factory() as s4:
        redeemed = redeemed_at_for_user(s4, user_id)
    data["registration_invitation"] = {"redeemed_at": _jsonable(redeemed)} if redeemed else None     # 04E: the timestamp only; no code, hash or issuer
    from src.billing.service import BillingService

    data["billing_mock"] = BillingService(session_factory).export_for_user(user_id)
    history = repo.export_user_data(user_id)
    return {
        "format": EXPORT_FORMAT,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": {"included": list(INCLUDED), "not_included": list(NOT_INCLUDED)},
        "account": {
            "user_id": user_id,
            "email": getattr(account, "email", None),
            "tier": getattr(account, "tier", None),
            "status": getattr(account, "status", None),
            "email_verified": bool(getattr(account, "email_verified", False)),
        },
        # Derived from the real records listed under "legal_acceptances" (a user with none still reads recorded: False); never a hard-coded claim.
        "legal_acceptance": {"recorded": bool(data.get("legal_acceptances"))},
        **data,
        "interviews": history.get("interviews", []),
        # Back-compat with the pre-W9.8 shape consumers may have saved.
        "data": history,
    }
