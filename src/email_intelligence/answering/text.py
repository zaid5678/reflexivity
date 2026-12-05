"""Deterministic text utilities shared by rule-based extraction and question answering.

Nothing in this module knows about any particular question or answer. It provides
tokenisation, sentence segmentation with exact character offsets, and generic value
patterns (money, dates, relative dates) used to recognise evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from email_intelligence.models.documents import Document, Message

STOPWORDS = frozenset(
    """
    a about above after again against all already also am an and any are aren't as at be
    because been before being below between both but by can could did didn't do does
    doesn't doing don't down during each few for from further had has have having he her
    here hers him his how i if in into is isn't it its itself just let me more most my no
    nor not now of off on once only or other our ours out over own same she should so some
    such than that the their theirs them then there these they this those through to too
    under until up upon very was wasn't we were what when where which while who whom why
    will with would you your yours appear appears appeared expected expect still need
    needed needs proposed propose what's whose within took take taken make made
    """.split()  # noqa: SIM905
)

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9&'/#.-]*[A-Za-z0-9]|[A-Za-z0-9]")


def body_offset(message: Message, document: Document) -> int:
    """Character offset of the message body inside the raw source document."""
    offset = document.raw_text.find(message.body)
    if offset < 0:
        raise ValueError(f"Message {message.message_id} body is not present in its document.")
    return offset


def normalize(text: str) -> str:
    """Lower-case, collapse punctuation and whitespace; used for robust phrase matching."""
    return " ".join(re.sub(r"[^\w$#.]+", " ", text.casefold()).replace(" .", " ").split())


def stem(token: str) -> str:
    """A tiny suffix stripper; good enough to align 'delayed'/'delay', 'contracts'/'contract'."""
    word = token.casefold().strip(".'")
    for suffix, minimum in (
        ("ments", 6),
        ("ment", 6),
        ("ings", 6),
        ("ing", 5),
        ("ies", 5),
        ("ied", 5),
        ("ed", 4),
        ("es", 5),
        ("s", 4),
    ):
        if len(word) >= minimum and word.endswith(suffix):
            base = word[: -len(suffix)]
            if suffix in {"ies", "ied"}:
                return base + "y"
            return base
    return word


def tokens(text: str) -> list[str]:
    return [match.group(0) for match in _TOKEN.finditer(text)]


def content_terms(text: str) -> list[str]:
    """Stemmed, stopword-free terms in order of appearance (duplicates retained)."""
    result: list[str] = []
    for token in tokens(text):
        lowered = re.sub(r"'s$", "", token.casefold()).strip(".'")
        if lowered in STOPWORDS or (len(lowered) < 2 and not lowered.isdigit()):
            continue
        result.append(stem(lowered))
    return result


@dataclass(frozen=True)
class Span:
    """A sentence-like span with offsets relative to the text it was cut from."""

    start: int
    end: int
    text: str


_BOILERPLATE = re.compile(
    r"^(?:thanks?\.?|thank you\.?|thanx\.?|regards,?|best regards,?|fyi\.?|fyi -|"
    r"<<.*>>|-+|from:.*|to:.*|cc:.*|subject:.*|sent:.*|phn\s*:.*|fax\s*:.*|tel:.*|"
    r"e-?mail:.*|[\w.'-]+@[\w.-]+|\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}|x\d-\d{4})$",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.?!])\s+(?=[A-Z0-9(\"'$])|\n\s*\n|\.{3}(?=[A-Z])")


_ABBREVIATION_END = re.compile(
    r"\b(?:No|Nos|Dr|Mr|Mrs|Ms|St|Inc|Co|Corp|Ltd|Jr|Sr|vs|etc|e\.g|i\.e|approx|[A-Z])\.$"
)


def _logical_lines(text: str) -> list[tuple[int, int]]:
    """Group physical lines into logical ones, re-joining prose that was hard-wrapped."""
    groups: list[list[int]] = []
    previous = ""
    for match in re.finditer(r"[^\n]+", text):
        line = match.group(0)
        stripped = line.strip()
        if not stripped:
            continue
        continues = (
            groups
            and previous
            and previous[-1] not in ".?!:;>"
            and stripped[0].islower()
        )
        if continues:
            groups[-1][1] = match.end()
        else:
            groups.append([match.start(), match.end()])
        previous = stripped
    return [(start, end) for start, end in groups]


def sentence_spans(text: str) -> list[Span]:
    """Split text into sentences/lines, keeping exact offsets and dropping boilerplate.

    Hard-wrapped prose is re-joined (the quote then spans the original newline), tabular
    and header-like lines stay separate, and common abbreviations ("No.", "Inc.") do not
    end a sentence.
    """
    spans: list[Span] = []
    for base, end_of_line in _logical_lines(text):
        line = text[base:end_of_line]
        pieces: list[list[int]] = []
        cursor = 0
        for boundary in _SENTENCE_END.finditer(line):
            end = boundary.start() + (3 if boundary.group(0) == "..." else 0)
            pieces.append([cursor, end])
            cursor = boundary.end()
        pieces.append([cursor, len(line)])
        merged: list[list[int]] = []
        for piece in pieces:
            if merged and _ABBREVIATION_END.search(line[merged[-1][0] : merged[-1][1]]):
                merged[-1][1] = piece[1]
            else:
                merged.append(piece)
        for start, end in merged:
            raw = line[start:end]
            stripped = raw.strip()
            if not stripped:
                continue
            offset = start + raw.index(stripped)
            if _BOILERPLATE.match(stripped) or len(content_terms(stripped)) < 2:
                continue
            spans.append(Span(base + offset, base + offset + len(stripped), stripped))
    return spans


# --- value patterns ---------------------------------------------------------------

MONEY = re.compile(
    r"\$\s?(?P<num>\d[\d,]*(?:\.\d+)?|\.\d+)\s?(?P<unit>mm|million|m\b|k\b|thousand)?"
    r"|\(\$(?P<num2>\.?\d[\d.]*)(?P<unit2>mm)\)",
    re.IGNORECASE,
)

MONTHS = {
    name: index
    for index, names in enumerate(
        (
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for name in names
}
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
ABSOLUTE_DATE = re.compile(
    rf"\b(?:(?P<mname>{_MONTH_ALT})\.?\s+(?P<mday>\d{{1,2}})(?:st|nd|rd|th)?"
    rf"(?:,?\s+(?P<myear>(?:19|20)\d{{2}}))?"
    rf"|(?:mid-?|early |late )?(?P<monly>{_MONTH_ALT})\.?\s+(?P<oyear>(?:19|20)\d{{2}})"
    rf"|(?P<num_m>\d{{1,2}})/(?P<num_d>\d{{1,2}})(?:[/,](?P<num_y>\d{{2,4}}))?)\b",
    re.IGNORECASE,
)
TIME_OF_DAY = re.compile(r"\b\d{1,2}:\d{2}\s?(?:a\.?m\.?|p\.?m\.?)?|\bnoon\b", re.IGNORECASE)
RELATIVE_DATE = re.compile(
    r"\b(?:today|tomorrow|tonight|yesterday|this (?:morning|afternoon|week|friday|monday|"
    r"tuesday|wednesday|thursday)|next week|next month|end of (?:the )?(?:day|week|month)|"
    r"on (?:monday|tuesday|wednesday|thursday|friday)|by (?:monday|tuesday|wednesday|"
    r"thursday|friday)|asap|as quickly as possible|a few days)\b",
    re.IGNORECASE,
)
DURATION = re.compile(r"\b(?:within )?(?:one|two|three|six|\d+)[- ](?:year|month|week|day)s?\b",
                      re.IGNORECASE)


def parse_money(match: re.Match[str]) -> float | None:
    number = match.group("num") or match.group("num2")
    unit = (match.group("unit") or match.group("unit2") or "").casefold()
    if not number:
        return None
    try:
        value = float(number.replace(",", ""))
    except ValueError:
        return None
    if unit in {"mm", "million", "m"}:
        value *= 1_000_000
    elif unit in {"k", "thousand"}:
        value *= 1_000
    return value


def money_values(text: str) -> list[tuple[str, float]]:
    found: list[tuple[str, float]] = []
    for match in MONEY.finditer(text):
        value = parse_money(match)
        if value is not None and value > 0:
            found.append((match.group(0).strip(), value))
    return found


def is_round_amount(literal: str, value: float) -> bool:
    lowered = literal.casefold()
    if any(unit in lowered for unit in ("mm", "million", "k", "thousand")):
        return True
    return value >= 1000 and value % 1000 == 0


def parse_absolute_date(match: re.Match[str]) -> date | None:
    """Return a date when day, month and year are all stated; otherwise None."""
    try:
        if match.group("mname"):
            year = match.group("myear")
            if not year:
                return None
            month = MONTHS[match.group("mname").casefold()]
            return date(int(year), month, int(match.group("mday")))
        if match.group("num_m"):
            year_text = match.group("num_y")
            if not year_text:
                return None
            year = int(year_text)
            if year < 100:
                year += 2000
            return date(year, int(match.group("num_m")), int(match.group("num_d")))
    except ValueError:
        return None
    return None


def date_mentions(text: str) -> list[str]:
    """Absolute and relative date expressions, in order of appearance."""
    found: list[tuple[int, str]] = []
    for match in ABSOLUTE_DATE.finditer(text):
        literal = match.group(0)
        if match.group("num_m") and not match.group("num_y"):
            # "3/4" style fractions are too ambiguous without a year.
            continue
        found.append((match.start(), literal))
    for pattern in (RELATIVE_DATE, TIME_OF_DAY, DURATION):
        found.extend((match.start(), match.group(0)) for match in pattern.finditer(text))
    return [literal for _, literal in sorted(found)]


def has_unanchored_year(text: str) -> bool:
    """True when a month-day date appears without a year (e.g. 'March 3')."""
    return any(
        match.group("mname") and not match.group("myear") for match in ABSOLUTE_DATE.finditer(text)
    )
