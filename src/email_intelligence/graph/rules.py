"""Deterministic, LLM-free population of the knowledge graph.

The LLM extractors in ``extraction`` and ``assertions`` need an API key. This module is a
transparent baseline that needs none: it recognises entities with generic surface
patterns (people from message headers, organisations by legal/business suffix, acronyms
recurring across messages, numbered stations, numbered contracts, named projects and
dockets) and records one assertion per (sentence, event cue). Every assertion carries an
evidence span whose quote is verified against the source document by the database.

Nothing here is specific to any question; the patterns are general to business email.
All identifiers are UUIDv5 values derived from content, so re-running is idempotent.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field

from email_intelligence.answering.text import (
    ABSOLUTE_DATE,
    STOPWORDS,
    Span,
    body_offset,
    is_round_amount,
    money_values,
    parse_absolute_date,
    sentence_spans,
)
from email_intelligence.models.assertions import Assertion, Evidence
from email_intelligence.models.common import (
    EpistemicStatus,
    ProcessingRunStatus,
    RecordModel,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.models.documents import Document, Message
from email_intelligence.models.entities import Entity
from email_intelligence.models.operations import ProcessingRun
from email_intelligence.storage.repository import Repository

log = logging.getLogger(__name__)

EXTRACTOR_VERSION = "rules-v1"

_ORG_SUFFIX = (
    r"Co\.|Company|Corp\.?|Corporation|Inc\.?|Ltd\.?|LLC|L\.P\.|Commission|Department|"
    r"Dept\.?|Pipeline|Products|Energy|Marketing|Partners|Services|Group|Refining|Trading"
)
ORGANIZATION = re.compile(
    rf"\b((?:[A-Z][A-Za-z&'-]*\.?[ \t]+){{0,4}}[A-Z][A-Za-z&'-]*[ \t]+(?:{_ORG_SUFFIX})"
    rf"(?:[ \t]+of[ \t]+[A-Z][a-z]+)?)(?![A-Za-z])"
)
ACRONYM = re.compile(r"\b[A-Z]{2,6}\b")
STATION = re.compile(r"\bStations?\s+(\d{1,2}(?:\s*(?:,|/|and|&)\s*\d{1,2})*)", re.IGNORECASE)
CONTRACT = re.compile(r"\b([A-Z][A-Za-z]*)\s*#\s?(\d{4,})\b")
PROJECT = re.compile(
    r"\b((?:[A-Z][\w&'-]*[ \t]+){1,4})(Expansion|Project|Filing|Proceeding)\b"
)
DOCKET = re.compile(
    r"\b(?:Docket No\.?\s*)?([A-Z]{1,3}\d{2}-\d{2,3}(?:-\d{3})?|I\.\d{2}-\d{2}-\d{3})\b"
)

_NOT_ENTITY_ACRONYMS = frozenset(
    """
    FYI RE FW FWD CC BCC PM AM CST CDT EST EDT PST OK ASAP TX USA US CEO CFO VP II III IV
    NOT THE AND FOR TO IS IN OF NO MY ME IT AN ON AT DOC XLS PDF HTML URL WWW COM NET EB
    PHN FAX MMBTU MMCF BCF MDQ ID TBD OR IF SO BE DO WE HE AS BY UP GO ALL NEW YOU ARE WILL
    THIS THAT WITH FROM HAVE ANY CAN PLEASE THANKS NOTE MR MS MRS DR JR SR LTD INC CORP CO
    LLC LP MW MWH KW GAS PST NA YES ET AL EOL ETA AKA PS
    """.split()  # noqa: SIM905
)
_LEADING_NOISE = frozenset(
    {
        "attached", "please", "note", "the", "a", "an", "our", "your", "their", "if", "in",
        "on", "for", "from", "to", "with", "and", "of", "re", "fw", "fwd", "subject", "dear",
        "hi", "hello", "thanks", "this", "that", "as", "at", "by", "regarding", "per",
        "neither", "either", "both", "legal", "specialist", "inc", "butane", "propane",
    }
)

PREDICATE_CUES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("terminate", r"\bterminat\w*"),
        ("amend", r"\bamend\w*"),
        ("remove", r"\b(?:remov\w*|withdraw\w*|abandon\w*)"),
        ("delay", r"\b(?:delay\w*|slides?\b|slip\w*|postpon\w*|extension|extend\w*)"),
        ("schedule", r"\b(?:schedul\w*|in-service)"),
        ("elect", r"\belect(?:ed|ion)?\b"),
        ("title", r"\b(?:title|vice president|job description|reports? to|reporting to)\b"),
        ("pay", r"\b(?:pay\w*|paid|invoice\w*)\b"),
        ("assess", r"\bassess\w*"),
        ("protest", r"\bprotest\w*"),
        ("file", r"\bfil(?:e|ed|ing)\b"),
        ("serve", r"\b(?:serv(?:e|ed)\b|service\b|citation)"),
        ("recommend", r"\b(?:recommend\w*|suggest\w*|propos\w*|should consider|concur)"),
        ("request", r"\b(?:request\w*|please|can we|would appreciate)"),
        ("claim", r"\b(?:claim\w*|alleg\w*)"),
        ("follow_up", r"\bfollow\w*[- ]up\b"),
        ("effective", r"\beffective\b|\btook effect\b"),
        ("deadline", r"\b(?:due|deadline)\b|\bby (?:the end|noon|this|next|monday|tuesday"
                     r"|wednesday|thursday|friday)\b"),
        ("prohibit", r"\b(?:do not|don't|not to)\b"),
        ("net", r"\bnett?(?:ing|ed)?\b"),
        ("confirm", r"\bconfirm\w*"),
    )
)
_NEGATION = re.compile(r"\b(?:not|n't|never|no longer|without)\b", re.IGNORECASE)
_BELIEF = re.compile(r"\b(?:believe|think|understand|appears?|seems?|certain)\b", re.IGNORECASE)
_ALLEGATION = re.compile(r"\b(?:claim\w*|alleg\w*)\b", re.IGNORECASE)
_HYPOTHETICAL = re.compile(r"\b(?:if|should consider|could|may|might|would)\b", re.IGNORECASE)
_PROPOSAL = re.compile(r"\b(?:recommend\w*|suggest\w*|propos\w*|request\w*|please|can we|"
                       r"would appreciate|should)\b", re.IGNORECASE)
_PLANNED = re.compile(r"\b(?:will|need to|needs to|have to|has to|scheduled|plan\w*|expect\w*|"
                      r"hope\w*|going to|next)\b", re.IGNORECASE)
_PAST = re.compile(r"\b(?:was|were|has been|have been|had|did|filed|issued|terminated|"
                   r"confirmed|elected|assessed|agreed)\b", re.IGNORECASE)
_APPROXIMATE = re.compile(r"\b(?:approx\w*|about|around|roughly|nearly|almost|mid-)", re.I)


class RuleExtractionReport(RecordModel):
    extractor: str = EXTRACTOR_VERSION
    processing_run_id: str
    messages_processed: int = Field(ge=0)
    entities_found: int = Field(ge=0)
    entities_created: int = Field(ge=0)
    assertions_found: int = Field(ge=0)
    assertions_created: int = Field(ge=0)
    evidence_created: int = Field(ge=0)
    entities_by_type: dict[str, int] = Field(default_factory=dict)
    assertions_by_predicate: dict[str, int] = Field(default_factory=dict)


@dataclass
class _EntityDraft:
    entity_type: str
    canonical_name: str
    aliases: set[str] = field(default_factory=set)
    mention_message_ids: set[str] = field(default_factory=set)

    @property
    def entity_id(self) -> str:
        return entity_id_for(self.entity_type, self.canonical_name)


@dataclass(frozen=True)
class _Mention:
    entity_key: tuple[str, str]
    start: int
    end: int


def _distinct_aliases(draft: _EntityDraft) -> list[str]:
    """Aliases unique under the repository's normalisation, excluding the canonical name."""
    seen = {" ".join(draft.canonical_name.casefold().split())}
    result: list[str] = []
    for alias in sorted(draft.aliases):
        key = " ".join(alias.casefold().split())
        if key not in seen:
            seen.add(key)
            result.append(alias)
    return result


