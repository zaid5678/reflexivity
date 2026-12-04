"""Conservative deterministic entity matching and reversible merge operations."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict
from datetime import UTC, datetime
from difflib import SequenceMatcher
from itertools import combinations
from uuid import NAMESPACE_URL, uuid5

from email_intelligence.entities.providers import (
    ResolutionSuggestionError,
    ResolutionSuggestionProvider,
)
from email_intelligence.models import (
    Entity,
    EntityAlias,
    EntityMergeEvent,
    EntityResolutionCandidate,
    EntityResolutionDecision,
    ModelCall,
    ProcessingRun,
    ProcessingRunStatus,
)
from email_intelligence.models.common import ResolutionOutcome
from email_intelligence.models.entity_resolution import (
    EntityResolutionReport,
    ResolutionSuggestionFailure,
)
from email_intelligence.storage.repository import Repository

log = logging.getLogger(__name__)
_EMAIL = re.compile(r"(?i)(?<![\w.+-])([\w.+-]+@[\w.-]+\.[a-z]{2,})(?![\w.-])")
_DOMAIN = re.compile(r"(?i)^(?:[\w-]+\.)+[a-z]{2,}$")
_TOKEN = re.compile(r"[a-z0-9]+")
_ORG_TYPES = {
    "organisation",
    "organization",
    "company",
    "corporation",
    "business",
    "government",
    "agency",
}
_PERSON_TYPES = {"person", "people", "human", "individual"}
_ORG_SUFFIXES = {
    "ag",
    "aps",
    "bv",
    "co",
    "company",
    "corp",
    "corporation",
    "gmbh",
    "inc",
    "incorporated",
    "llc",
    "llp",
    "lp",
    "ltd",
    "limited",
    "plc",
    "pty",
    "sa",
}
_CONTEXT_STOP_WORDS = {
    "about",
    "after",
    "also",
    "and",
    "are",
    "been",
    "being",
    "business",
    "from",
    "have",
    "into",
    "mail",
    "message",
    "more",
    "that",
    "their",
    "there",
    "this",
    "those",
    "through",
    "under",
    "were",
    "with",
    "would",
}


class _EntityProfile:
    def __init__(
        self,
        entity: Entity,
        aliases: list[EntityAlias],
        context_values: list[str],
    ) -> None:
        self.entity = entity
        self.aliases = aliases
        self.names: set[str] = {entity.canonical_name}
        self.emails: set[str] = set()
        self.domains: set[str] = set()
        self.email_name_keys: set[str] = set()
        for alias in aliases:
            self.names.add(alias.alias_text)
        for value in self.names.copy():
            matches = _EMAIL.findall(value)
            for email in matches:
                normalized_email = normalize_email(email)
                self.emails.add(normalized_email)
                local, domain = normalized_email.rsplit("@", maxsplit=1)
                self.domains.add(domain)
                local_name = normalize_entity_name(local.replace(".", " "))
                if local_name:
                    self.email_name_keys.add(local_name)
        for alias in aliases:
            if alias.alias_type.value == "email":
                normalized_email = normalize_email(alias.alias_text)
                if "@" in normalized_email:
                    self.emails.add(normalized_email)
                    local, domain = normalized_email.rsplit("@", maxsplit=1)
                    self.domains.add(domain)
                    local_name = normalize_entity_name(local.replace(".", " "))
                    if local_name:
                        self.email_name_keys.add(local_name)
            elif _DOMAIN.fullmatch(alias.alias_text.strip()):
                self.domains.add(alias.alias_text.strip().casefold())
        self.name_keys = {
            key
            for value in self.names
            if "@" not in value and not _DOMAIN.fullmatch(value.strip())
            for key in [normalize_entity_name(value, entity.entity_type)]
            if key
        }
        self.name_keys.update(self.email_name_keys)
        self.alias_keys = {
            normalize_entity_name(alias.alias_text, entity.entity_type)
            for alias in aliases
            if not _EMAIL.search(alias.alias_text)
            and not _DOMAIN.fullmatch(alias.alias_text.strip())
        }
        if not self.alias_keys:
            self.alias_keys = set(self.name_keys)
        self.context_terms = {
            token
            for value in context_values
            for token in _TOKEN.findall(_fold(value))
            if len(token) > 2 and token not in _CONTEXT_STOP_WORDS
        }
        self.is_organization = _type_family(entity.entity_type) == "organization"


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def normalize_entity_name(value: str, entity_type: str | None = None) -> str:
    """Normalize spelling and punctuation for matching; never replace the stored name."""
    folded = _fold(value)
    folded = folded.replace("&", " and ")
    tokens = _TOKEN.findall(folded)
    if entity_type is not None and _type_family(entity_type) == "organization":
        while tokens and tokens[-1] in _ORG_SUFFIXES:
            tokens.pop()
    return " ".join(tokens)


def normalize_email(value: str) -> str:
    """Normalize an email address while leaving original aliases unchanged."""
    match = _EMAIL.search(value.strip())
    return match.group(1).casefold() if match else value.strip().casefold()


def _type_family(entity_type: str) -> str:
    normalized = normalize_entity_name(entity_type)
    if normalized in _ORG_TYPES:
        return "organization"
    if normalized in _PERSON_TYPES:
        return "person"
    return normalized


def _types_compatible(left: Entity, right: Entity) -> bool:
    left_type = _type_family(left.entity_type)
    right_type = _type_family(right.entity_type)
    return left_type == right_type or not left_type or not right_type


def _candidate_pairs(profiles: list[_EntityProfile]) -> set[tuple[str, str]]:
    blocks: dict[str, set[str]] = defaultdict(set)
    for profile in profiles:
        entity_id = profile.entity.entity_id
        for email in profile.emails:
            blocks[f"email:{email}"].add(entity_id)
        for name in profile.name_keys | profile.alias_keys:
            blocks[f"name:{name}"].add(entity_id)
            tokens = name.split()
            if tokens and len(tokens[-1]) >= 3:
                blocks[f"last:{tokens[-1]}"].add(entity_id)
                if tokens[0]:
                    blocks[f"initial-last:{tokens[0][0]}:{tokens[-1]}"].add(entity_id)
            if _type_family(profile.entity.entity_type) == "person" and tokens:
                blocks[f"first:{tokens[0]}"].add(entity_id)
            if profile.is_organization:
                for token in tokens:
                    if len(token) >= 5:
                        blocks[f"org-token:{token}"].add(entity_id)
        if profile.is_organization:
            for domain in profile.domains:
                blocks[f"org-domain:{domain}"].add(entity_id)
    pairs: set[tuple[str, str]] = set()
    for group in blocks.values():
        pairs.update(combinations(sorted(group), 2))
    return pairs


def _name_similarity(left: _EntityProfile, right: _EntityProfile) -> float:
    if not left.name_keys or not right.name_keys:
        return 0.0
    best = 0.0
    for left_name in left.name_keys:
        for right_name in right.name_keys:
            if left_name == right_name:
                return 1.0
            left_tokens = left_name.split()
            right_tokens = right_name.split()
            if len(left_tokens) == len(right_tokens):
                comparisons = [
                    1.0
                    if a == b
                    else 0.88
                    if min(len(a), len(b)) == 1 and a[0] == b[0]
                    else SequenceMatcher(None, a, b).ratio()
                    for a, b in zip(left_tokens, right_tokens, strict=True)
                ]
                token_score = sum(comparisons) / len(comparisons)
                best = max(best, token_score)
            best = max(
                best,
                SequenceMatcher(None, left_name, right_name, autojunk=False).ratio(),
            )
    return round(best, 6)


def _context_similarity(left: _EntityProfile, right: _EntityProfile) -> float:
    if not left.context_terms or not right.context_terms:
        return 0.0
    overlap = left.context_terms & right.context_terms
    union = left.context_terms | right.context_terms
    return round(len(overlap) / len(union), 6) if union else 0.0


def _evaluate_pair(
    left: _EntityProfile,
    right: _EntityProfile,
) -> EntityResolutionCandidate | None:
    exact_emails = sorted(left.emails & right.emails)
    exact_aliases = sorted(left.alias_keys & right.alias_keys)
    email_name_matches = sorted(
        (left.email_name_keys & right.name_keys) | (right.email_name_keys & left.name_keys)
    )
    domains = sorted(left.domains & right.domains)
    name_similarity = _name_similarity(left, right)
    context_similarity = _context_similarity(left, right)
    compatible = _types_compatible(left.entity, right.entity)
    signals: list[str] = []
    outcome: ResolutionOutcome
    confidence: float
    reason: str

    if exact_emails:
        signals.append(f"exact_email:{','.join(exact_emails)}")
    if exact_aliases:
        signals.append(f"exact_alias:{','.join(exact_aliases)}")
    if email_name_matches:
        signals.append(f"email_name_match:{','.join(email_name_matches)}")
    if domains:
        signals.append(f"shared_domain:{','.join(domains)}")
    if name_similarity:
        signals.append(f"name_similarity:{name_similarity:.3f}")
    if context_similarity:
        signals.append(f"context_similarity:{context_similarity:.3f}")

    if not compatible and (exact_emails or exact_aliases or name_similarity >= 0.72):
        outcome = ResolutionOutcome.DISTINCT
        confidence = 0.99
        reason = "The entity types are incompatible; shared text is not identity evidence."
    elif exact_emails:
        outcome = ResolutionOutcome.AUTO_MERGE
        confidence = 0.995
        reason = "The normalized email address matches exactly and entity types are compatible."
    elif exact_aliases:
        outcome = ResolutionOutcome.REVIEW_REQUIRED
        confidence = 0.91
        reason = "An exact normalized name alias matches; names alone cannot prove identity."
    elif email_name_matches:
        outcome = ResolutionOutcome.REVIEW_REQUIRED
        confidence = 0.86
        reason = "An email local-part resembles the other name; verify before merging."
    elif domains and left.is_organization and right.is_organization:
        outcome = ResolutionOutcome.REVIEW_REQUIRED
        confidence = 0.72
        reason = "Organizations share a domain; this alone does not establish identity."
    elif name_similarity >= 0.62:
        outcome = ResolutionOutcome.REVIEW_REQUIRED
        confidence = min(
            0.89,
            round(
                0.52
                + 0.28 * name_similarity
                + 0.12 * context_similarity
                + 0.06 * bool(domains),
                6,
            ),
        )
        reason = (
            "Names are similar, but name similarity is not sufficient to merge; "
            "human review is required."
        )
    else:
        return None

    first, second = sorted((left.entity, right.entity), key=lambda entity: entity.entity_id)
    first_profile = left if left.entity.entity_id == first.entity_id else right
    second_profile = right if right.entity.entity_id == second.entity_id else left
    return EntityResolutionCandidate(
        entity_a_id=first.entity_id,
        entity_b_id=second.entity_id,
        entity_a_name=first.canonical_name,
        entity_b_name=second.canonical_name,
        entity_a_type=first.entity_type,
        entity_b_type=second.entity_type,
        entity_a_aliases=sorted({alias.alias_text for alias in first_profile.aliases}),
        entity_b_aliases=sorted({alias.alias_text for alias in second_profile.aliases}),
        outcome=outcome,
        confidence=confidence,
        name_similarity=name_similarity,
        context_similarity=context_similarity,
        matching_signals=signals,
        rationale=reason,
    )


def _profile_context(
    entity: Entity,
    aliases: list[EntityAlias],
    repository: Repository,
) -> list[str]:
    values: list[str] = []
    for key in ("context", "contexts", "description", "business_context"):
        value = entity.metadata.get(key)
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, list):
            values.extend(item for item in value if isinstance(item, str))
    for alias in aliases:
        if alias.source_message_id:
            message = repository.get_message(alias.source_message_id)
            if message is not None:
                values.append(message.body)
    return values


def _load_profiles(repository: Repository) -> list[_EntityProfile]:
    profiles = []
    for entity in repository.list_entities():
        aliases = repository.list_entity_aliases(entity.entity_id)
        profiles.append(
            _EntityProfile(
                entity,
                aliases,
                _profile_context(entity, aliases, repository),
            )
        )
    return profiles


def _canonical_preference(profile: _EntityProfile) -> tuple[int, int, int, str]:
    return (
        len(profile.aliases),
        len(normalize_entity_name(profile.entity.canonical_name)),
        len(profile.context_terms),
        profile.entity.entity_id,
    )


def _latest_decision(
    repository: Repository,
    candidate_id: str,
) -> EntityResolutionDecision | None:
    decisions = repository.list_entity_resolution_decisions(candidate_id)
    return decisions[-1] if decisions else None


def _append_merge(
    repository: Repository,
    source_entity_id: str,
    canonical_entity_id: str,
    *,
    actor: str,
    reason: str,
    decision_id: str | None,
) -> bool:
    source = repository.canonical_entity_id(source_entity_id)
    target = repository.canonical_entity_id(canonical_entity_id)
    if source == target:
        return False
    merge_id = str(
        uuid5(
            NAMESPACE_URL,
            f"email-intelligence:entity-merge:{source}:{target}",
        )
    )
    history = repository.entity_merge_history(merge_id)
    if history and history[-1].action == "MERGE":
        return False
    repository.add_entity_merge_event(
        EntityMergeEvent(
            merge_id=merge_id,
            source_entity_id=source,
            canonical_entity_id=target,
            action="MERGE",
            actor=actor,
            reason=reason,
            resolution_decision_id=decision_id,
        )
    )
    return True


def _apply_candidate_merge(
    repository: Repository,
    candidate: EntityResolutionCandidate,
    profiles_by_id: dict[str, _EntityProfile],
    *,
    actor: str,
    reason: str,
    decision_id: str | None,
) -> bool:
    left = profiles_by_id[candidate.entity_a_id]
    right = profiles_by_id[candidate.entity_b_id]
    canonical = max((left, right), key=_canonical_preference)
    source = right if canonical is left else left
    return _append_merge(
        repository,
        source.entity.entity_id,
        canonical.entity.entity_id,
        actor=actor,
        reason=reason,
        decision_id=decision_id,
    )


def _candidate_after_decision(
    candidate: EntityResolutionCandidate,
    decision: EntityResolutionDecision | None,
) -> EntityResolutionCandidate:
    if decision is None:
        return candidate
    return candidate.model_copy(
        update={"outcome": decision.outcome, "rationale": decision.rationale}
    )


def _is_ambiguous(candidate: EntityResolutionCandidate) -> bool:
    return (
        candidate.name_similarity < 0.95
        or candidate.context_similarity < 0.2
        or candidate.entity_a_type.casefold() != candidate.entity_b_type.casefold()
    )


def resolve_entities(
    repository: Repository,
    *,
    suggestion_provider: ResolutionSuggestionProvider | None = None,
) -> EntityResolutionReport:
    """Score entity pairs, apply only exact-email auto-merges, and report reviews."""
    profiles = _load_profiles(repository)
    profiles_by_id = {profile.entity.entity_id: profile for profile in profiles}
    candidates = [
        candidate
        for pair in sorted(_candidate_pairs(profiles))
        if (
            candidate := _evaluate_pair(
                profiles_by_id[pair[0]],
                profiles_by_id[pair[1]],
            )
        )
        is not None
    ]
    now = datetime.now(UTC).isoformat()
    merges_created = 0
    effective: list[EntityResolutionCandidate] = []
    with repository.atomic():
        for candidate in candidates:
            repository.save_entity_resolution_candidate(candidate, updated_at=now)
            previous = _latest_decision(repository, candidate.candidate_id)
            if previous is not None and previous.decision_source == "human":
                chosen = _candidate_after_decision(candidate, previous)
                if chosen.outcome is ResolutionOutcome.AUTO_MERGE:
                    merges_created += _apply_candidate_merge(
                        repository,
                        chosen,
                        profiles_by_id,
                        actor=previous.decided_by,
                        reason=previous.rationale,
                        decision_id=previous.decision_id,
                    )
            elif candidate.outcome is ResolutionOutcome.AUTO_MERGE:
                if previous is None:
                    previous = EntityResolutionDecision(
                        candidate_id=candidate.candidate_id,
                        entity_a_id=candidate.entity_a_id,
                        entity_b_id=candidate.entity_b_id,
                        outcome=ResolutionOutcome.AUTO_MERGE,
                        decision_source="system",
                        decided_by="deterministic-resolver",
                        rationale=candidate.rationale,
                    )
                    repository.add_entity_resolution_decision(previous)
                merges_created += _apply_candidate_merge(
                    repository,
                    candidate,
                    profiles_by_id,
                    actor="deterministic-resolver",
                    reason=candidate.rationale,
                    decision_id=previous.decision_id,
                )
                chosen = candidate
            else:
                chosen = candidate
            repository.save_entity_resolution_candidate(chosen, updated_at=now)
            effective.append(chosen)

    failures: list[ResolutionSuggestionFailure] = []
    suggestions_requested = 0
    if suggestion_provider is not None:
        review_candidates = [
            candidate
            for candidate in effective
            if candidate.outcome is ResolutionOutcome.REVIEW_REQUIRED
            and _is_ambiguous(candidate)
        ]
        if review_candidates:
            run = ProcessingRun(
                stage="entity_resolution_suggestions",
                status=ProcessingRunStatus.IN_PROGRESS,
                parameters={
                    "provider": suggestion_provider.provider_name,
                    "model": suggestion_provider.model_name,
                    "candidate_count": len(review_candidates),
                },
            )
            repository.add_processing_run(run)
            suggestion_candidates: list[EntityResolutionCandidate] = []
            for candidate in effective:
                if candidate not in review_candidates:
                    suggestion_candidates.append(candidate)
                    continue
                suggestions_requested += 1
                try:
                    suggestion = suggestion_provider.suggest(candidate)
                except ResolutionSuggestionError as exc:
                    repository.add_model_call(
                        ModelCall(
                            purpose=f"entity_resolution_suggestion:{candidate.candidate_id}",
                            model=f"{exc.provider}/{exc.model}",
                            input_tokens=exc.input_tokens,
                            output_tokens=exc.output_tokens,
                            estimated_cost=exc.estimated_cost,
                            processing_run_id=run.processing_run_id,
                        )
                    )
                    failures.append(
                        ResolutionSuggestionFailure(
                            candidate_id=candidate.candidate_id,
                            error=str(exc),
                        )
                    )
                    log.error(
                        "entity resolution suggestion failed",
                        extra={"candidate_id": candidate.candidate_id},
                    )
                    suggestion_candidates.append(candidate)
                    continue
                call = ModelCall(
                    purpose=f"entity_resolution_suggestion:{candidate.candidate_id}",
                    model=f"{suggestion.provider}/{suggestion.model}",
                    input_tokens=suggestion.input_tokens,
                    output_tokens=suggestion.output_tokens,
                    estimated_cost=suggestion.estimated_cost,
                    processing_run_id=run.processing_run_id,
                )
                repository.add_model_call(call)
                log.info(
                    "entity resolution suggestion call recorded",
                    extra={
                        "call_id": call.call_id,
                        "candidate_id": candidate.candidate_id,
                        "input_tokens": call.input_tokens,
                        "output_tokens": call.output_tokens,
                        "estimated_cost": (
                            str(call.estimated_cost)
                            if call.estimated_cost is not None
                            else None
                        ),
                    },
                )
                suggestion_candidates.append(
                    candidate.model_copy(
                        update={
                            "llm_suggested_outcome": suggestion.suggested_outcome,
                            "llm_suggestion": suggestion.rationale,
                            "llm_provider": suggestion.provider,
                            "llm_model": suggestion.model,
                        }
                    )
                )
            effective = suggestion_candidates
            repository.update_processing_run(
                run.model_copy(
                    update={
                        "status": (
                            ProcessingRunStatus.FAILED
                            if failures
                            else ProcessingRunStatus.COMPLETED
                        ),
                        "completed_at": datetime.now(UTC),
                        "error_message": (
                            f"{len(failures)} suggestion(s) failed." if failures else None
                        ),
                    }
                )
            )

    confirmed_distinct: list[EntityResolutionCandidate] = []
    for candidate in effective:
        decision = _latest_decision(repository, candidate.candidate_id)
        if (
            decision is not None
            and decision.decision_source == "human"
            and decision.outcome is ResolutionOutcome.DISTINCT
        ):
            confirmed_distinct.append(_candidate_after_decision(candidate, decision))

    auto = [
        candidate
        for candidate in effective
        if candidate.outcome is ResolutionOutcome.AUTO_MERGE
    ]
    potential = [
        candidate
        for candidate in effective
        if candidate.outcome is ResolutionOutcome.REVIEW_REQUIRED
    ]
    ambiguous = [
        candidate
        for candidate in potential
        if _is_ambiguous(candidate)
    ]
    return EntityResolutionReport(
        entities_discovered=len(profiles),
        automatically_resolved=auto,
        potential_duplicates=potential,
        ambiguous_matches=ambiguous,
        confirmed_distinct_entities=confirmed_distinct,
        merge_events_created=merges_created,
        llm_suggestions_requested=suggestions_requested,
        llm_suggestion_failures=failures,
        candidates=effective,
    )


def decide_entity_resolution(
    repository: Repository,
    *,
    candidate_id: str,
    outcome: ResolutionOutcome,
    decided_by: str,
    rationale: str,
) -> EntityResolutionDecision:
    """Record an explicit human decision and apply a confirmed merge if requested."""
    if outcome is ResolutionOutcome.REVIEW_REQUIRED:
        raise ValueError("A human decision must be AUTO_MERGE or DISTINCT.")
    if not decided_by.strip():
        raise ValueError("decided_by must not be blank")
    if not rationale.strip():
        raise ValueError("rationale must not be blank")
    candidate = repository.get_entity_resolution_candidate(candidate_id)
    if candidate is None:
        raise KeyError(f"Resolution candidate {candidate_id!r} does not exist")
    decision = EntityResolutionDecision(
        candidate_id=candidate_id,
        entity_a_id=candidate["entity_a_id"],
        entity_b_id=candidate["entity_b_id"],
        outcome=outcome,
        decision_source="human",
        decided_by=decided_by,
        rationale=rationale,
    )
    profiles = {profile.entity.entity_id: profile for profile in _load_profiles(repository)}
    with repository.atomic():
        repository.add_entity_resolution_decision(decision)
        repository.update_entity_resolution_candidate_decision(
            candidate_id,
            outcome=outcome,
            rationale=rationale,
            updated_at=datetime.now(UTC).isoformat(),
        )
        if outcome is ResolutionOutcome.AUTO_MERGE:
            pair = EntityResolutionCandidate(
                candidate_id=candidate_id,
                entity_a_id=decision.entity_a_id,
                entity_b_id=decision.entity_b_id,
                entity_a_name=profiles[decision.entity_a_id].entity.canonical_name,
                entity_b_name=profiles[decision.entity_b_id].entity.canonical_name,
                entity_a_type=profiles[decision.entity_a_id].entity.entity_type,
                entity_b_type=profiles[decision.entity_b_id].entity.entity_type,
                entity_a_aliases=[
                    alias.alias_text for alias in profiles[decision.entity_a_id].aliases
                ],
                entity_b_aliases=[
                    alias.alias_text for alias in profiles[decision.entity_b_id].aliases
                ],
                outcome=outcome,
                confidence=float(candidate["confidence"]),
                name_similarity=float(candidate["name_similarity"]),
                context_similarity=float(candidate["context_similarity"]),
                matching_signals=[],
                rationale=rationale,
            )
            _apply_candidate_merge(
                repository,
                pair,
                profiles,
                actor=decided_by,
                reason=rationale,
                decision_id=decision.decision_id,
            )
        else:
            entity_ids = {decision.entity_a_id, decision.entity_b_id}
            for event in repository.active_entity_merge_events():
                if event.source_entity_id in entity_ids:
                    reverse_entity_merge(
                        repository,
                        merge_id=event.merge_id,
                        actor=decided_by,
                        reason=f"Reversed after distinct decision: {rationale}",
                        resolution_decision_id=decision.decision_id,
                    )
    return decision


def reverse_entity_merge(
    repository: Repository,
    *,
    merge_id: str,
    actor: str,
    reason: str,
    resolution_decision_id: str | None = None,
) -> EntityMergeEvent:
    """Append a reversal event; original entities and references remain untouched."""
    if not actor.strip() or not reason.strip():
        raise ValueError("actor and reason must not be blank")
    history = repository.entity_merge_history(merge_id)
    if not history or history[-1].action != "MERGE":
        raise ValueError(f"Entity merge {merge_id!r} is not active.")
    last = history[-1]
    event = EntityMergeEvent(
        merge_id=merge_id,
        source_entity_id=last.source_entity_id,
        canonical_entity_id=last.canonical_entity_id,
        action="REVERSE",
        actor=actor,
        reason=reason,
        resolution_decision_id=resolution_decision_id,
    )
    with repository.atomic():
        repository.add_entity_merge_event(event)
    return event
