"""Database models and engine/session wiring (SQLAlchemy 2.0).

A single mature ORM backs both local development (SQLite) and production
(PostgreSQL) via one ``DATABASE_URL``. The UI never touches these models
directly — all access goes through :mod:`src.repository`, which enforces
per-user isolation.

Only appropriate information is stored (see the Phase 21 spec): user identity,
interview configuration/questions/answers/evaluations, delivery metrics,
**aggregated** visual metrics, the final report and usage/cost. Never stored:
camera video, face frames, biometric templates, permanent API keys, or raw
audio.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    LargeBinary,
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    false,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)

__all__ = [
    "Base",
    "User",
    "Interview",
    "Question",
    "Answer",
    "Report",
    "Opportunity",
    "PreparationMemory",
    "UserFeedback",
    "InterviewSession",
    "AccountIdentity",
    "PasswordCredential",
    "AuthSession",
    "AuthToken",
    "ProductEntitlement",
    "AuditEvent",
    "UserPreference",
    "CandidateDocument",
    "DocumentVersion",
    "DocumentClaim",
    "CandidateStory",
    "StoryEvidence",
    "Workspace",
    "WorkspaceMembership",
    "WorkspaceInvitation",
    "WorkspaceOwnershipTransfer",
    "ShareGrant",
    "make_engine",
    "make_session_factory",
    "init_db",
    "utcnow",
]

# --- identity/platform vocabulary (Capstone P1/E1) ---------------------------
# Platform role is the ONLY overloaded-free "role" the principal carries. It is
# deliberately separate from a workspace role (membership-scoped, deferred to the
# Teams phase) and from a product entitlement (tier, see ProductEntitlement).
PLATFORM_ROLE_USER = "user"
PLATFORM_ROLE_ADMIN = "platform_admin"
# W10.1: code-defined admin role presets (AD-08). The column is a plain String(32) with no DB CHECK, so
# widening the vocabulary needs no migration; the permission mapping lives in
# src/application/admin_permissions.py (a test keeps the two lists identical).
PLATFORM_ROLES = (
    PLATFORM_ROLE_USER, PLATFORM_ROLE_ADMIN, "support_operator", "billing_admin",
    "knowledge_admin", "security_privacy_admin", "operations_admin",
)

# Account lifecycle status (privacy/account foundation).
ACCOUNT_STATUS_ACTIVE = "active"
ACCOUNT_STATUS_DEACTIVATED = "deactivated"
ACCOUNT_STATUS_DELETION_REQUESTED = "deletion_requested"
ACCOUNT_STATUSES = (ACCOUNT_STATUS_ACTIVE, ACCOUNT_STATUS_DEACTIVATED, ACCOUNT_STATUS_DELETION_REQUESTED)

# Product tiers (entitlement FOUNDATION only — no billing in P1).
TIER_BASIC = "basic"
TIER_PREMIUM = "premium"
PRODUCT_TIERS = (TIER_BASIC, TIER_PREMIUM)

# Auth token purposes.
TOKEN_PURPOSE_EMAIL_VERIFICATION = "email_verification"
TOKEN_PURPOSE_PASSWORD_RESET = "password_reset"

# Response presentation depth (Capstone P2/E2). This is a PRESENTATION preference —
# distinct from the model/capability profile (fast/balanced/advanced) and from any
# future personality/tone preference. It never changes what the agent computes; it
# only controls how much of the (full) grounded answer is shown before "Show more".
RESPONSE_DETAIL_BRIEF = "brief"
RESPONSE_DETAIL_DETAILED = "detailed"
RESPONSE_DETAIL_VALUES = (RESPONSE_DETAIL_BRIEF, RESPONSE_DETAIL_DETAILED)

# Internationalization (Capstone P3.5). Two INDEPENDENT language preferences, both
# distinct from each other, from the model profile, and from the P3 dictation locale:
#   * interface_locale     — the UI language (application locale).
#   * conversation_language — the language the candidate wants Mo to communicate in.
# Bounded to the supported Ask4Mo candidate-product language set. A language is NOT a
# labour market: it never changes retrieval/salary/credential geography.
# P10B-W9.6: single canonical source (src/locales.py); re-exported here for existing callers.
from src.locales import SUPPORTED_LOCALE_CODES as SUPPORTED_LOCALES  # noqa: F401,E402  (re-export)
DEFAULT_LOCALE = "en"

# Coaching style (Capstone P10B Wave 2) — bounded tone preference for ONE Mo (not personas).
# The enum + trusted directive live in `src/coaching_style.py`; the model default comes from there.
from src.coaching_style import DEFAULT_COACHING_STYLE  # noqa: E402,F401 (used in the column default)

# Account-default CAREER GEOGRAPHY (Capstone P10B Wave 2). A bounded, validated set of career
# markets. It is DELIBERATELY independent of interface/conversation/dictation language and is NEVER
# inferred from a locale (a German UI does not imply the German market). "" means unspecified.
CAREER_GEOGRAPHIES = (
    "", "global", "de", "at", "ch", "fr", "es", "it", "pt", "nl", "be", "lu",
    "gb", "ie", "us", "ca", "au", "nz", "other",
)
DEFAULT_CAREER_GEOGRAPHY = ""

# --- Private candidate documents & evidence (Capstone P4/E2/E3) ---------------
# Bounded document categories (never silently inferred).
DOC_CATEGORY_CV = "cv"
DOC_CATEGORY_JOB_DESCRIPTION = "job_description"
DOC_CATEGORY_PORTFOLIO = "portfolio"
DOC_CATEGORY_BRIEF = "company_brief"
DOC_CATEGORY_OTHER = "other"
DOC_CATEGORIES = (
    DOC_CATEGORY_CV, DOC_CATEGORY_JOB_DESCRIPTION, DOC_CATEGORY_PORTFOLIO,
    DOC_CATEGORY_BRIEF, DOC_CATEGORY_OTHER,
)
# Explicit document lifecycle statuses.
DOC_STATUS_UPLOADED = "uploaded"
DOC_STATUS_PROCESSING = "processing"
DOC_STATUS_REVIEW_REQUIRED = "review_required"
DOC_STATUS_READY = "ready"
DOC_STATUS_FAILED = "failed"
DOC_STATUS_DELETED = "deleted"
# Extraction origin (native parser vs OCR) — carried for provenance/labelling.
EXTRACTION_ORIGIN_NATIVE = "native"
EXTRACTION_ORIGIN_OCR = "ocr"
# Failure taxonomy (P10B Wave 3) — a bounded, machine-readable reason a version FAILED, so the
# UI can show a localized, actionable message instead of a single generic "couldn't read the
# file". None of these carry internal exception text, paths, providers or secrets.
DOC_FAIL_ENCRYPTED = "encrypted"          # password-protected document
DOC_FAIL_CORRUPT = "corrupt"              # unreadable/damaged file
DOC_FAIL_OCR_UNAVAILABLE = "ocr_unavailable"  # scanned/image doc but OCR not enabled here
DOC_FAIL_OCR_FAILED = "ocr_failed"        # OCR engine ran but could not read the scan
DOC_FAIL_NO_TEXT = "no_text"             # parsed/OCR'd but contained no readable text
DOC_FAIL_INTERNAL = "internal"           # unexpected processing error (details never leaked)
DOC_FAIL_KINDS = (
    DOC_FAIL_ENCRYPTED, DOC_FAIL_CORRUPT, DOC_FAIL_OCR_UNAVAILABLE,
    DOC_FAIL_OCR_FAILED, DOC_FAIL_NO_TEXT, DOC_FAIL_INTERNAL,
)
# Claim review states (candidate-controlled).
CLAIM_PENDING = "pending"
CLAIM_ACCEPTED = "accepted"
CLAIM_EDITED = "edited"
CLAIM_REJECTED = "rejected"
# Story provenance/verification states (must remain distinguishable).
STORY_SOURCE_BACKED = "source_backed"
STORY_USER_CORRECTED = "user_corrected"
STORY_USER_CREATED = "user_created"
STORY_MODEL_SUGGESTED = "model_suggested"
# Whether a source-backed story still has live supporting evidence.
STORY_EVIDENCE_VERIFIED = "verified"
STORY_EVIDENCE_REVOKED = "source_revoked"
STORY_EVIDENCE_NONE = "none"

# --- Teams / Workspaces & explicit sharing (Capstone P6.5) --------------------
# Workspace role lives on the MEMBERSHIP, never on the User (orthogonal to platform
# role and to product entitlement). Bounded to three roles by design (04B): owner (full control, one
# primary owner), admin (invite and remove plain members, rename; never delete, transfer or change roles)
# and member (read what was explicitly shared). Stored as a plain string, so no schema change.
WORKSPACE_ROLE_OWNER = "workspace_owner"
WORKSPACE_ROLE_ADMIN = "workspace_admin"
WORKSPACE_ROLE_MEMBER = "workspace_member"
WORKSPACE_ROLES = (WORKSPACE_ROLE_OWNER, WORKSPACE_ROLE_ADMIN, WORKSPACE_ROLE_MEMBER)
# Workspace lifecycle.
WORKSPACE_STATUS_ACTIVE = "active"
WORKSPACE_STATUS_DEACTIVATED = "deactivated"
# Membership lifecycle (a removed/left member row is kept for audit, marked inactive).
MEMBERSHIP_STATUS_ACTIVE = "active"
MEMBERSHIP_STATUS_REMOVED = "removed"
MEMBERSHIP_STATUS_LEFT = "left"
# Invitation lifecycle (single-use, opaque, expiring token stored hashed).
INVITATION_STATUS_PENDING = "pending"
INVITATION_STATUS_ACCEPTED = "accepted"
INVITATION_STATUS_DECLINED = "declined"
INVITATION_STATUS_EXPIRED = "expired"
INVITATION_STATUS_REVOKED = "revoked"

# 04B ownership transfer (REQ-OWN-07; OD-WS-TRANSFER is a provisional recommendation, not an owner approval).
TRANSFER_STATUS_PENDING = "pending"
TRANSFER_STATUS_ACCEPTED = "accepted"
TRANSFER_STATUS_DECLINED = "declined"
TRANSFER_STATUS_CANCELLED = "cancelled"
TRANSFER_STATUS_EXPIRED = "expired"
TRANSFER_STATUSES = (TRANSFER_STATUS_PENDING, TRANSFER_STATUS_ACCEPTED, TRANSFER_STATUS_DECLINED,
                     TRANSFER_STATUS_CANCELLED, TRANSFER_STATUS_EXPIRED)
# Explicit sharing: the ALLOW-LISTED shareable resource types (never a raw document,
# CV text, Memory, auth data or audit trail). Ownership never transfers on a share.
# OPERATIONAL (durable, owner-scoped, with a wired loader): interview report + story.
SHARE_RESOURCE_REPORT = "interview_report"
SHARE_RESOURCE_STORY = "story"
# PLANNED — not yet a durable, owned resource with a stable id + owner-scoped loader, so it
# is deliberately EXCLUDED from the operational allowlist (a share attempt is rejected).
SHARE_RESOURCE_PREP_SUMMARY = "preparation_summary"
SHAREABLE_RESOURCE_TYPES = (SHARE_RESOURCE_REPORT, SHARE_RESOURCE_STORY)
SHARE_PERMISSION_VIEW = "view"          # VIEW-only in P6.5 (no edit permissions)
SHARE_STATUS_ACTIVE = "active"
SHARE_STATUS_REVOKED = "revoked"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    # An OIDC subject is only unique within its provider, so scope by both.
    __table_args__ = (UniqueConstraint("provider", "subject", name="uq_provider_subject"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject: Mapped[str] = mapped_column(String(255), index=True)
    provider: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    # --- identity/platform foundation (Capstone P1/E1, migration 0007) --------
    # The principal's PLATFORM role (user/platform_admin) — never a workspace role
    # or a product tier. No user may self-promote (server-side enforced).
    platform_role: Mapped[str] = mapped_column(
        String(32), nullable=False, default=PLATFORM_ROLE_USER, server_default=PLATFORM_ROLE_USER
    )
    # Account lifecycle (active / deactivated / deletion_requested).
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ACCOUNT_STATUS_ACTIVE, server_default=ACCOUNT_STATUS_ACTIVE
    )
    # Whether the primary email has been verified (gates flows that require it).
    email_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # First-run onboarding lifecycle (Capstone P10B Wave 2). NULL completed_at = onboarding not
    # yet finished (new accounts). The 0013 migration BACKFILLS every existing account to completed
    # so no current user is ever blocked. `onboarding_step` supports resuming an interrupted flow.
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    onboarding_step: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    interviews: Mapped[list["Interview"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    opportunities: Mapped[list["Opportunity"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    memories: Mapped[list["PreparationMemory"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    feedback: Mapped[list["UserFeedback"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    identities: Mapped[list["AccountIdentity"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    credential: Mapped["PasswordCredential | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )
    entitlement: Mapped["ProductEntitlement | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )
    sessions: Mapped[list["AuthSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    auth_tokens: Mapped[list["AuthToken"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    preferences: Mapped["UserPreference | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )


class AccountIdentity(Base):
    """A single authentication method linked to a principal (Capstone P1/E1).

    Separates IDENTITY (a login method — email/password or a social provider) from
    the OWNER principal (:class:`User`). One user may hold several identities (e.g.
    a password identity and a linked Google identity), which is how account-linking
    and duplicate-email handling are expressed without splitting a user's data
    across rows. ``(provider, provider_subject)`` is globally unique.

    Legacy transitional identities (``provider``/``subject`` on ``users``) are
    backfilled here by migration 0007 so existing lookups keep resolving to the
    same owner and no candidate data is orphaned.
    """

    __tablename__ = "account_identities"
    __table_args__ = (
        UniqueConstraint("provider", "provider_subject", name="uq_identity_provider_subject"),
        Index("ix_account_identities_email", "email"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # e.g. "password", "google", or a legacy provider ("dev", an OIDC issuer).
    provider: Mapped[str] = mapped_column(String(64))
    # The stable subject within the provider (email for password; ``sub`` for OIDC).
    provider_subject: Mapped[str] = mapped_column(String(320))
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    email_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship(back_populates="identities")


class PasswordCredential(Base):
    """A user's password hash (Capstone P1/E1) — never the password itself.

    Kept in its own table (one row per user) so the hash is not loaded on every
    user fetch and AUTHENTICATION stays cleanly separated from the principal.
    """

    __tablename__ = "password_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )
    # bcrypt self-describing hash string (algorithm/cost/salt embedded). Never plaintext.
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship(back_populates="credential")


class AuthSession(Base):
    """A server-side authentication session (Capstone P1/E1).

    The client holds an opaque random session token in an HttpOnly/Secure/SameSite
    cookie; only the token's SHA-256 hash is stored here, so a database read never
    yields a live session credential. Logout and expiry are enforced server-side
    (``revoked_at`` / ``expires_at``); the primary key IS the token hash.
    """

    __tablename__ = "auth_sessions"
    __table_args__ = (Index("ix_auth_sessions_user", "user_id"),)

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Coarse, non-identifying client hint for the account's session list (bounded).
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Step-up (P10B-W10.13): password re-authentication of THIS session until ``elevated_until``. Not MFA; never a browser token.
    elevated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    elevated_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")


class AuthToken(Base):
    """A single-use, expiring token for email verification or password reset.

    Only the SHA-256 hash of the raw token is stored; the raw token travels only in
    the emailed link. ``consumed_at`` enforces single use; ``expires_at`` enforces
    expiry. ``purpose`` distinguishes the two flows.
    """

    __tablename__ = "auth_tokens"
    __table_args__ = (
        Index("ix_auth_tokens_user_purpose", "user_id", "purpose"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="auth_tokens")


class ProductEntitlement(Base):
    """A user's product tier (Capstone P1/E1) — the entitlement FOUNDATION.

    One row per user; ``tier`` is resolved server-side to a capability set. This is
    deliberately separate from platform role and workspace role, and is
    future-billing-ready (a ``source`` records how the tier was granted) WITHOUT any
    billing/payment logic in P1.
    """

    __tablename__ = "product_entitlements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )
    tier: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TIER_BASIC, server_default=TIER_BASIC
    )
    # How the tier was granted (e.g. "default", "admin_grant"); never payment data.
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship(back_populates="entitlement")


class UserPreference(Base):
    """Low-sensitivity, user-scoped product preferences (Capstone P2/E2).

    Currently holds only ``response_detail`` (brief/detailed) — the presentation depth
    of Mo's answers. It is NOT candidate content, NOT a model profile, and NOT a
    personality setting; it is available to every tier (never entitlement-gated).
    """

    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )
    response_detail: Mapped[str] = mapped_column(
        String(16), nullable=False, default=RESPONSE_DETAIL_BRIEF,
        server_default=RESPONSE_DETAIL_BRIEF,
    )
    # P3.5: UI language and Mo-conversation language (independent; bounded allow-list).
    interface_locale: Mapped[str] = mapped_column(
        String(8), nullable=False, default=DEFAULT_LOCALE, server_default=DEFAULT_LOCALE
    )
    conversation_language: Mapped[str] = mapped_column(
        String(8), nullable=False, default=DEFAULT_LOCALE, server_default=DEFAULT_LOCALE
    )
    # P10B Wave 2 personalisation (all low-sensitivity, every tier, never entitlement-gated):
    #   * coaching_style   — bounded tone for Mo's coaching prose (NEVER changes scoring/rubric).
    #   * career_geography — account-default target market (independent of any language).
    #   * target_role      — account-default career-focus role (a default, not the Wave 6 Opportunity).
    coaching_style: Mapped[str] = mapped_column(
        String(16), nullable=False, default=DEFAULT_COACHING_STYLE, server_default=DEFAULT_COACHING_STYLE
    )
    career_geography: Mapped[str] = mapped_column(
        String(32), nullable=False, default=DEFAULT_CAREER_GEOGRAPHY, server_default=""
    )
    target_role: Mapped[str] = mapped_column(String(200), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship(back_populates="preferences")


class CandidateDocument(Base):
    """A private candidate document (Capstone P4). Owner-scoped; DATA, never a prompt.

    The logical document; each uploaded file is a :class:`DocumentVersion`. The original
    file is stored privately (never a public URL) under a random ``storage_key`` on the
    current version. Nothing here becomes public knowledge or approved memory
    automatically.
    """

    __tablename__ = "candidate_documents"
    __table_args__ = (Index("ix_candidate_documents_user_status", "user_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(32), default=DOC_CATEGORY_OTHER)
    title: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), default=DOC_STATUS_UPLOADED)
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship()
    versions: Mapped[list["DocumentVersion"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="DocumentVersion.version"
    )
    claims: Mapped[list["DocumentClaim"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class DocumentVersion(Base):
    """One uploaded file for a document (Capstone P4). Stable provenance target.

    Extracted claims and (later) stories reference the version that produced them, so a
    replaced CV keeps historical provenance. The private file lives at ``storage_key``
    (opaque/random); it is never a public path/URL.
    """

    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("storage_key", name="uq_document_versions_storage_key"),
        Index("ix_document_versions_document", "document_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("candidate_documents.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    original_filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(128))
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extraction_origin: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default=DOC_STATUS_UPLOADED)
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Bounded, machine-readable failure taxonomy (P10B Wave 3); see DOC_FAIL_* above.
    failure_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    language_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    document: Mapped[CandidateDocument] = relationship(back_populates="versions")


class DocumentClaim(Base):
    """A structured, provenance-bearing claim extracted from a document (Capstone P4).

    Deterministic extraction only — never a fabricated/inferred fact. The candidate
    reviews each claim (accept/edit/reject) before it is reusable. ``edited_text`` marks
    a USER-CORRECTED value; the original ``text`` is preserved for provenance.
    """

    __tablename__ = "document_claims"
    __table_args__ = (Index("ix_document_claims_user", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("candidate_documents.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_versions.id", ondelete="CASCADE"))
    claim_type: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    edited_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_section: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_state: Mapped[str] = mapped_column(String(16), default=CLAIM_PENDING)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    document: Mapped[CandidateDocument] = relationship(back_populates="claims")


class CandidateStory(Base):
    """A reusable interview story/example (Capstone P4/E3). Owner-scoped, private.

    Provenance/verification state is explicit and must stay truthful: a source-backed
    story whose supporting claims are all deleted becomes ``source_revoked`` (never
    silently "verified"). Model-suggested text is labelled and editable; unsupported
    metrics are never fabricated.
    """

    __tablename__ = "candidate_stories"
    __table_args__ = (Index("ix_candidate_stories_user", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    situation: Mapped[str | None] = mapped_column(Text, nullable=True)
    task: Mapped[str | None] = mapped_column(Text, nullable=True)
    action: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    competencies: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default=STORY_USER_CREATED)
    evidence_state: Mapped[str] = mapped_column(String(24), default=STORY_EVIDENCE_NONE)
    # 04A: archive (reversible, hides from search/suggestions/Practice/shares), the optional Opportunity
    # link (nullable; unlinked explicitly on Opportunity delete, SQLite has no ALTER-added FK) and the
    # candidate's own "I confirm this is accurate" timestamp (self-attestation: never evidence).
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    opportunity_id: Mapped[int | None] = mapped_column(
        ForeignKey("opportunities.id", ondelete="SET NULL"), nullable=True, index=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    evidence: Mapped[list["StoryEvidence"]] = relationship(
        back_populates="story", cascade="all, delete-orphan"
    )


class StoryEvidence(Base):
    """Links a story to a supporting document claim (Capstone P4/E3).

    When the underlying claim/document is deleted this link is removed (FK cascade); the
    story service then re-derives the story's evidence_state so a source-backed story can
    never remain "verified" with no live evidence.
    """

    __tablename__ = "story_evidence"
    __table_args__ = (
        UniqueConstraint("story_id", "claim_id", name="uq_story_evidence"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("candidate_stories.id", ondelete="CASCADE"), index=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("document_claims.id", ondelete="CASCADE"), index=True)

    story: Mapped[CandidateStory] = relationship(back_populates="evidence")


class StoryAnswerLink(Base):
    """Links a story to one of the candidate's OWN practice answers (04A). A REFERENCE only: no answer text is
    copied here. The link counts only while the answer still exists AND belongs to the story's owner (checked on
    every read, because SQLite does not enforce the cascade), and it is weaker than document evidence: it labels a
    story "linked to a practice answer", never "verified"."""

    __tablename__ = "story_answer_links"
    __table_args__ = (UniqueConstraint("story_id", "answer_id", name="uq_story_answer_link"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("candidate_stories.id", ondelete="CASCADE"), index=True)
    answer_id: Mapped[int] = mapped_column(ForeignKey("answers.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StoryUse(Base):
    """One explicit, consented use of a story in a Practice session (04A). Ids only: it records WHICH story was
    chosen for WHICH session (attribution, and so that deleting the story can find and strip its copied text)."""

    __tablename__ = "story_uses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("candidate_stories.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    """A bounded security/privacy audit event (Capstone P1/E1).

    Answers WHO did WHAT to WHAT, WHEN and with what RESULT — without becoming a
    surveillance log. It stores NO password, token, provider secret, prompt,
    chain-of-thought, CV/interview content or other private candidate content; the
    optional ``context`` JSON is a small, safe, allow-listed projection.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_actor", "actor_user_id"),
        Index("ix_audit_events_type", "event_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Nullable: some events (e.g. a failed login for an unknown email) have no actor.
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    result: Mapped[str] = mapped_column(String(32), default="success")
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    context: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PreparationMemory(Base):
    """Long-term, user-scoped preparation memory (Sprint 4 Phase 7).

    Selective, structured, cross-session preparation facts (recurring gaps,
    strengths, completed topics, preferences, goals, target roles). Stores only a
    concise ``summary`` — never a whole conversation, JD, CV, transcript, interview
    answer, retrieved evidence, provider response or system prompt. Distinct from
    the transient LangGraph checkpoint (short-term execution state).
    """

    __tablename__ = "preparation_memories"
    __table_args__ = (
        Index("ix_preparation_memories_user_category", "user_id", "category"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(String(500))
    target_role: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Candidate "pin": prefer this memory within otherwise-relevant memories at load
    # time (P2). Deterministic priority only — never makes memory an instruction and
    # never overrides the current request. Existing rows default to False (migration 0005).
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The agent run this memory was created from, when known (no cross-user leak:
    # ownership is always enforced via user_id, never via this field).
    source_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship(back_populates="memories")


class UserFeedback(Base):
    """Candidate feedback on ONE logical output (post-Sprint 4 P5).

    A user-scoped rating (helpful / not_helpful) + optional bounded comment attached by
    reference to an Agent answer, Interview evaluation or final report. Stores NO copy of
    any answer, prompt, JD, CV, evaluation, report, memory, retrieved evidence, system
    prompt, provider output or checkpoint — only references, the rating and the comment.
    """

    __tablename__ = "user_feedback"
    __table_args__ = (
        # One current rating per (user, surface, logical output) — an upsert target.
        UniqueConstraint("user_id", "surface", "target_id", name="uq_user_feedback_target"),
        Index("ix_user_feedback_surface", "surface"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    surface: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(128))
    rating: Mapped[str] = mapped_column(String(16))
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Optional bounded issue category from the P6 feedback taxonomy (Capstone P6.5, §24).
    # Nullable so a simple thumbs rating stays effortless; validated against the taxonomy.
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    user: Mapped[User] = relationship(back_populates="feedback")


class Workspace(Base):
    """A bounded collaboration space (Capstone P6.5). NOT a company/legal entity — the
    name is a label only. Membership grants nothing about a member's private account."""

    __tablename__ = "workspaces"
    __table_args__ = (Index("ix_workspaces_owner", "owner_user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(16), default=WORKSPACE_STATUS_ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WorkspaceMembership(Base):
    """Who belongs to a workspace and their WORKSPACE role (owner/member). At most one
    membership row per (workspace, user)."""

    __tablename__ = "workspace_memberships"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
        Index("ix_workspace_memberships_user", "user_id"),
        Index("ix_workspace_memberships_workspace", "workspace_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(24), default=WORKSPACE_ROLE_MEMBER)
    status: Mapped[str] = mapped_column(String(16), default=MEMBERSHIP_STATUS_ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WorkspaceInvitation(Base):
    """A secure, single-use, expiring workspace invitation. The raw token is NEVER
    stored — only its hash — and no member email is enumerable through it."""

    __tablename__ = "workspace_invitations"
    __table_args__ = (
        Index("ix_workspace_invitations_workspace", "workspace_id"),
        Index("ix_workspace_invitations_token", "token_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    inviter_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(320))
    token_hash: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(24), default=WORKSPACE_ROLE_MEMBER)
    status: Mapped[str] = mapped_column(String(16), default=INVITATION_STATUS_PENDING)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WorkspaceOwnershipTransfer(Base):
    """A two-step workspace ownership transfer (04B). The current owner PROPOSES; the bound, verified recipient ACCEPTS.

    The acceptance token is stored ONLY as a SHA-256 hash; the recipient address is stored ONLY as a SHA-256 hash (it binds the transfer to the
    address verified at proposal time without keeping a second copy of the address). At most ONE ``pending`` row per workspace is enforced by the
    database (partial unique index), so concurrent proposals cannot both win. Terminal rows are kept as the state record (the immutable evidence
    is the audit trail, which carries metadata only)."""

    __tablename__ = "workspace_ownership_transfers"
    __table_args__ = (
        Index("uq_ownership_transfer_one_open", "workspace_id", unique=True,
              sqlite_where=text("status = 'pending'"), postgresql_where=text("status = 'pending'")),
        Index("ix_ownership_transfers_token", "token_hash", unique=True),
        Index("ix_ownership_transfers_proposer", "proposer_user_id"),
        Index("ix_ownership_transfers_recipient", "recipient_user_id"),
        CheckConstraint("status IN ('pending','accepted','declined','cancelled','expired')", name="ck_ownership_transfer_status"),
        CheckConstraint("former_owner_role IN ('workspace_admin','workspace_member')", name="ck_ownership_transfer_former_role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    proposer_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recipient_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    former_owner_role: Mapped[str] = mapped_column(String(24), default=WORKSPACE_ROLE_MEMBER)
    token_hash: Mapped[str] = mapped_column(String(128))
    recipient_email_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=TRANSFER_STATUS_PENDING)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ShareGrant(Base):
    """An EXPLICIT, VIEW-only, revocable grant of ONE owned resource into ONE workspace.

    Ownership stays with the candidate (a share never transfers it). Only allow-listed
    resource types may be shared; access is re-checked on every read so revocation and
    source deletion take effect immediately."""

    __tablename__ = "share_grants"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id", "workspace_id", "resource_type", "resource_id",
            name="uq_share_grant",
        ),
        Index("ix_share_grants_workspace", "workspace_id"),
        Index("ix_share_grants_owner", "owner_user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    resource_type: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[str] = mapped_column(String(128))
    permission: Mapped[str] = mapped_column(String(16), default=SHARE_PERMISSION_VIEW)
    status: Mapped[str] = mapped_column(String(16), default=SHARE_STATUS_ACTIVE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Interview(Base):
    __tablename__ = "interviews"
    __table_args__ = (
        # Crash-safe completed-history idempotency (Sprint 4 Phase 10 correction): a
        # durable interview session maps to at most ONE completed history row per user.
        # A unique INDEX (not a table constraint) so NULLs are distinct — legacy rows
        # with source_session_id = NULL never collide — and it is SQLite+Postgres
        # portable. Never keyed on candidate data.
        Index("uq_interviews_user_source_session", "user_id", "source_session_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # The durable in-progress session this completed interview was saved from, when
    # known (nullable for legacy rows and non-session saves). An idempotency/linking
    # seam only — it does NOT merge in-progress session storage with History.
    source_session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Optional organising link to a candidate Opportunity (P10B Wave 6). SET NULL on
    # opportunity delete so completed history is never lost; NULL for standalone/legacy rows.
    opportunity_id: Mapped[int | None] = mapped_column(
        ForeignKey("opportunities.id", ondelete="SET NULL"), nullable=True, index=True
    )
    configuration: Mapped[dict] = mapped_column(JSON, default=dict)
    mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="completed")
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship(back_populates="interviews")
    questions: Mapped[list["Question"]] = relationship(
        back_populates="interview",
        cascade="all, delete-orphan",
        order_by="Question.position",
    )
    report: Mapped["Report | None"] = relationship(
        back_populates="interview", cascade="all, delete-orphan", uselist=False
    )


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    interview_id: Mapped[int] = mapped_column(
        ForeignKey("interviews.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    canonical_question: Mapped[str] = mapped_column(Text)
    question_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    difficulty: Mapped[str | None] = mapped_column(String(32), nullable=True)
    timing_guidance: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_deep_dive: Mapped[bool] = mapped_column(Boolean, default=False)
    # For Deep Dive branch relationships: the position of the parent question.
    parent_position: Mapped[int | None] = mapped_column(Integer, nullable=True)

    interview: Mapped[Interview] = relationship(back_populates="questions")
    answer: Mapped["Answer | None"] = relationship(
        back_populates="question", cascade="all, delete-orphan", uselist=False
    )


class Answer(Base):
    __tablename__ = "answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str] = mapped_column(Text, default="")
    evaluation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    timing_metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Aggregated visual metrics ONLY — never frames or biometric data.
    visual_metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    question: Mapped[Question] = relationship(back_populates="answer")


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    interview_id: Mapped[int] = mapped_column(
        ForeignKey("interviews.id", ondelete="CASCADE"), index=True
    )
    report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    usage: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    interview: Mapped[Interview] = relationship(back_populates="report")


class Opportunity(Base):
    """A candidate's private preparation context for ONE specific job (P10B Wave 6).

    An Opportunity groups a role + company + optional JD, and is the organising home for
    Company Intelligence, Prepare, Practice, reports and progress for that job. It is a
    candidate-preparation concept, DISTINCT from a Workspace (collaboration/sharing). It is
    owner-scoped and private by default; it grants no cross-user access and never
    auto-creates a Workspace. Interviews and in-progress sessions reference it OPTIONALLY
    (nullable FK, SET NULL on delete) so deleting an Opportunity never destroys history and
    existing standalone sessions remain valid with a NULL link.
    """

    __tablename__ = "opportunities"
    __table_args__ = (
        Index("ix_opportunities_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # A human display label (e.g. "Senior PM - Acme - Berlin"); defaults from role/company.
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    target_role: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    company_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company_location: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # ISO-3166 alpha-2 hint (never inferred from language); independent of career geography.
    company_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    company_domain: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Optional link to a governed JD document; SET NULL if that document is deleted so the
    # Opportunity survives without retaining inaccessible content.
    job_description_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("candidate_documents.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Bounded lifecycle: active | interviewing | offer | closed | archived.
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="active")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped[User] = relationship(back_populates="opportunities")


class PracticeCreateAttempt(Base):
    """Owner-scoped admission. No configuration, provider result or preparation text."""

    __tablename__ = "practice_create_attempts"
    __table_args__ = (
        UniqueConstraint("user_id", "nonce_hash", name="uq_practice_admission"),
        UniqueConstraint("open_owner", name="uq_practice_open"),
        UniqueConstraint("session_id", name="uq_practice_runtime"),
        CheckConstraint("open_owner IS NULL OR open_owner = user_id", name="ck_practice_owner"),
    )
    attempt_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    open_owner: Mapped[int | None] = mapped_column(Integer)
    nonce_hash: Mapped[str] = mapped_column(String(64))
    binding: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(12))
    opportunity_id: Mapped[int | None] = mapped_column(Integer)
    session_id: Mapped[str | None] = mapped_column(String(64))
    report_id: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class InterviewSession(Base):
    """Durable IN-PROGRESS interview session state (Sprint 4 Phase 10).

    This is operational, resumable state — the serialised ``SessionData`` for an
    interview a candidate is still taking — and is DISTINCT from the completed
    interview record in ``interviews``/``reports`` (long-term history). A candidate
    can refresh the browser or the backend can restart without losing an in-progress
    interview because the state lives here, not in process memory.

    The state machine (``SessionManager``) is unchanged; only its ``SessionData`` is
    serialised here via ``src.interview.session_codec`` (explicit JSON, never pickle).
    ``version`` provides optimistic concurrency; ``active_operation`` /
    ``operation_leased_at`` provide a bounded, recoverable lease so a paid model call
    is not launched twice concurrently. Ownership is always enforced by ``user_id``.
    """

    __tablename__ = "interview_sessions"
    __table_args__ = (
        # A given idempotency key maps to at most one session per user. NULL keys are
        # distinct (many keyless sessions per user are allowed).
        UniqueConstraint("user_id", "idempotency_key", name="uq_interview_sessions_user_idem"),
        Index("ix_interview_sessions_user_status", "user_id", "status"),
    )

    # Opaque, random, non-sequential id (set by the store; never a DB sequence).
    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Optional organising link to a candidate Opportunity (P10B Wave 6). SET NULL on
    # opportunity delete; NULL for standalone sessions.
    opportunity_id: Mapped[int | None] = mapped_column(
        ForeignKey("opportunities.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The serialised SessionData (safe JSON via the codec) and its schema version.
    state_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    state_schema_version: Mapped[int] = mapped_column(Integer, default=1)
    # Optimistic concurrency control: every save requires the loaded version and
    # increments it; a stale write updates zero rows and is rejected.
    version: Mapped[int] = mapped_column(Integer, default=1)
    # A convenience projection of SessionData.state for cheap listing/filtering. Never
    # the authority for transitions — that remains SessionManager.
    status: Mapped[str] = mapped_column(String(32), default="SETUP")
    # Durable operation lease (bounded, recoverable) around provider-backed mutations.
    active_operation: Mapped[str | None] = mapped_column(String(64), nullable=True)
    operation_leased_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    last_accessed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


# --- Customer support & ticketing (P10B-W10.3, migration 0015_support_ticketing) ------------------------
# Three DISTINCT tables keep the data boundaries physical: the ticket (operational record), the
# customer-visible message thread (candidate + support), and the Admin-only internal notes. Internal notes
# have no candidate-facing code path and are never joined into a candidate response.
SUPPORT_CATEGORIES = (
    "account_login", "opportunity", "prepare", "practice_interview", "documents", "ai_response",
    "billing", "privacy", "accessibility", "technical", "data_issue", "other",
)
SUPPORT_PRIORITIES = ("low", "normal", "high", "urgent")
SUPPORT_STATUSES = ("new", "triaged", "in_progress", "waiting_for_customer", "resolved", "closed")
SUPPORT_AUTHOR_CANDIDATE = "candidate"
SUPPORT_AUTHOR_SUPPORT = "support"
SUPPORT_AUTHOR_KINDS = (SUPPORT_AUTHOR_CANDIDATE, SUPPORT_AUTHOR_SUPPORT)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class SupportTicket(Base):
    """An operational support ticket owned by one candidate. No SLA fields: no SLA policy is approved."""

    __tablename__ = "support_tickets"
    __table_args__ = (
        CheckConstraint(_in_list("category", SUPPORT_CATEGORIES), name="ck_support_tickets_category"),
        CheckConstraint(_in_list("priority", SUPPORT_PRIORITIES), name="ck_support_tickets_priority"),
        CheckConstraint(_in_list("status", SUPPORT_STATUSES), name="ck_support_tickets_status"),
        Index("ix_support_tickets_owner_updated", "owner_user_id", "updated_at"),
        Index("ix_support_tickets_status_updated", "status", "updated_at"),
        Index("ix_support_tickets_assignee_status", "assigned_user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Opaque candidate-visible reference (uuid4 hex). Authorization never relies on its secrecy.
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(32))
    priority: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal")
    status: Mapped[str] = mapped_column(String(24), default="new", server_default="new")
    subject: Mapped[str] = mapped_column(String(200))
    assigned_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    initial_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_route: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_environment: Mapped[str | None] = mapped_column(String(24), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SupportMessage(Base):
    """A CUSTOMER-VISIBLE message in a ticket thread (candidate or support)."""

    __tablename__ = "support_messages"
    __table_args__ = (
        CheckConstraint(_in_list("author_kind", SUPPORT_AUTHOR_KINDS), name="ck_support_messages_author_kind"),
        Index("ix_support_messages_ticket", "ticket_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("support_tickets.id", ondelete="CASCADE"))
    # SET NULL: a deleted support operator's replies stay in the candidate's thread.
    author_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    author_kind: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SupportInternalNote(Base):
    """An ADMIN-ONLY support note. Never serialised by any candidate API or export."""

    __tablename__ = "support_internal_notes"
    __table_args__ = (Index("ix_support_internal_notes_ticket", "ticket_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("support_tickets.id", ondelete="CASCADE"))
    author_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    body: Mapped[str] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Plans, subscriptions and entitlements (P10B-W10.4, migration 0016_plans_entitlements) -------------
# A plan is a stable ``plan_code`` (today only the real ones: "basic", "premium") with immutable-once-active
# VERSIONS. A version carries typed entitlement values for code-defined keys. A subscription pins ONE subject
# (a user XOR a workspace) to ONE plan version: it is an access assignment, NOT a payment (no price, provider,
# invoice or payment state exists in this model; billing is W10.5).
PLAN_STATUS_DRAFT = "draft"
PLAN_STATUS_ACTIVE = "active"
PLAN_STATUS_RETIRED = "retired"
PLAN_STATUSES = (PLAN_STATUS_DRAFT, PLAN_STATUS_ACTIVE, PLAN_STATUS_RETIRED)
SUBSCRIPTION_STATUS_ACTIVE = "active"
SUBSCRIPTION_STATUS_ENDED = "ended"
SUBSCRIPTION_STATUSES = (SUBSCRIPTION_STATUS_ACTIVE, SUBSCRIPTION_STATUS_ENDED)
SUBSCRIPTION_SOURCES = ("system_default", "migration", "admin", "provider")      # "provider" (W12.4D-D): written ONLY by the billing entitlement bridge


class PlanVersion(Base):
    """One version of a plan. Draft is editable; active is immutable and assignable; retired is immutable and
    no longer assignable (existing subscriptions stay pinned to it). Never hard-deleted while referenced."""

    __tablename__ = "plan_versions"
    __table_args__ = (
        UniqueConstraint("plan_code", "version", name="uq_plan_versions_code_version"),
        CheckConstraint(_in_list("status", PLAN_STATUSES), name="ck_plan_versions_status"),
        Index("uq_plan_versions_one_active", "plan_code", unique=True,
              sqlite_where=text("status = 'active'"), postgresql_where=text("status = 'active'")),
        Index("uq_plan_versions_one_draft", "plan_code", unique=True,
              sqlite_where=text("status = 'draft'"), postgresql_where=text("status = 'draft'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_code: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    display_name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16), default=PLAN_STATUS_DRAFT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlanEntitlement(Base):
    """A typed entitlement value of a plan version. ``entitlement_key`` must be in the code registry.
    enabled=False is DISABLED; enabled=True with limit_value NULL is ENABLED/UNLIMITED; enabled=True with an
    integer limit_value >= 1 is a LIMIT. 0 is never used (it would be ambiguous)."""

    __tablename__ = "plan_entitlements"
    __table_args__ = (
        UniqueConstraint("plan_version_id", "entitlement_key", name="uq_plan_entitlements_key"),
        CheckConstraint("limit_value IS NULL OR (limit_value >= 1 AND enabled)", name="ck_plan_entitlements_limit"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="CASCADE"))
    entitlement_key: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    limit_value: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Subscription(Base):
    """Assignment of one plan version to exactly one subject (user XOR workspace). History is kept: a change
    ends the old row and adds a new one. Carries no payment data."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint(
            "(user_id IS NOT NULL AND workspace_id IS NULL) OR (user_id IS NULL AND workspace_id IS NOT NULL)",
            name="ck_subscriptions_one_subject"),
        CheckConstraint(_in_list("status", SUBSCRIPTION_STATUSES), name="ck_subscriptions_status"),
        CheckConstraint(_in_list("source", SUBSCRIPTION_SOURCES), name="ck_subscriptions_source"),
        Index("uq_subscriptions_one_active_user", "user_id", unique=True,
              sqlite_where=text("status = 'active' AND user_id IS NOT NULL"),
              postgresql_where=text("status = 'active' AND user_id IS NOT NULL")),
        Index("uq_subscriptions_one_active_workspace", "workspace_id", unique=True,
              sqlite_where=text("status = 'active' AND workspace_id IS NOT NULL"),
              postgresql_where=text("status = 'active' AND workspace_id IS NOT NULL")),
        Index("ix_subscriptions_plan_version", "plan_version_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(16), default=SUBSCRIPTION_STATUS_ACTIVE)
    source: Mapped[str] = mapped_column(String(24))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# --- Integration state (P10B-W10.6, migration 0017_integrations) ----------------------------------------
# ONLY the safe result of an explicit manual connection test. No secret, no credential identifier, no upstream
# response, no URL. The integration code must be in the code registry (src/integrations.py); there are no
# custom integrations.
INTEGRATION_TEST_OUTCOMES = ("success", "failure")
INTEGRATION_TEST_CATEGORIES = ("ok", "unauthorized", "timeout", "unavailable", "configuration_error",
                               "rate_limited", "unknown")


class IntegrationState(Base):
    __tablename__ = "integration_states"
    __table_args__ = (
        CheckConstraint(_in_list("last_test_outcome", INTEGRATION_TEST_OUTCOMES), name="ck_integration_states_outcome"),
        CheckConstraint(_in_list("last_test_category", INTEGRATION_TEST_CATEGORIES), name="ck_integration_states_category"),
    )

    integration_code: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_test_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_test_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_test_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ManagedSecret(Base):
    """One Admin-managed provider credential (W12.4B), stored ONLY as authenticated ciphertext.

    Holds no plaintext, mask, prefix, suffix, fingerprint or history: rotation replaces the row and the old
    ciphertext is gone. The encryption key is deployment configuration and is never stored in this database.
    """

    __tablename__ = "managed_secrets"
    __table_args__ = (
        UniqueConstraint("integration_code", "slot", name="uq_managed_secrets_slot"),
        CheckConstraint("revision >= 1", name="ck_managed_secrets_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    integration_code: Mapped[str] = mapped_column(String(40), nullable=False)
    slot: Mapped[str] = mapped_column(String(32), nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary(12), nullable=False)
    key_id: Mapped[str] = mapped_column(String(16), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


EMAIL_ATTEMPT_TYPES = ("email_verification", "password_reset", "account_notice", "admin_test",
                       "workspace_invitation", "ownership_transfer")
EMAIL_ATTEMPT_STATUSES = ("provider_accepted", "failed", "not_configured", "delivery_unknown", "captured")
# 05D: a verified provider delivery event (webhook) may set ``delivery_state``, a SEPARATE fact from ``status`` (provider acceptance at submission).
# Collection is behind the code gate ``src.mail.webhook.DELIVERY_EVENTS_AUTHORIZED`` (False): until the owner authorises it every row keeps NULL.
EMAIL_DELIVERY_STATES = ("delivered", "soft_bounced", "blocked", "hard_bounced", "complained")
EMAIL_FAILURE_CATEGORIES = ("provider_not_configured", "invalid_sender", "provider_auth_failed", "provider_unavailable",
                            "provider_timeout", "rate_limited", "message_rejected", "delivery_unknown")


class EmailAttempt(Base):
    """One transactional-email submission attempt (W12.4C), for Admin diagnostics. Operational evidence ONLY.

    Holds NO recipient address, token, link, subject, body, credential or provider header. ``status`` is what the
    PROVIDER told us at submission time: ``provider_accepted`` is NOT delivery, and ``delivered`` / ``bounced``
    deliberately do not exist (no delivery-event evidence is collected). ``user_id`` is the recipient account for
    identity mail (SET NULL on account deletion, so nothing identifying remains) or the acting administrator for a test.
    """

    __tablename__ = "email_attempts"
    __table_args__ = (
        CheckConstraint(_in_list("message_type", EMAIL_ATTEMPT_TYPES), name="ck_email_attempts_type"),
        CheckConstraint(_in_list("status", EMAIL_ATTEMPT_STATUSES), name="ck_email_attempts_status"),
        CheckConstraint("delivery_state IS NULL OR " + _in_list("delivery_state", EMAIL_DELIVERY_STATES), name="ck_email_attempts_delivery_state"),
        Index("ix_email_attempts_message_ref", "provider_message_ref"),
        Index("ix_email_attempts_created", "created_at"),
        Index("ix_email_attempts_type_created", "message_type", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_type: Mapped[str] = mapped_column(String(24), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    failure_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    provider_message_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    locale: Mapped[str | None] = mapped_column(String(5), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # 05D: verified delivery-event evidence (NULL until an authenticated webhook says so; never inferred from ``status``).
    delivery_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    delivery_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_event_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)


JOB_STATES = ("queued", "running", "succeeded", "failed", "cancelled")
JOB_PRIORITIES = ("low", "normal", "high")
JOB_ERROR_CATEGORIES = (
    "transient", "timeout", "rate_limited", "unavailable",           # retryable
    "invalid_payload", "configuration_error", "unsupported", "unknown_job_type",   # not retryable
    "lease_expired", "internal_error",
)
JOB_WORKER_STATUSES = ("running", "stopped")


class Job(Base):
    """One durable unit of background work (P10B-W10.9). The table is the queue AND the operational history.

    Never holds a secret, a header, a raw provider response, a stack trace or private candidate content: the payload
    is validated per job type and refers to durable records by id.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(_in_list("state", JOB_STATES), name="ck_jobs_state"),
        CheckConstraint(_in_list("priority", JOB_PRIORITIES), name="ck_jobs_priority"),
        CheckConstraint("attempts >= 0", name="ck_jobs_attempts_nonneg"),
        CheckConstraint("max_attempts >= 1", name="ck_jobs_max_attempts_pos"),
        CheckConstraint("attempts <= max_attempts", name="ck_jobs_attempts_le_max"),
        CheckConstraint("manual_retries >= 0", name="ck_jobs_manual_retries_nonneg"),
        # A running job always has an owner and a lease; any other state holds no lease.
        CheckConstraint(
            "(state = 'running' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'running' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="ck_jobs_lease_matches_state"),
        CheckConstraint("last_error_category IS NULL OR " + _in_list("last_error_category", JOB_ERROR_CATEGORIES),
                        name="ck_jobs_error_category"),
        # At most one ACTIVE job per (type, idempotency key); a finished job never blocks a later one.
        Index("uq_jobs_active_idempotency", "job_type", "idempotency_key", unique=True,
              sqlite_where=text("idempotency_key IS NOT NULL AND state IN ('queued', 'running')"),
              postgresql_where=text("idempotency_key IS NOT NULL AND state IN ('queued', 'running')")),
        Index("ix_jobs_claim", "state", "available_at", "priority"),
        Index("ix_jobs_lease_expiry", "state", "lease_expires_at"),
        Index("ix_jobs_type_state", "job_type", "state"),
        Index("ix_jobs_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    job_type: Mapped[str] = mapped_column(String(48))
    state: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    priority: Mapped[str] = mapped_column(String(8), default="normal", server_default="normal")
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    payload_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    manual_retries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lease_owner: Mapped[str | None] = mapped_column(String(40), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_error_message_safe: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class JobWorker(Base):
    """Worker presence for diagnostics: an operational instance id, no hostname or address."""

    __tablename__ = "job_workers"
    __table_args__ = (CheckConstraint(_in_list("status", JOB_WORKER_STATUSES), name="ck_job_workers_status"),)

    worker_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    status: Mapped[str] = mapped_column(String(12), default="running", server_default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    jobs_succeeded: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    jobs_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


# --- Governed knowledge (P10B-W10.8, migration 0019_knowledge_admin) ------------------------------------------
KNOWLEDGE_STATES = ("queued", "processing", "review_required", "approved", "indexing", "indexed", "active", "rejected", "failed", "retired")
KNOWLEDGE_LICENCES = ("public_official", "explicit_permissive", "internal_owned", "permission_recorded", "unclear", "restricted")
KNOWLEDGE_SCAN_STATUSES = ("not_scanned", "scan_passed", "scan_failed", "scan_unavailable")
KNOWLEDGE_LANGUAGES = ("en", "de", "fr", "es", "it", "pt", "nl")
KNOWLEDGE_REJECTION_REASONS = ("provenance_insufficient", "licence_not_permitted", "quality_insufficient", "out_of_scope",
                               "unsafe_content", "duplicate", "other")
KNOWLEDGE_INDEX_STATES = ("built", "removed", "removal_failed")


class KnowledgeSource(Base):
    """Stable logical identity of a platform knowledge source. Platform knowledge ONLY: never candidate content."""

    __tablename__ = "knowledge_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class KnowledgeSourceVersion(Base):
    """One immutable uploaded version. Governance metadata is frozen once the version is approved."""

    __tablename__ = "knowledge_source_versions"
    __table_args__ = (
        CheckConstraint(_in_list("state", KNOWLEDGE_STATES), name="ck_ksv_state"),
        CheckConstraint("authority_level IN (1, 2, 3)", name="ck_ksv_authority"),
        CheckConstraint(_in_list("language", KNOWLEDGE_LANGUAGES), name="ck_ksv_language"),
        CheckConstraint(_in_list("licence_class", KNOWLEDGE_LICENCES), name="ck_ksv_licence"),
        CheckConstraint(_in_list("scan_status", KNOWLEDGE_SCAN_STATUSES), name="ck_ksv_scan"),
        CheckConstraint("length(checksum_sha256) = 64", name="ck_ksv_checksum"),
        CheckConstraint("version >= 1", name="ck_ksv_version"),
        CheckConstraint("byte_size >= 0", name="ck_ksv_size"),
        CheckConstraint("rejection_reason IS NULL OR " + _in_list("rejection_reason", KNOWLEDGE_REJECTION_REASONS),
                        name="ck_ksv_rejection"),
        # From approval onward a version always records who approved it and when (never fabricated afterwards).
        CheckConstraint(
            "state NOT IN ('approved', 'indexing', 'indexed', 'active') "
            "OR (approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL)", name="ck_ksv_approval_evidence"),
        UniqueConstraint("source_id", "version", name="uq_ksv_source_version"),
        UniqueConstraint("source_id", "checksum_sha256", name="uq_ksv_source_checksum"),
        # At most ONE active version per source: activation is an atomic switch of this single row.
        Index("uq_ksv_one_active", "source_id", unique=True, sqlite_where=text("state = 'active'"),
              postgresql_where=text("state = 'active'")),
        Index("ix_ksv_state", "state", "updated_at"),
        Index("ix_ksv_source", "source_id", "version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("knowledge_sources.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    language: Mapped[str] = mapped_column(String(2))
    authority_level: Mapped[int] = mapped_column(Integer)
    publisher: Mapped[str] = mapped_column(String(200), default="", server_default="")
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    provenance_note: Mapped[str] = mapped_column(String(500), default="", server_default="")
    licence_class: Mapped[str] = mapped_column(String(24), default="unclear", server_default="unclear")
    original_filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    media_type: Mapped[str] = mapped_column(String(64))
    byte_size: Mapped[int] = mapped_column(Integer)
    checksum_sha256: Mapped[str] = mapped_column(String(64))
    scan_status: Mapped[str] = mapped_column(String(20), default="not_scanned", server_default="not_scanned")
    scanner_name: Mapped[str | None] = mapped_column(String(24), nullable=True)
    preview_text: Mapped[str | None] = mapped_column(String(4100), nullable=True)   # bounded; never the full document
    extracted_chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failed_stage: Mapped[str | None] = mapped_column(String(8), nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    parse_job_public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    index_job_public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    approved_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class KnowledgeIndexRecord(Base):
    """What was written to the governed vector collection for a version (control-plane bookkeeping only)."""

    __tablename__ = "knowledge_index_records"
    __table_args__ = (CheckConstraint(_in_list("state", KNOWLEDGE_INDEX_STATES), name="ck_kir_state"),
                      CheckConstraint("chunk_count >= 0", name="ck_kir_chunks"))

    version_id: Mapped[int] = mapped_column(ForeignKey("knowledge_source_versions.id", ondelete="CASCADE"), primary_key=True)
    collection: Mapped[str] = mapped_column(String(64))
    embedder: Mapped[str] = mapped_column(String(64))
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    state: Mapped[str] = mapped_column(String(16), default="built", server_default="built")
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# --- Privacy and legal administration (P10B-W10.10, migration 0020_privacy_legal_admin) -------------------------
PRIVACY_REQUEST_TYPES = ("data_access", "deletion", "correction", "consent_question", "other_privacy")
PRIVACY_REQUEST_STATUSES = ("submitted", "acknowledged", "in_progress", "waiting_for_user", "completed", "closed", "rejected")
PRIVACY_RESULT_CATEGORIES = ("export_provided", "deletion_performed", "correction_made", "information_provided",
                             "no_action_required", "unable_to_verify")
PRIVACY_REQUEST_SOURCES = ("candidate_portal", "admin_recorded")
PREPARATION_RUN_STATES = ("started", "ready", "failed", "purge_failed")
PREPARATION_RUN_SOURCES = ("created", "backfill", "lazy")
LEGAL_DOCUMENT_CODES = ("terms", "privacy", "ai_transparency")
LEGAL_VERSION_STATES = ("draft", "published", "retired")
LEGAL_ACCEPTANCE_SOURCES = ("signup", "settings", "reacceptance")


class PrivacyRequest(Base):
    """A durable privacy request (SEC-W10-04). Holds NO exported data, no IP/device, no candidate dataset snapshot."""

    __tablename__ = "privacy_requests"
    __table_args__ = (
        CheckConstraint(_in_list("request_type", PRIVACY_REQUEST_TYPES), name="ck_privacy_requests_type"),
        CheckConstraint(_in_list("status", PRIVACY_REQUEST_STATUSES), name="ck_privacy_requests_status"),
        CheckConstraint(_in_list("source", PRIVACY_REQUEST_SOURCES), name="ck_privacy_requests_source"),
        CheckConstraint("result_category IS NULL OR " + _in_list("result_category", PRIVACY_RESULT_CATEGORIES),
                        name="ck_privacy_requests_result"),
        CheckConstraint("status <> 'completed' OR (result_category IS NOT NULL AND completed_at IS NOT NULL)",
                        name="ck_privacy_requests_completed_evidence"),
        Index("ix_privacy_requests_status_created", "status", "created_at"),
        Index("ix_privacy_requests_user", "user_id"),
        Index("ix_privacy_requests_assignee_status", "assigned_user_id", "status"),
        Index("ix_privacy_requests_type", "request_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Plain integer (no FK): lets a deletion request resume after the account row is gone. Cleared when the request completes.
    subject_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_type: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(20), default="submitted", server_default="submitted")
    source: Mapped[str] = mapped_column(String(20), default="candidate_portal", server_default="candidate_portal")
    request_note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    assigned_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    result_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    related_job_public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AgentRunControl(Base):
    """04C durable cancellation/deadline metadata; no conversation content."""
    __tablename__ = "agent_run_controls"
    __table_args__ = (CheckConstraint("status IN ('running','cancelled','expired','completed','failed')", name="ck_agent_run_control_status"),)
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="running")
    settled: Mapped[bool] = mapped_column(Boolean, default=False)
    deadline_epoch: Mapped[float] = mapped_column(Float)


class PreparationRun(Base):
    """Ownership/lifecycle INDEX for durable preparation runs (PRIV-W9-01). No chat content; no FK to users on purpose, so a
    failed checkpoint purge can still be retried after the account row is gone."""

    __tablename__ = "preparation_runs"
    __table_args__ = (
        CheckConstraint(_in_list("state", PREPARATION_RUN_STATES), name="ck_preparation_runs_state"),
        CheckConstraint(_in_list("source", PREPARATION_RUN_SOURCES), name="ck_preparation_runs_source"),
        CheckConstraint("coverage_version >= 1", name="ck_preparation_runs_coverage"),
        Index("ix_preparation_runs_owner_state", "owner_user_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    owner_user_id: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), default="started", server_default="started")
    source: Mapped[str] = mapped_column(String(12), default="created", server_default="created")
    coverage_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class LegalDocument(Base):
    __tablename__ = "legal_documents"
    __table_args__ = (CheckConstraint(_in_list("code", LEGAL_DOCUMENT_CODES), name="ck_legal_documents_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(24), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LegalDocumentVersion(Base):
    """A registered version of a legal document. The text stays in the product's own pages; this records the version, its
    reference and (for new versions) a content hash. A published version is immutable (enforced by the service)."""

    __tablename__ = "legal_document_versions"
    __table_args__ = (
        CheckConstraint(_in_list("state", LEGAL_VERSION_STATES), name="ck_ldv_state"),
        CheckConstraint("content_hash IS NULL OR length(content_hash) = 64", name="ck_ldv_hash"),
        CheckConstraint("state = 'draft' OR published_at IS NOT NULL", name="ck_ldv_published_at"),
        CheckConstraint("state <> 'published' OR is_baseline OR content_hash IS NOT NULL", name="ck_ldv_published_hash"),
        UniqueConstraint("document_id", "version", name="uq_ldv_document_version"),
        # Exactly one CURRENT (published) version per document.
        Index("uq_ldv_one_published", "document_id", unique=True, sqlite_where=text("state = 'published'"),
              postgresql_where=text("state = 'published'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("legal_documents.id"))
    version: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(12), default="draft", server_default="draft")
    is_baseline: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    content_ref: Mapped[str] = mapped_column(String(300))
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class LegalAcceptance(Base):
    """A user's recorded acceptance of ONE legal document version. No IP, no device, no fingerprint. Distinct from consent."""

    __tablename__ = "legal_acceptances"
    __table_args__ = (
        CheckConstraint(_in_list("source", LEGAL_ACCEPTANCE_SOURCES), name="ck_legal_acceptances_source"),
        UniqueConstraint("user_id", "version_id", name="uq_legal_acceptance_user_version"),
        Index("ix_legal_acceptances_version", "version_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    version_id: Mapped[int] = mapped_column(ForeignKey("legal_document_versions.id"))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[str] = mapped_column(String(16))


# --- Mock billing (P10B-W10.5, migration 0021_billing_admin) -------------------------------------------------
# MOCK BILLING: NOT LIVE. Billing rows are commercial METADATA and never an authority for product access (that stays with the W10.4
# plans/subscriptions). Money is always integer minor units + a currency code. No card, payment-instrument, bank, tax or raw provider data.
BILLING_INTERVALS = ("month", "year")
BILLING_VISIBILITIES = ("public", "private", "internal")
BILLING_TERMS_STATES = ("active", "retired")
BILLING_APPROVAL_ACTIONS = ("price_change", "refund")
BILLING_APPROVAL_STATUSES = ("pending", "approved", "rejected", "executed", "failed", "cancelled")
BILLING_PROVIDER_SUB_STATES = ("trialing", "active", "past_due", "cancelled")
BILLING_INVOICE_STATES = ("open", "paid", "past_due", "void")
BILLING_PAYMENT_STATUSES = ("pending", "succeeded", "failed")
BILLING_PAYMENT_FAILURES = ("declined", "insufficient_funds", "expired", "processing_error", "unknown")
BILLING_REFUND_STATES = ("pending", "succeeded", "failed")
BILLING_EVENT_TYPES = ("customer_created", "subscription_updated", "invoice_opened", "invoice_paid", "payment_succeeded", "payment_failed")
BILLING_EVENT_STATES = ("received", "processed", "failed")
_ACTIVE_TERMS = "state = 'active'"


class BillingCommercialTerms(Base):
    """Versioned commercial terms of a W10.4 plan version (price, currency, interval, trial, visibility). Immutable once written: a change is a
    NEW version. No row means 'commercial terms unconfigured' (never free, never zero). Entitlements are NOT duplicated here."""

    __tablename__ = "billing_commercial_terms"
    __table_args__ = (
        CheckConstraint("amount_minor >= 0 AND amount_minor <= 100000000", name="ck_bct_amount"),
        CheckConstraint("length(currency) = 3 AND currency = upper(currency)", name="ck_bct_currency"),
        CheckConstraint(_in_list("billing_interval", BILLING_INTERVALS), name="ck_bct_interval"),
        CheckConstraint(_in_list("visibility", BILLING_VISIBILITIES), name="ck_bct_visibility"),
        CheckConstraint(_in_list("state", BILLING_TERMS_STATES), name="ck_bct_state"),
        CheckConstraint("trial_days IS NULL OR (trial_days >= 1 AND trial_days <= 365)", name="ck_bct_trial"),
        UniqueConstraint("plan_version_id", "version", name="uq_bct_plan_version_version"),
        Index("uq_bct_one_active", "plan_version_id", unique=True, sqlite_where=text(_ACTIVE_TERMS), postgresql_where=text(_ACTIVE_TERMS)),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="RESTRICT"))
    version: Mapped[int] = mapped_column(Integer)
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    billing_interval: Mapped[str] = mapped_column(String(8))
    trial_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility: Mapped[str] = mapped_column(String(10))
    state: Mapped[str] = mapped_column(String(10), default="active", server_default="active")
    approval_public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BillingApprovalRequest(Base):
    """A bounded second-approver workflow for price changes and refunds. The approver can never be the requester."""

    __tablename__ = "billing_approval_requests"
    __table_args__ = (
        CheckConstraint(_in_list("action_type", BILLING_APPROVAL_ACTIONS), name="ck_bar_action"),
        CheckConstraint(_in_list("status", BILLING_APPROVAL_STATUSES), name="ck_bar_status"),
        CheckConstraint("decided_by_user_id IS NULL OR requested_by_user_id IS NULL OR decided_by_user_id <> requested_by_user_id",
                        name="ck_bar_no_self_approval"),
        Index("uq_bar_one_pending_per_target", "action_type", "target_ref", unique=True,
              sqlite_where=text("status = 'pending'"), postgresql_where=text("status = 'pending'")),
        Index("ix_bar_status_created", "status", "requested_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    action_type: Mapped[str] = mapped_column(String(16))
    target_ref: Mapped[str] = mapped_column(String(64))
    proposed_json: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    execution_ref: Mapped[str | None] = mapped_column(String(32), nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(24), nullable=True)


class BillingCustomer(Base):
    """Mirror of a provider customer reference for ONE subject (user XOR workspace). No card, address, tax id or bank data."""

    __tablename__ = "billing_customers"
    __table_args__ = (
        CheckConstraint("(user_id IS NOT NULL AND workspace_id IS NULL) OR (user_id IS NULL AND workspace_id IS NOT NULL)", name="ck_bc_one_subject"),
        CheckConstraint(_in_list("provider", ("mock",)), name="ck_bc_provider"),
        CheckConstraint(_in_list("state", ("active", "closed")), name="ck_bc_state"),
        UniqueConstraint("provider", "provider_customer_id", name="uq_bc_provider_customer"),
        Index("uq_bc_user", "provider", "user_id", unique=True, sqlite_where=text("user_id IS NOT NULL"), postgresql_where=text("user_id IS NOT NULL")),
        Index("uq_bc_workspace", "provider", "workspace_id", unique=True, sqlite_where=text("workspace_id IS NOT NULL"),
              postgresql_where=text("workspace_id IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_customer_id: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True)
    state: Mapped[str] = mapped_column(String(10), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BillingProviderSubscription(Base):
    """Mirror of a provider-side subscription. INFORMATIONAL ONLY: its state never authorises, grants or revokes product access."""

    __tablename__ = "billing_provider_subscriptions"
    __table_args__ = (
        CheckConstraint(_in_list("provider_state", BILLING_PROVIDER_SUB_STATES), name="ck_bps_state"),
        UniqueConstraint("provider", "provider_subscription_id", name="uq_bps_provider_sub"),
        Index("ix_bps_customer", "customer_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_subscription_id: Mapped[str] = mapped_column(String(64))
    customer_id: Mapped[int] = mapped_column(ForeignKey("billing_customers.id", ondelete="CASCADE"))
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="RESTRICT"))
    commercial_terms_id: Mapped[int | None] = mapped_column(ForeignKey("billing_commercial_terms.id", ondelete="SET NULL"), nullable=True)
    provider_state: Mapped[str] = mapped_column(String(12))
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BillingInvoice(Base):
    __tablename__ = "billing_invoices"
    __table_args__ = (
        CheckConstraint("amount_due_minor >= 0 AND amount_paid_minor >= 0 AND amount_paid_minor <= amount_due_minor", name="ck_bi_amounts"),
        CheckConstraint("length(currency) = 3 AND currency = upper(currency)", name="ck_bi_currency"),
        CheckConstraint(_in_list("state", BILLING_INVOICE_STATES), name="ck_bi_state"),
        UniqueConstraint("provider", "provider_invoice_id", name="uq_bi_provider_invoice"),
        Index("ix_bi_state_created", "state", "created_at"),
        Index("ix_bi_customer", "customer_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_invoice_id: Mapped[str] = mapped_column(String(64))
    customer_id: Mapped[int] = mapped_column(ForeignKey("billing_customers.id", ondelete="CASCADE"))
    provider_subscription_id: Mapped[int | None] = mapped_column(ForeignKey("billing_provider_subscriptions.id", ondelete="SET NULL"), nullable=True)
    amount_due_minor: Mapped[int] = mapped_column(Integer)
    amount_paid_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    currency: Mapped[str] = mapped_column(String(3))
    state: Mapped[str] = mapped_column(String(10), default="open", server_default="open")
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BillingPayment(Base):
    __tablename__ = "billing_payments"
    __table_args__ = (
        CheckConstraint("amount_minor >= 0", name="ck_bp_amount"),
        CheckConstraint("length(currency) = 3 AND currency = upper(currency)", name="ck_bp_currency"),
        CheckConstraint(_in_list("status", BILLING_PAYMENT_STATUSES), name="ck_bp_status"),
        CheckConstraint("failure_category IS NULL OR " + _in_list("failure_category", BILLING_PAYMENT_FAILURES), name="ck_bp_failure"),
        UniqueConstraint("provider", "provider_payment_id", name="uq_bp_provider_payment"),
        Index("ix_bp_status_created", "status", "created_at"),
        Index("ix_bp_invoice", "invoice_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_payment_id: Mapped[str] = mapped_column(String(64))
    invoice_id: Mapped[int] = mapped_column(ForeignKey("billing_invoices.id", ondelete="CASCADE"))
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(10))
    failure_category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BillingRefund(Base):
    __tablename__ = "billing_refunds"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_br_amount"),
        CheckConstraint("length(currency) = 3 AND currency = upper(currency)", name="ck_br_currency"),
        CheckConstraint(_in_list("state", BILLING_REFUND_STATES), name="ck_br_state"),
        UniqueConstraint("idempotency_key", name="uq_br_idempotency"),
        UniqueConstraint("provider", "provider_refund_id", name="uq_br_provider_refund"),
        Index("ix_br_payment", "payment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_refund_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("billing_payments.id", ondelete="CASCADE"))
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    state: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    approval_request_id: Mapped[int | None] = mapped_column(ForeignKey("billing_approval_requests.id", ondelete="SET NULL"), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


BILLING_PRICE_ENVIRONMENTS = ("sandbox", "live")
BILLING_PRICE_STATUSES = ("active", "retired")
CHECKOUT_STATUSES = ("pending_creation", "open", "canceled", "expired", "failed")
_OPEN_CHECKOUT = "status IN ('pending_creation', 'open')"
_ACTIVE_PRICE = "status = 'active'"


class BillingProviderPrice(Base):
    """W12.4D-C: the mapping from ONE immutable commercial-terms row to the provider's product and price ids, per provider environment.

    The currency, interval and amount are SNAPSHOTS of the (immutable) terms and are checked against them when a mapping is registered, so a
    mapping can never describe a different price than the terms the owner approved. A new price is a new terms version and therefore a NEW
    mapping; an old mapping never becomes the active price by itself (``retired`` on the terms retiring is enforced by the service). Holds no
    credential.
    """

    __tablename__ = "billing_provider_prices"
    __table_args__ = (
        CheckConstraint(_in_list("provider", ("stripe_managed_payments",)), name="ck_bpp_provider"),
        CheckConstraint(_in_list("environment", BILLING_PRICE_ENVIRONMENTS), name="ck_bpp_environment"),
        CheckConstraint(_in_list("status", BILLING_PRICE_STATUSES), name="ck_bpp_status"),
        CheckConstraint("length(currency) = 3 AND currency = upper(currency)", name="ck_bpp_currency"),
        CheckConstraint(_in_list("billing_interval", BILLING_INTERVALS), name="ck_bpp_interval"),
        CheckConstraint("amount_minor >= 0 AND amount_minor <= 100000000", name="ck_bpp_amount"),
        UniqueConstraint("provider", "environment", "provider_price_id", name="uq_bpp_provider_price"),
        Index("uq_bpp_one_active", "commercial_terms_id", "provider", "environment", unique=True,
              sqlite_where=text(_ACTIVE_PRICE), postgresql_where=text(_ACTIVE_PRICE)),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    commercial_terms_id: Mapped[int] = mapped_column(ForeignKey("billing_commercial_terms.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(32))
    environment: Mapped[str] = mapped_column(String(8))
    provider_product_id: Mapped[str] = mapped_column(String(80))
    provider_price_id: Mapped[str] = mapped_column(String(80))
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3))
    billing_interval: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(10), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BillingCheckoutSession(Base):
    """W12.4D-C: one candidate checkout ATTEMPT. A browser return can set ``browser_returned_at`` but can never set a paid or completed state:
    only authenticated provider evidence (W12.4D-D) may do that, and such states do not exist in ``CHECKOUT_STATUSES`` yet.

    Idempotent by construction: unique ``(user_id, idempotency_key)`` and at most ONE open attempt per (user, plan version). Stores no card or
    payment data, no credential and no webhook secret; the hosted-checkout URL is kept only while the attempt is open (it is cleared on
    cancel, expiring and failure). Deleted with the account.
    """

    __tablename__ = "billing_checkout_sessions"
    __table_args__ = (
        CheckConstraint(_in_list("status", CHECKOUT_STATUSES), name="ck_bcs_status"),
        CheckConstraint(_in_list("provider", ("stripe_managed_payments",)), name="ck_bcs_provider"),
        CheckConstraint(_in_list("environment", BILLING_PRICE_ENVIRONMENTS), name="ck_bcs_environment"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_bcs_user_idempotency"),
        UniqueConstraint("provider", "provider_session_id", name="uq_bcs_provider_session"),
        Index("uq_bcs_one_open_per_user_plan", "user_id", "plan_version_id", unique=True,
              sqlite_where=text(_OPEN_CHECKOUT), postgresql_where=text(_OPEN_CHECKOUT)),
        Index("ix_bcs_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="RESTRICT"))
    commercial_terms_id: Mapped[int] = mapped_column(ForeignKey("billing_commercial_terms.id", ondelete="RESTRICT"))
    price_mapping_id: Mapped[int] = mapped_column(ForeignKey("billing_provider_prices.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(32))
    environment: Mapped[str] = mapped_column(String(8))
    provider_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending_creation", server_default="pending_creation")
    idempotency_key: Mapped[str] = mapped_column(String(80))
    checkout_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    provider_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failure_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    browser_returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BillingEvent(Base):
    """A NORMALISED provider event (no raw body). The unique (provider, provider_event_id) makes ingestion idempotent."""

    __tablename__ = "billing_events"
    __table_args__ = (
        CheckConstraint(_in_list("event_type", BILLING_EVENT_TYPES), name="ck_be_type"),
        CheckConstraint(_in_list("state", BILLING_EVENT_STATES), name="ck_be_state"),
        UniqueConstraint("provider", "provider_event_id", name="uq_be_provider_event"),
        Index("ix_be_state_received", "state", "received_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(16))
    provider_event_id: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(24))
    normalized_json: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(10), default="received", server_default="received")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(24), nullable=True)



# --- W12.4D-D: verified provider events, provider-managed subscription links, entitlement decisions (migration 0029) ---------------------
PROVIDER_EVENT_STATUSES = ("received", "processing", "processed", "ignored", "failed", "quarantined", "needs_review")
PROVIDER_LINK_STATES = ("incomplete", "incomplete_expired", "trialing", "active", "past_due", "unpaid", "paused", "canceled")
PROVIDER_LINK_TERMINAL = ("canceled", "incomplete_expired")
PROVIDER_REFUND_STATES = ("none", "partial", "full")
PROVIDER_DISPUTE_STATES = ("none", "open", "won", "lost")
PROVIDER_INVOICE_STATES = ("none", "open", "paid", "failed", "action_required")
ENTITLEMENT_DECISIONS = ("grant", "revoke", "keep", "none", "hold", "policy_unapproved", "skipped_manual_assignment", "refused")
_LIVE_LINK = "provider_state NOT IN ('canceled', 'incomplete_expired')"


class BillingProviderEvent(Base):
    """A VERIFIED provider event, durably accepted BEFORE the webhook is acknowledged. It is also the outbox: ``status`` and ``lease_until`` make
    processing recoverable without any in-memory queue. Holds ONLY allow-listed normalised fields (ids, statuses, integer amounts): no raw body, no
    signature, no card data, no email, no name. Unique per (provider, environment, provider event id)."""

    __tablename__ = "billing_provider_events"
    __table_args__ = (
        CheckConstraint(_in_list("provider", ("stripe_managed_payments",)), name="ck_bpe_provider"),
        CheckConstraint(_in_list("environment", ("sandbox", "live")), name="ck_bpe_environment"),
        CheckConstraint(_in_list("status", PROVIDER_EVENT_STATUSES), name="ck_bpe_status"),
        UniqueConstraint("provider", "environment", "provider_event_id", name="uq_bpe_event"),
        Index("ix_bpe_status_received", "status", "received_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(32))
    environment: Mapped[str] = mapped_column(String(8))
    provider_event_id: Mapped[str] = mapped_column(String(80))
    event_type: Mapped[str] = mapped_column(String(64))
    api_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_object_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="received", server_default="received")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failure_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    link_id: Mapped[int | None] = mapped_column(ForeignKey("billing_provider_links.id", ondelete="SET NULL"), nullable=True)
    normalized_json: Mapped[dict] = mapped_column(JSON, default=dict)
    reconciliation_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # W12.4D-E: processing attempts allowed before ``needs_review``. Starts at the policy default; an operator retry may raise it by a bounded amount
    # (``operator_retries`` is capped) WITHOUT erasing ``attempt_count``, which stays the true history.
    attempt_limit: Mapped[int] = mapped_column(Integer, default=6, server_default="6")
    operator_retries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class BillingProviderLink(Base):
    """The verified binding of ONE provider subscription to ONE Ask4Mo candidate, plus the last reconciled provider state. Created only from a trusted
    checkout record (never from an email address). The four state dimensions stay separate columns. Deleted with the account."""

    __tablename__ = "billing_provider_links"
    __table_args__ = (
        CheckConstraint(_in_list("provider", ("stripe_managed_payments",)), name="ck_bpl_provider"),
        CheckConstraint(_in_list("environment", ("sandbox", "live")), name="ck_bpl_environment"),
        CheckConstraint(_in_list("provider_state", PROVIDER_LINK_STATES), name="ck_bpl_state"),
        CheckConstraint(_in_list("latest_invoice_state", PROVIDER_INVOICE_STATES), name="ck_bpl_invoice"),
        CheckConstraint(_in_list("refund_state", PROVIDER_REFUND_STATES), name="ck_bpl_refund"),
        CheckConstraint(_in_list("dispute_state", PROVIDER_DISPUTE_STATES), name="ck_bpl_dispute"),
        CheckConstraint(_in_list("entitlement_decision", ENTITLEMENT_DECISIONS), name="ck_bpl_decision"),
        UniqueConstraint("provider", "environment", "provider_subscription_id", name="uq_bpl_subscription"),
        Index("uq_bpl_one_live_per_user", "user_id", "environment", unique=True, sqlite_where=text(_LIVE_LINK), postgresql_where=text(_LIVE_LINK)),
        Index("ix_bpl_customer", "provider", "environment", "provider_customer_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    provider: Mapped[str] = mapped_column(String(32))
    environment: Mapped[str] = mapped_column(String(8))
    provider_subscription_id: Mapped[str] = mapped_column(String(80))
    provider_customer_id: Mapped[str] = mapped_column(String(80))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    checkout_session_id: Mapped[int | None] = mapped_column(ForeignKey("billing_checkout_sessions.id", ondelete="SET NULL"), nullable=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="RESTRICT"))
    commercial_terms_id: Mapped[int] = mapped_column(ForeignKey("billing_commercial_terms.id", ondelete="RESTRICT"))
    price_mapping_id: Mapped[int] = mapped_column(ForeignKey("billing_provider_prices.id", ondelete="RESTRICT"))
    provider_state: Mapped[str] = mapped_column(String(20), default="incomplete")
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latest_invoice_state: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    refund_state: Mapped[str] = mapped_column(String(8), default="none", server_default="none")
    dispute_state: Mapped[str] = mapped_column(String(8), default="none", server_default="none")
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reconcile_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    review_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entitlement_decision: Mapped[str] = mapped_column(String(28), default="none", server_default="none")
    entitlement_subscription_id: Mapped[int | None] = mapped_column(ForeignKey("subscriptions.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


CLOSURE_STATUSES = ("requested", "awaiting_provider", "resolved", "completed", "erased_reference_retained", "withdrawn", "needs_review")
CLOSURE_ACTIVE = ("requested", "awaiting_provider", "resolved", "erased_reference_retained", "needs_review")
CLOSURE_RESOLUTION = ("not_required", "required", "pending_confirmation", "confirmed", "unavailable")
CLOSURE_PROVIDER_CANCELLATION = ("not_requested", "guided", "confirmed", "contract_unverified")
CLOSURE_ERASURE = ("not_requested", "requested", "fulfilled", "restricted")
_CLOSURE_ACTIVE_SQL = "status IN ('requested', 'awaiting_provider', 'resolved', 'erased_reference_retained', 'needs_review') AND user_id IS NOT NULL"


class BillingAccountClosure(Base):
    """W12.4D-F1R: ONE durable account-closure case while a provider-managed subscription is unresolved. Separate fields keep the obligations apart: closure
    requested, subscription resolution, provider cancellation (Ask4Mo never requests it: that mechanism is unverified), and personal-data erasure. Holds NO
    personal data and no provider identifier: the provider references stay in ``billing_provider_links`` (and are removed with them). After completion the
    row keeps only states and timestamps (``user_id`` cleared) as closure evidence."""

    __tablename__ = "billing_account_closures"
    __table_args__ = (
        CheckConstraint(_in_list("status", CLOSURE_STATUSES), name="ck_bac_status"),
        CheckConstraint(_in_list("subscription_resolution", CLOSURE_RESOLUTION), name="ck_bac_resolution"),
        CheckConstraint(_in_list("provider_cancellation", CLOSURE_PROVIDER_CANCELLATION), name="ck_bac_cancellation"),
        CheckConstraint(_in_list("erasure_status", CLOSURE_ERASURE), name="ck_bac_erasure"),
        Index("uq_bac_one_active_per_user", "user_id", unique=True, sqlite_where=text(_CLOSURE_ACTIVE_SQL), postgresql_where=text(_CLOSURE_ACTIVE_SQL)),
        Index("ix_bac_status", "status", "requested_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(28), default="requested", server_default="requested")
    subscription_resolution: Mapped[str] = mapped_column(String(24), default="required", server_default="required")
    provider_cancellation: Mapped[str] = mapped_column(String(24), default="guided", server_default="guided")
    erasure_status: Mapped[str] = mapped_column(String(16), default="not_requested", server_default="not_requested")
    retention_basis: Mapped[str | None] = mapped_column(String(40), nullable=True)
    review_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    failure_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    privacy_request_public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


RECOVERY_ACTIONS = ("retry_event", "requeue_lease", "reconcile_link")
RECOVERY_STATUSES = ("requested", "completed", "failed", "refused")


class BillingRecoveryAction(Base):
    """W12.4D-E: the append-only record of one OPERATOR recovery action on provider billing records: who, what, why, and the bounded result. Never holds
    a payload, a provider object or a secret. Unique idempotency key: a replay returns the stored result and runs nothing."""

    __tablename__ = "billing_recovery_actions"
    __table_args__ = (
        CheckConstraint(_in_list("action", RECOVERY_ACTIONS), name="ck_bra_action"),
        CheckConstraint(_in_list("status", RECOVERY_STATUSES), name="ck_bra_status"),
        UniqueConstraint("idempotency_key", name="uq_bra_idempotency"),
        Index("ix_bra_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    action: Mapped[str] = mapped_column(String(16))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("billing_provider_events.id", ondelete="SET NULL"), nullable=True)
    link_id: Mapped[int | None] = mapped_column(ForeignKey("billing_provider_links.id", ondelete="SET NULL"), nullable=True)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str] = mapped_column(String(300))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="requested", server_default="requested")
    result_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    previous_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BillingEntitlementDecision(Base):
    """Append-only evidence trail of every entitlement evaluation for a link: what the verified state and the approved policy led to. No payload."""

    __tablename__ = "billing_entitlement_decisions"
    __table_args__ = (
        CheckConstraint(_in_list("decision", ENTITLEMENT_DECISIONS), name="ck_bed_decision"),
        Index("ix_bed_link_created", "link_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("billing_provider_links.id", ondelete="CASCADE"))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("billing_provider_events.id", ondelete="SET NULL"), nullable=True)
    decision: Mapped[str] = mapped_column(String(28))
    reason: Mapped[str] = mapped_column(String(60))
    policy_id: Mapped[str] = mapped_column(String(60))
    provider_state: Mapped[str] = mapped_column(String(20))
    applied: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


AI_CONFIG_STATES = ("draft", "validated", "evaluated", "evaluation_failed", "approved", "rejected", "retired")
AI_EVAL_STATUSES = ("queued", "running", "passed", "failed", "error")
AI_APPROVAL_STATUSES = ("pending", "approved", "rejected")
AI_ENVIRONMENTS = ("development", "staging", "production")
AI_ACTIVATION_KINDS = ("activate", "rollback", "revert_to_code")


class AIConfigVersion(Base):
    """A governed AI configuration (P10B-W10.7). Content is frozen (hash-pinned) once it leaves ``draft``."""

    __tablename__ = "ai_config_versions"
    __table_args__ = (
        CheckConstraint(_in_list("state", AI_CONFIG_STATES), name="ck_aicv_state"),
        CheckConstraint("length(config_hash) = 64", name="ck_aicv_hash"),
        Index("ix_aicv_state_created", "state", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    name: Mapped[str] = mapped_column(String(80))
    notes: Mapped[str] = mapped_column(String(300), default="")
    state: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft")
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    config_hash: Mapped[str] = mapped_column(String(64))
    catalogue_version: Mapped[str] = mapped_column(String(24))
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    base_version_id: Mapped[int | None] = mapped_column(ForeignKey("ai_config_versions.id", ondelete="SET NULL"), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validation_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AIConfigEvaluation(Base):
    """One deterministic evaluation of one exact configuration hash. Never makes a provider call (``live_calls`` is pinned to 0)."""

    __tablename__ = "ai_config_evaluations"
    __table_args__ = (
        CheckConstraint(_in_list("status", AI_EVAL_STATUSES), name="ck_aice_status"),
        CheckConstraint("live_calls = 0", name="ck_aice_no_live_calls"),
        Index("ix_aice_version", "config_version_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    config_version_id: Mapped[int] = mapped_column(ForeignKey("ai_config_versions.id", ondelete="RESTRICT"))
    config_hash: Mapped[str] = mapped_column(String(64))
    evaluator_version: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(10), default="queued", server_default="queued")
    checks_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    summary_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    live_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failure_category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AIConfigApproval(Base):
    """Second-approver record bound to one evaluated hash. The approver can never be the requester (DB check) nor the author (service)."""

    __tablename__ = "ai_config_approvals"
    __table_args__ = (
        CheckConstraint(_in_list("status", AI_APPROVAL_STATUSES), name="ck_aica_status"),
        CheckConstraint("decided_by_user_id IS NULL OR requested_by_user_id IS NULL OR decided_by_user_id <> requested_by_user_id",
                        name="ck_aica_no_self_approval"),
        Index("uq_aica_one_pending", "config_version_id", unique=True,
              sqlite_where=text("status = 'pending'"), postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    config_version_id: Mapped[int] = mapped_column(ForeignKey("ai_config_versions.id", ondelete="RESTRICT"))
    config_hash: Mapped[str] = mapped_column(String(64))
    evaluation_id: Mapped[int] = mapped_column(ForeignKey("ai_config_evaluations.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    requested_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(String(300), default="")


class AIConfigActivation(Base):
    """Append-only activation history per environment. At most one open (not yet deactivated) row per environment."""

    __tablename__ = "ai_config_activations"
    __table_args__ = (
        CheckConstraint(_in_list("environment", AI_ENVIRONMENTS), name="ck_aicact_env"),
        CheckConstraint(_in_list("kind", AI_ACTIVATION_KINDS), name="ck_aicact_kind"),
        Index("uq_aicact_one_open", "environment", unique=True,
              sqlite_where=text("deactivated_at IS NULL"), postgresql_where=text("deactivated_at IS NULL")),
        Index("ix_aicact_env_time", "environment", "activated_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    environment: Mapped[str] = mapped_column(String(12))
    config_version_id: Mapped[int | None] = mapped_column(ForeignKey("ai_config_versions.id", ondelete="RESTRICT"), nullable=True)
    config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("ai_config_approvals.id", ondelete="RESTRICT"), nullable=True)
    activated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(String(300), default="")


PLATFORM_ENVIRONMENTS = ("development", "staging", "production")


class PlatformPauseState(Base):
    """DURABLE operator pause state (P10B-W10.11, closes SEC-W10-05). One row per (environment, pausable capability); a row is an EXPLICIT state
    (paused or resumed) and no row means "inherit the env-seeded baseline" (``PAUSED_CAPABILITIES``). ``revision`` is the optimistic-concurrency
    token. ``reason`` is INTERNAL admin metadata and is never returned to candidates."""

    __tablename__ = "platform_pause_states"
    __table_args__ = (
        UniqueConstraint("environment", "capability", name="uq_pps_env_capability"),
        CheckConstraint(_in_list("environment", PLATFORM_ENVIRONMENTS), name="ck_pps_env"),
        CheckConstraint("revision >= 0", name="ck_pps_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    environment: Mapped[str] = mapped_column(String(12))
    capability: Mapped[str] = mapped_column(String(32))
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resumed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reason: Mapped[str] = mapped_column(String(200), default="")


class FeatureFlagOverride(Base):
    """DURABLE override of a CODE-DEFINED feature flag (P10B-W10.11). A row with enabled true/false is an explicit override; no row, or a row with
    enabled NULL (after a reset), means INHERIT the code/environment baseline. The flag definition lives in code; this table owns only override state."""

    __tablename__ = "feature_flag_overrides"
    __table_args__ = (
        UniqueConstraint("environment", "flag_key", name="uq_ffo_env_key"),
        CheckConstraint(_in_list("environment", PLATFORM_ENVIRONMENTS), name="ck_ffo_env"),
        CheckConstraint("revision >= 0", name="ck_ffo_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    environment: Mapped[str] = mapped_column(String(12))
    flag_key: Mapped[str] = mapped_column(String(48))
    # NULL = inherit the baseline. The row is KEPT on a reset so ``revision`` stays monotonic (no stale-write ABA after a reset and re-set).
    enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reason: Mapped[str] = mapped_column(String(200), default="")


class ReportConfiguration(Base):
    """A saved Admin report DEFINITION (package 03E1): which registered metrics, window, grouping, filters and chart kind. It stores the DEFINITION ONLY: never a
    result, a figure, a candidate identifier or any candidate data (the preview/export always recomputes through the suppression pipeline). The owner is the Admin who
    created it; ``shared`` lets other Admins who already hold the report's existing read permission VIEW it (they can never edit or delete it). ``revision`` is the
    optimistic-concurrency token. Bounded by ``src.reporting.report_builder`` (count per owner, definition size)."""

    __tablename__ = "report_configurations"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "name", name="uq_rc_owner_name"),
        CheckConstraint("revision >= 1", name="ck_rc_revision"),
        CheckConstraint("length(definition_hash) = 64", name="ck_rc_hash"),
        Index("ix_rc_owner", "owner_user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    report_id: Mapped[str] = mapped_column(String(64))
    definition_json: Mapped[dict] = mapped_column(JSON, default=dict)
    definition_hash: Mapped[str] = mapped_column(String(64))
    shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


SPEECH_STT_PROVIDERS = ("openai_whisper",)
SPEECH_TTS_PROVIDERS = ("kyutai_pocket_tts",)


class SpeechGovernance(Base):
    """DURABLE, Admin-governed configuration of the SERVER-SIDE speech providers (W12.4E): one row per environment. It holds SELECTION and POLICY only (which provider, whether it is enabled, which of the
    seven product speech languages are eligible, whether the browser fallback is allowed, bounded timeouts). It never holds a secret, a path, a command or an endpoint. A row (or its absence) never makes
    a provider operational: operation needs the code authorization constants in ``src.speech.policy``. The language set is validated in code against the seven-language product boundary (Russian is refused)."""

    __tablename__ = "speech_governance"
    __table_args__ = (
        UniqueConstraint("environment", name="uq_speech_governance_env"),
        CheckConstraint(_in_list("environment", PLATFORM_ENVIRONMENTS), name="ck_sg_env"),
        CheckConstraint(_in_list("stt_provider", SPEECH_STT_PROVIDERS), name="ck_sg_stt_provider"),
        CheckConstraint(_in_list("tts_provider", SPEECH_TTS_PROVIDERS), name="ck_sg_tts_provider"),
        CheckConstraint("stt_timeout_seconds BETWEEN 5 AND 120", name="ck_sg_stt_timeout"),
        CheckConstraint("tts_timeout_seconds BETWEEN 5 AND 60", name="ck_sg_tts_timeout"),
        CheckConstraint("revision >= 1", name="ck_sg_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    environment: Mapped[str] = mapped_column(String(12))
    stt_provider: Mapped[str] = mapped_column(String(24), default="openai_whisper")
    tts_provider: Mapped[str] = mapped_column(String(24), default="kyutai_pocket_tts")
    stt_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    tts_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    languages: Mapped[list] = mapped_column(JSON, default=list)
    browser_stt_allowed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    browser_tts_allowed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    stt_timeout_seconds: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    tts_timeout_seconds: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reason: Mapped[str] = mapped_column(String(200), default="")


OPERATIONAL_EVENT_TYPES = ("request", "provider_call", "retrieval")
OPERATIONAL_OUTCOMES = ("success", "client_error", "server_error", "unavailable", "hit", "abstained", "error")
AI_USAGE_WORKFLOWS = ("agent", "practice")
AI_USAGE_COST_SOURCES = ("reported", "calculated", "unavailable")
AI_USAGE_COVERAGE = ("complete", "partial", "unknown")


class OperationalMetricEvent(Base):
    """A bounded, first-party OPERATIONAL fact (P10B-W10.12): a request outcome, a provider-call outcome or a retrieval outcome. It stores NO user
    identity, no path or query (``operation`` is a code-defined label), no body and no exception text. Counted only from the day it was captured."""

    __tablename__ = "operational_metric_events"
    __table_args__ = (
        CheckConstraint(_in_list("event_type", OPERATIONAL_EVENT_TYPES), name="ck_ome_type"),
        CheckConstraint(_in_list("outcome", OPERATIONAL_OUTCOMES), name="ck_ome_outcome"),
        CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="ck_ome_duration"),
        Index("ix_ome_occurred", "occurred_at"),
        Index("ix_ome_type_time", "event_type", "occurred_at"),
        Index("ix_ome_subsystem_time", "subsystem", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(16))
    subsystem: Mapped[str] = mapped_column(String(24))
    operation: Mapped[str] = mapped_column(String(40))
    outcome: Mapped[str] = mapped_column(String(16))
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(24), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AIUsageFact(Base):
    """One CANONICAL AI usage unit (P10B-W10.12): one Agent run (cumulative, upserted) or one Practice operation. No prompt, answer, query, context or
    reasoning is ever stored. Unknown tokens/cost are NULL, never 0; cost is integer micro-USD. Deleted with the account (FK CASCADE)."""

    __tablename__ = "ai_usage_facts"
    __table_args__ = (
        UniqueConstraint("usage_key", name="uq_aiuf_usage_key"),
        CheckConstraint(_in_list("workflow", AI_USAGE_WORKFLOWS), name="ck_aiuf_workflow"),
        CheckConstraint(_in_list("cost_source", AI_USAGE_COST_SOURCES), name="ck_aiuf_cost_source"),
        CheckConstraint(_in_list("token_coverage", AI_USAGE_COVERAGE), name="ck_aiuf_token_cov"),
        CheckConstraint(_in_list("cost_coverage", AI_USAGE_COVERAGE), name="ck_aiuf_cost_cov"),
        CheckConstraint("model_calls >= 0", name="ck_aiuf_calls"),
        CheckConstraint("(input_tokens IS NULL OR input_tokens >= 0) AND (output_tokens IS NULL OR output_tokens >= 0) "
                        "AND (total_tokens IS NULL OR total_tokens >= 0)", name="ck_aiuf_tokens"),
        CheckConstraint("total_tokens IS NULL OR input_tokens IS NULL OR output_tokens IS NULL OR total_tokens = input_tokens + output_tokens",
                        name="ck_aiuf_total"),
        CheckConstraint("cost_usd_micros IS NULL OR cost_usd_micros >= 0", name="ck_aiuf_cost"),
        CheckConstraint("cost_source <> 'unavailable' OR cost_usd_micros IS NULL", name="ck_aiuf_unavailable_is_null"),
        Index("ix_aiuf_occurred", "occurred_at"),
        Index("ix_aiuf_workflow_time", "workflow", "occurred_at"),
        Index("ix_aiuf_model", "model_id"),
        Index("ix_aiuf_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    usage_key: Mapped[str] = mapped_column(String(80))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    workflow: Mapped[str] = mapped_column(String(12))
    operation: Mapped[str] = mapped_column(String(32))
    model_profile: Mapped[str | None] = mapped_column(String(12), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    model_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cost_source: Mapped[str] = mapped_column(String(12), default="unavailable", server_default="unavailable")
    token_coverage: Mapped[str] = mapped_column(String(8), default="unknown", server_default="unknown")
    cost_coverage: Mapped[str] = mapped_column(String(8), default="unknown", server_default="unknown")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


AI_OPERATION_WORKFLOWS = ("practice", "career")
AI_OPERATION_STATUSES = ("succeeded", "failed")
AI_ATTEMPT_COVERAGE = ("exact", "calls_only", "none")
AI_TOKEN_COVERAGE = ("known", "partial", "unknown")


class AIOperationEvent(Base):
    """One LOGICAL candidate AI operation (W12.4D-P2-A), distinct from the provider attempts it needed. ``provider_attempts`` counts every HTTP attempt
    where evidence exists (``attempt_coverage`` says how exact it is); tokens and cost are KNOWN only when the provider reported them (otherwise NULL,
    never 0). No prompt, answer, document, transcript, model response, credential or identity beyond the owning user id is stored. Deleted with the account
    (FK CASCADE). ``op_key`` is unique so a duplicated submission with the same idempotency key adds nothing."""

    __tablename__ = "ai_operation_events"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_aiop_key"),
        CheckConstraint(_in_list("workflow", AI_OPERATION_WORKFLOWS), name="ck_aiop_workflow"),
        CheckConstraint(_in_list("status", AI_OPERATION_STATUSES), name="ck_aiop_status"),
        CheckConstraint(_in_list("attempt_coverage", AI_ATTEMPT_COVERAGE), name="ck_aiop_attempt_cov"),
        CheckConstraint(_in_list("token_coverage", AI_TOKEN_COVERAGE), name="ck_aiop_token_cov"),
        CheckConstraint(_in_list("cost_source", AI_USAGE_COST_SOURCES), name="ck_aiop_cost_source"),
        CheckConstraint("provider_attempts IS NULL OR provider_attempts >= 0", name="ck_aiop_attempts"),
        CheckConstraint("calls_ok >= 0 AND calls_failed >= 0", name="ck_aiop_calls"),
        CheckConstraint("(input_tokens IS NULL OR input_tokens >= 0) AND (output_tokens IS NULL OR output_tokens >= 0) "
                        "AND (total_tokens IS NULL OR total_tokens >= 0)", name="ck_aiop_tokens"),
        CheckConstraint("cost_usd_micros IS NULL OR cost_usd_micros >= 0", name="ck_aiop_cost"),
        CheckConstraint("cost_source <> 'unavailable' OR cost_usd_micros IS NULL", name="ck_aiop_unavailable_is_null"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="ck_aiop_latency"),
        Index("ix_aiop_user_time", "user_id", "started_at"),
        Index("ix_aiop_workflow_time", "workflow", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    op_key: Mapped[str] = mapped_column(String(120))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workflow: Mapped[str] = mapped_column(String(12))
    operation: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(16), default="openrouter", server_default="openrouter")
    model_profile: Mapped[str | None] = mapped_column(String(12), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(12))
    failure_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_attempts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempt_coverage: Mapped[str] = mapped_column(String(10), default="none", server_default="none")
    calls_ok: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    calls_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    token_coverage: Mapped[str] = mapped_column(String(8), default="unknown", server_default="unknown")
    cost_usd_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cost_source: Mapped[str] = mapped_column(String(12), default="unavailable", server_default="unavailable")
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limit_observed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


QUOTA_RESERVATION_STATES = ("reserved", "committed", "released")


class UsageQuotaCounter(Base):
    """Consumed product-quota units for ONE user, feature and UTC period (W12.4D-P4-A). ``used`` is changed only by a conditional UPDATE inside the
    reservation transaction, so concurrent requests cannot exceed an allowance. Holds no candidate content. Deleted with the account (FK CASCADE)."""

    __tablename__ = "usage_quota_counters"
    __table_args__ = (
        UniqueConstraint("user_id", "feature", "period_start", name="uq_quota_counter"),
        CheckConstraint("used >= 0", name="ck_quota_counter_used"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    feature: Mapped[str] = mapped_column(String(32))
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    policy_version: Mapped[str] = mapped_column(String(24))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UsageQuotaReservation(Base):
    """One LOGICAL operation's claim on a quota unit (W12.4D-P4-A). ``op_key`` is unique, so a duplicate or retried submission never consumes twice.
    State transitions are reserved -> committed | released only. No candidate content; deleted with the account."""

    __tablename__ = "usage_quota_reservations"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_quota_reservation_key"),
        CheckConstraint(_in_list("state", QUOTA_RESERVATION_STATES), name="ck_quota_reservation_state"),
        Index("ix_quota_reservation_state_expiry", "state", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    op_key: Mapped[str] = mapped_column(String(120))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    feature: Mapped[str] = mapped_column(String(32))
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(10), default="reserved", server_default="reserved")
    policy_version: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


PACK_STATUSES = ("generating", "completed", "failed", "insufficient_evidence")


class PreparationPack(Base):
    """One generated Opportunity Preparation Pack revision (W12.4D-P5-A): an independent, candidate-owned ARTIFACT.

    ``content`` is the schema-validated structured Pack (sections with an evidence category per item, source provenance, assumptions); it never holds interview
    transcripts, feedback, reports, analytics snapshots, raw model output or prompts, so a stored Pack cannot bypass a history entitlement. ``op_key`` is unique
    (idempotency: a duplicate submission creates nothing). At most ONE ``generating`` row exists per user and opportunity (partial unique index), so a repeated
    or concurrent request cannot start a second expensive generation. The opportunity reference is SET NULL on delete so the Pack survives; the Pack is deleted
    with the account. ``failure_category`` is a bounded code, never raw output."""

    __tablename__ = "preparation_packs"
    __table_args__ = (
        UniqueConstraint("op_key", name="uq_pack_op_key"),
        CheckConstraint(_in_list("status", PACK_STATUSES), name="ck_pack_status"),
        Index("ix_pack_user_opp_created", "user_id", "opportunity_id", "created_at"),
        UniqueConstraint("user_id", "opportunity_id", "revision", name="uq_pack_revision"),
        Index("uq_pack_one_generating", "user_id", "opportunity_id", unique=True, sqlite_where=text("status = 'generating'"),
              postgresql_where=text("status = 'generating'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    op_key: Mapped[str] = mapped_column(String(120))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    opportunity_id: Mapped[int | None] = mapped_column(ForeignKey("opportunities.id", ondelete="SET NULL"), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(24), default="generating", server_default="generating")
    schema_version: Mapped[str] = mapped_column(String(16))
    content: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    generation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
# Global knowledge foundation (W P10C-A): governed source registry, taxonomy editions, canonical occupation graph and the geographic coverage matrix. Metadata and
# structure only: no occupation row, salary figure or external dataset is shipped by a migration, and nothing here changes a candidate-facing result.
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
KS_APPROVAL_STATES = ("discovered", "licensing_pending", "licensing_verified", "approved_for_ingestion", "approved_for_runtime_use", "restricted", "rejected", "superseded")
KS_LICENCE_STATUSES = ("unknown", "stated_unverified", "verified", "conflicting")
KS_TRI_STATES = ("unknown", "yes", "no")
KS_ORIGINS = ("unknown", "official_local", "official_api", "authorized_api", "authorised_manual", "synthetic_fixture")
KS_PRECEDENCE = ("unknown", "national_official_occupation_statistics", "national_public_employment_service", "eurostat_harmonised", "cedefop_intelligence",
                 "authorized_secondary", "insufficient_evidence")
KS_VALIDATION = ("unknown", "unvalidated", "engineering_draft", "human_reviewed")
KS_EVIDENCE_CLASSES = ("C1", "C2", "C3")
TAXONOMY_SCHEMES = ("esco", "isco", "onet_soc", "soc", "uk_soc", "kldb", "noc", "sinco", "cbo")
TAXONOMY_STATUSES = ("current", "historical", "deprecated", "unknown")
TAXONOMY_ACQUISITION = ("available_locally", "referenced_indirectly", "identified_externally", "not_acquired", "unverified")
OCC_STATUSES = ("active", "deprecated", "superseded")
IDENTIFIER_STATUSES = ("current", "deprecated", "unknown")
REL_TYPES = ("equivalent", "broader", "narrower", "related")
REL_BASES = ("source_provided", "curated_manual", "derived_rule")
MAPPING_STATUSES = ("verified", "partial", "ambiguous", "unsupported", "unknown")
QUALIFICATION_STATUSES = ("unqualified", "engineering_checked", "qualified")
COVERAGE_LEVELS = ("unsupported", "targeted", "source_identified", "data_available", "implemented", "qualified")
COVERAGE_GROUPS = ("eu27", "uk", "eea_non_eu", "switzerland", "us", "canada", "mexico", "brazil", "south_america_other")


class GlobalSource(Base):
    """One governed knowledge source in the registry (P10C-A). Unknown facts are stored as explicit ``unknown`` values or NULL, never guessed. Registry membership does
    not authorize anything: only ``approval_status`` does, through audited transitions. ``origin = synthetic_fixture`` can never become runtime evidence."""

    __tablename__ = "global_sources"
    __table_args__ = (
        UniqueConstraint("source_id", name="uq_global_source_id"),
        CheckConstraint(_in_list("approval_status", KS_APPROVAL_STATES), name="ck_gs_approval"),
        CheckConstraint(_in_list("licence_status", KS_LICENCE_STATUSES), name="ck_gs_licence_status"),
        CheckConstraint(_in_list("attribution_required", KS_TRI_STATES), name="ck_gs_attribution"),
        CheckConstraint(_in_list("redistribution", KS_TRI_STATES), name="ck_gs_redistribution"),
        CheckConstraint(_in_list("origin", KS_ORIGINS), name="ck_gs_origin"),
        CheckConstraint(_in_list("precedence_category", KS_PRECEDENCE), name="ck_gs_precedence"),
        CheckConstraint(_in_list("validation_status", KS_VALIDATION), name="ck_gs_validation"),
        CheckConstraint("evidence_class IS NULL OR evidence_class IN ('C1', 'C2', 'C3')", name="ck_gs_evidence_class"),
        CheckConstraint("origin <> 'synthetic_fixture' OR approval_status NOT IN ('approved_for_ingestion', 'approved_for_runtime_use')", name="ck_gs_synthetic_never_approved"),
        CheckConstraint("approval_status NOT IN ('approved_for_ingestion', 'approved_for_runtime_use') OR licence_status = 'verified'", name="ck_gs_approval_needs_licence"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64))
    publisher: Mapped[str | None] = mapped_column(String(200), nullable=True)
    dataset_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    dataset_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    geographies: Mapped[list] = mapped_column(JSON, default=list)
    languages: Mapped[list] = mapped_column(JSON, default=list)
    taxonomy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    evidence_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    publication_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference_period: Mapped[str | None] = mapped_column(String(64), nullable=True)
    update_cadence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    precedence_category: Mapped[str] = mapped_column(String(48), default="unknown", server_default="unknown")
    evidence_class: Mapped[str | None] = mapped_column(String(2), nullable=True)
    licence_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    licence_status: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    attribution_required: Mapped[str] = mapped_column(String(8), default="unknown", server_default="unknown")
    redistribution: Mapped[str] = mapped_column(String(8), default="unknown", server_default="unknown")
    origin: Mapped[str] = mapped_column(String(24), default="unknown", server_default="unknown")
    approval_status: Mapped[str] = mapped_column(String(32), default="discovered", server_default="discovered")
    operational_status: Mapped[str] = mapped_column(String(32), default="unknown", server_default="unknown")
    validation_status: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    retrieved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    superseded_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class GlobalSourceEvent(Base):
    """An audited approval-lifecycle transition of a source. Append-only by convention; no free text from untrusted sources is stored (the reason is operator-authored)."""

    __tablename__ = "global_source_events"
    __table_args__ = (CheckConstraint(_in_list("to_status", KS_APPROVAL_STATES), name="ck_gse_to_status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_row_id: Mapped[int] = mapped_column(ForeignKey("global_sources.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32))
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OccupationTaxonomy(Base):
    """A taxonomy NAMESPACE plus EDITION. A native code is only meaningful together with both, so identifiers and relationships always reference this row. An edition that
    is not recorded is stored as ``unknown`` (never invented). ``acquisition_status`` says whether the taxonomy data is actually held locally."""

    __tablename__ = "occupation_taxonomies"
    __table_args__ = (
        UniqueConstraint("scheme", "edition", name="uq_occupation_taxonomy"),
        CheckConstraint(_in_list("scheme", TAXONOMY_SCHEMES), name="ck_ot_scheme"),
        CheckConstraint(_in_list("status", TAXONOMY_STATUSES), name="ck_ot_status"),
        CheckConstraint(_in_list("acquisition_status", TAXONOMY_ACQUISITION), name="ck_ot_acquisition"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scheme: Mapped[str] = mapped_column(String(16))
    edition: Mapped[str] = mapped_column(String(32), default="unknown", server_default="unknown")
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="unknown", server_default="unknown")
    acquisition_status: Mapped[str] = mapped_column(String(24), default="not_acquired", server_default="not_acquired")
    code_pattern: Mapped[str | None] = mapped_column(String(120), nullable=True)
    geographies: Mapped[list] = mapped_column(JSON, default=list)
    source_row_id: Mapped[int | None] = mapped_column(ForeignKey("global_sources.id", ondelete="SET NULL"), nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(ForeignKey("occupation_taxonomies.id", ondelete="SET NULL"), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GraphOccupation(Base):
    """A node of the canonical occupation graph. ``occupation_key`` is the established ``ask4mo:occ:<hash>`` identity (``canonical_occupation_id``), independent of the
    display title; ``legacy_keys`` lists earlier keys that must keep resolving (for example identities derived from codes whose leading zero the legacy store lost)."""

    __tablename__ = "graph_occupations"
    __table_args__ = (
        UniqueConstraint("occupation_key", name="uq_graph_occupation_key"),
        CheckConstraint(_in_list("status", OCC_STATUSES), name="ck_go_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    occupation_key: Mapped[str] = mapped_column(String(64))
    canonical_label: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    legacy_keys: Mapped[list] = mapped_column(JSON, default=list)
    superseded_by_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GraphOccupationIdentifier(Base):
    """A native code of an occupation inside ONE taxonomy edition. ``(taxonomy, native_code)`` is unique, so a code is never globally unique and never collides across
    namespaces or editions."""

    __tablename__ = "graph_occupation_identifiers"
    __table_args__ = (
        UniqueConstraint("taxonomy_id", "native_code", name="uq_graph_identifier"),
        CheckConstraint(_in_list("status", IDENTIFIER_STATUSES), name="ck_gi_status"),
        Index("ix_graph_identifier_occupation", "occupation_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    occupation_id: Mapped[int] = mapped_column(ForeignKey("graph_occupations.id", ondelete="CASCADE"))
    taxonomy_id: Mapped[int] = mapped_column(ForeignKey("occupation_taxonomies.id", ondelete="RESTRICT"))
    native_code: Mapped[str] = mapped_column(String(64))
    native_label: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="current", server_default="current")
    source_ref: Mapped[str] = mapped_column(String(64), default="", server_default="")
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)


class GraphOccupationRelationship(Base):
    """A governed relationship between two occupation nodes. The type (equivalent, broader, narrower, related) is distinct from the mapping status (verified, partial,
    ambiguous, unsupported, unknown): RELATED is never EQUIVALENT, a VERIFIED mapping must name its source, and label similarity is not a permitted basis."""

    __tablename__ = "graph_occupation_relationships"
    __table_args__ = (
        UniqueConstraint("from_occupation_id", "to_occupation_id", "relationship_type", "source_ref", name="uq_graph_relationship"),
        CheckConstraint(_in_list("relationship_type", REL_TYPES), name="ck_gr_type"),
        CheckConstraint(_in_list("basis", REL_BASES), name="ck_gr_basis"),
        CheckConstraint(_in_list("mapping_status", MAPPING_STATUSES), name="ck_gr_status"),
        CheckConstraint(_in_list("qualification_status", QUALIFICATION_STATUSES), name="ck_gr_qualification"),
        CheckConstraint("from_occupation_id <> to_occupation_id", name="ck_gr_not_self"),
        CheckConstraint("mapping_status <> 'verified' OR (source_ref <> '' AND basis = 'source_provided')", name="ck_gr_verified_needs_source"),
        Index("ix_graph_relationship_to", "to_occupation_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    from_occupation_id: Mapped[int] = mapped_column(ForeignKey("graph_occupations.id", ondelete="CASCADE"))
    to_occupation_id: Mapped[int] = mapped_column(ForeignKey("graph_occupations.id", ondelete="CASCADE"))
    from_taxonomy_id: Mapped[int] = mapped_column(ForeignKey("occupation_taxonomies.id", ondelete="RESTRICT"))
    to_taxonomy_id: Mapped[int] = mapped_column(ForeignKey("occupation_taxonomies.id", ondelete="RESTRICT"))
    relationship_type: Mapped[str] = mapped_column(String(12))
    basis: Mapped[str] = mapped_column(String(16))
    mapping_status: Mapped[str] = mapped_column(String(12), default="unknown", server_default="unknown")
    qualification_status: Mapped[str] = mapped_column(String(20), default="unqualified", server_default="unqualified")
    source_ref: Mapped[str] = mapped_column(String(64), default="", server_default="")
    limitations: Mapped[str | None] = mapped_column(Text, nullable=True)
    superseded: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GeographyCoverage(Base):
    """Country-level coverage metadata. Targeted is not operational: every dimension carries one of six levels, and nothing here is QUALIFIED unless a qualification record
    exists. Language support is the set of languages the AVAILABLE SOURCES provide, independent of the product locales and never used to infer a country."""

    __tablename__ = "geography_coverage"
    __table_args__ = (
        UniqueConstraint("geography_code", name="uq_geography_coverage_code"),
        CheckConstraint(_in_list("coverage_group", COVERAGE_GROUPS), name="ck_gc_group"),
        CheckConstraint(_in_list("taxonomy_level", COVERAGE_LEVELS), name="ck_gc_taxonomy"),
        CheckConstraint(_in_list("crosswalk_level", COVERAGE_LEVELS), name="ck_gc_crosswalk"),
        CheckConstraint(_in_list("compensation_level", COVERAGE_LEVELS), name="ck_gc_compensation"),
        CheckConstraint(_in_list("outlook_level", COVERAGE_LEVELS), name="ck_gc_outlook"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    geography_code: Mapped[str] = mapped_column(String(8))
    label: Mapped[str] = mapped_column(String(80))
    coverage_group: Mapped[str] = mapped_column(String(24))
    taxonomy_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    crosswalk_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    compensation_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    outlook_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    source_languages: Mapped[list] = mapped_column(JSON, default=list)
    source_ids: Mapped[list] = mapped_column(JSON, default=list)
    limitations: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
# Multilingual occupation aliases and language coverage (P10C-B). Additive to the P10C-A graph; metadata and structure only. No alias, translation or salary figure is
# shipped by a migration, and nothing here changes a candidate-facing result.
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
ALIAS_TYPES = ("official_preferred", "official_alternative", "source_synonym", "recognized_title", "legacy_alias", "unknown")
ALIAS_OFFICIAL_TYPES = ("official_preferred", "official_alternative")
ALIAS_LANGUAGE_BASES = ("unknown", "source_declared", "source_file", "fixture_declared", "curated_manual")
ALIAS_STATUSES = ("current", "deprecated", "superseded")


class GraphOccupationAlias(Base):
    """A language-aware label of ONE occupation node. The original text is preserved exactly; ``normalized_text`` (diacritics kept) and ``folded_text`` (diacritics folded for Latin
    script only) are derived keys under ``normalization_version``. Language ``und`` means UNKNOWN and carries basis ``unknown``; a known language always names its evidence basis.
    Two occupations may share an alias; the same occupation may hold several aliases in one language. Uniqueness is per (occupation, normalized text, language, type, source,
    edition), so nothing forces distinct occupations to merge. An official alias type requires a source reference (database CHECK; the service additionally requires a registered
    source with a known origin)."""

    __tablename__ = "graph_occupation_aliases"
    __table_args__ = (
        UniqueConstraint("occupation_id", "normalized_text", "language", "alias_type", "source_ref", "edition_ref", name="uq_graph_alias"),
        CheckConstraint(_in_list("alias_type", ALIAS_TYPES), name="ck_ga_type"),
        CheckConstraint(_in_list("language_basis", ALIAS_LANGUAGE_BASES), name="ck_ga_language_basis"),
        CheckConstraint(_in_list("qualification_status", QUALIFICATION_STATUSES), name="ck_ga_qualification"),
        CheckConstraint(_in_list("status", ALIAS_STATUSES), name="ck_ga_status"),
        CheckConstraint("(language = 'und' AND language_basis = 'unknown') OR (language <> 'und' AND language_basis <> 'unknown')", name="ck_ga_language_evidence"),
        CheckConstraint("alias_type NOT IN ('official_preferred', 'official_alternative') OR source_ref <> ''", name="ck_ga_official_needs_source"),
        Index("ix_graph_alias_normalized", "normalized_text", "language"),
        Index("ix_graph_alias_folded", "folded_text"),
        Index("ix_graph_alias_occupation", "occupation_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    occupation_id: Mapped[int] = mapped_column(ForeignKey("graph_occupations.id", ondelete="CASCADE"))
    alias_text: Mapped[str] = mapped_column(String(300))
    normalized_text: Mapped[str] = mapped_column(String(300))
    folded_text: Mapped[str] = mapped_column(String(300))
    normalization_version: Mapped[str] = mapped_column(String(16))
    language: Mapped[str] = mapped_column(String(16), default="und", server_default="und")
    language_basis: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    script: Mapped[str | None] = mapped_column(String(16), nullable=True)
    alias_type: Mapped[str] = mapped_column(String(24), default="unknown", server_default="unknown")
    source_ref: Mapped[str] = mapped_column(String(64), default="", server_default="")
    taxonomy_id: Mapped[int | None] = mapped_column(ForeignKey("occupation_taxonomies.id", ondelete="RESTRICT"), nullable=True)
    edition_ref: Mapped[str] = mapped_column(String(64), default="", server_default="")
    qualification_status: Mapped[str] = mapped_column(String(20), default="unqualified", server_default="unqualified")
    status: Mapped[str] = mapped_column(String(12), default="current", server_default="current")
    context_terms: Mapped[list] = mapped_column(JSON, default=list)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LanguageCoverage(Base):
    """Language coverage, reported SEPARATELY from country coverage. UI support, taxonomy support, alias-data availability, alias qualification and resolver support are
    independent facts: a UI locale does not establish occupation data, and a language may have aliases without any qualified compensation data (or the reverse)."""

    __tablename__ = "language_coverage"
    __table_args__ = (
        UniqueConstraint("language", name="uq_language_coverage_language"),
        CheckConstraint(_in_list("taxonomy_level", COVERAGE_LEVELS), name="ck_lc_taxonomy"),
        CheckConstraint(_in_list("alias_data_level", COVERAGE_LEVELS), name="ck_lc_alias_data"),
        CheckConstraint(_in_list("resolver_level", COVERAGE_LEVELS), name="ck_lc_resolver"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    language: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(60))
    ui_supported: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    taxonomy_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    alias_data_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    alias_qualified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    resolver_level: Mapped[str] = mapped_column(String(16), default="targeted", server_default="targeted")
    source_ids: Mapped[list] = mapped_column(JSON, default=list)
    limitations: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
# Compensation V2 foundation (P10C-C). A governed, source-referenced evidence store BESIDE the V1 compensation store: nothing here is read by a candidate-facing path and no row is
# shipped by a migration. Money is stored EXACTLY as scaled integers (no floating point); a missing value is NULL with an explicit status, never zero.
# ---------------------------------------------------------------------------------------------------------------------------------------------------------------
COMP_PAY_PERIODS = ("hourly", "daily", "weekly", "monthly", "annual")
COMP_PAY_BASES = ("gross", "net", "unknown")
COMP_MEASURES = ("median", "mean", "percentile", "unknown")
COMP_VALUE_STATUSES = ("reported", "suppressed", "not_available")
COMP_OCC_LEVELS = ("detailed", "broad", "unknown")
COMP_GEO_LEVELS = ("national", "regional", "eu_aggregate", "unknown")
COMP_LINK_BASES = ("native_code_exact", "verified_crosswalk", "curated_manual")
COMP_EVIDENCE_CLASSES = ("C1", "C2", "C3")
COMP_RECORD_STATUSES = ("current", "superseded")
COMP_IMPORT_MODES = ("production", "fixture")
# P10C-D: what a published figure MEASURES and WHO it covers. Concepts are never combined; household income is not an occupation salary and is never stored as evidence.
COMP_EARNINGS_CONCEPTS = ("unknown", "individual_earnings", "employment_income", "wage_statistic", "household_income", "formal_sector_compensation")
COMP_POPULATION_SCOPES = ("unknown", "all_workers", "employees", "formal_sector", "full_time_employees")
COMP_EVIDENCE_METHODS = ("unknown", "survey", "administrative_records", "census", "other_documented")


class CompensationRecordV2Row(Base):
    """One source-referenced compensation measurement linked to a canonical occupation (P10C-C). Every constraint that can be a CHECK is one: a reported value is positive and exact, a
    missing value is NULL with a non-reported status, a percentile is only valid for the percentile measure, and a record always names its source."""

    __tablename__ = "compensation_v2_records"
    __table_args__ = (
        UniqueConstraint("record_key", name="uq_comp_v2_record_key"),
        UniqueConstraint("source_ref", "source_edition", "taxonomy_id", "native_code", "country", "region_key", "reference_year", "pay_period", "currency", "pay_basis", "measure",
                         "percentile", "data_vintage", "earnings_concept", "population_scope", "evidence_method", name="uq_comp_v2_natural_key"),
        CheckConstraint(_in_list("earnings_concept", COMP_EARNINGS_CONCEPTS), name="ck_cv2_earnings_concept"),
        CheckConstraint(_in_list("population_scope", COMP_POPULATION_SCOPES), name="ck_cv2_population_scope"),
        CheckConstraint(_in_list("evidence_method", COMP_EVIDENCE_METHODS), name="ck_cv2_evidence_method"),
        CheckConstraint("earnings_concept <> 'household_income'", name="ck_cv2_not_household_income"),
        CheckConstraint("length(currency) = 3", name="ck_cv2_currency"),
        CheckConstraint(_in_list("pay_period", COMP_PAY_PERIODS), name="ck_cv2_pay_period"),
        CheckConstraint(_in_list("pay_basis", COMP_PAY_BASES), name="ck_cv2_pay_basis"),
        CheckConstraint(_in_list("measure", COMP_MEASURES), name="ck_cv2_measure"),
        CheckConstraint(_in_list("value_status", COMP_VALUE_STATUSES), name="ck_cv2_value_status"),
        CheckConstraint(_in_list("occupation_level", COMP_OCC_LEVELS), name="ck_cv2_occ_level"),
        CheckConstraint(_in_list("geography_level", COMP_GEO_LEVELS), name="ck_cv2_geo_level"),
        CheckConstraint(_in_list("link_basis", COMP_LINK_BASES), name="ck_cv2_link_basis"),
        CheckConstraint(_in_list("evidence_class", COMP_EVIDENCE_CLASSES), name="ck_cv2_evidence_class"),
        CheckConstraint(_in_list("qualification_status", QUALIFICATION_STATUSES), name="ck_cv2_qualification"),
        CheckConstraint(_in_list("status", COMP_RECORD_STATUSES), name="ck_cv2_status"),
        CheckConstraint("amount_scale >= 0 AND amount_scale <= 6", name="ck_cv2_scale"),
        CheckConstraint("(value_status = 'reported' AND value_units IS NOT NULL AND value_units > 0) OR (value_status <> 'reported' AND value_units IS NULL)", name="ck_cv2_value_not_zero_or_invented"),
        CheckConstraint("(lower_units IS NULL AND upper_units IS NULL) OR (lower_units IS NOT NULL AND upper_units IS NOT NULL AND lower_units > 0 AND upper_units >= lower_units)", name="ck_cv2_bounds"),
        CheckConstraint("(measure = 'percentile' AND percentile > 0 AND percentile < 100) OR (measure <> 'percentile' AND percentile = 0)", name="ck_cv2_percentile"),
        CheckConstraint("source_ref <> '' AND source_edition <> '' AND native_code <> ''", name="ck_cv2_provenance_present"),
        CheckConstraint("reference_year >= 1900 AND reference_year <= 2200", name="ck_cv2_reference_year"),
        Index("ix_comp_v2_lookup", "occupation_id", "country", "reference_year"),
        Index("ix_comp_v2_source", "source_ref", "source_edition"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    record_key: Mapped[str] = mapped_column(String(64))
    occupation_id: Mapped[int] = mapped_column(ForeignKey("graph_occupations.id", ondelete="RESTRICT"))
    taxonomy_id: Mapped[int] = mapped_column(ForeignKey("occupation_taxonomies.id", ondelete="RESTRICT"))
    native_code: Mapped[str] = mapped_column(String(64))
    occupation_level: Mapped[str] = mapped_column(String(10), default="unknown", server_default="unknown")
    link_basis: Mapped[str] = mapped_column(String(24), default="native_code_exact", server_default="native_code_exact")
    country: Mapped[str] = mapped_column(String(8))
    region_key: Mapped[str] = mapped_column(String(80), default="", server_default="")
    geography_level: Mapped[str] = mapped_column(String(14), default="unknown", server_default="unknown")
    currency: Mapped[str] = mapped_column(String(3))
    pay_period: Mapped[str] = mapped_column(String(10))
    pay_basis: Mapped[str] = mapped_column(String(10), default="unknown", server_default="unknown")
    measure: Mapped[str] = mapped_column(String(12), default="unknown", server_default="unknown")
    percentile: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    earnings_concept: Mapped[str] = mapped_column(String(28), default="unknown", server_default="unknown")
    population_scope: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    evidence_method: Mapped[str] = mapped_column(String(24), default="unknown", server_default="unknown")
    value_status: Mapped[str] = mapped_column(String(14), default="reported", server_default="reported")
    amount_scale: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    value_units: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    lower_units: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    upper_units: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bounds_semantic: Mapped[str] = mapped_column(String(24), default="unknown", server_default="unknown")
    source_ref: Mapped[str] = mapped_column(String(64))
    source_edition: Mapped[str] = mapped_column(String(64))
    publisher: Mapped[str | None] = mapped_column(String(200), nullable=True)
    dataset_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reference_year: Mapped[int] = mapped_column(Integer)
    reference_period: Mapped[str | None] = mapped_column(String(32), nullable=True)
    publication_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    data_vintage: Mapped[str] = mapped_column(String(32), default="", server_default="")
    evidence_class: Mapped[str] = mapped_column(String(2))
    precedence_category: Mapped[str] = mapped_column(String(40))
    qualification_status: Mapped[str] = mapped_column(String(20), default="unqualified", server_default="unqualified")
    status: Mapped[str] = mapped_column(String(12), default="current", server_default="current")
    limitations: Mapped[str | None] = mapped_column(Text, nullable=True)
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("compensation_import_batches.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompensationImportBatch(Base):
    """Audit record of one compensation import (P10C-C): which source and edition, in which mode, what was added, what already existed and why rows were rejected (reason codes and
    counts only: no source row content)."""

    __tablename__ = "compensation_import_batches"
    __table_args__ = (
        UniqueConstraint("batch_key", name="uq_comp_import_batch_key"),
        CheckConstraint(_in_list("mode", COMP_IMPORT_MODES), name="ck_cib_mode"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_key: Mapped[str] = mapped_column(String(64))
    source_ref: Mapped[str] = mapped_column(String(64))
    source_edition: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(12))
    records_added: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    records_existing: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rows_rejected: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rejection_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    transformation: Mapped[str | None] = mapped_column(String(300), nullable=True)
    actor_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def make_engine(database_url: str) -> Engine:
    """Create an engine; SQLite needs cross-thread access for Streamlit."""
    connect_args = {}
    if database_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    return create_engine(database_url, future=True, connect_args=connect_args)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_db(engine: Engine, *, force: bool = False) -> None:
    """Create tables for local SQLite development/tests.

    Production databases (non-SQLite) are schema-owned by Alembic — run
    ``alembic upgrade head``. This never silently creates or alters a production
    schema via ``create_all``; pass ``force=True`` only for a deliberate,
    non-production bootstrap.
    """
    if force or engine.dialect.name == "sqlite":
        Base.metadata.create_all(engine)
        # Bootstrap schema (no Alembic): seed the two real plan versions the migration would have seeded.
        from src.entitlements import seed_default_plans

        with sessionmaker(bind=engine, expire_on_commit=False, future=True)() as s:
            seed_default_plans(s)
            s.commit()


# --- P10B-W10.13: append-only audit/incident history, incidents, alerts, role-change requests ---------------------------------------------

INCIDENT_SEVERITIES = ("low", "medium", "high", "critical")
INCIDENT_STATUSES = ("open", "investigating", "monitoring", "resolved", "closed")
INCIDENT_SERVICES = ("authentication", "agent", "practice", "research", "documents", "integrations", "knowledge", "jobs",
                     "billing", "privacy", "admin", "platform")
ALERT_CATEGORIES = ("auth_failure_burst", "admin_access_denied_burst", "job_failed",
                    # 02A (migration 0040): knowledge health, derived from the environment guard (src/knowledge_admin/alerts.py)
                    "knowledge_collection_lost", "knowledge_source_files_missing", "knowledge_identity_mismatch", "knowledge_embedding_mismatch",
                   # 05C (migration 0045): operational health derived by src/ops (API, worker, queue, indexing, provider, quota reaper, AI budget)
                   "api_error_rate_high", "worker_unhealthy", "job_queue_backlog", "indexing_stalled", "provider_unhealthy", "quota_reaper_stale", "ai_budget_attention")
ALERT_SEVERITIES = ("low", "medium", "high", "critical")
ALERT_STATES = ("active", "acknowledged", "resolved")
ROLE_REQUEST_STATUSES = ("pending", "applied", "rejected", "cancelled", "stale")


def append_only_trigger_ddl(table: str, dialect: str) -> list[str]:
    """DDL for DB-level append-only protection of ``table`` (P10B-W10.13). DELETE is rejected. UPDATE is rejected unless the ONLY change is
    ``actor_user_id`` going from a value to NULL (the FK ``ON DELETE SET NULL`` account-deletion anonymisation). Not tamper-proof against a
    database owner/superuser, who can drop the trigger; production DBA privileges remain a deployment responsibility."""
    cols = ("id", "event_type", "target_type", "target_id", "result", "request_id", "context", "created_at") if table == "audit_events" else None
    if table == "incident_events":
        cols = ("id", "incident_id", "action", "prior_status", "new_status", "request_id", "meta", "created_at")
    assert cols is not None
    msg = f"{table} is append-only"
    if dialect == "sqlite":
        same = " AND ".join(f"NEW.{c} IS OLD.{c}" for c in cols)
        return [
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_delete BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT, '{msg}'); END",
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_update BEFORE UPDATE ON {table} "
            f"WHEN NOT ({same} AND NEW.actor_user_id IS NULL AND OLD.actor_user_id IS NOT NULL) BEGIN SELECT RAISE(ABORT, '{msg}'); END",
        ]
    if dialect == "postgresql":
        # JSON columns have no equality operator in PostgreSQL, so compare their text form.
        parts = []
        for c in cols:
            parts.append(f"NEW.{c}::text IS NOT DISTINCT FROM OLD.{c}::text" if c in ("context", "meta") else f"NEW.{c} IS NOT DISTINCT FROM OLD.{c}")
        same = " AND ".join(parts)
        return [
            f"CREATE OR REPLACE FUNCTION {table}_guard() RETURNS trigger AS $$ BEGIN "
            f"IF TG_OP = 'DELETE' THEN RAISE EXCEPTION '{msg}'; END IF; "
            f"IF NOT ({same} AND NEW.actor_user_id IS NULL AND OLD.actor_user_id IS NOT NULL) THEN RAISE EXCEPTION '{msg}'; END IF; "
            f"RETURN NEW; END; $$ LANGUAGE plpgsql",
            f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}",
            f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION {table}_guard()",
        ]
    return []


def append_only_trigger_drop_ddl(table: str, dialect: str) -> list[str]:
    if dialect == "sqlite":
        return [f"DROP TRIGGER IF EXISTS trg_{table}_no_delete", f"DROP TRIGGER IF EXISTS trg_{table}_no_update"]
    if dialect == "postgresql":
        return [f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}", f"DROP FUNCTION IF EXISTS {table}_guard()"]
    return []


class AdminIncident(Base):
    """An operator-authored incident (P10B-W10.13). INTERNAL operational metadata only: never populated from candidate content; no candidate list."""

    __tablename__ = "admin_incidents"
    __table_args__ = (
        CheckConstraint(_in_list("severity", INCIDENT_SEVERITIES), name="ck_incident_severity"),
        CheckConstraint(_in_list("status", INCIDENT_STATUSES), name="ck_incident_status"),
        CheckConstraint(_in_list("affected_service", INCIDENT_SERVICES), name="ck_incident_service"),
        CheckConstraint("affected_user_estimate IS NULL OR affected_user_estimate >= 0", name="ck_incident_estimate"),
        CheckConstraint("revision >= 0", name="ck_incident_revision"),
        CheckConstraint("(status IN ('resolved','closed') AND resolved_at IS NOT NULL) OR (status NOT IN ('resolved','closed') AND resolved_at IS NULL)",
                        name="ck_incident_resolved_at"),
        Index("ix_incident_status_updated", "status", "updated_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(160))
    severity: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    affected_service: Mapped[str] = mapped_column(String(24))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_admin_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    affected_user_estimate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    root_cause: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    remediation: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class AdminIncidentEvent(Base):
    """Append-only incident history (P10B-W10.13). One row per mutation; no free text; DB triggers reject UPDATE/DELETE (except actor anonymisation)."""

    __tablename__ = "incident_events"
    __table_args__ = (Index("ix_incident_events_incident", "incident_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("admin_incidents.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(32))
    prior_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdminIncidentTicket(Base):
    """A link from an incident to a support ticket by identifier only (P10B-W10.13). No ticket content is stored or copied."""

    __tablename__ = "incident_tickets"
    __table_args__ = (UniqueConstraint("incident_id", "ticket_id", name="uq_incident_ticket"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("admin_incidents.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("support_tickets.id", ondelete="CASCADE"), index=True)
    linked_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdminNotification(Base):
    """A durable IN-APP Admin alert (P10B-W10.13). Code-defined category and title; no arbitrary payload; deduplicated by a stable key."""

    __tablename__ = "admin_notifications"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_admin_notification_dedupe"),
        CheckConstraint(_in_list("category", ALERT_CATEGORIES), name="ck_notification_category"),
        CheckConstraint(_in_list("severity", ALERT_SEVERITIES), name="ck_notification_severity"),
        CheckConstraint(_in_list("state", ALERT_STATES), name="ck_notification_state"),
        CheckConstraint("revision >= 0", name="ck_notification_revision"),
        CheckConstraint("occurrence_count >= 1", name="ck_notification_occurrences"),
        CheckConstraint("last_seen_at >= first_seen_at", name="ck_notification_seen"),
        Index("ix_notification_state_seen", "state", "last_seen_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    category: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(12))
    dedupe_key: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(14), default="active", server_default="active")
    source_type: Mapped[str] = mapped_column(String(24))
    source_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(120))
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class AdminRoleChangeRequest(Base):
    """A governed platform-role change (P10B-W10.13): requested by one Admin, applied only when a DIFFERENT authorised Admin approves. The target
    may be neither requester nor approver. The role is applied in the same transaction as the approval and its audit row."""

    __tablename__ = "admin_role_change_requests"
    __table_args__ = (
        CheckConstraint(_in_list("status", ROLE_REQUEST_STATUSES), name="ck_role_request_status"),
        CheckConstraint("revision >= 0", name="ck_role_request_revision"),
        CheckConstraint("approver_user_id IS NULL OR requester_user_id IS NULL OR approver_user_id <> requester_user_id", name="ck_role_request_distinct"),
        CheckConstraint("requester_user_id IS NULL OR requester_user_id <> target_user_id", name="ck_role_request_not_self"),
        Index("ix_role_request_status", "status", "requested_at"),
        Index("uq_role_request_one_pending", "target_user_id", unique=True, sqlite_where=text("status = 'pending'"),
              postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    target_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    before_role: Mapped[str] = mapped_column(String(32))
    requested_role: Mapped[str] = mapped_column(String(32))
    requester_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approver_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    reason: Mapped[str] = mapped_column(String(200))
    decision_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


# --- 04E invitation-only private beta registration (REQ-BETA-01) -------------------------------------------------------------------------------
REGISTRATION_INVITATION_STATES = ("pending", "redeemed", "expired", "revoked")  # DERIVED from the timestamps below (never stored, so they cannot disagree)


class RegistrationInvitation(Base):
    """A single-use, expiring, revocable invitation to REGISTER (private beta, 04E).

    The plaintext code exists only in the response that issued it. This row holds ONLY ``code_hash`` (SHA-256 of a 256-bit random code), so a database read never
    yields a usable credential. State is derived from the timestamps: ``revoked_at`` set = revoked; ``redeemed_at`` set = redeemed; ``expires_at`` in the past =
    expired; otherwise pending. Redemption is ONE conditional UPDATE (``redeemed_at IS NULL AND revoked_at IS NULL AND expires_at > now``) executed in the SAME
    transaction as the account insert, so concurrent redemption yields exactly one success and a failed registration never burns a code.
    ``email_hash`` (optional binding) is a salted SHA-256 of the normalised address, ``email_hint`` a masked display form for Admin. Account deletion clears
    ``redeemed_by_user_id`` (and the email binding of a redeemed row); the consumed row stays as an anonymous record so a code can never be replayed.
    """

    __tablename__ = "registration_invitations"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_registration_invitations_code_hash"),
        Index("ix_registration_invitations_expires", "expires_at"),
        CheckConstraint("expires_at > created_at", name="ck_registration_invitations_expiry"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    email_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email_hint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    issued_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    redeemed_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


def _install_append_only(table_obj, table_name: str) -> None:
    """Install the append-only triggers whenever the table is created through ``create_all`` (dev/test); migrations issue the same DDL."""
    from sqlalchemy import DDL, event

    for dialect in ("sqlite", "postgresql"):
        for stmt in append_only_trigger_ddl(table_name, dialect):
            event.listen(table_obj, "after_create", DDL(stmt.replace("%", "%%")).execute_if(dialect=dialect))


_install_append_only(AuditEvent.__table__, "audit_events")
_install_append_only(AdminIncidentEvent.__table__, "incident_events")


# --- 05C: production AI budget governor (migration 0044_ai_budget_ledger) ---------------------------------------------------------------
AI_BUDGET_ENTRY_STATES = ("reserved", "settled", "rejected", "unknown")


class AiBudgetControl(Base):
    """One atomic counter row of the AI budget governor (``src/llm/budget``). ``scope_key`` is ``global`` (the kill switch), ``class:<budget class>`` or
    ``cat:<budget class>:<category>``. ``held_micro_usd`` is settled actual cost + open reservations at their WORST case + unknown outcomes at their worst case, in integer
    micro-USD; it is advanced ONLY by one conditional UPDATE (``held + worst <= stop``), which is what makes admission multi-process safe on PostgreSQL and SQLite."""

    __tablename__ = "ai_budget_controls"
    __table_args__ = (CheckConstraint("held_micro_usd >= 0", name="ck_aibc_held"), CheckConstraint("requests >= 0", name="ck_aibc_requests"))

    scope_key: Mapped[str] = mapped_column(String(96), primary_key=True)
    held_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    requests: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    killed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    kill_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AiBudgetEntry(Base):
    """One provider call recorded by the governor. Holds NO prompt, response text, key, user identifier or provider message: only the budget class and category, the model id,
    a content-free request fingerprint (SHA-256), money in integer micro-USD and tokens/latency. Unknown tokens and costs stay NULL, never 0."""

    __tablename__ = "ai_budget_entries"
    __table_args__ = (
        CheckConstraint("state IN ('reserved','settled','rejected','unknown')", name="ck_aibe_state"),
        CheckConstraint("reserved_micro_usd >= 0", name="ck_aibe_reserved"),
        Index("ix_aibe_class_state", "budget_class", "state"),
        Index("ix_aibe_fingerprint", "fingerprint", "created_ts"),
        Index("uq_aibe_inflight_fingerprint", "fingerprint", unique=True, sqlite_where=text("state = 'reserved'"), postgresql_where=text("state = 'reserved'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_ts: Mapped[float] = mapped_column(Float)
    settled_ts: Mapped[float | None] = mapped_column(Float, nullable=True)
    budget_class: Mapped[str] = mapped_column(String(24))
    category: Mapped[str] = mapped_column(String(24))
    operation: Mapped[str] = mapped_column(String(48))
    model: Mapped[str] = mapped_column(String(160))
    endpoint: Mapped[str] = mapped_column(String(24))
    fingerprint: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(12), default="reserved")
    reserved_micro_usd: Mapped[int] = mapped_column(BigInteger)
    committed_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    est_cost_micro_usd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    provider_cost_micro_usd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)


# 05E: allow-list enforcement for audit and incident context (one choke point for every write path).
from src import audit_allowlist as _audit_allowlist  # noqa: E402

_audit_allowlist.install(AuditEvent, AdminIncidentEvent)
