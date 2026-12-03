"""Validated domain records for email intelligence."""

from email_intelligence.models.assertions import Assertion, Evidence, Relationship
from email_intelligence.models.common import (
    ActionStatus,
    AliasType,
    DeadlineStatus,
    EpistemicStatus,
    MessageProcessingStatus,
    ProcessingRunStatus,
    ResponsibilityType,
    TemporalStatus,
    ValueQualifier,
)
from email_intelligence.models.documents import Document, Message, MessageAddress
from email_intelligence.models.entities import Entity, EntityAlias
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
    "EpistemicStatus",
    "Evidence",
    "Message",
    "MessageAddress",
    "MessageProcessingStatus",
    "ModelCall",
    "ProcessingRun",
    "ProcessingRunStatus",
    "Relationship",
    "ResponsibilityType",
    "TemporalStatus",
    "ValueQualifier",
]
