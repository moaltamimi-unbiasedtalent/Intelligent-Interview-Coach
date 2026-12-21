"""Complete application-controlled account deletion (Capstone P8, §14/§15).

A single orchestrator that removes (or anonymizes) user-owned resources the APPLICATION
controls. It updates relational data in child→parent order and deletes private files before
committing those changes. It also purges agent checkpoints. The call site authenticates and
scopes deletion to the owner. The operation is idempotent and audited.

Design decisions (see docs/capstone/p8_e8_productisation_hosting.md):
- **Explicit deletes, not DB cascade.** SQLite does not enable FK cascades and several tables
  are not ORM-cascaded from ``User``, so we delete each table explicitly and owner-scoped.
- **Workspaces owned by the deleted user**: ownership is TRANSFERRED to another active member
  where one exists (oldest other active member, promoted to owner); otherwise the workspace and
  its dependents are deleted. Co-members are never silently stripped without a successor.
- **Audit is anonymized, not deleted** (security retention): ``actor_user_id`` → NULL, and a
  final ``account.deleted`` event is recorded.
- **Backups**: this removes live application data only. Historical hosting backups follow the
  provider's retention and are documented separately (§34) — never claimed as instantly erased.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import delete, func, or_, select, update

from src import persistence as P


@dataclass
class DeletionSummary:
    user_id: int
    existed: bool
    deleted_rows: dict[str, int] = field(default_factory=dict)
    files_purged: int = 0
    files_failed: int = 0
    checkpoints_purged: int = 0
    checkpoints_failed: int = 0
    purge_failed_run_ids: list[str] = field(default_factory=list)
    legal_acceptances_deleted: int = 0
    privacy_requests_anonymized: int = 0
    workspaces_transferred: int = 0
    workspaces_deleted: int = 0
    audit_anonymized: int = 0
    invitations_anonymized: int = 0           # 04E: registration invitations whose redeemer/issuer/revoker linkage was cleared
    fk_swept: dict[str, int] = field(default_factory=dict)      # 05E: remaining user references erased or cleared by the schema-derived sweep ("table.column": rows)
    residual: dict[str, int] = field(default_factory=dict)      # 05E: rows that STILL reference the user after commit ("table.column": rows); empty = complete
    user_row_remaining: bool = False                            # 05E: the account row exists after deletion (only the anonymised billing shell may remain)

    @property
    def sql_complete(self) -> bool:
        """True when the relational erasure is verified complete: no residual reference and no account row (a retained anonymised billing shell is the one reported exception)."""
        return not self.residual and not self.user_row_remaining

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id, "existed": self.existed,
            "deleted_rows": self.deleted_rows, "files_purged": self.files_purged,
            "files_failed": self.files_failed, "checkpoints_purged": self.checkpoints_purged,
            "checkpoints_failed": self.checkpoints_failed, "purge_failed_runs": len(self.purge_failed_run_ids),
            "legal_acceptances_deleted": self.legal_acceptances_deleted, "privacy_requests_anonymized": self.privacy_requests_anonymized,
            "workspaces_transferred": self.workspaces_transferred,
            "workspaces_deleted": self.workspaces_deleted,
            "audit_anonymized": self.audit_anonymized,
            "invitations_anonymized": self.invitations_anonymized,
            "fk_swept": dict(self.fk_swept), "residual": dict(self.residual), "user_row_remaining": self.user_row_remaining,
        }


class SubscriptionResolutionRequired(Exception):
    """W12.4D-F1R: the account has an unresolved provider-managed subscription (or a checkout that can still be completed). Deleting it would silently orphan a recurring
    charge, so the service refuses; the caller either records a closure case (self-service) or erases with a retained billing reference (privacy request)."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("subscription_resolution_required")
        self.reasons = reasons


class DeletionIncomplete(Exception):
    """A private file could not be deleted before SQL commit.

    SQL rolls back so the account remains available to retry. Files already removed stay removed.
    ``category`` is a fixed code, with no path, key or exception text.
    """

    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


