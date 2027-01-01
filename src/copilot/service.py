"""CareerIntelligenceService — the single orchestration layer.

Combines advanced RAG and domain tool calling into one explainable, non-autonomous
LangChain workflow so the Streamlit layer calls a domain service instead of wiring
retrieval, translation and tools itself:

    input validation -> intent understanding -> query translation
    -> retrieval requirement -> hybrid retrieval -> tool requirement
    -> tool execution -> bounded (trust-separated) context -> OpenRouter
    -> grounded response (citations + tools used)

Every stage has a controlled fallback: a failure degrades the result and is
recorded in the trace — it never crashes the Streamlit session.
"""

from __future__ import annotations

import inspect
import re
import time
from dataclasses import dataclass, field, replace

from src.copilot import constants
from src.copilot.cache import TTLCache
from src.copilot.config import CopilotConfig
from src.copilot.models import (
    ChatResponse,
    Citation,
    KnowledgeEvidence,
    RetrievalResult,
    TranslatedQuery,
)
from src.copilot.rag.responder import Responder
from src.copilot.rag.routing import route_for_intent
from src.copilot.rag import localized
from src.copilot.rag.attribution import apply_source_language_notices, check_citations, sources_from_citations
from src.copilot.rag.synthesis import build_evidence_messages
from src.copilot.rag.translation import QueryTranslator
from src.copilot.retrieval.fusion import reciprocal_rank_fusion
from src.copilot.retrieval.hybrid import HybridRetriever
from src.copilot.retrieval.keyword import KeywordRetriever
from src.copilot.retrieval.vector import VectorRetriever
from src.copilot.security import guard_output, scan_text, screen_results, validate_input
from src.copilot.security.grounding_policy import EvidenceView, enforce as enforce_grounding_policy
from src.copilot.tools import ToolInvoker, build_tool_registry

_REFUSAL_MESSAGE = (
    "I can't help with that request — it appears to try to override my "
    "instructions or access protected information. I can help with career "
    "guidance, job analysis and interview preparation."
)

__all__ = [
    "CareerIntelligenceService", "OrchestrationResult", "PipelineTrace",
    "KnowledgeRetrievalResult",
]

_MARKER_RE = re.compile(r"\[(\d+)\]")


@dataclass
class PipelineTrace:
    """Safe, inspector-facing trace of the pipeline (no hidden reasoning)."""

    intent: str = "other"
    rag_required: bool = False
    rag_used: bool = False
    tools_planned: list[str] = field(default_factory=list)
    tools_invoked: list[str] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    vector_results: list[RetrievalResult] = field(default_factory=list)
    keyword_results: list[RetrievalResult] = field(default_factory=list)
    fused_results: list[RetrievalResult] = field(default_factory=list)
    evidence_sources: list[str] = field(default_factory=list)
    # Retrieval lane chosen by the knowledge router (drives structured retrieval).
    retrieval_lane: str = ""
    # Structured multi-lane retrieval (inspector).
    detected_country: str | None = None
    resolved_occupation: str = ""
    occupation_candidates: list[str] = field(default_factory=list)
    # P10D-R1: the ONE occupation-grounding decision shared by answer() and retrieve_evidence(): known | ambiguous | unsupported | general ("" before it runs).
    occupation_grounding: str = ""
    occupation_candidate_codes: list[str] = field(default_factory=list)
    narrative_withheld: int = 0
    sources_considered: list[str] = field(default_factory=list)
    source_precedence: list[str] = field(default_factory=list)
    structured_queries: list[str] = field(default_factory=list)
    structured_record_count: int = 0
    coverage_notes: list[str] = field(default_factory=list)
    structured_incomplete: bool = False
    missing_facets: list[str] = field(default_factory=list)
    # RAG metrics (safe; counts + latency only).
    retrieval_strategy: str = ""
    translated_query_count: int = 0
    context_count: int = 0
    retrieval_latency_ms: float = 0.0
    # Hybrid calibration + reranker (OPT-1B/OPT-2) — safe labels only.
    effective_vector_weight: float = 0.0
    effective_keyword_weight: float = 0.0
    weight_strategy: str = "default_equal"
    weight_reason_code: str = "DEFAULT_EQUAL"
    reranker_used: bool = False
    reranker_provider: str = "none"
    reranked_count: int = 0
    reranker_latency_ms: float = 0.0
    # Caching + cost mode (OPT-4).
    translation_cache_hit: bool = False
    structured_cache_hit: bool = False
    quality_mode: str = "balanced"
    # Security.
    input_verdict: str = "allow"
    input_indicators: list[str] = field(default_factory=list)
    blocked: bool = False
    excluded_chunks: int = 0
    # 01A: retrieved-chunk injection screen, counts only (never chunk text): chunks quarantined before context, chunks kept but flagged, highest risk 0.0-1.0.
    quarantined_chunks: int = 0
    flagged_chunks: int = 0
    max_chunk_injection_risk: float = 0.0
    output_findings: list[str] = field(default_factory=list)
    # Owner policy A/B/C: the approved response class of the final answer ("" when no model answer was produced).
    response_class: str = ""
    source_approval_market: str | None = None


@dataclass
class PipelinePlan:
    """A dry-run description of what a query *would* trigger — no LLM, no cost.

    Built entirely from deterministic heuristics (heuristic translation, the
    regex router, the fixed intent→route table) so the user can preview the
    intended steps before spending a synthesis call.
    """

    query: str
    intent: str
    retrieval_lane: str
    lane_reason: str
    detected_country: str | None
    rag_required: bool
    tools_planned: list[str] = field(default_factory=list)
    tools_expected_to_run: list[str] = field(default_factory=list)
    tools_skipped_no_input: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class PreparationArtifacts:
    """Typed, ephemeral tool outputs kept for the Career → Interview handoff.

    These are the *raw* typed results the Chat pipeline already computed (role
    requirements, gap analysis, preparation plan, question set). They are
    deliberately kept OFF :class:`ChatResponse` so they are never logged,
    serialised into chat history, surfaced in the RAG Inspector, added to usage
    logs, or placed in the safe ToolExecution summaries — they are session /
    handoff state only, consumed to build a ``PreparationContext``.
    """

    role_requirements: object | None = None
    gap_result: object | None = None
    preparation_plan: object | None = None
    question_set: object | None = None

    def is_empty(self) -> bool:
        return not any((self.role_requirements, self.gap_result,
                        self.preparation_plan, self.question_set))


@dataclass
class ToolRunOutcome:
    """Internal return contract for :meth:`_run_tools`."""

    executions: list = field(default_factory=list)
    summaries: list = field(default_factory=list)
    artifacts: PreparationArtifacts = field(default_factory=PreparationArtifacts)


@dataclass
class OrchestrationResult:
    """The service's result: a grounded response plus the pipeline trace.

    ``preparation_artifacts`` carries typed handoff state (see
    :class:`PreparationArtifacts`); it is never merged into ``response``.
    """

    response: ChatResponse
    trace: PipelineTrace
    preparation_artifacts: PreparationArtifacts | None = None

    @property
    def answer(self) -> str:
        return self.response.answer

    @property
    def citations(self):
        return self.response.citations

    @property
    def retrieved(self):
        return self.response.retrieved

    @property
    def tool_calls(self):
        return self.response.tool_calls


@dataclass
class KnowledgeRetrievalResult:
    """Typed result of the retrieval-ONLY operation (Agentic RAG boundary).

    This is the **complete deterministic evidence-retrieval layer** — input
    validation, injection scanning, query translation, occupation/geography
    resolution, deterministic routing, hybrid + structured retrieval, RRF fusion,
    optional reranking, retrieval security screening, geographic source precedence,
    evidence assembly and citation creation — WITHOUT Career tool execution and
    WITHOUT final answer synthesis. The caller (e.g. the LangGraph agent) decides
    what to do with the evidence.

    It carries only safe, serialisable data plus the inspector-facing
    :class:`PipelineTrace`; it never exposes embeddings, raw store rows or provider
    payloads.
    """

    evidence: list[KnowledgeEvidence] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    resolved_occupation: str = ""
    resolved_geography: str | None = None
    retrieval_lane: str = ""
    retrieval_strategy: str = ""
    source_count: int = 0
    insufficient_evidence: bool = True
    blocked: bool = False
    refusal: str | None = None
    clarify: str | None = None
    # Phase 7C §40: whether the evidence is grounded in a resolved, KNOWN occupation.
    # When a query NAMES an occupation the knowledge base does not contain, the pipeline
    # must not present similar narrative chunks as if they were about that role — such
    # evidence is suppressed (occupation_grounded=False, insufficient). When a query names
    # no specific occupation and only general narrative is found, it is returned but flagged
    # general_evidence=True so the candidate layer can label it as general guidance.
    occupation_grounded: bool = False
    general_evidence: bool = False
    # Safe, inspector-facing trace (no hidden reasoning, no raw provider payload).
    trace: PipelineTrace = field(default_factory=PipelineTrace)


