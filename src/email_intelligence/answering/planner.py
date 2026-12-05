"""Turn a natural-language question into a retrieval plan.

The planner only looks at the wording of the question. It extracts weighted content
terms, capitalised anchor phrases (names the question mentions), and the *aspects* the
question asks for (a reason, an amount, a date, a person, a prohibition, ...). Each aspect
has a generic sentence cue used later to check whether the evidence answers that part of
the question. No aspect cue mentions any specific corpus value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from email_intelligence.answering.text import ABSOLUTE_DATE as _ABSOLUTE_DATE
from email_intelligence.answering.text import (
    DURATION,
    MONEY,
    RELATIVE_DATE,
    STOPWORDS,
    TIME_OF_DAY,
    content_terms,
)
from email_intelligence.models.common import RecordModel

_QUESTION_NOISE = frozenset(
    {
        "what", "which", "who", "whom", "when", "why", "how", "where", "did", "does", "do",
        "was", "were", "is", "are", "for", "each", "and", "the", "in", "of", "from", "to",
        "a", "an", "it", "they", "that", "this", "team", "matter", "matters", "any",
        "exact", "explicit", "new", "relevant", "say", "said", "appear", "appears",
    }
)
_QUESTION_NOISE_STEMS = frozenset(content_terms(" ".join(_QUESTION_NOISE)))


@dataclass(frozen=True)
class AspectRule:
    name: str
    description: str
    question_cue: re.Pattern[str]
    sentence_cue: re.Pattern[str]


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


_DATE_CUE = re.compile(
    "|".join(
        (
            _ABSOLUTE_DATE.pattern,
            RELATIVE_DATE.pattern,
            TIME_OF_DAY.pattern,
            DURATION.pattern,
            r"\b(?:due(?! to)|deadline|effective|in-service|schedul\w*)\b",
        )
    ),
    re.IGNORECASE,
)

ASPECTS: tuple[AspectRule, ...] = (
    AspectRule(
        "reason", "the reason or cause",
        _rx(r"\bwhy\b|\breasons?\b|\bcause\b|\bwhat was it for\b|\bpurpose\b"),
        _rx(r"\b(?:due to|because|since|as a result|in order to|reason|so that|therefore|"
            r"claim\w*|on the grounds)\b"),
    ),
    AspectRule(
        "amount", "the amount of money involved",
        _rx(r"\bhow much\b|\bamount\b|\bcost\b|\bowed\b|\bdue\b|\bpayment\b"),
        MONEY,
    ),
    AspectRule(
        "date", "the relevant date, deadline or timing",
        _rx(r"\bwhen\b|\buntil\b|\bdates?\b|\bdeadlines?\b|\beffective\b|\btook effect\b|"
            r"\btake effect\b|\bscheduled\b"),
        _DATE_CUE,
    ),
    AspectRule(
        "person", "who is involved or responsible",
        _rx(r"\bwho\b|\bresponsible\b|\bfollowing up\b"),
        _rx(r"\b(?:following up|follow up|responsible|I will|we will|I am|"
            r"let me know|please)\b|\b[A-Z][a-z]+ [A-Z][a-z]+(?:,| and)"),
    ),
    AspectRule(
        "prohibition", "what was not to be done",
        _rx(r"\bnot to do\b|\binstructed not\b|\bnot to\b|\bnot do\b"),
        _rx(r"\b(?:do not|don't|not to|never|refrain)\b"),
    ),
    AspectRule(
        "title", "the title or role",
        _rx(r"\btitle\b|\bjob description\b|\brole\b"),
        _rx(r"\b(?:title|vice president|president|director|manager|VP|job description|"
            r"reports? to|reporting to)\b"),
    ),
    AspectRule(
        "change", "what changed or was requested to change",
        _rx(r"\bchanged\b|\bchanges\b|\bamend\w*|\bmodif\w*"),
        _rx(r"\b(?:chang\w*|amend\w*|remov\w*|replac\w*|revis\w*|instead)\b|"
            r"\bfrom [A-Z][\w ]+ to [A-Z]"),
    ),
    AspectRule(
        "mitigation", "the proposed response or mitigation",
        _rx(r"\bmitigat\w*|\bresponse\b|\bproposed\b"),
        _rx(r"\b(?:should|consider|could|propos\w*|recommend\w*|request\w*|use|"
            r"amendment)\b"),
    ),
    AspectRule(
        "pending", "what still needed to happen",
        _rx(r"\bstill need\w*|\bneeded to happen\b|\bremain\w*|\boutstanding\b|\bnot yet\b"),
        _rx(r"\b(?:next|need to|have to|has to|will|must|still|not yet|haven't|hasn't|"
            r"hopefully|trying|to do)\b"),
    ),
    AspectRule(
        "completed", "what had already happened",
        _rx(r"\balready\b|\bhappened\b"),
        _rx(r"\b(?:was|were|has been|have been|had been|filed|issued|completed|done)\b"),
    ),
    AspectRule(
        "recommendation", "what was recommended",
        _rx(r"\brecommend\w*"),
        _rx(r"\b(?:recommend\w*|concur|suggest\w*|advis\w*)\b"),
    ),
    AspectRule(
        "termination", "what was terminated",
        _rx(r"\bterminat\w*"),
        _rx(r"\bterminat\w*"),
    ),
    AspectRule(
        "unreviewed", "information not yet reviewed or incorporated",
        _rx(r"\bnot yet\b|\bnot been\b|\bunreviewed\b"),
        _rx(r"\b(?:haven't|have not|hasn't|has not|not yet)\b"),
    ),
)
ASPECTS = (
    *ASPECTS,
    AspectRule(
        "position", "the position or argument being taken",
        _rx(r"\bposition\b|\bargu\w*|\bstance\b"),
        _rx(r"\b(?:statement|response|argu\w*|claim\w*|support\w*|contend\w*|position)\b"),
    ),
)
ASPECTS_BY_NAME = {aspect.name: aspect for aspect in ASPECTS}

_ANCHOR = re.compile(r"(?:[A-Z][\w&-]*|\d+)(?:'s)?(?:\s+(?:[A-Z][\w&-]*|\d+)(?:'s)?)*")


class QuestionPlan(RecordModel):
    question: str
    terms: list[str]
    anchors: list[str]
    aspects: list[str]
    aggregate: bool


def plan_question(question: str) -> QuestionPlan:
    anchors: list[str] = []
    for match in _ANCHOR.finditer(question):
        words = [re.sub(r"'s$", "", word) for word in match.group(0).split()]
        while words and words[0].casefold() in STOPWORDS | _QUESTION_NOISE:
            words = words[1:]
        while words and words[-1].casefold() in STOPWORDS | _QUESTION_NOISE:
            words = words[:-1]
        if not words or all(word.isdigit() for word in words):
            continue
        phrase = " ".join(words)
        if phrase not in anchors:
            anchors.append(phrase)

    terms: list[str] = []
    for term in content_terms(question):
        if term in _QUESTION_NOISE_STEMS or term in terms:
            continue
        terms.append(term)

    aspects = [aspect.name for aspect in ASPECTS if aspect.question_cue.search(question)]
    # A question with no named anchors and an enumerating shape ("Which matters ...") asks
    # for an inventory across the corpus rather than about a single matter.
    aggregate = not anchors and bool(re.match(r"\s*(?:which|list|what)\b", question, re.I))
    return QuestionPlan(
        question=question, terms=terms, anchors=anchors, aspects=aspects, aggregate=aggregate
    )
