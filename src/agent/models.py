"""Stable application-level agent request/result — no LangGraph objects leak out."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentRunRequest:
    """Plain typed input for one agent run (no Streamlit/FastAPI objects)."""

    goal: str
    target_role: str | None = None
    job_description: str | None = None
    candidate_background: str | None = None
    user_id: str | None = None
    # Optional Agent model profile (fast | balanced | advanced). Validated server-side;
    # a raw provider slug is never accepted. Defaults to Balanced when unset/invalid.
    profile: str | None = None
    # Optional user capability toggle for bounded current-market research. None keeps
    # the existing safe default (available); False withholds ResearchCurrentMarket from
    # the run server-side (the model can neither see nor call it). Other tools unaffected.
    enable_current_market_research: bool | None = None
    # Optional Mo conversation language (Capstone P3.5): a bounded locale code
    # (en/de/fr/es/it/pt/nl) chosen explicitly by the candidate. Validated server-side
    # against an allow-list; it only sets the language of Mo's prose and never changes
    # geography, tools or grounding. None/invalid → English (default).
    conversation_language: str | None = None
    # Optional Mo coaching style (Capstone P10B Wave 2): a bounded tone
    # (supportive/balanced/direct/challenging) chosen by the candidate. Validated server-side
    # against an allow-list; it only sets the TONE of Mo's coaching prose and never changes
    # factuality, evidence, scoring, grounding or safety. None/invalid/balanced → no directive.
    coaching_style: str | None = None
    opportunity_id: int | None = None
    market: str | None = None  # Trusted account geography, independent of response language.


@dataclass
class AgentRunResult:
    """The safe, serialisable outcome of a run. Contains no chain-of-thought."""

    run_id: str
    status: str
    response: str
    events: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    retrieval_used: bool = False
    resolved_occupation: str | None = None
    resolved_geography: str | None = None
    # Long-term preparation memory read into this run (counts only — never content).
    memory_used: bool = False
    memory_count: int = 0
    # Safe summaries of the memories loaded this run (category/summary/target_role) so
    # the candidate can inspect exactly what was used — never internal ids or raw state.
    memory_loaded: list[dict[str, Any]] = field(default_factory=list)
    # 04D: stable cause code (constants.AI_FAILURE_CODES) when the run failed because no AI credential is configured or the provider failed; None for a completed run or any other cause.
    failure_code: str | None = None
    # Human-in-the-loop (Phase 8). When paused, `pending_action` is the safe
    # PendingHumanAction dict the client must resolve via the resume endpoint.
    awaiting_human_input: bool = False
    pending_action: dict[str, Any] | None = None
    handoff_approved: bool = False
    # Per-turn step count (bounds a turn); step_count is the thread-lifetime total.
    turn_step_count: int = 0
    # Bounded, candidate-safe conversation projection ({role, content}); never
    # contains system/tool/internal messages.
    conversation: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    step_count: int = 0
    request_id: str | None = None
    # A typed PreparationContext (as a dict) when enough tool data exists — else None.
    preparation_context: dict[str, Any] | None = None
    # Safe provider-usage aggregate for the run (AgentRunUsage.to_dict); never prompts,
    # reasoning or candidate text. See src/agent/usage.py.
    usage: dict[str, Any] | None = None
    # Wall-clock latency of the model/graph work for THIS call (run/resume/continue).
    latency_ms: int | None = None
    # The Agent model profile in effect for the run (fast | balanced | advanced).
    profile: str | None = None
    # Safe retrieval-cache observability (thread-lifetime counts only — never keys).
    cache_hits: int = 0
    cache_misses: int = 0
    # Candidate journey (UNDERSTAND→PREPARE→PRACTISE) derived from real state (P4).
    journey: dict[str, Any] = field(default_factory=dict)
    # Safe explanation of what/where/why the Practice handoff carries — else None (P4).
    handoff_summary: dict[str, Any] | None = None
    # Owner grounding policy A/B/C (2026-10-19): the approved class of the final answer and any review flags (internal/diagnostic; not part of the API schema).
    response_class: str | None = None
    policy_flags: list[str] = field(default_factory=list)
    # Bounded specialist outputs (Capstone P5): safe structured projections from the
    # specialists Mo invoked this run (role brief / owner-scoped evidence selection /
    # coaching plan) plus which specialists ran — for the reviewer diagnostic. Never
    # raw documents, secrets or chain-of-thought.
    specialist_outputs: dict[str, Any] = field(default_factory=dict)
    # Effective prompt assets for the run (01B R6): {family: {"version", "sha256"}} for Mo's system
    # prompt, the response-language directive when one was added, and the prompts of the tools the
    # run executed. Identifiers and body hashes only, never prompt text; not part of the API schema.
    prompt_versions: dict[str, dict[str, str]] = field(default_factory=dict)
    opportunity_id: int | None = None
