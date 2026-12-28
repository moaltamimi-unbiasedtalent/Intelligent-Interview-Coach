"""Real Career agent tools — THIN adapters over the existing capabilities.

Each tool wraps a ``CareerApplicationService`` method (which owns the existing
Career business logic and security guards); no Career logic, prompts, calculations
or validation are duplicated here. Tools enforce prerequisites from prior steps via
:class:`ToolContext` and never fabricate missing inputs.

Tool → implementation → nature:
- AnalyzeJobDescription  → career_service.analyze_job_description  → LLM-backed
- AnalyzeCandidateGaps   → career_service.analyze_candidate_gaps   → deterministic
- BuildPreparationPlan   → career_service.build_preparation_plan   → deterministic
- GenerateInterviewQuestions → career_service.generate_questions   → LLM-backed

The Pydantic arg-model CLASS NAME is the tool name the model calls (and the
registry key), keeping bind_tools and the allowlist in sync.

Phase 6 (Agentic RAG) added ``SearchCareerKnowledge`` (``career_tool_registry`` in
registry.py is the authoritative tool list), a thin adapter
over the RETRIEVAL-ONLY operation (``CareerApplicationService.search_knowledge`` →
``CareerIntelligenceService.retrieve_evidence``). The AGENT decides *whether* to
retrieve; the existing DETERMINISTIC router still decides *which* lanes/sources are
queried — the model never sees low-level stores. The tool runs retrieval ONLY: it
does not execute the other Career tools and does not perform final answer synthesis
(the LangGraph agent owns those decisions), so it returns evidence + citations, not
a synthesized answer.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from src.agent.errors import (
    TOOL_FAILURE_EXECUTION_FAILED,
    TOOL_FAILURE_INVALID_ARGUMENTS,
    TOOL_FAILURE_MISSING_PREREQUISITE,
    AgentToolError,
)
from src.agent.human import (
    approve_handoff_action,
    approve_memory_action,
    confirm_role_action,
)
from src.agent.tooling import ToolContext, ToolOutcome, retrieval_scope

Handler = Callable[[BaseModel, ToolContext], ToolOutcome]


def _require(value: Any, message: str) -> Any:
    # A missing required input/prior result is a prerequisite failure, not a crash.
    if not value:
        raise AgentToolError(message, category=TOOL_FAILURE_MISSING_PREREQUISITE)
    return value


def _ok(call) -> Any:
    if not getattr(call, "ok", False) or call.value is None:
        raise AgentToolError("The tool could not produce a valid result.",
                             category=TOOL_FAILURE_EXECUTION_FAILED)
    return call.value


# --- 1. Job Description Analyzer (LLM-backed) --------------------------------


class AnalyzeJobDescription(BaseModel):
    """Analyse a job description into structured role requirements and interview
    themes. Use when the user provides a job description or asks what a specific job
    requires."""

    job_description: str | None = Field(default=None, max_length=12000, description="The job description text (optional if already provided).")


def _analyze_job_description(career_service) -> Handler:
    def handler(args: AnalyzeJobDescription, ctx: ToolContext) -> ToolOutcome:
        from src.agent.usage import capture_tool_usage

        jd = (args.job_description or ctx.job_description or "").strip()
        _require(jd, "A job description is required to analyse the role.")
        # Capture this model-backed tool's provider usage at the agent boundary (the
        # usage callback auto-hooks the nested structured-output call); no Sprint-3 change.
        call, usage = capture_tool_usage(
            "AnalyzeJobDescription", lambda: career_service.analyze_job_description(jd))
        role = _ok(call)
        data = role.model_dump()
        return ToolOutcome(
            result=data,
            state_patch={"requirements": data, "target_role": role.role_title or ctx.target_role, "job_description": jd},
            summary=f"role={role.role_title or 'n/a'}, seniority={role.seniority or 'n/a'}",
            source_count=len(role.required_skills or []),
            usage=usage,
        )

    return handler


# --- 2. Candidate Gap Analyzer (deterministic) ------------------------------


class AnalyzeCandidateGaps(BaseModel):
    """Compare structured candidate evidence with the role requirements from a
    prior job-description analysis. Use only after a job description has been
    analysed and the candidate's background is available."""

    candidate_background: str | None = Field(default=None, max_length=12000, description="A few lines about the candidate's experience (optional if already provided).")


def _analyze_candidate_gaps(career_service) -> Handler:
    def handler(args: AnalyzeCandidateGaps, ctx: ToolContext) -> ToolOutcome:
        _require(ctx.requirements, "Analyse a job description first so requirements exist.")
        bg = (args.candidate_background or ctx.candidate_background or "").strip()
        _require(bg, "The candidate's background is required to compare gaps.")
        from src.copilot.tools.schemas import RoleRequirements

        role = RoleRequirements(**ctx.requirements)
        gaps = _ok(career_service.analyze_candidate_gaps(bg, role))
        data = gaps.model_dump()
        return ToolOutcome(
            result=data,
            state_patch={"gaps": data, "candidate_background": bg},
            summary=f"match={gaps.stats.match_percentage}%, priorities={len(gaps.priority_gaps or [])}",
            source_count=len(gaps.priority_gaps or []),
        )

    return handler