def entity_id_for(entity_type: str, canonical_name: str) -> str:
    key = f"{EXTRACTOR_VERSION}:entity:{entity_type}:{' '.join(canonical_name.casefold().split())}"
    return str(uuid5(NAMESPACE_URL, key))


def _person_name_from_display(display: str) -> str | None:
    value = re.sub(r"\[mailto:[^\]]*\]|<[^>]*>|@CORVANE|\"", "", display).strip()
    value = re.sub(r"\s+on \d{1,2}/\d{1,2}/\d{2,4}.*$", "", value).strip()
    if "/" in value:
        value = value.split("/", 1)[0]
    if "@" in value or not value:
        return None
    if "," in value:
        last, _, first = value.partition(",")
        first = re.sub(r"\(.*?\)", "", first).strip()
        first_parts = [part for part in first.split() if len(part.strip(".")) > 1]
        last = re.sub(r"\b(?:Jr|Sr|III|II)\b\.?", "", last).strip()
        if not first_parts or not last or (" " in last and len(last.split()) > 2):
            return None
        return f"{first_parts[0]} {last}"
    parts = [part for part in value.split() if part[0].isupper()]
    if 2 <= len(parts) <= 3 and all(part.isalpha() for part in parts):
        return f"{parts[0]} {parts[-1]}"
    return None


