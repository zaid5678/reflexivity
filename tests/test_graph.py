from __future__ import annotations

from datetime import date
from pathlib import Path
import json


import pytest

from email_intelligence.assertions.models import (
    AssertionExtractionOutput,
    AssertionOutput,
)
from email_intelligence.assertions.providers import MockAssertionProvider
from email_intelligence.assertions.service import extract_canonical_assertions
from email_intelligence.deduplication.matcher import deduplicate_messages
from email_intelligence.graph import (
    build_knowledge_graph,
    export_knowledge_graph,
    filter_relationships,
    get_entity_neighbourhood,
    get_temporal_assertions,
)
from email_intelligence.ingestion import load_document
from email_intelligence.models import Message
from email_intelligence.models.common import (
    EpistemicStatus,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.storage.database import initialise_database, open_database
from email_intelligence.storage.repository import Repository


def test_knowledge_graph_construction_and_invariants(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    body = "Project Alpha is approved by Xcel for 1000000 USD."
    start = body.index("Project Alpha")
    end = start + len("Project Alpha")

    output = AssertionExtractionOutput(
        assertions=[
            AssertionOutput(
                subject_entity_name="Xcel",
                predicate="approved",
                object_value="Project Alpha funding",
                target_entity_name="Project Alpha",
                value_qualifier=ValueQualifier.EXACT,
                polarity=True,
                certainty=1.0,
                epistemic_status=EpistemicStatus.REPORTED,
                temporal_status=TemporalStatus.ACTUAL,
                action_status="ASSIGNED",
                source_quote="Project Alpha",
                character_start=start,
                character_end=end,
                extraction_confidence=0.99,
                contextual_information="Approval confirmation.",
            )
        ]
    )

    db_path = tmp_path / "graph.db"
    json_path = tmp_path / "knowledge_graph.json"

    with open_database(db_path) as connection:
        initialise_database(connection)
        repository = Repository(connection)
        
        path = corpus / "msg.eml"
        path.write_text(body, encoding="utf-8")
        document = load_document(path, corpus)
        repository.add_document(document)
        message = Message(
            message_id="message-alpha",
            document_id=document.document_id,
            body=body,
            sender="admin@example.test",
            subject="Alpha approval",
        )
        repository.add_message(message)
        dup_res = deduplicate_messages([message], original_documents=1)
        repository.replace_deduplication(dup_res.assignments, dup_res.candidates)

        provider = MockAssertionProvider(output)
        extract_canonical_assertions(repository, provider)

        # Build & Export Knowledge Graph
        graph = export_knowledge_graph(repository, str(json_path))

        # Invariant checks
        assert len(graph.nodes) >= 2
        assert len(graph.edges) >= 1
        assert len(graph.assertions) == 1
        assert len(graph.evidence) == 1

        # Every node has stable ID and name/type
        for node in graph.nodes:
            assert node.node_id
            assert node.canonical_name

        # Every edge has stable ID and source/target
        for edge in graph.edges:
            assert edge.edge_id
            assert edge.source_id
            assert edge.target_id

        # Every assertion references evidence
        assertion = graph.assertions[0]
        assert len(assertion["evidence"]) >= 1

        # Neighbourhood retrieval
        entity_id = assertion["subject_entity_id"]
        neighbourhood = get_entity_neighbourhood(repository, entity_id, max_depth=2)
        assert neighbourhood["center_entity_id"] == entity_id
        assert len(neighbourhood["nodes"]) >= 1

        # Relationship filtering
        filtered = filter_relationships(repository, predicate="approved", min_confidence=0.9)
        assert len(filtered) == 1

        # Temporal assertions
        temporal = get_temporal_assertions(repository, entity_id, predicate="approved")
        assert len(temporal) == 1

        # Verify exported JSON matches DB IDs
        exported_data = json.loads(json_path.read_text(encoding="utf-8"))
        assert exported_data["metadata"]["total_assertions"] == 1
        assert exported_data["assertions"][0]["assertion_id"] == assertion["assertion_id"]