# --- 3. Preparation Plan Calculator (deterministic) -------------------------


class BuildPreparationPlan(BaseModel):
    """Create a deterministic preparation plan from the priority gaps found by a
    prior gap analysis, the days until the interview and the weekly hours available.
    Use after a gap analysis."""

    days_until_interview: int = Field(ge=1, le=365, description="Days until the interview.")
    hours_per_week: float = Field(gt=0, le=80, description="Hours available to prepare each week.")


def _build_preparation_plan(career_service) -> Handler:
    def handler(args: BuildPreparationPlan, ctx: ToolContext) -> ToolOutcome:
        priority = (ctx.gaps or {}).get("priority_gaps") if ctx.gaps else None
        _require(priority, "Run a gap analysis first to identify priority gaps.")
        from src.copilot.tools.schemas import PriorityGap

        pgs = [PriorityGap(**g) for g in priority]
        plan = _ok(career_service.build_preparation_plan(pgs, args.days_until_interview, args.hours_per_week))
        data = plan.model_dump()
        return ToolOutcome(
            result=data,
            state_patch={"preparation_plan": data},
            summary=f"total_hours={plan.total_available_hours}, allocations={len(plan.allocations or [])}",
            source_count=len(plan.allocations or []),
        )

    return handler


# --- 4. Interview Question Generator (LLM-backed) ---------------------------


class GenerateInterviewQuestions(BaseModel):
    """Generate interview questions grounded in the known role requirements and
    preparation context. Use when the user asks for practice questions.

    Role handling: prefer the role already established in this conversation's
    structured state (a confirmed role, an analysed job description). Only when the
    candidate has EXPLICITLY named a target role in the conversation AND no structured
    role is known yet, pass that role in ``target_role``. Never invent a role the
    candidate did not state."""

    focus: list[str] = Field(default_factory=list, description="Optional focus categories.")
    target_role: str | None = Field(
        default=None,
        max_length=200,
        description="The target role to generate questions for — supply ONLY when the "
        "candidate explicitly named it in the conversation and no structured role is "
        "known yet. Leave empty if the role is already established. Never invent a role.",
    )


def _generate_interview_questions(career_service) -> Handler:
    def handler(args: GenerateInterviewQuestions, ctx: ToolContext) -> ToolOutcome:
        # Conservative role precedence: a role the user CONFIRMED (HITL) or that is
        # already in structured state always wins over a role the model supplied from
        # conversation, so the question tool never silently overrides an established
        # role. The model-supplied ``target_role`` is a fallback ONLY when no
        # structured role exists (e.g. the role was named in conversation but no job
        # description was analysed and no target_role was set on the run).
        structured_role = (
            (ctx.confirmed_target_role or "").strip()
            or (ctx.target_role or "").strip()
            or ((ctx.requirements or {}).get("role_title") or "").strip()
        )
        arg_role = (args.target_role or "").strip()
        role = structured_role or arg_role
        _require(role, "A target role is required — analyse a job description or name the role.")
        reqs: list[str] = []
        if ctx.requirements:
            reqs = list(ctx.requirements.get("required_skills") or []) + list(ctx.requirements.get("technologies") or [])
        from src.agent.usage import capture_tool_usage

        call, usage = capture_tool_usage(
            "GenerateInterviewQuestions",
            lambda: career_service.generate_questions(role, reqs, list(args.focus or [])))
        qset = _ok(call)
        data = qset.model_dump()
        count = sum(len(c.questions) for c in qset.categories)
        patch: dict[str, Any] = {"questions": data}
        # Persist a fallback role into state ONLY when it came from the model argument
        # because structured role state was absent — so later turns retain the
        # now-known role. Never overwrite an existing/confirmed structured role.
        if arg_role and not structured_role:
            patch["target_role"] = arg_role
        return ToolOutcome(
            result=data,
            state_patch=patch,
            summary=f"questions={count}, categories={len(qset.categories)}",
            source_count=count,
            usage=usage,
        )

    return handler


# --- 5. Career knowledge retrieval (Agentic RAG, Phase 6) -------------------


class SearchCareerKnowledge(BaseModel):
    """Search trusted career and labour-market knowledge when the request needs
    factual external evidence about occupations, competencies, compensation, labour
    markets, credentials or established role expectations. Do NOT use it when the
    answer comes from information the user already provided or from an existing
    Career tool result (e.g. rewriting text, or building a plan from known gaps)."""

    query: str = Field(max_length=4000, description="What to look up in career knowledge.")


_MAX_EVIDENCE = 6
# Bounded per-thread retrieval cache: at most this many distinct queries are kept
# (FIFO eviction), so process memory stays bounded over a long conversation (§30).
_RETRIEVAL_CACHE_MAX = 8


def _normalise_query(query: str) -> str:
    """The structured cache key for a retrieval query.

    Case- and whitespace-normalised query text. The normalised query is the COMPLETE
    key material: the deterministic pipeline derives geography (detect_country),
    occupation and lane (route_question) from the query text itself, so a different
    country / role / seniority / recency in the request produces different query text
    → a different key → a cache miss (Germany→France, PM→EM, mid→senior, 2025→current
    all re-retrieve). Job description / candidate background never influence which
    lanes or sources are retrieved, so they are correctly absent from the key.
    """
    return " ".join((query or "").lower().split())


