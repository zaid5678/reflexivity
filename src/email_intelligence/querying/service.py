"""Grounded question-answering query engine with query planning, deterministic retrieval, and evidence validation."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from pydantic import Field

from email_intelligence.graph import build_knowledge_graph
from email_intelligence.models.common import RecordModel, StableId
from email_intelligence.storage.repository import Repository

log = logging.getLogger(__name__)


class GroundedClaim(RecordModel):
    claim: str = Field(min_length=1)
    assertion_ids: list[StableId] = Field(default_factory=list)
    document_id: StableId | None = None
    message_id: StableId | None = None
    exact_quotation: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    limitations: list[str] = Field(default_factory=list)


class QueryAnswer(RecordModel):
    question: str = Field(min_length=1)
    query_intent: str = Field(min_length=1)
    claims: list[GroundedClaim] = Field(default_factory=list)
    information_gap: bool = False
    gap_reason: str | None = None
    limitations: list[str] = Field(default_factory=list)


class QueryPlan(RecordModel):
    intent: str = Field(min_length=1)
    entity_hints: list[str] = Field(default_factory=list)
    predicate_hints: list[str] = Field(default_factory=list)
    date_range: tuple[date | None, date | None] = (None, None)
    min_confidence: float = 0.0

def identify_intent_and_entities(question: str) -> QueryPlan:
    q_lower = question.casefold()
    intent = "general_search"
    predicate_hints = []
    entity_hints = []

    if any(k in q_lower for k in ("status", "progress", "update")):
        intent = "project_status"
        predicate_hints = ["status", "progress", "update", "completed", "approved"]
    elif any(k in q_lower for k in ("delay", "late", "behind", "extension")):
        intent = "project_delays"
        predicate_hints = ["delay", "postpone", "schedule", "timeline", "late"]
    elif any(k in q_lower for k in ("amendment", "modify", "contract")):
        intent = "contract_amendments"
        predicate_hints = ["amendment", "modify", "contract", "agreement"]
    elif any(k in q_lower for k in ("payment", "invoice", "paid", "cost", "fee")):
        intent = "payment_issues"
        predicate_hints = ["payment", "invoice", "cost", "fee", "paid"]
    elif any(k in q_lower for k in ("tax", "assessment")):
        intent = "tax_assessments"
        predicate_hints = ["tax", "assessment"]
    elif any(k in q_lower for k in ("regulatory", "filing", "compliance")):
        intent = "regulatory_filings"
        predicate_hints = ["regulatory", "filing", "compliance"]
    elif any(k in q_lower for k in ("legal", "dispute", "lawsuit", "arbitration")):
        intent = "legal_matters"
        predicate_hints = ["legal", "dispute", "lawsuit"]
    elif any(k in q_lower for k in ("instruction", "todo", "action", "outstanding")):
        intent = "outstanding_instructions"
        predicate_hints = ["instruction", "todo", "action", "request"]
    elif any(k in q_lower for k in ("deadline", "due", "by")):
        intent = "deadlines"
        predicate_hints = ["deadline", "due"]
    elif any(k in q_lower for k in ("personel", "person", "hire", "depart", "staff", "manager", "team")):
        intent = "personnel_changes"
        predicate_hints = ["hire", "depart", "join", "leave", "personnel"]
    elif any(k in q_lower for k in ("terminate", "termination", "counterparty", "vendor", "contractor")):
        intent = "counterparty_terminations"
        predicate_hints = ["terminate", "termination", "cancel"]

    for word in question.split():
        clean = word.strip(".,?!\"'")
        if clean and clean[0].isupper() and clean.lower() not in ("what", "who", "when", "where", "why", "how", "is", "are", "the", "project"):
            entity_hints.append(clean)

    return QueryPlan(
        intent=intent,
        entity_hints=entity_hints,
        predicate_hints=predicate_hints,
    )



def validate_query_plan(plan: QueryPlan) -> bool:
    allowed_intents = {
        "project_status",
        "project_delays",
        "contract_amendments",
        "payment_issues",
        "tax_assessments",
        "regulatory_filings",
        "legal_matters",
        "outstanding_instructions",
        "deadlines",
        "personnel_changes",
        "counterparty_terminations",
        "general_search",
    }
    return plan.intent in allowed_intents

def execute_query(repository: Repository, question: str) -> QueryAnswer:
    plan = identify_intent_and_entities(question)
    if not validate_query_plan(plan):
        return QueryAnswer(
            question=question,
            query_intent=plan.intent,
            information_gap=True,
            gap_reason="Invalid query plan or unsupported intent.",
        )

    graph = build_knowledge_graph(repository)
    claims: list[GroundedClaim] = []
    limitations: list[str] = []

    target_entity_ids = []
    for hint in plan.entity_hints:
        for node in graph.nodes:
            if node.node_type == "entity" and (hint.casefold() in node.canonical_name.casefold() or any(hint.casefold() in a.casefold() for a in node.aliases)):
                target_entity_ids.append(node.node_id)

    matching_assertions = []
    for assertion in graph.assertions:
        match_pred = not plan.predicate_hints or any(p in assertion["predicate"].casefold() for p in plan.predicate_hints)
        match_ent = not target_entity_ids or assertion["subject_entity_id"] in target_entity_ids or assertion["object_entity_id"] in target_entity_ids
        if match_pred and match_ent:
            matching_assertions.append(assertion)

    if not matching_assertions and plan.predicate_hints:
        for assertion in graph.assertions:
            if any(p in assertion["predicate"].casefold() for p in plan.predicate_hints):
                matching_assertions.append(assertion)

    if not matching_assertions:
        return QueryAnswer(
            question=question,
            query_intent=plan.intent,
            information_gap=True,
            gap_reason="The knowledge graph lacks sufficient information or evidence to answer this question.",
            limitations=["No matching assertions or grounded evidence found in the corpus."],
        )

    for assertion in matching_assertions[:10]:
        evidence_list = assertion.get("evidence", [])
        if not evidence_list:
            continue
        
        for ev in evidence_list:
            doc = repository.get_document(ev["document_id"])
            msg = repository.get_message(ev["message_id"])
            if not doc or not msg:
                continue
            
            start = ev["character_start"]
            end = ev["character_end"]
            quote = ev["exact_quote"]
            if end > len(doc.raw_text) or doc.raw_text[start:end] != quote:
                limitations.append(f"Evidence validation warning for assertion {assertion['assertion_id']}: quote offset mismatch.")
                continue

            claim_text = f"Regarding {assertion['predicate']}, it is reported that {assertion['object_value'] or 'the relationship holds'}."
            claims.append(
                GroundedClaim(
                    claim=claim_text,
                    assertion_ids=[assertion["assertion_id"]],
                    document_id=ev["document_id"],
                    message_id=ev["message_id"],
                    exact_quotation=quote,
                    confidence=float(assertion["extraction_confidence"]),
                    limitations=[],
                )
            )

    if not claims:
        return QueryAnswer(
            question=question,
            query_intent=plan.intent,
            information_gap=True,
            gap_reason="Retrieved assertions lacked valid, verified source evidence quotations.",
            limitations=limitations,
        )

    return QueryAnswer(
        question=question,
        query_intent=plan.intent,
        claims=claims,
        information_gap=False,
        limitations=limitations,
    )