def _person_name_from_email(email: str) -> str | None:
    local = email.split("@", 1)[0]
    parts = [part for part in re.split(r"[._]+", local) if part]
    if len(parts) == 2 and all(len(part) > 1 and part.isalpha() for part in parts):
        return f"{parts[0].capitalize()} {parts[1].capitalize()}"
    return None


def _clean_phrase(phrase: str) -> str:
    words = phrase.split()
    while words and words[0].casefold().strip(".") in _LEADING_NOISE:
        words = words[1:]
    return " ".join(words).strip(" ,.;:")


def _is_shouting(line: str) -> bool:
    letters = [char for char in line if char.isalpha()]
    return len(letters) > 12 and sum(char.isupper() for char in letters) / len(letters) > 0.6


class _Extractor:
    def __init__(self, repository: Repository) -> None:
        self.repository = repository
        self.entities: dict[tuple[str, str], _EntityDraft] = {}
        self.person_lookup: dict[str, tuple[str, str]] = {}
        self._person_regex: re.Pattern[str] | None = None

    def _entity(self, entity_type: str, name: str, alias: str | None = None) -> tuple[str, str]:
        key = (entity_type, " ".join(name.casefold().split()))
        draft = self.entities.get(key)
        if draft is None:
            draft = _EntityDraft(entity_type=entity_type, canonical_name=" ".join(name.split()))
            self.entities[key] = draft
        if alias and alias.strip() and alias.strip() != draft.canonical_name:
            draft.aliases.add(" ".join(alias.split()))
        return key

    # -- pass 1: build a person directory from headers -----------------------------
    def collect_people(self, messages: list[Message]) -> None:
        for message in messages:
            for address in message.addresses:
                name = None
                if address.display_name:
                    name = _person_name_from_display(address.display_name)
                if name is None:
                    name = _person_name_from_display(address.original_value)
                if name is None and address.normalized_email:
                    name = _person_name_from_email(address.normalized_email)
                if name is None:
                    continue
                key = self._entity("person", name, address.normalized_email)
                if address.display_name and address.display_name != name:
                    self.entities[key].aliases.add(address.display_name.strip())
                self.person_lookup[name.casefold()] = key
                if address.normalized_email:
                    self.person_lookup[address.normalized_email] = key
            if message.sender:
                name = _person_name_from_display(message.sender) or (
                    _person_name_from_email(message.sender) if "@" in message.sender else None
                )
                if name:
                    key = self._entity("person", name, message.sender.strip())
                    self.person_lookup[name.casefold()] = key
                    self.person_lookup[message.sender.casefold()] = key

    def sender_key(self, message: Message) -> tuple[str, str] | None:
        if not message.sender:
            return None
        sender = message.sender.casefold()
        if sender in self.person_lookup:
            return self.person_lookup[sender]
        name = _person_name_from_display(message.sender)
        return self.person_lookup.get(name.casefold()) if name else None

    # -- pass 2: candidate acronyms recurring across messages ------------------------
    def recurring_acronyms(self, messages: list[Message]) -> set[str]:
        seen: dict[str, set[str]] = defaultdict(set)
        for message in messages:
            for line in f"{message.subject or ''}\n{message.body}".splitlines():
                if _is_shouting(line):
                    continue
                for match in ACRONYM.finditer(line):
                    token = match.group(0)
                    before = line[: match.start()].rstrip().rsplit(" ", 1)[-1:]
                    after = line[match.end() :].lstrip().split(" ", 1)[:1]
                    neighbours = [word for word in before + after if len(word) > 2]
                    if token in _NOT_ENTITY_ACRONYMS or any(w.isupper() for w in neighbours):
                        continue
                    seen[token].add(message.message_id)
        return {token for token, ids in seen.items() if len(ids) >= 2}

    # -- pass 3: mentions per message ---------------------------------------------
    def mentions(self, text: str, acronyms: set[str]) -> list[_Mention]:
        found: list[_Mention] = []
        for match in STATION.finditer(text):
            for number in re.findall(r"\d{1,2}", match.group(1)):
                key = self._entity("facility", f"Station {int(number)}")
                found.append(_Mention(key, match.start(), match.end()))
        for match in CONTRACT.finditer(text):
            if match.group(1).casefold() in {"fax", "phone", "no", "number", "notice"}:
                continue
            key = self._entity("contract", f"Contract #{match.group(2)}", match.group(0))
            found.append(_Mention(key, match.start(), match.end()))
        for match in DOCKET.finditer(text):
            key = self._entity("docket", match.group(1))
            found.append(_Mention(key, match.start(), match.end()))
        for match in PROJECT.finditer(text):
            name = _clean_phrase(match.group(0))
            if len(name.split()) < 2 or _is_shouting(name):
                continue
            core = _clean_phrase(match.group(1))
            key = self._entity("project", name.title() if name.isupper() else name, core or None)
            found.append(_Mention(key, match.start(), match.end()))
        for match in ORGANIZATION.finditer(text):
            name = _clean_phrase(match.group(1))
            if len(name.split()) < 2 or name.split()[0].casefold() in STOPWORDS:
                continue
            key = self._entity("organization", name)
            found.append(_Mention(key, match.start(), match.end()))
        for match in ACRONYM.finditer(text):
            if match.group(0) in acronyms:
                key = self._entity("organization_or_acronym", match.group(0))
                found.append(_Mention(key, match.start(), match.end()))
        pattern = self._person_pattern()
        if pattern is not None:
            for match in pattern.finditer(text):
                first, last = match.group("first").casefold(), match.group("last").casefold()
                person_key = self.person_lookup.get(f"{first} {last}")
                if person_key is not None:
                    found.append(_Mention(person_key, match.start(), match.end()))
        return found

    def _person_pattern(self) -> re.Pattern[str] | None:
        """One compiled alternation over every known person name (built once)."""
        if self._person_regex is None:
            firsts: set[str] = set()
            lasts: set[str] = set()
            for name in self.person_lookup:
                if "@" in name or " " not in name:
                    continue
                first, last = name.split(" ", 1)
                firsts.add(re.escape(first))
                lasts.add(re.escape(last))
            if not firsts:
                return None
            self._person_regex = re.compile(
                rf"\b(?P<first>{'|'.join(sorted(firsts, key=len, reverse=True))})\s+"
                rf"(?:[A-Z]\.\s+)?(?P<last>{'|'.join(sorted(lasts, key=len, reverse=True))})\b",
                re.IGNORECASE,
            )
        return self._person_regex

    def alias_mentions(self, text: str, existing: list[_Mention]) -> list[_Mention]:
        """Second pass: multi-word project aliases (e.g. a project name without its suffix)."""
        found: list[_Mention] = []
        for key, draft in self.entities.items():
            if draft.entity_type != "project":
                continue
            for alias in draft.aliases:
                if len(alias.split()) < 2:
                    continue
                for match in re.finditer(rf"\b{re.escape(alias)}\b", text, re.IGNORECASE):
                    if not any(m.start <= match.start() < m.end for m in existing):
                        found.append(_Mention(key, match.start(), match.end()))
        return found


