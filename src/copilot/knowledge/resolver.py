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
from dataclasses import dataclass

from pydantic import BaseModel, Field, PrivateAttr

from src.copilot.knowledge.countries import COUNTRY_NAMES, fold
from src.copilot.knowledge.evidence_integrity import looks_like_occupation_title
from src.copilot.knowledge.router import RetrievalLane, RouteDecision, route_question, source_priority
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

# Keep evidence of an explicit subject even when its full specialization
# exceeds the generic title heuristic. Use the same predicates for capture
# and for deciding whether a residual phrase can accept market totals.
_LABOUR_STATE = r"in (?:(?:high|strong) )?(?:shortage|demand)"
_SHORTAGE = r"faces? (?:a )?shortages?"
_SUBJECT = re.compile(rf"\b(?:is|are)\s+{_ART}(.+?)\s+(?:{_LABOUR_STATE}|expected to|forecast)\b", re.I)
_LABOUR_NOUN = re.compile(
    rf"(?:(?:is|are)(?: there)? )?{_ART}(.+) (?:demand|shortages?)\b(.*)", re.I,
)
_LABOUR_TAIL = re.compile(r"(?: (?:growing|rising|increasing|falling|declining))?(?: (?:in|across) (.+))?", re.I)

# Question scaffolding to remove when extracting the occupation phrase.
_PATTERNS = [
    re.compile(rf"what (?:does|do) {_ART}(.+?)\s+(?:do|earn|need|require|make)\b", re.I),
    re.compile(rf"(?:responsibilities|duties|tasks|role) of {_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"\b(?:knowledge areas?|skills?|tools?|technologies)\s+(?:matter\s+)?for\s+{_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"skills? (?:for|of|does|do)\s+{_ART}(.+?)\s+(?:need|require|have)\b", re.I),
    re.compile(rf"(?:salary|pay|wage|compensation|earnings?) (?:for|of)\s+{_ART}(.+?)[\?\.]?$", re.I),
    re.compile(rf"(?:how much (?:does|do))\s+{_ART}(.+?)\s+(?:earn|make|get paid)", re.I),
    re.compile(rf"(?:what is|what's) {_ART}(.+?)\s+(?:salary|pay)", re.I),
    _SUBJECT,
    re.compile(rf"\b(?:do|does|will)\s+{_ART}(.+?)\s+{_SHORTAGE}\b", re.I),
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
_MARKETS = {fold(name).rstrip("."): code for code, names in COUNTRY_NAMES.items() for name in names}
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
    _inferred_group: bool = PrivateAttr(default=False)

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
    subject = _noun_subject(q)
    if subject:
        return subject
    q = re.sub(r"^(what|which|how|tell me about|describe|explain)\b.*?\b(a|an|the)\b", "", q, flags=re.I)
    return _LEADIN.sub("", q).strip().rstrip("?!")


def _market_codes(text: str, *, pay_only: bool = False) -> tuple[str, ...] | None:
    """Resolve a complete place or pair of places, never a substring of a title."""
    codes = []
    for location in re.split(r"\s+(?:and|&)\s+", text, maxsplit=1, flags=re.I):
        name = re.sub(r"^(?:the|den|der)\s+", "", location, flags=re.I)
        key = fold(name).rstrip(".")
        code = name if name in {"US", "EU"} else _MARKETS.get(key)
        if not code or (key in _NON_PLACE_HINTS and not pay_only):
            return None
        codes.append(code)
    return tuple(codes)


def _context_forms(text: str, *, pay_only: bool = False) -> tuple[str, ...]:
    """Keep literal names ahead of a single validated market and request."""
    literal = _clean(text)
    market = _IN_MARKET.fullmatch(text)
    if not market:
        return literal, _clean(_CONTINUATION.sub("", _TRAILING.sub("", text)))
    if _market_codes(market[2], pay_only=pay_only):
        return literal, _clean(_CONTINUATION.sub("", market[1]))

    # A predicate or facet may follow the market. Try the complete title
    # ("Lecturer in German") before treating its ending as geography.
    words = market[2].rsplit(maxsplit=_REQUEST_WORDS)
    for split in range(len(words) - 1, 0, -1):
        suffix = " ".join(words[split:])
        if not (_CONTINUATION.fullmatch(" " + suffix) or _FACET_CLAUSE.fullmatch(suffix)):
            continue
        location = " ".join(words[:split])
        if _market_codes(location, pay_only=pay_only):
            return literal, _clean(f"{market[1]} in {location}"), _clean(market[1])
    return literal, _clean(_CONTINUATION.sub("", text))


def _demand_forms(subject: str) -> tuple[str, ...]:
    # Preserve the literal title first. Remove a complete, validated place
    # or keep the entire suffix, never leave a dangling "across the".
    across = re.fullmatch(r"(.+) across (.+)", subject, re.I)
    if across:
        literal = _clean(subject)
        return (literal, _clean(across[1])) if _market_codes(across[2]) else (literal,)
    return _context_forms(subject)


def _query_forms(query: str, demand: _Demand | None, *, pay_only: bool) -> tuple[str, ...]:
    if demand and demand.topic:
        return (demand.topic,)
    if demand and demand.subject:
        return _demand_forms(demand.subject)
    return _context_forms(_capture(query), pay_only=pay_only)


_PROJECTION = r"(?:expected|predicted|projected|forecast)"
_QUANTITY = r"(?:annual|total|overall)"
_OPENINGS = rf"(?:(?:{_QUANTITY}|{_PROJECTION}) ){{0,2}}(?:job )?openings"
_MARKET = r"(?:labou?r|jobs?) market"
_OUTLOOK = r"(?:forecast|outlook)"
_TREND = rf"(?:jobs?|employment|{_MARKET}) {_OUTLOOK}"


def _aggregate_markets(text: str, subject: str) -> tuple[str, ...] | None:
    """An empty tuple means a general subject without a place. None means no match."""
    # Try the entire subject first so 'Job' and 'Annual' cannot become places.
    core = rf"(?:{subject})(?: (?:in|for|across) (.+))?"
    match = re.fullmatch(core, text, re.I) or re.fullmatch(rf"(.+?) {core}", text, re.I)
    if not match:
        return None
    places = []
    for qualifier in match.groups():
        if qualifier:
            codes = _market_codes(qualifier)
            if not codes:
                return None
            places.extend(codes)
    return tuple(places)


def _aggregate_labour_question(query: str) -> bool:
    """Only a complete aggregate request can clear an occupational target."""
    text = " ".join((query or "").split()).rstrip(" ?.!").replace("’", "'")
    front = re.fullmatch(r"(?:in|for|across) (.+?),? (how many .+)", text, re.I)
    if front:
        if not _market_codes(front[1]):
            return False
        text = front[2]
    text = re.sub(r"^(?:what (?:is|are)|what's) (?:the )?", "", text, flags=re.I)
    openings = re.sub(r"^how many ", "", text, flags=re.I)
    # A place may precede or follow the predicate. In either order the
    # entire remaining subject and every place must be accounted for.
    predicate = rf" are (?:there|{_PROJECTION})"
    if _aggregate_markets(openings, rf"{_OPENINGS}(?:{predicate})?") is not None:
        return True
    final = re.fullmatch(rf"(.+){predicate}", openings, re.I)
    if final and _aggregate_markets(final[1], _OPENINGS) is not None:
        return True
    lead = re.fullmatch(rf"{_OUTLOOK} for (?:the )?(.+)", text, re.I)
    if lead:
        return _aggregate_markets(lead[1], rf"{_MARKET}|jobs") is not None
    return _aggregate_markets(text, _TREND) is not None


def _noun_subject(query: str) -> str:
    """Keep the entire modifier of a labour noun, e.g. 'a school nurse shortage'."""
    match = _LABOUR_NOUN.fullmatch(" ".join(query.split()).rstrip(" ?!."))
    if not match or re.search(r"\b(?:in(?: high| strong)?|faces?(?: a)?)$", match[1], re.I):
        return ""
    # An unrecognized suffix cannot justify looking up a shorter role.
    tail = _LABOUR_TAIL.fullmatch(match[2])
    return match[1] if tail and (not tail[1] or _market_codes(tail[1])) else query


@dataclass(frozen=True)
class _Demand:
    subject: str
    lane: str
    # Current and time-bounded claims need evidence for that period.
    # An unparsed qualification must not silently broaden the request.
    restricted: bool = False
    # Keep a general topic distinct from both a role and an empty market-wide request.
    topic: str = ""


_DEMAND = re.compile(
    rf"(?:(?:what|which|is|are|will) )?{_ART}(.+?) "
    r"(?:(?:is |are )?(?:expected to be |forecast to be )?|(?:will )?be )"
    r"(?:most )?(?:(currently|now|right now) )?in (short supply|shortage|(?:high |strong )?demand)\b(.*)", re.I,
)
_WHEN = r"(?:right now|now|currently|today|at the moment|(?:in the )?next (?:few years|year))"
_PERIOD = re.compile(rf" {_WHEN}\b", re.I)
_FRONT = re.compile(rf"((?:{_WHEN}|in|across)\b[^,]*?)(?:, | (?=is |are |will |which |what |how ))", re.I)
_DEMAND_TIME = re.compile(rf"(?<!\S)(?:{_WHEN}|current|short[- ]term)(?!\S)", re.I)
_DEMAND_FIRST = re.compile(
    rf"(?:(?:is(?: there)?|will(?: there be)?|how (?:is|will)|what is) )?{_ART}"
    r"(?:(.+?) )?demand\b(.*?) for (.+)", re.I,
)
_SKILL_ROLE = re.compile(
    rf" (?:for|of|among|within|in|(?:if I work |to work )?as|when applying for) "
    rf"{_ART}(.+)", re.I,
)


def _skill_topic(subject: str) -> bool:
    topic = subject.casefold()
    return (topic in {"", "technical", "soft", "hard", "core", "machine learning", "deep learning", "artificial intelligence"}
            or (topic.isalpha() and looks_like_occupation_title(topic, allow_topic_single=True)
                and not looks_like_occupation_title(topic)))


def _general_demand_topic(topic: str) -> bool:
    # Only a shared skills head allows coordination. Both topics must be
    # independently general, with no residual role or unsupported qualifier.
    skills = re.fullmatch(r"(.+) skills?", topic, re.I)
    if not skills:
        return _skill_topic(topic)
    parts = re.split(r" (?:and|or) ", skills[1], maxsplit=1, flags=re.I)
    return all(_skill_topic(part) for part in parts)


_EVIDENCE_REQUEST = re.compile(
    r"(?:what (?:does|do|can) (?:the )?(?:available )?"
    r"(?:evidence|data|research|studies|reports|sources|statistics|findings) "
    r"(?:say|show|suggest|indicate|reveal|tell (?:us|me)) (?:about|on|regarding)|"
    r"(?:what evidence (?:is there|is available|do we have)|what is the evidence|"
    r"is there (?:any )?evidence|show me (?:the )?evidence) (?:of|for|on|about)|"
    r"what do we know about) (?:the )?(.+)", re.I,
)


def skill_topics(phrase: str, *, note: bool = False) -> frozenset[str]:
    """Return all validated subjects of a complete skill phrase, or none."""
    phrase = " ".join(phrase.casefold().split())
    if not note and phrase in {"skill", "skills"}:
        return frozenset({"skills"})
    if not note and not phrase.endswith((" skill", " skills")):
        return frozenset()
    topics = set()
    for part in re.split(r" (?:and|or|&) ", phrase, maxsplit=1):
        subject = re.sub(r" skills?$", "", part)
        subject = {"artificial intelligence": "ai", "ml": "machine learning"}.get(subject, subject)
        if not subject or not _skill_topic(subject):
            return frozenset()
        topics.add(subject)
    return frozenset(topics)


def _evidence_skill_topic(request: str) -> str:
    """Finish the demand predicate before considering a trailing place."""
    match = re.fullmatch(
        r"(?:(.+? skills?) (?:in )?demand|demand for (.+? skills?))(?: (?:in|across) (.+))?",
        request, re.I,
    )
    if not match or (match[3] and not _market_codes(match[3])):
        return ""
    topic = match[1] or match[2]
    return topic if skill_topics(topic) else ""


def _temporal_lane(period: str) -> str:
    return (RetrievalLane.SHORT_TERM_OUTLOOK if re.search(r"\b(?:next|short)\b", period, re.I)
            else RetrievalLane.CURRENT_VACANCY)


def _qualification_period(text: str) -> str | None:
    """Return the period, an empty string for a market alone, or None for unknown wording."""
    if re.fullmatch(_WHEN, text, re.I):
        return text
    # Accept a period on either side of one whole, recognized place.
    place = re.fullmatch(rf"(?:({_WHEN}) )?(?:in|across) (.+?)(?: ({_WHEN}))?", text, re.I)
    if not place or (place[1] and place[3]) or not _market_codes(place[2]):
        return None
    return place[1] or place[3] or ""


def _demand_qualification(text: str) -> tuple[str, bool]:
    """Keep an unsupported modifier restrictive. A time cue can only select a lane."""
    period = _qualification_period(text)
    if period is not None:
        return period, False
    hint = _DEMAND_TIME.search(text)
    return (hint[0] if hint else ""), True


def _temporal_demand(text: str, leading_period: str, unverified_front: bool) -> _Demand | None:
    """A general time-based route still needs a role and labour-purpose check."""
    match = _DEMAND_FIRST.fullmatch(text)
    if not match:
        return None
    modifiers, gap = match[1] or "", match[2].strip()
    # Commas around a place or period delimit a qualifier, not a list of
    # facets. Validate the entire enclosed phrase just like an unpunctuated gap.
    parenthetical = re.fullmatch(rf",\s*((?:in|across|{_WHEN})\b[^,]*),", gap, re.I)
    if parenthetical:
        gap = parenthetical[1].strip()
    # A coordinated facet ("demand and salary for ...") isn't a qualifier.
    if re.match(r"(?:and|or)\b|[,&/]", gap, re.I) or re.search(r"\b(?:and|or)$|[,&/]$", modifiers, re.I):
        return None
    between, unverified = _demand_qualification(gap) if gap else ("", False)
    period = _PERIOD.search(match[3]) or _DEMAND_TIME.search(modifiers)
    when = period[0] if period else between or leading_period
    # Keep arbitrary lead-in text outside the demand predicate. In an
    # explicit question, an unknown premodifier cannot authorize a fact.
    place = re.sub(r"(?<!\S)(?:high|strong|low)(?!\S)", "", _DEMAND_TIME.sub("", modifiers), flags=re.I)
    market = " ".join(place.split())
    if market and not _market_codes(market) and match.start(1) == 0:
        return None
    target = _PERIOD.sub("", match[3])
    target = re.sub(r" (?:high|strong|low|grow|rise|increase|decline|growing|rising|increasing|declining)"
                    r"(?=$| (?:in|across) )", "", target, flags=re.I)
    target = re.sub(r"^(?:an?|the) ", "", target, flags=re.I)
    topic = _demand_forms(target)[-1]
    if skill_topics(topic):
        # A period limits what a note can support. It never turns a skill
        # into a job title or a request for a nationwide vacancy count.
        return _Demand("", _temporal_lane(when) if when else RetrievalLane.FORECAST,
                       restricted=bool(when or unverified or unverified_front), topic=topic)
    if not (when or unverified or unverified_front):
        return None
    general = re.fullmatch(rf"{_MARKET}|jobs|workers|skills", topic, re.I)
    if general or (topic and _general_demand_topic(topic)):
        return None
    lane = _temporal_lane(when) if when else route_question(text).lane
    return _Demand(target, lane, restricted=True)


def _skill_complement(suffix: str) -> str | None:
    """Only a complete market modifier leaves a general skills question general."""
    place = re.fullmatch(r" (?:in|across) (.+)", suffix, re.I)
    if not suffix or (place and (_market_codes(place[1]) or _skill_topic(place[1]))):
        return ""
    # A leading market can itself contain spaces. Only consume a recognized
    # location followed by a second, independent occupational complement.
    if place:
        followed = _SKILL_ROLE.search(place[1])
        if followed and _market_codes(place[1][:followed.start()]):
            suffix = followed[0]
    match = _SKILL_ROLE.fullmatch(suffix)
    if not match:
        return None
    # Strip grammatical wrappers, never a specialization inside the title.
    role = re.sub(r" (?:profession|roles?|jobs?)(?=$| (?:in|across) )", "", match[1], flags=re.I)
    if re.search(r"(?:^| )(?:in|across|among|within|for|as|an?|the)$", role, re.I):
        return None
    return role


def occupational_demand(query: str) -> _Demand | None:
    """Resolve the original request independently of translation and title keywords."""
    text = " ".join((query or "").split()).rstrip(" ?!.")
    evidence = _EVIDENCE_REQUEST.fullmatch(text)
    if evidence and re.search(r"\bdemand\b", evidence[1], re.I):
        request = evidence[1]
        topic = _evidence_skill_topic(request)
        if topic:
            return _Demand("", RetrievalLane.FORECAST, topic=topic)
        # A present or future claim cannot be answered with an undated topic note.
        period = _DEMAND_TIME.search(request)
        lane = route_question(request).lane
        if period or lane in (RetrievalLane.CURRENT_VACANCY, RetrievalLane.SHORT_TERM_OUTLOOK):
            timed = _temporal_demand(request, "", False)
            if timed and timed.subject:
                return timed
            return _Demand(request, _temporal_lane(period[0]) if period else lane, restricted=True)
    # Keep the original query for country detection and source authorization.
    leading_period = ""
    unverified_front = False
    for _ in range(2):  # A market and a period can occur in either order.
        front = _FRONT.match(text)
        if not front:
            break
        period, unverified = _demand_qualification(front[1])
        unverified_front |= unverified
        leading_period = period or leading_period
        text = text[front.end():]
    match = _DEMAND.fullmatch(text)
    if not match:
        return _temporal_demand(text, leading_period, unverified_front)
    subject, present, predicate, suffix = match.groups()
    period = _PERIOD.search(suffix)
    when = period[0] if period else leading_period or present
    suffix = _PERIOD.sub("", suffix)
    lane = RetrievalLane.FORECAST if predicate.lower().endswith("demand") else RetrievalLane.SHORTAGE
    if when:
        lane = _temporal_lane(when)
    skills = re.fullmatch(r"(?:(.+) )?skills?", subject, re.I)
    if skills:
        subject = skills[1] or ""
        if re.search(r"(?:\b(?:and|or)|[,&/])$", subject, re.I):
            return None  # mixed request, e.g. "salary and skills"
        following = _skill_complement(suffix)
        phrase = skills[0]
        topic = skill_topics(phrase)
        if following is None or (following and not topic):
            # Neither a partial role nor two competing titles justify a broader search.
            return _Demand(text, lane, restricted=True)
        if following:
            subject, suffix = following, ""
        elif topic:
            if suffix and not subject:
                place = re.fullmatch(r" (?:in|across) (.+)", suffix, re.I)
                if place and not _market_codes(place[1]):
                    phrase = f"{place[1]} skills"
            return _Demand("", lane, restricted=bool(when or unverified_front), topic=phrase)
    tail = _LABOUR_TAIL.fullmatch(suffix)
    complete = tail and (not tail[1] or _market_codes(tail[1]))
    return _Demand(subject, lane, bool(when) or unverified_front or not complete)


def occupational_route(query: str) -> RouteDecision:
    demand = occupational_demand(query)
    if demand and demand.subject:
        return RouteDecision(demand.lane, "occupational labour predicate")
    return route_question(query)


def has_labour_target(query: str, phrase: str) -> bool:
    """For a non-aggregate request, recognize targets before or after the predicate."""
    demand = occupational_demand(query)
    if demand is not None:
        return bool(demand.subject)
    if looks_like_occupation_title(phrase):
        return True
    if re.search(r"\b(?:openings?|vacancies|forecast|outlook)\b", query, re.I):
        return True
    if not re.search(r"\b(?:demand|shortages?)\b", query, re.I):
        return False
    if _noun_subject(query) or _SUBJECT.search(query) or re.search(r"\b(?:demand|shortages?)\b.*?\b(?:for|of)\s+", query, re.I):
        return True
    # A role-first fragment supplies its subject directly. A question
    # asking which skills are in demand supplies no occupational subject.
    fragment = re.match(rf"(.+?)\s+(?:{_LABOUR_STATE}|{_SHORTAGE})\b", query.strip(), re.I)
    return bool(fragment and not re.match(r"(?:what|which|how|when|where|why|who)\b", fragment[1], re.I))


def labour_title_markets(title: str) -> tuple[str, ...] | None:
    """Keep geographic qualifiers for comparison with the request and document tags."""
    subject = rf"{_OPENINGS}|(?:{_QUANTITY} )?(?:{_TREND}|{_MARKET}(?: trends)?|earnings|employment|unemployment)"
    return _aggregate_markets(" ".join(title.split()), subject)


def extract_occupation_phrase(query: str) -> str:
    """Best-effort occupation phrase from a natural-language question."""
    if _aggregate_labour_question(query):
        return ""
    pay_only = occupational_route(query).lane == RetrievalLane.COMPENSATION
    return _query_forms(query, occupational_demand(query), pay_only=pay_only)[-1]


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


def _source_root(source_id: str) -> str:
    """Source editions share the same root for identity and corroboration."""
    return source_id.partition(":")[0].strip().casefold()


def _complete_identity(row: dict) -> bool:
    return all(isinstance(row.get(k), str) and row[k].strip()
               for k in ("source_id", "occupation_code", "title")) and bool(_source_root(row["source_id"]))


def _corroborated(roots: set[str]) -> bool:
    """Two catalogues from a single registered publisher are not independent."""
    if len(roots) < 2:
        return False
    from src.copilot.knowledge.manifest import load_manifest

    try:
        publishers = {entry.source_id.casefold(): entry.publisher.strip().casefold() for entry in load_manifest()}
    except (OSError, ValueError):
        return False
    return len({publishers[key] for key in roots if publishers.get(key)}) > 1


# Only infer roles from simple modified or coordinated titles. Delimited
# lists, exclusions and complements can name a different occupation or the
# object of the work. Literal titles and registered aliases take precedence.
_SIMPLE_TITLE = re.compile(r"\w+(?:[-' ]\w+)*")
_RELATION = re.compile(
    r"\b(?:except(?:ing)?|excl(?:uding)?|other than|not|non|without|"
    r"including|of|for|to|by|with|in|on|under|supporting|supervising|assisting|(?:helpers?|supervisors?)(?= ))\b"
)


def _group_member(title: str, role: str) -> bool:
    if not _SIMPLE_TITLE.fullmatch(title) or _RELATION.search(title):
        return False
    if role.endswith(" professional"):
        # An explicit field asks for several roles, each with a single head.
        return title.rpartition(" ")[0] == role.removesuffix(" professional")
    if " " not in role:
        # A bare role can head simple titles such as "Data Analyst". Don't
        # infer that a trailing topic or a longer list names a profession.
        modifier, _, head = title.partition(" ")
        return head == role and modifier.isalpha() and looks_like_occupation_title(role)
    return title.endswith(" " + role)


def resolve_occupation(repo, query: str, *, country: str | None = None,
                       limit: int = 5) -> ResolvedOccupation:
    return _resolve_occupation(repo, query, country=country, limit=limit)


def _resolve_occupation(repo, query: str, *, country: str | None, limit: int = 5,
                        sample_catalogues: frozenset[str] = frozenset()) -> ResolvedOccupation:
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

    A shortened window needs a recognized request or context boundary.
    A family of distinct titles can prompt clarification, never select a role.
    """
    if _aggregate_labour_question(query):
        return ResolvedOccupation(phrase="")
    lane = occupational_route(query).lane
    pay_only = lane == RetrievalLane.COMPENSATION
    demand = occupational_demand(query)
    forms = _query_forms(query, demand, pay_only=pay_only)
    phrase = forms[-1]
    if repo is None or (demand and demand.topic):
        return ResolvedOccupation(phrase=phrase)

    priority = source_priority(country)

    def _src_rank(sid: str) -> int:
        base = sid.split(":", 1)[0] if sid else sid
        return priority.index(base) if base in priority else len(priority)

    seen: dict[tuple[str, str], OccupationCandidate] = {}
    search_limit = max(20, limit * 4)
    truncated = False
    inferred_group = False

    def _exact(name: str, *, canonical_only: bool = False) -> bool:
        nonlocal truncated
        # Probe both directions of the same conservative terminal-s rule.
        singular = _singular(name)
        plural = singular + "s"
        alternate = plural if _singular(plural) == singular else singular
        rows = repo.search(singular, exact_alternate=alternate, limit=_IDENTITY_LIMIT + 1)
        if not rows:
            return False
        if len(rows) > _IDENTITY_LIMIT or not all(_complete_identity(row) for row in rows):
            # Do not let an incomplete literal promote an alias or fallback.
            truncated = True
            return True
        if canonical_only and not same_occupation_title(rows[0]["title"], name):
            return False
        for row in rows:
            sid = row["source_id"]
            exact = row["title"].strip().casefold() == name
            seen[sid, row["occupation_code"]] = OccupationCandidate(
                **row, score=(4.0 if exact else 3.0) - _src_rank(sid) * 0.1,
            )
        return True

    def _collect_group(name: str) -> None:
        """Match whole occupational groups without inferring an individual role."""
        nonlocal truncated, inferred_group
        role = _singular(_SENIORITY.sub("", name).casefold())
        plural_labour = (
            lane in {RetrievalLane.OPENINGS, RetrievalLane.FORECAST, RetrievalLane.SHORTAGE}
            and name == phrase and name.isalpha() and role != name.casefold()
        )
        rows = repo.search(role.removesuffix(" professional"), limit=search_limit + 1)
        if len(rows) > search_limit:
            truncated = True
            return
        matches = {}
        titles = set()
        for row in rows:
            if not _complete_identity(row):
                continue
            title = _singular(row["title"].strip().casefold())
            if not _group_member(title, role):
                continue
            sid = row["source_id"]
            matches[sid, row["occupation_code"]] = OccupationCandidate(**row, score=1.0 - _src_rank(sid) * 0.1)
            titles.add(title)
        # A plural can infer a shared title only with independent publishers.
        # Explicit sample catalogues exercise the same matching logic offline
        # without registering synthetic sources or authorizing factual use.
        roots = {_source_root(sid) for sid, _ in matches}
        sample = len(roots) >= 2 and roots <= sample_catalogues
        if len(titles) > 1 or (plural_labour and (sample or _corroborated(roots))):
            inferred_group = True
            seen.update(matches)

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

    def _lookup(text: str) -> None:
        nonlocal phrase
        if _identity(text) or (not pay_only and _IN_MARKET.fullmatch(text)):
            return
        # Built-in expansions can identify a canonical title, not a partial
        # match or a second alias. Keep the customer's wording for retrieval.
        for name in _identity_names(text):
            alias = _ALIASES.get(_SENIORITY.sub("", name).casefold())
            if alias and _exact(alias, canonical_only=True):
                phrase = name
                return
        for name in _identity_names(text):
            before = len(seen)
            _collect_group(name)
            if len(seen) > before or truncated:
                phrase = name
                return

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
                # Failing to find a title never licenses dropping a qualifier.
                if keyword or not (context or _TRAILING.fullmatch(" " + tail)):
                    continue
            before = len(seen)
            _lookup(window)
            if truncated or len(seen) > before:
                if not truncated and phrase == cleaned:
                    phrase = window
                break

    # Stage 1: prefer the title the customer actually supplied. Expanding
    # aliases first can let another taxonomy's related occupation outrank it.
    if phrase and not _literal_before_context(forms):
        _lookup(phrase)

    unmatched_title = phrase if not seen and (_noun_subject(query) or any(p.search(query) for p in _PATTERNS)) else ""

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
        label = (_source_root(candidate.source_id), _singular(candidate.title.strip().casefold()))
        if label in identities:
            return ResolvedOccupation(phrase=phrase)
        identities.add(label)
    # Market priority orders choices. It cannot resolve different meanings.
    ambiguous = any(not same_occupation_title(c.title, ranked[0].title) for c in ranked[1:])
    candidates = ranked[:limit]
    # A fallback must not establish a single role for an unknown explicit title.
    if unmatched_title and not ambiguous:
        return ResolvedOccupation(phrase=unmatched_title)
    resolved = ResolvedOccupation(phrase=phrase, candidates=candidates, ambiguous=ambiguous)
    resolved._inferred_group = inferred_group
    return resolved
