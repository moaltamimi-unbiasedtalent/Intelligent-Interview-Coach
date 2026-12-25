"""Occupation resolution: map a natural question to structured occupations.

Turns "What does a Senior Product Manager earn in Germany?" into candidate
occupations from the RoleRepository, handling aliases (HRBP → HR Business
Partner), punctuation, seniority prefixes and source crosswalks (SOC/ISCO/ESCO/
KldB). It never silently picks between genuinely different occupations — when the
result is ambiguous it returns the ranked candidates so the caller can ask the
user to clarify.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from src.copilot.knowledge.countries import COUNTRY_NAMES, fold
from src.copilot.knowledge.router import RetrievalLane, route_question, source_priority
from src.locales import LANGUAGE_NAMES

__all__ = [
    "OccupationCandidate", "ResolvedOccupation",
    "extract_occupation_phrase", "resolve_occupation", "same_occupation_title", "title_variants",
]


# Common alias / synonym expansions (bidirectional intent). Kept small and
# profession-neutral; extend as needed.
_ALIASES = {
    "hrbp": "hr business partner",
    "hr manager": "human resources manager",
    "hr business partner": "human resources business partner",
    "hr director": "human resources director",
    "people director": "human resources director",
    "people partner": "human resources business partner",
    "swe": "software engineer",
    "sw engineer": "software engineer",
    "software developer": "software engineer",
    "developer": "software developer",
    "pm": "product manager",
    "ba": "business analyst",
    "devops": "devops engineer",
    "sre": "site reliability engineer",
    "nursing": "nurse",
}

# Seniority prefixes to strip when matching a base occupation.
_SENIORITY = re.compile(
    r"^\s*(senior|junior|lead|principal|staff|chief|head of|deputy|associate|"
    r"entry[- ]level|graduate|trainee|mid[- ]level)\s+",
    re.I,
)

# Optional article ("a"/"an"/"the") with a real word boundary so "an HR" does
# not leave a dangling "n".
_ART = r"(?:(?:an?|the)\s+)?"

# Question scaffolding to remove when extracting the occupation phrase.
_PATTERNS = [
    re.compile(rf"what (?:does|do) {_ART}(.+?)\s+(?:do|earn|need|require|make)\b", re.I),
    re.compile(rf"(?:responsibilities|duties|tasks|role) of {_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"\b(?:knowledge areas?|skills?|tools?|technologies)\s+(?:matter\s+)?for\s+{_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"skills? (?:for|of|does|do)\s+{_ART}(.+?)\s+(?:need|require|have)\b", re.I),
    re.compile(rf"(?:salary|pay|wage|compensation|earnings?) (?:for|of)\s+{_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"(?:how much (?:does|do))\s+{_ART}(.+?)\s+(?:earn|make|get paid)", re.I),
    re.compile(rf"(?:what is|what's) {_ART}(.+?)\s+(?:salary|pay)", re.I),
    re.compile(rf"(?:is|are)\s+{_ART}(.+?)\s+(?:in shortage|expected to|forecast)", re.I),
    re.compile(rf"shortage of\s+{_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"demand for\s+{_ART}(.+?)(?:\s+(?:expected|is|are|grow)\b|[\?\.]?$)", re.I),
    re.compile(rf"(?:openings?|vacancies|demand|shortage|forecast|outlook)\b.*?\bfor\s+{_ART}(.+?)[\?\.]?$", re.I),
    # Credential / entry questions: "... to work/practise as a X", "... for a X".
    re.compile(rf"(?:to\s+(?:work|practi[sc]e|become)\s+(?:as\s+)?){_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"(?:licen[cs]e|certif\w*|training|degree|education)\b.*?\bfor\s+{_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"\bdoes\s+{_ART}(.+?)\s+(?:need|require|use|do|perform|have|earn|make)\b", re.I),
]

# "in" may belong to a title. Only a complete market suffix licenses
# removing it. Reuse the country vocabulary and case-sensitive US/EU rule.
_MARKETS = frozenset(fold(name).rstrip(".") for names in COUNTRY_NAMES.values() for name in names)
# The country detector also accepts languages, demonyms, sectors and source
# names. These can qualify an occupation and cannot by themselves prove that
# the customer meant a place. Keep the existing pay-only lookup vocabulary.
_NON_PLACE_HINTS = frozenset(fold(name) for name in LANGUAGE_NAMES.values()) | {
    "british", "american", "canadian", "canadien", "canadienne", "canadese",
    "mexican", "mexicano", "brazilian", "brasileiro", "chilean", "chileno",
    "colombiano", "saudi", "european", "civil service", "federal", "kldb",
    "berufenet", "ashe", "esco", "cedefop", "eurostat",
}
_IN_MARKET = re.compile(r"(.*\S)\s+in\s+(.+)", re.I)
_TRAILING = re.compile(
    r"\s+(?:(?-i:US|EU)|USA|U\.S\.?|UK|united states|united kingdom|germany|europe|"
    r"typically|usually|role|position|job|occupation|expected|grow|growing|forecast)$",
    re.I,
)
# Lead-ins that wrap the occupation in labour-market questions.
_LEADIN = re.compile(r"^(?:the\s+)?demand\s+for\s+", re.I)
# Only trim a complete predicate or coordinated pay facet. An unknown
# occupational suffix, including a compound title with "and", must survive.
_CONTINUATION = re.compile(
    r"\s+(?:typically|usually|(?:is|are)\s+(?:most\s+)?(?:important|useful|required|needed)|"
    r"(?:would|could|will|can)\s+help\s+(?:me|us)\s+prepare|"
    r"and\s+(?:(?:their|its|the)\s+)?(?:salary|pay|wages?|compensation|earnings?))"
    r"$",
    re.I,
)


class OccupationCandidate(BaseModel):
    occupation_code: str
    title: str
    source_id: str
    score: float = 0.0


class ResolvedOccupation(BaseModel):
    phrase: str = ""
    candidates: list[OccupationCandidate] = Field(default_factory=list)
    ambiguous: bool = False

    @property
    def best(self) -> OccupationCandidate | None:
        return self.candidates[0] if self.candidates else None


def _clean(text: str) -> str:
    text = re.sub(r"[^\w\s&/+-]", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _capture(query: str) -> str:
    """Keep the supplied title intact until literal identity has been tried."""
    q = (query or "").strip()
    for pat in _PATTERNS:
        m = pat.search(q)
        if m:
            phrase = _LEADIN.sub("", m.group(1).strip())
            if phrase:
                return phrase
    q = re.sub(r"^(what|which|how|tell me about|describe|explain)\b.*?\b(a|an|the)\b", "", q, flags=re.I)
    return _LEADIN.sub("", q).strip().rstrip("?!")


def _market_clause(text: str, *, pay_only: bool) -> bool:
    """Consume only a complete named market or a pair of named markets."""
    for location in re.split(r"\s+(?:and|&)\s+", text, maxsplit=1, flags=re.I):
        name = re.sub(r"^(?:the|den|der)\s+", "", location, flags=re.I)
        key = fold(name).rstrip(".")
        if name not in {"US", "EU"} and key not in _MARKETS:
            return False
        if key in _NON_PLACE_HINTS and not pay_only:
            return False
    return True


def _context_forms(text: str, *, pay_only: bool = False) -> tuple[str, ...]:
    """Keep literal names ahead of a single validated market and request."""
    literal = _clean(text)
    market = _IN_MARKET.fullmatch(text)
    if not market:
        return literal, _clean(_CONTINUATION.sub("", _TRAILING.sub("", text)))
    if _market_clause(market[2], pay_only=pay_only):
        return literal, _clean(_CONTINUATION.sub("", market[1]))

    # A predicate or facet may follow the market. Try the complete title
    # ("Lecturer in German") before treating its ending as geography.
    words = market[2].rsplit(maxsplit=_REQUEST_WORDS)
    for split in range(len(words) - 1, 0, -1):
        suffix = " ".join(words[split:])
        if not (_CONTINUATION.fullmatch(" " + suffix) or _FACET_CLAUSE.fullmatch(suffix)):
            continue
        location = " ".join(words[:split])
        if _market_clause(location, pay_only=pay_only):
            return literal, _clean(f"{market[1]} in {location}"), _clean(market[1])
    return literal, _clean(_CONTINUATION.sub("", text))


def extract_occupation_phrase(query: str) -> str:
    """Best-effort occupation phrase from a natural-language question."""
    pay_only = route_question(query).lane == RetrievalLane.COMPENSATION
    return _context_forms(_capture(query), pay_only=pay_only)[-1]


def title_variants(phrase: str, *, for_role: bool = False) -> list[str]:
    """Include the complete name without seniority when matching a resolved role."""
    variants = _normalise(phrase)
    if for_role and variants:
        # "Senior Teacher of Basic Skills" can match "Teacher of Basic Skills".
        # Check that name before intent trimming, without broadening pay searches.
        name = _SENIORITY.sub("", variants[0])
        if name and name != variants[0]:
            return list(dict.fromkeys([variants[0], name, *variants[1:]]))
    return variants


# Trailing intent nouns that describe what is ASKED about an occupation, not the
# occupation itself ("software developer salary", "data analyst skills"). Stripping a
# trailing run of these yields the bare occupation phrase so it resolves — added as an
# extra variant (the original is kept, so nothing regresses). Never applied to the whole
# phrase (an intent word alone is not an occupation).
_INTENT_TAIL = re.compile(
    r"(?:\s+(?:salary|salaries|pay|wage|wages|compensation|earnings?|remuneration|"
    r"outlook|demand|forecasts?|projections?|jobs?|employment|vacancy|vacancies|"
    r"openings?|growth|shortages?|"
    r"certifications?|licen[cs]es?|qualifications?|credentials?|requirements?|"
    r"skills?|responsibilities|duties|tasks?|knowledge|abilities|role|roles))+$",
    re.I,
)


def _strip_intent_tail(text: str) -> str:
    stripped = _INTENT_TAIL.sub("", text).strip()
    return stripped if stripped else text


def _singular(title: str) -> str:
    """Only allow a simple terminal plural. Keep all role qualifiers."""
    word = title.rsplit(" ", 1)[-1]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return title[:-1]
    return title


def same_occupation_title(left: str, right: str) -> bool:
    """Symmetric title comparison without synonym or seniority expansion."""
    return _singular(left.strip().casefold()) == _singular(right.strip().casefold())


def _normalise(phrase: str) -> list[str]:
    """Return search variants for a phrase (alias-expanded, seniority-stripped)."""
    base = phrase.strip().lower()
    variants = [base]
    # Bare occupation with any trailing intent nouns removed (e.g. "... salary"/"... skills").
    intent_free = _strip_intent_tail(base)
    if intent_free != base:
        variants.append(intent_free)
    if base in _ALIASES:
        variants.append(_ALIASES[base])
    if intent_free in _ALIASES:
        variants.append(_ALIASES[intent_free])
    stripped = _SENIORITY.sub("", intent_free).strip()
    if stripped and stripped != base:
        variants.append(stripped)
        if stripped in _ALIASES:
            variants.append(_ALIASES[stripped])
    variants += [_singular(v) for v in variants]
    # De-duplicate, keep order.
    seen, out = set(), []
    for v in variants:
        if v and v not in seen:
            seen.add(v); out.append(v)
    return out


# Longest occupation-phrase window scanned when the whole extracted phrase does
# not resolve (e.g. verbose keyword queries that embed the role among other terms).
_MAX_WINDOW = 5
_IDENTITY_LIMIT = 20
_REQUEST_WORDS = 15
_MODIFIER = (
    r"(?:typical|core|key|common|essential|main|day[- ]to[- ]day|daily|primary|"
    r"(?:most )?important|required)"
)
_FACET = r"(?:skills?|responsibilities|duties|tasks?|knowledge(?: areas?)?|tools?|technolog(?:y|ies)|tech stack)"
# Allow a qualified second facet ("and essential clinical skills") and
# bounded industry context after a pair of facets in verbose agent queries.
_FACET_CLAUSE = re.compile(
    rf"(?:{_MODIFIER} )?{_FACET}(?: (?:and|&) (?:{_MODIFIER} (?:[\w-]+ )?)?{_FACET}"
    r"(?: (?:in|for|(?-i:[A-Z][\w-]*[A-Z0-9][\w-]*))(?: [\w-]+){1,4})?)?", re.I,
)


def _intent_clause(tail: str) -> bool:
    """A first keyword alone cannot license dropping the rest of a job title."""
    return bool(
        _INTENT_TAIL.fullmatch(" " + tail)
        or _FACET_CLAUSE.fullmatch(tail)
        or (" " not in tail and route_question(tail).lane != RetrievalLane.VECTOR)
    )


def _identity_names(text: str):
    """Prefer the longest title. Bound the request suffix, not the exact title."""
    yield text
    # At most two qualified facets, a connective and bounded industry context.
    words = text.rsplit(" ", _REQUEST_WORDS)
    for split in range(len(words) - 1, 0, -1):
        if _intent_clause(" ".join(words[split:])):
            yield " ".join(words[:split])


def _leading_windows(phrase: str, max_n: int = _MAX_WINDOW):
    """Yield the query's leading word windows, longest first.

    Anchored at the START of the phrase on purpose: in a non-scaffolded keyword
    query a candidate genuinely leads with the role ("Senior Product Manager
    typical responsibilities…", "registered nurse day-to-day duties…"), so the
    leading phrase is the occupation. Scanning every interior window instead would
    pluck a real occupation word out of an otherwise-unrelated phrase
    ("intergalactic vibe *curator*") and invent a role — exactly the wrong-role
    failure the spec forbids. Longest-first so a multi-word occupation is preferred
    over a shorter, noisier prefix; the caller stops at the first length that
    resolves anything.
    """
    tokens = _clean(phrase).split()
    for n in range(min(max_n, len(tokens)), 0, -1):
        yield " ".join(tokens[:n])


# Role-introducing scaffolding: a connective + an article strongly signals that an
# occupation follows, wherever it sits in the query ("… expected of a <role>",
# "for a <role>", "as a <role>", "skills needed by a <role>", "does a <role>…").
# This makes resolution position-agnostic (role at the start, middle or end)
# WITHOUT the "pick any occupation word found somewhere" failure the spec forbids:
# a bare noun with no connective ("intergalactic vibe curator") is never captured.
# "expected of a" is covered by the "of" alternative, "needed by a" by "by",
# "required for a" by "for". The captured phrase runs to the next clause boundary.
_SCAFFOLD = re.compile(
    r"\b(?:of|for|as|by|does|do)\s+(?:a|an|the)\s+([\w][\w\s&/+-]*?)(?=[,.;:?!]|$)",
    re.I,
)


def _scaffolded_candidates(query: str):
    """Yield occupation-candidate phrases that follow a role-introducing connective.

    Each captured phrase begins with the occupation (the connective + article are
    the anchor), so the caller resolves it with the same conservative leading-window
    matching. Multiple matches (e.g. two different roles) all surface, so genuinely
    ambiguous queries still resolve to ambiguity rather than a guess.
    """
    for m in _SCAFFOLD.finditer(query or ""):
        cand = _clean(m.group(1))
        if cand:
            yield cand


def resolve_occupation(repo, query: str, *, country: str | None = None,
                       limit: int = 5) -> ResolvedOccupation:
    """Resolve an occupation from ``query`` using the role repository.

    Match the requested canonical title before expanding aliases or dropping
    seniority. Source precedence for the market breaks equivalent matches.

    Resolution has three general stages (no role, prompt or query is special-cased),
    each tried only when the previous resolved nothing, so clean queries are
    unaffected:

    1. Extract the occupation phrase from the question scaffolding and look it up.
    2. Scaffold-anchored, position-agnostic: find candidates that follow a
       role-introducing connective + article ("… expected of a <role>", "for a
       <role>", "as a <role>") anywhere in the query — this resolves a trailing or
       mid-sentence occupation the Agent may generate.
    3. Leading-window: for a non-scaffolded keyword query that leads with the role
       ("Senior Product Manager typical responsibilities …"), scan the leading
       windows.

    Stages 2 and 3 keep only close (exact/prefix) title matches, so noise never
    invents a role; genuinely different occupations still surface as ambiguous and
    the caller then reports insufficient rather than guessing.
    """
    pay_only = route_question(query).lane == RetrievalLane.COMPENSATION
    forms = _context_forms(_capture(query), pay_only=pay_only)
    phrase = forms[-1]
    if repo is None:
        return ResolvedOccupation(phrase=phrase)

    priority = source_priority(country)

    def _src_rank(sid: str) -> int:
        base = sid.split(":", 1)[0] if sid else sid
        return priority.index(base) if base in priority else len(priority)

    seen: dict[tuple[str, str], OccupationCandidate] = {}
    search_limit = max(20, limit * 4)
    truncated = False
    alias_conflict = False

    def _exact(name: str) -> bool:
        nonlocal truncated, alias_conflict
        # Probe both directions of the same conservative terminal-s rule.
        singular = _singular(name)
        plural = singular + "s"
        alternate = plural if _singular(plural) == singular else singular
        rows = repo.search(singular, exact_alternate=alternate, limit=_IDENTITY_LIMIT + 1)
        if not rows:
            return False
        if len(rows) > _IDENTITY_LIMIT:
            truncated = True
            return True
        # A declared alias can be embedded in the title. Market precedence
        # ranks corroborating sources, never two different meanings of an alias.
        if not same_occupation_title(rows[0]["title"], name):
            alias_conflict |= any(not same_occupation_title(r["title"], rows[0]["title"]) for r in rows[1:])
        for row in rows:
            sid = row["source_id"]
            exact = row["title"].strip().casefold() == name
            seen[sid, row["occupation_code"]] = OccupationCandidate(
                **row, score=(4.0 if exact else 3.0) - _src_rank(sid) * 0.1,
            )
        return True

    def _collect(variant: str, min_match: float, matches: dict) -> None:
        nonlocal truncated
        # A partial page of unordered substring matches cannot prove a
        # unique identity. Bound the work and abstain if a code could be hidden.
        rows = repo.search(variant, limit=search_limit + 1)
        if len(rows) > search_limit:
            truncated = True
            return
        for row in rows:
            title = row.get("title", "")
            sid = row.get("source_id", "")
            key = (sid, row.get("occupation_code", ""))
            tl = title.lower()
            # Simple lexical closeness: exact > startswith > contains.
            if tl == variant:
                match = 3.0
            elif tl.startswith(variant) or variant.startswith(tl):
                match = 2.0
            else:
                match = 1.0
            if match < min_match:
                continue
            score = match - _src_rank(sid) * 0.1
            if key in matches and matches[key].score >= score:
                continue
            matches[key] = OccupationCandidate(
                occupation_code=key[1],
                title=title, source_id=sid, score=score,
            )

    def _literal_before_context(forms: tuple[str, ...]) -> bool:
        """A known complete name wins even if its ending resembles a market."""
        nonlocal phrase
        for literal in forms[:-1]:
            if not literal or literal == forms[-1]:
                continue
            stripped = _SENIORITY.sub("", literal)
            if _exact(literal.casefold()) or (stripped != literal and _exact(stripped.casefold())):
                phrase = literal
                return True
        return False

    def _identity(text: str) -> bool:
        nonlocal phrase
        # A trailing intent noun can be part of a real title. Try the whole
        # title first, then the bare role, before any synonym or seniority loss.
        # Also exhaust genuine facet boundaries before a crowded fuzzy match
        # on an intermediate prefix such as "<occupation> daily".
        names = list(_identity_names(text))
        for name in names:
            if _exact(name.casefold()):
                phrase = name
                return True
        # A seniority modifier cannot make a competing declaration disappear.
        # Keep the supplied phrase for intent removal and compensation matching.
        for name in names:
            stripped = _SENIORITY.sub("", name)
            if stripped != name and _exact(stripped.casefold()):
                phrase = name
                return True
        return False

    def _lookup(text: str, min_match: float = 1.0) -> None:
        # A retained "in ..." can be a specialization. A substring of a
        # longer alias cannot establish that the generic title applies.
        if _identity(text) or (not pay_only and _IN_MARKET.fullmatch(text)):
            return
        matches = {}
        for variant in _normalise(text):
            _collect(variant, min_match, matches)
        seen.update(matches)

    def _collect_leading(text: str, *, keyword: bool = False) -> None:
        """Collect close matches from ``text``'s leading windows, longest first,
        stopping at the first window length that resolves anything."""
        nonlocal phrase
        candidates = (_clean(text),) if keyword else _context_forms(text, pay_only=pay_only)
        cleaned = candidates[-1]
        if not keyword:
            if _literal_before_context(candidates):
                return
            if len(cleaned.split()) > _MAX_WINDOW and _identity(cleaned):
                return
        for window in _leading_windows(cleaned):
            tail = cleaned[len(window):].strip()
            if tail and not _intent_clause(tail):
                # After a scaffold, a single recognized subject can qualify
                # the role ("in software"). Unknown title extensions cannot.
                subject = re.fullmatch(r"in (\w+)", tail, re.I)
                context = subject and route_question(subject[1]).lane == RetrievalLane.STRUCTURED_ROLE
                # Only a known clause can follow a shortened scaffolded
                # title. An unmatched explicit title may still clarify.
                if keyword or not (unmatched_title or context or _TRAILING.fullmatch(" " + tail)):
                    continue
            before = len(seen)
            _lookup(window, min_match=2.0)
            if truncated or len(seen) > before:
                if not truncated and phrase == cleaned:
                    phrase = window
                break

    # Stage 1: prefer the title the customer actually supplied. Expanding
    # aliases first can let another taxonomy's related occupation outrank it.
    if phrase and not _literal_before_context(forms):
        _lookup(phrase)

    unmatched_title = phrase if not seen and any(p.search(query) for p in _PATTERNS) else ""

    # Stage 2: scaffold-anchored, position-agnostic. Each candidate begins with the
    # role (the connective + article are the anchor); every candidate is tried so
    # two distinct roles still surface as ambiguous.
    if not seen and not truncated:
        for cand in _scaffolded_candidates(query):
            _collect_leading(cand)

    # Stage 3: leading-window fallback for occupation-leading keyword queries.
    if not seen and not truncated:
        _collect_leading(query, keyword=True)

    if truncated:
        return ResolvedOccupation(phrase=phrase)
    ranked = sorted(seen.values(), key=lambda c: (-c.score, c.title, c.source_id, c.occupation_code))
    # Check before truncation. Identical labels cannot clarify which of two
    # codes in one taxonomy the customer means. A unique alias can resolve it.
    identities = set()
    for candidate in ranked:
        if not same_occupation_title(candidate.title, ranked[0].title):
            continue
        label = (candidate.source_id, _singular(candidate.title.strip().casefold()))
        if label in identities:
            return ResolvedOccupation(phrase=phrase)
        identities.add(label)
    ambiguous = alias_conflict or any(
        not same_occupation_title(c.title, ranked[0].title) and ranked[0].score - c.score < 0.25
        for c in ranked[1:]
    )
    candidates = ranked[:limit]
    # Shortened windows can warrant a clarification, but cannot establish
    # a single occupation when the complete, explicitly named title was unknown.
    if unmatched_title and not ambiguous:
        return ResolvedOccupation(phrase=unmatched_title)
    return ResolvedOccupation(phrase=phrase, candidates=candidates, ambiguous=ambiguous)