def _qualifier(sentence: str) -> ValueQualifier:
    values = money_values(sentence)
    if not values:
        return ValueQualifier.APPROXIMATE if _APPROXIMATE.search(sentence) else (
            ValueQualifier.UNSPECIFIED
        )
    if _APPROXIMATE.search(sentence):
        return ValueQualifier.APPROXIMATE
    if all(is_round_amount(literal, value) for literal, value in values):
        return ValueQualifier.ROUNDED
    return ValueQualifier.EXACT


def _epistemic(sentence: str) -> tuple[EpistemicStatus, float]:
    if _ALLEGATION.search(sentence):
        return EpistemicStatus.ALLEGED, 0.5
    if _BELIEF.search(sentence):
        return EpistemicStatus.BELIEVED, 0.6
    if re.search(r"^\s*if\b|\bshould consider\b", sentence, re.IGNORECASE):
        return EpistemicStatus.HYPOTHETICAL, 0.4
    if _PROPOSAL.search(sentence) or _HYPOTHETICAL.search(sentence):
        return EpistemicStatus.REPORTED, 0.6
    return EpistemicStatus.ASSERTED, 0.8


def _temporal(sentence: str) -> TemporalStatus:
    if _PROPOSAL.search(sentence):
        return TemporalStatus.PROPOSED
    if _PLANNED.search(sentence):
        return TemporalStatus.PLANNED
    if _PAST.search(sentence):
        return TemporalStatus.ACTUAL
    return TemporalStatus.UNKNOWN


