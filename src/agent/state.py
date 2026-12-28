"""Typed agent state (short-term / execution state only).

This is LangGraph in-run state — NOT long-term cross-session memory (that is a
later phase). It holds only what the bounded loop needs. Secrets, DB URLs, system
prompts and chain-of-thought are never stored here; candidate/JD text may live in
short-term state while a run executes but is never written to events or logs.
"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langgraph.graph.message import add_messages

# Terminal + transient run statuses.
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_STEP_LIMIT = "step_limit_reached"
# A paused run awaiting a human decision — a NORMAL state, never an error (Phase 8).
STATUS_AWAITING_HUMAN = "awaiting_human_input"


class AgentState(TypedDict, total=False):
    # Conversation (LangGraph appends via add_messages).
    messages: Annotated[list, add_messages]

    # Identity / run bookkeeping.
    run_id: str
    user_id: str | None
    # Owner-validated run metadata, never set by a tool or model.
    opportunity_id: int | None
    market: str | None
    retrieval_scope: str

    # Request context (short-term).
    goal: str
    target_role: str | None
    job_description: str | None
    candidate_background: str | None
    # Agent model profile for the run (fast | balanced | advanced); selects the
    # Fast/Balanced/Advanced registry model. Persisted so resume/continue reuse it.
    model_profile: str | None
    # Mo conversation language (Capstone P3.5). A BOUNDED locale code (en/de/fr/es/it/
    # pt/nl) chosen explicitly by the candidate — never free text, never from the goal/
    # JD/CV. It only sets the language of Mo's prose; it NEVER changes retrieval
    # geography, tool selection or grounding. None = English (default).
    response_language: str | None
    coaching_style: str | None
    # Server-enforced per-run capability toggle: names of registered tools withheld
    # from the model this run (e.g. ResearchCurrentMarket when the user turns off
    # current-market research). A withheld tool is never offered and never executed;
    # the model cannot re-enable it. Persisted so resume/continue keep the choice.
    disabled_tools: list[str]

    # Tool-call authorization (01D). `tool_authorization` is the bounded audit trail of decisions (identifiers
    # and reason codes only; never arguments or user text); `tool_call_fps` are call digests for the loop guard;
    # `untrusted_context` summarises the injection risk of retrieved content seen this run (counts and the
    # highest 0.0-1.0 risk); `cancelled` and `deadline_epoch` are run-control facts the SERVER sets.
    tool_authorization: list[dict[str, Any]]
    tool_call_fps: list[str]
    untrusted_context: dict[str, Any]
    cancelled: bool
    control_required: bool
    deadline_epoch: float | None

    # Structured tool outputs carried between steps (short-term; safe dicts).
    requirements: dict[str, Any] | None  # from job-description analysis
    gaps: dict[str, Any] | None  # from candidate gap analysis
    preparation_plan: dict[str, Any] | None  # from the preparation planner
    questions: dict[str, Any] | None  # from the question generator

    # Bounded specialist outputs (Capstone P5). Safe structured projections produced by
    # the specialist tools behind Mo; carried between steps and surfaced in the safe
    # result for the reviewer diagnostic. Never raw documents or chain-of-thought.
    role_brief: dict[str, Any] | None  # Role & Opportunity specialist
    evidence_selection: dict[str, Any] | None  # Candidate Evidence specialist (owner-scoped)
    coaching_plan: dict[str, Any] | None  # Interview Strategy / Coach specialist

    # Long-term preparation memory loaded for this run (user-approved DATA; safe
    # projections — category/summary/target_role only, never raw private content).
    memory_items: list[dict[str, Any]] | None

    # Retrieval outputs (Agentic RAG; safe evidence/citations — no raw store rows).
    evidence: list[dict[str, Any]] | None
    citations: list[dict[str, Any]] | None
    retrieval_used: bool
    last_retrieval_query: str | None
    resolved_occupation: str | None
    resolved_geography: str | None
    # Bounded, per-thread retrieval cache (evidence/citations keyed by the normalised
    # retrieval query, which alone determines geography/occupation/lane). Thread-scoped
    # ⇒ per-user, per-run; never shared across users or runs. Safe evidence only.
    retrieval_cache: list[dict[str, Any]]
    retrieval_cache_hits: int
    retrieval_cache_misses: int

    # External current-market research (Phase 7F, sixth tool). Bounded, ephemeral evidence
    # from approved providers (Adzuna / validated company web); NEVER sets retrieval_used
    # (that stays owned by SearchCareerKnowledge). Safe status/flag only.
    external_research_used: bool
    external_research_status: str | None

    # Human-in-the-loop (Phase 8). `pending_action` is the safe PendingHumanAction
    # dict the graph interrupts on; `human_decisions` records applied decisions
    # (action_id-keyed) so a replayed resume never repeats a side effect.
    pending_action: dict[str, Any] | None
    human_decisions: list[dict[str, Any]]
    confirmed_target_role: str | None
    memory_candidate: dict[str, Any] | None  # proposed memory awaiting approval
    handoff_approved: bool

    # Safe provider-usage entries accumulated over the thread (one per model call —
    # outer agent calls and model-backed tool calls). Token counts / model-call counts
    # only; never prompts, reasoning or candidate text. See src/agent/usage.py.
    usage_entries: list[dict[str, Any]]

    # Orchestration bookkeeping.
    tool_history: list[dict[str, Any]]
    events: list[dict[str, Any]]
    warnings: list[str]  # safe, user-facing warnings accumulated during the run
    step_count: int          # thread-lifetime total steps (all turns)
    turn_step_count: int     # steps in the CURRENT user turn (bounds the turn)
    status: str
    last_error: str | None
    completed: bool
