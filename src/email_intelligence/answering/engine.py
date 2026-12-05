"""Evidence-backed question answering over the parsed corpus and knowledge graph.

Given only the text of a question, :func:`answer_question`:

1. plans the question (terms, named anchors, requested aspects);
2. retrieves candidate messages with BM25 plus an anchor-phrase bonus, then expands each
   hit to the other messages of its thread;
3. selects sentence-level evidence, making sure each requested aspect is represented
   where the corpus allows, and records exact quotations with document offsets;
4. looks up graph entities mentioned in the evidence and the assertions whose evidence
   spans overlap the selected sentences;
5. flags potential contradictions, rounding and superseding language; and
6. reports information gaps (unanswered aspects, missing attachments, open requests,
   dates that cannot be anchored).

The engine is extractive: every statement in an answer is a verbatim quotation from a
cited message. It contains no knowledge of any particular question or answer.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from pydantic import Field

from email_intelligence.answering.planner import ASPECTS_BY_NAME, QuestionPlan, plan_question
from email_intelligence.answering.text import (
    ABSOLUTE_DATE,
    RELATIVE_DATE,
    body_offset,
    content_terms,
    has_unanchored_year,
    is_round_amount,
    money_values,
    parse_absolute_date,
    sentence_spans,
    tokens,
)
from email_intelligence.models.common import RecordModel
from email_intelligence.models.documents import Document, Message
from email_intelligence.storage.repository import Repository

MAX_PRIMARY_MESSAGES = 8
MAX_CLAIMS = 10
MESSAGE_WEIGHT_EXPONENT = 1.0
PRIMARY_RELATIVE_THRESHOLD = 0.45
MAX_AGGREGATE_CLAIMS = 24


class EvidenceClaim(RecordModel):
    label: str
    message_id: str
    document_id: str
    source_path: str
    subject: str | None
    sender: str | None
    recipients: list[str] = Field(default_factory=list)
    quote: str
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)
    aspects: list[str] = Field(default_factory=list)
    score: float


class EntityHit(RecordModel):
    entity_id: str
    canonical_name: str
    entity_type: str
    aliases: list[str] = Field(default_factory=list)
    evidence_message_ids: list[str] = Field(default_factory=list)


class AssertionHit(RecordModel):
    assertion_id: str
    subject: str
    predicate: str
    object_value: str | None
    object_entity: str | None = None
    polarity: bool
    epistemic_status: str
    temporal_status: str
    value_qualifier: str
    valid_from: str | None = None
    source_message_id: str
    supersedes_assertion_id: str | None = None


class RetrievedMessage(RecordModel):
    message_id: str
    source_path: str
    subject: str | None
    sender: str | None
    score: float
    role: str  # "primary" or "thread"


class Finding(RecordModel):
    kind: str
    description: str
    message_ids: list[str] = Field(default_factory=list)


class EvidenceAnswer(RecordModel):
    question: str
    plan: QuestionPlan
    scope: str
    answer_text: str
    claims: list[EvidenceClaim] = Field(default_factory=list)
    entities: list[EntityHit] = Field(default_factory=list)
    assertions: list[AssertionHit] = Field(default_factory=list)
    messages: list[RetrievedMessage] = Field(default_factory=list)
    conflicts: list[Finding] = Field(default_factory=list)
    gaps: list[Finding] = Field(default_factory=list)


@dataclass
class _Doc:
    message: Message
    document: Document
    offset: int
    terms: Counter[str]
    token_set: set[str]
    length: int


@dataclass
class _Candidate:
    doc: _Doc
    start: int
    end: int
    text: str
    score: float
    aspects: list[str] = field(default_factory=list)


class CorpusIndex:
    """BM25 index over canonical messages, built once per repository state."""

    def __init__(self, repository: Repository) -> None:
        self.repository = repository
        self.docs: dict[str, _Doc] = {}
        self.by_document: dict[str, list[str]] = defaultdict(list)
        for message in repository.list_canonical_messages():
            document = repository.get_document(message.document_id)
            if document is None:
                continue
            text = f"{message.subject or ''}\n{message.subject or ''}\n{message.body}"
            terms = Counter(content_terms(text))
            self.docs[message.message_id] = _Doc(
                message=message,
                document=document,
                offset=body_offset(message, document),
                terms=terms,
                token_set={token.casefold() for token in tokens(text)},
                length=sum(terms.values()) or 1,
            )
            self.by_document[message.document_id].append(message.message_id)
        for ids in self.by_document.values():
            ids.sort(key=lambda mid: self.docs[mid].message.segment_id or 0)
        self.doc_freq: Counter[str] = Counter()
        for doc in self.docs.values():
            self.doc_freq.update(set(doc.terms))
        self.average_length = (
            sum(doc.length for doc in self.docs.values()) / len(self.docs) if self.docs else 1.0
        )
        self.entities = repository.list_entities()

    def idf(self, term: str) -> float:
        n = len(self.docs) or 1
        df = self.doc_freq.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def bm25(self, doc: _Doc, terms: list[str], k1: float = 1.2, b: float = 0.75) -> float:
        score = 0.0
        for term in terms:
            tf = doc.terms.get(term, 0)
            if tf:
                norm = tf * (k1 + 1) / (tf + k1 * (1 - b + b * doc.length / self.average_length))
                score += self.idf(term) * norm
        return score

    def anchor_match(self, doc: _Doc, anchor: str) -> bool:
        words = [word.casefold() for word in anchor.split()]
        return all(word in doc.token_set for word in words)

    def anchor_weight(self, anchor: str) -> float:
        anchor_terms = content_terms(anchor) or [anchor.casefold()]
        return sum(self.idf(term) for term in anchor_terms) / len(anchor_terms)


def _thread_order(index: CorpusIndex, message_id: str) -> tuple[str, int]:
    doc = index.docs[message_id]
    return doc.document.relative_path, doc.message.segment_id or 0


def _retrieve(
    index: CorpusIndex, plan: QuestionPlan, scope_ids: set[str] | None
) -> list[tuple[_Doc, float, str]]:
    scored: list[tuple[float, _Doc]] = []
    for doc in index.docs.values():
        if scope_ids is not None and doc.message.message_id not in scope_ids:
            continue
        score = index.bm25(doc, plan.terms)
        matched = [anchor for anchor in plan.anchors if index.anchor_match(doc, anchor)]
        score += sum(1.5 * index.anchor_weight(anchor) for anchor in matched)
        if plan.anchors and len(matched) == len(plan.anchors):
            score *= 1.25
        if plan.aggregate:
            # Inventory questions scan every in-scope message; sentence filters decide.
            scored.append((score + 0.1, doc))
        elif score > 0:
            scored.append((score, doc))
    scored.sort(key=lambda item: (-item[0], item[1].message.message_id))
    if not scored:
        return []
    if plan.aggregate:
        return [(doc, score, "primary") for score, doc in scored]
    best = scored[0][0]
    primary = [
        (doc, score)
        for score, doc in scored[:MAX_PRIMARY_MESSAGES]
        if score >= PRIMARY_RELATIVE_THRESHOLD * best
    ]
    results: list[tuple[_Doc, float, str]] = [(doc, score, "primary") for doc, score in primary]
    seen = {doc.message.message_id for doc, _ in primary}
    for doc, score in primary:
        for sibling_id in index.by_document[doc.document.document_id]:
            if sibling_id in seen:
                continue
            seen.add(sibling_id)
            results.append((index.docs[sibling_id], score * 0.6, "thread"))
    return results


def _aspects_matched(plan: QuestionPlan, text: str) -> list[str]:
    return [
        name for name in plan.aspects if ASPECTS_BY_NAME[name].sentence_cue.search(text)
    ]


_CONVERSATIONAL_TODAY = re.compile(r"\b(?:conversation|time|call|meeting) today\b", re.I)
_DEADLINE_CUE = re.compile(
    r"\b(?:by|due(?! to)|deadline|until|effective|no later than|before)\b", re.IGNORECASE
)
_ACTION_CUE = re.compile(
    r"\b(?:need|needs|file|filed|serve|served|pay|paid|amend\w*|request\w*|comment\w*|post\w*|"
    r"submit\w*|complete\w*|execute|terminat\w*|update\w*|send|call|review|in-service|"
    r"due(?! to)|effective|elected|confirm\w*|schedul\w*|try\w*|get|obtain\w*|finish\w*)\b",
    re.IGNORECASE,
)


def _candidates(
    index: CorpusIndex, plan: QuestionPlan, retrieved: list[tuple[_Doc, float, str]]
) -> list[_Candidate]:
    if not retrieved:
        return []
    best = max(score for _, score, _ in retrieved)
    total_idf = sum(index.idf(term) for term in plan.terms) or 1.0
    candidates: list[_Candidate] = []
    for doc, message_score, _role in retrieved:
        weight = (message_score / best) ** MESSAGE_WEIGHT_EXPONENT
        for span in sentence_spans(doc.message.body):
            sentence_terms = set(content_terms(span.text))
            overlap = sum(index.idf(term) for term in plan.terms if term in sentence_terms)
            anchors = [
                anchor for anchor in plan.anchors
                if all(w.casefold() in span.text.casefold() for w in anchor.split())
            ]
            aspects = _aspects_matched(plan, span.text)
            if plan.aggregate:
                full_date = any(
                    parse_absolute_date(m) for m in ABSOLUTE_DATE.finditer(span.text)
                )
                if "date" not in aspects or not (_ACTION_CUE.search(span.text) or full_date):
                    continue
                if _CONVERSATIONAL_TODAY.search(span.text) and not full_date:
                    continue
                score = weight * 0.5 + overlap / total_idf + 0.6 * len(aspects)
                score += 0.5 * bool(full_date) + 0.3 * bool(_DEADLINE_CUE.search(span.text))
            else:
                if overlap == 0 and not anchors and not aspects:
                    continue
                score = weight * (1 + 2 * overlap / total_idf) + 0.4 * len(anchors)
                score += 0.45 * len(aspects)
            candidates.append(
                _Candidate(doc, span.start, span.end, span.text, round(score, 4), aspects)
            )
    return candidates


def _select(plan: QuestionPlan, candidates: list[_Candidate]) -> list[_Candidate]:
    if not candidates:
        return []
    ranked = sorted(
        candidates, key=lambda c: (-c.score, c.doc.message.message_id, c.start)
    )
    best = ranked[0].score
    limit = MAX_AGGREGATE_CLAIMS if plan.aggregate else MAX_CLAIMS
    chosen: list[_Candidate] = []
    per_message: Counter[str] = Counter()
    per_message_cap = 3 if plan.aggregate else 6

    def take(candidate: _Candidate) -> None:
        if candidate in chosen or len(chosen) >= limit:
            return
        if per_message[candidate.doc.message.message_id] >= per_message_cap:
            return
        chosen.append(candidate)
        per_message[candidate.doc.message.message_id] += 1

    if not plan.aggregate:
        for aspect in plan.aspects:
            for candidate in ranked:
                if aspect in candidate.aspects and candidate.score >= 0.3 * best:
                    take(candidate)
                    break
    for candidate in ranked:
        if plan.aggregate or candidate.score >= 0.35 * best:
            take(candidate)
    return chosen


def _display_people(message: Message) -> list[str]:
    return [address.display_name or address.original_value for address in message.addresses
            if address.field in {"to", "cc"}] or list(message.recipients)


def _claims(index: CorpusIndex, selected: list[_Candidate]) -> list[EvidenceClaim]:
    ordered = sorted(
        selected,
        key=lambda c: (_thread_order(index, c.doc.message.message_id), c.start),
    )
    claims: list[EvidenceClaim] = []
    labels: dict[str, str] = {}
    for candidate in ordered:
        message = candidate.doc.message
        if message.message_id not in labels:
            labels[message.message_id] = f"M{len(labels) + 1}"
        start = candidate.doc.offset + candidate.start
        claims.append(
            EvidenceClaim(
                label=labels[message.message_id],
                message_id=message.message_id,
                document_id=candidate.doc.document.document_id,
                source_path=candidate.doc.document.relative_path,
                subject=message.subject,
                sender=message.sender,
                recipients=_display_people(message),
                quote=candidate.text,
                character_start=start,
                character_end=start + len(candidate.text),
                aspects=candidate.aspects,
                score=candidate.score,
            )
        )
    return claims


def _entities(
    index: CorpusIndex, plan: QuestionPlan, claims: list[EvidenceClaim]
) -> list[EntityHit]:
    evidence_ids = {claim.message_id for claim in claims}
    quotes = " ".join(claim.quote for claim in claims).casefold()
    senders = {(claim.sender or "").casefold() for claim in claims}
    question_terms = set(plan.terms) | {
        term for anchor in plan.anchors for term in content_terms(anchor)
    }
    hits: list[tuple[int, EntityHit]] = []
    for entity in index.entities:
        mentions = set(entity.metadata.get("mention_message_ids", []))
        shared = sorted(mentions & evidence_ids)
        if not shared:
            continue
        names = [entity.canonical_name, *entity.aliases]
        in_quotes = any(name.casefold() in quotes for name in names if len(name) > 1)
        named_in_question = bool(
            question_terms
            & {term for term in content_terms(entity.canonical_name) if len(term) > 3}
        )
        is_sender = any(name.casefold() in senders for name in names)
        if entity.entity_type == "person" and not (in_quotes or is_sender or named_in_question):
            continue
        if entity.entity_type != "person" and not (in_quotes or named_in_question):
            continue
        rank = 0 if named_in_question else 1 if in_quotes else 2
        hits.append(
            (
                rank,
                EntityHit(
                    entity_id=entity.entity_id,
                    canonical_name=entity.canonical_name,
                    entity_type=entity.entity_type,
                    aliases=entity.aliases[:5],
                    evidence_message_ids=shared,
                ),
            )
        )
    hits.sort(key=lambda item: (item[0], item[1].entity_type == "person", item[1].canonical_name))
    return [hit for _, hit in hits[:25]]


def _assertions(repository: Repository, claims: list[EvidenceClaim]) -> list[AssertionHit]:
    spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for claim in claims:
        spans[claim.message_id].append((claim.character_start, claim.character_end))
    names: dict[str, str] = {}

    def name(entity_id: str | None) -> str | None:
        if entity_id is None:
            return None
        if entity_id not in names:
            entity = repository.get_entity(entity_id)
            names[entity_id] = entity.canonical_name if entity else entity_id
        return names[entity_id]

    hits: list[AssertionHit] = []
    for message_id, ranges in spans.items():
        for assertion in repository.list_assertions_for_message(message_id):
            evidence = repository.list_evidence_for_assertion(assertion.assertion_id)
            if not any(
                ev.character_start < end and start < ev.character_end
                for ev in evidence
                for start, end in ranges
            ):
                continue
            hits.append(
                AssertionHit(
                    assertion_id=assertion.assertion_id,
                    subject=name(assertion.subject_entity_id) or assertion.subject_entity_id,
                    predicate=assertion.predicate,
                    object_value=assertion.object_value,
                    object_entity=name(assertion.object_entity_id),
                    polarity=assertion.polarity,
                    epistemic_status=str(assertion.epistemic_status),
                    temporal_status=str(assertion.temporal_status),
                    value_qualifier=str(assertion.value_qualifier),
                    valid_from=assertion.valid_from.isoformat() if assertion.valid_from else None,
                    source_message_id=assertion.source_message_id,
                    supersedes_assertion_id=assertion.supersedes_assertion_id,
                )
            )
    return hits


def _proper_tokens(text: str) -> set[str]:
    """Capitalised or numeric tokens (names, stations, codes) other than sentence starts."""
    words = tokens(text)
    return {
        word.casefold() for index, word in enumerate(words)
        if index > 0 and (word[0].isupper() or any(ch.isdigit() for ch in word))
    }


_EMBEDDED_TIMESTAMP = re.compile(
    r"\bon (\d{1,2}/\d{1,2}/\d{2,4}) \d{1,2}:\d{2}\s?[AP]M\b|^Sent:\s*(.+)$", re.M
)


_REVISION = re.compile(
    r"\b(?:revised|instead|no longer|rather than|for now|supersed\w*|correction|"
    r"do not have to|don't have to|actually|updated)\b",
    re.IGNORECASE,
)


def _conflicts(
    index: CorpusIndex,
    plan: QuestionPlan,
    candidates: list[_Candidate],
    claims: list[EvidenceClaim],
    assertions: list[AssertionHit],
) -> list[Finding]:
    findings: list[Finding] = []
    claim_ids = {claim.message_id for claim in claims}
    relevant = [c for c in candidates if c.doc.message.message_id in claim_ids or c.aspects]

    # 1. Monetary values for the same matter that differ across messages.
    values: list[tuple[str, float, _Candidate]] = []
    for candidate in relevant:
        values.extend((lit, val, candidate) for lit, val in money_values(candidate.text))
    reported: set[tuple[float, float]] = set()
    for i, (lit_a, val_a, cand_a) in enumerate(values):
        for lit_b, val_b, cand_b in values[i + 1 :]:
            if cand_a.doc is cand_b.doc or val_a == val_b:
                continue
            low, high = sorted((val_a, val_b))
            if low / high < 0.75:
                continue
            pair = (low, high)
            if pair in reported:
                continue
            reported.add(pair)
            ids = [cand_a.doc.message.message_id, cand_b.doc.message.message_id]
            round_a, round_b = is_round_amount(lit_a, val_a), is_round_amount(lit_b, val_b)
            if (high - low) / high <= 0.01 and round_a != round_b:
                exact, rounded = (lit_a, lit_b) if round_b else (lit_b, lit_a)
                findings.append(Finding(
                    kind="rounding",
                    description=(
                        f"Amounts {exact} and {rounded} appear in different messages; the "
                        f"second is a rounded form of the first, so they are consistent. "
                        f"Quotes: \"{cand_a.text}\" / \"{cand_b.text}\""
                    ),
                    message_ids=ids,
                ))
            else:
                findings.append(Finding(
                    kind="value_discrepancy",
                    description=(
                        f"Different amounts are stated: {lit_a} versus {lit_b}. The corpus "
                        f"does not reconcile them (they may describe different bases, such "
                        f"as gross versus discounted, or be inconsistent). Quotes: "
                        f"\"{cand_a.text}\" / \"{cand_b.text}\""
                    ),
                    message_ids=ids,
                ))

    # 2. Revision or qualification language near the question's subject.
    by_aspect: dict[str, list[_Candidate]] = defaultdict(list)
    for candidate in relevant:
        for aspect in candidate.aspects:
            by_aspect[aspect].append(candidate)
    for candidate in relevant:
        if not _REVISION.search(candidate.text):
            continue
        doc_ids = index.by_document[candidate.doc.document.document_id]
        position = doc_ids.index(candidate.doc.message.message_id)
        own_names = _proper_tokens(candidate.text)
        peers = [
            other for aspect in candidate.aspects for other in by_aspect[aspect]
            if other.doc is not candidate.doc
            and (
                other.doc.document.document_id == candidate.doc.document.document_id
                or own_names & _proper_tokens(other.text)
            )
        ]
        if not peers and not (own_names & {w.casefold() for a in plan.anchors for w in a.split()}):
            continue
        # Compare against competing statements first, not against requests or questions.
        peers.sort(key=lambda other: (bool(_OPEN_REQUEST.search(other.text)), -other.score))
        relation = ""
        message_ids = [candidate.doc.message.message_id]
        for other in peers:
            other_id = other.doc.message.message_id
            if other.doc.document.document_id == candidate.doc.document.document_id:
                other_position = doc_ids.index(other_id)
                order = "later" if position < other_position else "earlier"
                relation = (
                    f" In the same thread, this is the {order} message relative to "
                    f"\"{other.text}\"."
                )
            else:
                relation = (
                    f" A message in another thread says \"{other.text}\"; message headers "
                    f"carry no dates, so which statement is more recent cannot be established."
                )
            message_ids.append(other_id)
            break
        findings.append(Finding(
            kind="revision_or_qualification",
            description=(
                f"Possible superseding or qualifying statement: \"{candidate.text}\".{relation}"
            ),
            message_ids=message_ids,
        ))

    # 3. Graph assertions with the same subject and predicate but opposite polarity.
    grouped: dict[tuple[str, str], list[AssertionHit]] = defaultdict(list)
    for assertion in assertions:
        grouped[(assertion.subject, assertion.predicate)].append(assertion)
    for (subject, predicate), group in grouped.items():
        polarities = {item.polarity for item in group}
        sources = {item.source_message_id for item in group}
        if len(polarities) > 1 and len(sources) > 1:
            findings.append(Finding(
                kind="assertion_polarity",
                description=(
                    f"Graph assertions about {subject} / {predicate} disagree in polarity "
                    f"across messages; inspect the cited quotations."
                ),
                message_ids=sorted(sources),
            ))
        superseding = [item for item in group if item.supersedes_assertion_id]
        for item in superseding:
            findings.append(Finding(
                kind="superseded_assertion",
                description=(
                    f"Assertion {item.assertion_id} supersedes {item.supersedes_assertion_id}."
                ),
                message_ids=[item.source_message_id],
            ))
    return findings


_ATTACHMENT = re.compile(r"<<\s*File:\s*(?P<name>[^>]+?)\s*>>|\battach(?:ed|ment)\b", re.I)
_OPEN_REQUEST = re.compile(
    r"\?\s*$|\bplease (?:tell|let|provide|send|advise)\b|\blet (?:me|us) know\b", re.I
)


def _gaps(
    index: CorpusIndex,
    plan: QuestionPlan,
    candidates: list[_Candidate],
    claims: list[EvidenceClaim],
    retrieved: list[tuple[_Doc, float, str]],
) -> list[Finding]:
    gaps: list[Finding] = []
    if not claims:
        gaps.append(Finding(
            kind="no_evidence",
            description="No message in the corpus contains evidence matching this question.",
        ))
        return gaps

    covered = {aspect for claim in claims for aspect in claim.aspects}
    for aspect in plan.aspects:
        if aspect not in covered:
            gaps.append(Finding(
                kind="aspect_unanswered",
                description=(
                    f"The retrieved messages do not state {ASPECTS_BY_NAME[aspect].description} "
                    f"asked for by the question."
                ),
            ))

    claim_ids = [claim.message_id for claim in claims]
    question_terms = set(plan.terms)
    seen_attachments: set[str] = set()
    for message_id in dict.fromkeys(claim_ids):
        doc = index.docs[message_id]
        for span in sentence_spans(doc.message.body):
            match = _ATTACHMENT.search(span.text)
            if not match:
                continue
            overlap = question_terms & set(content_terms(span.text))
            names = re.findall(r"<<\s*File:\s*([^>]+?)\s*>>", doc.message.body)
            if not overlap and not any(c.quote == span.text for c in claims):
                continue
            key = f"{span.text}:{','.join(names)}"
            if key in seen_attachments:
                continue
            seen_attachments.add(key)
            file_note = f" (file: {', '.join(names)})" if names else ""
            gaps.append(Finding(
                kind="attachment_missing",
                description=(
                    f"Message from {doc.message.sender or 'unknown sender'} refers to an "
                    f"attachment{file_note} that is not included in the corpus: "
                    f"\"{span.text}\". Details held only in the attachment cannot be verified."
                ),
                message_ids=[message_id],
            ))

    reported_messages = {
        mid for gap in gaps if gap.kind == "attachment_missing" for mid in gap.message_ids
    }
    for message_id in dict.fromkeys(claim_ids):
        if message_id in reported_messages:
            continue
        doc = index.docs[message_id]
        names = re.findall(r"<<\s*File:\s*([^>]+?)\s*>>", doc.message.body)
        if names:
            gaps.append(Finding(
                kind="attachment_missing",
                description=(
                    f"Message from {doc.message.sender or 'unknown sender'} carries an "
                    f"attachment (file: {', '.join(dict.fromkeys(names))}) that is not "
                    f"included in the corpus; its contents cannot be verified."
                ),
                message_ids=[message_id],
            ))

    for candidate in candidates:
        if not _OPEN_REQUEST.search(candidate.text):
            continue
        overlap = question_terms & set(content_terms(candidate.text))
        if len(overlap) < 2 and not (set(candidate.aspects) - {"person", "pending"}):
            continue
        if candidate.text.rstrip().endswith("?") or re.search(r"\bplease tell\b", candidate.text,
                                                              re.I):
            gaps.append(Finding(
                kind="open_request",
                description=(
                    f"A message asks \"{candidate.text}\" and no message in the corpus "
                    f"provides the requested answer."
                ),
                message_ids=[candidate.doc.message.message_id],
            ))

    for claim in claims:
        doc = index.docs[claim.message_id]
        if RELATIVE_DATE.search(claim.quote) and doc.message.sent_at is None:
            stamps = [
                (m.group(1) or m.group(2)).strip()
                for m in _EMBEDDED_TIMESTAMP.finditer(doc.document.raw_text)
            ]
            bound = (
                f" The thread does contain an embedded forwarding timestamp ({stamps[0]}), "
                f"which bounds when the thread was circulated."
                if stamps else ""
            )
            gaps.append(Finding(
                kind="relative_date",
                description=(
                    f"\"{claim.quote}\" uses a relative date, and the message has no Date "
                    f"header, so the calendar date cannot be determined.{bound}"
                ),
                message_ids=[claim.message_id],
            ))
        if has_unanchored_year(claim.quote):
            gaps.append(Finding(
                kind="year_missing",
                description=f"\"{claim.quote}\" gives a date without a year.",
                message_ids=[claim.message_id],
            ))

    if plan.anchors:
        matched_any = any(
            index.anchor_match(doc, anchor) for doc, _, _ in retrieved for anchor in plan.anchors
        )
        if not matched_any:
            gaps.append(Finding(
                kind="weak_evidence",
                description=(
                    "None of the names in the question appear in the retrieved messages; "
                    "the evidence may be off-topic."
                ),
            ))
    return gaps


def _answer_text(plan: QuestionPlan, claims: list[EvidenceClaim], gaps: list[Finding]) -> str:
    if not claims:
        return "The corpus does not contain evidence that answers this question."
    lines: list[str] = []
    for claim in claims:
        to = ", ".join(claim.recipients[:4]) + (" et al." if len(claim.recipients) > 4 else "")
        who = f"{claim.sender or 'unknown sender'}" + (f" to {to}" if to else "")
        lines.append(f"- \"{claim.quote}\" [{claim.label}; {who}]")
    unanswered = [gap for gap in gaps if gap.kind in {"aspect_unanswered", "attachment_missing"}]
    if unanswered:
        lines.append("")
        lines.append("Not established by the corpus:")
        lines.extend(f"- {gap.description}" for gap in unanswered)
    return "\n".join(lines)


def answer_question(
    repository: Repository,
    question: str,
    *,
    index: CorpusIndex | None = None,
    scope_message_ids: set[str] | None = None,
) -> EvidenceAnswer:
    """Answer a question from corpus evidence only.

    ``scope_message_ids`` optionally restricts retrieval for inventory-style questions
    (for example "Which matters have deadlines?") to messages already under discussion.
    """
    index = index or CorpusIndex(repository)
    plan = plan_question(question)
    scope = (
        f"restricted to {len(scope_message_ids)} messages from the matters under discussion"
        if scope_message_ids is not None and plan.aggregate
        else "entire corpus"
    )
    retrieved = _retrieve(index, plan, scope_message_ids if plan.aggregate else None)
    candidates = _candidates(index, plan, retrieved)
    selected = _select(plan, candidates)
    claims = _claims(index, selected)
    assertions = _assertions(repository, claims)
    conflicts = _conflicts(index, plan, candidates, claims, assertions)
    gaps = _gaps(index, plan, candidates, claims, retrieved)
    if any(index.docs[c.message_id].message.sent_at is None for c in claims) and len(
        {c.document_id for c in claims}
    ) > 1:
        gaps.append(Finding(
            kind="chronology_unknown",
            description=(
                "The supporting messages carry no Date headers, so the order of messages in "
                "different threads (and therefore which statement is most recent) cannot be "
                "established. Within a thread, reply order is used."
            ),
            message_ids=sorted({c.message_id for c in claims}),
        ))
    claim_ids = {claim.message_id for claim in claims}
    messages = [
        RetrievedMessage(
            message_id=doc.message.message_id,
            source_path=doc.document.relative_path,
            subject=doc.message.subject,
            sender=doc.message.sender,
            score=round(score, 4),
            role=role,
        )
        for doc, score, role in retrieved
        if (role == "primary" and (not plan.aggregate or doc.message.message_id in claim_ids))
        or role == "thread"
    ][:40]
    return EvidenceAnswer(
        question=question,
        plan=plan,
        scope=scope,
        answer_text=_answer_text(plan, claims, gaps),
        claims=claims,
        entities=_entities(index, plan, claims),
        assertions=assertions,
        messages=messages,
        conflicts=conflicts,
        gaps=gaps,
    )
