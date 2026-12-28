"""Experimental agent route (Sprint 4 preview) with human-in-the-loop.

`POST /api/v1/agent/run` invokes the LangGraph agent via the application service. A
run may pause for a human decision (Phase 8): it returns `awaiting_human_input` with
a safe `pending_action`. The client answers via
`POST /api/v1/agent/runs/{run_id}/resume` (typed decision), which continues the SAME
graph thread. `GET /api/v1/agent/runs/{run_id}` returns the current safe status.

Everything is owner-scoped and does NOT replace `/career/chat`. Only safe result
data is returned — never chain-of-thought, prompts, raw provider output or raw
checkpoint state.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Header
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from src.agent.models import AgentRunRequest as AppAgentRunRequest
from src.application.agent_service import (
    CheckpointDeleteUnsupportedError,
    market_events,
    RoleConfirmationExpiredError,
    RunNotFoundError,
    RunNotResumableError,
)
from src.api.dependencies import get_agent_service, get_current_principal, get_current_user_id, get_model_profile_policy, get_repository, get_request_id
from src.api.guards import cost_limit, require_not_paused
from src.api.schemas.agent import (
    AgentContinueRequest,
    AgentRunDeleteResponse,
    AgentRunRequest,
    AgentRunResponse,
    AgentUsageResponse,
    HumanDecisionRequest,
)

router = APIRouter(prefix="/agent", tags=["agent"])


def _to_response(result) -> AgentRunResponse:
    usage = AgentUsageResponse(**result.usage) if getattr(result, "usage", None) else None
    # Presentation contract (P2/E2): a pure, deterministic split of the FULL grounded
    # answer for progressive disclosure. No model call; content is never truncated.
    from src.agent.presentation import build_presentation

    presentation = build_presentation(
        result.response,
        preparation_context=result.preparation_context,
        awaiting_human_input=result.awaiting_human_input,
        handoff_approved=result.handoff_approved,
        status=result.status,
    ).to_dict()
    return AgentRunResponse(
        presentation=presentation,
        failure_code=getattr(result, "failure_code", None),
        run_id=result.run_id,
        opportunity_id=result.opportunity_id,
        status=result.status,
        response=result.response,
        tools_used=result.tools_used,
        retrieval_used=result.retrieval_used,
        sources=result.sources,
        citations=result.citations,
        resolved_occupation=result.resolved_occupation,
        resolved_geography=result.resolved_geography,
        memory_used=result.memory_used,
        memory_count=result.memory_count,
        memory_loaded=result.memory_loaded,
        awaiting_human_input=result.awaiting_human_input,
        pending_action=result.pending_action,
        handoff_approved=result.handoff_approved,
        events=result.events,
        tool_calls=result.tool_calls,
        warnings=result.warnings,
        step_count=result.step_count,
        turn_step_count=result.turn_step_count,
        conversation=result.conversation,
        preparation_context=result.preparation_context,
        usage=usage,
        profile=result.profile,
        latency_ms=result.latency_ms,
        cache_hits=result.cache_hits,
        cache_misses=result.cache_misses,
        journey=result.journey,
        handoff_summary=result.handoff_summary,
    )


def _reauthorize_stored_profile(service, model_policy, run_id: str, user_id: int, request_id: str) -> None:
    """W12.4D-P2-C: a run keeps the profile it was started with, so a continue or resume must re-check it against the caller's CURRENT entitlement (a downgraded
    account must not keep spending Balanced or Advanced on an old run). No-op, and no extra read, while the rollout gate is disabled."""
    if not model_policy.decide(user_id).enforced:
        return
    try:
        existing = service.get_run(run_id, str(user_id), request_id=request_id)
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found.")
    model_policy.assert_authorized(user_id, existing.profile)


@router.post("/run", response_model=AgentRunResponse,
             summary="Run the experimental preparation agent (Sprint 4 preview)")
def run_agent(
    body: AgentRunRequest,
    request: Request,
    principal=Depends(get_current_principal),
    user_id: int = Depends(get_current_user_id),
    _pause=Depends(require_not_paused("agent")),   # admission BEFORE the service/model is built
    service=Depends(get_agent_service),
    request_id: str = Depends(get_request_id),
    _cost=Depends(cost_limit("cost_agent_user")),
    model_policy=Depends(get_model_profile_policy),
    repo=Depends(get_repository),
) -> AgentRunResponse:
    prepared = _prepare_request(body, request, user_id, model_policy, repo, principal)
    return _to_response(service.run(prepared, request_id=request_id))


def _market_kwargs(principal):
    # Same server-owned account preference used by Career chat.
    market = getattr(principal, "career_geography", None)
    return {"market": market} if market else {}


def _prepare_request(body, request, user_id, model_policy, repo, principal):
    # W12.4D-P2-C: authorize the profile BEFORE the service or any model is touched. While the rollout gate is disabled this returns exactly what the candidate
    # sent (today's behaviour); when enabled a Basic account can only use Fast.
    chosen_profile = model_policy.authorize(user_id, body.profile, workflow="agent")
    # 06H: a NEW Mo run is accepted only in an activated language (the omitted default language is not exempt).
    from src.language_activation import require_locale_activated

    require_locale_activated(body.conversation_language)
    if body.opportunity_id is not None:
        from src.opportunity_repository import OpportunityRepository

        if OpportunityRepository(repo.session_factory).get(user_id, body.opportunity_id) is None:
            raise HTTPException(status_code=404, detail="Opportunity not found.")
    # Owner-scoped: a candidate may SELECT a stored JD instead of pasting it (P10B Wave 4). The
    # server resolves the document text (never the client); an explicit pasted JD takes priority,
    # and a foreign/missing id resolves to no JD (never another user's data).
    job_description = body.job_description
    if not (job_description or "").strip() and body.job_description_document_id is not None:
        from src.api.dependencies import resolve_document_text

        job_description = resolve_document_text(
            request, user_id=user_id, document_id=body.job_description_document_id,
            max_chars=12000,
        ) or None

    return AppAgentRunRequest(
        goal=body.goal, target_role=body.target_role, job_description=job_description,
        candidate_background=body.candidate_background, user_id=str(user_id),
        opportunity_id=body.opportunity_id, **_market_kwargs(principal),
        profile=chosen_profile.value if chosen_profile is not None else None,
        enable_current_market_research=body.enable_current_market_research,
        conversation_language=body.conversation_language, coaching_style=body.coaching_style)


class AgentStreamControlResponse(BaseModel):
    run_id: str
    status: str
    settlement_pending: bool


def _streamer(service):
    from src.agent.errors import AgentConfigurationError
    try:
        return service.streaming()
    except AgentConfigurationError:
        # Explicit unsupported response BEFORE creating a run: safe sync fallback.
        raise HTTPException(status_code=501, detail="Streaming is unavailable.")


@router.post("/run/stream", response_class=StreamingResponse)
async def stream_agent_run(
    body: AgentRunRequest, request: Request,
    principal=Depends(get_current_principal),
    user_id: int = Depends(get_current_user_id),
    _pause=Depends(require_not_paused("agent")),
    service=Depends(get_agent_service), request_id: str = Depends(get_request_id),
    _cost=Depends(cost_limit("cost_agent_user")), model_policy=Depends(get_model_profile_policy),
    repo=Depends(get_repository),
):
    manager = await run_in_threadpool(_streamer, service)
    prepared = await run_in_threadpool(_prepare_request, body, request, user_id, model_policy, repo, principal)
    run_id = await manager.start(prepared, request_id)
    events = manager.events(run_id, str(user_id), request_id, serialize=lambda result: _to_response(result).model_dump(mode="json"))
    return StreamingResponse(market_events(events, run_id, str(user_id), prepared.market), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/runs/{run_id}/events", response_class=StreamingResponse)
async def stream_agent_events(
    principal=Depends(get_current_principal),
    run_id: str = Path(..., min_length=1, max_length=64),
    user_id: int = Depends(get_current_user_id), service=Depends(get_agent_service),
    request_id: str = Depends(get_request_id), last_event_id: int = Header(-1, ge=-1, le=100000),
):
    manager = await run_in_threadpool(_streamer, service)
    try:
        await run_in_threadpool(manager.require_owned, run_id, str(user_id))
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found.")
    events = manager.events(run_id, str(user_id), request_id, last_event_id,
                            serialize=lambda result: _to_response(result).model_dump(mode="json"))
    return StreamingResponse(market_events(events, run_id, str(user_id), getattr(principal, "career_geography", None)),
                             media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/runs/{run_id}/cancel", response_model=AgentStreamControlResponse)
def cancel_agent_stream(
    run_id: str = Path(..., min_length=1, max_length=64),
    user_id: int = Depends(get_current_user_id), service=Depends(get_agent_service),
):
    row = _streamer(service).controls.cancel(run_id, str(user_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return AgentStreamControlResponse(run_id=run_id, status=row["status"], settlement_pending=not row["settled"])


@router.get("/runs/{run_id}", response_model=AgentRunResponse,
            summary="Get the current safe status of an agent run (owner-scoped)")
def get_agent_run(
    principal=Depends(get_current_principal),
    run_id: str = Path(..., min_length=1, max_length=64),
    service=Depends(get_agent_service),
    user_id: int = Depends(get_current_user_id),
    request_id: str = Depends(get_request_id),
) -> AgentRunResponse:
    try:
        result = service.get_run(run_id, str(user_id), request_id=request_id, **_market_kwargs(principal))
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found.")
    return _to_response(result)


@router.post("/runs/{run_id}/messages", response_model=AgentRunResponse,
             summary="Continue an agent run with a new user message (owner-scoped)")
def continue_agent_run(
    body: AgentContinueRequest,
    principal=Depends(get_current_principal),
    run_id: str = Path(..., min_length=1, max_length=64),
    user_id: int = Depends(get_current_user_id),
    _pause=Depends(require_not_paused("agent")),   # admission BEFORE the service/model is built
    service=Depends(get_agent_service),
    request_id: str = Depends(get_request_id),
    model_policy=Depends(get_model_profile_policy),
) -> AgentRunResponse:
    _reauthorize_stored_profile(service, model_policy, run_id, user_id, request_id)
    try:
        result = service.continue_run(run_id, str(user_id), body.message, request_id=request_id, **_market_kwargs(principal))
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found.")
    except RunNotResumableError:
        raise HTTPException(status_code=409, detail="This run cannot accept a new message right now.")
    return _to_response(result)


@router.post("/runs/{run_id}/resume", response_model=AgentRunResponse,
             summary="Resume a paused agent run with a human decision (owner-scoped)")
def resume_agent_run(
    body: HumanDecisionRequest,
    principal=Depends(get_current_principal),
    run_id: str = Path(..., min_length=1, max_length=64),
    user_id: int = Depends(get_current_user_id),
    _pause=Depends(require_not_paused("agent")),   # admission BEFORE the service/model is built
    service=Depends(get_agent_service),
    request_id: str = Depends(get_request_id),
    model_policy=Depends(get_model_profile_policy),
) -> AgentRunResponse:
    _reauthorize_stored_profile(service, model_policy, run_id, user_id, request_id)
    decision: dict = {"action_id": body.action_id, "decision": body.decision,
                      "selected_role": body.selected_role}
    # Edit-before-save (APPROVE_MEMORY only): pass the edited memory through for
    # validation in the service. Absent → the originally proposed memory is used.
    if body.memory is not None:
        decision["memory"] = body.memory.model_dump()
    try:
        result = service.resume(run_id, str(user_id), decision, request_id=request_id, **_market_kwargs(principal))
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found.")
    except RoleConfirmationExpiredError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except RunNotResumableError:
        raise HTTPException(status_code=409, detail="This run is not awaiting a decision.")
    return _to_response(result)


@router.delete("/runs/{run_id}", response_model=AgentRunDeleteResponse,
               summary="Delete an owned Coach run's execution/checkpoint thread")
def delete_agent_run(
    run_id: str = Path(..., min_length=1, max_length=64),
    service=Depends(get_agent_service),
    user_id: int = Depends(get_current_user_id),
) -> AgentRunDeleteResponse:
    # Deletes ONLY this run's checkpoint thread — not long-term memory, Interview
    # History or other runs. Foreign/unknown run → 404; unsupported saver → 501
    # (never a fake success).
    try:
        service.delete_run(run_id, str(user_id))
    except RunNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found.")
    except CheckpointDeleteUnsupportedError as exc:
        raise HTTPException(status_code=501, detail=str(exc))
    return AgentRunDeleteResponse(deleted=True, run_id=run_id)
