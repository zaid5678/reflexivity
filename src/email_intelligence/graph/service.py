"""Knowledge graph construction, traversal, querying, and JSON export."""

from __future__ import annotations

import json
import pathlib
from datetime import UTC, date, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field

from email_intelligence.models.common import RecordModel, StableId
from email_intelligence.storage.repository import Repository


class KnowledgeGraphNode(RecordModel):
    node_id: StableId
    node_type: str = Field(min_length=1)  # entity, action, message, document
    entity_type: str | None = None
    canonical_name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class KnowledgeGraphEdge(RecordModel):
    edge_id: StableId
    edge_type: str = Field(min_length=1)  # relationship, assertion, evidence, mention
    source_id: StableId
    target_id: StableId
    predicate: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    epistemic_status: str = "unknown"
    temporal_status: str = "unknown"
    polarity: bool = True
    properties: dict[str, Any] = Field(default_factory=dict)


class KnowledgeGraphExport(RecordModel):
    nodes: list[KnowledgeGraphNode] = Field(default_factory=list)
    edges: list[KnowledgeGraphEdge] = Field(default_factory=list)
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

def build_knowledge_graph(repository: Repository) -> KnowledgeGraphExport:
    nodes: dict[str, KnowledgeGraphNode] = {}
    edges: list[KnowledgeGraphEdge] = []
    assertion_records: list[dict[str, Any]] = []
    evidence_records: list[dict[str, Any]] = []

    for entity in repository.list_entities():
        canonical_id = repository.canonical_entity_id(entity.entity_id)
        aliases = repository.list_entity_aliases(entity.entity_id)
        alias_texts = sorted({alias.alias_text for alias in aliases} | {entity.canonical_name})
        if canonical_id not in nodes:
            nodes[canonical_id] = KnowledgeGraphNode(
                node_id=canonical_id,
                node_type="entity",
                entity_type=entity.entity_type,
                canonical_name=entity.canonical_name,
                aliases=alias_texts,
                metadata=entity.metadata,
            )
        else:
            existing = nodes[canonical_id]
            nodes[canonical_id] = existing.model_copy(update={"aliases": sorted(set(existing.aliases) | set(alias_texts))})

    for message in repository.list_messages():
        nodes[message.message_id] = KnowledgeGraphNode(
            node_id=message.message_id,
            node_type="message",
            entity_type="message",
            canonical_name=message.subject or message.message_id,
            aliases=[],
            metadata={
                "document_id": message.document_id,
                "sender": message.sender,
                "sent_at": message.sent_at.isoformat() if message.sent_at else None,
            },
        )
    for row in repository._connection.execute("SELECT * FROM assertions").fetchall():
        assertion_id = row["assertion_id"]
        subject_id = repository.canonical_entity_id(row["subject_entity_id"])
        predicate = row["predicate"]
        object_entity_id = repository.canonical_entity_id(row["object_entity_id"]) if row["object_entity_id"] else None
        confidence = float(row["extraction_confidence"])
        epistemic_status = row["epistemic_status"]
        temporal_status = row["temporal_status"]
        polarity = bool(row["polarity"])

        ev_rows = repository._connection.execute("SELECT * FROM evidence WHERE assertion_id = ?", (assertion_id,)).fetchall()
        ev_list = []
        for ev in ev_rows:
            ev_data = {
                "evidence_id": ev["evidence_id"],
                "document_id": ev["document_id"],
                "message_id": ev["message_id"],
                "exact_quote": ev["exact_quote"],
                "character_start": ev["character_start"],
                "character_end": ev["character_end"],
                "assertion_id": assertion_id,
            }
            evidence_records.append(ev_data)
            ev_list.append(ev_data)
            edges.append(KnowledgeGraphEdge(
                edge_id=str(uuid5(NAMESPACE_URL, f"edge:evidence:{ev['evidence_id']}:{assertion_id}")),
                edge_type="evidence",
                source_id=assertion_id,
                target_id=ev["message_id"],
                predicate="supported_by_evidence",
                confidence=confidence,
                epistemic_status=epistemic_status,
                temporal_status=temporal_status,
                polarity=polarity,
                properties={"exact_quote": ev["exact_quote"], "character_start": ev["character_start"], "character_end": ev["character_end"]},
            ))

        assertion_records.append({
            "assertion_id": assertion_id,
            "subject_entity_id": subject_id,
            "predicate": predicate,
            "object_value": row["object_value"],
            "object_entity_id": object_entity_id,
            "value_qualifier": row["value_qualifier"],
            "polarity": polarity,
            "certainty": float(row["certainty"]),
            "epistemic_status": epistemic_status,
            "temporal_status": temporal_status,
            "valid_from": row["valid_from"],
            "valid_to": row["valid_to"],
            "asserted_at": row["asserted_at"],
            "source_message_id": row["source_message_id"],
            "extraction_confidence": confidence,
            "supersedes_assertion_id": row["supersedes_assertion_id"],
            "evidence": ev_list,
        })

        if object_entity_id and object_entity_id in nodes:
            edges.append(KnowledgeGraphEdge(
                edge_id=str(uuid5(NAMESPACE_URL, f"edge:assertion:{assertion_id}")),
                edge_type="assertion",
                source_id=subject_id,
                target_id=object_entity_id,
                predicate=predicate,
                confidence=confidence,
                epistemic_status=epistemic_status,
                temporal_status=temporal_status,
                polarity=polarity,
                properties={"assertion_id": assertion_id},
            ))


    for rel in repository._connection.execute("SELECT * FROM relationships").fetchall():
        subj = repository.canonical_entity_id(rel["subject_entity_id"])
        obj = repository.canonical_entity_id(rel["object_entity_id"])
        assertion = repository.get_assertion(rel["assertion_id"])
        conf = assertion.extraction_confidence if assertion else 1.0
        epi = assertion.epistemic_status.value if assertion else "unknown"
        temp = assertion.temporal_status.value if assertion else "unknown"
        pol = assertion.polarity if assertion else True

        edges.append(KnowledgeGraphEdge(
            edge_id=rel["relationship_id"],
            edge_type="relationship",
            source_id=subj,
            target_id=obj,
            predicate=rel["predicate"],
            confidence=conf,
            epistemic_status=str(epi),
            temporal_status=str(temp),
            polarity=pol,
            properties={"assertion_id": rel["assertion_id"]},
        ))

    for entity in repository.list_entities():
        canonical_id = repository.canonical_entity_id(entity.entity_id)
        for alias in repository.list_entity_aliases(entity.entity_id):
            edges.append(KnowledgeGraphEdge(
                edge_id=alias.alias_id,
                edge_type="mention",
                source_id=canonical_id,
                target_id=alias.source_message_id if alias.source_message_id else canonical_id,
                predicate="has_alias",
                confidence=1.0,
                properties={"alias_text": alias.alias_text, "alias_type": alias.alias_type.value},
            ))

    return KnowledgeGraphExport(
        nodes=list(nodes.values()),
        edges=edges,
        assertions=assertion_records,
        evidence=evidence_records,
        metadata={
            "built_at": datetime.now(UTC).isoformat(),
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "total_assertions": len(assertion_records),
            "total_evidence": len(evidence_records),
        },
    )