def _first_full_date(sentence: str) -> date | None:
    for match in ABSOLUTE_DATE.finditer(sentence):
        parsed = parse_absolute_date(match)
        if parsed:
            return parsed
    return None


def extract_rule_based_graph(repository: Repository) -> RuleExtractionReport:
    """Populate entities, assertions and evidence from canonical messages without an LLM."""
    run = ProcessingRun(
        stage="rule_based_graph_extraction",
        status=ProcessingRunStatus.IN_PROGRESS,
        parameters={"extractor": EXTRACTOR_VERSION},
    )
    repository.add_processing_run(run)
    messages = repository.list_canonical_messages()
    documents = {
        message.document_id: repository.get_document(message.document_id) for message in messages
    }
    extractor = _Extractor(repository)
    extractor.collect_people(messages)
    acronyms = extractor.recurring_acronyms(messages)

    @dataclass
    class _AssertionDraft:
        assertion: Assertion
        evidence: Evidence

    drafts: list[_AssertionDraft] = []
    for message in messages:
        document = documents[message.document_id]
        if document is None:
            continue
        offset = body_offset(message, document)
        mentions = extractor.mentions(message.body, acronyms)
        if message.subject:
            subject_mentions = extractor.mentions(message.subject, acronyms)
            for mention in subject_mentions:
                extractor.entities[mention.entity_key].mention_message_ids.add(message.message_id)
        mentions += extractor.alias_mentions(message.body, mentions)
        for mention in mentions:
            extractor.entities[mention.entity_key].mention_message_ids.add(message.message_id)
        sender = extractor.sender_key(message)
        if sender:
            extractor.entities[sender].mention_message_ids.add(message.message_id)
        for address in message.addresses:
            lookup = (address.normalized_email or "").casefold()
            if lookup in extractor.person_lookup:
                key = extractor.person_lookup[lookup]
                extractor.entities[key].mention_message_ids.add(message.message_id)

        for span in sentence_spans(message.body):
            drafts.extend(
                _AssertionDraft(*pair)
                for pair in _sentence_assertions(
                    extractor, message, document, offset, span, mentions, sender
                )
            )

    existing_entities = {entity.entity_id for entity in repository.list_entities()}
    entities_created = 0
    assertions_created = 0
    evidence_created = 0
    with repository.atomic():
        for draft in extractor.entities.values():
            if not draft.mention_message_ids or draft.entity_id in existing_entities:
                continue
            repository.add_entity(
                Entity(
                    entity_id=draft.entity_id,
                    entity_type=draft.entity_type,
                    canonical_name=draft.canonical_name,
                    aliases=_distinct_aliases(draft),
                    metadata={
                        "extractor": EXTRACTOR_VERSION,
                        "mention_message_ids": sorted(draft.mention_message_ids),
                        "mention_count": len(draft.mention_message_ids),
                    },
                )
            )
            entities_created += 1
        for item in drafts:
            if repository.get_assertion(item.assertion.assertion_id) is None:
                repository.add_assertion(item.assertion)
                assertions_created += 1
            if repository.get_evidence(item.evidence.evidence_id) is None:
                repository.add_evidence(item.evidence)
                evidence_created += 1

    run.status = ProcessingRunStatus.COMPLETED
    run.completed_at = datetime.now(UTC)
    repository.update_processing_run(run)

    by_type: dict[str, int] = defaultdict(int)
    for draft in extractor.entities.values():
        if draft.mention_message_ids:
            by_type[draft.entity_type] += 1
    by_predicate: dict[str, int] = defaultdict(int)
    for item in drafts:
        by_predicate[item.assertion.predicate] += 1
    report = RuleExtractionReport(
        processing_run_id=run.processing_run_id,
        messages_processed=len(messages),
        entities_found=sum(by_type.values()),
        entities_created=entities_created,
        assertions_found=len(drafts),
        assertions_created=assertions_created,
        evidence_created=evidence_created,
        entities_by_type=dict(sorted(by_type.items())),
        assertions_by_predicate=dict(sorted(by_predicate.items())),
    )
    log.info(
        "Rule-based extraction: %d entities (%d new), %d assertions (%d new)",
        report.entities_found,
        entities_created,
        report.assertions_found,
        assertions_created,
    )
    return report


