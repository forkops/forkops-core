"""Pluggable Driver Protocols ("Linux Driver Slots") for ForkOps Core."""

from .auth import AccessDecision, ActorContext, ActorRole, AuthScopeProvider, CapabilityLevel
from .connector import (
    AuthAdapter,
    ConnectorCapabilities,
    ObjectType,
    PortalProfileSeed,
    SnapshotSink,
    SourceConnector,
    SyncBatch,
)
from .goals import GoalBatch, GoalDimensionType, GoalRow, GoalSourceTag, GoalsProvider
from .notifications import (
    DeliveryResult,
    NotificationChannel,
    NotificationChannelAdapter,
    NotificationDraft,
)

__all__ = [
    "AccessDecision",
    "ActorContext",
    "ActorRole",
    "AuthAdapter",
    "AuthScopeProvider",
    "CapabilityLevel",
    "ConnectorCapabilities",
    "DeliveryResult",
    "GoalBatch",
    "GoalDimensionType",
    "GoalRow",
    "GoalSourceTag",
    "GoalsProvider",
    "NotificationChannel",
    "NotificationChannelAdapter",
    "NotificationDraft",
    "ObjectType",
    "PortalProfileSeed",
    "SnapshotSink",
    "SourceConnector",
    "SyncBatch",
]
