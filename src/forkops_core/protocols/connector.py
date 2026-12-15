"""Read-only GTM data driver protocol (`SourceConnector`), auth seam (`AuthAdapter`), and warehouse sink seam."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import UUID

ObjectType = Literal[
    "deals",
    "companies",
    "products",
    "line_items",
    "quotes",
    "forecasts",
    "goals",
]


@dataclass(frozen=True)
class ConnectorCapabilities:
    supports_incremental_cursor: bool = True
    supports_property_history: bool = True
    supports_native_goals: bool = True
    supports_deletion_reconcile: bool = True
    supported_objects: frozenset[ObjectType] = frozenset({"deals", "companies"})
    is_warehouse_source: bool = False


@dataclass(frozen=True)
class SyncBatch:
    object_type: ObjectType
    records: tuple[Mapping[str, Any], ...]
    next_cursor: str | None
    next_cursor_ts: datetime | None
    has_more: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PortalProfileSeed:
    portal_id: str | None
    timezone: str | None
    currency_code: str | None
    default_pipeline_id: str | None
    field_catalog: tuple[Mapping[str, Any], ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class AuthAdapter(Protocol):
    """Supplies read-only credentials without leaking auth mechanics into sync orchestration."""

    auth_kind: str  # "private_app" | "oauth" | "keypair" | "service_account"

    def authorization_headers(self, team_id: UUID) -> Mapping[str, str]: ...

    def portal_key(self, team_id: UUID) -> str | None: ...

    def refresh_if_needed(self, team_id: UUID, *, force: bool = False) -> bool: ...


@runtime_checkable
class SourceConnector(Protocol):
    """Strictly read-only GTM data driver (HubSpot v1, Salesforce v2, Snowflake/Databricks v3)."""

    connector_id: str
    capabilities: ConnectorCapabilities

    def fetch_changes(
        self,
        *,
        object_type: ObjectType,
        cursor: str | None,
        since: datetime | None,
        extra_properties: Sequence[str] = (),
    ) -> Iterator[SyncBatch]: ...

    def fetch_history_wave(
        self,
        deal_ids: Sequence[str],
        *,
        properties: Sequence[str] = (
            "dealstage",
            "closedate",
            "amount",
            "hubspot_owner_id",
            "pipeline",
        ),
    ) -> tuple[Mapping[str, Any], ...]: ...

    def fetch_all_ids_for_reconcile(
        self,
        object_type: ObjectType = "deals",
    ) -> frozenset[str]: ...

    def fetch_pipelines_and_stages(self) -> tuple[Mapping[str, Any], ...]: ...

    def fetch_owners(self) -> tuple[Mapping[str, Any], ...]: ...

    def fetch_native_goals(self) -> tuple[Mapping[str, Any], ...]: ...

    def profile_portal(self) -> PortalProfileSeed: ...


@runtime_checkable
class SnapshotSink(Protocol):
    """Optional Year-2/3 seam for pushing immutable ForkOps snapshots into Snowflake/Databricks/BigQuery."""

    sink_id: str

    def write_snapshot(
        self,
        team_id: UUID,
        snapshot_meta: Mapping[str, Any],
        snapshot_deals: Sequence[Mapping[str, Any]],
        snapshot_goals: Sequence[Mapping[str, Any]],
    ) -> Mapping[str, Any]: ...
