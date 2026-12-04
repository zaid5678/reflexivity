"""Validated domain records for email intelligence."""

from email_intelligence.models.assertions import Assertion, Evidence, Relationship
from email_intelligence.models.common import (
    ActionStatus,
    AliasType,
    DeadlineStatus,
    EpistemicStatus,
    MessageProcessingStatus,
    MessageRelationshipType,
    ProcessingRunStatus,
    ResolutionOutcome,
    ResponsibilityType,
    SegmentationConfidence,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.models.documents import Document, Message, MessageAddress
from email_intelligence.models.entities import Entity, EntityAlias
from email_intelligence.models.entity_resolution import (
    EntityMergeEvent,
    EntityResolutionCandidate,
    EntityResolutionDecision,
)
from email_intelligence.models.message_relationships import MessageRelationship
from email_intelligence.models.operations import Action, ModelCall, ProcessingRun

__all__ = [
    "Action",
    "ActionStatus",
    "AliasType",
    "Assertion",
    "DeadlineStatus",
    "Document",
    "Entity",
    "EntityAlias",
    "EntityMergeEvent",
    "EntityResolutionCandidate",
    "EntityResolutionDecision",
    "EpistemicStatus",
    "Evidence",
    "Message",
    "MessageAddress",
    "MessageProcessingStatus",
    "MessageRelationship",
    "MessageRelationshipType",
    "ModelCall",
    "ProcessingRun",
    "ProcessingRunStatus",
    "Relationship",
    "ResolutionOutcome",
    "ResponsibilityType",
    "SegmentationConfidence",
    "TemporalStatus",
    "ValueQualifier",
]