def _retrieval_taint(result: Any) -> dict[str, Any]:
    """Injection-risk summary of THIS retrieval (01A screen counts and highest risk), for tool-call authorization.

    Counts and a 0.0-1.0 number only, never chunk text. A fake or older result without a trace contributes nothing.
    """
    trace = getattr(result, "trace", None)
    risk = getattr(trace, "max_chunk_injection_risk", 0.0)
    quarantined = getattr(trace, "quarantined_chunks", 0)
    flagged = getattr(trace, "flagged_chunks", 0)
    blocked_query = bool(getattr(result, "blocked", False))
    return {
        "max_injection_risk": float(risk) if isinstance(risk, (int, float)) else 0.0,
        "quarantined_chunks": int(quarantined) if isinstance(quarantined, int) else 0,
        "flagged_chunks": int(flagged) if isinstance(flagged, int) else 0,
        **({"max_injection_risk": 1.0} if blocked_query else {}),
    }


_ROLE_FACETS = {"description": "role_definition", "tasks": "role_task", "activity": "activity",
                "skills": "skill", "knowledge": "knowledge", "tech": "technology"}


def _role_link(e, entry, identities, trace):
    """Check the resolved role, catalogue and provenance together, including labelled demos."""
    from src.copilot import constants
    from src.copilot.knowledge.evidence_integrity import (
        ORIGIN_SYNTHETIC, ORIGIN_VERIFIED_REAL, QUALIFICATION_NOT_QUALIFIED,
    )
    from src.copilot.knowledge.retrieval import _RoleBinding

    binding = getattr(e, "_role_binding", None)
    if not isinstance(binding, _RoleBinding) or binding.text != e.text or not isinstance(e.metadata, dict):
        return False
    meta = e.metadata
    integrity = meta.get("integrity")
    code, _, facet = e.evidence_id.rpartition(":")
    if (getattr(entry, "storage_target", None) != constants.LANE_STRUCTURED_ROLE or not isinstance(integrity, dict)
            or (code, e.occupation_title, e.source_id, e.evidence_type) != (
                binding.code, binding.title, binding.source, binding.category)
            or binding.source not in getattr(trace, "sources_considered", ()) or binding.origin != integrity.get("origin_class")
            or integrity.get("qualification") not in (None, QUALIFICATION_NOT_QUALIFIED)
            or e.authority_level != entry.authority_level
            or (e.version is not None and (e.version != binding.edition or e.version != entry.version))
            or (e.reference_year is not None and (e.reference_year != binding.year or e.reference_year != entry.reference_year))
            or not code or not e.occupation_title
            or (code, e.occupation_title) not in identities or code != e.occupation_code
            or _ROLE_FACETS.get(facet.split("-", 1)[0]) != e.evidence_type
            or not e.source_url or e.source_url != entry.source_url
            or not e.publisher or e.publisher != entry.publisher
            or integrity.get("source_id") != e.source_id or e.country != entry.country
            or integrity.get("country") != e.country or integrity.get("geography") != e.geography
            or integrity.get("edition") != e.version or integrity.get("reference_year") != e.reference_year
            or e.geography != entry.region or e.region != entry.region):
        return False
    if meta.get("data_origin") == ORIGIN_SYNTHETIC:
        return (integrity.get("origin_class") == ORIGIN_SYNTHETIC
                and integrity.get("source_backed") is False
                and e.source_title == f"{entry.title} (synthetic sample)")
    return (integrity.get("origin_class") == ORIGIN_VERIFIED_REAL and integrity.get("source_backed") is True
            and meta.get("data_origin") in (None, ORIGIN_VERIFIED_REAL) and e.source_title == entry.title)


def _role_qualification(e, entry, market, selected) -> tuple[bool, str | None]:
    """Only the current source decision may supply a public qualification."""
    from src import knowledge_approval as ka

    key = ka.source_key(None, entry.source_id)
    if (requested := ka.normalise_market(selected)) and requested != market:
        return False, None
    if not key or ka.source_key(e.metadata, e.source_id) != key:
        return False, None
    decision = ka.decide(ka.current(), key, market, source_country=entry.country)
    if not decision.allowed:
        return False, None
    expected = label = None
    if decision.labelled_unqualified:
        expected = "UNQUALIFIED"
    elif decision.general_information:
        expected = "NON_EU_GENERAL_INFORMATION"
        label = ka.US_GENERAL_INFORMATION_LABEL
    if e.metadata.get("source_qualification") != expected or e.metadata.get("source_qualification_label") != label:
        return False, None
    return True, expected


