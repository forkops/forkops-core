"""HubSpot read-only SourceConnector package."""

from .auth import HubSpotPrivateAppAuth
from .client import (
    AccountRateLimiter,
    HubSpotError,
    HubSpotHistoryIncomplete,
    HubSpotPermissionError,
    HubSpotRateLimited,
    ReadOnlyHubSpot,
    ReadOnlyViolationError,
    assert_readonly_hubspot_request,
    parse_hubspot_timestamp,
    validate_currency_code,
)
from .connector import HubSpotConnector
from .custom_fields import (
    CustomPropertySpec,
    extract_custom_fields,
    is_property_allowed,
    select_safe_custom_properties,
)

__all__ = [
    "AccountRateLimiter",
    "CustomPropertySpec",
    "HubSpotConnector",
    "HubSpotError",
    "HubSpotHistoryIncomplete",
    "HubSpotPermissionError",
    "HubSpotPrivateAppAuth",
    "HubSpotRateLimited",
    "ReadOnlyHubSpot",
    "ReadOnlyViolationError",
    "assert_readonly_hubspot_request",
    "extract_custom_fields",
    "is_property_allowed",
    "parse_hubspot_timestamp",
    "select_safe_custom_properties",
    "validate_currency_code",
]
