"""Temporal reasoning over assertions, event timelines, forecast changes, and state tracking."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import Field

from email_intelligence.models.common import RecordModel, StableId
from email_intelligence.storage.repository import Repository


class TimelineEvent(RecordModel):
    event_id: StableId
    assertion_id: StableId
    subject_entity_id: StableId
    predicate: str
    object_value: str | None = None
    epistemic_status: str
    temporal_status: str
    action_status: str = "UNKNOWN"
    asserted_at: datetime
    source_message_id: StableId
    effective_date: date | None = None
    deadline: date | None = None
    supersedes_assertion_id: StableId | None = None
    change_type: str = "new"  # new, revised, superseded, contradictory, confirmed
    evidence_quotes: list[str] = Field(default_factory=list)

def build_assertion_timeline(repository: Repository, entity_id: str, predicate: str | None = None) -> list[TimelineEvent]:
    canonical_id = repository.canonical_entity_id(entity_id)
    cursor = repository._connection.execute(
        """
        SELECT a.*, m.sent_at as message_sent_at
        FROM assertions a
        JOIN messages m ON a.source_message_id = m.message_id
        WHERE a.subject_entity_id = ?
        """ + (" AND a.predicate = ?" if predicate else ""),
        (canonical_id, predicate) if predicate else (canonical_id,),
    )
    rows = cursor.fetchall()

    parsed_events = []
    for row in rows:
        assertion_id = row["assertion_id"]
        ev_rows = repository._connection.execute(
            "SELECT exact_quote FROM evidence WHERE assertion_id = ?", (assertion_id,)
        ).fetchall()
        quotes = [ev["exact_quote"] for ev in ev_rows]

        asserted_at = datetime.fromisoformat(row["asserted_at"]) if row["asserted_at"] else datetime.now()
        if row["message_sent_at"]:
            try:
                msg_time = datetime.fromisoformat(row["message_sent_at"])
                asserted_at = min(asserted_at, msg_time)
            except Exception:
                pass

        parsed_events.append({
            "assertion_id": assertion_id,
            "subject_entity_id": canonical_id,
            "predicate": row["predicate"],
            "object_value": row["object_value"],
            "epistemic_status": row["epistemic_status"],
            "temporal_status": row["temporal_status"],
            "asserted_at": asserted_at,
            "source_message_id": row["source_message_id"],
            "supersedes_assertion_id": row["supersedes_assertion_id"],
            "valid_from": date.fromisoformat(row["valid_from"]) if row["valid_from"] else None,
            "valid_to": date.fromisoformat(row["valid_to"]) if row["valid_to"] else None,
            "quotes": quotes,
        })

    parsed_events.sort(key=lambda e: e["asserted_at"])
    timeline: list[TimelineEvent] = []
    seen_predicates: dict[str, list[dict[str, Any]]] = {}

    for evt in parsed_events:
        pred = evt["predicate"]
        history = seen_predicates.get(pred, [])
        change_type = "new"
        if evt["supersedes_assertion_id"]:
            change_type = "superseded"
        elif history:
            latest_prev = history[-1]
            if latest_prev["object_value"] != evt["object_value"]:
                if evt["epistemic_status"] in ("BELIEF", "ESTIMATE") and latest_prev["epistemic_status"] in ("FACT_REPORTED", "FACT"):
                    change_type = "contradictory"
                else:
                    change_type = "revised"
            else:
                change_type = "confirmed"

        history.append(evt)
        seen_predicates[pred] = history

        timeline.append(
            TimelineEvent(
                event_id=evt["assertion_id"],
                assertion_id=evt["assertion_id"],
                subject_entity_id=evt["subject_entity_id"],
                predicate=pred,
                object_value=evt["object_value"],
                epistemic_status=evt["epistemic_status"],
                temporal_status=evt["temporal_status"],
                asserted_at=evt["asserted_at"],
                source_message_id=evt["source_message_id"],
                effective_date=evt["valid_from"],
                deadline=evt["valid_to"],
                supersedes_assertion_id=evt["supersedes_assertion_id"],
                change_type=change_type,
                evidence_quotes=evt["quotes"],
            )
        )
    return timeline


def get_latest_project_forecast(repository: Repository, project_entity_id: str) -> dict[str, Any] | None:
    timeline = build_assertion_timeline(repository, project_entity_id)
    forecasts = [t for t in timeline if "forecast" in t.predicate.casefold() or "cost" in t.predicate.casefold() or "budget" in t.predicate.casefold()]
    if not forecasts:
        forecasts = timeline
    if not forecasts:
        return None
    forecasts.sort(key=lambda f: f.asserted_at, reverse=True)
    return forecasts[0].model_dump()


def get_all_historical_forecasts(repository: Repository, project_entity_id: str) -> list[dict[str, Any]]:
    timeline = build_assertion_timeline(repository, project_entity_id)
    forecasts = [t for t in timeline if "forecast" in t.predicate.casefold() or "cost" in t.predicate.casefold() or "budget" in t.predicate.casefold()]
    return [f.model_dump() for f in forecasts]


def get_unresolved_contradictory_assertions(repository: Repository) -> list[dict[str, Any]]:
    cursor = repository._connection.execute("SELECT DISTINCT subject_entity_id, predicate FROM assertions")
    contradictions = []
    for pair in cursor.fetchall():
        timeline = build_assertion_timeline(repository, pair["subject_entity_id"], pair["predicate"])
        for evt in timeline:
            if evt.change_type in ("contradictory", "revised") and evt.supersedes_assertion_id is None:
                contradictions.append(evt.model_dump())
    return contradictions


def get_deadlines_in_range(repository: Repository, start_date: date, end_date: date) -> list[dict[str, Any]]:
    cursor = repository._connection.execute(
        "SELECT * FROM assertions WHERE valid_to IS NOT NULL AND valid_to >= ? AND valid_to <= ?",
        (start_date.isoformat(), end_date.isoformat()),
    )
    return [dict(row) for row in cursor.fetchall()]


def get_actions_outstanding_as_of(repository: Repository, as_of_date: date) -> list[dict[str, Any]]:
    cursor = repository._connection.execute(
        "SELECT * FROM actions WHERE status NOT IN ('completed', 'cancelled') AND (deadline IS NULL OR deadline >= ?)",
        (as_of_date.isoformat(),),
    )
    return [dict(row) for row in cursor.fetchall()]