def _destination_key(url: str | None):
    """Compare catalogue destinations locally. Never rewrite a displayed document URL."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname:
            port = 443 if parts.port is None else parts.port
            return parts.scheme, parts.hostname, port, parts.path or "/", parts.query
    except ValueError:
        pass  # An unparseable reference can only match its exact catalogue spelling.
    return url


def _destination_consistent(e, entries, *, named_id=False):
    """Reject a competing registered owner, allowing shared roots and independent documents."""
    from src import knowledge_approval as ka

    if not entries or not e.source_url:
        return True
    key = _destination_key(e.source_url)
    owners = {item.source_id.casefold() for item in entries.values() if _destination_key(item.source_url) == key}
    if not owners:
        return True
    source = e.source_id.casefold()
    registered = {item.source_id.casefold() for item in entries.values()}
    if named_id or source in registered:
        return source in owners
    # Check the registered owner of an edition as well as any publisher claim.
    # Keep the full document ID for provenance and governed records distinct.
    if ":" in source and not source.startswith(ka.GOVERNED_PREFIX):
        manifest_id = (ka.source_key(e.metadata, e.source_id) or "").casefold()
        if manifest_id in registered and manifest_id not in owners:
            return False
    # Older opaque document IDs may carry a catalogue ID or a publisher as their label.
    label = (e.publisher or "").strip().casefold()
    claims = {item.source_id.casefold() for item in entries.values()
              if label and label in (item.source_id.casefold(), item.publisher.casefold())}
    return not claims or not owners.isdisjoint(claims)


def _source_consistent(e, entries):
    """Compare structured provenance with the producer's catalogue before trusting a regenerated citation."""
    from src.copilot import constants
    from src.copilot.knowledge.evidence_integrity import ORIGIN_SYNTHETIC

    if e.retrieval_lane == constants.LANE_STRUCTURED_ROLE:
        return entries is not None  # _role_link checks the catalogue, private binding and occupation.
    if "integrity" in e.metadata:
        integrity = e.metadata["integrity"]
        if not isinstance(integrity, dict) or integrity.get("source_id") != e.source_id:
            return False
        if e.evidence_type == "compensation":
            # Compare each producer field to its own snapshot. Geography can be
            # regional, and older snapshots may carry only a source identifier.
            for field in ("country", "geography", "reference_year"):
                if field in integrity and integrity[field] != getattr(e, field):
                    return False
    if any(e.metadata.get(key, e.source_id) != e.source_id for key in ("manifest_source_id", "source_id")):
        return False
    # Vector chunks cite the document they came from, not a catalogue landing page.
    if e.retrieval_lane == constants.LANE_VECTOR and e.evidence_type == "narrative":
        return _destination_consistent(e, entries)
    if entries is None:
        return False
    if (e.evidence_type == "compensation" and e.evidence_id.startswith("comp:")
            and not e.evidence_id.startswith(f"comp:{e.source_id}:")):
        return False
    entry = entries.get(e.source_id)
    if entry is None:
        # Older opaque references may lack a catalogue record. A structured
        # integrity claim, however, requires an independently identifiable source.
        return "integrity" not in e.metadata and _destination_consistent(e, entries)
    title = entry.title
    if e.metadata.get("data_origin") == ORIGIN_SYNTHETIC:
        title += " (synthetic sample)"
    return (e.source_url == entry.source_url and e.publisher == entry.publisher
            and e.source_title == title)


def _verified_citation(e, c, marker, *, single, entries):
    if not isinstance(e.metadata, dict):
        return None
    if e.evidence_type == "compensation" and e.country and e.geography:
        from src.copilot.knowledge.countries import detect_country_code
        from src.copilot.knowledge.evidence_integrity import geography_applicable

        # A matching snapshot can itself contain conflicting jurisdictions.
        # Check both tags before accepting even a pre-lane citation.
        country = detect_country_code(e.country) or e.country
        geography = e.geography
        if len(geography) == 3:  # The tag policy resolves longer names and regional codes.
            geography = detect_country_code(geography) or geography
        if not geography_applicable(geography, country):
            return None
    expected = e.to_citation(marker)
    named = single and entries is not None and e.source_url and e.source_title and c.source_url == e.source_url
    # Pre-lane results use independent document IDs. Rebuild the public
    # reference only for an unambiguous source ID, label and destination.
    if (named and not e.retrieval_lane and not e.publisher and not e.metadata
            and c.title == c.source == e.source_title and e.source_id.casefold() == c.source.casefold()
            and c.page is None and c.language is None and c.version == e.version):
        return expected if _destination_consistent(e, entries, named_id=True) else None
    if not _source_consistent(e, entries):
        return None
    if c == expected:
        return expected
    # A legacy display name must not supply a second destination.
    if (not named or not e.publisher or not e.publisher.strip()
            or re.search(r"//|:|[\w-]+\.[a-zA-Z]{2,}\b", e.publisher)):
        return None
    entry = entries.get(e.source_id)
    if entry and e.publisher != entry.publisher:
        return None
    if not entry and e.evidence_type != "narrative":
        # An opaque ID cannot authorize a known publisher at another destination.
        destinations = {_destination_key(item.source_url) for item in entries.values()
                        if item.publisher.casefold() == e.publisher.strip().casefold()}
        if destinations and _destination_key(e.source_url) not in destinations:
            return None
    return c if c == expected.model_copy(update={"source": e.publisher, "title": e.source_title}) else None


