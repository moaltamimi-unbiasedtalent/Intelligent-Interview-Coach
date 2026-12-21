"""Interview Practice routes over InterviewApplicationService + the DURABLE session store.

The full candidate lifecycle is exposed: create (→ strategy + first question), read
state, submit an answer, advance/complete, Deep Dive (start/answer/next/return),
error recovery, generate/fetch the report, list resumable sessions, and delete.

In-progress state is DURABLE (Sprint 4 Phase 10): it is loaded from and saved to the
``interview_sessions`` table around the unchanged ``SessionManager`` state machine, so
a browser refresh or a backend restart never loses an interview. No interview
business logic, scoring, question generation or state transitions are re-implemented
here — the routes are a thin HTTP boundary over the application service + store.

Concurrency: every state-changing operation saves with optimistic concurrency; a
stale write (another tab/worker) surfaces as HTTP 409, and a provider-backed
operation already in flight is rejected rather than duplicated.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response

from src import constants
from src.ai_protection import ai_operation
from src.api.coded_errors import CodedHTTPException
from src.api.dependencies import (
    get_agent_service,
    get_history_access_policy,
    get_model_profile_policy,
    get_app_config,
    get_current_user_id,
    get_interview_service,
    get_repository,
    get_session_store,
)
from src.documents.repository import STORY_BLOCK_CLOSE, STORY_BLOCK_OPEN
from src.api.schemas.interview import (
    ActiveSessionsResponse,
    ActiveSessionSummary,
    AnswerRequest,
    CreateInterviewRequest,
    DeepDiveRequest,
    DeepDiveStateOut,
    InterviewOptionsResponse,
    InterviewStateResponse,
    PreparationContextIn,
    QuestionOut,
    ReportResponse,
)
from src.application import history_service, practice_attempt_service as attempts
from src.api.schemas.interview import AttemptRetirement, PracticeAdmission, PracticeAttemptStatus, PracticeDiscovery
from src.application.history_access import HistoryNotAvailableError
from src.application.model_profile_access import PRACTICE_DEFAULT_PROFILE
from src.llm.models import effective_interview_profile, model_id
from src.application.errors import (
    ConflictError,
    ConfigurationError,
    MissingHandoffConfigError,
    UnavailableServiceError,
    ValidationError,
)
from src.application.interview_service import InterviewApplicationService
from src.interview.session_repository import (
    DurableInterviewSessionStore,
    OperationInProgressError,
    SessionConflictError,
    SessionNotFoundError,
    SetupInProgressError,
    SetupOutcomeUncertainError,
)
from src.session_manager import SessionManager, SessionState

router = APIRouter(prefix="/interviews", tags=["interviews"])
_STORE_ERRORS = (SessionNotFoundError, OperationInProgressError, SessionConflictError, SetupOutcomeUncertainError)

_MAX_IDEMPOTENCY_KEY = 200
_AGENT_HANDOFF_KEY_PREFIX = "agent-handoff:"
# 04A: story text copied into a session is wrapped in these markers (see src/documents/repository.py) so its use is attributed and a story delete can strip it.
_STORY_MARK = re.compile(r"\[\[STORY (\d+) BEGIN\]\]")

# States from which a fresh interview setup may still be (re)generated on an
# idempotent retry of a create that stopped halfway (§14) — never resets a real one.
_INCOMPLETE_SETUP = SessionState.SETUP


# --- config building (unchanged behaviour) ----------------------------------


def _build_configuration(body: CreateInterviewRequest):
    from pydantic import ValidationError as PydanticValidationError

    from src.integration import handoff
    from src.integration.models import PreparationContext
    from src.models import InterviewConfiguration

    if body.configuration is not None:
        raw = body.configuration.model_dump()
        # These are resolved SERVER-side into job_description/candidate_background (owner-scoped);
        # they are not domain-config fields, so strip them before building the domain object.
        raw.pop("job_description_document_id", None)
        raw.pop("use_candidate_evidence", None)
        raw.pop("story_ids", None)
        raw.pop("confirm_story_use", None)
    elif body.preparation_context is not None:
        pc = PreparationContext(**body.preparation_context.model_dump())
        store: dict = {}
        handoff.store_context(store, pc)
        prefill = handoff.interview_prefill(store)
        industry = (prefill.get("industry") or body.industry_or_sector or "").strip()
        career_level = (prefill.get("career_level") or body.career_level or "").strip()
        if not industry or not career_level:
            # SPECIFIC case (stable code): the context genuinely lacks these fields, so
            # the Coach UI can ask for exactly them. Distinct from any other invalid
            # configuration below, which must NOT be treated as "missing handoff config".
            raise MissingHandoffConfigError(
                "Add the missing industry and career level to start practice.")
        raw = {
            "target_role": prefill["target_role"],
            "industry_or_sector": industry,
            "career_level": career_level,
            "interview_types": body.interview_types,
            "interviewer_persona": body.interviewer_persona,
            "difficulty": prefill.get("difficulty") or body.difficulty,
            "response_detail": body.response_detail,
            "job_description": prefill.get("job_description") or None,
            "candidate_background": prefill.get("candidate_background") or None,
            "company_context": prefill.get("company_context") or None,
            "conversation_language": body.conversation_language or None,
        }
        if body.number_of_questions is not None:
            raw["number_of_questions"] = body.number_of_questions
    else:
        raise ValidationError("Provide either 'configuration' or 'preparation_context'.")
    raw = {k: v for k, v in raw.items() if v is not None}
    try:
        return InterviewConfiguration(**raw)
    except PydanticValidationError as exc:
        # A safe, actionable message — never the raw Pydantic detail (which can name
        # private field paths/content). The handoff projection is already bounded to the
        # Interview limits, so a valid approved context reaches here cleanly; this guards
        # genuinely invalid input (e.g. a career level outside the taxonomy).
        raise ValidationError(
            "We couldn't set up practice from these details. Please review the "
            "industry and career level and try again.") from exc


# --- governed document / evidence context (P10B Wave 4) ----------------------


def _compose_evidence_background(evidence_svc, user_id: int) -> str:
    """Compose a bounded candidate-background summary from APPROVED evidence only.

    Uses EvidenceAccessService, so ONLY accepted/edited claims and safe/verified stories are
    included — never pending/rejected/source-revoked/model-suggested items, and never the raw
    uploaded document. Owner-scoped (trusted user_id). The result is treated as untrusted DATA
    downstream (screened by the interview service before any prompt)."""
    lines: list[str] = []
    for c in evidence_svc.approved_claims(user_id)[:25]:
        text = (c.get("display_text") or c.get("text") or "").strip()
        if text:
            lines.append(f"- {text}")
    for s in evidence_svc.evidence_stories(user_id)[:10]:
        title = (s.get("title") or "").strip()
        result = (s.get("result") or "").strip()
        if title:
            # 04A: marked so deleting the story can strip exactly this line from the session again (and so its use is attributed).
            body = f"- {title}: {result}" if result else f"- {title}"
            lines.append(f"{STORY_BLOCK_OPEN.format(id=s['id'])}{body}{STORY_BLOCK_CLOSE.format(id=s['id'])}")
    return "\n".join(lines)[: constants.MAX_CANDIDATE_BACKGROUND_CHARS].strip()


def _apply_governed_context(configuration, body: CreateInterviewRequest, *, user_id: int, request: Request, session_factory=None):
    """Resolve candidate-selected private context into the config's governed, injection-screened
    text fields — SERVER-side and owner-scoped (P10B Wave 4). A selected JD document id becomes
    ``job_description`` (its stored text, re-parsed via the one governed pipeline); an opt-in to
    candidate evidence becomes ``candidate_background`` from APPROVED evidence only. A foreign or
    missing id resolves to no context (never another user's data), and an explicit pasted value
    already present is never overwritten. Raw document text never travels via the client.

    The document/evidence services are built lazily, ONLY when context is actually requested, so
    a plain create (no selected document/evidence) needs neither service."""
    cfg = body.configuration
    if cfg is None or (cfg.job_description_document_id is None and not cfg.use_candidate_evidence and not cfg.story_ids):
        return configuration

    from src.api.dependencies import get_document_store, get_ocr_engine, get_repository
    from src.application.documents_service import DocumentsApplicationService
    from src.application.evidence_access_service import EvidenceAccessService
    from src.documents.repository import DocumentRepository, StoryRepository

    sf = session_factory or get_repository(request).session_factory
    docs_svc = DocumentsApplicationService(
        repo=DocumentRepository(sf), stories=StoryRepository(sf),
        store=get_document_store(request), ocr=get_ocr_engine(request),
    )
    evidence_svc = EvidenceAccessService(documents=DocumentRepository(sf), stories=StoryRepository(sf))

    updates: dict = {}
    if cfg.job_description_document_id is not None and not (configuration.job_description or "").strip():
        text = docs_svc.extracted_text(
            user_id=user_id, document_id=cfg.job_description_document_id,
            max_chars=constants.MAX_JOB_DESCRIPTION_CHARS,
        )
        if text:
            updates["job_description"] = text
    if cfg.use_candidate_evidence and not (configuration.candidate_background or "").strip():
        summary = _compose_evidence_background(evidence_svc, user_id)
        if summary:
            updates["candidate_background"] = summary
    if cfg.story_ids:
        # 04A: stories enter a session only by the candidate's explicit, per-story selection AND consent. All-or-nothing: one bad id refuses the request.
        from src.application.stories_service import compose_story_blocks

        if not cfg.confirm_story_use:
            raise ValidationError("Confirm that you want the selected stories used in this practice session.")
        chosen = StoryRepository(sf).usable_by_ids(user_id, list(dict.fromkeys(cfg.story_ids)))
        if chosen is None:
            raise ValidationError("One or more selected stories are not available.")
        blocks = compose_story_blocks(chosen, max_chars=constants.MAX_CANDIDATE_BACKGROUND_CHARS - 600)
        rest = (updates.get("candidate_background") or configuration.candidate_background or "").strip()
        room = constants.MAX_CANDIDATE_BACKGROUND_CHARS - len(blocks) - 2
        updates["candidate_background"] = (blocks + ("\n\n" + rest[:room] if rest and room > 0 else "")).strip()
    return configuration.model_copy(update=updates) if updates else configuration


def _resolve_coaching_default(configuration, *, user_id: int, request: Request):
    """Default the interview's coaching TONE from the candidate's account preference when the
    request did not set one (P10B Wave 2). Owner-scoped; best-effort (any lookup failure leaves
    the default balanced/no-directive). Coaching tone affects only feedback wording, never scoring."""
    if (getattr(configuration, "coaching_style", "") or "").strip():
        return configuration
    try:
        from src.api.dependencies import get_repository
        from src.auth_repository import AccountRepository

        account = AccountRepository(get_repository(request).session_factory).get_account(user_id)
        style = getattr(account, "coaching_style", "") if account else ""
    except Exception:  # noqa: BLE001 - coaching tone is supplemental; never block a create
        style = ""
    return configuration.model_copy(update={"coaching_style": style}) if style else configuration


# --- safe response builders --------------------------------------------------


def _eval_out(evaluation) -> dict | None:
    return evaluation.model_dump() if evaluation is not None else None


def _deep_dive_state(session: SessionManager) -> DeepDiveStateOut | None:
    data = session.data
    if not data.branch_active and not data.branch_questions:
        return None
    current = None
    if data.state == SessionState.BRANCH_AWAITING_ANSWER and data.branch_questions:
        bq = data.branch_questions[-1]
        current = {
            "branch_id": bq.branch_id,
            "parent_question_id": bq.parent_question_id,
            "question": bq.question,
            "branch_mode": bq.branch_mode,
            "focus_area": bq.focus_area,
            "difficulty": bq.difficulty,
            "depth": bq.depth,
        }
    last_eval = data.branch_evaluations[-1] if data.branch_evaluations else None
    return DeepDiveStateOut(
        active=bool(data.branch_active),
        mode=data.branch_mode,
        depth=int(data.branch_depth or 0),
        max_depth=constants.MAX_BRANCH_DEPTH,
        parent_question_id=data.branch_parent_question_id,
        current_branch_question=current,
        last_branch_evaluation=_eval_out(last_eval),
        can_go_deeper=session.can_go_deeper(),
    )


def _state(session_id: str, session: SessionManager,
           last_evaluation: dict | None = None) -> InterviewStateResponse:
    data = session.data
    state_value = getattr(data.state, "value", str(data.state))
    current = None
    if data.state == SessionState.AWAITING_ANSWER and data.questions:
        q = data.questions[-1]
        current = QuestionOut(
            question_id=q.question_id, question=q.question,
            question_type=q.question_type, competency=q.competency,
            difficulty=q.difficulty)
    planned = data.config.number_of_questions if data.config else None
    return InterviewStateResponse(
        session_id=session_id,
        state=state_value,
        question_number=data.current_question_number,
        questions_planned=planned,
        current_question=current,
        report_available=data.report is not None,
        last_evaluation=last_evaluation,
        target_role=(data.config.target_role if data.config else None),
        deep_dive=_deep_dive_state(session),
        error=data.error,
        error_recoverable=(data.state == SessionState.ERROR and data.previous_state is not None),
        error_code=(data.error_code if data.state == SessionState.ERROR else None),
        cumulative_cost_usd=round(float(data.cumulative_cost_usd or 0.0), 6),
    )


# --- store-error translation -------------------------------------------------


def _load(store: DurableInterviewSessionStore, session_id: str, user_id: int) -> SessionManager:
    try:
        return store.load_state(session_id, user_id)
    except SessionNotFoundError:
        raise ValidationError("Unknown interview session.") from None
    except (OperationInProgressError, SetupOutcomeUncertainError) as exc:
        raise _translate_store_error(exc) from None


def _guard_completed_history(session: SessionManager, user_id: int, policy, repo) -> None:
    """W12.4D-P2-B: a COMPLETED, saved session whose history record lies outside the caller's window must not be readable or extendable through the
    session routes (they would otherwise be a second door to the same restricted content). Draft and active sessions have no saved history record and are
    never affected: the candidate can always continue their own active interview. No-op while the rollout gate is disabled."""
    saved = getattr(session.data, "saved_report_id", None)
    if saved is None:
        return
    window = policy.window_for(user_id)
    if window is not None and repo.is_restricted(user_id, int(saved), window):
        raise HistoryNotAvailableError()


def _guard_session_profile(session: SessionManager, user_id: int, model_policy) -> None:
    """W12.4D-P2-C (owner decision A): a Practice session keeps the profile it was created with, and a provider-backed step may only run if the caller's CURRENT
    entitlement still authorizes that profile. A former Premium account therefore cannot keep making Balanced or Advanced calls, and Basic accounts need Fast. The
    session is never silently switched to another model (that would change quality mid-session without the candidate knowing): the step is refused with a controlled
    403, nothing is persisted, and stored sessions, answers and history stay intact and readable. No-op while the rollout gate is disabled (existing Balanced behaviour)."""
    settings = getattr(session.data, "settings", None)
    if settings is None:
        return
    model_policy.assert_authorized(user_id, effective_interview_profile(settings.model).value)


def _translate_store_error(exc: Exception) -> Exception:
    if isinstance(exc, SetupOutcomeUncertainError):
        return CodedHTTPException(409, "practice_setup_outcome_uncertain",
                                 "The outcome of this practice setup could not be confirmed. Please contact support before starting another attempt.")
    if isinstance(exc, SessionNotFoundError):
        return ValidationError("Unknown interview session.")
    if isinstance(exc, SetupInProgressError):
        return CodedHTTPException(409, "interview_operation_in_progress",
            "Another step of this interview is already being processed. Please wait a moment.")
    if isinstance(exc, OperationInProgressError):
        return ConflictError("Another step of this interview is already being processed. Please wait a moment.")
    if isinstance(exc, SessionConflictError):
        return ConflictError(
            "This interview session changed in another tab. Reload the latest version.")
    return exc


# --- routes: lifecycle -------------------------------------------------------


def _raise_if_setup_failed(session: SessionManager) -> None:
    """Stop interview setup as soon as a provider-backed step fails.

    ``generate_strategy`` / ``generate_next_question`` catch a provider ``ServiceError``
    by moving the session to ERROR (recording the safe cause) WITHOUT re-raising. If we
    then blindly ran the next step, ``add_question`` would reject the ERROR state and
    raise a confusing "Cannot add a question from state ERROR" that MASKS the real cause.
    Raise the safe cause immediately so the next setup step is skipped. The durable
    setup boundary retains dispatch intent and available results or usage for
    reconciliation, preventing an uncertain attempt from automatically running again."""
    if session.data.state is SessionState.ERROR:
        # 04D: a missing AI credential and a provider failure are DIFFERENT facts. Each gets its own stable code and fixed copy (never the provider's text), so the client can tell
        # the candidate "this environment has no AI configured" from "the AI service failed this time, try again". Nothing was started in either case.
        from src import constants

        if session.data.error_code in constants.AI_FAILURE_CODES:
            raise CodedHTTPException(503, session.data.error_code, constants.AI_FAILURE_MESSAGES[session.data.error_code])
        raise UnavailableServiceError(
            session.data.error
            or "We couldn't set up your interview right now. Please try again."
        )


def _bind_agent_handoff(body: CreateInterviewRequest, request: Request, user_id: int, run_id: str) -> CreateInterviewRequest:
    """Use the owned, approved Mo checkpoint as the authority for a reserved handoff key."""
    from src.application.agent_service import RunNotFoundError

    if not 1 <= len(run_id) <= 64:
        raise ValidationError("The practice handoff key is invalid.")
    try:
        run = get_agent_service(request).get_run(run_id, str(user_id))
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Preparation run not found.") from None
    if not run.handoff_approved or run.preparation_context is None:
        raise ConflictError("This preparation run has no approved practice handoff.")
    if body.opportunity_id is not None and body.opportunity_id != run.opportunity_id:
        raise ConflictError("The selected opportunity does not match this practice handoff.")
    if body.configuration is not None:
        raise ValidationError("An approved practice handoff uses its saved preparation context.")
    return body.model_copy(update={
        "opportunity_id": run.opportunity_id,
        "preparation_context": PreparationContextIn.model_validate(run.preparation_context),
    })


def _load_create_retry(
    store: DurableInterviewSessionStore, session_id: str, user_id: int, *, is_handoff: bool,
    opportunity_id: int | None,
) -> InterviewStateResponse | None:
    if store.opportunity_id_for(session_id, user_id) != opportunity_id:
        raise ConflictError("The existing practice session does not match this handoff.")
    try:
        existing = store.load_state(session_id, user_id, creation_retry=True)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    if existing.data.state != _INCOMPLETE_SETUP or existing.data.questions:
        return _state(session_id, existing)
    return None


def _run_setup(svc: InterviewApplicationService, session: SessionManager, configuration, profile=None) -> None:
    from src.models import ModelSettings

    # W12.4D-P2-C: ``profile`` is None unless an AUTHORIZED, non-default profile was chosen, so existing candidates get exactly ``ModelSettings()`` (Balanced).
    # The slug always comes from the server-side registry through the profile id, never from the client.
    settings = ModelSettings() if profile is None else ModelSettings(model=model_id(profile))
    svc.start_interview(session, configuration, settings)
    svc.generate_strategy(session)
    _raise_if_setup_failed(session)
    svc.generate_next_question(session, first=True)
    _raise_if_setup_failed(session)


def _reconcile(response, action, *args):
    response.headers["Cache-Control"] = "no-store"
    try:
        return action(*args)
    except SessionNotFoundError:
        raise HTTPException(404, "Not found", headers={"Cache-Control": "no-store"}) from None
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None


@router.get("/creation-attempts", response_model=PracticeDiscovery, response_model_exclude_none=True)
def creation_attempts(response: Response, opportunity_id: int | None = None,
                      store=Depends(get_session_store), user_id: int = Depends(get_current_user_id)):
    return _reconcile(response, attempts.discover, store.session_factory, user_id, opportunity_id)


@router.post("/creation-attempts", response_model=PracticeAttemptStatus, response_model_exclude_none=True)
def admit_creation(body: PracticeAdmission, response: Response,
                   store=Depends(get_session_store), user_id: int = Depends(get_current_user_id)):
    return _reconcile(response, attempts.admit, store.session_factory, user_id, body)


@router.get("/creation-attempts/{attempt_id}", response_model=PracticeAttemptStatus, response_model_exclude_none=True)
def creation_status(attempt_id: str, response: Response,
                    store=Depends(get_session_store), user_id: int = Depends(get_current_user_id)):
    return _reconcile(response, attempts.fetch, store.session_factory, user_id, attempt_id)


@router.post("/creation-attempts/{attempt_id}/retire", response_model=PracticeAttemptStatus, response_model_exclude_none=True)
def retire_creation(attempt_id: str, body: AttemptRetirement, response: Response,
                    store=Depends(get_session_store), user_id: int = Depends(get_current_user_id)):
    return _reconcile(response, attempts.retire, store.session_factory, user_id, attempt_id, body.version)


async def _wire_fingerprint(request: Request) -> str:
    import hashlib
    return hashlib.sha256(await request.body()).hexdigest()


@router.post("", response_model=InterviewStateResponse, summary="Create an interview")
def create_interview(
    body: CreateInterviewRequest,
    request: Request,
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    fingerprint: str = Depends(_wire_fingerprint),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _ai=Depends(ai_operation("practice", "setup")),
    model_policy=Depends(get_model_profile_policy),
    repo=Depends(get_repository),
) -> InterviewStateResponse:
    """Create an interview. An optional ``Idempotency-Key`` header makes creation safe
    to retry — a repeat (same user + key) returns the SAME session without re-running
    strategy/first-question generation, and now survives a backend restart (durable)."""
    # 06H: a NEW interview is accepted only in an activated language (the omitted default language is not exempt).
    from src.language_activation import require_locale_activated

    require_locale_activated(body.configuration.conversation_language if body.configuration is not None else body.conversation_language)
    # W12.4D-P2-C: validate and authorize the profile BEFORE any provider work. With the rollout gate disabled this is a no-op for everyone (the only accepted
    # values are none or the existing default), so real candidates keep today's Balanced Practice.
    chosen_profile = model_policy.authorize(user_id, body.model_profile, workflow="practice")
    if chosen_profile is PRACTICE_DEFAULT_PROFILE and not model_policy.decide(user_id).enforced:
        chosen_profile = None

    key = (idempotency_key or "").strip()
    if len(key) > _MAX_IDEMPOTENCY_KEY:
        raise ValidationError("The idempotency key is too long.")
    from src.interview import creation_attempt_repository as journal
    if key.startswith(journal.PREFIXES):
        try:
            with store.session_factory() as db:
                journal.check_binding(db, user_id, key, body.opportunity_id, fingerprint)
        except _STORE_ERRORS as exc:
            raise _translate_store_error(exc) from None
    is_handoff = key.startswith(_AGENT_HANDOFF_KEY_PREFIX)
    if is_handoff:
        body = _bind_agent_handoff(body, request, user_id, key.removeprefix(_AGENT_HANDOFF_KEY_PREFIX))

    # Optional Opportunity link (P10B Wave 6): verify OWNERSHIP server-side before attaching a
    # session to it. Resolved lazily - only when a link was requested - so the common path adds no
    # repository dependency. A foreign/unknown opportunity is rejected (never another user's).
    opportunity_id = body.opportunity_id
    if opportunity_id is not None:
        from src.application.opportunity_service import OpportunityApplicationService
        from src.opportunity_repository import OpportunityRepository

        opp_service = OpportunityApplicationService(
            OpportunityRepository(repo.session_factory))
        if opp_service.get(user_id, opportunity_id) is None:
            attempts.reject_before_allocation(store.session_factory, user_id, key, fingerprint)
            raise HTTPException(status_code=404, detail="Opportunity not found.")

    # On reload, the client has the approved checkpoint but may no longer have
    # the missing details it filled in when first creating this session.
    if is_handoff:
        existing_id = store.find_idempotent_session(user_id, key)
        if existing_id is not None:
            recovered = _load_create_retry(store, existing_id, user_id, is_handoff=True, opportunity_id=opportunity_id)
            if recovered is not None:
                return recovered

    try:
        configuration = _build_configuration(body)
    except ValidationError:
        attempts.reject_before_allocation(store.session_factory, user_id, key, fingerprint)
        raise
    # Resolve candidate-selected documents and approved evidence only when requested.
    configuration = _apply_governed_context(configuration, body, user_id=user_id, request=request, session_factory=repo.session_factory)
    configuration = _resolve_coaching_default(configuration, user_id=user_id, request=request)

    # Recover an existing owned attempt before checking credentials: a held
    # dispatch must not become a misleading configuration error or a new attempt.
    if key:
        existing_id = store.find_idempotent_session(user_id, key)
        if existing_id is not None:
            recovered = _load_create_retry(store, existing_id, user_id, is_handoff=is_handoff, opportunity_id=opportunity_id)
            if recovered is not None:
                return recovered

    # Credential configuration is checked before allocating a new attempt or committing dispatch intent.
    # An injected offline service supplies its own synthetic implementation.
    try:
        svc.require_configured()
    except ConfigurationError:
        attempts.reject_before_allocation(store.session_factory, user_id, key, fingerprint)
        raise CodedHTTPException(503, constants.AI_NOT_CONFIGURED, constants.AI_FAILURE_MESSAGES[constants.AI_NOT_CONFIGURED]) from None


    try:
        session_id, created = store.allocate_creation(user_id, key, opportunity_id, fingerprint)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    if key:
        if not created:
            recovered = _load_create_retry(store, session_id, user_id, is_handoff=is_handoff, opportunity_id=opportunity_id)
            if recovered is not None:
                return recovered


    try:
        with store.mutate(session_id, user_id, operation="create") as session:
            # The first request may have completed while this one waited to claim
            # the lease. Only a session still in bare SETUP can dispatch setup work.
            if session.data.state == _INCOMPLETE_SETUP and not session.data.questions:
                used_story_ids = [int(i) for i in dict.fromkeys(_STORY_MARK.findall(configuration.candidate_background or ""))]
                if used_story_ids:
                    # Record owner-scoped use so a later story deletion can strip the copied text.
                    from src.documents.repository import StoryRepository

                    StoryRepository(repo.session_factory).record_uses(user_id=user_id, story_ids=used_story_ids, session_id=session_id)
                _run_setup(svc, session, configuration, chosen_profile)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return _state(session_id, session)


@router.get("/options", response_model=InterviewOptionsResponse,
            summary="Safe interview taxonomies (career levels, types, deep-dive modes)")
def interview_options() -> InterviewOptionsResponse:
    """The supported taxonomies — the single source of truth for a frontend form
    (never a duplicated client-side list)."""
    return InterviewOptionsResponse(
        career_levels=list(constants.CAREER_LEVELS),
        interview_types=list(constants.INTERVIEW_TYPES),
        difficulty_levels=list(constants.DIFFICULTY_LEVELS),
        deep_dive_modes=list(constants.BRANCH_MODES),
    )


@router.get("", response_model=ActiveSessionsResponse,
            summary="List the current user's resumable in-progress interviews")
def list_active_interviews(
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
) -> ActiveSessionsResponse:
    """Safe summaries only (session id, role, state, progress, updated_at) — never
    JD/background/answers. Completed interviews live in History, not here."""
    summaries = store.list_active(user_id)
    return ActiveSessionsResponse(sessions=[
        ActiveSessionSummary(
            session_id=s.session_id, target_role=s.target_role, state=s.state,
            question_number=s.question_number, questions_planned=s.questions_planned,
            updated_at=s.updated_at)
        for s in summaries
    ])


@router.get("/{session_id}", response_model=InterviewStateResponse, summary="Get interview state")
def get_interview(
    session_id: str = Path(...),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    policy=Depends(get_history_access_policy),
    repo=Depends(get_repository),
) -> InterviewStateResponse:
    session = _load(store, session_id, user_id)
    _guard_completed_history(session, user_id, policy, repo)
    data = session.data
    # On resume, surface the most recent feedback EXCEPT while awaiting a fresh answer
    # (where the prior question's evaluation would be misleading).
    awaiting = data.state in (SessionState.AWAITING_ANSWER, SessionState.BRANCH_AWAITING_ANSWER)
    last = _eval_out(data.evaluations[-1]) if (data.evaluations and not awaiting) else None
    return _state(session_id, session, last_evaluation=last)


@router.delete("/{session_id}", summary="Delete a resumable in-progress interview")
def delete_interview(
    session_id: str = Path(...),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
) -> dict:
    """Discard a user-owned in-progress session (idempotency mapping removed with it).
    Completed interview history is never deleted here."""
    try:
        store.discard(session_id, user_id)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return {"deleted": True, "session_id": session_id}


@router.post("/{session_id}/answers", response_model=InterviewStateResponse, summary="Submit an answer")
def submit_answer(
    body: AnswerRequest,
    session_id: str = Path(...),
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    _ai=Depends(ai_operation("practice", "answer_feedback")),
    model_policy=Depends(get_model_profile_policy),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id, operation="submit_answer") as session:
            _guard_session_profile(session, user_id, model_policy)
            svc.submit_answer(session, body.answer)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    last = _eval_out(session.data.evaluations[-1]) if session.data.evaluations else None
    return _state(session_id, session, last_evaluation=last)


@router.post("/{session_id}/next-question", response_model=InterviewStateResponse,
             summary="Advance to the next question (or complete)")
def next_question(
    session_id: str = Path(...),
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    _ai=Depends(ai_operation("practice", "next_question")),
    model_policy=Depends(get_model_profile_policy),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id, operation="next_question") as session:
            _guard_session_profile(session, user_id, model_policy)
            svc.advance(session)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return _state(session_id, session)


@router.post("/{session_id}/complete", response_model=InterviewStateResponse, summary="End the interview early")
def complete_interview(
    session_id: str = Path(...),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id) as session:
            if session.data.state != SessionState.INTERVIEW_COMPLETE:
                session.end_interview_early()
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return _state(session_id, session)


@router.post("/{session_id}/recover", response_model=InterviewStateResponse,
             summary="Recover a recoverable ERROR state to its previous state")
def recover_interview(
    session_id: str = Path(...),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
) -> InterviewStateResponse:
    """Return an interview in the recoverable ERROR state to the state it was in before
    the transient failure. The target is the stored ``previous_state`` — never a
    client-chosen state."""
    try:
        with store.mutate(session_id, user_id) as session:
            if session.data.state != SessionState.ERROR:
                raise ValidationError("This interview is not in a recoverable error state.")
            session.recover_from_error()
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return _state(session_id, session)


# --- routes: Deep Dive (branching) ------------------------------------------


@router.post("/{session_id}/deep-dive", response_model=InterviewStateResponse,
             summary="Start a Deep Dive from the last evaluated answer")
def start_deep_dive(
    body: DeepDiveRequest,
    session_id: str = Path(...),
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    _ai=Depends(ai_operation("practice", "deep_dive_start")),
    model_policy=Depends(get_model_profile_policy),
    policy=Depends(get_history_access_policy),
    repo=Depends(get_repository),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id, operation="deep_dive") as session:
            _guard_completed_history(session, user_id, policy, repo)
            _guard_session_profile(session, user_id, model_policy)
            svc.start_deep_dive(session, body.mode)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return _state(session_id, session)


@router.post("/{session_id}/deep-dive/answers", response_model=InterviewStateResponse,
             summary="Submit a Deep Dive answer")
def submit_deep_dive_answer(
    body: AnswerRequest,
    session_id: str = Path(...),
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    _ai=Depends(ai_operation("practice", "deep_dive_feedback")),
    model_policy=Depends(get_model_profile_policy),
    policy=Depends(get_history_access_policy),
    repo=Depends(get_repository),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id, operation="deep_dive_answer") as session:
            _guard_completed_history(session, user_id, policy, repo)
            _guard_session_profile(session, user_id, model_policy)
            svc.submit_branch_answer(session, body.answer)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    last = _eval_out(session.data.branch_evaluations[-1]) if session.data.branch_evaluations else None
    return _state(session_id, session, last_evaluation=last)


@router.post("/{session_id}/deep-dive/next", response_model=InterviewStateResponse,
             summary="Go one level deeper in the active Deep Dive")
def next_deep_dive(
    session_id: str = Path(...),
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    _ai=Depends(ai_operation("practice", "deep_dive_next")),
    model_policy=Depends(get_model_profile_policy),
    policy=Depends(get_history_access_policy),
    repo=Depends(get_repository),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id, operation="deep_dive_next") as session:
            _guard_completed_history(session, user_id, policy, repo)
            _guard_session_profile(session, user_id, model_policy)
            # Enforce the depth/turn rule using the state machine's own predicate
            # BEFORE any provider call (no wasted paid generation, no duplicated logic).
            if not session.can_go_deeper():
                raise ValidationError("No further deep-dive level is available right now.")
            svc.generate_branch_question(session)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    return _state(session_id, session)


@router.post("/{session_id}/deep-dive/return", response_model=InterviewStateResponse,
             summary="Close the Deep Dive and resume the main interview")
def return_from_deep_dive(
    session_id: str = Path(...),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    policy=Depends(get_history_access_policy),
    repo=Depends(get_repository),
) -> InterviewStateResponse:
    try:
        with store.mutate(session_id, user_id) as session:
            _guard_completed_history(session, user_id, policy, repo)
            session.return_to_main_interview()
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    # Returning to the main interview lands on the just-completed main question's
    # evaluation (state is INTERVIEW_IN_PROGRESS, not awaiting), so surface it the
    # same way GET does — otherwise the client has no evaluation to render and the
    # main actions (Next question / End) only appear after a manual reload.
    data = session.data
    awaiting = data.state in (SessionState.AWAITING_ANSWER, SessionState.BRANCH_AWAITING_ANSWER)
    last = _eval_out(data.evaluations[-1]) if (data.evaluations and not awaiting) else None
    return _state(session_id, session, last_evaluation=last)


# --- routes: report ----------------------------------------------------------


@router.post("/{session_id}/report", response_model=ReportResponse,
             summary="Generate + persist the final report")
def generate_report(
    session_id: str = Path(...),
    svc: InterviewApplicationService = Depends(get_interview_service),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    repo=Depends(get_repository),
    config=Depends(get_app_config),
    user_id: int = Depends(get_current_user_id),
    _ai=Depends(ai_operation("practice", "report")),
    model_policy=Depends(get_model_profile_policy),
    policy=Depends(get_history_access_policy),
) -> ReportResponse:
    """Generate the report if absent (never regenerated once it exists), persist the
    completed interview to History exactly once, and return the result.

    Crash-safe ordering (§9): (A) generate the report and durably persist it into the
    interview session FIRST — so a crash before history save never regenerates the
    model; then (B) idempotently save completed History keyed by the durable
    ``source_session_id`` and repair ``saved_report_id`` in the session. No DB
    transaction is held open while the model generates.
    """
    # A. Generate + durably persist the report (guarded by the operation lease).
    try:
        with store.mutate(session_id, user_id, operation="report") as session:
            _guard_completed_history(session, user_id, policy, repo)
            if session.data.report is None:
                _guard_session_profile(session, user_id, model_policy)      # only when a provider call is actually needed; an existing report stays readable
                svc.generate_report(session)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    if session.data.report is None:
        # Generation failed (state persisted as ERROR); nothing to save to History.
        raise ValidationError("The report could not be generated yet.")

    # B. Idempotently save to completed History + repair saved_report_id in a second,
    #    provider-free save. A crash between the two never duplicates the History row.
    # Carry the session's Opportunity link (P10B Wave 6) onto the completed-history row so the
    # report is discoverable from the Opportunity. Owner-scoped; None for standalone sessions.
    opp_id = store.opportunity_id_for(session_id, user_id)
    try:
        with store.mutate(session_id, user_id) as session:
            history_service.save_completed_interview(
                session, config, repo=repo, user_id=user_id, source_session_id=session_id,
                opportunity_id=opp_id)
    except _STORE_ERRORS as exc:
        raise _translate_store_error(exc) from None
    data = session.data
    # §11: report the saved id only when History genuinely holds the row; otherwise the
    # report remains available from durable session state with save_failed=true.
    return ReportResponse(
        session_id=session_id, report=data.report.model_dump(),
        saved_report_id=data.saved_report_id, save_failed=data.save_failed)


@router.get("/{session_id}/report", response_model=ReportResponse, summary="Fetch the generated report")
def get_report(
    session_id: str = Path(...),
    store: DurableInterviewSessionStore = Depends(get_session_store),
    user_id: int = Depends(get_current_user_id),
    policy=Depends(get_history_access_policy),
    repo=Depends(get_repository),
) -> ReportResponse:
    session = _load(store, session_id, user_id)
    _guard_completed_history(session, user_id, policy, repo)
    if session.data.report is None:
        raise ValidationError("No report has been generated for this interview.")
    data = session.data
    return ReportResponse(
        session_id=session_id, report=data.report.model_dump(),
        saved_report_id=data.saved_report_id, save_failed=data.save_failed)