@dataclass
class _EvidenceBundle:
    """Internal result of the shared retrieval stages (used by BOTH the retrieval-
    only operation and the full ``answer`` pipeline). Not a public type."""

    trace: PipelineTrace
    route: object | None = None
    route_decision: object | None = None
    translated: object | None = None
    cleaned_query: str = ""
    job_description: str | None = None
    candidate_background: str | None = None
    results: list = field(default_factory=list)  # narrative RetrievalResult(s)
    structured_evidence: list = field(default_factory=list)
    coverage_notes: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)
    citations: list = field(default_factory=list)
    blocked: bool = False
    stop_message: str | None = None
    clarify: str | None = None


_LABOUR_LANES = (constants.LANE_FORECAST, constants.LANE_OPENINGS, constants.LANE_SHORTAGE)


class CareerIntelligenceService:
    """Domain service that orchestrates RAG + tools into one grounded answer."""

    def __init__(
        self,
        *,
        config: CopilotConfig | None = None,
        retriever=None,
        translator: QueryTranslator | None = None,
        tool_invoker: ToolInvoker | None = None,
        synthesis_responder: Responder | None = None,
        knowledge_coordinator=None,
        translation_cache: TTLCache | None = None,
        governed_retriever=None,
        top_k: int = constants.DEFAULT_TOP_K,
        max_context_chars: int = constants.MAX_CONTEXT_CHARS,
    ) -> None:
        self.config = config
        self.retriever = retriever
        self.translator = translator or QueryTranslator(config=config)
        self.tool_invoker = tool_invoker or ToolInvoker(build_tool_registry(config=config))
        self._synthesis_responder = synthesis_responder
        # Structured retrieval is injected: production (UI/new tests) provides a
        # coordinator over the real/fixture stores; when absent the service runs
        # the existing vector-only path unchanged (keeps prior tests hermetic).
        self.knowledge_coordinator = knowledge_coordinator
        # P10B-W10.8: optional retriever over GOVERNED (Admin-approved, activated) knowledge. It checks the control plane for the
        # active set on every call; when none is active it returns nothing and legacy retrieval is unchanged.
        self.governed_retriever = governed_retriever
        # Quality/cost mode: "quality" (freshest, cache bypassed), "balanced"
        # (default), or "cheap" (smaller top-k, cache on). Unknown -> balanced.
        mode = (getattr(config, "quality_mode", "balanced") or "balanced").lower()
        self.quality_mode = mode if mode in ("quality", "balanced", "cheap") else "balanced"
        if self.quality_mode == "cheap":
            top_k = max(1, min(top_k, constants.CHEAP_MODE_TOP_K))
        self.top_k = top_k
        self.max_context_chars = max_context_chars
        # Session-scoped TTL cache for deterministic translation reuse (OPT-4).
        # A caller (Streamlit) may inject a cache that outlives per-query service
        # instances; otherwise we build a fresh, instance-local one.
        if translation_cache is not None:
            self._translation_cache = translation_cache
        else:
            ttl = getattr(config, "query_cache_ttl_seconds", 300) if config else 300
            cap = getattr(config, "query_cache_max_entries", 256) if config else 256
            self._translation_cache = TTLCache(ttl_seconds=ttl, max_entries=cap)

    # -- public API --------------------------------------------------------

    def answer(
        self,
        query: str,
        *,
        job_description: str | None = None,
        candidate_background: str | None = None,
        days_until_interview: int | None = None,
        hours_per_week: float | None = None,
        question_focus: list[str] | None = None,
        company_context=None,
        model: str | None = None,
        progress=None,
        conversation_language: str | None = None,
        market: str | None = None,
    ) -> OrchestrationResult:
        # Stages 1–8 (validation → routing → hybrid + structured retrieval →
        # evidence assembly) are the SHARED evidence-retrieval layer, reused by the
        # retrieval-only operation. ``answer`` then adds Career tool execution and
        # OpenRouter synthesis on top.
        bundle = self._gather_evidence(
            query,
            job_description=job_description,
            candidate_background=candidate_background,
            progress=progress,
            market=market,
        )
        trace = bundle.trace

        def _step(label: str) -> None:
            if progress is not None:
                try:
                    progress(label)
                except Exception:  # pragma: no cover - progress must never break the run
                    pass

        if bundle.stop_message is not None:
            # Validation failure or injection block — a safe plain result.
            return self._plain_result(bundle.stop_message, trace)

        # If the occupation is genuinely ambiguous, ask to clarify rather than
        # guessing — but only for a pure structured question (no vector evidence,
        # no tools planned) so we never suppress an otherwise-answerable turn.
        if bundle.clarify and not bundle.route.tools:
            return self._plain_result(bundle.clarify, trace)

        # 6) Tool requirement + 7) tool execution (controlled) — answer() ONLY.
        if bundle.route.tools:
            _step("Running tools")
        tool_outcome = self._run_tools(
            bundle.route,
            trace,
            job_description=bundle.job_description,
            candidate_background=bundle.candidate_background,
            days_until_interview=days_until_interview,
            hours_per_week=hours_per_week,
            question_focus=question_focus,
            results=bundle.results,
        )
        tool_execs = tool_outcome.executions
        tool_summaries = tool_outcome.summaries

        evidence, sections, citations = bundle.evidence, bundle.sections, bundle.citations

        # 9) OpenRouter synthesis over the multi-section evidence — answer() ONLY.
        _step("Preparing response")
        company_summary = None
        if company_context is not None:
            try:
                company_summary = company_context.safe_summary()
                trace.notes.append("Company context supplied (time-sensitive; labelled).")
            except Exception:  # noqa: BLE001 - never break the turn on company context
                company_summary = None
        messages = build_evidence_messages(
            query=bundle.cleaned_query,
            sections=sections,
            tool_summaries=tool_summaries,
            job_description=bundle.job_description,
            candidate_background=bundle.candidate_background,
            coverage_notes=bundle.coverage_notes,
            company_summary=company_summary,
            language=conversation_language,
        )
        answer_text, usage = self._synthesize(
            messages, trace, rag_required=trace.rag_required,
            results=bundle.results, tool_summaries=tool_summaries, model=model,
            structured_evidence=bundle.structured_evidence, coverage_notes=bundle.coverage_notes,
            language=conversation_language,
        )

        # Output guard: redact secret-like strings, flag leakage / bad citations.
        allowed_markers = {c.marker for c in citations}
        guarded = guard_output(answer_text, allowed_markers=allowed_markers)
        answer_text = guarded.safe_answer
        if guarded.findings:
            trace.output_findings = guarded.findings
            trace.notes.extend(guarded.findings)

        # Owner-approved grounding policies A and C (2026-10-19): one deterministic layer; local edits only, never a rewrite of evidence-backed text.
        views = [EvidenceView(marker=f"[{i}]", text=e.text, evidence_type=e.evidence_type, country=e.country) for i, e in enumerate(evidence, start=1)]
        policy = enforce_grounding_policy(
            answer_text, evidence=views, query=bundle.cleaned_query, resolved_country=trace.detected_country, language=conversation_language,
            allowed_text=" ".join(list(tool_summaries or []) + [bundle.job_description or "", bundle.candidate_background or ""]),
        )
        answer_text = policy.answer
        trace.response_class = policy.response_class
        if policy.removed_markers:
            # Keep markers, citations and displayed sources consistent: evidence whose citation the policy removed (another country's compensation, unrelated passage) is not shown as support.
            gone = set(policy.removed_markers)
            evidence = [e for i, e in enumerate(evidence, start=1) if f"[{i}]" not in gone]
        if policy.findings:
            trace.output_findings = list(trace.output_findings or []) + policy.findings
            trace.notes.extend(policy.findings)

        # 10) Citations map to referenced, real evidence (structured or narrative).
        referenced = {f"[{n}]" for n in _MARKER_RE.findall(answer_text)}
        cited = [c for c in citations if c.marker in referenced]

        # 06D (LG-06): every citation maps to a real retrieved source, and a cited source in another language than the conversation is announced as
        # such (language stated, the report is a translation, the original wording quoted unchanged). The answer text itself is never rewritten.
        retrieved_sources = sources_from_citations(citations, {c.marker: e.text for c, e in zip(citations, bundle.evidence)})
        attribution_issues = check_citations(answer_text, cited, retrieved_sources)
        answer_text, attribution = apply_source_language_notices(answer_text, retrieved_sources, conversation_language=conversation_language)
        attribution_issues = list(dict.fromkeys(attribution_issues + attribution.issues))
        if attribution_issues:
            trace.output_findings = list(trace.output_findings or []) + [f"citation attribution: {i}" for i in attribution_issues]

        response = ChatResponse(
            answer=answer_text,
            citations=cited,
            retrieved=bundle.results,
            evidence=evidence,
            tool_calls=[te.execution for te in tool_execs],
            translated_query=bundle.translated,
            usage=usage,
        )
        return OrchestrationResult(
            response=response, trace=trace,
            preparation_artifacts=tool_outcome.artifacts,
        )

    # -- retrieval-only operation (Agentic RAG boundary) -------------------

    def retrieve_evidence(
        self,
        query: str,
        *,
        job_description: str | None = None,
        candidate_background: str | None = None,
        progress=None,
        market: str | None = None,
    ) -> KnowledgeRetrievalResult:
        """Run ONLY the deterministic evidence-retrieval layer and return typed
        evidence + citations — no Career tools, no final answer synthesis.

        This is the boundary the agent's ``SearchCareerKnowledge`` tool uses: the
        agent decides *whether* to retrieve; this method (and the deterministic
        router inside it) decides *which* lanes/sources are queried. It executes the
        exact same shared stages as :meth:`answer` up to evidence assembly — input
        validation, injection scan, query translation, routing, hybrid + structured
        retrieval, screening, precedence and citations — then stops.

        Note on query translation: the shared stages may consult the configured
        translation model to expand the query (an established part of retrieval),
        but the FINAL grounded-answer synthesis model is never invoked here.
        """
        bundle = self._gather_evidence(
            query,
            job_description=job_description,
            candidate_background=candidate_background,
            progress=progress,
            market=market,
        )
        trace = bundle.trace
        if bundle.blocked:
            return KnowledgeRetrievalResult(
                blocked=True, refusal=bundle.stop_message,
                insufficient_evidence=True, trace=trace,
            )
        if bundle.stop_message is not None:
            # Validation failure (e.g. empty query) — safe, no evidence.
            return KnowledgeRetrievalResult(insufficient_evidence=True, trace=trace)

        # Phase 7C §39/§40 occupation grounding, now the SAME decision answer() applies (P10D-R1): see ``_apply_occupation_grounding``.
        grounding = trace.occupation_grounding
        if grounding == "ambiguous":
            return KnowledgeRetrievalResult(
                evidence=[], citations=[], resolved_occupation="",
                resolved_geography=trace.detected_country, retrieval_lane=trace.retrieval_lane,
                retrieval_strategy=trace.retrieval_strategy, source_count=0,
                insufficient_evidence=True, occupation_grounded=False,
                general_evidence=False, clarify=bundle.clarify, trace=trace,
            )
        if grounding == "unsupported":
            return KnowledgeRetrievalResult(
                evidence=[], citations=[], resolved_occupation=trace.resolved_occupation,
                resolved_geography=trace.detected_country, retrieval_lane=trace.retrieval_lane,
                retrieval_strategy=trace.retrieval_strategy, source_count=0,
                insufficient_evidence=True, occupation_grounded=False,
                general_evidence=False, clarify=bundle.clarify, trace=trace,
            )
        grounded = grounding == "known"
        evidence = list(bundle.evidence)
        # No specific occupation named (or a topic phrase); only general narrative found: return it, flagged so the candidate layer labels it general guidance.
        general_evidence = bool(evidence) and not grounded

        return KnowledgeRetrievalResult(
            evidence=evidence,
            citations=list(bundle.citations),
            resolved_occupation=trace.resolved_occupation,
            resolved_geography=trace.detected_country,
            retrieval_lane=trace.retrieval_lane,
            retrieval_strategy=trace.retrieval_strategy,
            source_count=len(evidence),
            insufficient_evidence=not evidence or trace.structured_incomplete,
            occupation_grounded=grounded,
            general_evidence=general_evidence,
            clarify=bundle.clarify,
            trace=trace,
        )

    def _gather_evidence(
        self,
        query: str,
        *,
        job_description: str | None,
        candidate_background: str | None,
        progress,
        market: str | None = None,
    ) -> _EvidenceBundle:
        """Shared retrieval stages for both ``answer`` and ``retrieve_evidence``.

        Runs stages 1–8 (validation, injection scan, sanitisation, routing, query
        translation, hybrid retrieval + screening + rerank, structured retrieval,
        evidence assembly + citations). Executes NO Career tools and NO synthesis.
        """
        trace = PipelineTrace()
        bundle = _EvidenceBundle(trace=trace)

        def _step(label: str) -> None:
            if progress is not None:
                try:
                    progress(label)
                except Exception:  # pragma: no cover - progress must never break the run
                    pass

        _step("Understanding request")
        # 1) Input validation + injection scan (untrusted user input).
        validation = validate_input(query or "", "query")
        trace.notes.extend(validation.notes)
        if not validation.ok:
            bundle.stop_message = validation.error or "Please enter a question."
            return bundle
        query = validation.cleaned
        bundle.cleaned_query = query

        scan = scan_text(query)
        trace.input_verdict = scan.verdict
        trace.input_indicators = scan.indicators
        if scan.blocked:
            trace.blocked = True
            trace.notes.append(
                "User input blocked by the injection guard: " + ", ".join(scan.indicators)
            )
            bundle.blocked = True
            bundle.stop_message = _REFUSAL_MESSAGE
            return bundle
        if scan.flagged:
            trace.notes.append(
                "User input flagged (allowed with warning): " + ", ".join(scan.indicators)
            )

        # Untrusted structured inputs: validate + scan; drop any that are attacks.
        bundle.job_description = self._sanitize_context(
            job_description, "job_description", "Job description", trace
        )
        bundle.candidate_background = self._sanitize_context(
            candidate_background, "candidate_background", "Candidate background", trace
        )

        # Knowledge-router lane classification — this drives real structured
        # retrieval (roles/compensation/competency/labour-market) alongside vector
        # RAG, not just inspector classification.
        from src.copilot.knowledge.resolver import occupational_route
        from src.copilot.knowledge.router import detect_country

        route_decision = occupational_route(query)
        trace.retrieval_lane = route_decision.lane
        trace.detected_country = detect_country(query)
        bundle.route_decision = route_decision

        # 2) Intent understanding + 3) query translation (fallback built in).
        # Session TTL cache: translation is deterministic for a given query, so a
        # re-ask reuses it (bypassed in "quality" mode for maximum freshness).
        _step("Translating query")
        trace.quality_mode = self.quality_mode
        cache_key = query.strip().lower()
        translated = None
        if self.quality_mode != "quality":
            hit, cached = self._translation_cache.get(cache_key)
            if hit:
                translated = cached
                trace.translation_cache_hit = True
        if translated is None:
            translated = self.translator.translate(query)
            if self.quality_mode != "quality":
                self._translation_cache.set(cache_key, translated)
        trace.intent = translated.intent
        if translated.strategy in ("heuristic", "fallback"):
            trace.degraded.append("translation")
            trace.notes.append("Query translation degraded; used heuristic understanding.")
        bundle.translated = translated

        # 4) Route: does this need RAG, tools, both or neither?
        route = route_for_intent(translated.intent)
        rag_required = route.rag_required and translated.retrieval_required
        trace.rag_required = rag_required
        trace.tools_planned = list(route.tools)
        bundle.route = route

        from src import knowledge_approval as ka
        from src.copilot.knowledge import approval_filter

        register = ka.current()
        trace.source_approval_market = approval_filter.effective_market(market, trace.detected_country)
        batches = []
        if rag_required:
            _step("Searching knowledge base")
            trace.translated_query_count = len(translated.all_queries)
            started = time.perf_counter()
            batches = self._retrieve(translated, trace)
            trace.retrieval_latency_ms = round((time.perf_counter() - started) * 1000, 2)
            _step("Combining results")

        # Establish the trusted occupational scope before service-level fusion.
        structured_evidence, coverage_notes, role_values, clarify_msg, labour = self._structured_retrieval(
            route_decision, query, trace, register, trace.source_approval_market,
        )
        bundle.structured_evidence = structured_evidence
        bundle.coverage_notes = coverage_notes
        results: list[RetrievalResult] = []
        if rag_required:
            if labour is not None:
                batches = self._eligible_labour_batches(batches, trace, labour, query, clarify_msg, register)
            results = self._fuse(batches, trace) if batches else []
            # RAG guard: retrieved chunks are untrusted; drop injected ones.
            screen = screen_results(results)
            trace.quarantined_chunks += screen.quarantined_count
            trace.flagged_chunks += len(screen.warned)
            trace.max_chunk_injection_risk = max(trace.max_chunk_injection_risk, screen.max_risk)
            if screen.excluded or screen.warned:
                trace.notes.append(screen.summary())
                trace.excluded_chunks += screen.excluded_count
            results = screen.kept
            # P10D: a question that names a country never receives narrative chunks tagged to ANOTHER nation (chunks carry a country tag; untagged,
            # EU and global chunks are broader context and stay). Dropped chunks are not replaced: fewer results, never wrong-country ones.
            results = self._exclude_other_country_narrative(results, trace)
            if not results and trace.rag_used:
                trace.rag_used = False
            # 5a) Optional reranking (OPT-1B): RRF candidates → reranker → top-k.
            results = self._maybe_rerank(query, results, trace)

        # Record effective hybrid weights + dominant-signal (OPT-2).
        self._record_weight_trace(query, trace)

        trace.context_count = len(results)
        bundle.results = results

        # 02D: an unqualified source is not retrievable. Final check over BOTH channels (narrative chunks incl. Admin-governed, and structured evidence) against the
        # committed approval register for the Candidate's market (selected geography, else the country the question names; never the language). Hosted: dropped,
        # fail closed; development: labelled. Dropped items are not replaced.
        results, structured_evidence, approval = approval_filter.apply(
            results, structured_evidence, selected_market=market, detected_country=trace.detected_country, register=register)
        trace.source_approval_market = approval.market
        bundle.results = results
        trace.context_count = len(results)
        if approval_note := approval.note():
            trace.notes.append(approval_note)
            bundle.coverage_notes = list(coverage_notes) + [approval_note]
        if approval.dropped_count:
            trace.structured_incomplete = True
            retained = {e.evidence_type for e in structured_evidence}
            for item in bundle.structured_evidence:
                if item.evidence_type not in retained and item.evidence_type not in trace.missing_facets:
                    trace.missing_facets.append(item.evidence_type)
        if approval.dropped_count and not results and trace.rag_used:
            trace.rag_used = False

        # P10D-R1: the shared occupation-grounding decision (one place, both candidate paths).
        results, clarify_msg = self._apply_occupation_grounding(results, trace, clarify_msg, labour, query, register=register)
        bundle.results = results
        trace.context_count = len(results)
        bundle.clarify = clarify_msg

        # 8) Assemble unified, numbered evidence (structured first, then narrative)
        # into trust-separated sections; build matching citations.
        prior_quarantine = trace.quarantined_chunks
        evidence, sections, citations, omitted = self._assemble_evidence(structured_evidence, results, role_values, trace)
        if labour is not None and (labour.background_only or labour.phrase):
            missing = labour.missing_topics(evidence)
            if labour.background_only:
                missing.add("requested period")
            if missing:
                trace.structured_incomplete = True
                trace.missing_facets = sorted(set(trace.missing_facets) | missing)
                note = "No verified skill-demand evidence for " + ", ".join(sorted(missing)) + "."
                if labour.background_only:
                    note += " Use notes as general background only, never for a time-specific claim."
                bundle.coverage_notes.append(note)
                trace.coverage_notes.append(note)
        if trace.quarantined_chunks > prior_quarantine:
            screening = "Some occupational evidence was withheld by content screening."
            if screening not in bundle.coverage_notes:
                bundle.coverage_notes.append(screening)
                trace.coverage_notes.append(screening)
        # Keep the deterministic fallback within the same limits as synthesis.
        bundle.structured_evidence = [e for e in evidence if e.retrieval_lane != "vector"]
        if omitted:
            trace.structured_incomplete = True
            trace.missing_facets = sorted(set(trace.missing_facets) | omitted)
            note = "Some requested evidence did not fit the answer context: " + ", ".join(sorted(omitted)) + "."
            bundle.coverage_notes.append(note)
            trace.coverage_notes.append(note)
        trace.evidence_sources = [c.label for c in citations]
        bundle.evidence = evidence
        bundle.sections = sections
        bundle.citations = citations
        return bundle

    @staticmethod
    def _apply_occupation_grounding(results, trace, clarify_msg, labour=None, query="", *, register):
        """The single occupation-grounding decision used by BOTH ``answer()`` (/career/chat) and ``retrieve_evidence()`` (Mo's agent). Returns ``(results, clarify_message)``.

        * KNOWN (the resolver matched a known occupation): narrative chunks that are explicitly about a DIFFERENT occupation are withheld (they are not evidence for this question);
          untagged, same-occupation and general chunks stay.
        * AMBIGUOUS (several materially different occupations): ask which was meant; every narrative chunk is withheld (no guessing the role).
        * UNSUPPORTED (a phrase that looks like a role title matched nothing): narrative nearest neighbours are withheld so they are never presented as role-specific fact.
        * GENERAL (no named occupation, or a phrase that is a topic, not a title): nothing is withheld; the guidance is labelled general by the retrieval-only result.

        Deterministic: it uses the resolver outcome and chunk metadata only, no similarity threshold, no new occupation mapping, no P10C resolver.
        """
        from src.copilot.knowledge.evidence_integrity import looks_like_occupation_title
        from src.copilot.knowledge.resolver import has_labour_target

        if labour is not None and results and not trace.resolved_occupation:
            trace.resolved_occupation = labour.phrase
        phrase = (trace.resolved_occupation or "").strip()
        # A complete aggregate request has no residual role phrase. Otherwise
        # keep the target on either side of the labour predicate, even when
        # the general title heuristic regards it as too long to be a title.
        if labour is not None:
            titled = bool(phrase) and not labour.overview and has_labour_target(query, phrase)
        else:
            titled = looks_like_occupation_title(phrase)
        # A genuine AMBIGUITY (the resolver found several different occupations for the phrase) is kept even for a bare word such as "data"; only a topic or junk phrase is not.
        if clarify_msg and not looks_like_occupation_title(phrase, allow_topic_single=True):
            clarify_msg = None                          # an "ambiguity" in a phrase that is not an occupation title is not a role clarification
        if clarify_msg:
            trace.occupation_grounding = "ambiguous"
            trace.narrative_withheld = len(results)
            trace.notes.append("Ambiguous occupation: clarification requested; evidence withheld.")
            return [], clarify_msg
        if labour is not None:
            # A neighbouring document cannot establish an occupation. A matching,
            # independently approved passage does not establish a structured row.
            kept = [r for r in results if labour.permits_result(
                r, trace.detected_country, register, trace.source_approval_market, titled,
            )]
            if kept and labour.roles:
                trace.occupation_candidates = [c.title for c in labour.roles]
                trace.occupation_candidate_codes = [c.occupation_code for c in labour.roles]
            trace.narrative_withheld += len(results) - len(kept)
            results = kept
        if trace.occupation_candidates:
            trace.occupation_grounding = "known"
            codes = set(trace.occupation_candidate_codes)
            titles = {re.sub(r"s$", "", t.casefold()) for t in trace.occupation_candidates}
            kept = []
            for r in results:
                meta = r.metadata or {}
                cid = meta.get("canonical_occupation_id") or ""
                if not cid or cid in codes or re.sub(r"s$", "", str(meta.get("title") or "").casefold()) in titles:
                    kept.append(r)
            if len(kept) != len(results):
                trace.narrative_withheld = len(results) - len(kept)
                trace.notes.append(f"Withheld {trace.narrative_withheld} narrative passage(s) that describe a different occupation than the one asked about.")
            return kept, None
        if phrase and titled:
            trace.occupation_grounding = "unsupported"
            trace.narrative_withheld += len(results)
            trace.notes.append(f'No supported occupation matched "{phrase}"; narrative-only matches were withheld to avoid implying occupation-specific evidence.')
            return [], None
        trace.occupation_grounding = "general"
        return results, None

    # Narrative document types that carry COUNTRY-BOUND statistics or surveys. Occupation descriptions, tasks, skills and guidance (O*NET, ESCO, ISCO) are
    # definitions that apply across countries by design and are never filtered by country.
    _COUNTRY_BOUND_NARRATIVE = frozenset({"labour_market", "industry_report"})

    @classmethod
    def _exclude_other_country_narrative(cls, results, trace):
        """Drop country-bound narrative results (labour-market notes, industry surveys) tagged to a country the question does not ask about.

        A no-op when no country is named, and for every document type that is not country-bound. A US survey is not offered for a German question; the EU family is
        offered only for a European country. Dropped results are not replaced (fewer, never wrong-country, results)."""
        country = trace.detected_country
        if not country or not results:
            return results
        from src.copilot.knowledge.countries import tag_matches_country

        kept = [r for r in results
                if (r.metadata or {}).get("document_type") not in cls._COUNTRY_BOUND_NARRATIVE or tag_matches_country((r.metadata or {}).get("country"), country)]
        dropped = len(results) - len(kept)
        if dropped:
            trace.notes.append(f"Excluded {dropped} country-bound narrative passage(s) tagged to a different country than the one asked about ({country}).")
        return kept

    # -- dry-run planning (OPT-5) ------------------------------------------

    def plan(
        self,
        query: str,
        *,
        job_description: str | None = None,
        candidate_background: str | None = None,
        days_until_interview: int | None = None,
        hours_per_week: float | None = None,
    ) -> PipelinePlan:
        """Preview what ``query`` would trigger, using only deterministic
        heuristics — no query-translation LLM call, no retrieval, no synthesis,
        no tool execution. Safe to call for free before running ``answer``.
        """
        from src.copilot.knowledge.resolver import occupational_route
        from src.copilot.knowledge.router import detect_country
        from src.copilot.rag.translation import heuristic_translation

        cleaned = validate_input(query or "", "query").cleaned
        translated = heuristic_translation(cleaned)
        route_decision = occupational_route(cleaned)
        route = route_for_intent(translated.intent)
        rag_required = route.rag_required and translated.retrieval_required

        # Predict tool execution from the same input-gating rules as _run_tools,
        # without invoking anything.
        planned = list(route.tools)
        expected: list[str] = []
        skipped: list[str] = []
        have_jd = bool(job_description)
        have_bg = bool(candidate_background)
        for tool in planned:
            if tool == constants.TOOL_JOB_ANALYZER:
                (expected if have_jd else skipped).append(tool)
            elif tool == constants.TOOL_GAP_ANALYZER:
                (expected if (have_jd and have_bg) else skipped).append(tool)
            elif tool == constants.TOOL_PREP_PLANNER:
                ready = have_jd and have_bg and days_until_interview and hours_per_week
                (expected if ready else skipped).append(tool)
            elif tool == constants.TOOL_QUESTION_GENERATOR:
                expected.append(tool)  # runs from retrieved context
            else:
                expected.append(tool)

        steps = ["Validate + injection-scan the question"]
        if rag_required:
            steps.append("Hybrid retrieval over the knowledge base")
        if route_decision.lane and route_decision.lane != "vector":
            steps.append(f"Structured retrieval (lane: {route_decision.lane})")
        if expected:
            steps.append("Run tools: " + ", ".join(expected))
        steps.append("Synthesise a grounded, cited answer")

        notes: list[str] = []
        if skipped:
            notes.append("Provide more inputs to enable: " + ", ".join(skipped))
        notes.append("Preview only — heuristic routing; the live run may refine "
                     "the intent with the translation model.")

        return PipelinePlan(
            query=cleaned, intent=translated.intent,
            retrieval_lane=route_decision.lane, lane_reason=route_decision.reason,
            detected_country=detect_country(cleaned), rag_required=rag_required,
            tools_planned=planned, tools_expected_to_run=expected,
            tools_skipped_no_input=skipped, steps=steps, notes=notes,
        )

    # -- retrieval calibration (OPT-1B / OPT-2) ----------------------------

    def _maybe_rerank(self, query, results, trace):
        """Apply the configured reranker (default NoOp) to the RRF candidates."""
        provider = (getattr(self.config, "reranker_provider", "none") or "none").lower()
        top_k = getattr(self.config, "rerank_top_k", self.top_k) or self.top_k
        if provider == "none" or not results:
            trace.reranker_provider = "none"
            return results
        from src.copilot.retrieval.reranker import build_reranker
        candidates = results[: getattr(self.config, "rerank_candidates", len(results))]
        outcome = build_reranker(self.config).rerank(query, candidates, top_k=top_k)
        trace.reranker_used = outcome.reranker_used
        trace.reranker_provider = outcome.reranker_provider
        trace.reranked_count = outcome.reranked_count
        trace.reranker_latency_ms = outcome.reranker_latency_ms
        trace.notes.extend(outcome.notes)
        return outcome.results or results

    def _record_weight_trace(self, query, trace):
        """Record effective hybrid weights + a deterministic dominant-signal label."""
        base_v = getattr(self.config, "hybrid_vector_weight", 1.0) if self.config else 1.0
        base_k = getattr(self.config, "hybrid_keyword_weight", 1.0) if self.config else 1.0
        adaptive = bool(getattr(self.config, "hybrid_adaptive", False))
        if adaptive:
            from src.copilot.retrieval.adaptive import classify_weight_signal
            reason, v, k = classify_weight_signal(query, base_vector=base_v, base_keyword=base_k)
            trace.weight_strategy = "adaptive"
            trace.weight_reason_code = reason
            trace.effective_vector_weight, trace.effective_keyword_weight = v, k
        else:
            trace.weight_strategy = "configured"
            trace.weight_reason_code = "DEFAULT_EQUAL" if base_v == base_k else "CONFIGURED_WEIGHTS"
            trace.effective_vector_weight, trace.effective_keyword_weight = base_v, base_k

    # -- stages ------------------------------------------------------------

    def _sanitize_context(
        self, text: str | None, kind: str, label: str, trace: PipelineTrace
    ) -> str | None:
        """Validate + injection-scan an untrusted structured input.

        A blocked input is dropped (not fed to tools or the model); a flagged one
        is kept with a warning. Returns the cleaned text or ``None``.
        """
        if not text:
            return None
        validation = validate_input(text, kind)
        trace.notes.extend(validation.notes)
        if not validation.ok:
            trace.notes.append(f"{label} rejected: {validation.error}")
            return None
        scan = scan_text(validation.cleaned)
        if scan.blocked:
            trace.degraded.append(f"{kind}_input")
            trace.notes.append(
                f"{label} contained embedded instructions and was ignored for safety."
            )
            return None
        if scan.flagged:
            trace.notes.append(f"{label} flagged (allowed with warning).")
        return validation.cleaned

    def _retrieve(
        self, translated: TranslatedQuery, trace: PipelineTrace
    ) -> list[list[RetrievalResult]]:
        if self.retriever is None:
            from src.copilot.retrieval import build_retriever
            from src.copilot.vectorstore import build_vector_store

            if self.config is None:
                trace.notes.append("No retriever/config available; skipped retrieval.")
                return []
            try:
                store = build_vector_store(self.config)
                self.retriever = build_retriever(self.config, store=store)
            except Exception:  # noqa: BLE001
                trace.degraded.append("retrieval")
                trace.notes.append("Could not build the retriever; skipped retrieval.")
                return []

        filters = translated.metadata_filters or None
        is_hybrid = isinstance(self.retriever, HybridRetriever)

        # Per-query retrieval, fused across the translated queries. For the
        # PRIMARY (rewritten) query on a hybrid retriever we call search() once
        # and reuse its result for BOTH fusion and the RAG Inspector channels —
        # previously a second search() ran on the same query purely for the
        # inspector, duplicating the vector embedding + BM25 lookup. Alternate
        # query variants still trigger their own retrieval.
        per_query: list[list[RetrievalResult]] = []
        for index, query in enumerate(translated.all_queries):
            try:
                if is_hybrid:
                    detail = self.retriever.search(query, top_k=self.top_k, filters=filters)
                    per_query.append(detail.fused)
                    if index == 0:  # primary query → inspector channels (no re-search)
                        trace.retrieval_strategy = "hybrid"
                        trace.vector_results = detail.vector
                        trace.keyword_results = detail.keyword
                        for channel in detail.degraded:
                            if channel not in trace.degraded:
                                trace.degraded.append(channel)
                else:
                    per_query.append(
                        self.retriever.retrieve(query, top_k=self.top_k, filters=filters)
                    )
            except Exception:  # noqa: BLE001 - one query failing must not abort
                trace.degraded.append("retrieval")
                per_query.append([])
        if self.governed_retriever is not None:
            for query in translated.all_queries:
                try:
                    governed = self.governed_retriever.retrieve(query, top_k=self.top_k)
                except Exception:  # noqa: BLE001 - governed knowledge is additive; its failure must not break legacy retrieval
                    trace.degraded.append("governed_knowledge")
                    break
                if governed:
                    per_query.append(governed)
        return per_query

    @classmethod
    def _eligible_labour_batches(cls, batches, trace, labour, query, clarify_msg, register):
        """Filter bounded search hits before they compete for a slot. Keep each query's order."""
        from src.copilot.knowledge import approval_filter
        from src.copilot.knowledge.resolver import has_labour_target

        # Do not label or otherwise mutate cached chunks. Keep distinct hits
        # with the same chunk id separate until their eligibility is known.
        copies = [[item.model_copy(deep=True) for item in batch] for batch in batches]
        screen = screen_results([item for batch in copies for item in batch])
        if screen.excluded:
            trace.quarantined_chunks += screen.quarantined_count
            trace.excluded_chunks += screen.excluded_count
            trace.max_chunk_injection_risk = max(trace.max_chunk_injection_risk, screen.max_risk)
            trace.notes.append(screen.summary())
        candidates = cls._exclude_other_country_narrative(screen.kept, trace)
        market = trace.source_approval_market
        report = approval_filter.FilterReport(market, register.enforced)
        approved = approval_filter.filter_results(candidates, market, report, register=register)
        if report.dropped_count:
            trace.notes.append(report.note())
            trace.structured_incomplete = True
        if approved and not trace.resolved_occupation:
            trace.resolved_occupation = labour.phrase
        phrase = trace.resolved_occupation
        targeted = bool(phrase) and not labour.overview and has_labour_target(query, phrase)
        eligible = {id(item.chunk) for item in approved if not clarify_msg and labour.permits_result(
            item, trace.detected_country, register, market, targeted,
        )}
        kept = [[item for item in batch if id(item.chunk) in eligible] for batch in copies]
        trace.narrative_withheld += len(approved) - sum(map(len, kept))
        return kept

    def _fuse(self, per_query, trace):
        is_hybrid = isinstance(self.retriever, HybridRetriever)
        results = reciprocal_rank_fusion(per_query, top_k=self.top_k)

        # Inspector strategy/channels for the non-hybrid retrievers (fused only).
        if not is_hybrid:
            if isinstance(self.retriever, VectorRetriever):
                trace.retrieval_strategy = "vector"
                trace.vector_results = results
            elif isinstance(self.retriever, KeywordRetriever):
                trace.retrieval_strategy = "keyword"
                trace.keyword_results = results

        trace.fused_results = results
        trace.rag_used = bool(results)
        if not results:
            trace.notes.append("No evidence retrieved for this query.")
        return results

    def _run_tools(
        self,
        route,
        trace: PipelineTrace,
        *,
        job_description,
        candidate_background,
        days_until_interview,
        hours_per_week,
        question_focus,
        results,
    ) -> ToolRunOutcome:
        executions: list = []
        summaries: list[str] = []
        role_req = None
        gap_res = None
        prep_plan = None
        question_set = None

        def record(name: str, args: dict):
            result = self.tool_invoker.invoke(name, args)
            executions.append(result)
            trace.tools_invoked.append(name)
            if result.execution.status != "ok":
                trace.notes.append(f"{name}: {result.execution.status}.")
                if result.execution.status == "error":
                    trace.degraded.append(name)
            return result

        for tool in route.tools:
            if tool == constants.TOOL_JOB_ANALYZER:
                if not job_description:
                    trace.notes.append("Job analyzer skipped: no job description provided.")
                    continue
                res = record(tool, {"job_description": job_description})
                if res.ok:
                    role_req = res.result
                    summaries.append(
                        f"Role requirements: {len(role_req.required_skills)} required "
                        f"skills, {len(role_req.technologies)} technologies; role="
                        f"{role_req.role_title or 'n/a'}."
                    )
            elif tool == constants.TOOL_GAP_ANALYZER:
                if not (candidate_background and role_req):
                    trace.notes.append(
                        "Gap analyzer skipped: needs candidate background and role requirements."
                    )
                    continue
                res = record(
                    tool,
                    {
                        "candidate_background": candidate_background,
                        "role_requirements": role_req.model_dump(),
                    },
                )
                if res.ok:
                    gap_res = res.result
                    s = gap_res.stats
                    summaries.append(
                        f"Gap analysis: match {s.match_percentage}% (weighted "
                        f"{s.weighted_match_percentage}%); {s.matched} matched, "
                        f"{s.partial} partial, {s.missing} missing."
                    )
            elif tool == constants.TOOL_PREP_PLANNER:
                if not (gap_res and gap_res.priority_gaps and days_until_interview and hours_per_week):
                    trace.notes.append(
                        "Preparation planner skipped: needs gaps, days and hours."
                    )
                    continue
                res = record(
                    tool,
                    {
                        "priority_gaps": [g.model_dump() for g in gap_res.priority_gaps],
                        "days_until_interview": int(days_until_interview),
                        "hours_per_week": float(hours_per_week),
                    },
                )
                if res.ok:
                    plan = res.result
                    prep_plan = plan
                    summaries.append(
                        f"Preparation plan: {plan.total_available_hours}h over "
                        f"{len(plan.weekly_structure)} week(s)."
                    )
            elif tool == constants.TOOL_QUESTION_GENERATOR:
                role = (role_req.role_title if role_req else None) or ""
                if not role:
                    trace.notes.append("Question generator skipped: no role identified.")
                    continue
                requirements = (
                    (role_req.required_skills + role_req.technologies) if role_req else []
                )
                evidence = [r.text[:200] for r in results[:3]]
                res = record(
                    tool,
                    {
                        "role": role,
                        "requirements": requirements,
                        "evidence": evidence,
                        "focus": question_focus or [],
                    },
                )
                if res.ok:
                    qset = res.result
                    question_set = qset
                    total = sum(len(c.questions) for c in qset.categories)
                    summaries.append(
                        f"Interview questions: {total} across {len(qset.categories)} categories."
                    )

        return ToolRunOutcome(
            executions=executions,
            summaries=summaries,
            artifacts=PreparationArtifacts(
                role_requirements=role_req,
                gap_result=gap_res,
                preparation_plan=prep_plan,
                question_set=question_set,
            ),
        )

    # -- structured retrieval + evidence assembly --------------------------

    @staticmethod
    def current_role_binding(query, market, coordinator=None):
        """Recompute the bounded role identities without translation, synthesis or tool calls."""
        from src import knowledge_approval as ka
        from src.copilot.knowledge import approval_filter
        from src.copilot.knowledge.evidence_integrity import looks_like_occupation_title
        from src.copilot.knowledge.resolver import occupational_demand, occupational_route, resolve_occupation
        from src.copilot.knowledge.router import detect_country

        checked = validate_input(query, "query")
        if not checked.ok or scan_text(checked.cleaned).blocked:
            return []
        country = detect_country(checked.cleaned)
        effective = approval_filter.effective_market(market, country)

        def resolve(coord):
            match = resolve_occupation(coord.role_repo, checked.cleaned, country=country)
            if not match.ambiguous or not looks_like_occupation_title(match.phrase, allow_topic_single=True):
                return []
            demand = occupational_demand(checked.cleaned)
            labour = occupational_route(checked.cleaned).lane in _LABOUR_LANES or bool(demand and demand.restricted)
            choices = CareerIntelligenceService._clarification_choices(
                coord, match.candidates, ka.current(), effective, labour=labour,
            )
            return [(c.title, c.occupation_code, c.source_id, coord._meta[c.source_id].publisher,
                     coord._meta[c.source_id].source_url) for c in choices]

        if coordinator is not None:
            return resolve(coordinator)

        # The normal repository constructor initializes its schema. A status read must
        # only inspect an existing catalogue, and must not open unrelated stores.
        import sqlite3
        from contextlib import closing
        from pathlib import Path

        from src.copilot.knowledge.origins import load_origins
        from src.copilot.knowledge.retrieval import StructuredRetrievalCoordinator
        from src.copilot.knowledge.roles import RoleRepository

        class ReadOnlyRoles(RoleRepository):
            def __init__(self, connection):
                self._conn = connection
                connection.row_factory = sqlite3.Row
                connection.create_function("ulower", 1, lambda s: s.casefold() if isinstance(s, str) else s,
                                           deterministic=True)

        uri = Path(constants.ROLE_DB_PATH).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.execute("BEGIN")
            return resolve(StructuredRetrievalCoordinator(role_repo=ReadOnlyRoles(conn), source_origins=load_origins()))

    @staticmethod
    def _clarification_choices(coord, candidates, register, market, *, labour):
        """A proposed name is source data too, even when retrieval returned no facts."""
        from src import knowledge_approval as ka
        from src.copilot.knowledge import manifest
        from src.copilot.knowledge.evidence_integrity import ORIGIN_VERIFIED_REAL
        from src.copilot.knowledge.retrieval import _labour_approved
        from src.copilot.security.injection import SURFACE_CHUNK

        choices = {}
        try:
            entries = manifest.load_manifest()
            published = {entry.source_id: entry for entry in entries}
            if len(published) != len(entries):
                return []
            for candidate in candidates:
                sid, title, code = candidate.source_id, candidate.title, candidate.occupation_code
                entry = published.get(sid)
                if (not entry or entry.storage_target != constants.LANE_STRUCTURED_ROLE
                        or not entry.publisher or not entry.country or not entry.source_url
                        or coord._meta.get(sid) != entry
                        or coord.origin_class_of(sid) != ORIGIN_VERIFIED_REAL
                        or not ka.decide(register, sid, market, source_country=entry.country).allowed):
                    continue
                if labour and not _labour_approved(coord, entry, register, market, "role_definition"):
                    continue
                if (not title.strip() or not title.isprintable() or not code.strip()
                        or scan_text(title, surface=SURFACE_CHUNK).flagged):
                    continue
                row = coord.role_repo.get_occupation(code)
                if row and (row.get("source_id"), row.get("title"), row.get("occupation_code")) == (sid, title, code):
                    choices.setdefault(title.strip().casefold(), candidate)
        except Exception:  # noqa: BLE001 - unverifiable coordinator, row or manifest: ask without names
            return []
        # Losing alternatives to policy is not evidence that the remaining role is correct.
        return list(choices.values()) if len(choices) > 1 else []

    def _structured_retrieval(self, route_decision, query, trace, register, market):
        """Run the injected structured coordinator; record trace + coverage notes."""
        from src.copilot.knowledge.resolver import extract_occupation_phrase, occupational_demand
        from src.copilot.knowledge.retrieval import StructuredRetrievalCoordinator, _LabourRequest, _LabourScope

        coord = self.knowledge_coordinator
        demand = occupational_demand(query)
        restricted = demand is not None and demand.restricted
        topic = demand.topic if demand else ""
        labour_lane = route_decision.lane in _LABOUR_LANES or restricted or bool(topic)
        labour = None
        if labour_lane:
            labour = _LabourScope(topic or extract_occupation_phrase(query),
                                  background_only=bool(topic and restricted))
        if topic:
            # Topic notes never establish verified occupational statistics.
            trace.structured_incomplete = True
        if labour is not None and demand and demand.subject:
            # Keep the requested phrase even when translation produces no search hits.
            # Only the coordinator can supply matched candidates and approved sources.
            trace.resolved_occupation = labour.phrase
        if coord is None:
            return [], [], {}, None, labour
        try:
            retrieve = coord.retrieve
            kwargs = {"country": trace.detected_country}
            if labour_lane:
                signature = inspect.signature(retrieve)
                try:
                    signature.bind(route_decision, query, **kwargs, market=market, register=register)
                except TypeError:
                    signature.bind(route_decision, query, **kwargs)
                else:
                    kwargs.update(market=market, register=register)
                # Signature binding alone selects the protocol. Never replay a failed call.
                request = _LabourRequest(route_decision.lane, query, trace.detected_country, market, register)
                with request.bind():
                    outcome = retrieve(route_decision, query, **kwargs)
                scope = getattr(outcome, "_labour_scope", None)
                evidence = outcome.evidence
                if topic:
                    # An adapter cannot replace a customer skill scope with
                    # its own role, broader statistics or sample-store scope.
                    return [], [], {}, None, labour
                if restricted:
                    evidence = []
                    trace.resolved_occupation = labour.phrase
                elif request.outcome is not outcome:
                    # An old adapter can supply market-wide rows, but a scope
                    # or resolution from another call cannot witness this one.
                    if scope or outcome.resolved:
                        trace.structured_incomplete = True
                        return [], [], {}, None, labour
                    if ("market" not in kwargs and evidence
                            and all(e.retrieval_lane == constants.LANE_COMPENSATION for e in evidence)):
                        labour = replace(labour, overview=bool(re.search(r"\brole(?: in .+)?[?.!]*$", query, re.I)))
                    elif market != trace.detected_country or labour.phrase:
                        trace.structured_incomplete = True
                        return [], [], {}, None, labour
                    evidence = labour.adapter_rows(evidence, trace.detected_country, register, market)
                else:
                    evidence = request.final_rows(evidence)
                    if request.scope is not None:
                        labour = request.scope
                    elif ((evidence or (demand is None and labour.phrase))
                          and isinstance(coord, StructuredRetrievalCoordinator) and coord._origins is None
                          and coord._injected_manifest and not register.enforced and register.empty):
                        # Keep general sample guidance, but an empty sample
                        # cannot clear a demand subject or market-total scope.
                        labour = None
            else:
                outcome = retrieve(route_decision, query, **kwargs)
                evidence = outcome.evidence
        except Exception as exc:  # noqa: BLE001 - structured retrieval never crashes
            trace.structured_incomplete = True
            trace.notes.append(f"Structured retrieval error: {type(exc).__name__}")
            return [], [], {}, None, labour

        # Older coordinator adapters supply only the evidence/notes protocol.
        trace.structured_incomplete = bool(getattr(outcome, "insufficient", False)) or len(evidence) != len(outcome.evidence)
        trace.missing_facets = list(getattr(outcome, "missing_facets", ()))
        withheld = getattr(outcome, "withheld_values", 0)
        trace.excluded_chunks += withheld
        trace.quarantined_chunks += withheld
        trace.flagged_chunks += withheld
        trace.max_chunk_injection_risk = max(trace.max_chunk_injection_risk, getattr(outcome, "max_value_risk", 0.0))
        trace.sources_considered = list(outcome.sources_considered)
        trace.source_precedence = list(outcome.source_precedence)
        trace.structured_queries = list(outcome.structured_queries)
        trace.structured_record_count = len(evidence)
        trace.coverage_notes = list(outcome.notes)
        clarify = None
        if outcome.resolved:
            trace.resolved_occupation = outcome.resolved.phrase
            candidates = outcome.resolved.candidates
            if restricted and not outcome.clarify:
                trace.resolved_occupation = labour.phrase
                candidates = []
            if outcome.clarify:
                # Resolver diagnostics can contain the raw titles. Neither those notes nor
                # an instance-level message should feed a different request or market.
                trace.coverage_notes = ["Occupation is ambiguous; clarification required."]
                candidates = self._clarification_choices(coord, candidates, register, market, labour=labour_lane)
                names = ", ".join(c.title for c in candidates[:4])
                options = f" ({names})" if names else ""
                clarify = f"Your question could refer to more than one occupation{options}. Which one did you mean?"
            trace.occupation_candidates = [c.title for c in candidates]
            trace.occupation_candidate_codes = [getattr(c, "occupation_code", "") for c in candidates]
        return evidence, list(trace.coverage_notes), getattr(outcome, "role_values", {}), clarify, labour

    # Which evidence types belong to which synthesis section.
    _SECTION_OF = {
        "role_task": "structured_role", "skill": "structured_role",
        "knowledge": "structured_role", "activity": "structured_role",
        "technology": "structured_role", "transition": "structured_role",
        "education": "structured_role", "training": "structured_role",
        "certification": "structured_role", "licence": "structured_role",
        "compensation": "compensation",
        "forecast": "labour_market", "openings": "labour_market", "shortage": "labour_market",
        "outlook": "labour_market", "vacancy": "labour_market",
        "competency": "competency", "behaviour": "competency", "qualification": "competency",
        "narrative": "narrative",
    }

    @staticmethod
    def _fit_role_values(item, values, remaining, trace):
        """Keep complete, screened values, including those after a long item."""
        from src.copilot.knowledge.retrieval import _RoleBinding
        from src.copilot.security.injection import SURFACE_CHUNK

        # A smaller budget can select whole original values, never authorize
        # replacement text or reinterpret a semicolon inside a single value.
        binding = getattr(item, "_role_binding", None)
        if (not isinstance(binding, _RoleBinding) or item.text != binding.text
                or not values or values != binding.values):
            return None
        payload = "; ".join(binding.values)
        if not item.text.endswith(payload):
            return None
        prefix = binding.text[:-len(payload)]
        room = remaining - len(prefix)
        kept = []
        for value in binding.values:
            cost = len(value) + (2 if kept else 0)
            if cost <= room:
                kept.append(value)
                room -= cost
        if not kept:
            return None
        text = prefix + "; ".join(kept)
        scan = scan_text(text, surface=SURFACE_CHUNK)
        if scan.flagged:
            from src.copilot.security.rag_guard import injection_risk_from_scan

            trace.quarantined_chunks += 1
            trace.flagged_chunks += 1
            trace.max_chunk_injection_risk = max(trace.max_chunk_injection_risk, injection_risk_from_scan(scan))
            return None
        fitted = item.model_copy(update={"text": text})
        fitted._role_binding = replace(binding, text=text, values=tuple(kept))
        return fitted

    def _assemble_evidence(self, structured_evidence, results, role_values, trace):
        """Merge structured + narrative evidence into numbered, sectioned context.

        Structured, higher-authority evidence is ranked ahead of narrative chunks;
        equivalent items are de-duplicated; the whole set is bounded by the context
        budget. Returns ``(evidence, sections, citations, omitted)`` with markers [1..N].
        """
        combined: list[KnowledgeEvidence] = list(structured_evidence)
        coord = self.knowledge_coordinator
        for i, r in enumerate(results):
            ev = KnowledgeEvidence.from_retrieval_result(r, index=i)
            if coord is not None and getattr(coord, "_origins", None) is not None:
                if (not getattr(coord, "demonstration_mode", False)) and coord.origin_class_of(ev.source_id) == "synthetic_fixture":
                    continue                                     # synthetic sample narrative is never candidate guidance (P10D-R1)
                # P10D-R1: narrative evidence carries the same separate provenance facts as structured evidence, and an occupation-tagged chunk is marked occupation_specific.
                from src.copilot.knowledge.evidence_integrity import ORIGIN_SYNTHETIC, evidence_integrity_fields

                origin = coord.origin_class_of(ev.source_id)
                ev.metadata.update(evidence_integrity_fields(origin, ev.country, ev.geography, ev.reference_year, ev.version, ev.source_id))
                ev.metadata["evidence_class"] = "occupation_specific" if (r.metadata or {}).get("canonical_occupation_id") else "general_guidance"
                if origin == ORIGIN_SYNTHETIC:
                    ev.text = "[SYNTHETIC SAMPLE DATA, not official data] " + ev.text
                    ev.source_title = f"{ev.source_title or ev.source_id} (synthetic sample)"
            combined.append(ev)

        # Rank: structured before narrative, then by score; narrative keeps order.
        def _key(item):
            is_narrative = item.retrieval_lane == "vector"
            return (1 if is_narrative else 0, -item.score)

        combined.sort(key=_key)

        # De-duplicate equivalent evidence (same source + text).
        seen, deduped = set(), []
        for e in combined:
            key = (e.source_id, e.evidence_type, e.text[:120])
            if key in seen:
                continue
            seen.add(key); deduped.append(e)

        # Bound by the context budget.
        evidence, used, omitted = [], 0, set()
        for e in deduped:
            remaining = self.max_context_chars - used
            if len(e.text) > remaining:
                if e.retrieval_lane == "vector":
                    break
                omitted.add(e.evidence_type)
                e = self._fit_role_values(e, role_values.get(e.evidence_id), remaining, trace)
                if e is None:
                    continue
            evidence.append(e)
            used += len(e.text) + 40

        sections: dict[str, list[str]] = {}
        citations: list[Citation] = []
        for idx, e in enumerate(evidence, start=1):
            marker = f"[{idx}]"
            section = self._SECTION_OF.get(e.evidence_type, "narrative")
            sections.setdefault(section, []).append(f"{marker} {e.text}")
            citations.append(e.to_citation(marker))
        return evidence, sections, citations, omitted

    def _get_synthesis_responder(self, model: str | None) -> Responder:
        if self._synthesis_responder is not None:
            return self._synthesis_responder
        from src.copilot.rag.responder import build_openrouter_responder

        # Reasoning models (gpt-5*) spend tokens on reasoning before emitting the
        # answer; the default 1024 cap can be exhausted before any content is
        # produced (empty reply → blank chat). Give synthesis explicit headroom.
        return build_openrouter_responder(
            self.config,
            model=model,
            max_tokens=constants.SYNTHESIS_MAX_OUTPUT_TOKENS,
        )

    def _synthesize(
        self, messages, trace, *, rag_required, results, tool_summaries, model,
        structured_evidence=None, coverage_notes=None, language=None,
    ):
        structured_evidence = structured_evidence or []
        coverage_notes = coverage_notes or []
        try:
            responder = self._get_synthesis_responder(model)
            reply = responder(messages)
            content = (reply.content or "").strip()
            if not content:
                # A reasoning model can hit the token cap during reasoning and
                # return empty content (finish_reason=length). Never show a blank
                # chat bubble — fall back to a visible summary of what we have.
                trace.degraded.append("model")
                trace.notes.append(
                    "The model returned no answer text (likely truncated by the "
                    "output-token limit); returned a limited summary instead."
                )
                return self._fallback_answer(
                    rag_required, results, tool_summaries, structured_evidence, coverage_notes, language
                ), reply.usage
            return content, reply.usage
        except Exception:  # noqa: BLE001 - model/config failure must not crash
            trace.degraded.append("model")
            trace.notes.append("The model was unavailable; returned a limited summary.")
            return self._fallback_answer(
                rag_required, results, tool_summaries, structured_evidence, coverage_notes, language
            ), None

    @staticmethod
    def _fallback_answer(rag_required, results, tool_summaries,
                         structured_evidence=None, coverage_notes=None, language=None) -> str:
        # Deterministic text that stands in for Mo's prose -> Mo CONVERSATION language (English default,
        # byte-identical to the previous behaviour). Bounded allow-list in `rag.localized`.
        fb = localized.fallback_strings(language)
        _, tools_heading, _ = localized.section_headings(language)
        parts = [fb["unavailable"]]
        if tool_summaries:
            parts.append(tools_heading + " " + " ".join(tool_summaries))
        for i, e in enumerate(structured_evidence or [], start=1):
            parts.append(f"[{i}] {e.text}")
        if results:
            parts.append(fb["retrieved"].format(n=len(results)))
        elif rag_required and not structured_evidence:
            parts.append(localized.insufficient_message(language))
        for note in coverage_notes or []:
            parts.append(note)
        return " ".join(parts)

    def _plain_result(self, message: str, trace: PipelineTrace) -> OrchestrationResult:
        return OrchestrationResult(
            response=ChatResponse(answer=message), trace=trace
        )