def _knowledge_projection(result, trace, selected_market=None):
    """Validate marker and source relationships before publishing any part of an item."""
    from collections import Counter

    from src.copilot import constants
    from src.copilot.knowledge import manifest
    from src.copilot.knowledge.evidence_integrity import ORIGIN_SYNTHETIC
    from src.copilot.security.injection import SURFACE_CHUNK, scan_text

    remaining = constants.MAX_CONTEXT_CHARS
    facts, sources, citations = [], [], []
    missing = set(getattr(trace, "missing_facets", ()))
    if getattr(trace, "quarantined_chunks", 0):
        missing.add("screened content")
    items, refs = result.evidence or [], result.citations or []
    if len(items) > _MAX_EVIDENCE:
        missing.add("additional evidence")
    by_marker = {c.marker: c for c in refs}
    counts = Counter(c.marker for c in refs)
    if len(refs) > len(items) and counts.keys() - {f"[{i}]" for i in range(1, len(items) + 1)}:
        missing.add("source evidence")
    identities = set(zip(getattr(trace, "occupation_candidate_codes", ()),
                         getattr(trace, "occupation_candidates", ())))
    try:
        entries = {item.source_id: item for item in manifest.load_manifest()} if items else {}
    except (OSError, ValueError):
        entries = None
    verified = []
    for i, e in enumerate(items[:_MAX_EVIDENCE], 1):
        marker = f"[{i}]"
        c = by_marker.get(marker)
        role = e.retrieval_lane == constants.LANE_STRUCTURED_ROLE
        code, _, facet = e.evidence_id.rpartition(":")
        # A public round-trip loses private attributes. The original occupational
        # identifier still cannot be relabelled as generic evidence.
        role_id = (code and facet.split("-", 1)[0] in _ROLE_FACETS
                   and (code == e.occupation_code or (code, e.occupation_title) in identities))
        role_category = e.evidence_type in _ROLE_FACETS.values()
        reason = e.evidence_type if role_category else ("role evidence" if role else "source evidence")
        if (not e.evidence_id or not c or counts[marker] != 1
                or (not role and (role_category or role_id or hasattr(e, "_role_binding")))):
            missing.add(reason)
            continue
        c = _verified_citation(e, c, marker, single=not role and len(items) == len(refs) == 1, entries=entries)
        if c is None:
            missing.add(reason)
            continue
        qualification = None
        if role:
            entry = entries.get(e.source_id)
            if (not _role_link(e, entry, identities, trace)
                    or not e.text.strip()
                    or scan_text(e.text, surface=SURFACE_CHUNK).flagged):
                missing.add(e.evidence_type if role_category else "role evidence")
                continue
            eligible, qualification = _role_qualification(e, entry, trace.source_approval_market, selected_market)
            if not eligible:
                missing.add(e.evidence_type)
                continue
        verified.append((e, c, role, qualification))

    # Count only validated pairs. A relabelled item cannot suppress its valid neighbour.
    keys = Counter((e.source_id, e.evidence_id) for e, *_ in verified)
    for e, c, role, qualification in verified:
        if keys[e.source_id, e.evidence_id] != 1:
            missing.add("source evidence")
            continue
        if role:
            if len(e.text) > remaining:
                missing.add(e.evidence_type)
                continue
            if e.metadata.get("data_origin") == ORIGIN_SYNTHETIC:
                missing.add(e.evidence_type)
            else:
                remaining -= len(e.text)
                facts.append({"marker": c.marker, "type": e.evidence_type, "text": e.text,
                              "country": e.country, "qualification": qualification})
        sources.append({"title": e.source_title, "source_url": e.source_url, "evidence_type": e.evidence_type,
                        "geography": e.geography, "occupation_title": e.occupation_title,
                        "reference_year": e.reference_year})
        citations.append({"marker": c.marker, "title": c.title, "source": c.source, "page": c.page})
    return sources, citations, facts, sorted(missing)


def _eligibility_failure(usage=None):
    return ToolOutcome(
        result={"error": "Knowledge eligibility changed. Start a new run."},
        state_patch={"retrieval_used": True, "last_error": "knowledge_eligibility_changed",
                     "evidence": [], "citations": [], "pending_action": None},
        summary="Eligibility changed", usage=usage,
    )