def export_knowledge_graph(repository: Repository, output_path: str = "outputs/knowledge_graph.json") -> KnowledgeGraphExport:
    graph = build_knowledge_graph(repository)
    path = pathlib.Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    return graph


def get_entity_neighbourhood(repository: Repository, entity_id: str, *, max_depth: int = 1, edge_types: list[str] | None = None) -> dict[str, Any]:
    canonical_start = repository.canonical_entity_id(entity_id)
    graph = build_knowledge_graph(repository)
    visited: set[str] = {canonical_start}
    collected: list[KnowledgeGraphEdge] = []
    layer = {canonical_start}
    for _ in range(max_depth):
        next_layer: set[str] = set()
        for edge in graph.edges:
            if edge_types and edge.edge_type not in edge_types:
                continue
            if edge.source_id in layer:
                collected.append(edge)
                next_layer.add(edge.target_id)
                visited.add(edge.target_id)
            elif edge.target_id in layer:
                collected.append(edge)
                next_layer.add(edge.source_id)
                visited.add(edge.source_id)
        layer = next_layer
        if not layer:
            break
    sub_nodes = [n for n in graph.nodes if n.node_id in visited]
    return {"center_entity_id": canonical_start, "nodes": [n.model_dump() for n in sub_nodes], "edges": [e.model_dump() for e in collected]}


def filter_relationships(repository: Repository, *, predicate: str | None = None, epistemic_status: str | None = None, temporal_status: str | None = None, min_confidence: float = 0.0, polarity: bool | None = None) -> list[dict[str, Any]]:
    graph = build_knowledge_graph(repository)
    filtered = []
    for a in graph.assertions:
        if predicate and a["predicate"] != predicate:
            continue
        if epistemic_status and a["epistemic_status"] != epistemic_status:
            continue
        if temporal_status and a["temporal_status"] != temporal_status:
            continue
        if a["extraction_confidence"] < min_confidence:
            continue
        if polarity is not None and a["polarity"] != polarity:
            continue
        filtered.append(a)
    return filtered


def get_temporal_assertions(repository: Repository, entity_id: str, *, predicate: str | None = None) -> list[dict[str, Any]]:
    canonical_id = repository.canonical_entity_id(entity_id)
    graph = build_knowledge_graph(repository)
    matches = [a for a in graph.assertions if a["subject_entity_id"] == canonical_id and (not predicate or a["predicate"] == predicate)]
    matches.sort(key=lambda a: a["asserted_at"])
    return matches