def _erasure_metadata(session, recovery_revision):
    """Only a verified, quarantined pre-journal restore may omit the 0050 table."""
    if recovery_revision is None:
        return P.Base.metadata

    from sqlalchemy import MetaData, text
    from src.backup_set.admission import pending_session

    if (not pending_session(session)
            or session.scalars(text("SELECT version_num FROM public.alembic_version FOR SHARE")).all() != [recovery_revision]):
        raise DeletionIncomplete("recovery_schema")
    if recovery_revision not in ("0048_agent_run_controls", "0049_workspace_mail_attempts"):
        return P.Base.metadata
    if session.scalar(text("SELECT to_regclass('public.practice_create_attempts') IS NOT NULL")):
        raise DeletionIncomplete("recovery_schema")

    # Use the same reviewed inventory for the FK sweep and both residual checks.
    # Never infer exclusions from missing tables or mutate the live model.
    historical = MetaData()
    for table in P.Base.metadata.sorted_tables:
        if table is not P.PracticeCreateAttempt.__table__:
            table.to_metadata(historical)
    return historical


class AccountDeletionService:
    """Orchestrates the full cascade over one shared session factory + external stores."""

    def __init__(self, session_factory, *, document_store=None, agent_service=None,
                 audit_repository=None, preparation_index=None, retain_privacy_requests: bool = False,
                 recovery_revision: str | None = None) -> None:
        self._sf = session_factory
        self._store = document_store
        self._agent = agent_service
        self._audit = audit_repository
        # PRIV-W9-01: the preparation-run ownership index. When present, runs are discovered with ONE indexed query (never a
        # checkpoint-store scan) in addition to the legacy saved-memory references.
        self._index = preparation_index
        # An Admin-requested deletion keeps its own privacy request row until the job completes it (it is finalised by the job).
        self._retain_requests = retain_privacy_requests
        self._recovery_revision = recovery_revision

    # -- external-resource discovery for private-file and checkpoint cleanup --
    def _collect_storage_keys(self, s, user_id: int) -> list[str]:
        rows = s.execute(
            select(P.DocumentVersion.storage_key)
            .join(P.CandidateDocument, P.DocumentVersion.document_id == P.CandidateDocument.id)
            .where(P.CandidateDocument.user_id == user_id)
        ).all()
        return [r[0] for r in rows if r[0]]

    def _collect_run_ids(self, s, user_id: int) -> list[str]:
        rows = s.execute(
            select(P.PreparationMemory.source_run_id)
            .where(P.PreparationMemory.user_id == user_id,
                   P.PreparationMemory.source_run_id.is_not(None))
        ).all()
        return sorted({r[0] for r in rows if r[0]})

    def _handle_owned_workspaces(self, s, user_id: int, summary: DeletionSummary) -> None:
        owned = s.execute(
            select(P.Workspace).where(P.Workspace.owner_user_id == user_id)
        ).scalars().all()
        for ws in owned:
            # Successor preference (04B): an active workspace ADMIN first (they already hold management trust), then the oldest
            # other active member. Never an arbitrary account, never an inactive membership.
            candidates = s.execute(
                select(P.WorkspaceMembership)
                .where(P.WorkspaceMembership.workspace_id == ws.id,
                       P.WorkspaceMembership.user_id != user_id,
                       P.WorkspaceMembership.status == P.MEMBERSHIP_STATUS_ACTIVE)
                .order_by(P.WorkspaceMembership.created_at.asc(), P.WorkspaceMembership.id.asc())
            ).scalars().all()
            successor = next((m for m in candidates if m.role == P.WORKSPACE_ROLE_ADMIN), None) \
                or (candidates[0] if candidates else None)
            if successor is not None:
                ws.owner_user_id = successor.user_id
                successor.role = P.WORKSPACE_ROLE_OWNER
                summary.workspaces_transferred += 1
                if self._audit is not None:
                    # The erasure transaction already owns SQLite's write lock.
                    # Record the transfer atomically so a rollback cannot leave a false event.
                    s.add(P.AuditEvent(
                        event_type="workspace.ownership_transferred", actor_user_id=None,
                        result="success", target_type="workspace", target_id=str(ws.id),
                        context={"new_owner": str(successor.user_id), "reason": "account_deleted"},
                    ))
            else:
                # No successor: the workspace and every dependent row go (shared helper: one deletion path for owner and account).
                from src.workspace_repository import purge_workspace

                purge_workspace(s, ws.id)
                summary.workspaces_deleted += 1

    def _delete_where(self, s, model, condition, summary: DeletionSummary, label: str) -> None:
        objs = s.execute(select(model).where(condition)).scalars().all()
        for obj in objs:
            s.delete(obj)
        if objs:
            summary.deleted_rows[label] = summary.deleted_rows.get(label, 0) + len(objs)

    def delete_account(self, user_id: int, *, preserve_billing_reference: bool = False) -> DeletionSummary:
        """Remove/anonymize everything the application controls for ``user_id``. Idempotent.

        W12.4D-F1R: with an unresolved provider-managed subscription this REFUSES (``SubscriptionResolutionRequired``) unless ``preserve_billing_reference`` is set. In that
        mode every personal and content record is erased as usual and ONLY the minimum billing reference is retained: an anonymised ``deletion_requested`` account shell,
        its subscription links and their checkout attempts (purged by ``closure.refresh`` once every subscription is terminal)."""
        summary = DeletionSummary(user_id=user_id, existed=False)
        storage_keys: list[str] = []
        run_ids: list[str] = []

        with self._sf() as s:
            from src.interview.creation_attempt_repository import can_erase_owner, lock_owner
            lock_owner(s, user_id)
            metadata = _erasure_metadata(s, self._recovery_revision)
            has_journal = P.PracticeCreateAttempt.__tablename__ in metadata.tables
            if not can_erase_owner(s, user_id, has_journal=has_journal):
                raise DeletionIncomplete("practice_reconciliation")
            user = s.get(P.User, user_id)
            if user is None:
                return summary  # already gone — no-op, idempotent
            summary.existed = True
            from src.billing.closure import assess as _assess_billing

            unresolved = _assess_billing(s, user_id)
            if unresolved.blocking and not preserve_billing_reference:
                raise SubscriptionResolutionRequired(unresolved.reasons)
            keep_billing = bool(unresolved.blocking and preserve_billing_reference)

            storage_keys = self._collect_storage_keys(s, user_id)
            run_ids = self._collect_run_ids(s, user_id)
            indexed_run_ids = self._index.run_ids_for_owner(user_id) if self._index is not None else []
            if self._index is not None:
                for rid in run_ids:                       # legacy memory-referenced runs join the index so a failed purge can be retried
                    if rid not in indexed_run_ids:
                        try:
                            self._index.register(rid, user_id, source="lazy")
                            indexed_run_ids.append(rid)
                        except Exception:  # noqa: BLE001 - never block deletion on the index
                            pass

            # 0) 04B: an open ownership transfer involving the user (as proposer or recipient) is cancelled and audited, then every transfer row of the
            # user is removed (SQLite does not enforce the FK cascade). Runs BEFORE the successor logic so a workspace is never left pointing at a pending
            # transfer to a deleted account; the successor rules below are unchanged.
            from src.ownership_transfer_repository import cancel_open_in_session

            cancel_open_in_session(s, reason="account_deleted", user_id=user_id)
            self._delete_where(s, P.WorkspaceOwnershipTransfer,
                               or_(P.WorkspaceOwnershipTransfer.proposer_user_id == user_id,
                                   P.WorkspaceOwnershipTransfer.recipient_user_id == user_id), summary, "ownership_transfers")

            # 1) Workspaces owned by the user (transfer or delete) BEFORE deleting memberships.
            self._handle_owned_workspaces(s, user_id, summary)

            # 2) Memberships/invitations/shares where the user is a member/inviter/owner.
            self._delete_where(s, P.ShareGrant, P.ShareGrant.owner_user_id == user_id,
                               summary, "share_grants")
            self._delete_where(s, P.WorkspaceMembership,
                               P.WorkspaceMembership.user_id == user_id, summary, "memberships")
            self._delete_where(s, P.WorkspaceInvitation,
                               P.WorkspaceInvitation.inviter_user_id == user_id,
                               summary, "invitations_sent")
            # Invitations still addressed to the deleted account's e-mail address would keep that address (PII) and could be
            # answered by whoever later registers it: remove them (04B).
            deleted_email = s.execute(select(P.User.email).where(P.User.id == user_id)).scalar()
            if deleted_email:
                self._delete_where(s, P.WorkspaceInvitation,
                                   func.lower(P.WorkspaceInvitation.email) == deleted_email.strip().lower(),
                                   summary, "invitations_received")
            # Invitations the user ACCEPTED: anonymize the accepted_user_id (SET NULL semantics).
            s.execute(update(P.WorkspaceInvitation)
                      .where(P.WorkspaceInvitation.accepted_user_id == user_id)
                      .values(accepted_user_id=None))

            # 2b) 04E registration invitations: clear the redeemer linkage (and the email binding of the consumed row) and any issuer/revoker linkage. The consumed row
            # stays, anonymous, so a redeemed code can never be replayed; the FK is SET NULL as well, but SQLite does not enforce it, so this is explicit.
            from src.invitations.repository import anonymise_for_deleted_user

            summary.invitations_anonymized = anonymise_for_deleted_user(s, user_id)

            # 3) Story bank → documents (children first).
            story_ids = [r[0] for r in s.execute(
                select(P.CandidateStory.id).where(P.CandidateStory.user_id == user_id)).all()]
            if story_ids:
                self._delete_where(s, P.StoryUse, P.StoryUse.story_id.in_(story_ids), summary, "story_uses")
                self._delete_where(s, P.StoryAnswerLink, P.StoryAnswerLink.story_id.in_(story_ids), summary, "story_answer_links")
                self._delete_where(s, P.StoryEvidence,
                                   P.StoryEvidence.story_id.in_(story_ids), summary,
                                   "story_evidence")
            self._delete_where(s, P.CandidateStory, P.CandidateStory.user_id == user_id,
                               summary, "stories")
            self._delete_where(s, P.DocumentClaim, P.DocumentClaim.user_id == user_id,
                               summary, "document_claims")
            doc_ids = [r[0] for r in s.execute(
                select(P.CandidateDocument.id)
                .where(P.CandidateDocument.user_id == user_id)).all()]
            if doc_ids:
                self._delete_where(s, P.DocumentVersion,
                                   P.DocumentVersion.document_id.in_(doc_ids), summary,
                                   "document_versions")
            self._delete_where(s, P.CandidateDocument,
                               P.CandidateDocument.user_id == user_id, summary, "documents")

            # 4) Interviews → questions → answers/reports (children first), + durable sessions.
            interview_ids = [r[0] for r in s.execute(
                select(P.Interview.id).where(P.Interview.user_id == user_id)).all()]
            if interview_ids:
                q_ids = [r[0] for r in s.execute(
                    select(P.Question.id)
                    .where(P.Question.interview_id.in_(interview_ids))).all()]
                if q_ids:
                    self._delete_where(s, P.Answer, P.Answer.question_id.in_(q_ids),
                                       summary, "answers")
                    self._delete_where(s, P.Question, P.Question.id.in_(q_ids),
                                       summary, "questions")
                self._delete_where(s, P.Report,
                                   P.Report.interview_id.in_(interview_ids), summary, "reports")
            self._delete_where(s, P.Interview, P.Interview.user_id == user_id,
                               summary, "interviews")
            if has_journal:
                self._delete_where(s, P.PracticeCreateAttempt,
                                   P.PracticeCreateAttempt.user_id == user_id, summary, "practice_attempts")
            self._delete_where(s, P.InterviewSession,
                               P.InterviewSession.user_id == user_id, summary,
                               "interview_sessions")
            # Preparation Packs (W12.4D-P5-A) are candidate-owned artifacts: deleted with the account, BEFORE the opportunities they reference. The operational
            # metering and quota records of the candidate (W12.4D-P2-A, P4-A) hold no candidate content but are removed explicitly too (SQLite has no FK cascade).
            self._delete_where(s, P.PreparationPack, P.PreparationPack.user_id == user_id, summary, "preparation_packs")
            self._delete_where(s, P.UsageQuotaReservation, P.UsageQuotaReservation.user_id == user_id, summary, "usage_quota_reservations")
            self._delete_where(s, P.UsageQuotaCounter, P.UsageQuotaCounter.user_id == user_id, summary, "usage_quota_counters")
            self._delete_where(s, P.AIOperationEvent, P.AIOperationEvent.user_id == user_id, summary, "ai_operation_events")
            # Opportunities (P10B Wave 6) - deleted AFTER interviews/sessions so no SET NULL
            # back-reference remains; the owner's opportunities are removed with the account.
            self._delete_where(s, P.Opportunity, P.Opportunity.user_id == user_id,
                               summary, "opportunities")

            # 4b) Support (W10.3): the user's tickets with their thread and internal notes are deleted with the
            # account (explicit, children first: SQLite does not enforce FK cascades). Operator references
            # (assignee, message/note author) are anonymized, never deleting another person's thread.
            ticket_ids = [r[0] for r in s.execute(
                select(P.SupportTicket.id).where(P.SupportTicket.owner_user_id == user_id)).all()]
            if ticket_ids:
                self._delete_where(s, P.SupportInternalNote, P.SupportInternalNote.ticket_id.in_(ticket_ids),
                                   summary, "support_internal_notes")
                self._delete_where(s, P.SupportMessage, P.SupportMessage.ticket_id.in_(ticket_ids),
                                   summary, "support_messages")
                self._delete_where(s, P.SupportTicket, P.SupportTicket.id.in_(ticket_ids),
                                   summary, "support_tickets")
            s.execute(update(P.SupportTicket).where(P.SupportTicket.assigned_user_id == user_id)
                      .values(assigned_user_id=None))
            s.execute(update(P.SupportMessage).where(P.SupportMessage.author_user_id == user_id)
                      .values(author_user_id=None))
            s.execute(update(P.SupportInternalNote).where(P.SupportInternalNote.author_user_id == user_id)
                      .values(author_user_id=None))

            # 4b2) W12.4D provider billing records of THIS candidate: entitlement decisions, subscription links, checkout attempts. PostgreSQL cascades these; SQLite
            # does not enforce foreign keys, so they are deleted explicitly (child first) and behave the same. Provider EVENTS hold only opaque ids and stay
            # as financial evidence (their link reference is cleared); the operator recovery trail is ANONYMISED, never deleted. Deleting these records does NOT
            # cancel a live subscription at the provider: that is an open owner/legal decision (see the W12.4D-F1 register).
            link_ids = [i for (i,) in s.execute(select(P.BillingProviderLink.id).where(P.BillingProviderLink.user_id == user_id)).all()]
            if keep_billing:
                kept = [i for (i,) in s.execute(select(P.BillingProviderLink.checkout_session_id).where(P.BillingProviderLink.user_id == user_id)).all() if i is not None]
                checkout_ids = [i for (i,) in s.execute(select(P.BillingCheckoutSession.id).where(P.BillingCheckoutSession.user_id == user_id)).all() if i not in kept]
                if checkout_ids:                                                  # only attempts that no retained link needs
                    self._delete_where(s, P.BillingCheckoutSession, P.BillingCheckoutSession.id.in_(checkout_ids), summary, "billing_provider_rows")
            else:
                if link_ids:
                    s.execute(update(P.BillingProviderEvent).where(P.BillingProviderEvent.link_id.in_(link_ids)).values(link_id=None))
                    s.execute(update(P.BillingRecoveryAction).where(P.BillingRecoveryAction.link_id.in_(link_ids)).values(link_id=None))
                    self._delete_where(s, P.BillingEntitlementDecision, P.BillingEntitlementDecision.link_id.in_(link_ids), summary, "billing_provider_rows")
                    self._delete_where(s, P.BillingProviderLink, P.BillingProviderLink.id.in_(link_ids), summary, "billing_provider_rows")
                checkout_ids = [i for (i,) in s.execute(select(P.BillingCheckoutSession.id).where(P.BillingCheckoutSession.user_id == user_id)).all()]
                if checkout_ids:
                    self._delete_where(s, P.BillingCheckoutSession, P.BillingCheckoutSession.id.in_(checkout_ids), summary, "billing_provider_rows")
                s.execute(update(P.BillingRecoveryAction).where(P.BillingRecoveryAction.actor_user_id == user_id).values(actor_user_id=None))
                # any closure case of this account ends here (state and timestamps stay as closure evidence; the account reference is cleared in the same transaction)
                s.execute(update(P.BillingAccountClosure).where(P.BillingAccountClosure.user_id == user_id, P.BillingAccountClosure.status.in_(P.CLOSURE_ACTIVE))
                          .values(status="completed", completed_at=P.utcnow(), user_id=None, subscription_resolution="confirmed", provider_cancellation="confirmed",
                                  erasure_status="fulfilled", review_required=False))
                s.execute(update(P.BillingAccountClosure).where(P.BillingAccountClosure.user_id == user_id).values(user_id=None))

            # 4c) Plan subscriptions (W10.4): the user's own assignment history is deleted with the account.
            # Plan DEFINITIONS (versions, entitlements) are shared product data and stay; a workspace the user
            # merely belonged to keeps its own subscription (workspace deletion follows the workspace rules).
            self._delete_where(s, P.Subscription, P.Subscription.user_id == user_id, summary, "subscriptions")

            # 5) Memory + feedback.
            self._delete_where(s, P.PreparationMemory,
                               P.PreparationMemory.user_id == user_id, summary, "memories")
            self._delete_where(s, P.UserFeedback, P.UserFeedback.user_id == user_id,
                               summary, "feedback")

            # 6) Identity/auth/prefs/entitlement (small owned rows).
            for model, col, label in (
                (P.AuthSession, P.AuthSession.user_id, "sessions"),
                (P.AuthToken, P.AuthToken.user_id, "tokens"),
                (P.AccountIdentity, P.AccountIdentity.user_id, "identities"),
                (P.PasswordCredential, P.PasswordCredential.user_id, "credential"),
                (P.ProductEntitlement, P.ProductEntitlement.user_id, "entitlement"),
                (P.UserPreference, P.UserPreference.user_id, "preferences"),
            ):
                self._delete_where(s, model, col == user_id, summary, label)

            # 6b) W10.10: recorded legal acceptances are the user's own rows; privacy requests keep only minimal operational metadata
            # (type, status, timestamps, result category): the free-text note and the account link are cleared. Whether any further
            # retention is needed is a counsel/policy question and is NOT decided here.
            from src.persistence import LegalAcceptance, PrivacyRequest

            for obj in s.execute(select(LegalAcceptance).where(LegalAcceptance.user_id == user_id)).scalars().all():
                s.delete(obj)
                summary.legal_acceptances_deleted += 1
            if not self._retain_requests:
                res2 = s.execute(update(PrivacyRequest).where(PrivacyRequest.user_id == user_id)
                                 .values(user_id=None, subject_user_id=None, request_note=None))
                summary.privacy_requests_anonymized = int(res2.rowcount or 0)
            else:
                s.execute(update(PrivacyRequest).where(PrivacyRequest.user_id == user_id).values(request_note=None))

            # 6c) W10.5: MOCK billing mirrors owned by this user (customer, provider subscriptions, invoices, payments, refunds). Plan and
            # commercial-term definitions are shared product data and stay. No real payment record exists; any real-provider retention would
            # need its own legal/provider design.
            from src.billing.service import delete_billing_for

            summary.deleted_rows["mock_billing_rows"] = delete_billing_for(s, user_id=user_id) or 0
            if not summary.deleted_rows["mock_billing_rows"]:
                summary.deleted_rows.pop("mock_billing_rows")

            # 6d) W10.12: the candidate's own AI usage facts are deleted with the account (FK CASCADE plus this explicit delete, so SQLite
            # without foreign-key enforcement behaves the same). Admin aggregates computed earlier are not individual records.
            from src.persistence import AIUsageFact

            n_usage = s.execute(delete(AIUsageFact).where(AIUsageFact.user_id == user_id)).rowcount or 0
            if n_usage:
                summary.deleted_rows["ai_usage_facts"] = int(n_usage)

            # 7) Audit: anonymize (retain for security), do NOT delete.
            res = s.execute(update(P.AuditEvent)
                            .where(P.AuditEvent.actor_user_id == user_id)
                            .values(actor_user_id=None))
            summary.audit_anonymized = int(res.rowcount or 0)

            # 7b) 05E safety net: every remaining reference to this account anywhere in the schema (derived from the foreign keys, so a table added later is covered)
            # gets the foreign-key action the database itself declares: a CASCADE reference is deleted, a SET NULL reference is cleared. PostgreSQL does this natively;
            # SQLite (development, tests) does not enforce foreign keys, so without this an operator or child reference would dangle after deletion.
            from src.privacy import erasure as _erasure

            summary.fk_swept = _erasure.sweep(s, user_id, metadata=metadata, retain_billing=keep_billing, retain_requests=self._retain_requests)

            # 7c) 05E: private files are deleted BEFORE the commit. Once the rows are gone the storage keys are gone with them, so a failure after the commit could never be
            # retried and the files would be orphaned. SQL rollback preserves those keys but cannot restore a removed file.
            # A retry finds the same keys and tolerates files that were already removed.
            if self._store is not None:
                failed = 0
                for key in storage_keys:
                    try:
                        self._store.delete(key)
                        summary.files_purged += 1
                    except Exception:  # noqa: BLE001 - category only; never a key, path or error text
                        failed += 1
                if failed:
                    summary.files_failed = failed
                    s.rollback()
                    raise DeletionIncomplete("private_files")
            elif storage_keys:
                summary.files_failed = len(storage_keys)       # no store was supplied by the caller: reported honestly, never claimed as purged

            # 8) The user row last (or, when a billing reference must be retained, an anonymised shell that cannot sign in).
            if keep_billing:
                user.subject, user.provider, user.display_name, user.email = f"closed:{user_id}", "closed", None, None
                user.email_verified, user.status = False, P.ACCOUNT_STATUS_DELETION_REQUESTED
                summary.deleted_rows["account_anonymised_billing_reference_retained"] = 1
            else:
                s.delete(user)
            s.commit()

        # --- verification of the relational erasure (05E): counts only, never content ---
        with self._sf() as s2:
            summary.user_row_remaining = s2.get(P.User, user_id) is not None
            summary.residual = _erasure.residual_references(s2, user_id, metadata=metadata, retain_billing=keep_billing, retain_requests=self._retain_requests)
        # preparation_runs rows are removed below only after their checkpoint purge succeeded; they are reported as residual until then.

        # --- external resources (outside the DB txn): the checkpoint store ---
        all_runs = list(dict.fromkeys(list(indexed_run_ids) + list(run_ids)))
        if self._agent is not None and all_runs:
            for run_id in all_runs:
                try:
                    # Index-known runs are owned by this user by construction: purge by id. Memory-only references keep the
                    # ownership-verifying path.
                    if run_id in indexed_run_ids and hasattr(self._agent, "purge_run"):
                        ok = self._agent.purge_run(run_id)
                    else:
                        ok = self._agent.delete_run(run_id, str(user_id))
                    if ok:
                        summary.checkpoints_purged += 1
                        if self._index is not None:
                            self._index.remove(run_id)
                    elif run_id in indexed_run_ids:
                        raise RuntimeError("not purged")
                except Exception:  # noqa: BLE001 - never report full success: keep the index row for a retry
                    if run_id in indexed_run_ids:
                        summary.checkpoints_failed += 1
                        summary.purge_failed_run_ids.append(run_id)
                        if self._index is not None:
                            self._index.mark(run_id, "purge_failed")
        elif all_runs and self._index is not None:
            for run_id in indexed_run_ids:                # no purge capability here: keep the rows and report it
                summary.checkpoints_failed += 1
                summary.purge_failed_run_ids.append(run_id)
                self._index.mark(run_id, "purge_failed")

        with self._sf() as s3:                      # final state after the checkpoint purge (index rows of purged runs are gone)
            summary.residual = _erasure.residual_references(s3, user_id, metadata=metadata, retain_billing=keep_billing, retain_requests=self._retain_requests)

        # Final audit record (actor already anonymized; log the deletion itself).
        if self._audit is not None:
            try:
                self._audit.record(event_type="account.deleted", actor_user_id=None,
                                   target_type="user", target_id=str(user_id),
                                   context={"files_purged": summary.files_purged,
                                            "checkpoints_purged": summary.checkpoints_purged,
                                            "checkpoints_failed": summary.checkpoints_failed})
            except Exception:  # noqa: BLE001
                pass

        return summary