def _search_career_knowledge(career_service) -> Handler:
    def handler(args: SearchCareerKnowledge, ctx: ToolContext) -> ToolOutcome:
        query = (args.query or "").strip()
        _require(query, "A search query is required.")

        # Duplicate-retrieval protection (§28): an equivalent factual request already
        # answered in THIS thread reuses the cached evidence instead of paying for the
        # deterministic pipeline again. The cache is bounded and thread-scoped (never
        # shared across users or runs). A materially different question (different
        # country/role/seniority/recency) has different query text ⇒ a different key ⇒
        # a miss (see _normalise_query).
        scope = retrieval_scope(ctx.market)
        if ctx.retrieval_scope is not None and ctx.retrieval_scope != scope:
            return _eligibility_failure()
        # Never replay an observation cached before publisher binding.
        identity = ("bound-role-v1", _normalise_query(query), scope, ctx.user_id,
                    ctx.run_id, ctx.confirmed_target_role)
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        cache = list(ctx.retrieval_cache or [])
        hit = next((e for e in cache if e.get("key") == key), None)
        if hit is not None:
            observation = hit["observation"]
            ev, cit = observation["sources"], observation["citations"]
            if scope != retrieval_scope(ctx.market):
                return _eligibility_failure()
            return ToolOutcome(
                result={**observation, "reused": True},
                state_patch={"retrieval_used": True, "last_retrieval_query": query,
                             "evidence": ev, "citations": cit,
                             "untrusted_context": hit["risk"],
                             "resolved_occupation": hit.get("resolved_occupation"),
                             "resolved_geography": hit.get("resolved_geography")},
                summary=f"reused prior retrieval ({len(ev)} sources)",
                source_count=len(ev),
                cache="hit",
            )

        # Delegate to the RETRIEVAL-ONLY operation (deterministic router, hybrid +
        # structured retrieval, geographic precedence, evidence, citations,
        # security). It executes NO other Career tools and NO answer synthesis — the
        # agent, not this tool, decides what to do with the retrieved evidence.
        from src.agent.usage import capture_tool_usage
        from src.application.errors import ApplicationError
        from src.application.models import KnowledgeSearchRequest

        retrieval_usage = None
        try:
            # Retrieval routing is deterministic; capture usage ONLY if a real model
            # call actually happens inside it (e.g. query translation) — never fabricate.
            result, retrieval_usage = capture_tool_usage(
                "SearchCareerKnowledge",
                lambda: career_service.search_knowledge(KnowledgeSearchRequest(
                    query=query, market=ctx.market,
                    job_description=ctx.job_description,
                    candidate_background=ctx.candidate_background,
                )))
        except ApplicationError as exc:
            raise AgentToolError("Career knowledge is temporarily unavailable.",
                                 category=TOOL_FAILURE_EXECUTION_FAILED) from exc
        except Exception as exc:  # noqa: BLE001 - never leak a raw retrieval/provider error
            raise AgentToolError("Career knowledge could not be searched.",
                                 category=TOOL_FAILURE_EXECUTION_FAILED) from exc

        if scope != retrieval_scope(ctx.market):
            return _eligibility_failure(retrieval_usage)

        # A blocked retrieval (the query itself tripped the injection guard) is safe
        # DATA for the agent, not a tool crash.
        if getattr(result, "blocked", False):
            observation = {
                "has_evidence": False, "insufficient_evidence": True,
                "sources": [], "citations": [],
                "note": "The request could not be searched safely.",
            }
            return ToolOutcome(
                result=observation,
                state_patch={"retrieval_used": True, "last_retrieval_query": query,
                             "evidence": [], "citations": [],
                             "untrusted_context": _retrieval_taint(result)},
                summary="blocked=true, sources=0",
                source_count=0,
                usage=retrieval_usage,
                cache="miss",  # the pipeline was invoked; nothing cacheable is stored
            )

        trace = getattr(result, "trace", None)
        sources, citations, facts, missing = _knowledge_projection(result, trace, ctx.market)
        has_evidence = bool(sources or citations)
        # NOTE: no synthesized answer here — retrieval returns evidence only; the
        # LangGraph agent decides how to use/explain it.
        observation = {
            "has_evidence": has_evidence,
            "insufficient_evidence": bool(missing or getattr(result, "insufficient_evidence", not has_evidence)),
            "facts": facts,
            "missing": missing,
            "market": getattr(trace, "source_approval_market", None),
            "sources": sources,
            "citations": citations,
        }
        patch = {
            "evidence": sources,
            "citations": citations,
            "retrieval_used": True,
            "last_retrieval_query": query,
            "resolved_occupation": getattr(result, "resolved_occupation", None) or None,
            "resolved_geography": getattr(result, "resolved_geography", None),
            "untrusted_context": _retrieval_taint(result),
        }
        # Agentic HITL (Phase 8): when the DETERMINISTIC pipeline reports an ambiguous
        # occupation, don't guess — pause for the user to confirm the role. The
        # candidates come from the pipeline trace (public occupation titles).
        candidates = list(getattr(getattr(result, "trace", None), "occupation_candidates", []) or [])
        clarifying = bool(getattr(result, "clarify", None)) and len(candidates) > 1 and not ctx.confirmed_target_role
        if scope != retrieval_scope(ctx.market):
            return _eligibility_failure(retrieval_usage)
        if clarifying:
            observation["clarify"] = result.clarify
            patch["pending_action"] = confirm_role_action(candidates)
        else:
            # Store the resolved evidence in the bounded thread cache so an equivalent
            # request later in the thread is served without a second pipeline call. We
            # do NOT cache an ambiguous (clarify) result — it is not yet resolved. Only
            # safe, already-bounded evidence/citations are stored (never keys are logged).
            entry = {
                "key": key,
                "observation": observation,
                "risk": patch["untrusted_context"],
                "resolved_occupation": patch["resolved_occupation"],
                "resolved_geography": patch["resolved_geography"],
            }
            patch["retrieval_cache"] = (cache + [entry])[-_RETRIEVAL_CACHE_MAX:]
        return ToolOutcome(
            result=observation,
            state_patch=patch,
            summary=f"lane={getattr(result, 'retrieval_lane', None)}, strategy={getattr(result, 'retrieval_strategy', None)}, sources={len(sources)}",
            source_count=len(sources),
            usage=retrieval_usage,
            cache="miss",
        )

    return handler


