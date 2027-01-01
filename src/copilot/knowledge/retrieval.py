"""Structured retrieval coordinator — turns a router decision into real evidence.

Dispatches on the knowledge router's :class:`RouteDecision` to the appropriate
structured store (roles / compensation / competency / labour-market) and returns
a uniform list of :class:`KnowledgeEvidence`. Geographic source precedence is
applied for real (country-specific official sources first), occupations are
resolved robustly, and factual gaps are reported rather than hidden.

Repositories are injected (fixtures in tests; on-disk stores in production via
:func:`build_default_coordinator`), so the service stays hermetic.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import PrivateAttr

from src.copilot import constants
from src.copilot.knowledge import manifest as km
from src.copilot.knowledge.resolver import (
    OccupationCandidate,
    ResolvedOccupation,
    _market_codes,
    _resolve_occupation,
    _singular,
    extract_occupation_phrase,
    labour_title_markets,
    occupational_demand,
    resolve_occupation,
    same_occupation_title,
    skill_topics,
    title_variants,
)
from src.copilot.knowledge.router import RetrievalLane, detect_country, source_priority
from src.copilot.knowledge.transitions import compare_occupations
from src.copilot.models import KnowledgeEvidence
from src.copilot.security.injection import SURFACE_CHUNK, scan_text
from src.copilot.security.rag_guard import injection_risk_from_scan

# Admin policy imports this package before defining the licence constants
# needed by knowledge_approval. Import it at runtime only at the points of use.
if TYPE_CHECKING:
    from src import knowledge_approval as ka

__all__ = ["StructuredRetrievalCoordinator", "StructuredOutcome", "build_default_coordinator"]

_MAX_ITEMS = 12  # cap list-valued evidence so context stays bounded


@dataclass(frozen=True)
class _RoleBinding:
    """Private snapshot from the matched occupation row, independent of public metadata."""

    code: str
    title: str
    source: str
    category: str
    origin: str
    edition: str | None
    year: int | None
    text: str = field(repr=False)
    values: tuple[str, ...] = field(repr=False)


class _RoleEvidence(KnowledgeEvidence):
    _role_binding: _RoleBinding = PrivateAttr()


def _labour_approved(coord, entry, register, market, feature):
    """The same registered witness is required for a choice and its eventual use."""
    from src import knowledge_approval as ka
    from src.copilot.knowledge.evidence_integrity import ORIGIN_VERIFIED_REAL

    return (entry and coord._meta.get(entry.source_id) == entry
            and entry.publisher and entry.publisher.strip() and entry.country
            and re.fullmatch(r"https?://[^\s/?#]+[^\s]*", entry.source_url or "")
            and entry.source_id not in coord.fixture_sources
            and coord.origin_class_of(entry.source_id) == ORIGIN_VERIFIED_REAL
            and register.is_enabled(entry.source_id, market)
            and feature in register.features.get((entry.source_id, market), ())
            and ka.decide(register, entry.source_id, market, source_country=entry.country).allowed)


@dataclass
class _LabourRequest:
    """Carry one approval decision through adapters that can forward only country."""

    lane: str
    query: str
    country: str | None
    market: str | None
    register: ka.Register = field(repr=False)
    outcome: StructuredOutcome | None = field(default=None, repr=False)
    scope: _LabourScope | None = field(default=None, repr=False)
    native: dict[int, tuple[KnowledgeEvidence, KnowledgeEvidence]] = field(default_factory=dict, repr=False)

    def begin(self, outcome):
        self.outcome = outcome
        self.native.clear()

    def authorize(self, row):
        # Only rows emitted by the native producer have occupational authority.
        # Keep the object alive and its contents independent of later mutations.
        self.native[id(row)] = (row, row.model_copy(deep=True))

    def capture(self, outcome):
        self.scope = deepcopy(outcome._labour_scope)
        # A delegate cannot restore a row removed by country or fixture filtering.
        self.native = {id(row): self.native[id(row)] for row in outcome.evidence if id(row) in self.native}

    def final_rows(self, evidence):
        if not self.native:
            # Supplements have no native occupational or demonstration authority.
            if self.scope and not self.scope.phrase and self.market == self.country:
                return self.scope.adapter_rows(evidence, self.country, self.register, self.market)
            return []
        kept = []
        for row in evidence:
            binding = self.native.pop(id(row), None)
            if binding and row is binding[0] and row.model_dump_json() == binding[1].model_dump_json():
                kept.append(binding[1])
        return kept

    @contextmanager
    def bind(self):
        token = _active_labour.set(self)
        try:
            yield
        finally:
            _active_labour.reset(token)


_active_labour: ContextVar[_LabourRequest | None] = ContextVar("active_labour", default=None)
_ROLE_KEYS = ("canonical_occupation_id", "occupation_title", "occupation_code", "source_occupation_id", "occupation")


# Unqualified skill notes are cited as whole passages. Require a complete
# assertion per clause, not independent matches for a subject and a statistic.
_AI_FAMILY = frozenset({"ai", "machine learning"})
_NUMBER_WORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand "
    "million billion and point".split()
)
_SKILL_TREND = (
    r"(?:rose|grew|fell|dropped|(?:has |had )?(?:increased|decreased|declined|grown|risen|fallen)"
    r"|(?:is|was|remains|remained) (?:increasing|growing|rising|falling|declining|high|strong|low|stable|steady)"
    r"|(?:is|are) in (?:high |strong )?demand)"
)
_SKILL_STATEMENT = re.compile(
    r"(?:(?:in|across) (?P<prefix>[\w -]{1,60}), )?"
    r"(?:(?:the )?demand for (?:the )?(?P<subject>[\w &-]{1,100}?) skills?"
    r"|(?P<topic>[\w &-]{1,100}?) skills? demand"
    r"|(?P<direct>[\w &-]{1,100}?) skills?(?= (?:is|are) in ))"
    r"(?: (?:in|across|for) (?P<context>[\w -]{1,80}?))? "
    r"(?:(?P<absent>(?:was|is) not (?:measured|evaluated|studied))|"
    rf"(?:(?P<trend>{_SKILL_TREND})|doubled|tripled)"
    r"(?P<amount> (?:by|to) (?:\d[\d,]*(?:\.\d+)?%?|(?P<words>[a-z-]+(?: [a-z-]+){0,5}?))"
    r"(?: (?:percent|per cent|percentage points?|jobs?|positions?|vacancies|openings))?)?"
    r"(?P<period> (?:(?:in |over )?(?:the )?(?:last|this|previous) (?:survey|quarter|year|month)|in \d{4}))?"
    r"(?: (?:in|across) (?P<place>[\w -]{1,60})| (?:globally|worldwide))?)", re.I,
)


def _note_subject(subject: str) -> frozenset[str]:
    return skill_topics(re.sub(r"\bmachine-learning\b", "machine learning", subject, flags=re.I), note=True)


def _statement_subject(subject: str) -> frozenset[str]:
    return _note_subject(re.sub(r"\bcloud computing\b", "cloud", subject, flags=re.I))


def _statement_market(statement, country, background_only):
    """Check all explicit places, without turning a field of use into a country."""
    for key in ("prefix", "context", "place"):
        place = statement[key]
        if not place or re.fullmatch(
            r"(?:the )?(?:world|(?:global |broader )?(?:(?:labou?r|job|employment) )?markets?)", place, re.I,
        ):
            continue
        codes = _market_codes(place)
        if codes:
            if country and not all(tag_matches_country(code, country) for code in codes):
                return False
        elif (background_only or key != "context" or detect_country(place)
              or not re.fullmatch(r"(?:[a-z-]+ ){0,3}(?:systems|management|applications|services)(?: exclusively)?",
                                  place, re.I)):
            return False
    return True


def _note_reference(line: str, subjects: set[str]) -> bool:
    """A trailing source locator can accompany a claim, never establish one."""
    if not subjects:
        return False
    if re.fullmatch(r"(?:survey|report|study|source) (?:marker|id|number|ref) [0-9]+", line, re.I):
        return True
    label = re.fullmatch(r"([\w -]{1,100}) only, [0-9]+", line, re.I)
    return bool(label and _statement_subject(label[1]) & subjects)


def _note_topics(text: str, requested, background_only: bool, country=None) -> frozenset[str]:
    """Count only affirmative support in the screened text. Never infer approval."""
    subjects = set()
    unmeasured = set()
    text = re.sub(r"\bU\.S\.(?:A\.)?", "US", text)
    for line in re.split(r"[;\n]|[.!](?=\s|$)", text):
        if not line.strip():
            continue
        line = " ".join(line.split())
        if not background_only and _note_reference(line, subjects):
            continue
        statement = _SKILL_STATEMENT.fullmatch(line)
        if not statement or not _statement_market(statement, country, background_only):
            return frozenset()
        subject = statement["subject"] or statement["topic"] or statement["direct"]
        topics = _statement_subject(subject)
        if not topics:
            return frozenset()
        if statement["absent"]:
            unmeasured.update(topics)
            continue  # An explicit gap can accompany evidence for another topic.
        # A statistic over alternatives cannot substantiate either separately.
        # Resolve aliases first so "ML or machine learning" remains one topic.
        if len(topics) > 1 and " or " in subject.casefold():
            return frozenset()
        if statement["words"] and not set(re.split("[ -]", statement["words"].casefold())) <= _NUMBER_WORDS:
            return frozenset()
        # A combined AI/ML note may describe the two components in separate
        # statements. Still require the requested component in the final set.
        if not _topic_matches(requested, topics) and not (requested & _AI_FAMILY and topics <= _AI_FAMILY):
            return frozenset()
        # A period without approved measurements admits only an unquantified
        # trend. No free-form suffix, even if a number is spelled out.
        if background_only and (statement["amount"] or statement["period"] or not statement["trend"]):
            return frozenset()
        subjects.update(topics)
    # Citations include the whole passage. Reject conflicting claims about
    # the same topic in either order, without affecting independent passages.
    if not subjects.isdisjoint(unmeasured):
        return frozenset()
    return frozenset(subjects) if _topic_matches(requested, subjects) else frozenset()


def _topic_matches(requested, supported):
    if "skills" in requested:
        return bool(supported)
    if "technical" in requested:
        requested = requested | {"ai", "machine learning", "cloud", "deep learning", "digital", "software"}
    return bool(requested & supported)


@dataclass(frozen=True)
class _LabourScope:
    """Request-local evidence permissions, independent of available statistic rows."""

    phrase: str
    roles: tuple[OccupationCandidate, ...] = ()
    sources: dict[str, str] = field(default_factory=dict)  # approved outlook source -> publisher country
    overview: bool = False  # legacy compensation adapters can also supply general role overviews
    background_only: bool = False  # no approved source for the requested period

    @staticmethod
    def _publisher(meta, source_id=None):
        from src import knowledge_approval as ka
        from src.copilot.knowledge.evidence_integrity import ORIGIN_VERIFIED_REAL

        sid = ka.source_key(meta, source_id)
        if not sid or meta.get("manifest_source_id", sid) != sid:
            return None
        # A document may be namespaced under its publisher. A second publisher
        # cannot borrow the first one's approval or its verified origin.
        raw = meta.get("source_id", source_id if source_id is not None else sid)
        # A structured citation binds the complete document ID, including
        # any namespace. Only the approval lookup uses the publisher root.
        if source_id is not None and raw != source_id:
            return None
        if raw != sid and (not isinstance(raw, str) or not re.fullmatch(re.escape(sid) + r"(?::[^\s:]+)+", raw)):
            return None
        if (meta.get("synthetic") or meta.get("origin_class", ORIGIN_VERIFIED_REAL) != ORIGIN_VERIFIED_REAL
                or ("data_origin" in meta and meta["data_origin"] not in constants.REAL_ORIGINS)):
            return None
        return sid

    @staticmethod
    def _compatible_markets(country, tags, markets):
        # A conflicting explicit tag or title cannot be overridden by a match
        # elsewhere in the row. Preserve the normal broader-context rules.
        return (all(not country or tag_matches_country(tag, country) for tag in tags)
                and all((not country or tag_matches_country(place, country))
                        and all(tag_matches_country(tag, place) for tag in tags)
                        for place in markets))

    @classmethod
    def unbound_row(cls, item: KnowledgeEvidence, country) -> bool:
        from src import knowledge_approval as ka

        # A legacy aggregate or compensation adapter cannot establish a role.
        meta = item.metadata
        if item.occupation_code is not None or item.occupation_title is not None or any(k in meta for k in _ROLE_KEYS):
            return False
        integrity = meta.get("integrity", {})
        if not isinstance(integrity, dict) or (
            "integrity" in meta and integrity.get("source_id") != item.source_id
        ):
            return False
        # An adapter has no request-bound origin ledger. Keep compatible
        # legacy rows, but never let an override select a different approval
        # key or pass an explicitly non-real row as candidate evidence.
        sid = ka.source_key(None, item.source_id)
        if not sid or any(cls._publisher(fields, item.source_id) != sid
                          or fields.get("source_backed", True) is not True
                          for fields in (meta, integrity)):
            return False
        tags = (item.country, item.geography, meta.get("country"), meta.get("geography"),
                integrity.get("country"), integrity.get("geography"))
        # Structured rows need no display title. When present, keep every
        # recognized market qualifier, independently of the adapter protocol.
        markets = [place for title in (meta.get("title"), item.source_title) if isinstance(title, str)
                   for place in labour_title_markets(title) or ()]
        return cls._compatible_markets(country, tags, markets)

    @staticmethod
    def _approved_use(sid, register, market, feature):
        # The shared approval filter labels unregistered development samples.
        # An enabled source, however, must be approved for this specific use.
        if not register.is_enabled(sid, market):
            return not register.enforced
        return feature in register.features.get((sid, market), ())

    @classmethod
    def adapter_rows(cls, evidence, country, register, market):
        """Bind non-native structured citations before ranking or numbering any rows."""
        from src import knowledge_approval as ka

        if not evidence:
            return []
        catalogue = {entry.source_id: entry for entry in km.load_manifest()}
        kept = []
        for item in evidence:
            if not cls.unbound_row(item, country):
                continue
            # The register uses the publisher root. Keep the full document ID
            # for the citation and prefer a specific entry when one exists.
            sid = ka.source_key(None, item.source_id)
            entry = catalogue.get(item.source_id) or catalogue.get(sid)
            pay = (item.retrieval_lane == constants.LANE_COMPENSATION
                   and item.evidence_type == "compensation" and entry is not None
                   and entry.storage_target == constants.LANE_COMPENSATION)
            if not cls._approved_use(sid, register, market, "compensation" if pay else "labour_outlook"):
                continue
            if entry is None:
                # Opaque legacy references cannot substantiate an integrity claim.
                if "integrity" not in item.metadata:
                    kept.append(item)
                continue
            # Pre-catalogue adapters used the ID itself as a placeholder
            # when no attribution was supplied. It cannot name another source.
            legacy_id = (item.source_title == item.source_id and item.publisher is None
                         and item.source_url is None)
            if ((item.publisher is not None and item.publisher != entry.publisher)
                    or (item.source_url is not None and item.source_url != entry.source_url)
                    or (item.source_title is not None and item.source_title != entry.title and not legacy_id)):
                continue
            # Fill omitted legacy display fields only from the same catalogue
            # entry. Never rewrite a contradiction or mutate the adapter's row.
            kept.append(item.model_copy(update={
                "publisher": entry.publisher, "source_title": entry.title, "source_url": entry.source_url,
            }))
        return kept

    def permits_result(self, result, country, register, market, targeted):
        """Apply metadata eligibility and body checks to the same screened hit."""
        meta = result.metadata or {}
        if not self.permits_candidate(meta, country, register, market, targeted):
            return False
        requested = skill_topics(self.phrase)
        if not requested or self.roles or targeted:
            return True
        supported = _note_topics(result.text, requested, self.background_only, country or market)
        described = _note_subject(meta["title"].rsplit(" ", 1)[0])
        # A combined title can document a subset. Only explicit statements
        # count, including when a second topic was expressly not measured.
        if described == {"ai"} and "machine learning" in requested:
            return "ai" in supported
        return _topic_matches(requested, described & supported)

    def missing_topics(self, evidence) -> set[str]:
        requested = skill_topics(self.phrase)
        if len(requested) < 2:
            return set()
        delivered = (_note_topics(item.text, requested, self.background_only) for item in evidence)
        return set(requested).difference(*delivered)

    def permits_candidate(self, meta, country, register, market, targeted):
        if self.roles or targeted:
            return self.permits_passage(meta, country)
        return self.permits_general_evidence(meta, country, register, market)

    def permits_general_evidence(self, meta, country, register, market):
        """Apply the same market approval to aggregate passages as to adapter rows."""
        from src import knowledge_approval as ka

        # A supplied development label must never confer a use in enforced mode.
        if skill_topics(self.phrase):
            if register.enforced or any(k in meta for k in ("manifest_source_id", "source_id", "knowledge_source_id")):
                return False
            # Approval follows the selected market. For geographic relevance
            # prefer the place explicitly asked about, else the selected market.
            country = country or market
        if not self.permits_general(meta, country):
            return False
        title = meta["title"]
        # Role summaries and general notes are not outlook statistics. An
        # ancillary earnings series in a role overview uses its own grant.
        if self.overview and meta.get("document_type") == "occupation":
            return True
        if labour_title_markets(title) is None:
            return True
        pay = self.overview and re.search(r"\bearnings\b", title, re.I)
        return self._approved_use(ka.source_key(meta), register, market, "compensation" if pay else "labour_outlook")

    def permits_general(self, meta, country):
        if any(k in meta for k in _ROLE_KEYS):
            return False
        # The development approval filter labels anonymous topic notes. They
        # have no publisher to verify and can never establish a role.
        if not self._publisher(meta):
            if (meta.get("source_qualification") != "UNQUALIFIED" or meta.get("document_type") != "labour_market"
                    or any(k in meta for k in ("manifest_source_id", "source_id", "knowledge_source_id"))):
                return False
        tags = (meta.get("country"), meta.get("geography"))
        title = meta.get("title")
        if not isinstance(title, str) or not title.strip():
            return False
        markets = labour_title_markets(title) if meta.get("document_type") != "occupation" else None
        if not self._compatible_markets(country, tags, markets or ()):
            return False
        # Both pre-fusion and final delivery use the original resolved phrase.
        # A market-wide grant or a generic note provides no skill subject.
        requested = skill_topics(self.phrase)
        if requested:
            note = re.fullmatch(r"(.+?) (?:demand|trends?)", title, re.I)
            if (not note or markets is not None or meta.get("document_type") != "labour_market"
                    or meta.get("source_qualification") != "UNQUALIFIED"):
                return False
            described = _note_subject(note[1])
            # An umbrella heading still needs explicit support in the passage.
            if described == _AI_FAMILY:
                return _topic_matches(requested, described)
            if described == {"ai"} and "machine learning" in requested:
                return True
            return bool(described) and all(_topic_matches(requested, {term}) for term in described)
        if meta.get("document_type") != "occupation":
            # A missing type or role code does not turn a handbook title into
            # general guidance. Admit only recognizable market or topic notes.
            if markets is not None:
                return True
            if meta.get("document_type") == "governed_knowledge" and meta.get("knowledge_source_id"):
                return bool(re.fullmatch(r"(?:gov(?:erned)?|general|market) notes?", title, re.I))
            from src.copilot.knowledge.evidence_integrity import looks_like_occupation_title

            # A market-wide question has no skill subject. A development
            # topic note must not displace or stand in for the requested total.
            if not self.phrase and not self.overview:
                return False
            topic = re.fullmatch(r"(\w+) (?:demand|trends?)", title, re.I)
            return (meta.get("document_type") == "labour_market"
                    and meta.get("source_qualification") == "UNQUALIFIED"
                    and topic is not None and not looks_like_occupation_title(topic[1]))
        # Older Occupational Outlook Handbook overviews use a series-prefixed
        # title without a code. Match the complete requested topic, never a
        # neighbouring title. This cannot qualify a statistic or a known role.
        return (self.overview and meta.get("manifest_source_id") == "bls_ooh"
                and title.startswith("OOH ")
                and same_occupation_title(title[4:], self.phrase.removesuffix(" role")))

    def permits_passage(self, meta, country):
        sid = self._publisher(meta)
        if sid not in self.sources:
            return False
        tags = [meta[key] for key in ("country", "geography") if meta.get(key)]
        if country and not all(tag_matches_country(tag, country) for tag in tags or [self.sources[sid]]):
            return False
        code = meta.get("canonical_occupation_id")
        title = meta.get("occupation_title") or meta.get("title")
        return any(code == c.occupation_code and isinstance(title, str) and same_occupation_title(title, c.title)
                   for c in self.roles)


@dataclass
class StructuredOutcome:
    """Result of structured retrieval for one question."""

    evidence: list[KnowledgeEvidence] = field(default_factory=list)
    resolved: ResolvedOccupation | None = None
    country: str | None = None
    lanes: list[str] = field(default_factory=list)
    sources_considered: list[str] = field(default_factory=list)
    source_precedence: list[str] = field(default_factory=list)
    structured_queries: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    insufficient: bool = False
    clarify: bool = False
    missing_facets: list[str] = field(default_factory=list)
    # Exact item boundaries survive filtering and ranking without splitting on
    # punctuation in legitimate task descriptions. Never sent to the model.
    role_values: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    withheld_values: int = 0
    max_value_risk: float = 0.0
    _labour_scope: _LabourScope | None = field(default=None, repr=False)


# Geographies that are not a single nation (a supra-national aggregate such as Cedefop's EU figures, global or unspecified material) may be shown as
# clearly labelled broader context for a country question; another NATION's statistics may not (same policy as the compensation lane).
from src.copilot.knowledge.countries import tag_matches_country  # noqa: E402


def _same_country(geography, country: str) -> bool:
    from src.copilot.knowledge.countries import SUPRANATIONAL_TAGS

    g = str(geography or "").strip().upper()
    return bool(g) and g not in SUPRANATIONAL_TAGS and tag_matches_country(g, country)


def _geography_allowed(geography, country: str) -> bool:
    return tag_matches_country(geography, country)


def _role_fields(intent: str) -> dict[str, set[str]]:
    """Map each requested facet to the stored facts that can support it."""
    fields = {}
    if re.search(r"\b(?:responsibilit(?:y|ies)|duties|duty)\b", intent, re.I):
        fields["responsibilities"] = {"role_task", "activity"}
    if re.search(r"\b(?:tasks?|day[- ]to[- ]day)\b", intent, re.I):
        fields["tasks"] = {"role_task"}
    if re.search(r"\b(?:skills?|competenc(?:y|ies)|capabilit(?:y|ies))\b", intent, re.I):
        fields["skills"] = {"skill"}
    if re.search(r"\bknowledge\b", intent, re.I):
        fields["knowledge"] = {"knowledge"}
    if re.search(r"\b(?:software|tools?|technolog(?:y|ies)|tech stack)\b", intent, re.I):
        fields["technology"] = {"technology"}
    if not fields and re.search(r"\bwhat (?:does|do)\b.*\bdo\b|\b(?:role of|definition|overview)\b", intent, re.I):
        fields["role overview"] = {"role_definition", "role_task", "activity"}
    return fields


class StructuredRetrievalCoordinator:
    def __init__(self, *, role_repo=None, comp_repo=None, competency_repo=None,
                 labour_repo=None, credential_repo=None, manifest_entries=None, fixture_sources=None, source_origins=None,
                 demonstration_mode: bool = False) -> None:
        # P10D-R1: evidence from a source whose ONLY recorded origin is a synthetic test fixture is WITHHELD from candidate results (abstention is better than presenting a hand-authored
        # sample as official data). ``demonstration_mode=True`` (an explicit test or demonstration) returns it, labelled "[SYNTHETIC SAMPLE DATA, not official data]".
        self.demonstration_mode = demonstration_mode
        # P10D: sources whose recorded data origin is ONLY a synthetic test fixture (hand-authored sample rows). Their evidence is still returned (coverage is
        # unchanged) but is labelled, so a synthetic row is never presented to a candidate under a real publisher's name as if it were official data.
        # P10D-R1: ``source_origins`` = {source_id: [recorded data origins]} (the origin ledger). When given (production), every evidence item carries separate provenance facts and
        # an unknown or mixed origin is never treated as verified. When absent (unit-test fixtures) no origin claim is made. ``fixture_sources`` is kept for earlier callers.
        origins = {k: list(v) for k, v in (source_origins or {}).items()}
        for sid in (fixture_sources or ()):
            origins.setdefault(sid, ["synthetic_fixture"])
        self._origins = origins if (source_origins is not None or fixture_sources) else None
        self.fixture_sources = frozenset(sid for sid, o in origins.items() if o and all(x == "synthetic_fixture" for x in o))
        self.role_repo = role_repo
        self.comp_repo = comp_repo
        self.competency_repo = competency_repo
        self.labour_repo = labour_repo
        self.credential_repo = credential_repo
        self._injected_manifest = manifest_entries is not None
        entries = manifest_entries
        if entries is None:
            try:
                entries = km.load_manifest()
            except Exception:  # pragma: no cover - manifest optional
                entries = []
        self._meta = {e.source_id: e for e in entries}

    def origin_class_of(self, source_id: str) -> str:
        """Origin class of a source (verified real, synthetic, mixed or unknown). ``None``-tracking coordinators (unit fixtures) report unknown: no claim of verification."""
        from src.copilot.knowledge.evidence_integrity import ORIGIN_UNKNOWN, origin_class

        if self._origins is None:
            return ORIGIN_UNKNOWN
        return origin_class(self._origins.get((source_id or "").split(":", 1)[0]))

    # -- source metadata ---------------------------------------------------

    def _src(self, source_id: str) -> dict:
        e = self._meta.get(source_id)
        if not e:
            return {"title": source_id, "url": None, "publisher": None,
                    "authority": constants.AUTHORITY_INDUSTRY, "region": None, "country": None}
        return {"title": e.title, "url": e.source_url, "publisher": e.publisher,
                "authority": e.authority_level, "region": e.region, "country": e.country}

    def _evidence(self, *, eid, text, source_id, lane, etype, occ_title=None, occ_code=None,
                  country=None, year=None, version=None, score=1.0, geography=None,
                  metadata=None) -> KnowledgeEvidence:
        m = self._src(source_id)
        synthetic = bool(self.fixture_sources) and source_id.split(":", 1)[0] in self.fixture_sources
        if self._origins is not None:
            from src.copilot.knowledge.evidence_integrity import evidence_integrity_fields

            metadata = {**(metadata or {}), **evidence_integrity_fields(self.origin_class_of(source_id), country or m["country"], geography or m["region"], year, version, source_id)}
        if synthetic:
            text = "[SYNTHETIC SAMPLE DATA, not official data] " + text
            m = {**m, "title": f"{m['title']} (synthetic sample)"}
            metadata = {**(metadata or {}), "data_origin": "synthetic_fixture"}
        evidence_class = _RoleEvidence if lane == RetrievalLane.STRUCTURED_ROLE else KnowledgeEvidence
        return evidence_class(
            evidence_id=eid, text=text, source_id=source_id, source_title=m["title"],
            source_url=m["url"], publisher=m["publisher"], evidence_type=etype,
            retrieval_lane=lane, authority_level=m["authority"],
            geography=geography or m["region"], country=country or m["country"],
            region=m["region"], occupation_code=occ_code, occupation_title=occ_title,
            reference_year=year, version=version, score=score, metadata=metadata or {},
        )

    # -- public API --------------------------------------------------------

    def retrieve(self, decision, query: str, *, country: str | None = None,
                 market: str | None = None, register=None) -> StructuredOutcome:
        lane = decision.lane
        request = None
        country = country or detect_country(query)
        out = StructuredOutcome(country=country, lanes=[lane],
                                source_precedence=source_priority(country))
        demand = occupational_demand(query)
        try:
            if demand and demand.topic:
                # No occupation, statistical series or sample-store fallback
                # is a skill-specific authority, including on temporal lanes.
                out._labour_scope = _LabourScope(demand.topic, background_only=demand.restricted)
                out.insufficient = True
                out.notes.append("No verified skill-demand series available.")
            elif demand and demand.restricted:
                # The stores cannot attest a live or relative period. Nor can
                # we discard an incomplete market suffix. Resolve ambiguity
                # without offering an undated series or national vacancy rate.
                match = self._resolve(query, country, out)
                if not match or not match.ambiguous:
                    out.resolved = ResolvedOccupation(phrase=extract_occupation_phrase(query))
                out.insufficient = True
                out.notes.append("No occupational evidence verified for the requested period or qualifier.")
            elif lane == RetrievalLane.COMPENSATION:
                self._role_or_comp_compensation(query, country, out)
            elif lane in (RetrievalLane.STRUCTURED_ROLE,):
                self._role(query, country, out)
            elif lane == RetrievalLane.CYBERSECURITY:
                self._cyber(query, country, out)
            elif lane == RetrievalLane.COMPETENCY:
                self._competency(query, out)
            elif lane == RetrievalLane.SENIORITY:
                self._seniority(query, out)
            elif lane in (RetrievalLane.FORECAST, RetrievalLane.OPENINGS, RetrievalLane.SHORTAGE):
                from src import knowledge_approval as ka
                from src.copilot.knowledge.approval_filter import effective_market

                request = _active_labour.get()
                if request is not None:
                    if (lane, query, country) != (request.lane, request.query, request.country):
                        raise ValueError("Inconsistent labour request")
                    register, market = request.register, request.market
                    request.begin(out)
                out._labour_scope = _LabourScope(extract_occupation_phrase(query))
                self._labour(query, country, out, kind=lane, market=effective_market(market, country),
                             register=register if register is not None else ka.current())
            elif lane == RetrievalLane.TRANSITION:
                self._transition(query, country, out)
            elif lane in (RetrievalLane.EDUCATION, RetrievalLane.TRAINING,
                          RetrievalLane.SHORT_TERM_OUTLOOK):
                self._entry_attributes(query, country, out, lane)
            elif lane == RetrievalLane.CERTIFICATION:
                self._certification(query, out)
            elif lane == RetrievalLane.LICENCE:
                self._licence(query, country, out)
            elif lane == RetrievalLane.CURRENT_VACANCY:
                self._current_vacancy(query, out)
            elif lane == RetrievalLane.MIXED:
                self._role(query, country, out)
                self._role_or_comp_compensation(query, country, out)
            # VECTOR: nothing structured; the service runs the vector lane.
        except Exception as exc:  # noqa: BLE001 - structured retrieval never crashes the turn
            out.insufficient = True
            out.notes.append(f"Structured retrieval degraded: {type(exc).__name__}")
        if out.withheld_values:
            out.notes.append("Some occupational evidence was withheld by content screening.")
        if out.country and out.evidence:
            # P10D-R1: a COUNTRY-BOUND item (statistic, projection, licence, the entry-education or outlook attribute of a national handbook) tagged to another nation is never returned
            # for a question that names a country: the education and outlook lanes returned the US handbook for UK, German and EU questions. Definitions are not country-bound.
            from src.copilot.knowledge.evidence_integrity import COUNTRY_BOUND_EVIDENCE_TYPES

            keep = [e for e in out.evidence if e.evidence_type not in COUNTRY_BOUND_EVIDENCE_TYPES or tag_matches_country(e.country or e.geography or "", out.country)]
            if len(keep) != len(out.evidence):
                foreign = sorted({(e.country or e.geography or "?") for e in out.evidence if e not in keep})
                out.notes.append(f"Withheld country-bound evidence tagged to {', '.join(foreign)}: the question asks about {out.country}, and another nation's statistics are not used as local evidence.")
                out.evidence = keep
                out.insufficient = out.insufficient or not keep
        if self.fixture_sources and not self.demonstration_mode:
            kept = [e for e in out.evidence if (e.source_id or "").split(":", 1)[0] not in self.fixture_sources]
            if len(kept) != len(out.evidence):
                dropped = sorted({(e.source_id or "").split(":", 1)[0] for e in out.evidence if e not in kept})
                out.notes.append("Evidence from synthetic sample data was withheld (" + ", ".join(dropped) + "): it is not official data and is not used as candidate guidance.")
                out.evidence = kept
                out.insufficient = out.insufficient or not kept
        if request is not None and (lane, query, country) == (request.lane, request.query, request.country):
            request.capture(out)
        return out

    # -- lane producers ----------------------------------------------------

    def _resolve(self, query, country, out, *, sample_catalogues=frozenset()) -> ResolvedOccupation | None:
        if self.role_repo is None:
            return None
        if sample_catalogues:
            resolved = _resolve_occupation(self.role_repo, query, country=country, sample_catalogues=sample_catalogues)
        else:
            resolved = resolve_occupation(self.role_repo, query, country=country)
        out.resolved = resolved
        out.structured_queries.append(f"role.search('{resolved.phrase}')")
        if resolved.ambiguous:
            out.clarify = True
            names = ", ".join(f"{c.title}" for c in resolved.candidates[:4])
            out.notes.append(f"Occupation '{resolved.phrase}' is ambiguous: {names}.")
        return resolved

    def _occupation_evidence(self, occ: dict, requested: set[str], out: StructuredOutcome) -> None:
        """Keep facets separate so a task cannot stand in for a missing tool."""
        sid, title, code = occ["source_id"], occ["title"], occ["occupation_code"]
        if sid not in out.sources_considered:
            out.sources_considered.append(sid)

        def safe(value: str) -> bool:
            scan = scan_text(value, surface=SURFACE_CHUNK)
            if not scan.flagged:
                return True
            out.withheld_values += 1
            out.max_value_risk = max(out.max_value_risk, injection_risk_from_scan(scan))
            out.insufficient = True
            return False

        def emit(key, kind, label, values, score):
            if requested and kind not in requested:
                return
            items = [v.strip() for v in values if isinstance(v, str) and v.strip() and safe(v)]
            bounded = tuple(items[:_MAX_ITEMS])
            text = label + ": " + "; ".join(bounded)
            if bounded and safe(text):
                evidence = self._evidence(
                    eid=f"{code}:{key}", source_id=sid, lane=RetrievalLane.STRUCTURED_ROLE,
                    etype=kind, occ_title=title, occ_code=code, score=score, text=text)
                # Private attributes survive model_copy (context fitting) but are
                # excluded from the public evidence schema and serialization.
                entry = self._meta.get(sid)
                evidence._role_binding = _RoleBinding(
                    code, title, sid, kind, self.origin_class_of(sid),
                    getattr(entry, "version", None) if getattr(entry, "version_policy", None) == "pinned" else None,
                    getattr(entry, "reference_year", None), evidence.text, bounded,
                )
                out.evidence.append(evidence)
                out.role_values[evidence.evidence_id] = bounded

        description = occ.get("description")
        if isinstance(description, str) and description.strip() and (not requested or "role_definition" in requested):
            # A disallowed suffix must invalidate the whole stored value.
            if safe(description):
                overview = description.strip()[:constants.MAX_CONTEXT_CHARS // 4]
                emit("description", "role_definition", "Role overview", [overview], 3.2)
        emit("tasks", "role_task", "Typical tasks/responsibilities", occ.get("tasks") or [], 3.0)
        skills, tools = [], []
        for row in occ.get("skills") or []:
            if isinstance(row, dict):
                value, kind = row.get("skill"), row.get("skill_type")
            else:
                value, kind = getattr(row, "name", row), getattr(row, "skill_type", None)
            (tools if kind == "technology" else skills).append(value)
        emit("skills", "skill", "Key skills", skills, 2.6)
        emit("tech", "technology", "Technologies/tools", tools, 2.2)
        emit("knowledge", "knowledge", "Knowledge areas", occ.get("knowledge") or [], 2.0)
        emit("activity", "activity", "Work activities", occ.get("activities") or [], 1.6)

    def _role(self, query, country, out) -> None:
        resolved = self._resolve(query, country, out)
        if not resolved or not resolved.best or resolved.ambiguous:
            out.insufficient = True
            if resolved and not resolved.candidates:
                out.notes.append(f"No structured occupation matched '{resolved.phrase}'.")
            return

        # A lower-ranked substring match is not a second source for this role.
        # The same candidate list also governs narrative evidence selection.
        title = resolved.best.title
        variants = title_variants(resolved.phrase, for_role=True)
        fields = None
        candidates = [c for c in resolved.candidates if same_occupation_title(c.title, title)]
        resolved.candidates = []
        seen_sources = set()
        for cand in candidates:
            base = cand.source_id.split(":", 1)[0]
            if base in seen_sources or not base.strip() or not cand.occupation_code.strip() or not title.strip():
                continue
            occ = self.role_repo.get_occupation(cand.occupation_code)
            out.structured_queries.append(f"role.get_occupation('{cand.occupation_code}')")
            if not occ or (occ.get("occupation_code"), occ.get("title"), occ.get("source_id")) != (
                cand.occupation_code, cand.title, cand.source_id
            ):
                continue
            # Remove the complete supplied name, including a declared alias
            # that contains the title. Words in that name are not requests.
            names = [cand.title, *(occ.get("aliases") or [])]
            supplied = next((v for v in variants if any(same_occupation_title(n, v) for n in names)), None)
            intent, named = re.subn(rf"(?<!\w){re.escape(supplied or title)}s?(?!\w)", " ", query, flags=re.I)
            if not named and not supplied:
                continue
            if fields is None:
                if not named and resolved.phrase:
                    intent = re.sub(rf"(?<!\w){re.escape(resolved.phrase)}(?!\w)", " ", query, flags=re.I)
                fields = _role_fields(intent)
                requested = set().union(*fields.values())
            resolved.candidates.append(cand)
            # Runtime coordinators carry an origin ledger. An absent, mixed or
            # uncitable source cannot substantiate a role-specific claim.
            if self._origins is not None:
                from src.copilot.knowledge.evidence_integrity import ORIGIN_VERIFIED_REAL

                if self.origin_class_of(cand.source_id) != ORIGIN_VERIFIED_REAL and base not in self.fixture_sources:
                    continue
                meta = self._src(cand.source_id)
                if not (meta["publisher"] or "").strip() or not re.fullmatch(r"https?://[^\s/?#]+[^\s]*", meta["url"] or ""):
                    continue
            seen_sources.add(base)
            self._occupation_evidence(occ, requested, out)
            if len(seen_sources) == 2:
                break
        provided = {e.evidence_type for e in out.evidence}
        missing = [key for key, kinds in (fields or {}).items() if not provided.intersection(kinds)]
        out.missing_facets.extend(missing)
        if missing or not out.evidence:
            out.insufficient = True
            out.notes.append("No matching occupational evidence for " + ", ".join(sorted(missing) or ["this role"]) + ".")

    def _role_or_comp_compensation(self, query, country, out) -> None:
        if self.comp_repo is None:
            out.insufficient = True
            out.missing_facets.append("compensation")
            out.notes.append("No compensation store available.")
            return
        resolved = out.resolved or self._resolve(query, country, out)
        phrase = resolved.phrase if resolved else query
        variants = title_variants(phrase)
        mixed = RetrievalLane.MIXED in out.lanes
        if mixed and resolved and (resolved.ambiguous or not resolved.best):
            return

        def _filter(c):
            found = []
            for v in variants:
                found.extend(self.comp_repo.filter(title=v, country=c) if c
                             else self.comp_repo.filter(title=v))
            if mixed and resolved:
                # The pay repository uses substring search too. A salary for
                # another occupation must not accompany the selected skills.
                found = [r for r in found if same_occupation_title(r.occupation_title, resolved.best.title)]
            return found

        rows = _filter(country) if country else _filter(None)
        out.structured_queries.append(
            f"compensation.filter(title~{variants}, country={country!r})")
        if not rows:
            out.insufficient = True
            out.missing_facets.append("compensation")
            if not country:
                out.notes.append("No official occupation-specific compensation data available.")
        if not rows and country:
            # Requested a specific country but have no record for it: do not fake it, and
            # NEVER substitute another nation's official statistics (§18/§36 — e.g. US BLS
            # or UK ONS may not stand in for a German salary). Only same-country records or
            # supra-national aggregates (no specific country, e.g. EU) may be offered as
            # clearly-labelled broader context.
            out.insufficient = True
            out.notes.append(
                f"No official occupation-specific compensation for '{phrase}' in {country}.")
            rows = [r for r in _filter(None)
                    if (not (r.country or "").strip() and tag_matches_country(r.geography, country))  # supra-national / unspecified, and an EU aggregate only for a European country (P10D)
                    or (r.country or "").upper() == country]
            out.structured_queries.append("compensation.filter [supra-national context only]")
        # De-duplicate equivalent records surfaced by multiple title variants.
        seen_rows, unique = set(), []
        for r in rows:
            key = (r.source_id, r.occupation_code, r.occupation_title, r.country, r.value, r.pay_period)
            if key in seen_rows:
                continue
            seen_rows.add(key); unique.append(r)
        rows = unique
        for r in rows[:6]:
            sid = r.source_id
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            band = ""
            if r.lower_bound is not None and r.upper_bound is not None:
                band = f" (range {r.lower_bound:g}–{r.upper_bound:g})"
            note = " [other geography]" if (country and (r.country or "").upper() != country) else ""
            text = (f"{r.statistic_type.title()} {r.pay_period} pay: {r.value:g} {r.currency}{band} "
                    f"in {r.country or r.geography}, {r.year or 'n/a'} "
                    f"({r.sample_quality or 'n/a'}){note}.")
            out.evidence.append(self._evidence(
                eid=f"comp:{sid}:{r.occupation_code or r.occupation_title}:{r.country}",
                source_id=sid, lane=RetrievalLane.COMPENSATION, etype="compensation",
                occ_title=r.occupation_title, occ_code=r.occupation_code,
                country=r.country, year=r.year, geography=r.geography,
                score=3.0 if not note else 1.5, text=text,
                metadata={"currency": r.currency, "pay_period": r.pay_period,
                          "statistic": r.statistic_type, "sample_quality": r.sample_quality}))

    def _cyber(self, query, country, out) -> None:
        # Prefer NICE structured evidence; supplement with role data for cyber roles.
        if self.competency_repo is not None:
            rows = self.competency_repo.search_competencies(framework="nice", limit=_MAX_ITEMS)
            out.structured_queries.append("competency.search_competencies(framework='nice')")
            for i, r in enumerate(rows):
                sid = r.get("source_id", "nice_framework")
                if sid not in out.sources_considered:
                    out.sources_considered.append(sid)
                area = r.get("area") or ""
                out.evidence.append(self._evidence(
                    eid=f"nice:{i}", source_id=sid, lane=RetrievalLane.CYBERSECURITY,
                    etype="competency", occ_title=area or "Cyber work role", score=2.8,
                    text=f"{area}: {r.get('name')}" + (f" — {r['description']}" if r.get('description') else "")))
        # Supplement with O*NET/ESCO cyber occupation if present.
        if self.role_repo is not None:
            self._role(query, country, out)

    def _competency(self, query, out) -> None:
        if self.competency_repo is None:
            out.notes.append("No competency store available.")
            return
        # Digital competence question → DigComp; else any competency match.
        framework = "digcomp" if "digital" in (query or "").lower() else None
        rows = self.competency_repo.search_competencies(framework=framework, limit=_MAX_ITEMS)
        out.structured_queries.append(f"competency.search_competencies(framework={framework!r})")
        if not rows:
            out.insufficient = True
            out.notes.append("No matching competency framework records.")
            return
        for i, r in enumerate(rows):
            sid = r.get("source_id", "")
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            area = r.get("area") or ""
            out.evidence.append(self._evidence(
                eid=f"comp_fw:{sid}:{i}", source_id=sid, lane=RetrievalLane.COMPETENCY,
                etype="competency", score=2.4,
                text=f"{r.get('framework')} · {area}: {r.get('name')}"
                     + (f" — {r['description']}" if r.get("description") else "")))

    def _seniority(self, query, out) -> None:
        if self.competency_repo is None:
            out.notes.append("No competency/behaviour store available.")
            return
        import re
        level_m = re.search(r"\b(grade\s*\w+|seo|heo|eo|senior|junior|lead|principal|director)\b",
                            query or "", re.I)
        level = level_m.group(0) if level_m else None
        rows = self.competency_repo.behaviours(level=level)
        out.structured_queries.append(f"competency.behaviours(level={level!r})")
        for i, r in enumerate(rows):
            sid = r.get("source_id", "")
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            out.evidence.append(self._evidence(
                eid=f"behaviour:{sid}:{i}", source_id=sid, lane=RetrievalLane.SENIORITY,
                etype="behaviour", score=2.5,
                text=f"{r.get('level')} · {r.get('behaviour')}: {r.get('expectation') or ''}".strip()))
        if not rows:
            out.notes.append("No source-backed seniority behaviours matched; "
                             "seniority is described by frameworks, never a fabricated years rule.")

    def _labour_sources(self, resolved, register, market) -> tuple[_LabourScope, set[str]]:
        """Check role witnesses and outlook evidence against the same customer approval snapshot."""
        denied = _LabourScope(resolved.phrase)
        if not market or not register.enabled or not self._origins:
            return denied, set()
        entries = km.load_manifest()
        published = {entry.source_id: entry for entry in entries}
        if len(published) != len(entries):
            return denied, set()

        def approved(entry, feature):
            return _labour_approved(self, entry, register, market, feature)

        roles = []
        publishers = set()
        for candidate in resolved.candidates:
            sid, code, title = candidate.source_id, candidate.occupation_code, candidate.title
            entry = published.get(sid)
            if not approved(entry, "role_definition") or entry.storage_target != constants.LANE_STRUCTURED_ROLE:
                continue
            row = self.role_repo.get_occupation(code)
            if row and (row.get("source_id"), row.get("occupation_code"), row.get("title")) == (sid, code, title):
                roles.append(candidate)
                publishers.add(entry.publisher.strip().casefold())
        if len(publishers) < (2 if resolved._inferred_group else 1):
            return denied, set()
        sources = {sid: published[sid].country for sid, m in register.enabled
                   if m == market and approved(published.get(sid), "labour_outlook")}
        statistics = {sid for sid in sources if published[sid].source_type == "labour_market_forecast"}
        return _LabourScope(resolved.phrase, tuple(roles), sources), statistics

    def _labour(self, query, country, out, *, kind: str, market, register) -> None:
        # Only injected, unledgered test stores can exercise sample data.
        # A production origin ledger (even an empty one) never takes this path.
        sample = (self._injected_manifest and self._origins is None
                  and not register.enforced and register.empty)
        catalogues = frozenset(
            sid for sid, entry in self._meta.items()
            if sample and sid not in self.fixture_sources and sid.startswith("fx_")
            and str(entry.source_url).startswith("https://fixtures.invalid/")
        )
        if self.labour_repo is None:
            # Keep the identity private: no answerable structured choice can be offered.
            out.insufficient = True
            out.notes.append("No labour-market store available.")
            if self.role_repo is not None:
                match = resolve_occupation(self.role_repo, query, country=country)
                if match.best and not match.ambiguous:
                    out._labour_scope, _ = self._labour_sources(match, register, market)
            return
        if sample:
            out._labour_scope = None  # preserve the isolated synthetic evaluation path
        resolved = self._resolve(query, country, out, sample_catalogues=catalogues)
        if resolved is None:
            out.resolved = resolve_occupation(None, query, country=country)
            out.insufficient = True
            return
        if resolved.ambiguous:
            out.insufficient = True
            return
        phrase = resolved.phrase
        # A failed identity check must not mark narrative neighbours as known
        # occupations either. Keep the requested phrase for safe withholding.
        out.resolved = ResolvedOccupation(phrase=phrase)
        if not resolved.best and (not sample or catalogues):
            out.insufficient = True
            return
        allowed = None
        if not sample:
            out._labour_scope, allowed = self._labour_sources(resolved, register, market)
            if not allowed:
                out.insufficient = True
                return
            resolved = resolved.model_copy(update={"candidates": list(out._labour_scope.roles)})
        # Some isolated sample stores supply only a literal labour label.
        # Never use a substring hit as evidence for a different occupation.
        names = [resolved.best.title] if resolved.best else title_variants(phrase)
        variants = list(dict.fromkeys(_singular(name.strip().casefold()) for name in names))
        rows: list = []
        for v in variants:
            if kind == "forecast":
                rows.extend(self.labour_repo.forecast_for(v, country))
                lane = RetrievalLane.FORECAST
            elif kind == "openings":
                rows.extend(self.labour_repo.openings_for(v))
                lane = RetrievalLane.OPENINGS
                if country:  # P10D: a country-specific question never receives another nation's openings (only same-country or supra-national records)
                    rows = [r for r in rows if _geography_allowed(r.get("geography"), country)]
            else:
                rows.extend(self.labour_repo.shortages_for(v, country))
                lane = RetrievalLane.SHORTAGE
        rows = [r for r in rows if (allowed is None or r.get("source_id") in allowed)
                and isinstance(r.get("occupation"), str)
                and any(same_occupation_title(r["occupation"], name) for name in names)]
        etype = kind
        out.structured_queries.append(f"labour.{kind}_for(~{variants}, country={country!r})")
        if kind == "openings" and country and rows and not any(_same_country(r.get("geography"), country) for r in rows):
            out.notes.append(f"No openings record for '{phrase}' in {country}; the supra-national figures shown are broader context, not {country} statistics.")
        if not rows:
            out.insufficient = True
            out.notes.append(f"No structured {kind} record for '{phrase}'"
                             + (f" in {country}." if country else "."))
            return
        out.resolved = resolved
        for i, r in enumerate(rows[:6]):
            sid = r.get("source_id", "")
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            row = self._evidence(
                eid=f"{kind}:{sid}:{i}", source_id=sid, lane=lane, etype=etype,
                occ_title=r.get("occupation"), country=r.get("country"),
                year=r.get("reference_year"), score=2.6,
                text=("[SYNTHETIC SAMPLE DATA, not official data] " if sample else "") + self._labour_text(kind, r),
                metadata={"data_origin": "synthetic_fixture"} if sample else None)
            request = _active_labour.get()
            if request is not None and request.outcome is out:
                request.authorize(row)
            out.evidence.append(row)

    @staticmethod
    def _labour_text(kind: str, r: dict) -> str:
        occ = r.get("occupation", "")
        if kind == "forecast":
            ec, rd = r.get("employment_change"), r.get("replacement_demand")
            return (f"{occ} ({r.get('country')}): employment change {ec}, replacement demand {rd}, "
                    f"horizon {r.get('horizon') or 'n/a'}.")
        if kind == "openings":
            return (f"{occ} ({r.get('geography')}): total openings {r.get('total_openings')} "
                    f"(new {r.get('new_jobs')}, replacement {r.get('replacement_demand')}), "
                    f"period {r.get('period') or 'n/a'}.")
        return (f"{occ} ({r.get('country')}): shortage {r.get('shortage_indicator')} "
                f"at {r.get('skill_level') or 'n/a'} level, {r.get('period') or 'n/a'}.")

    def _entry_attributes(self, query, country, out, lane) -> None:
        """Education / training / outlook from occupation attributes (BLS OOH, EP)."""
        resolved = self._resolve(query, country, out)
        if not resolved or not resolved.candidates or resolved.ambiguous:
            return
        want = {
            RetrievalLane.EDUCATION: [("entry_education", "education")],
            RetrievalLane.TRAINING: [("work_experience", "training"),
                                     ("on_the_job_training", "training")],
            RetrievalLane.SHORT_TERM_OUTLOOK: [("outlook", "outlook")],
        }[lane]
        seen_sources = set()
        for cand in resolved.candidates:
            base = cand.source_id.split(":", 1)[0]
            if base in seen_sources:
                continue
            occ = self.role_repo.get_occupation(cand.occupation_code)
            out.structured_queries.append(f"role.get_occupation('{cand.occupation_code}')")
            if not occ:
                continue
            emitted = False
            for field_key, etype in want:
                val = occ.get(field_key)
                if val:
                    emitted = True
                    label = field_key.replace("_", " ")
                    out.evidence.append(self._evidence(
                        eid=f"{cand.occupation_code}:{field_key}", source_id=cand.source_id,
                        lane=lane, etype=etype, occ_title=occ.get("title"),
                        occ_code=cand.occupation_code, score=2.5,
                        text=f"{label.capitalize()}: {val}"))
            if emitted:
                seen_sources.add(base)
                if cand.source_id not in out.sources_considered:
                    out.sources_considered.append(cand.source_id)
            if len(seen_sources) >= 2:
                break
        if not out.evidence:
            out.insufficient = True
            out.notes.append(f"No {lane.replace('_', ' ')} attribute found for "
                             f"'{resolved.phrase}'.")

    def _certification(self, query, out) -> None:
        if self.credential_repo is None:
            out.insufficient = True
            out.notes.append("No certification data is loaded.")
            return
        resolved = self._resolve(query, out.country, out)
        phrase = resolved.phrase if resolved else query
        rows = self.credential_repo.certifications_for(phrase) if phrase else []
        out.structured_queries.append(f"credentials.certifications_for('{phrase}')")
        if not rows:
            out.insufficient = True
            out.notes.append(f"No certification records for '{phrase}'.")
            return
        for i, r in enumerate(rows[:_MAX_ITEMS]):
            sid = r.get("source_id", "")
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            out.evidence.append(self._evidence(
                eid=f"cert:{sid}:{i}", source_id=sid, lane=RetrievalLane.CERTIFICATION,
                etype="certification", occ_title=r.get("occupation_title"), score=2.3,
                text=f"Certification (optional): {r.get('name')}"
                     + (f" — {r.get('organisation')}" if r.get("organisation") else "")))

    def _licence(self, query, country, out) -> None:
        if self.credential_repo is None:
            out.insufficient = True
            out.notes.append("No occupational-licence data is loaded.")
            return
        resolved = self._resolve(query, country, out)
        phrase = resolved.phrase if resolved else query
        rows = self.credential_repo.licences_for(phrase, country) if phrase else []
        out.structured_queries.append(f"credentials.licences_for('{phrase}', {country!r})")
        if not rows:
            out.insufficient = True
            out.notes.append(f"No occupational-licence record for '{phrase}'"
                             + (f" in {country}." if country else "."))
            return
        for i, r in enumerate(rows[:_MAX_ITEMS]):
            sid = r.get("source_id", "")
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            reqs = "; ".join(x for x in [r.get("education_requirement"),
                                         r.get("exam_requirement"),
                                         r.get("experience_requirement")] if x)
            out.evidence.append(self._evidence(
                eid=f"lic:{sid}:{i}", source_id=sid, lane=RetrievalLane.LICENCE,
                etype="licence", occ_title=r.get("occupation"), country=r.get("jurisdiction"),
                score=2.7,
                text=f"Required licence: {r.get('title')} ({r.get('jurisdiction') or 'n/a'})"
                     + (f" — {reqs}" if reqs else "")))

    def _current_vacancy(self, query, out) -> None:
        # Eurostat job-vacancy statistics (country-level; ISCO 'Total' in the
        # default export). Real official data, flagged experimental.
        if self.labour_repo is None or not hasattr(self.labour_repo, "vacancies_for"):
            out.insufficient = True
            out.notes.append("No vacancy source is loaded.")
            return
        country = out.country
        # P10D: the Eurostat store keys national rows by ISO code ("DE", "FR", ...), the EU aggregate by name and regions by their own names. The previous mapping
        # looked for "germany", never matched, and then dumped the first rows of EVERY country (a German question was answered with Madeira, Cyprus and Latvia, and
        # the coverage evaluator counted it as sufficient). A named country now matches ONLY its own national rows; a country with no row abstains.
        rate_country = country
        if country:
            code = country.upper()
            names = {"DE": {"de", "germany"}, "UK": {"uk", "gb", "united kingdom"}, "US": {"us", "united states"}}.get(code, {code.lower()})
            rows = [r for r in self.labour_repo.vacancies_for()
                    if (str(r.get("country") or "").strip().lower().startswith("european union") if code == "EU" else str(r.get("country") or "").strip().lower() in names)]
        else:
            rows = self.labour_repo.vacancies_for()  # no country asked: all countries, each labelled
        out.structured_queries.append(f"labour.vacancies_for(country={rate_country!r})")
        # Prefer the vacancy-rate (%) indicator.
        rates = [r for r in rows if (r.get("indicator") or "").lower() == "job vacancy rate"
                 and (r.get("unit") or "").lower() == "percentage"]
        rows = (rates or rows)
        if not rows:
            out.insufficient = True
            out.notes.append("No job-vacancy record is loaded for that geography.")
            return
        for r in rows[:6]:
            sid = r.get("source_id", "")
            if sid not in out.sources_considered:
                out.sources_considered.append(sid)
            exp = " [experimental statistics]" if r.get("experimental") else ""
            out.evidence.append(self._evidence(
                eid=f"vac:{sid}:{r.get('country')}:{r.get('year')}", source_id=sid,
                lane=RetrievalLane.CURRENT_VACANCY, etype="vacancy",
                country=r.get("country"), year=r.get("year"), score=2.4,
                text=(f"{r.get('indicator')}: {r.get('value')}{'%' if (r.get('unit') or '').lower()=='percentage' else ''} "
                      f"in {r.get('country')} ({r.get('year')}), all occupations{exp}.")))
        out.notes.append("Vacancy data is country-level (ISCO 'Total'); per-occupation "
                         "vacancy breakdown is not in the current Eurostat export.")

    def _transition(self, query, country, out) -> None:
        if self.role_repo is None:
            out.notes.append("No role store available for transition comparison.")
            return
        import re
        m = re.search(r"from\s+(.+?)\s+(?:in?to|to)\s+(.+?)[\?\.]?$", query or "", re.I)
        if not m:
            self._role(query, country, out)
            return
        cur = resolve_occupation(self.role_repo, m.group(1), country=country)
        tgt = resolve_occupation(self.role_repo, m.group(2), country=country)
        out.structured_queries.append(f"transition: '{cur.phrase}' -> '{tgt.phrase}'")
        if not (cur.best and tgt.best):
            out.insufficient = True
            out.notes.append("Could not resolve both occupations for the transition.")
            return
        cur_occ = self.role_repo.get_occupation(cur.best.occupation_code)
        tgt_occ = self.role_repo.get_occupation(tgt.best.occupation_code)
        if not (cur_occ and tgt_occ):
            return
        cmp = compare_occupations(cur_occ, tgt_occ)
        out.sources_considered.extend(
            s for s in {cur.best.source_id, tgt.best.source_id} if s not in out.sources_considered)
        out.evidence.append(self._evidence(
            eid=f"transition:{cur.best.occupation_code}->{tgt.best.occupation_code}",
            source_id=cur.best.source_id, lane=RetrievalLane.TRANSITION, etype="transition",
            occ_title=f"{cur.best.title} → {tgt.best.title}", score=2.7,
            text=(f"Transferable: {'; '.join(cmp.transferable_capabilities[:_MAX_ITEMS]) or 'none found'}. "
                  f"Key gaps to close: {'; '.join(cmp.key_gaps[:_MAX_ITEMS]) or 'none found'}.")))


def build_default_coordinator(config=None) -> StructuredRetrievalCoordinator:
    """Build a coordinator backed by the on-disk stores that actually exist.

    Missing stores are simply absent (their lanes report insufficient evidence),
    so this is safe to call whether or not the knowledge base has been built.
    """
    from src.copilot.knowledge.compensation import CompensationRepository
    from src.copilot.knowledge.roles import RoleRepository
    from src.copilot.knowledge.structured_ext import (
        CompetencyRepository,
        CredentialRepository,
        LabourMarketRepository,
    )

    def _open(path, cls):
        return cls(path) if os.path.isfile(path) else None

    from src.copilot.knowledge.origins import load_origins

    return StructuredRetrievalCoordinator(
        source_origins=load_origins(),
        role_repo=_open(constants.ROLE_DB_PATH, RoleRepository),
        comp_repo=_open(constants.COMPENSATION_DB_PATH, CompensationRepository),
        competency_repo=_open(constants.COMPETENCY_DB_PATH, CompetencyRepository),
        labour_repo=_open(constants.LABOUR_MARKET_DB_PATH, LabourMarketRepository),
        credential_repo=_open(constants.CREDENTIAL_DB_PATH, CredentialRepository),
    )