def _sentence_assertions(
    extractor: _Extractor,
    message: Message,
    document: Document,
    offset: int,
    span: Span,
    mentions: list[_Mention],
    sender: tuple[str, str] | None,
) -> list[tuple[Assertion, Evidence]]:
    inside = sorted(
        (m for m in mentions if span.start <= m.start < span.end), key=lambda m: m.start
    )
    non_person = [m for m in inside if m.entity_key[0] != "person"]
    ordered = non_person + [m for m in inside if m.entity_key[0] == "person"]
    subject_key = ordered[0].entity_key if ordered else sender
    if subject_key is None:
        return []
    object_key = next((m.entity_key for m in ordered if m.entity_key != subject_key), None)
    predicates = [name for name, pattern in PREDICATE_CUES if pattern.search(span.text)][:3]
    if not predicates:
        return []
    epistemic, certainty = _epistemic(span.text)
    temporal = _temporal(span.text)
    sent = message.sent_at or document.ingested_at
    subject_draft = extractor.entities[subject_key]
    subject_draft.mention_message_ids.add(message.message_id)
    object_id = None
    if object_key is not None:
        extractor.entities[object_key].mention_message_ids.add(message.message_id)
        object_id = extractor.entities[object_key].entity_id
    results: list[tuple[Assertion, Evidence]] = []
    for predicate in predicates:
        assertion_id = str(
            uuid5(NAMESPACE_URL, f"{EXTRACTOR_VERSION}:assertion:{message.message_id}:"
                                 f"{span.start}:{predicate}")
        )
        polarity = not (_NEGATION.search(span.text) and predicate != "prohibit")
        assertion = Assertion(
            assertion_id=assertion_id,
            subject_entity_id=subject_draft.entity_id,
            predicate=predicate,
            object_value=span.text[:500],
            object_entity_id=object_id,
            value_qualifier=_qualifier(span.text),
            polarity=polarity,
            certainty=certainty,
            epistemic_status=epistemic,
            temporal_status=temporal,
            valid_from=_first_full_date(span.text)
            if predicate in {"effective", "schedule", "delay", "deadline", "elect"}
            else None,
            asserted_at=sent,
            source_message_id=message.message_id,
            extraction_confidence=0.55,
        )
        start = offset + span.start
        evidence = Evidence(
            evidence_id=str(uuid5(NAMESPACE_URL, f"{assertion_id}:evidence")),
            document_id=document.document_id,
            message_id=message.message_id,
            exact_quote=span.text,
            character_start=start,
            character_end=start + len(span.text),
            assertion_id=assertion_id,
        )
        results.append((assertion, evidence))
    return results