# --- 6. Propose preparation memory (HITL action tool, Phase 8) ---------------


class ProposePreparationMemory(BaseModel):
    """Propose ONE concise, genuinely reusable preparation fact for the user to
    approve saving (a recurring gap, strength, completed topic, preference, goal or
    target role). This does NOT save anything — it asks the user for approval. Use it
    sparingly, never for ordinary facts, whole analyses, job descriptions or chatter."""

    category: str = Field(description="One of the fixed preparation-memory categories.")
    summary: str = Field(max_length=500, description="A concise fact to remember (not a transcript/JD/CV).")
    target_role: str | None = Field(default=None, max_length=200, description="Optional role this relates to.")


def _propose_preparation_memory(career_service) -> Handler:
    def handler(args: ProposePreparationMemory, ctx: ToolContext) -> ToolOutcome:
        from src.memory import MemoryCategory

        try:
            category = MemoryCategory.from_value(args.category).value
        except ValueError as exc:
            raise AgentToolError("That memory category is not allowed.",
                                 category=TOOL_FAILURE_INVALID_ARGUMENTS) from exc
        summary = (args.summary or "").strip()
        _require(summary, "A memory summary is required to propose it.")
        role = (args.target_role or "").strip() or None
        # Propose ONLY — no persistence here. The human-review node persists on approval.
        candidate = {"category": category, "summary": summary, "target_role": role}
        return ToolOutcome(
            result={"proposed": True, "awaiting_approval": True, **candidate},
            state_patch={
                "memory_candidate": candidate,
                "pending_action": approve_memory_action(
                    category=category, summary=summary, target_role=role),
            },
            summary=f"proposed memory: category={category}",
            source_count=0,
        )

    return handler


# --- 7. Request Interview Practice handoff (HITL action tool, Phase 8) -------


class RequestPracticeHandoff(BaseModel):
    """Ask the user to approve moving from preparation into Interview Practice. Use
    only once a preparation plan / requirements exist. This does NOT start an
    interview — it requests approval; the existing interview endpoint creates the
    session afterwards."""

    ready: bool = Field(default=True, description="Set true when preparation is ready to practise.")


def _request_practice_handoff(career_service) -> Handler:
    def handler(args: RequestPracticeHandoff, ctx: ToolContext) -> ToolOutcome:
        requirements = ctx.requirements or {}
        role = (ctx.target_role or requirements.get("role_title") or "").strip()
        _require(role, "A target role and a preparation plan are needed before a handoff.")
        priorities = (ctx.gaps or {}).get("priority_gaps") if ctx.gaps else None
        priority_count = len(priorities or [])
        return ToolOutcome(
            result={"handoff_requested": True, "awaiting_approval": True, "target_role": role},
            state_patch={
                "pending_action": approve_handoff_action(
                    target_role=role, priority_count=priority_count),
            },
            summary=f"handoff requested: priorities={priority_count}",
            source_count=0,
        )

    return handler


class ResearchCurrentMarket(BaseModel):
    """Retrieve bounded, CURRENT job-market or explicit company-site evidence when the answer
    depends on recent information not reliably available in local career knowledge — current
    openings, live advertised salary, whether a company is hiring, or what a company's own public
    page (given its URL) says. Uses ONLY approved market APIs and validated official/company
    public URLs. Prefer SearchCareerKnowledge for occupation facts, skills, responsibilities,
    education and official historical/statistical compensation; use this ONLY for time-sensitive
    or company-specific needs."""

    intent: str = Field(description="One of: job_market, advertised_salary, current_vacancies, "
                        "company_context, hiring_activity.")
    role: str | None = Field(default=None, max_length=120, description="Occupation/role, if any.")
    location_country: str | None = Field(default=None, max_length=40,
                                         description="Country name or ISO-2 (e.g. Germany/DE).")
    location_city: str | None = Field(default=None, max_length=80)
    company: str | None = Field(default=None, max_length=120)
    company_url: str | None = Field(default=None, max_length=500,
                                    description="Explicit public company URL (company_context only).")
    industry: str | None = Field(default=None, max_length=120)
    results_limit: int = Field(default=10, ge=1, le=25)


_COUNTRY_ALIASES = {"germany": "DE", "deutschland": "DE", "united states": "US", "usa": "US",
                    "united kingdom": "UK", "uk": "UK", "great britain": "UK"}
_MARKET_EVIDENCE_MAX = 6


