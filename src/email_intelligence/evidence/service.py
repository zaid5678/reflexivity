"""Final answer generation, evidence validation layer, and formatted citation rendering."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import Field

from email_intelligence.models.common import RecordModel, StableId
from email_intelligence.storage.repository import Repository

log = logging.getLogger(__name__)


class VerifiedCitation(RecordModel):
    document_id: StableId
    message_id: StableId
    exact_quotation: str = Field(min_length=1)
    character_start: int = Field(ge=0)
    character_end: int = Field(gt=0)


class VerifiedClaim(RecordModel):
    claim_text: str = Field(min_length=1)
    citations: list[VerifiedCitation] = Field(default_factory=list)
    assertion_ids: list[StableId] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    limitations: list[str] = Field(default_factory=list)
    is_proposal: bool = False
    is_historical: bool = False
    monetary_amount: str | None = None
    currency: str | None = None


class VerifiedAnswer(RecordModel):
    question: str = Field(min_length=1)
    intent: str = Field(min_length=1)
    claims: list[VerifiedClaim] = Field(default_factory=list)
    contradictory_evidence_included: list[dict[str, Any]] = Field(default_factory=list)
    information_gap: bool = False
    gap_reason: str | None = None
    formatted_output: str = ""

def validate_and_format_answer(
    repository: Repository,
    question: str,
    intent: str,
    raw_claims: list[dict[str, Any]],
) -> VerifiedAnswer:
    """Validate every claim against SQLite evidence, ensure exact quotation match, filter unsupported claims, and render formatted output with citations."""
    verified_claims: list[VerifiedClaim] = []

    for item in raw_claims:
        claim_text = item.get("claim", "")
        assertion_ids = item.get("assertion_ids", [])
        confidence = float(item.get("confidence", 1.0))
        limitations = list(item.get("limitations", []))
        
        is_proposal = "proposed" in claim_text.casefold() or "proposal" in claim_text.casefold()
        is_historical = "historical" in claim_text.casefold() or "superseded" in claim_text.casefold()

        valid_citations: list[VerifiedCitation] = []
        evidence_items = item.get("evidence", [])
        
        if not evidence_items and item.get("exact_quotation"):
            evidence_items = [{
                "document_id": item.get("document_id"),
                "message_id": item.get("message_id"),
                "exact_quote": item.get("exact_quotation"),
            }]

        for ev in evidence_items:
            doc_id = ev.get("document_id")
            msg_id = ev.get("message_id")
            quote = ev.get("exact_quote")

            if not doc_id or not msg_id or not quote:
                limitations.append("Missing citation metadata.")
                continue

            msg = repository.get_message(msg_id)
            if msg is None:
                limitations.append(f"Validation failure: cited message {msg_id} does not exist.")
                continue

            doc = repository.get_document(doc_id)
            if doc is None:
                limitations.append(f"Validation failure: cited document {doc_id} does not exist.")
                continue

            if quote not in msg.body and quote not in doc.raw_text:
                limitations.append(f"Validation failure: quotation not found verbatim in message/document.")
                continue

            char_start = msg.body.find(quote)
            if char_start != -1:
                char_end = char_start + len(quote)
            else:
                char_start = doc.raw_text.find(quote)
                char_end = char_start + len(quote)

            valid_citations.append(
                VerifiedCitation(
                    document_id=doc_id,
                    message_id=msg_id,
                    exact_quotation=quote,
                    character_start=char_start,
                    character_end=char_end,
                )
            )

        if not valid_citations:
            continue

        verified_claims.append(
            VerifiedClaim(
                claim_text=claim_text,
                citations=valid_citations,
                assertion_ids=assertion_ids,
                confidence=confidence,
                limitations=limitations,
                is_proposal=is_proposal,
                is_historical=is_historical,
            )
        )

    information_gap = len(verified_claims) == 0
    gap_reason = "No verified claims with valid supporting evidence could be established." if information_gap else None

    output_lines = [f"Question: {question}", f"Intent: {intent}", ""]
    if information_gap:
        output_lines.append(f"Information Gap: {gap_reason}")
    else:
        output_lines.append("Verified Answers & Claims:")
        for idx, vc in enumerate(verified_claims, 1):
            output_lines.append(f"{idx}. {vc.claim_text}")
            if vc.is_proposal:
                output_lines.append("   [Note: Treated as proposal/estimate, not completed action]")
            if vc.is_historical:
                output_lines.append("   [Note: Historical information]")
            for cit in vc.citations:
                output_lines.append(f"   -> Citation [Doc: {cit.document_id[:8]}..., Msg: {cit.message_id}]: \"{cit.exact_quotation}\"")
            if vc.limitations:
                output_lines.append(f"   -> Limitations: {', '.join(vc.limitations)}")

    return VerifiedAnswer(
        question=question,
        intent=intent,
        claims=verified_claims,
        information_gap=information_gap,
        gap_reason=gap_reason,
        formatted_output="\n".join(output_lines),
    )