def _research_current_market(research_service) -> Handler:
    def handler(args: ResearchCurrentMarket, ctx: ToolContext) -> ToolOutcome:
        from src.copilot.research.models import (
            CurrentMarketResearchRequest, Geography, ResearchIntent, ResearchStatus)

        # Operator pause (§21): while current-market research is paused, abstain safely rather
        # than calling an external provider (cost/incident control).
        from src.application.pause import check_paused

        if check_paused("current_market"):
            raise AgentToolError("Current-market research is temporarily paused.",
                                 category=TOOL_FAILURE_EXECUTION_FAILED)

        try:
            intent = ResearchIntent(args.intent.strip().lower())
        except ValueError:
            raise AgentToolError(
                "intent must be one of: job_market, advertised_salary, current_vacancies, "
                "company_context, hiring_activity.", category=TOOL_FAILURE_INVALID_ARGUMENTS) from None

        country = (args.location_country or "").strip()
        country = _COUNTRY_ALIASES.get(country.lower(), country.upper() if len(country) == 2 else country)
        geo = Geography(country=country or None, city=(args.location_city or None)) \
            if (country or args.location_city) else None
        request = CurrentMarketResearchRequest(
            intent=intent, role=(args.role or None), location=geo,
            company=(args.company or None), company_url=(args.company_url or None),
            industry=(args.industry or None), results_limit=args.results_limit)

        try:
            result = research_service.research(request)
        except Exception as exc:  # noqa: BLE001 - never leak a raw provider/network error
            raise AgentToolError("Current-market research is temporarily unavailable.",
                                 category=TOOL_FAILURE_EXECUTION_FAILED) from exc

        # Compact, safe evidence for the model (no raw payloads); labelled by source type.
        ev_dicts = []
        for e in result.evidence[:_MARKET_EVIDENCE_MAX]:
            ev_dicts.append({
                "title": e.title, "source_url": e.public_url,
                "evidence_type": _EVIDENCE_TYPE_OF.get(e.source_type.value, "current_market"),
                "geography": e.country or (e.region or None),
                "occupation_title": e.role, "reference_year": None,
                "provider": e.provider, "company": e.company,
                "advertised_salary": (e.advertised_salary.model_dump() if e.advertised_salary else None),
                "self_reported": bool(e.metadata.get("self_reported")),
            })
        observation = {
            "status": result.status.value, "intent": intent.value, "provider": result.provider,
            "source_category": (result.source_category.value if result.source_category else None),
            "result_count": result.result_count,
            "provider_reported_total": result.provider_reported_total,
            "retrieved_at": (result.retrieved_at.isoformat() if result.retrieved_at else None),
            "effective_as_of": result.effective_as_of,
            "summary_facts": result.summary_facts,
            "sample_statistic": (result.sample_statistic.model_dump(mode="json")
                                 if result.sample_statistic else None),
            "sources": ev_dicts, "warnings": result.warnings,
            "insufficient_evidence": result.status in (
                ResearchStatus.INSUFFICIENT_EVIDENCE, ResearchStatus.UNAVAILABLE,
                ResearchStatus.RATE_LIMITED),
        }
        # Surface external sources to the candidate via the EXISTING evidence projection, with
        # distinct evidence_type labels — WITHOUT setting retrieval_used (that stays owned by
        # SearchCareerKnowledge, keeping the deterministic agent gate/metrics unchanged).
        merged_evidence = list(ctx.evidence or []) + ev_dicts
        patch = {"evidence": merged_evidence,
                 "external_research_used": True,
                 "external_research_status": result.status.value}
        return ToolOutcome(
            result=observation, state_patch=patch,
            summary=(f"external_research={result.status.value}, provider={result.provider}, "
                     f"sources={result.result_count}"),
            source_count=result.result_count,
            cache=("hit" if result.cache_hit else "miss"),
        )
    return handler


# ExternalEvidence source category → candidate-facing evidence_type label (§40/§41).
_EVIDENCE_TYPE_OF = {
    "authorized_market_api": "advertised_market",
    "company_official_web": "company_web",
    "official_public_web": "official_web",
}


def build_career_tools(career_service, research_service=None) -> list[tuple[type[BaseModel], Handler]]:
    """The six real Career tools, bound to a CareerApplicationService (+ an external-research
    service for the sixth, bounded current-market tool)."""
    if research_service is None:
        from src.copilot.research.service import default_research_service
        research_service = default_research_service()
    return [
        (AnalyzeJobDescription, _analyze_job_description(career_service)),
        (AnalyzeCandidateGaps, _analyze_candidate_gaps(career_service)),
        (BuildPreparationPlan, _build_preparation_plan(career_service)),
        (GenerateInterviewQuestions, _generate_interview_questions(career_service)),
        (SearchCareerKnowledge, _search_career_knowledge(career_service)),
        (ResearchCurrentMarket, _research_current_market(research_service)),
    ]


def build_human_action_tools(career_service) -> list[tuple[type[BaseModel], Handler]]:
    """HITL action tools (Phase 8) — SEPARATE from the Career evidence tools.

    These do not analyse, calculate or persist anything; they PROPOSE a decision
    that pauses the graph for human approval (memory proposal, practice handoff).
    Role confirmation is triggered deterministically inside SearchCareerKnowledge.
    """
    return [
        (ProposePreparationMemory, _propose_preparation_memory(career_service)),
        (RequestPracticeHandoff, _request_practice_handoff(career_service)),
    ]
